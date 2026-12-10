"""Cached songs library, incremental AI version backfill, and snapshot undo routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ...providers import create_provider
from ...qqmusic import PlaylistSafetyError
from ...services import refresh_missing_version_profiles, undo_snapshot_safe
from ...storage import SnapshotManager, SongCacheDB
from ..schemas import RefreshVersionsRequest, UndoSnapshotRequest
from ..state import StudioState


def build_cache_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["cache"])
    cfg = state.settings
    db_path = state.db_path

    @router.get("/api/cache/songs")
    async def list_cache_songs(
        q: str = Query(default=""),
        version: str = Query(default=""),
        limit: int = Query(default=300, ge=1, le=1000),
    ) -> dict[str, Any]:
        default_provider_key: str | None = None
        try:
            default_provider_key = create_provider(cfg).cache_key
        except Exception:
            default_provider_key = None

        with SongCacheDB(db_path) as db:
            songs = db.list_cached_songs(search=q, version_filter=version, limit=limit)
            stats = db.stats()
            size_bytes = db.db_size_bytes()
            resolved_db_path = str(db.db_path.resolve())
            missing_ver_count = db.count_profiles_missing_version(default_provider_key)
        return {
            "songs": songs,
            "stats": stats,
            "db_path": resolved_db_path,
            "db_size_kb": round(size_bytes / 1024.0, 1),
            "missing_version_count": missing_ver_count,
            "default_provider_key": default_provider_key or "",
        }

    @router.post("/api/cache/refresh_versions")
    async def refresh_missing_versions(
        req: RefreshVersionsRequest | None = None,
    ) -> dict[str, Any]:
        override_mode = req.provider if req is not None else None
        try:
            with SongCacheDB(db_path) as db:
                outcome = await refresh_missing_version_profiles(
                    cfg,
                    db,
                    override_mode=override_mode,
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        for dirid in list(state.loaded.keys()):
            if any(t.song_id in outcome.updated_song_ids for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)

        return {
            "ok": outcome.ok,
            "updated_count": outcome.updated_count,
            "provider_key": outcome.provider_key,
            "remaining_missing": outcome.remaining_missing,
            "message": outcome.message,
        }

    @router.delete("/api/cache/songs/{song_id}")
    async def delete_cache_song(song_id: int) -> dict[str, Any]:
        with SongCacheDB(db_path) as db:
            deleted = db.delete_song_cache(song_id)
        for dirid in list(state.loaded.keys()):
            if any(t.song_id == song_id for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)
        return {"ok": deleted, "song_id": song_id}

    @router.get("/api/snapshots")
    async def list_snapshots(
        dirid: int | None = Query(default=None),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, Any]:
        mgr = SnapshotManager(cfg.snapshot_dir)
        snaps = mgr.list_snapshots(dirid=dirid, limit=limit)
        return {
            "snapshots": [
                {
                    "snapshot_id": s.snapshot_id,
                    "dirid": s.dirid,
                    "tid": s.tid,
                    "playlist_title": s.playlist_title,
                    "mode": s.mode,
                    "track_count": len(s.before_songs),
                    "score_before": s.score_before,
                    "score_after": s.score_after,
                    "created_at": s.created_at,
                }
                for s in snaps
            ]
        }

    @router.post("/api/snapshots/{snapshot_id}/undo")
    async def undo_snapshot(snapshot_id: str, req: UndoSnapshotRequest) -> dict[str, Any]:
        mgr = SnapshotManager(cfg.snapshot_dir)
        try:
            snapshot = mgr.load_snapshot(snapshot_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        async with state.io_lock:
            client = await state.get_client()
            try:
                with SongCacheDB(db_path) as db:
                    outcome = await undo_snapshot_safe(
                        client=client,
                        db=db,
                        snapshot=snapshot,
                        allow_diff=req.allow_diff,
                    )
            except PlaylistSafetyError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc

        if outcome.saved_catalog:
            state.catalog_by_dirid = {pl.dirid: pl for pl in outcome.saved_catalog}
        if outcome.ok:
            state.loaded.pop(snapshot.dirid, None)

        return {
            "ok": outcome.ok,
            "snapshot_id": outcome.snapshot_id,
            "playlist_title": outcome.playlist_title,
            "cloud_update_time": outcome.cloud_update_time,
            "message": outcome.message,
        }

    return router
