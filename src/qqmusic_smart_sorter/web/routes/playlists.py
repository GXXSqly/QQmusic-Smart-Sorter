"""Playlist catalog, fingerprint diff patrol, loading/enrichment, and health audit routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from qqmusic_api.models.base import Song

from ...config import SortMode
from ...providers import SongNativeFeatures, create_provider
from ...qqmusic import SafeQQMusicClient
from ...services import (
    LoadedPlaylistContext,
    TrackMeta,
    analyze_playlist_health,
    compute_baseline_diff,
    enrich_playlist_tracks,
    get_or_compute_sort,
    patrol_playlists_diff,
)
from ...sorting import compute_fusion_similarity_matrix
from ...storage import PlaylistCatalogItem, SongCacheDB
from ..schemas import DiffPatrolRequest, LoadPlaylistRequest
from ..serializers import serialize_catalog_items, serialize_preview
from ..state import LoadProgressState, StudioState


def build_playlists_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["playlists"])
    db_path = state.db_path

    @router.get("/api/playlists")
    async def list_playlists(force_cloud: bool = Query(default=False)) -> dict[str, Any]:
        cred, _ = state.load_keyring_credential()
        account_switched = False
        if cred is not None and cred.is_valid():
            account_switched = state.ensure_active_account(cred.musicid)

        if not force_cloud and not account_switched:
            with SongCacheDB(db_path) as db:
                cached_catalog = db.load_playlist_catalog()
                if cached_catalog:
                    tracked_map = db.list_playlist_states()
                    cache_stats = db.stats()
                    state.catalog_by_dirid = {pl.dirid: pl for pl in cached_catalog}
                    items = serialize_catalog_items(
                        cached_catalog, tracked_map, set(state.loaded.keys())
                    )
                    return {
                        "playlists": items,
                        "cache_stats": cache_stats,
                        "from_cache": True,
                        "catalog_updated_at": cached_catalog[0].updated_at,
                    }

        playlists = await state.run_cloud_read(lambda c: c.list_created_playlists())
        valid_playlists = [pl for pl in playlists if not pl.invalid]

        with SongCacheDB(db_path) as db:
            db.save_playlist_catalog(
                [(pl.dirid, pl.id, pl.title, pl.songnum, pl.update_time) for pl in valid_playlists]
            )
            saved_catalog = db.load_playlist_catalog()
            tracked_map = db.list_playlist_states()
            cache_stats = db.stats()

        state.catalog_by_dirid = {pl.dirid: pl for pl in saved_catalog}
        items = serialize_catalog_items(saved_catalog, tracked_map, set(state.loaded.keys()))
        return {
            "playlists": items,
            "cache_stats": cache_stats,
            "from_cache": False,
            "catalog_updated_at": saved_catalog[0].updated_at if saved_catalog else "",
        }

    @router.post("/api/diff")
    async def patrol_diff(req: DiffPatrolRequest | None = None) -> dict[str, Any]:
        active_dirid = req.active_dirid if req is not None else None
        loaded_ids = {
            dirid: [t.song_id for t in ctx.tracks]
            for dirid, ctx in state.loaded.items()
        }

        async def _run(client: SafeQQMusicClient):
            with SongCacheDB(db_path) as db:
                return await patrol_playlists_diff(
                    client,
                    db,
                    active_dirid=active_dirid,
                    loaded_song_ids_by_dirid=loaded_ids,
                )

        patrol = await state.run_cloud_read(_run)
        for dirid in patrol.changed_dirids | patrol.invalidated_dirids:
            state.loaded.pop(dirid, None)

        state.catalog_by_dirid = {pl.dirid: pl for pl in patrol.saved_catalog}
        with SongCacheDB(db_path) as db:
            tracked_map = db.list_playlist_states()

        refreshed_playlists = serialize_catalog_items(
            patrol.saved_catalog, tracked_map, set(state.loaded.keys())
        )
        return {
            "diffs": [d.to_dict() for d in patrol.diffs],
            "playlists": refreshed_playlists,
            "from_cache": False,
            "active_changed": patrol.active_changed,
            "fetched_count": patrol.fetched_count,
            "skipped_count": patrol.skipped_count,
        }

    @router.get("/api/playlists/{dirid}/load_progress")
    async def get_load_progress(dirid: int) -> dict[str, Any]:
        prog = state.progress.get(dirid, LoadProgressState())
        return {
            "stage": prog.stage,
            "message": prog.message,
            "current": prog.current,
            "total": prog.total,
        }

    @router.post("/api/playlists/{dirid}/load")
    async def load_playlist(dirid: int, req: LoadPlaylistRequest) -> dict[str, Any]:
        cfg = state.settings
        try:
            provider = create_provider(cfg, override_mode=req.provider)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        provider_key = provider.cache_key

        # Fast Path 1: In-memory session cache (<5 ms, 0 network calls)
        if not req.force_cloud and not req.refresh_native and not req.refresh_ai:
            existing_ctx = state.loaded.get(dirid)
            if existing_ctx is not None and existing_ctx.provider_key == provider_key:
                with SongCacheDB(db_path) as db:
                    saved_state = db.get_playlist_state(dirid)
                anchor_ids = saved_state.song_ids if saved_state else None
                added_cnt, removed_cnt = compute_baseline_diff(
                    [t.song_id for t in existing_ctx.tracks], anchor_ids
                )
                existing_ctx.anchor_song_ids = anchor_ids
                existing_ctx.added_since_baseline = added_cnt
                existing_ctx.removed_since_baseline = removed_cnt

                default_mode = (
                    SortMode.INCREMENTAL_INSERT if added_cnt > 0 else SortMode.SMOOTH_FLOW
                )
                res = get_or_compute_sort(existing_ctx, mode=default_mode)
                return serialize_preview(existing_ctx, res, load_source="memory")

        # Fast Path 2: Persistent SQLite track + native (+ AI) cache (<35 ms across F5 & restarts!)
        if not req.force_cloud and not req.refresh_native:
            with SongCacheDB(db_path) as db:
                cached_pl = db.load_playlist_tracks_cache(dirid)
                if cached_pl is not None and cached_pl.tracks:
                    tracks = [TrackMeta.from_dict(t) for t in cached_pl.tracks]
                    song_ids = [t.song_id for t in tracks]
                    native_map = db.get_native_map(song_ids)

                    if all(sid in native_map for sid in song_ids):
                        ordered_natives = [native_map[sid] for sid in song_ids]
                        cover_updates: list[SongNativeFeatures] = []
                        for idx, t in enumerate(tracks):
                            if not ordered_natives[idx].cover_url and t.cover_url:
                                updated = ordered_natives[idx].model_copy(
                                    update={"cover_url": t.cover_url}
                                )
                                ordered_natives[idx] = updated
                                native_map[t.song_id] = updated
                                cover_updates.append(updated)
                        if cover_updates:
                            db.upsert_native(cover_updates)

                        profile_map = (
                            {} if req.refresh_ai else db.get_profile_map(song_ids, provider_key)
                        )
                        missing_ai = [
                            native_map[sid]
                            for sid in dict.fromkeys(song_ids)
                            if sid not in profile_map
                        ]
                        ai_hits = len(tracks) - len(missing_ai)

                        if missing_ai:
                            prog = LoadProgressState(
                                stage="analyzing_ai",
                                current=0,
                                total=len(missing_ai),
                                message=f"正在调用 {provider_key} 为 {len(missing_ai)} 首歌生成乐评画像与向量...",
                            )
                            state.progress[dirid] = prog
                            new_profiles = await provider.enrich_profiles(missing_ai)
                            db.upsert_profiles(new_profiles, provider_key)
                            for p in new_profiles:
                                profile_map[p.song_id] = p
                            prog.stage = "done"
                            prog.message = "加载完成"

                        ordered_profiles = [profile_map[sid] for sid in song_ids]
                        saved_state = db.get_playlist_state(dirid)
                        anchor_ids = saved_state.song_ids if saved_state else None
                        added_cnt, removed_cnt = compute_baseline_diff(song_ids, anchor_ids)

                        sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)
                        ctx = LoadedPlaylistContext(
                            dirid=cached_pl.dirid,
                            tid=cached_pl.tid,
                            title=cached_pl.title,
                            declared_total=cached_pl.declared_total,
                            tracks=tracks,
                            natives=ordered_natives,
                            profiles=ordered_profiles,
                            sim=sim,
                            provider_key=provider_key,
                            native_cache_hits=len(tracks),
                            ai_cache_hits=ai_hits,
                            anchor_song_ids=anchor_ids,
                            added_since_baseline=added_cnt,
                            removed_since_baseline=removed_cnt,
                            cached_at=cached_pl.updated_at,
                        )
                        state.loaded[dirid] = ctx

                        default_mode = (
                            SortMode.INCREMENTAL_INSERT if added_cnt > 0 else SortMode.SMOOTH_FLOW
                        )
                        res = get_or_compute_sort(ctx, mode=default_mode)
                        return serialize_preview(ctx, res, load_source="sqlite")

        # Cloud Fetch Path
        prog = LoadProgressState(stage="reading_playlist", message="正在从 QQ 音乐云端读取歌单曲目...")
        state.progress[dirid] = prog

        try:
            target_pl = state.catalog_by_dirid.get(dirid)
            if target_pl is None:
                with SongCacheDB(db_path) as db:
                    for item in db.load_playlist_catalog():
                        state.catalog_by_dirid[item.dirid] = item
                    target_pl = state.catalog_by_dirid.get(dirid)

            async def _fetch_playlist_from_cloud(
                client: SafeQQMusicClient,
            ) -> tuple[PlaylistCatalogItem, int, list[Song]]:
                nonlocal target_pl
                if target_pl is None:
                    playlists = await client.list_created_playlists()
                    valid_pls = [p for p in playlists if not p.invalid]
                    with SongCacheDB(db_path) as db_inner:
                        db_inner.save_playlist_catalog(
                            [(p.dirid, p.id, p.title, p.songnum, p.update_time) for p in valid_pls]
                        )
                        saved_cat = db_inner.load_playlist_catalog()
                    state.catalog_by_dirid = {p.dirid: p for p in saved_cat}
                    target_pl = state.catalog_by_dirid.get(dirid)
                if target_pl is None:
                    raise HTTPException(status_code=404, detail=f"未找到 dirid={dirid} 的自建歌单。")

                detail_resp, songs_list = await client.get_playlist_all_songs(
                    songlist_id=target_pl.tid,
                    dirid=target_pl.dirid,
                )
                return target_pl, detail_resp.total, songs_list

            resolved_pl, declared_total, songs = await state.run_cloud_read(
                _fetch_playlist_from_cloud
            )
            if not songs:
                raise HTTPException(status_code=400, detail="该歌单为空，无需排序。")

            tracks = [TrackMeta.from_song(s) for s in songs]
            song_ids = [s.id for s in songs]

            def _on_progress(stage: str, current: int, total: int, message: str) -> None:
                prog.stage = stage
                prog.current = current
                prog.total = total
                prog.message = message

            async def _fetch_native_locked(s: Song) -> SongNativeFeatures:
                async with state.io_lock:
                    client = await state.get_client()
                    return await client.fetch_song_native_features(
                        s,
                        include_related_playlists=True,
                        include_lyric=req.include_lyric,
                    )

            with SongCacheDB(db_path) as db:
                db.save_playlist_tracks_cache(
                    dirid=resolved_pl.dirid,
                    tid=resolved_pl.tid,
                    title=resolved_pl.title,
                    declared_total=declared_total,
                    tracks=[t.to_dict() for t in tracks],
                    cloud_update_time=resolved_pl.cloud_update_time,
                )
                cached_meta = db.load_playlist_tracks_cache(resolved_pl.dirid)
                cached_at = cached_meta.updated_at if cached_meta else ""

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
                    provider=provider,
                    fetch_native_fn=_fetch_native_locked,
                    refresh_native=req.refresh_native,
                    refresh_ai=req.refresh_ai,
                    on_progress=_on_progress,
                )
                saved_state = db.get_playlist_state(dirid)

            anchor_ids = saved_state.song_ids if saved_state else None
            added_cnt, removed_cnt = compute_baseline_diff(song_ids, anchor_ids)

            prog.stage = "computing"
            prog.message = "正在计算融合相似度矩阵..."
            sim = compute_fusion_similarity_matrix(ordered_natives, ordered_profiles)

            ctx = LoadedPlaylistContext(
                dirid=resolved_pl.dirid,
                tid=resolved_pl.tid,
                title=resolved_pl.title,
                declared_total=declared_total,
                tracks=tracks,
                natives=ordered_natives,
                profiles=ordered_profiles,
                sim=sim,
                provider_key=provider_key,
                native_cache_hits=native_hits,
                ai_cache_hits=ai_hits,
                anchor_song_ids=anchor_ids,
                added_since_baseline=added_cnt,
                removed_since_baseline=removed_cnt,
                cached_at=cached_at,
                degraded_native_count=degraded_count,
            )
            state.loaded[dirid] = ctx
            prog.stage = "done"
            prog.message = "加载完成"

            default_mode = (
                SortMode.INCREMENTAL_INSERT if added_cnt > 0 else SortMode.SMOOTH_FLOW
            )
            res = get_or_compute_sort(ctx, mode=default_mode)
            return serialize_preview(ctx, res, load_source="cloud")
        except HTTPException:
            prog.stage = "error"
            raise
        except Exception as exc:
            prog.stage = "error"
            prog.message = str(exc)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/api/playlists/{dirid}/health")
    async def playlist_health(dirid: int) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        return analyze_playlist_health(
            dirid=ctx.dirid,
            title=ctx.title,
            tracks=ctx.tracks,
            natives=ctx.natives,
            profiles=ctx.profiles,
            sim=ctx.sim,
        )

    return router
