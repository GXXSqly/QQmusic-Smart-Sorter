"""Core playlist operations shared by CLI (`workflow.py`) and Web Studio (`web/`).

Centralizes:
- Native & AI feature enrichment with SQLite caching and degraded-fetch protection
- `(songnum, update_time)` fingerprint-skip cloud diff patrol
- Sync and undo confirmations are handled by services.writeback.
- Incremental backfill of legacy AI profiles missing `detected_version`
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Hashable, Sequence
from contextlib import contextmanager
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
from ..providers.prompts import VALID_AI_DETECTED_VERSIONS
from ..providers.send_policy import LyricGate, OutboundCancelled, reset_lyric_gate, set_lyric_gate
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
    consumers: dict[object, LyricGate] | None = None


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
        *,
        consumers: dict[object, LyricGate] | None = None,
        consumer: LyricGate | None = None,
    ) -> _T:
        entry = self._entries.get(key)
        if entry is None:

            async def _runner() -> _T:
                try:
                    return await factory()
                finally:
                    if self._entries.get(key) is entry:
                        self._entries.pop(key, None)

            entry = _InFlightCall(task=asyncio.create_task(_runner()), consumers=consumers)
            self._entries[key] = entry

        ticket = object()
        if consumer is not None:
            assert entry.consumers is not None
            entry.consumers[ticket] = consumer
        entry.waiters += 1
        try:
            return await asyncio.shield(entry.task)
        finally:
            if entry.consumers is not None:
                entry.consumers.pop(ticket, None)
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
    *,
    versions_only: bool = False,
) -> list[SongMusicProfile]:
    """Run `provider.enrich_profiles` with `gate` re-checked before every actual send."""
    token = set_lyric_gate(gate)
    try:
        inputs = provider_inputs(songs, gate())
        if versions_only and isinstance(provider, FeatureProvider):
            return await provider.analyze_songs(inputs)
        return await provider.enrich_profiles(inputs)
    finally:
        reset_lyric_gate(token)


@contextmanager
def checked_cache_update(db, gate, versions, ids, is_current=None):
    """Validate the original inputs and authorization in the same short write transaction."""
    check = getattr(gate, "in_transaction", None)
    if gate and check is None:
        gate()
    with db.atomic():
        if check:
            check(db)
        if is_current and not is_current():
            raise OutboundCancelled("加载请求已失效。")
        check_native_versions(db, versions, ids)
        yield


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
    versions: dict[int, str] | None = None,
    is_current: Callable[[], bool] | None = None,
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
    sanitized = provider_inputs(missing_ai, include_lyric)
    ids = [s.song_id for s in sanitized]
    if versions is None:
        versions = db.native_versions(ids)
    key = (
        "ai_profiles",
        db_scope,
        effective_auth,
        effective_provider,
        provider.cache_key,
        bool(include_lyric),
        bool(refresh_ai),
        tuple((versions.get(s.song_id), hashlib.sha256(s.model_dump_json().encode()).digest()) for s in sanitized),
    )

    # The first task owns the SDK, but any still-authorized waiter can keep it alive.
    consumers: dict[object, LyricGate] = {}

    def consumer():
        if is_current and not is_current():
            raise OutboundCancelled("加载请求已失效。")
        return lyric_gate() if lyric_gate else True

    def current_input():
        permissions = []
        for check in consumers.values():
            try:
                permissions.append(check())
            except OutboundCancelled:
                continue
        if not permissions:
            raise OutboundCancelled("没有仍有效的分析请求，已停止发送。")
        allowed = all(permissions)
        # A first waiter can be cancelled and close its DB while the shared task continues.
        with SongCacheDB(db.db_path) as current:
            check_native_versions(current, versions, ids)
        return allowed

    gate = combined_lyric_gate(include_lyric, current_input)
    sf = _get_loop_singleflight()
    started = False

    async def _run() -> list[SongMusicProfile]:
        nonlocal started
        started = True
        try:
            # The shared task owns all batches. Each batch must have unique IDs
            # because providers identify responses by ID alone.
            layers: list[list[int]] = []
            counts: dict[int, int] = {}
            for pos, native in enumerate(sanitized):
                level = counts.get(native.song_id, 0)
                if level == len(layers):
                    layers.append([])
                layers[level].append(pos)
                counts[native.song_id] = level + 1
            results: dict[int, SongMusicProfile] = {}
            for layer in layers:
                batch = [sanitized[i] for i in layer]
                profiles = await enrich_with_gate(provider, batch, gate)
                by_id = {p.song_id: p for p in profiles}
                for i in layer:
                    results[i] = by_id[sanitized[i].song_id]
            return [results[i] for i in range(len(sanitized))]
        finally:
            if close_after:
                await close_provider_quietly(provider)

    try:
        return await sf.do(key, _run, consumers=consumers, consumer=consumer)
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
    input_versions: dict[int, str] | None = None,
    is_current: Callable[[], bool] | None = None,
    provider_key: str | None = None,
    provider_factory: Callable[[], FeatureProvider] | None = None,
) -> tuple[list[SongNativeFeatures], list[SongMusicProfile], int, int, int]:
    """Resolve native signals & AI profiles for `songs` using SQLite cache + degraded-fetch protection.

    Coalesces concurrent identical in-flight native/AI fetches strictly scoped by
    `(db_path, auth_scope, source_scope, include_lyric, refresh_flag, track_identity)`
    so different credentials, sources, or lyric policies are never mixed and cancelling
    one waiter never aborts other waiters.

    Privacy: the lyric gate is installed for the WHOLE task, so it is re-checked before every
    lyric fetch as well as before every AI send (see `providers.send_policy`).

    Same song ID with different types (e.g. studio vs. live): those tracks are fetched and
    analysed per `(song_id, song_type)` and never read from / written to the single-ID cache,
    so every position gets its own features. Other tracks keep the shared cache.

    When `provider` is omitted and `provider_factory` + `provider_key` are supplied, the
    SDK client is created lazily ONLY if at least one track misses the SQLite AI cache.

    Returns `(ordered_natives, ordered_profiles, native_cache_hits, ai_cache_hits, degraded_native_count)`.
    """
    if provider is None and (provider_factory is None or not provider_key):
        raise ValueError("Either `provider` or (`provider_key` + `provider_factory`) is required.")
    active_provider = provider
    should_close = close_provider
    handed_off = False
    gate = combined_lyric_gate(include_lyric, lyric_gate)
    gate_token = set_lyric_gate(gate)
    try:
        types_by_id: dict[int, set[int]] = {}
        for s in songs:
            types_by_id.setdefault(int(s.id), set()).add(int(getattr(s, "type", 0) or 0))
        covers = {t.song_id: t.cover_url for t in tracks if t.cover_url}
        with db.atomic():
            cached = db.get_native_map(list(types_by_id))
            # Fill existing rows before yielding. Identical concurrent readers see the same generation.
            if not refresh_native:
                fill = [t for t in tracks if t.song_id in cached and types_by_id[t.song_id] == {t.song_type}
                        and cached[t.song_id].song_type == t.song_type]
                backfill_missing_covers(fill, [cached[t.song_id] for t in fill], db, native_map=cached)
            inputs = db.native_versions(types_by_id)
        ambiguous_ids = {
            sid for sid, kinds in types_by_id.items()
            if len(kinds) > 1 or (sid in cached and cached[sid].song_type not in kinds)
        }

        def key_of(s) -> Hashable:
            sid = int(s.id)
            return (sid, int(getattr(s, "type", 0) or 0)) if sid in ambiguous_ids else sid

        shared_ids = [int(s.id) for s in songs if int(s.id) not in ambiguous_ids]
        native_map: dict[Hashable, SongNativeFeatures] = (
            {} if refresh_native else {sid: cached[sid] for sid in shared_ids if sid in cached}
        )

        seen_missing: set[Hashable] = set()
        missing_native_songs: list[Song] = []
        for s in songs:
            k = key_of(s)
            if k not in native_map and k not in seen_missing:
                seen_missing.add(k)
                missing_native_songs.append(s)

        native_hits = sum(1 for s in songs if key_of(s) in native_map)
        degraded_count = 0
        db_scope = str(db.db_path.resolve())
        effective_auth = auth_scope if auth_scope is not None else db.session()
        effective_source = source_scope if source_scope is not None else id(fetch_native_fn)

        if missing_native_songs:
            preserved = cached if refresh_native and not gate() else {}
            sf = _get_loop_singleflight()
            total_missing = len(missing_native_songs)
            for idx, s in enumerate(missing_native_songs, start=1):
                k = key_of(s)
                shared = k == int(s.id)
                if on_progress is not None:
                    on_progress("fetching_native", idx, total_missing, f"限速拉取原生信号 ({idx}/{total_missing}): {s.name}")

                if shared and not refresh_native:
                    with db.atomic():
                        fresh_cached = db.get_native_map([s.id]).get(s.id)
                        fresh_version = db.native_versions([s.id])
                    if fresh_cached is not None and fresh_cached.song_type == int(getattr(s, "type", 0) or 0):
                        inputs.update(fresh_version)
                        native_map[k] = fresh_cached
                        continue

                native_key = (
                    "native",
                    inputs.get(s.id),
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
                if feat.song_type != int(getattr(s, "type", 0) or 0):
                    feat = feat.model_copy(update={"song_type": int(getattr(s, "type", 0) or 0)})
                if not feat.cover_url and s.id in covers and s.id not in ambiguous_ids:
                    feat = feat.model_copy(update={"cover_url": covers[s.id]})
                native_map[k] = feat
                if feat.fetch_degraded:
                    degraded_count += 1
                elif shared:
                    if s.id in preserved:
                        feat = feat.model_copy(update={"lyric_snippet": preserved[s.id].lyric_snippet})
                        native_map[k] = feat
                    with checked_cache_update(db, lyric_gate, inputs, [s.id] if s.id in inputs else [], is_current):
                        owner = db.get_native_map([s.id]).get(s.id)
                        if owner is None or owner.song_type == feat.song_type:
                            if owner is None or (refresh_native and s.id in inputs):
                                db.upsert_native([feat])
                            else:
                                native_map[k] = owner
                            inputs.update(db.native_versions([s.id]))
                        else:
                            # Another cold load claimed this ID during the network wait.
                            ambiguous_ids.add(int(s.id))
                            native_map[key_of(s)] = native_map.pop(k)

        shared_ids = [sid for sid in shared_ids if sid not in ambiguous_ids]
        ordered_natives = [native_map[key_of(s)] for s in songs]

        if len(tracks) == len(songs):
            for i, s in enumerate(songs):
                if int(s.id) in ambiguous_ids and not ordered_natives[i].cover_url and tracks[i].cover_url:
                    ordered_natives[i] = ordered_natives[i].model_copy(update={"cover_url": tracks[i].cover_url})
                    native_map[key_of(s)] = ordered_natives[i]

        effective_provider_key = provider_key or (active_provider.cache_key if active_provider is not None else "")
        with db.atomic():
            check_native_versions(db, inputs, shared_ids)
            versions = db.native_versions(types_by_id)
            if input_versions is not None:
                input_versions.update(versions)
            owners = db.get_native_map(shared_ids)
            matched = [sid for sid in shared_ids if sid in owners and owners[sid].song_type == native_map[sid].song_type]
            cached_profiles = {} if refresh_ai else db.get_profile_map(matched, effective_provider_key)
        profile_map: dict[Hashable, SongMusicProfile] = dict(cached_profiles)
        missing_keys = [k for k in dict.fromkeys(key_of(s) for s in songs) if k not in profile_map]
        ai_hits = sum(1 for s in songs if key_of(s) in profile_map)

        if missing_keys:
            if active_provider is None:
                assert provider_factory is not None
                active_provider = provider_factory()
                should_close = True
                effective_provider_key = active_provider.cache_key
            if on_progress is not None:
                on_progress(
                    "analyzing_ai",
                    0,
                    len(missing_keys),
                    f"正在调用 {effective_provider_key} 为 {len(missing_keys)} 首歌生成乐评画像与向量...",
                )
            handed_off = should_close
            new_profiles = await coalesce_ai_enrichment(
                close_after=should_close,
                is_current=is_current,
                versions=versions,
                missing_ai=[native_map[k] for k in missing_keys],
                db=db,
                provider=active_provider,
                include_lyric=include_lyric,
                refresh_ai=refresh_ai,
                auth_scope=effective_auth,
                provider_scope=provider_scope,
                lyric_gate=lyric_gate,
            )
            profile_map.update(zip(missing_keys, new_profiles, strict=True))
            with checked_cache_update(db, lyric_gate, versions, types_by_id, is_current):
                owners = db.get_native_map(shared_ids)
                db.upsert_profiles([
                    profile_map[k] for k in missing_keys
                    if k in owners and owners[k].song_type == native_map[k].song_type
                    and not native_map[k].fetch_degraded
                ], effective_provider_key)

        ordered_profiles = [profile_map[key_of(s)] for s in songs]
        return ordered_natives, ordered_profiles, native_hits, ai_hits, degraded_count

    finally:
        reset_lyric_gate(gate_token)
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
    with db.atomic(session):
        revs_before = db.playlist_revisions()
        tracked_map = db.list_playlist_states()
        cached_tracks_map = db.load_all_playlist_tracks_cache()
        stale = {d for d in cached_tracks_map if db.tracks_stale(d)}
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
    memory_stale: set[int] = set()

    target_dirids = sorted(
        set(tracked_map.keys())
        | ({active_dirid} if active_dirid is not None and active_dirid in pl_by_dirid else set())
    )

    diffs: list[PlaylistDiffItem] = []
    fresh_tracks_by_dirid: dict[int, tuple[int, str, int, int, list[TrackMeta]]] = {}
    fetched_changed = 0
    skipped_unchanged = 0
    missing = (set(tracked_map) | set(cached_tracks_map) | set(loaded_ids) | set(loaded_idents)) - pl_by_dirid.keys()
    active_changed = active_dirid is not None and active_dirid not in pl_by_dirid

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
            and dirid not in stale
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
            # Cloud unchanged, but the in-memory preview may still be older than the stored list.
            if _loaded_differs(dirid, cached.tid, cur_pairs):
                memory_stale.add(dirid)
                if dirid == active_dirid:
                    active_changed = True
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
        # Catalog replacement may itself invalidate rows. Discard the whole stale
        # response before mutating any table, including its obsolete diff counts.
        current = db.playlist_revisions()
        if current != revs_before:
            changed = {d for d in current if current[d] != revs_before.get(d)}
            return DiffPatrolResult(
                saved_catalog=db.load_playlist_catalog(), diffs=[], changed_dirids=changed,
                invalidated_dirids=set(), fetched_count=fetched_changed,
                skipped_count=skipped_unchanged, active_changed=active_dirid in changed,
                stale=True,
            )
        db.save_playlist_catalog(
            [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid]
        )
        saved_catalog = db.load_playlist_catalog()

        changed_dirids: set[int] = set(memory_stale)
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

        invalidated_dirids = missing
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
                db.mark_tracks_stale(pl.dirid)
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


def check_native_versions(db, expected, ids):
    ids = list(ids)
    if db.native_versions(ids) != {i: expected[i] for i in ids if i in expected}:
        raise OutboundCancelled("歌曲缓存已改变，已丢弃过期分析，请重新加载。")


def _check_membership(db, ids, account_only):
    if account_only and not set(ids).issubset(db.get_active_account_song_ids()):
        raise OutboundCancelled("账号关联曲目已变化，请刷新曲库并重新确认。")


def _batch_gate(db, versions, ids, gate, account_only):
    def check():
        allowed = gate() if gate else True
        with db.atomic():
            _check_membership(db, ids, account_only)
            check_native_versions(db, versions, ids)
        return allowed

    return check


async def _refresh_missing_version_profiles_impl(
    settings: Settings,
    db: SongCacheDB,
    *,
    override_mode: AIProviderMode | None = None,
    provider: FeatureProvider | None = None,
    batch_size: int = 12,
    on_progress: Callable[[int, int, str], None] | None = None,
    lyric_gate: LyricGate | None = None,
    account_only: bool = False,
    selection: Callable[[SongCacheDB, str], set[int]] | None = None,
) -> VersionBackfillOutcome:
    """Incrementally re-analyze ONLY cached AI profiles missing `detected_version`.

    Persists every batch immediately so interrupted runs never lose completed work,
    and records exact before -> after version label transitions for clear user visibility.
    """
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    provider_key = ai_provider.cache_key
    if provider_key.startswith("native_only"):
        raise ValueError("无 API Key 原生模式不支持 AI 版本识别补全，请切换至 Gemini 或 OpenAI 兼容引擎。")

    with db.atomic():
        session = db.session()
        allowed = selection(db, provider_key) if selection else None
        privacy = db.lyric_privacy()
        targets = db.list_natives_missing_version(provider_key)
        if allowed is not None:
            targets = [n for n in targets if n.song_id in allowed]
        versions = db.native_versions(t.song_id for t in targets)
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
        present = db.native_versions(n.song_id for n in chunk)
        chunk = [n for n in chunk if n.song_id in present]
        if not chunk:
            continue
        batch_gate = _batch_gate(db, versions, [n.song_id for n in chunk], lyric_gate, account_only)
        refreshed_chunk = await enrich_with_gate(
            ai_provider,
            provider_inputs(chunk, settings.include_lyric),
            combined_lyric_gate(settings.include_lyric, batch_gate),
            versions_only=True,
        )
        if lyric_gate:
            lyric_gate()
        with db.atomic(session):
            if privacy != db.lyric_privacy() or not settings.config_current():
                raise OutboundCancelled()
            _check_membership(db, [n.song_id for n in chunk], account_only)
            check_native_versions(db, versions, [n.song_id for n in chunk])
            # Version repair is a field patch, never a replacement analysis.
            requested = {n.song_id for n in chunk}
            refreshed_chunk = [
                p for p in refreshed_chunk
                if p.song_id in requested
                and p.detected_version in VALID_AI_DETECTED_VERSIONS
                and not p.provider_tag.endswith(":fallback")
                and not p.provider_tag.startswith("native_only")
                and db.patch_missing_version(p.song_id, provider_key, p.detected_version)
            ]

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

    remaining = (db.count_profiles_missing_version(provider_key) if allowed is None
                 else sum(r[3] for r in db.backfill_rows(provider_key, allowed)))
    changed_cnt = len(changes)
    summary_msg = f"已补全 {len(updated_ids)} 首的版本标签，其中 {changed_cnt} 首与原判断不同，仍缺 {remaining} 首。"
    if remaining:
        summary_msg += "未取得有效结果的曲目保留原画像，可稍后重试。"

    return VersionBackfillOutcome(
        ok=remaining == 0,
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
    account_only: bool = False,
    selection: Callable[[SongCacheDB, str], set[int]] | None = None,
) -> EmbeddingBackfillOutcome:
    """Fill missing semantic embedding vectors for cached AI profiles WITHOUT re-running LLM tagging."""
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    provider_key = ai_provider.cache_key
    emb_model = ai_provider.embedding_model_name
    if provider_key.startswith("native_only") or not emb_model:
        raise ValueError("当前引擎未配置语义向量模型（无 API Key 原生模式或未设置 Embedding 模型），无法补全语义向量。")

    with db.atomic():
        session = db.session()
        allowed = selection(db, provider_key) if selection else None
        privacy = db.lyric_privacy()
        targets = db.list_profiles_missing_embedding(provider_key)
        targets = [row for row in targets if row[1] and (allowed is None or row[1].song_id in allowed)]
        versions = db.native_versions(n.song_id for _, n, _ in targets)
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
        present = db.native_versions(n.song_id for _, n, _ in chunk)
        chunk = [item for item in chunk if item[1].song_id in present]
        if not chunk:
            continue
        batch_gate = _batch_gate(db, versions, [n.song_id for _, n, _ in chunk], lyric_gate, account_only)
        texts = [prof.embedding_input_text(nat) for prof, nat, _ver in chunk]
        batch_gate()
        token = set_lyric_gate(combined_lyric_gate(settings.include_lyric, batch_gate))
        try:
            vectors = await ai_provider.embed_texts(texts)
        finally:
            reset_lyric_gate(token)
        if len(vectors) != len(chunk):
            raise RuntimeError(
                f"向量接口返回数量异常（期望 {len(chunk)} 条，实际 {len(vectors)} 条），已中止以避免残缺落盘。"
            )

        if lyric_gate:
            lyric_gate()
        with db.atomic(session):
            if privacy != db.lyric_privacy() or not settings.config_current():
                raise OutboundCancelled()
            # A deleted track is skipped independently. A replacement invalidates
            # the task before it can patch a new row with an old embedding.
            current = db.native_versions(n.song_id for _, n, _ in chunk)
            _check_membership(db, current, account_only)
            if any(versions.get(i) != v for i, v in current.items()):
                raise OutboundCancelled("歌曲已重建，请重新补全。")
            for (prof, _nat, expected_ver), vec in zip(chunk, vectors, strict=True):
                if not vec or prof.song_id not in current:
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

    remaining = (db.count_profiles_missing_embedding(provider_key) if allowed is None
                 else sum(r[4] for r in db.backfill_rows(provider_key, allowed)))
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
    account_only: bool = False,
    selection: Callable[[SongCacheDB, str], set[int]] | None = None,
) -> VersionBackfillOutcome:
    """Public entry; closes the provider afterwards when it was created here."""
    from .privacy import shared_lyric_gate
    lyric_gate = combined_lyric_gate(settings.include_lyric, lyric_gate) if lyric_gate else shared_lyric_gate(
        db.db_path, settings.include_lyric, session=db.session(), extra=settings.config_current
    )
    lyric_gate()
    owned = provider is None
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    try:
        return await _refresh_missing_version_profiles_impl(
            settings,
            db,
            override_mode=override_mode,
            provider=ai_provider,
            selection=selection,
            account_only=account_only,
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
    account_only: bool = False,
    selection: Callable[[SongCacheDB, str], set[int]] | None = None,
) -> EmbeddingBackfillOutcome:
    """Public entry; closes the provider afterwards when it was created here."""
    from .privacy import shared_lyric_gate
    lyric_gate = combined_lyric_gate(settings.include_lyric, lyric_gate) if lyric_gate else shared_lyric_gate(
        db.db_path, settings.include_lyric, session=db.session(), extra=settings.config_current
    )
    lyric_gate()
    owned = provider is None
    ai_provider = provider or create_provider(settings, override_mode=override_mode)
    try:
        return await _refresh_missing_embeddings_impl(
            settings,
            db,
            override_mode=override_mode,
            provider=ai_provider,
            selection=selection,
            account_only=account_only,
            batch_size=batch_size,
            on_progress=on_progress,
            lyric_gate=lyric_gate,
        )
    finally:
        if owned:
            await close_provider_quietly(ai_provider)
