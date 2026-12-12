"""Core playlist operations shared by CLI (`workflow.py`) and Web Studio (`web/`).

Centralizes:
- Native & AI feature enrichment with SQLite caching and degraded-fetch protection
- `(songnum, update_time)` fingerprint-skip cloud diff patrol
- Guarded in-place cloud reorder (`SeqSonglist`) with 4 safety locks & timestamp latching
- Guarded snapshot undo (exact + `--allow-diff`) with timestamp latching
- Incremental backfill of legacy AI profiles missing `detected_version`
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from qqmusic_api.models.base import Song

from ..config import AIProviderMode, Settings
from ..providers import FeatureProvider, SongMusicProfile, SongNativeFeatures, create_provider
from ..qqmusic import (
    PlaylistSafetyError,
    SafeQQMusicClient,
    detect_song_version,
)
from ..storage import PlaylistCatalogItem, PlaylistSnapshot, SnapshotManager, SnapshotSongEntry, SongCacheDB
from .models import (
    ApplySortOutcome,
    DiffPatrolResult,
    EmbeddingBackfillOutcome,
    PlaylistDiffItem,
    TrackMeta,
    UndoSnapshotOutcome,
    VersionBackfillOutcome,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, int, int, str], None]


async def enrich_playlist_tracks(
    *,
    songs: Sequence[Song],
    tracks: Sequence[TrackMeta],
    db: SongCacheDB,
    provider: FeatureProvider,
    fetch_native_fn: Callable[[Song], object],
    refresh_native: bool = False,
    refresh_ai: bool = False,
    on_progress: ProgressCallback | None = None,
) -> tuple[list[SongNativeFeatures], list[SongMusicProfile], int, int, int]:
    """Resolve native signals & AI profiles for `songs` using SQLite cache + degraded-fetch protection.

    Returns `(ordered_natives, ordered_profiles, native_cache_hits, ai_cache_hits, degraded_native_count)`.
    """
    song_ids = [s.id for s in songs]
    native_map = {} if refresh_native else db.get_native_map(song_ids)

    seen_missing: set[int] = set()
    missing_native_songs: list[Song] = []
    for s in songs:
        if s.id not in native_map and s.id not in seen_missing:
            seen_missing.add(s.id)
            missing_native_songs.append(s)

    native_hits = sum(1 for s in songs if s.id in native_map)
    degraded_count = 0

    if missing_native_songs:
        batch: list[SongNativeFeatures] = []
        total_missing = len(missing_native_songs)
        for idx, s in enumerate(missing_native_songs, start=1):
            if on_progress is not None:
                on_progress("fetching_native", idx, total_missing, f"限速拉取原生信号 ({idx}/{total_missing}): {s.name}")
            feat = await fetch_native_fn(s)  # type: ignore[misc]
            native_map[s.id] = feat
            if feat.fetch_degraded:
                degraded_count += 1
            else:
                batch.append(feat)
            if len(batch) >= 5:
                db.upsert_native(batch)
                batch.clear()
        if batch:
            db.upsert_native(batch)

    ordered_natives = [native_map[s.id] for s in songs]

    # Backfill missing cover_url for songs cached prior to cover_url support (0 extra API calls)
    cover_updates: list[SongNativeFeatures] = []
    for idx, t in enumerate(tracks):
        if not ordered_natives[idx].cover_url and t.cover_url:
            updated = ordered_natives[idx].model_copy(update={"cover_url": t.cover_url})
            ordered_natives[idx] = updated
            native_map[t.song_id] = updated
            if not updated.fetch_degraded:
                cover_updates.append(updated)
    if cover_updates:
        db.upsert_native(cover_updates)

    provider_key = provider.cache_key
    profile_map = {} if refresh_ai else db.get_profile_map(song_ids, provider_key)
    missing_ai = [
        native_map[sid]
        for sid in dict.fromkeys(song_ids)
        if sid not in profile_map
    ]
    ai_hits = sum(1 for s in songs if s.id in profile_map)

    if missing_ai:
        if on_progress is not None:
            on_progress(
                "analyzing_ai",
                0,
                len(missing_ai),
                f"正在调用 {provider_key} 为 {len(missing_ai)} 首歌生成乐评画像与向量...",
            )
        new_profiles = await provider.enrich_profiles(missing_ai)
        cacheable_profiles = [
            p for p in new_profiles if not native_map[p.song_id].fetch_degraded
        ]
        db.upsert_profiles(cacheable_profiles, provider_key)
        for p in new_profiles:
            profile_map[p.song_id] = p

    ordered_profiles = [profile_map[s.id] for s in songs]
    return ordered_natives, ordered_profiles, native_hits, ai_hits, degraded_count


async def latch_cloud_update_time(
    client: SafeQQMusicClient,
    db: SongCacheDB,
    dirid: int,
    *,
    fallback: int = 0,
) -> tuple[int, list[PlaylistCatalogItem]]:
    """Refresh cloud catalog once after a write-back to latch the exact post-write `update_time`."""
    try:
        playlists = await client.list_created_playlists()
        valid_pls = [p for p in playlists if not p.invalid]
        db.save_playlist_catalog(
            [(p.dirid, p.id, p.title, p.songnum, p.update_time) for p in valid_pls]
        )
        saved_cat = db.load_playlist_catalog()
        for item in saved_cat:
            if item.dirid == dirid and item.cloud_update_time > 0:
                return item.cloud_update_time, saved_cat
        return fallback, saved_cat
    except Exception as exc:
        logger.warning("Failed to latch post-write cloud_update_time for dirid=%s: %s", dirid, exc)
        return fallback, db.load_playlist_catalog()


async def patrol_playlists_diff(
    client: SafeQQMusicClient,
    db: SongCacheDB,
    *,
    active_dirid: int | None = None,
    loaded_song_ids_by_dirid: dict[int, list[int]] | None = None,
) -> DiffPatrolResult:
    """Patrol tracked playlists (and optional `active_dirid`) with `(songnum, update_time)` fingerprint skip.

    Used by BOTH Web `/api/diff` and CLI `qmss diff`.
    """
    tracked_map = db.list_playlist_states()
    cached_tracks_map = db.load_all_playlist_tracks_cache()
    loaded_ids = loaded_song_ids_by_dirid or {}

    playlists = await client.list_created_playlists()
    valid = [pl for pl in playlists if not pl.invalid]
    pl_by_dirid = {pl.dirid: pl for pl in valid}

    target_dirids = sorted(
        set(tracked_map.keys())
        | ({active_dirid} if active_dirid is not None and active_dirid in pl_by_dirid else set())
    )

    diffs: list[PlaylistDiffItem] = []
    fresh_tracks_by_dirid: dict[int, tuple[int, str, int, int, list[TrackMeta]]] = {}
    fetched_changed = 0
    skipped_unchanged = 0
    active_changed = False

    for dirid in sorted(tracked_map.keys()):
        if dirid not in pl_by_dirid:
            diffs.append(
                PlaylistDiffItem(dirid=dirid, title=tracked_map[dirid].title, status="deleted")
            )

    for dirid in target_dirids:
        pl = pl_by_dirid.get(dirid)
        if pl is None:
            continue
        cached = cached_tracks_map.get(dirid)
        fingerprint_unchanged = (
            cached is not None
            and cached.cloud_update_time > 0
            and pl.update_time > 0
            and cached.cloud_update_time == pl.update_time
            and len(cached.tracks) == pl.songnum
        )

        if fingerprint_unchanged:
            skipped_unchanged += 1
            cur_ids = [int(t["song_id"]) for t in cached.tracks]
            cur_names = {int(t["song_id"]): str(t.get("title", "")) for t in cached.tracks}
        else:
            detail_resp, current_songs = await client.get_playlist_all_songs(
                songlist_id=pl.id,
                dirid=pl.dirid,
            )
            fetched_changed += 1
            track_metas = [TrackMeta.from_song(s) for s in current_songs]
            fresh_tracks_by_dirid[dirid] = (
                pl.id,
                pl.title,
                detail_resp.total,
                pl.update_time,
                track_metas,
            )
            cur_ids = [s.id for s in current_songs]
            cur_names = {s.id: s.name for s in current_songs}

            if dirid == active_dirid:
                prev_ids = (
                    loaded_ids.get(dirid)
                    if dirid in loaded_ids
                    else ([int(t["song_id"]) for t in cached.tracks] if cached else None)
                )
                if prev_ids is not None and prev_ids != cur_ids:
                    active_changed = True

        saved = tracked_map.get(dirid)
        if saved is not None:
            old_set = set(saved.song_ids)
            cur_set = set(cur_ids)
            added = [cur_names.get(sid, "") for sid in cur_ids if sid not in old_set]
            removed_cnt = len(old_set - cur_set)
            diffs.append(
                PlaylistDiffItem(
                    dirid=dirid,
                    tid=pl.id,
                    title=pl.title,
                    total=len(cur_ids),
                    added_count=len(added),
                    added_titles=added[:5],
                    removed_count=removed_cnt,
                    order_drifted=(not added and removed_cnt == 0 and cur_ids != saved.song_ids),
                )
            )

    db.save_playlist_catalog(
        [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid]
    )
    saved_catalog = db.load_playlist_catalog()

    changed_dirids: set[int] = set()
    for dirid, (tid, title, declared_total, cloud_ut, track_metas) in fresh_tracks_by_dirid.items():
        db.save_playlist_tracks_cache(
            dirid=dirid,
            tid=tid,
            title=title,
            declared_total=declared_total,
            tracks=[t.to_dict() for t in track_metas],
            cloud_update_time=cloud_ut,
        )
        if dirid in loaded_ids and loaded_ids[dirid] != [t.song_id for t in track_metas]:
            changed_dirids.add(dirid)

    invalidated_dirids: set[int] = set()
    for pl in valid:
        if pl.dirid in fresh_tracks_by_dirid:
            continue
        cached_pl = cached_tracks_map.get(pl.dirid)
        if cached_pl is None:
            continue
        songnum_drifted = len(cached_pl.tracks) != pl.songnum
        time_drifted = (
            cached_pl.cloud_update_time > 0
            and pl.update_time > 0
            and cached_pl.cloud_update_time != pl.update_time
        )
        if songnum_drifted or time_drifted:
            db.invalidate_playlist_tracks_cache(pl.dirid)
            invalidated_dirids.add(pl.dirid)

    return DiffPatrolResult(
        saved_catalog=saved_catalog,
        diffs=diffs,
        changed_dirids=changed_dirids,
        invalidated_dirids=invalidated_dirids,
        fetched_count=fetched_changed,
        skipped_count=skipped_unchanged,
        active_changed=active_changed,
    )


async def apply_playlist_order_safe(
    *,
    client: SafeQQMusicClient,
    db: SongCacheDB,
    snapshot_dir: Path,
    dirid: int,
    tid: int,
    title: str,
    mode_value: str,
    provider_key: str,
    target_tracks: Sequence[TrackMeta],
    score_before: float,
    score_after: float,
    known_cloud_update_time: int = 0,
) -> ApplySortOutcome:
    """Execute 4-lock guarded in-place cloud sync and latch updated `cloud_update_time`."""
    target_pairs = [(t.song_id, t.song_type) for t in target_tracks]

    detail_resp, live_songs = await client.get_playlist_all_songs(songlist_id=tid, dirid=dirid)
    if len(live_songs) != detail_resp.total:
        raise PlaylistSafetyError(
            f"歌单总数校验未通过（宣称 {detail_resp.total}，实读 {len(live_songs)}），已中止写回。"
        )

    live_pairs = [(s.id, s.type) for s in live_songs]
    if sorted(live_pairs) != sorted(target_pairs):
        raise PlaylistSafetyError(
            "云端歌单曲目在预览后发生了增删变化，请先重新同步云端曲目后再执行写回。"
        )

    if live_pairs == target_pairs:
        live_ids = [s.id for s in live_songs]
        live_metas = [TrackMeta.from_song(s) for s in live_songs]
        latched_ut = known_cloud_update_time
        saved_cat: list[PlaylistCatalogItem] = []
        if latched_ut <= 0:
            prev_cache = db.load_playlist_tracks_cache(dirid)
            if prev_cache is not None and prev_cache.cloud_update_time > 0:
                latched_ut = prev_cache.cloud_update_time
        if latched_ut <= 0:
            latched_ut, saved_cat = await latch_cloud_update_time(client, db, dirid, fallback=0)
        db.save_playlist_state(dirid=dirid, tid=tid, title=title, song_ids=live_ids)
        db.save_playlist_tracks_cache(
            dirid=dirid,
            tid=tid,
            title=title,
            declared_total=detail_resp.total,
            tracks=[t.to_dict() for t in live_metas],
            cloud_update_time=latched_ut,
        )
        return ApplySortOutcome(
            ok=True,
            changed=False,
            message="云端顺序已与目标完全一致，已更新本地基线（新歌标识已归档）。",
            verified_count=len(live_ids),
            total=len(live_ids),
            cloud_update_time=latched_ut,
            verified_tracks=live_metas,
            saved_catalog=saved_cat,
        )

    snap_mgr = SnapshotManager(snapshot_dir)
    snapshot, snap_path = snap_mgr.create_snapshot(
        dirid=dirid,
        tid=tid,
        playlist_title=title,
        mode=mode_value,
        provider_key=provider_key,
        before_songs=[
            SnapshotSongEntry(
                song_id=s.id,
                song_type=s.type,
                song_mid=s.mid,
                title=s.name,
                singers=[sg.name for sg in s.singer if sg.name],
            )
            for s in live_songs
        ],
        after_songs=[
            SnapshotSongEntry(
                song_id=t.song_id,
                song_type=t.song_type,
                song_mid=t.song_mid,
                title=t.title,
                singers=list(t.singers),
            )
            for t in target_tracks
        ],
        score_before=score_before,
        score_after=score_after,
    )

    ok = await client.reorder_songs_safe(
        dirid=dirid,
        tid=tid,
        current_songs=live_pairs,
        target_songs=target_pairs,
    )
    if not ok:
        raise RuntimeError(
            f"QQ 音乐 SeqSonglist 接口返回失败（快照已保留：{snapshot.snapshot_id}）。"
        )

    await asyncio.sleep(1.5)
    verified_detail, verified_songs = await client.get_playlist_all_songs(
        songlist_id=tid,
        dirid=dirid,
    )
    verified_ids = [s.id for s in verified_songs]
    expected_ids = [t.song_id for t in target_tracks]
    verified = verified_ids == expected_ids

    latched_ut = 0
    saved_cat = []
    verified_metas = [TrackMeta.from_song(s) for s in verified_songs]
    if verified:
        latched_ut, saved_cat = await latch_cloud_update_time(client, db, dirid, fallback=0)
        db.save_playlist_state(dirid=dirid, tid=tid, title=title, song_ids=verified_ids)
        db.save_playlist_tracks_cache(
            dirid=dirid,
            tid=tid,
            title=title,
            declared_total=verified_detail.total,
            tracks=[t.to_dict() for t in verified_metas],
            cloud_update_time=latched_ut,
        )

    return ApplySortOutcome(
        ok=verified,
        changed=True,
        snapshot_id=snapshot.snapshot_id,
        snapshot_path=str(snap_path),
        verified_count=len(verified_ids),
        total=len(expected_ids),
        cloud_update_time=latched_ut,
        verified_tracks=verified_metas,
        saved_catalog=saved_cat,
        message=(
            f"已同步至 QQ 音乐云端并回读验证一致（{len(verified_ids)}/{len(expected_ids)}）！"
            if verified
            else "写回已提交，但回读顺序存在差异，请检查或使用快照还原。"
        ),
    )


def compute_undo_restore_pairs(
    current_songs: Sequence[Song],
    snapshot: PlaylistSnapshot,
    *,
    allow_diff: bool,
) -> tuple[list[tuple[int, int]], str]:
    """Compute exact target `(song_id, song_type)` sequence to restore a snapshot."""
    current_pairs = [(s.id, s.type) for s in current_songs]
    snap_pairs = [e.as_pair() for e in snapshot.before_songs]

    if sorted(current_pairs) == sorted(snap_pairs):
        return snap_pairs, "云端曲目集合与快照 100% 一致，可无损恢复原顺序。"

    snap_id_set = {e.song_id for e in snapshot.before_songs}
    cur_id_set = {s.id for s in current_songs}
    added_cnt = len(cur_id_set - snap_id_set)
    removed_cnt = len(snap_id_set - cur_id_set)
    if not allow_diff:
        raise PlaylistSafetyError(
            f"自快照创建以来，歌单曲目已发生增删（新增 {added_cnt} 首、移除 {removed_cnt} 首）。"
            "若确认保留新增曲目在顶部并恢复其余曲目顺序，请启用允许差异还原（`--allow-diff`）。"
        )

    cur_by_id: dict[int, list[Song]] = {}
    for s in current_songs:
        cur_by_id.setdefault(s.id, []).append(s)

    used: dict[int, int] = {}
    surviving: list[tuple[int, int]] = []
    for entry in snapshot.before_songs:
        matches = cur_by_id.get(entry.song_id, [])
        u = used.get(entry.song_id, 0)
        if u < len(matches):
            surviving.append((matches[u].id, matches[u].type))
            used[entry.song_id] = u + 1

    added: list[tuple[int, int]] = []
    for s in current_songs:
        u = used.get(s.id, 0)
        if u > 0:
            used[s.id] = u - 1
        else:
            added.append((s.id, s.type))

    restore_pairs = added + surviving
    diff_note = (
        f"已启用差异还原：保留 {len(added)} 首新增曲目在顶部，"
        f"按快照恢复其余 {len(surviving)} 首曲目顺序。"
    )
    return restore_pairs, diff_note


async def undo_snapshot_safe(
    *,
    client: SafeQQMusicClient,
    db: SongCacheDB,
    snapshot: PlaylistSnapshot,
    allow_diff: bool = False,
) -> UndoSnapshotOutcome:
    """Restore a playlist from `snapshot` with verification and `cloud_update_time` latching."""
    _, current_songs = await client.get_playlist_all_songs(
        songlist_id=snapshot.tid,
        dirid=snapshot.dirid,
    )
    current_pairs = [(s.id, s.type) for s in current_songs]
    restore_pairs, diff_note = compute_undo_restore_pairs(
        current_songs,
        snapshot,
        allow_diff=allow_diff,
    )

    ok = await client.reorder_songs_safe(
        dirid=snapshot.dirid,
        tid=snapshot.tid,
        current_songs=current_pairs,
        target_songs=restore_pairs,
    )
    if not ok:
        raise RuntimeError("SeqSonglist 还原返回失败。")

    await asyncio.sleep(1.5)
    verified_detail, verified_songs = await client.get_playlist_all_songs(
        songlist_id=snapshot.tid,
        dirid=snapshot.dirid,
    )
    actual_ids = [s.id for s in verified_songs]
    matched = actual_ids == [p[0] for p in restore_pairs]

    latched_ut = 0
    saved_cat: list[PlaylistCatalogItem] = []
    if matched:
        latched_ut, saved_cat = await latch_cloud_update_time(
            client, db, snapshot.dirid, fallback=0
        )
        verified_metas = [TrackMeta.from_song(s) for s in verified_songs]
        db.save_playlist_state(
            dirid=snapshot.dirid,
            tid=snapshot.tid,
            title=snapshot.playlist_title,
            song_ids=actual_ids,
        )
        db.save_playlist_tracks_cache(
            dirid=snapshot.dirid,
            tid=snapshot.tid,
            title=snapshot.playlist_title,
            declared_total=verified_detail.total,
            tracks=[t.to_dict() for t in verified_metas],
            cloud_update_time=latched_ut,
        )

    return UndoSnapshotOutcome(
        ok=matched,
        snapshot_id=snapshot.snapshot_id,
        dirid=snapshot.dirid,
        playlist_title=snapshot.playlist_title,
        diff_note=diff_note,
        cloud_update_time=latched_ut,
        saved_catalog=saved_cat,
        message=(
            f"已将歌单「{snapshot.playlist_title}」还原至快照顺序并回读一致！"
            if matched
            else "回滚完成但云端回读不完全一致，请在 App 内核对。"
        ),
    )


async def refresh_missing_version_profiles(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> VersionBackfillOutcome:
    """Incrementally re-analyze ONLY cached AI profiles missing `detected_version`.

    Persists every batch immediately so interrupted runs never lose completed work,
    and records exact before -> after version label transitions for clear user visibility.
    """
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    provider_key = ai_provider.cache_key
    if provider_key.startswith("native_only"):
        raise ValueError("无 API Key 原生模式不支持 AI 版本识别补全，请切换至 Gemini 或 OpenAI 兼容引擎。")

    targets = db.list_natives_missing_version(provider_key)
    total = len(targets)
    if total == 0:
        return VersionBackfillOutcome(
            ok=True,
            provider_key=provider_key,
            updated_count=0,
            updated_song_ids=set(),
            remaining_missing=0,
            message="当前引擎下的已缓存曲目均已包含 AI 版本识别，无需补全。",
            changes=[],
            version_breakdown={},
        )

    old_profiles = db.get_profile_map([t.song_id for t in targets], provider_key)
    native_by_id = {t.song_id: t for t in targets}

    old_versions: dict[int, tuple[str, str]] = {}
    for nat in targets:
        old_prof = old_profiles.get(nat.song_id)
        old_ai_ver = old_prof.detected_version if old_prof else ""
        old_versions[nat.song_id] = detect_song_version(
            nat.title,
            subtitle=nat.subtitle,
            album=nat.album,
            singers=nat.singers,
            is_original=nat.is_original,
            ai_detected_version=old_ai_ver,
        )

    chunk_size = max(1, int(batch_size))
    updated_ids: set[int] = set()
    changes: list[dict[str, object]] = []
    version_breakdown: dict[str, int] = {}
    processed = 0

    for start in range(0, total, chunk_size):
        chunk = targets[start : start + chunk_size]
        end = start + len(chunk)
        if on_progress is not None:
            on_progress(
                processed,
                total,
                f"正在由 AI 识别第 {start + 1}~{end} / {total} 首曲目的精细版本（每批自动存盘）...",
            )
        refreshed_chunk = await ai_provider.enrich_profiles(chunk)
        db.upsert_profiles(refreshed_chunk, provider_key)

        for prof in refreshed_chunk:
            updated_ids.add(prof.song_id)
            nat = native_by_id.get(prof.song_id)
            if nat is None:
                continue
            new_code, new_label = detect_song_version(
                nat.title,
                subtitle=nat.subtitle,
                album=nat.album,
                singers=nat.singers,
                is_original=nat.is_original,
                ai_detected_version=prof.detected_version,
            )
            version_breakdown[new_label] = version_breakdown.get(new_label, 0) + 1
            old_code, old_label = old_versions.get(prof.song_id, ("original", "原唱"))
            if new_code != old_code:
                changes.append(
                    {
                        "song_id": nat.song_id,
                        "title": nat.title,
                        "singers": list(nat.singers) or ["未知歌手"],
                        "album": nat.album,
                        "cover_url": nat.cover_url,
                        "old_version_type": old_code,
                        "old_version_label": old_label,
                        "new_version_type": new_code,
                        "new_version_label": new_label,
                        "vibe_summary": prof.vibe_summary,
                    }
                )

        processed = end
        if on_progress is not None:
            on_progress(
                processed,
                total,
                f"已完成 {processed}/{total} 首（已实时保存至本地 SQLite）",
            )

    remaining = db.count_profiles_missing_version(provider_key)
    changed_cnt = len(changes)
    summary_msg = (
        f"已完成 {len(updated_ids)} 首曲目的 AI 细粒度版本识别，其中发现并纠正了 {changed_cnt} 首曲目的版本标签！"
        if changed_cnt > 0
        else f"已完成 {len(updated_ids)} 首曲目的 AI 细粒度版本复核，全部曲目标签均已确认准确！"
    )

    return VersionBackfillOutcome(
        ok=True,
        provider_key=provider_key,
        updated_count=len(updated_ids),
        updated_song_ids=updated_ids,
        remaining_missing=remaining,
        message=summary_msg,
        changes=changes,
        version_breakdown=version_breakdown,
    )


async def refresh_missing_embeddings(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> EmbeddingBackfillOutcome:
    """Fill missing semantic embedding vectors for cached AI profiles WITHOUT re-running LLM tagging."""
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    provider_key = ai_provider.cache_key
    emb_model = ai_provider.embedding_model_name
    if provider_key.startswith("native_only") or not emb_model:
        raise ValueError("当前引擎未配置语义向量模型（无 API Key 原生模式或未设置 Embedding 模型），无法补全语义向量。")

    targets = db.list_profiles_missing_embedding(provider_key)
    total = len(targets)
    if total == 0:
        return EmbeddingBackfillOutcome(
            ok=True,
            provider_key=provider_key,
            embedding_model=emb_model,
            updated_count=0,
            updated_song_ids=set(),
            remaining_missing=0,
            embedding_dim=0,
            message="当前引擎下的已缓存曲目均已包含语义向量，无需补全。",
        )

    chunk_size = max(1, int(batch_size))
    updated_ids: set[int] = set()
    emb_dim = 0
    processed = 0

    for start in range(0, total, chunk_size):
        chunk = targets[start : start + chunk_size]
        end = start + len(chunk)
        if on_progress is not None:
            on_progress(
                processed,
                total,
                f"正在为第 {start + 1}~{end} / {total} 首缓存曲目补全语义向量（不重跑大模型打标）...",
            )
        texts = [prof.embedding_input_text(nat) for prof, nat, _ver in chunk]
        vectors = await ai_provider.embed_texts(texts)
        if len(vectors) != len(chunk):
            raise RuntimeError(
                f"向量接口返回数量异常（期望 {len(chunk)} 条，实际 {len(vectors)} 条），已中止以避免残缺落盘。"
            )

        for (prof, _nat, expected_ver), vec in zip(chunk, vectors, strict=True):
            if not vec:
                continue
            applied = db.patch_missing_embedding_if_unchanged(
                prof.song_id,
                provider_key,
                expected_updated_at=expected_ver,
                embedding=vec,
                embedding_model=emb_model,
            )
            if applied:
                emb_dim = len(vec)
                updated_ids.add(prof.song_id)

        processed = end
        if on_progress is not None:
            on_progress(
                processed,
                total,
                f"已完成 {processed}/{total} 首（已实时保存至本地 SQLite）",
            )

    remaining = db.count_profiles_missing_embedding(provider_key)
    dim_label = f"{emb_dim} 维" if emb_dim > 0 else ""
    if remaining == 0 and updated_ids:
        summary_msg = f"已成功为 {len(updated_ids)} 首曲目补全 {dim_label}语义向量（{emb_model}），下次打开歌单即刻生效！"
    elif remaining == 0 and not updated_ids:
        summary_msg = "待补全曲目在执行期间已被外部更新或清理，当前缓存无缺失语义向量。"
    elif updated_ids:
        summary_msg = (
            f"已为 {len(updated_ids)} 首曲目补全 {dim_label}语义向量，但仍有 {remaining} 首未能获取有效向量，请稍后重试。"
        )
    else:
        summary_msg = f"向量接口未返回有效向量（仍有 {remaining} 首缺失），请检查 API 额度或网络连通性。"
    return EmbeddingBackfillOutcome(
        ok=remaining == 0,
        provider_key=provider_key,
        embedding_model=emb_model,
        updated_count=len(updated_ids),
        updated_song_ids=updated_ids,
        remaining_missing=remaining,
        embedding_dim=emb_dim,
        message=summary_msg,
    )
