"""Shared playlist context loading, custom-order evaluation, mode comparison, and demo diff patrol.

Extracts pure business logic out of FastAPI route handlers (`web/routes/{playlists,sort}.py`)
so HTTP routes remain thin adapters and domain behavior is directly unit-testable.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from ..config import SortMode
from ..domain import detect_song_version
from ..providers.base import SongMusicProfile, SongNativeFeatures
from ..sorting import (
    SortResult,
    compute_fusion_similarity_matrix,
    default_loop_closure_for_mode,
    evaluate_order_smoothness,
    find_lock_order_conflicts,
    pair_incremental_tracks,
)
from ..storage import PlaylistCatalogItem, PlaylistStateRecord, SongCacheDB
from .models import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    LoadedPlaylistContext,
    PlaylistDiffItem,
    TrackMeta,
    compute_track_baseline_diff,
    get_or_compute_sort,
)


def backfill_missing_covers(
    tracks: Sequence[TrackMeta],
    ordered_natives: list[SongNativeFeatures],
    db: SongCacheDB,
    *,
    native_map: dict[int, SongNativeFeatures] | None = None,
) -> list[SongNativeFeatures]:
    """Backfill missing `cover_url` from playlist `TrackMeta` into cached native features."""
    cover_updates: list[SongNativeFeatures] = []
    for idx, t in enumerate(tracks):
        if not ordered_natives[idx].cover_url and t.cover_url:
            updated = ordered_natives[idx].model_copy(update={"cover_url": t.cover_url})
            ordered_natives[idx] = updated
            if native_map is not None:
                native_map[t.song_id] = updated
            if not updated.fetch_degraded:
                cover_updates.append(updated)
    if cover_updates:
        db.upsert_native(cover_updates)
    return ordered_natives


def update_context_baseline(
    ctx: LoadedPlaylistContext,
    saved_state: PlaylistStateRecord | None,
) -> LoadedPlaylistContext:
    """Refresh baseline diff fields on an in-memory `LoadedPlaylistContext`."""
    anchor_ids = saved_state.song_ids if saved_state else None
    anchor_pairs = saved_state.song_pairs if saved_state else None
    added_cnt, removed_cnt, added_idx, ambiguous, _drifted = compute_track_baseline_diff(
        [(t.song_id, t.song_type) for t in ctx.tracks],
        anchor_ids,
        anchor_pairs,
    )
    ctx.anchor_song_ids = anchor_ids
    ctx.anchor_song_pairs = anchor_pairs
    ctx.baseline_ambiguous = ambiguous
    ctx.added_since_baseline = added_cnt
    ctx.removed_since_baseline = removed_cnt
    ctx.baseline_added_set = set(added_idx) if (anchor_ids is not None or anchor_pairs is not None) else None
    return ctx


def _precompute_version_cache(
    tracks: Sequence[TrackMeta],
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for track, native, prof in zip(tracks, natives, profiles, strict=True):
        singers_list = list(track.singers) or list(native.singers) or ["未知歌手"]
        out.append(
            detect_song_version(
                track.title,
                subtitle=track.subtitle or native.subtitle,
                album=track.album or native.album,
                singers=singers_list,
                is_original=track.ov if track.ov is not None else native.is_original,
                ai_detected_version=prof.detected_version,
            )
        )
    return out


def build_loaded_playlist_context(
    *,
    dirid: int,
    tid: int,
    title: str,
    declared_total: int,
    tracks: list[TrackMeta],
    ordered_natives: list[SongNativeFeatures],
    ordered_profiles: list[SongMusicProfile],
    provider_key: str,
    native_cache_hits: int,
    ai_cache_hits: int,
    saved_state: PlaylistStateRecord | None,
    cached_at: str = "",
    degraded_native_count: int = 0,
) -> LoadedPlaylistContext:
    """Assemble a `LoadedPlaylistContext` with baseline diff and fusion similarity matrix."""
    anchor_ids = saved_state.song_ids if saved_state else None
    anchor_pairs = saved_state.song_pairs if saved_state else None
    added_cnt, removed_cnt, added_idx, ambiguous, _drifted = compute_track_baseline_diff(
        [(t.song_id, t.song_type) for t in tracks],
        anchor_ids,
        anchor_pairs,
    )
    sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
    version_cache = _precompute_version_cache(tracks, ordered_natives, ordered_profiles)
    return LoadedPlaylistContext(
        dirid=dirid,
        tid=tid,
        title=title,
        declared_total=declared_total,
        tracks=tracks,
        natives=ordered_natives,
        profiles=ordered_profiles,
        sim=sim,
        provider_key=provider_key,
        native_cache_hits=native_cache_hits,
        ai_cache_hits=ai_cache_hits,
        anchor_song_ids=anchor_ids,
        anchor_song_pairs=anchor_pairs,
        baseline_ambiguous=ambiguous,
        added_since_baseline=added_cnt,
        removed_since_baseline=removed_cnt,
        cached_at=cached_at,
        degraded_native_count=degraded_native_count,
        baseline_added_set=set(added_idx) if (anchor_ids is not None or anchor_pairs is not None) else None,
        version_cache=version_cache,
    )


def default_sort_mode_for_context(ctx: LoadedPlaylistContext) -> SortMode:
    """Choose the initial sort mode when opening a playlist (incremental if new songs exist)."""
    return SortMode.INCREMENTAL_INSERT if ctx.added_since_baseline > 0 else SortMode.SMOOTH_FLOW


def refresh_context_after_apply(
    ctx: LoadedPlaylistContext,
    live_tracks: list[TrackMeta],
    applied_order: Sequence[int],
) -> None:
    """Synchronize an in-memory `LoadedPlaylistContext` after a verified cloud reorder."""
    idx = list(applied_order)
    ctx.tracks = live_tracks
    ctx.natives = [ctx.natives[i] for i in idx]
    ctx.profiles = [ctx.profiles[i] for i in idx]
    n = len(idx)
    if (
        ctx.sim.shape == (n, n)
        and len(live_tracks) == n
        and (n == 0 or sorted(idx) == list(range(n)))
    ):
        ctx.sim = np.ascontiguousarray(ctx.sim[np.ix_(idx, idx)])
    else:
        ctx.sim = compute_fusion_similarity_matrix(ctx.natives, ctx.profiles)
    ctx.anchor_song_ids = [t.song_id for t in live_tracks]
    ctx.anchor_song_pairs = [(t.song_id, t.song_type) for t in live_tracks]
    ctx.baseline_ambiguous = False
    ctx.added_since_baseline = 0
    ctx.removed_since_baseline = 0
    ctx.baseline_added_set = set()
    if ctx.version_cache is not None and len(ctx.version_cache) == n:
        ctx.version_cache = [ctx.version_cache[i] for i in idx]
    else:
        ctx.version_cache = _precompute_version_cache(ctx.tracks, ctx.natives, ctx.profiles)
    with ctx._sort_lock:
        ctx.sort_cache.clear()
    ctx.operation_id = ""


def evaluate_custom_order_result(
    ctx: LoadedPlaylistContext,
    ordered_indices: Sequence[int],
    *,
    base_mode: SortMode,
    locked_positions: dict[int, int] | None = None,
    loop_closure: bool | None = None,
    new_top_count: int = 0,
    incremental_order_source: str = "current",
) -> SortResult:
    """Validate and score a user-tweaked drag-and-drop track permutation.

    The chosen old-song order source and top-new count are kept, so a hand tweak never
    silently switches the incremental preview back to the history order.
    """
    n = len(ctx.tracks)
    custom_order = list(ordered_indices)
    if len(custom_order) != n or sorted(custom_order) != list(range(n)):
        raise ValueError("提交的自定义曲目顺序不是合法全排列。")

    raw_locks = locked_positions or {}
    cleaned_locks = {
        int(k): int(v) for k, v in raw_locks.items() if 0 <= int(k) < n and 0 <= int(v) < n
    }
    if len(cleaned_locks) != len(raw_locks):
        raise ValueError("锁定位置超出歌单范围。")

    orig_order = list(range(n))
    use_loop = (
        default_loop_closure_for_mode(base_mode) if loop_closure is None else bool(loop_closure)
    )
    score_before, min_before = evaluate_order_smoothness(orig_order, ctx.sim, cyclic=use_loop)
    score_after, min_after = evaluate_order_smoothness(custom_order, ctx.sim, cyclic=use_loop)
    seams_before = [
        round(float(ctx.sim[orig_order[i], orig_order[i + 1]]), 4) for i in range(n - 1)
    ]
    seams_after = [
        round(float(ctx.sim[custom_order[i], custom_order[i + 1]]), 4) for i in range(n - 1)
    ]
    loop_before = round(float(ctx.sim[orig_order[-1], orig_order[0]]), 4) if n >= 2 else None
    loop_after = round(float(ctx.sim[custom_order[-1], custom_order[0]]), 4) if n >= 2 else None

    inserted_indices: list[int] = []
    source = "history" if incremental_order_source == "history" else "current"
    has_conflict = False
    ambiguous = False
    lock_conflicts: list[int] = []
    pairs = [(t.song_id, t.song_type) for t in ctx.tracks]
    if new_top_count > 0 or ctx.anchor_song_ids is not None or ctx.anchor_song_pairs is not None:
        current_old, history_old, inserted_indices, has_conflict, ambiguous = pair_incremental_tracks(
            pairs,
            anchor_song_ids=ctx.anchor_song_ids,
            anchor_song_pairs=ctx.anchor_song_pairs,
            new_top_count=new_top_count if base_mode == SortMode.INCREMENTAL_INSERT else 0,
        )
        if base_mode == SortMode.INCREMENTAL_INSERT:
            chosen_old = current_old if source == "current" else history_old
            lock_conflicts = find_lock_order_conflicts(custom_order, chosen_old, cleaned_locks)

    return SortResult(
        mode=base_mode,
        ordered_indices=custom_order,
        score_before=score_before,
        score_after=score_after,
        min_seam_before=min_before,
        min_seam_after=min_after,
        seams_before=seams_before,
        seams_after=seams_after,
        loop_closure=use_loop,
        loop_seam_before=loop_before,
        loop_seam_after=loop_after,
        block_labels=None,
        inserted_indices=inserted_indices,
        locked_positions=cleaned_locks,
        incremental_order_source=source,
        has_old_order_conflict=has_conflict,
        baseline_ambiguous=ambiguous,
        lock_conflict_indices=lock_conflicts,
    )


COMPARE_DEFAULT_LOOP_CLOSURE = True


def resolve_compare_loop_closure(loop_closure: bool | None) -> bool:
    """One shared scoring basis for all 6 compared modes (default: include the #N -> #1 seam)."""
    return COMPARE_DEFAULT_LOOP_CLOSURE if loop_closure is None else bool(loop_closure)


def compare_playlist_modes(
    ctx: LoadedPlaylistContext,
    *,
    shuffle_seed: int | None = None,
    locked_positions: dict[int, int] | None = None,
    loop_closure: bool | None = None,
) -> list[dict[str, Any]]:
    """Compute side-by-side comparison summaries across all 6 full-playlist sorting modes.

    All rows share ONE loop basis, so every row has the same "before" score.
    """
    loop_closure = resolve_compare_loop_closure(loop_closure)
    comparisons: list[dict[str, Any]] = []
    for mode in FULL_COMPARE_MODES:
        res = get_or_compute_sort(
            ctx,
            mode=mode,
            shuffle_seed=shuffle_seed if mode == SortMode.SMART_SHUFFLE else None,
            locked_positions=locked_positions,
            loop_closure=loop_closure,
        )
        delta_pct = (
            ((res.score_after - res.score_before) / res.score_before * 100.0)
            if res.score_before > 1e-6
            else 0.0
        )
        comparisons.append(
            {
                "mode": mode.value,
                "label": MODE_LABELS[mode],
                "score_before": round(res.score_before, 4),
                "score_after": round(res.score_after, 4),
                "delta_pct": round(delta_pct, 1),
                "min_seam_before": round(res.min_seam_before, 4),
                "min_seam_after": round(res.min_seam_after, 4),
                "loop_closure": res.loop_closure,
                "loop_seam_before": res.loop_seam_before,
                "loop_seam_after": res.loop_seam_after,
                "after_energies": [round(ctx.profiles[i].energy, 2) for i in res.ordered_indices],
                "head_title": ctx.tracks[res.ordered_indices[0]].title if res.ordered_indices else "",
                "mid_title": (
                    ctx.tracks[res.ordered_indices[len(res.ordered_indices) // 2]].title
                    if res.ordered_indices
                    else ""
                ),
                "tail_title": ctx.tracks[res.ordered_indices[-1]].title if res.ordered_indices else "",
                "block_count": len(set(res.block_labels)) if res.block_labels else None,
            }
        )
    return comparisons


def patrol_demo_playlists_diff(
    db: SongCacheDB,
) -> tuple[list[PlaylistCatalogItem], dict[int, PlaylistStateRecord], list[PlaylistDiffItem]]:
    """Compute offline diff patrol items directly from the isolated demo sandbox SQLite DB."""
    saved_catalog = db.load_playlist_catalog()
    tracked_map = db.list_playlist_states()
    diffs: list[PlaylistDiffItem] = []
    for dirid, saved in tracked_map.items():
        cached_pl = db.load_playlist_tracks_cache(dirid)
        if cached_pl is None:
            continue
        live_tracks = [TrackMeta.from_dict(t) for t in cached_pl.tracks]
        live_pairs = [(t.song_id, t.song_type) for t in live_tracks]
        added_cnt, removed_cnt, added_indices, _ambig, order_drifted = compute_track_baseline_diff(
            live_pairs,
            saved.song_ids,
            saved.song_pairs,
        )
        added_titles = [live_tracks[i].title for i in added_indices]
        diffs.append(
            PlaylistDiffItem(
                dirid=dirid,
                title=cached_pl.title,
                tid=cached_pl.tid,
                total=len(live_pairs),
                added_count=added_cnt,
                added_titles=added_titles[:5],
                removed_count=removed_cnt,
                order_drifted=order_drifted,
            )
        )
    return saved_catalog, tracked_map, diffs
