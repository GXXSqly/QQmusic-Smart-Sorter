"""JSON response serializers for the local Studio Web API."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..domain import FAVORITES_DIRID, detect_song_version
from ..services import MODE_LABELS, LoadedPlaylistContext
from ..services.models import compute_track_baseline_diff
from ..services.writeback import identities, prepare
from ..sorting import SortResult
from ..storage import PlaylistCatalogItem
from ..storage.operations import Journal


def serialize_catalog_items(
    catalog: Sequence[PlaylistCatalogItem],
    tracked_map: dict[int, Any],
    loaded_dirids: set[int],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for pl in catalog:
        saved = tracked_map.get(pl.dirid)
        is_fav = pl.dirid == FAVORITES_DIRID
        items.append(
            {
                "dirid": pl.dirid,
                "tid": pl.tid,
                "title": pl.title,
                "songnum": pl.songnum,
                "tracked": saved is not None,
                "baseline_count": len(saved.song_ids) if saved else None,
                "baseline_updated_at": saved.updated_at if saved else None,
                "loaded_in_session": pl.dirid in loaded_dirids,
                "is_favorites": is_fav,
            }
        )
    return items


def source_version(state, session, ctx):
    return state.page_version(
        session, ctx.dirid, ctx.tid, (ctx.analysis_id, ctx.provider_key, identities(ctx.tracks))
    )


def confirmable_preview(state, session, ctx, result, *, load_source, params=None):
    from fastapi import HTTPException

    from ..storage import SongCacheDB
    payload = serialize_preview(ctx, result, load_source=load_source)
    payload["source_version"] = source_version(state, session, ctx)
    if not session[0] and not state.demo_mode:
        return dict(payload, read_only=True, pending=False, operation_id=None)
    state.check_config()
    with SongCacheDB(state.db_path) as db, db.atomic(session):
        if not ctx.inputs_current(db):
            raise HTTPException(409, "歌曲分析输入已改变，请重新加载。")
        db.check_source_order(ctx.dirid, ctx.tid, [(t.song_id, t.song_type) for t in ctx.tracks])
        journal = Journal(db, session)
        if params and params.get("operation_id"):
            # Compare and replace in one transaction, including competing processes.
            journal.get(params["operation_id"])
        ctx.operation_id = prepare(
            journal, ctx.dirid, ctx.tid, ctx.tracks, result.ordered_indices,
            mode=result.mode.value, provider=ctx.provider_key, before=result.score_before,
            after=result.score_after, params={**(params or {}), "loop_closure": result.loop_closure,
                                               "locked_positions": result.locked_positions})
        payload["operation_id"] = ctx.operation_id
        payload["pending"] = bool(journal.pending(ctx.dirid, ctx.tid))
    return payload


def serialize_preview(
    ctx: LoadedPlaylistContext,
    result: SortResult,
    *,
    load_source: str = "memory",
) -> dict[str, Any]:
    ordered_tracks = []
    inserted_set = set(result.inserted_indices)
    locked_set = set(result.locked_positions.keys())

    # Preserve baseline new-song markers even when previewing non-incremental modes
    if ctx.baseline_added_set is not None:
        baseline_added_set = ctx.baseline_added_set
    elif ctx.anchor_song_ids is not None or ctx.anchor_song_pairs is not None:
        _added_cnt, _removed_cnt, added_indices, _ambig, _drifted = compute_track_baseline_diff(
            [(t.song_id, t.song_type) for t in ctx.tracks],
            ctx.anchor_song_ids,
            ctx.anchor_song_pairs,
        )
        baseline_added_set = set(added_indices)
        ctx.baseline_added_set = baseline_added_set
    else:
        baseline_added_set = set(inserted_set)

    ver_cache = ctx.version_cache if (ctx.version_cache and len(ctx.version_cache) == len(ctx.tracks)) else None

    for new_pos, orig_idx in enumerate(result.ordered_indices):
        track = ctx.tracks[orig_idx]
        native = ctx.natives[orig_idx]
        prof = ctx.profiles[orig_idx]
        seam_next = result.seams_after[new_pos] if new_pos < len(result.seams_after) else None
        singers_list = list(track.singers) or list(native.singers) or ["未知歌手"]
        if ver_cache is not None:
            ver_code, ver_label = ver_cache[orig_idx]
        else:
            ver_code, ver_label = detect_song_version(
                track.title,
                subtitle=track.subtitle or native.subtitle,
                album=track.album or native.album,
                singers=singers_list,
                is_original=track.ov if track.ov is not None else native.is_original,
                ai_detected_version=prof.detected_version,
            )
        cover = track.cover_url or native.cover_url
        ordered_tracks.append(
            {
                "new_pos": new_pos + 1,
                "orig_index": orig_idx,
                "orig_pos": orig_idx + 1,
                "song_id": track.song_id,
                "song_type": track.song_type,
                "title": track.title,
                "subtitle": track.subtitle or native.subtitle,
                "singers": singers_list,
                "album": track.album or native.album,
                "cover_url": cover,
                "version_type": ver_code,
                "version_label": ver_label,
                "bpm": native.bpm,
                "language": native.language,
                "pub_time": native.pub_time,
                "primary_genre": prof.primary_genre,
                "sub_genre": prof.sub_genre,
                "instrumentation": prof.instrumentation,
                "energy": prof.energy,
                "valence": prof.valence,
                "tempo_feel": prof.tempo_feel,
                "acousticness": prof.acousticness,
                "vibe_summary": prof.vibe_summary,
                "block_label": (
                    result.block_labels[new_pos] if result.block_labels is not None else None
                ),
                "is_locked": orig_idx in locked_set,
                "is_inserted": orig_idx in inserted_set,
                "is_new_since_baseline": orig_idx in baseline_added_set or orig_idx in inserted_set,
                "is_moved": new_pos != orig_idx,
                "seam_to_next": seam_next,
            }
        )

    n_tracks = len(result.ordered_indices)
    moved_count = sum(1 for new_pos, orig_idx in enumerate(result.ordered_indices) if new_pos != orig_idx)
    new_marker_set = inserted_set or baseline_added_set
    old_indices_in_result = [idx for idx in result.ordered_indices if idx not in new_marker_set]
    old_order_preserved_vs_current = all(
        old_indices_in_result[i] < old_indices_in_result[i + 1]
        for i in range(len(old_indices_in_result) - 1)
    )
    changed_positions = [
        t["new_pos"] for t in ordered_tracks if t["is_new_since_baseline"] or t["is_moved"]
    ]
    new_positions = [t["new_pos"] for t in ordered_tracks if t["is_new_since_baseline"]]
    sample_moves: list[dict[str, Any]] = []
    for new_pos, orig_idx in enumerate(result.ordered_indices):
        if orig_idx in new_marker_set or new_pos != orig_idx:
            prev_t = ctx.tracks[result.ordered_indices[new_pos - 1]].title if new_pos > 0 else ""
            next_t = (
                ctx.tracks[result.ordered_indices[new_pos + 1]].title
                if new_pos + 1 < n_tracks
                else ""
            )
            sample_moves.append(
                {
                    "orig_pos": orig_idx + 1,
                    "new_pos": new_pos + 1,
                    "title": ctx.tracks[orig_idx].title,
                    "is_new": orig_idx in new_marker_set,
                    "is_locked": orig_idx in locked_set,
                    "prev_title": prev_t,
                    "next_title": next_t,
                }
            )
            if len(sample_moves) >= 5:
                break

    inserted_details: list[dict[str, Any]] = []
    for new_pos, orig_idx in enumerate(result.ordered_indices):
        if orig_idx not in inserted_set:
            continue
        prev_title = (
            ctx.tracks[result.ordered_indices[new_pos - 1]].title
            if new_pos > 0
            else (
                f"🔁 {ctx.tracks[result.ordered_indices[-1]].title}"
                if result.loop_closure and n_tracks >= 3
                else ""
            )
        )
        next_title = (
            ctx.tracks[result.ordered_indices[new_pos + 1]].title
            if new_pos + 1 < n_tracks
            else (
                f"🔁 {ctx.tracks[result.ordered_indices[0]].title}"
                if result.loop_closure and n_tracks >= 3
                else ""
            )
        )
        inserted_details.append(
            {
                "orig_index": orig_idx,
                "orig_pos": orig_idx + 1,
                "new_pos": new_pos + 1,
                "title": ctx.tracks[orig_idx].title,
                "prev_title": prev_title,
                "next_title": next_title,
            }
        )

    before_energies = [round(p.energy, 2) for p in ctx.profiles]
    after_energies = [round(ctx.profiles[i].energy, 2) for i in result.ordered_indices]
    before_valences = [round(p.valence, 2) for p in ctx.profiles]
    after_valences = [round(ctx.profiles[i].valence, 2) for i in result.ordered_indices]

    mosaic_covers: list[str] = []
    seen_covers: set[str] = set()
    for t in ordered_tracks:
        url = t["cover_url"]
        if url and url not in seen_covers:
            seen_covers.add(url)
            mosaic_covers.append(url)
            if len(mosaic_covers) >= 4:
                break

    is_fav = ctx.dirid == FAVORITES_DIRID
    return {
        "dirid": ctx.dirid,
        "tid": ctx.tid,
        "title": ctx.title,
        "is_favorites": is_fav,
        "count": len(ctx.tracks),
        "declared_total": ctx.declared_total,
        "mosaic_covers": mosaic_covers,
        "mode": result.mode.value,
        "mode_label": MODE_LABELS.get(result.mode, result.mode.value),
        "is_custom_order": False,
        "provider_key": ctx.provider_key,
        "is_native_engine": ctx.provider_key.startswith("native_only"),
        "load_source": load_source,
        "cached_at": ctx.cached_at,
        "native_cache_hits": ctx.native_cache_hits,
        "ai_cache_hits": ctx.ai_cache_hits,
        "degraded_native_count": ctx.degraded_native_count,
        "score_before": round(result.score_before, 4),
        "score_after": round(result.score_after, 4),
        "min_seam_before": round(result.min_seam_before, 4),
        "min_seam_after": round(result.min_seam_after, 4),
        "loop_closure": result.loop_closure,
        "loop_seam_before": result.loop_seam_before,
        "loop_seam_after": result.loop_seam_after,
        "seams_before": result.seams_before,
        "seams_after": result.seams_after,
        "before_energies": before_energies,
        "after_energies": after_energies,
        "before_valences": before_valences,
        "after_valences": after_valences,
        "ordered_indices": result.ordered_indices,
        "locked_positions": result.locked_positions,
        "inserted_count": len(result.inserted_indices),
        "added_since_baseline": ctx.added_since_baseline,
        "removed_since_baseline": ctx.removed_since_baseline,
        "has_baseline": ctx.anchor_song_ids is not None,
        "baseline_ambiguous": result.baseline_ambiguous or ctx.baseline_ambiguous,
        "moved_count": moved_count,
        "change_summary": {
            "moved_count": moved_count,
            "new_count": len(new_positions),
            "old_tracks_count": len(old_indices_in_result),
            "old_order_preserved_vs_current": old_order_preserved_vs_current,
            "changed_positions": changed_positions,
            "new_positions": new_positions,
            "sample_moves": sample_moves,
        },
        "incremental_info": {
            "order_source": result.incremental_order_source,
            "has_old_order_conflict": result.has_old_order_conflict,
            "baseline_ambiguous": result.baseline_ambiguous or ctx.baseline_ambiguous,
            "added_count": ctx.added_since_baseline,
            "removed_count": ctx.removed_since_baseline,
            "moved_count": moved_count,
            "lock_conflict_indices": list(result.lock_conflict_indices),
            "inserted_details": inserted_details,
        },
        "tracks": ordered_tracks,
    }
