"""Playlist catalog, fingerprint diff patrol, and loading/enrichment routes."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from qqmusic_api.models.base import Song

from ...config import AIProviderMode
from ...domain import PlaylistSafetyError
from ...providers import (
    OutboundCancelled,
    SongNativeFeatures,
    create_provider,
    format_safe_upstream_error,
    provider_cache_key,
)
from ...qqmusic import SafeQQMusicClient
from ...qqmusic.client import validate_complete
from ...services import (
    DEMO_PROVIDER_KEY,
    TrackMeta,
    backfill_missing_covers,
    build_loaded_playlist_context,
    default_sort_mode_for_context,
    enrich_playlist_tracks,
    format_provider_chip_text,
    get_or_compute_sort,
    patrol_demo_playlists_diff,
    patrol_playlists_diff,
    update_context_baseline,
)
from ...services.playlist_service import checked_cache_update, coalesce_ai_enrichment, ordered_identity
from ...storage import PlaylistCatalogItem, SongCacheDB
from ..schemas import DiffPatrolRequest, LoadPlaylistRequest
from ..serializers import confirmable_preview, serialize_catalog_items
from ..state import LoadProgressState, StudioState


def build_playlists_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["playlists"])
    db_path = state.db_path

    def engine_view(session, policy=None):
        cfg = state.settings
        if policy is None:
            with SongCacheDB(db_path) as db, db.read_atomic(session):
                policy = db.lyric_privacy()
        return {
            "version": state.page_version(session, 0, 0, ("engine", cfg.model_dump_json(), policy)),
            "default_provider": cfg.ai_provider.value,
            "provider_chip": format_provider_chip_text(cfg),
            "include_lyric": cfg.include_lyric and policy[0] is not False,
            "service": cfg.openai_base_url if not state.demo_mode else "",
        }

    def _catalog_payload(
        catalog: list[PlaylistCatalogItem],
        tracked_map: dict[int, Any],
        cache_stats: dict[str, int],
        *,
        from_cache: bool,
        session=(0, 0),
        policy=None,
    ) -> dict[str, Any]:
        state.catalog_by_dirid = {pl.dirid: pl for pl in catalog}
        for dirid, ctx in list(state.loaded.items()):
            entry = state.catalog_by_dirid.get(dirid)
            if entry is None or entry.tid != ctx.tid:
                state.loaded.pop(dirid, None)
        items = serialize_catalog_items(catalog, tracked_map, set(state.loaded.keys()))
        for item in items:
            item["catalog_version"] = state.page_version(session, item["dirid"], item["tid"])
        return {
            "engine": engine_view(session, policy),
            "playlists": items,
            "cache_stats": cache_stats,
            "from_cache": from_cache,
            "catalog_updated_at": catalog[0].updated_at if catalog else "",
        }

    @router.get("/api/playlists")
    async def list_playlists(force_cloud: bool = Query(default=False)) -> dict[str, Any]:
        session = state.begin_session()
        state.check_config()
        if state.demo_mode:
            with SongCacheDB(db_path) as db:
                cached_catalog = db.load_playlist_catalog()
                tracked_map = db.list_playlist_states()
                cache_stats = db.stats()
            return _catalog_payload(cached_catalog, tracked_map, cache_stats, from_cache=True, session=session)

        if not force_cloud:
            with SongCacheDB(db_path) as db, db.read_atomic(session):
                cached_catalog = db.load_playlist_catalog()
                if cached_catalog:
                    tracked_map = db.list_playlist_states()
                    cache_stats = db.stats()
                    return _catalog_payload(
                        cached_catalog, tracked_map, cache_stats, from_cache=True, session=session, policy=db.lyric_privacy()
                    )

        with SongCacheDB(db_path) as db:
            revisions = db.playlist_revisions()
        playlists = await state.run_cloud_read(lambda c: c.list_created_playlists())
        valid_playlists = [pl for pl in playlists if not pl.invalid]

        with SongCacheDB(db_path) as db, db.atomic(session):
            db.check_catalog(revisions)
            db.save_playlist_catalog(
                [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid_playlists]
            )
            saved_catalog = db.load_playlist_catalog()
            tracked_map = db.list_playlist_states()
            cache_stats = db.stats()

        return _catalog_payload(saved_catalog, tracked_map, cache_stats, from_cache=False, session=session)

    @router.post("/api/diff")
    async def patrol_diff(req: DiffPatrolRequest | None = None) -> dict[str, Any]:
        state.check_config()
        active_dirid = req.active_dirid if req is not None else None
        if state.demo_mode:
            with SongCacheDB(db_path) as db:
                saved_catalog, tracked_map, diffs = patrol_demo_playlists_diff(db)
            state.catalog_by_dirid = {pl.dirid: pl for pl in saved_catalog}
            refreshed_playlists = serialize_catalog_items(
                saved_catalog, tracked_map, set(state.loaded.keys())
            )
            for item in refreshed_playlists:
                item["catalog_version"] = state.page_version((0, 0), item["dirid"], item["tid"])
            return {
                "diffs": [d.to_dict() for d in diffs],
                "engine": engine_view((0, 0)),
                "playlists": refreshed_playlists,
                "from_cache": True,
                "active_changed": False,
                "fetched_count": len(diffs),
                "skipped_count": max(0, len(saved_catalog) - len(diffs)),
            }

        session = state.begin_session()
        loaded_idents = {
            dirid: ordered_identity(ctx.tid, [(t.song_id, t.song_type) for t in ctx.tracks])
            for dirid, ctx in state.loaded.items()
        }

        async def _run(client: SafeQQMusicClient):
            with SongCacheDB(db_path) as db:
                patrol_res = await patrol_playlists_diff(
                    client,
                    db,
                    session=session,
                    active_dirid=active_dirid,
                    loaded_identity_by_dirid=loaded_idents,
                )
                return patrol_res, db.list_playlist_states()

        patrol, tracked_map = await state.run_cloud_read(_run)
        for dirid in patrol.changed_dirids | patrol.invalidated_dirids:
            state.loaded.pop(dirid, None)

        state.catalog_by_dirid = {pl.dirid: pl for pl in patrol.saved_catalog}

        refreshed_playlists = serialize_catalog_items(
            patrol.saved_catalog, tracked_map, set(state.loaded.keys())
        )
        for item in refreshed_playlists:
            item["catalog_version"] = state.page_version(session, item["dirid"], item["tid"])
        return {
            "engine": engine_view(session),
            "diffs": [d.to_dict() for d in patrol.diffs],
            "playlists": refreshed_playlists,
            "from_cache": False,
            "active_changed": patrol.active_changed,
            "stale": patrol.stale,
            "fetched_count": patrol.fetched_count,
            "skipped_count": patrol.skipped_count,
        }

    @router.get("/api/playlists/{dirid}/load_progress")
    async def get_load_progress(dirid: int) -> dict[str, Any]:
        state.begin_session()
        prog = state.progress.get(dirid, LoadProgressState())
        return {
            "stage": prog.stage,
            "message": prog.message,
            "current": prog.current,
            "total": prog.total,
        }

    @router.post("/api/playlists/{dirid}/load")
    async def load_playlist(dirid: int, req: LoadPlaylistRequest) -> dict[str, Any]:
        session = state.begin_session()
        state.check_config()
        unowned = not state.demo_mode and not session[0]
        if unowned and (req.force_cloud or req.refresh_native or req.refresh_ai):
            raise HTTPException(401, "归属不明的歌单仅允许查看本地缓存。")
        with SongCacheDB(db_path) as db, db.read_atomic(session):
            policy = db.lyric_privacy()
            _, privacy_version = policy
            if not state.demo_mode and not unowned and (req.provider or req.engine_version is not None):
                if req.engine_version != engine_view(session, policy)["version"]:
                    raise HTTPException(409, "引擎设置或歌词授权已变化，请刷新后重新选择。")
            known_stale = db.tracks_stale(dirid) and not unowned
            if known_stale:
                req.force_cloud = True
                state.loaded.pop(dirid, None)
            entry = next((p for p in db.load_playlist_catalog() if p.dirid == dirid), None)
            if not state.demo_mode and not unowned and (
                not entry or req.catalog_version != state.page_version(session, dirid, entry.tid)
            ):
                raise HTTPException(409, "账号、配置或歌单已变化，请重新选择歌单。")
        state.progress.pop(dirid, None)
        cfg = state.settings
        if state.demo_mode:
            selected_mode = req.provider or cfg.ai_provider
            provider_key = (
                "native_only"
                if selected_mode == AIProviderMode.NATIVE_ONLY
                else DEMO_PROVIDER_KEY
            )
        else:
            try:
                # Pure computation: no SDK client is created until a request will really be sent.
                provider_key = provider_cache_key(cfg, override_mode=req.provider)
            except Exception as exc:
                raise HTTPException(
                    status_code=400,
                    detail=format_safe_upstream_error(exc, action="特征引擎初始化失败"),
                ) from exc

        def _make_provider():
            try:
                return create_provider(cfg, override_mode=req.provider)
            except Exception as exc:
                raise HTTPException(
                    status_code=400,
                    detail=format_safe_upstream_error(exc, action="特征引擎初始化失败"),
                ) from exc

        # Fast Path 1: In-memory session cache (<5 ms, 0 network calls)
        if state.demo_mode or (not req.force_cloud and not req.refresh_native and not req.refresh_ai):
            existing_ctx = state.loaded.get(dirid)
            if existing_ctx is not None and existing_ctx.provider_key == provider_key:
                with SongCacheDB(db_path) as db, db.read_atomic(session):
                    db.check_playlist(dirid, existing_ctx.tid)
                    if not state.demo_mode and not unowned and existing_ctx.tid != entry.tid:
                        raise HTTPException(409, "目录已变化，请重新选择歌单。")
                    saved_state = db.get_playlist_state(dirid)
                    cached_now = (db.load_playlist_tracks_cache(dirid)
                                  if not db.tracks_stale(dirid) and existing_ctx.inputs_current(db) else None)
                memory_stale = cached_now is None or ordered_identity(
                    cached_now.tid,
                    [(int(t["song_id"]), int(t.get("song_type", 0))) for t in cached_now.tracks],
                ) != ordered_identity(
                    existing_ctx.tid, [(t.song_id, t.song_type) for t in existing_ctx.tracks]
                )
                if memory_stale:
                    state.loaded.pop(dirid, None)
                    existing_ctx = None
            if existing_ctx is not None and existing_ctx.provider_key == provider_key:
                update_context_baseline(existing_ctx, saved_state)
                res = await asyncio.to_thread(
                    get_or_compute_sort,
                    existing_ctx,
                    mode=default_sort_mode_for_context(existing_ctx),
                )
                return await asyncio.to_thread(
                    confirmable_preview, state, session, existing_ctx, res, load_source="memory"
                )

        # Fast Path 2: Persistent SQLite track + native (+ AI) cache (<35 ms across F5 & restarts!)
        if state.demo_mode or (not req.force_cloud and not req.refresh_native):
            with SongCacheDB(db_path) as db:
                with db.atomic(session):
                    ready = False
                    revision = db.playlist_revision(dirid)
                    cached_pl = None if db.tracks_stale(dirid) else db.load_playlist_tracks_cache(dirid)
                    if not state.demo_mode and not unowned and cached_pl and cached_pl.tid != entry.tid:
                        raise HTTPException(409, "目录已变化，请重新选择歌单。")
                    if (
                        cached_pl is not None
                        and cached_pl.tracks
                        and len(cached_pl.tracks) == cached_pl.declared_total
                    ):
                        db.check_playlist(dirid, cached_pl.tid)
                        tracks = [TrackMeta.from_dict(t) for t in cached_pl.tracks]
                        song_ids = [t.song_id for t in tracks]
                        native_map = db.get_native_map(song_ids)

                        # The shared table has one row per ID. A type mismatch (including
                        # mixed variants in this playlist) must use per-type enrichment.
                        if all(t.song_id in native_map and
                               native_map[t.song_id].song_type == t.song_type for t in tracks):
                            ready = True
                            ordered_natives = [native_map[sid] for sid in song_ids]
                            # A rebuilt native row can be newer than a playlist's cached label.
                            tracks = [replace(track, title=native.title or track.title)
                                      for track, native in zip(tracks, ordered_natives, strict=True)]
                            if not unowned:
                                backfill_missing_covers(tracks, ordered_natives, db, native_map=native_map)
                            versions = db.native_versions(song_ids)

                            profile_map = (
                                {}
                                if (req.refresh_ai and not state.demo_mode)
                                else db.get_profile_map(song_ids, provider_key)
                            )
                            if unowned and provider_key.startswith("native_only"):
                                legacy = db.get_profile_map(song_ids, "native_only:v1")
                                profile_map = {**legacy, **profile_map}
                            missing_ai = [
                                native_map[sid]
                                for sid in dict.fromkeys(song_ids)
                                if sid not in profile_map
                            ]
                            ai_hits = len(tracks) - len(missing_ai)

                if ready:
                    lyric_gate = state.outbound_gate(
                        cfg, session=session, playlist=(dirid, cached_pl.tid, revision),
                        start_version=privacy_version,
                    )
                    if missing_ai:
                        if unowned:
                            raise HTTPException(401, "本地画像不完整，请先登录。")
                        if state.demo_mode:
                            raise HTTPException(
                                status_code=500,
                                detail="演示沙盒曲目画像缺失，请重启 `qmss ui --demo`。",
                            )
                        provider = _make_provider()
                        prog = LoadProgressState(
                            stage="analyzing_ai",
                            current=0,
                            total=len(missing_ai),
                            message=f"正在调用 {provider_key} 为 {len(missing_ai)} 首歌生成乐评画像与向量...",
                        )
                        state.progress[dirid] = prog
                        try:
                            new_profiles = await coalesce_ai_enrichment(
                                missing_ai=missing_ai,
                                is_current=lambda: state.progress.get(dirid) is prog,
                                versions=versions,
                                db=db,
                                provider=provider,
                                include_lyric=req.include_lyric and cfg.include_lyric,
                                refresh_ai=req.refresh_ai,
                                auth_scope=(session, bool(state.demo_mode)),
                                provider_scope=("ai_studio", id(state), id(cfg)),
                                lyric_gate=lyric_gate,
                                close_after=True,
                            )
                        except asyncio.CancelledError:
                            if state.progress.get(dirid) is prog:
                                prog.stage = "error"
                                prog.message = "加载已取消"
                            raise
                        except OutboundCancelled as exc:
                            prog.stage = "error"
                            prog.message = str(exc)
                            raise HTTPException(409, prog.message) from None
                        except Exception as exc:
                            prog.stage = "error"
                            prog.message = format_safe_upstream_error(exc)
                            raise HTTPException(502, prog.message) from None
                        prog.stage = "error"
                        try:
                            with checked_cache_update(
                                db, lyric_gate, versions, song_ids, lambda: state.progress.get(dirid) is prog
                            ):
                                db.upsert_profiles(new_profiles, provider_key)
                        except OutboundCancelled as exc:
                            raise HTTPException(409, str(exc)) from None
                        for p in new_profiles:
                            profile_map[p.song_id] = p
                        prog.stage = "done"
                        prog.message = "加载完成"

                    if db.playlist_revision(dirid) != revision:
                        raise HTTPException(409, "歌单已经更新，请重新加载。")
                    db.check_session(session)
                    ordered_profiles = [profile_map[sid] for sid in song_ids]
                    with db.read_atomic(session):
                        db.check_revision(dirid, revision)
                        saved_state = db.get_playlist_state(dirid)
                    ctx = await asyncio.to_thread(
                        build_loaded_playlist_context,
                        dirid=cached_pl.dirid,
                        tid=cached_pl.tid,
                        title=cached_pl.title,
                        declared_total=cached_pl.declared_total,
                        tracks=tracks,
                        ordered_natives=ordered_natives,
                        ordered_profiles=ordered_profiles,
                        provider_key=provider_key,
                        native_cache_hits=len(tracks),
                        ai_cache_hits=ai_hits,
                        saved_state=saved_state,
                        cached_at=cached_pl.updated_at,
                    )
                    ctx.native_versions = versions
                    state.loaded[dirid] = ctx

                    res = await asyncio.to_thread(
                        get_or_compute_sort, ctx, mode=default_sort_mode_for_context(ctx)
                    )
                    return await asyncio.to_thread(
                        confirmable_preview, state, session, ctx, res, load_source="sqlite"
                    )

        if state.demo_mode:
            raise HTTPException(status_code=404, detail=f"演示沙盒中不存在 dirid={dirid} 的示例歌单。")

        # Cloud Fetch Path
        if unowned:
            raise HTTPException(401, "仅允许查看完整的本地缓存，请先登录。")
        prog = LoadProgressState(stage="reading_playlist", message="正在从 QQ 音乐云端读取歌单曲目...")
        state.progress[dirid] = prog

        try:
            with SongCacheDB(db_path) as db, db.atomic(session):
                revision = db.playlist_revision(dirid)
                target_pl = next((p for p in db.load_playlist_catalog() if p.dirid == dirid), None)

                if not target_pl or req.catalog_version != state.page_version(session, dirid, target_pl.tid):
                    raise HTTPException(409, "目录已变化，请重新选择歌单。")

            async def _fetch_playlist_from_cloud(
                client: SafeQQMusicClient,
            ) -> tuple[PlaylistCatalogItem, int, list[Song]]:
                detail_resp, songs_list = await client.get_playlist_all_songs(
                    songlist_id=target_pl.tid,
                    dirid=target_pl.dirid,
                )
                return target_pl, detail_resp.total, songs_list

            try:
                resolved_pl, declared_total, songs = await state.run_cloud_read(_fetch_playlist_from_cloud)
                validate_complete(declared_total, songs)
            except Exception as exc:
                if not known_stale or (isinstance(exc, HTTPException) and exc.status_code in (401, 409)):
                    raise
                with SongCacheDB(db_path) as db, db.atomic(session):
                    db.check_revision(dirid, revision)
                    db.check_playlist(dirid, target_pl.tid)
                    history = db.load_playlist_tracks_cache(dirid)
                if not history or history.tid != target_pl.tid:
                    raise
                titles = " → ".join(str(row.get("title", "")) for row in history.tracks)
                raise HTTPException(502, f"云端读取失败。仅供查看的本地历史（{history.updated_at}） {titles}") from None
            if not songs:
                raise HTTPException(status_code=400, detail="该歌单为空，无需排序。")

            tracks = [TrackMeta.from_song(s) for s in songs]

            def _on_progress(stage: str, current: int, total: int, message: str) -> None:
                db.check_session(session)
                if state.settings is not cfg or state.progress.get(dirid) is not prog:
                    raise HTTPException(409, "加载请求已失效。")
                prog.stage = stage
                prog.current = current
                prog.total = total
                prog.message = message

            async def _fetch_native_locked(s: Song) -> SongNativeFeatures:
                async with state.io_lock:
                    with SongCacheDB(db_path) as db_chk:
                        db_chk.check_session(session)
                    if state.settings is not cfg:
                        raise HTTPException(409, "加载请求已失效。")
                    client = await state.get_client()
                    lyric_gate()
                    return await client.fetch_song_native_features(
                        s,
                        include_related_playlists=True,
                        include_lyric=req.include_lyric and cfg.include_lyric,
                    )

            if state.progress.get(dirid) is not prog:
                raise HTTPException(409, "加载请求已失效。")
            with SongCacheDB(db_path) as db:
                with db.atomic(session):
                    db.check_revision(dirid, revision)
                    db.save_playlist_tracks_cache(
                        dirid=resolved_pl.dirid,
                        tid=resolved_pl.tid,
                        title=resolved_pl.title,
                        declared_total=declared_total,
                        tracks=[t.to_dict() for t in tracks],
                        cloud_update_time=resolved_pl.cloud_update_time,
                    )
                    revision = db.playlist_revision(dirid)
                lyric_gate = state.outbound_gate(
                    cfg, session=session, playlist=(dirid, resolved_pl.tid, revision),
                    start_version=privacy_version,
                )
                cached_meta = db.load_playlist_tracks_cache(resolved_pl.dirid)
                cached_at = cached_meta.updated_at if cached_meta else ""

                versions = {}
                (
                    ordered_natives,
                    ordered_profiles,
                    native_hits,
                    ai_hits,
                    degraded_count,
                ) = await enrich_playlist_tracks(
                    songs=songs,
                    tracks=tracks,
                    db=db,
                    provider_key=provider_key,
                    provider_factory=_make_provider,
                    input_versions=versions,
                    is_current=lambda: state.progress.get(dirid) is prog,
                    close_provider=True,
                    fetch_native_fn=_fetch_native_locked,
                    include_lyric=req.include_lyric and cfg.include_lyric,
                    refresh_native=req.refresh_native,
                    refresh_ai=req.refresh_ai,
                    on_progress=_on_progress,
                    auth_scope=(session, bool(state.demo_mode)),
                    source_scope=("qqmusic_studio", id(state)),
                    provider_scope=("ai_studio", id(state), id(cfg)),
                    lyric_gate=lyric_gate,
                )
                with db.atomic(session):
                    db.check_playlist(dirid, resolved_pl.tid)
                    db.check_revision(dirid, revision)
                    saved_state = db.get_playlist_state(dirid)
                if state.progress.get(dirid) is not prog or state.settings is not cfg:
                    raise HTTPException(409, "加载请求已失效。")

            prog.stage = "computing"
            prog.message = "正在计算融合相似度矩阵..."
            ctx = await asyncio.to_thread(
                build_loaded_playlist_context,
                dirid=resolved_pl.dirid,
                tid=resolved_pl.tid,
                title=resolved_pl.title,
                declared_total=declared_total,
                tracks=tracks,
                ordered_natives=ordered_natives,
                ordered_profiles=ordered_profiles,
                provider_key=provider_key,
                native_cache_hits=native_hits,
                ai_cache_hits=ai_hits,
                saved_state=saved_state,
                cached_at=cached_at,
                degraded_native_count=degraded_count,
            )
            ctx.native_versions = versions
            state.loaded[dirid] = ctx
            prog.stage = "done"
            prog.message = "加载完成"

            res = await asyncio.to_thread(
                get_or_compute_sort, ctx, mode=default_sort_mode_for_context(ctx)
            )
            return await asyncio.to_thread(
                confirmable_preview, state, session, ctx, res, load_source="cloud"
            )
        except asyncio.CancelledError:
            if state.progress.get(dirid) is prog:
                prog.stage = "error"
                prog.message = "加载已取消"
            raise
        except PlaylistSafetyError as exc:
            prog.stage = "error"
            prog.message = str(exc)
            raise HTTPException(409, prog.message) from exc
        except OutboundCancelled as exc:
            prog.stage = "error"
            prog.message = str(exc)
            raise HTTPException(409, prog.message) from None
        except HTTPException:
            prog.stage = "error"
            raise
        except Exception as exc:
            prog.stage = "error"
            prog.message = format_safe_upstream_error(exc, action="加载失败")
            raise HTTPException(status_code=500, detail=prog.message) from exc

    return router
