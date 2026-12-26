"""Core playlist operations shared by CLI (`workflow.py`) and Web Studio (`web/`).

Centralizes:
- Native & AI feature enrichment with SQLite caching and degraded-fetch protection
- `(songnum, update_time)` fingerprint-skip cloud diff patrol
- Sync and undo confirmations are handled by services.writeback.
- Incremental backfill of legacy AI profiles missing `detected_version`
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar
from weakref import WeakKeyDictionary

from qqmusic_api.models.base import Song

from ..config import AIProviderMode, Settings
from ..domain import detect_song_version
from ..providers import (
    FeatureProvider,
    SongMusicProfile,
    SongNativeFeatures,
    close_provider_quietly,
    create_provider,
)
from ..providers.send_policy import LyricGate, reset_lyric_gate, set_lyric_gate
from ..qqmusic import SafeQQMusicClient
from ..qqmusic.client import validate_complete
from ..storage import SongCacheDB
from .models import (
    DiffPatrolResult,
    EmbeddingBackfillOutcome,
    PlaylistDiffItem,
    TrackMeta,
    VersionBackfillOutcome,
    compute_track_baseline_diff,
)
from .playlist_loader import backfill_missing_covers

ProgressCallback = Callable[[str, int, int, str], None]
_T = TypeVar("_T")


def _silence_unobserved_exception(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


@dataclass
class _InFlightCall(Generic[_T]):
    task: asyncio.Task[_T]
    waiters: int = 0


class _AsyncSingleflight:
    """Per-event-loop singleflight coalescer with waiter cancellation isolation."""

    def __init__(self) -> None:
        self._entries: dict[Hashable, _InFlightCall[Any]] = {}

    def in_flight_count(self) -> int:
        return len(self._entries)

    async def do(
        self,
        key: Hashable,
        factory: Callable[[], Awaitable[_T]],
    ) -> _T:
        entry = self._entries.get(key)
        if entry is None:

            async def _runner() -> _T:
                try:
                    return await factory()
                finally:
                    if self._entries.get(key) is entry:
                        self._entries.pop(key, None)

            entry = _InFlightCall(task=asyncio.create_task(_runner()))
            self._entries[key] = entry

        entry.waiters += 1
        try:
            return await asyncio.shield(entry.task)
        finally:
            entry.waiters -= 1
            if entry.waiters <= 0:
                if not entry.task.done():
                    entry.task.cancel()
                    if self._entries.get(key) is entry:
                        self._entries.pop(key, None)
                entry.task.add_done_callback(_silence_unobserved_exception)


_LOOP_SINGLEFLIGHTS: WeakKeyDictionary[asyncio.AbstractEventLoop, _AsyncSingleflight] = (
    WeakKeyDictionary()
)


def _get_loop_singleflight() -> _AsyncSingleflight:
    loop = asyncio.get_running_loop()
    sf = _LOOP_SINGLEFLIGHTS.get(loop)
    if sf is None:
        sf = _AsyncSingleflight()
        _LOOP_SINGLEFLIGHTS[loop] = sf
    return sf


def provider_inputs(songs: Sequence[SongNativeFeatures], include_lyric: bool) -> list[SongNativeFeatures]:
    return [s.model_copy(update={"lyric_snippet": s.lyric_snippet if include_lyric else "",
                                 "fetch_errors": []}) for s in songs]


def combined_lyric_gate(include_lyric: bool, gate: LyricGate | None) -> LyricGate:
    """Lyrics may leave only if allowed at start AND still allowed at the moment of each send."""
    def _gate() -> bool:
        allowed_now = True if gate is None else bool(gate())  # may raise OutboundCancelled
        return bool(include_lyric) and allowed_now

    return _gate


async def enrich_with_gate(
    provider: FeatureProvider,
    songs: Sequence[SongNativeFeatures],
    gate: LyricGate,
) -> list[SongMusicProfile]:
    """Run `provider.enrich_profiles` with `gate` re-checked before every actual send."""
    token = set_lyric_gate(gate)
    try:
        return await provider.enrich_profiles(songs)
    finally:
        reset_lyric_gate(token)


async def coalesce_ai_enrichment(
    *,
    missing_ai: Sequence[SongNativeFeatures],
    db: SongCacheDB,
    provider: FeatureProvider,
    include_lyric: bool,
    refresh_ai: bool = False,
    auth_scope: Hashable | None = None,
    provider_scope: Hashable | None = None,
    lyric_gate: LyricGate | None = None,
    close_after: bool = False,
) -> list[SongMusicProfile]:
    """Coalesce identical in-flight AI profile enrichment calls scoped by DB, auth, source, and policy.

    With `close_after=True` the provider's lifetime is owned here: the shared task that
    actually uses it closes it when done; a caller whose provider was never used (it joined
    an existing task, or the task never started) closes its own provider.
    """
    if not missing_ai:
        if close_after:
            await close_provider_quietly(provider)
        return []
    db_scope = str(db.db_path.resolve())
    effective_auth = auth_scope if auth_scope is not None else db.session()
    effective_provider = provider_scope if provider_scope is not None else id(provider)
    key = (
        "ai_profiles",
        db_scope,
        effective_auth,
        effective_provider,
        provider.cache_key,
        bool(include_lyric),
        bool(refresh_ai),
        tuple(int(s.song_id) for s in missing_ai),
    )
    sanitized = provider_inputs(missing_ai, include_lyric)
    gate = combined_lyric_gate(include_lyric, lyric_gate)
    sf = _get_loop_singleflight()
    started = False

    async def _run() -> list[SongMusicProfile]:
        nonlocal started
        started = True
        try:
            return await enrich_with_gate(provider, sanitized, gate)
        finally:
            if close_after:
                await close_provider_quietly(provider)

    try:
        return await sf.do(key, _run)
    finally:
        if close_after and not started:
            await close_provider_quietly(provider)


async def enrich_playlist_tracks(
    *,
    songs: Sequence[Song],
    tracks: Sequence[TrackMeta],
    db: SongCacheDB,
    provider: FeatureProvider | None = None,
    fetch_native_fn: Callable[[Song], object],
    include_lyric: bool = True,
    refresh_native: bool = False,
    refresh_ai: bool = False,
    on_progress: ProgressCallback | None = None,
    auth_scope: Hashable | None = None,
    source_scope: Hashable | None = None,
    provider_scope: Hashable | None = None,
    lyric_gate: LyricGate | None = None,
    close_provider: bool = False,
    provider_key: str | None = None,
    provider_factory: Callable[[], FeatureProvider] | None = None,
) -> tuple[list[SongNativeFeatures], list[SongMusicProfile], int, int, int]:
    """Resolve native signals & AI profiles for `songs` using SQLite cache + degraded-fetch protection.

    Coalesces concurrent identical in-flight native/AI fetches strictly scoped by
    `(db_path, auth_scope, source_scope, include_lyric, refresh_flag, track_identity)`
    so different credentials, sources, or lyric policies are never mixed and cancelling
    one waiter never aborts other waiters.

    When `provider` is omitted and `provider_factory` + `provider_key` are supplied, the
    SDK client is created lazily ONLY if at least one track misses the SQLite AI cache.

    Returns `(ordered_natives, ordered_profiles, native_cache_hits, ai_cache_hits, degraded_native_count)`.
    """
    if provider is None and (provider_factory is None or not provider_key):
        raise ValueError("Either `provider` or (`provider_key` + `provider_factory`) is required.")
    # With `close_provider=True` (or a lazily created provider) the provider is closed here
    # unless handed to the shared AI task.
    active_provider = provider
    should_close = close_provider
    handed_off = False
    try:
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
        db_scope = str(db.db_path.resolve())
        effective_auth = auth_scope if auth_scope is not None else db.session()
        effective_source = source_scope if source_scope is not None else id(fetch_native_fn)

        if missing_native_songs:
            preserved = db.get_native_map(song_ids) if refresh_native and not include_lyric else {}
            sf = _get_loop_singleflight()
            total_missing = len(missing_native_songs)
            for idx, s in enumerate(missing_native_songs, start=1):
                if on_progress is not None:
                    on_progress("fetching_native", idx, total_missing, f"限速拉取原生信号 ({idx}/{total_missing}): {s.name}")

                if not refresh_native:
                    fresh_cached = db.get_native_map([s.id]).get(s.id)
                    if fresh_cached is not None:
                        native_map[s.id] = fresh_cached
                        continue

                native_key = (
                    "native",
                    db_scope,
                    effective_auth,
                    effective_source,
                    bool(include_lyric),
                    bool(refresh_native),
                    int(s.id),
                    int(getattr(s, "type", 0) or 0),
                    str(getattr(s, "mid", "") or ""),
                )
                feat = await sf.do(native_key, lambda song=s: fetch_native_fn(song))  # type: ignore[arg-type,misc]
                native_map[s.id] = feat
                if feat.fetch_degraded:
                    degraded_count += 1
                else:
                    if s.id in preserved:
                        feat = feat.model_copy(update={"lyric_snippet": preserved[s.id].lyric_snippet})
                        native_map[s.id] = feat
                    db.upsert_native([feat])

        ordered_natives = [native_map[s.id] for s in songs]

        # Backfill missing cover_url for songs cached prior to cover_url support (0 extra API calls)
        backfill_missing_covers(tracks, ordered_natives, db, native_map=native_map)

        effective_provider_key = provider_key or (active_provider.cache_key if active_provider is not None else "")
        profile_map = {} if refresh_ai else db.get_profile_map(song_ids, effective_provider_key)
        missing_ai = [
            native_map[sid]
            for sid in dict.fromkeys(song_ids)
            if sid not in profile_map
        ]
        ai_hits = sum(1 for s in songs if s.id in profile_map)

        if missing_ai:
            if active_provider is None:
                assert provider_factory is not None
                active_provider = provider_factory()
                should_close = True
                effective_provider_key = active_provider.cache_key
            if on_progress is not None:
                on_progress(
                    "analyzing_ai",
                    0,
                    len(missing_ai),
                    f"正在调用 {effective_provider_key} 为 {len(missing_ai)} 首歌生成乐评画像与向量...",
                )
            handed_off = should_close
            new_profiles = await coalesce_ai_enrichment(
                close_after=should_close,
                missing_ai=missing_ai,
                db=db,
                provider=active_provider,
                include_lyric=include_lyric,
                refresh_ai=refresh_ai,
                auth_scope=effective_auth,
                provider_scope=provider_scope,
                lyric_gate=lyric_gate,
            )
            cacheable_profiles = [
                p for p in new_profiles if not native_map[p.song_id].fetch_degraded
            ]
            db.upsert_profiles(cacheable_profiles, effective_provider_key)
            for p in new_profiles:
                profile_map[p.song_id] = p

        ordered_profiles = [profile_map[s.id] for s in songs]
        return ordered_natives, ordered_profiles, native_hits, ai_hits, degraded_count

    finally:
        if should_close and not handed_off:
            await close_provider_quietly(active_provider)


def ordered_identity(tid: int, pairs: Sequence[tuple[int, int]]) -> tuple[int, tuple[tuple[int, int, int], ...]]:
    """Playlist identity used for invalidation: tid + ordered (song_id, song_type, occurrence).

    Comparing IDs alone misses a swap of the same ID with different types, e.g. (1,0)<->(1,1).
    """
    seen: dict[tuple[int, int], int] = {}
    items: list[tuple[int, int, int]] = []
    for sid, stype in pairs:
        key = (int(sid), int(stype or 0))
        seen[key] = seen.get(key, 0) + 1
        items.append((*key, seen[key]))
    return int(tid), tuple(items)


async def patrol_playlists_diff(
    client: SafeQQMusicClient,
    db: SongCacheDB,
    *,
    session: tuple[int,int] | None = None,
    active_dirid: int | None = None,
    loaded_song_ids_by_dirid: dict[int, list[int]] | None = None,
    loaded_identity_by_dirid: dict[int, tuple] | None = None,
) -> DiffPatrolResult:
    """Patrol tracked playlists (and optional `active_dirid`) with `(songnum, update_time)` fingerprint skip.

    Used by BOTH Web `/api/diff` and CLI `qmss diff`. Loaded contexts are compared by
    `ordered_identity` (preferred) or, for legacy callers, by song IDs only.
    """
    session = session or db.session()
    db.check_session(session)
    tracked_map = db.list_playlist_states()
    cached_tracks_map = db.load_all_playlist_tracks_cache()
    loaded_ids = loaded_song_ids_by_dirid or {}
    loaded_idents = loaded_identity_by_dirid or {}

    def _loaded_differs(dirid: int, tid: int, pairs: Sequence[tuple[int, int]]) -> bool:
        if dirid in loaded_idents:
            return loaded_idents[dirid] != ordered_identity(tid, pairs)
        if dirid in loaded_ids:
            return loaded_ids[dirid] != [sid for sid, _ in pairs]
        return False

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
            and cached.tid == pl.id
            and cached.declared_total == len(cached.tracks)
            and cached.cloud_update_time > 0
            and pl.update_time > 0
            and cached.cloud_update_time == pl.update_time
            and len(cached.tracks) == pl.songnum
        )

        if fingerprint_unchanged:
            skipped_unchanged += 1
            cur_pairs = [
                (int(t["song_id"]), int(t.get("song_type", 0))) for t in cached.tracks
            ]
            cur_titles = [str(t.get("title", "")) for t in cached.tracks]
        else:
            detail_resp, current_songs = await client.get_playlist_all_songs(
                songlist_id=pl.id,
                dirid=pl.dirid,
            )
            validate_complete(detail_resp.total, current_songs)
            fetched_changed += 1
            track_metas = [TrackMeta.from_song(s) for s in current_songs]
            fresh_tracks_by_dirid[dirid] = (
                pl.id,
                pl.title,
                detail_resp.total,
                pl.update_time,
                track_metas,
            )
            cur_pairs = [(s.id, s.type) for s in current_songs]
            cur_titles = [s.name for s in current_songs]

            if dirid == active_dirid:
                if dirid in loaded_idents or dirid in loaded_ids:
                    active_changed = _loaded_differs(dirid, pl.id, cur_pairs)
                elif cached is not None:
                    cached_pairs = [
                        (int(t["song_id"]), int(t.get("song_type", 0))) for t in cached.tracks
                    ]
                    active_changed = ordered_identity(cached.tid, cached_pairs) != ordered_identity(
                        pl.id, cur_pairs
                    )

        saved = tracked_map.get(dirid)
        if saved is not None and saved.tid == pl.id:
            added_cnt, removed_cnt, added_indices, _ambig, order_drifted = compute_track_baseline_diff(
                cur_pairs,
                saved.song_ids,
                saved.song_pairs,
            )
            added = [cur_titles[i] for i in added_indices]
            diffs.append(
                PlaylistDiffItem(
                    dirid=dirid,
                    tid=pl.id,
                    title=pl.title,
                    total=len(cur_pairs),
                    added_count=added_cnt,
                    added_titles=added[:5],
                    removed_count=removed_cnt,
                    order_drifted=order_drifted,
                )
            )

    with db.atomic(session):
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
            if _loaded_differs(dirid, tid, [(t.song_id, t.song_type) for t in track_metas]):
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


async def _refresh_missing_version_profiles_impl(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
    lyric_gate: LyricGate | None = None,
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
        refreshed_chunk = await enrich_with_gate(
            ai_provider,
            provider_inputs(chunk, settings.include_lyric),
            combined_lyric_gate(settings.include_lyric, lyric_gate),
        )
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


async def _refresh_missing_embeddings_impl(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
    lyric_gate: LyricGate | None = None,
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
        token = set_lyric_gate(combined_lyric_gate(settings.include_lyric, lyric_gate))
        try:
            vectors = await ai_provider.embed_texts(texts)
        finally:
            reset_lyric_gate(token)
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


async def refresh_missing_version_profiles(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
    lyric_gate: LyricGate | None = None,
) -> VersionBackfillOutcome:
    """Public entry; closes the provider afterwards when it was created here."""
    owned = provider is None
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    try:
        return await _refresh_missing_version_profiles_impl(
            settings,
            db,
            override_mode=override_mode,
            provider=ai_provider,
            batch_size=batch_size,
            on_progress=on_progress,
            lyric_gate=lyric_gate,
        )
    finally:
        if owned:
            await close_provider_quietly(ai_provider)


async def refresh_missing_embeddings(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
    lyric_gate: LyricGate | None = None,
) -> EmbeddingBackfillOutcome:
    """Public entry; closes the provider afterwards when it was created here."""
    owned = provider is None
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    try:
        return await _refresh_missing_embeddings_impl(
            settings,
            db,
            override_mode=override_mode,
            provider=ai_provider,
            batch_size=batch_size,
            on_progress=on_progress,
            lyric_gate=lyric_gate,
        )
    finally:
        if owned:
            await close_provider_quietly(ai_provider)
