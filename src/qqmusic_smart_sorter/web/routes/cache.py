"""Cached songs library, incremental AI version backfill, and snapshot undo routes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from ...providers import create_provider, format_safe_upstream_error, redact_secret_text
from ...qqmusic import PlaylistSafetyError
from ...services import (
    DEMO_PROVIDER_KEY,
    TrackMeta,
    compute_undo_restore_pairs,
    refresh_missing_embeddings,
    refresh_missing_version_profiles,
    undo_snapshot_safe,
)
from ...storage import SnapshotManager, SongCacheDB
from ..schemas import RefreshVersionsRequest, UndoSnapshotRequest
from ..state import StudioState


def build_cache_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["cache"])
    db_path = state.db_path

    @router.get("/api/cache/songs")
    async def list_cache_songs(
        q: str = Query(default=""),
        version: str = Query(default=""),
        scope: str = Query(default="all"),
        limit: int = Query(default=300, ge=1, le=1000),
    ) -> dict[str, Any]:
        cfg = state.settings
        normalized_scope = "account" if scope.strip().lower() == "account" else "all"
        cred, _ = state.load_keyring_credential()
        if cred is not None and cred.is_valid():
            state.ensure_active_account(cred.musicid)
        auth_info = state.get_auth_summary()

        default_provider_key: str | None = None
        if state.demo_mode:
            default_provider_key = DEMO_PROVIDER_KEY
        else:
            try:
                default_provider_key = create_provider(cfg).cache_key
            except Exception:
                default_provider_key = None

        with SongCacheDB(db_path) as db:
            account_song_ids = db.get_active_account_song_ids()
            song_filter = account_song_ids if normalized_scope == "account" else None
            songs = db.list_cached_songs(
                search=q,
                version_filter=version,
                limit=limit,
                song_ids_filter=song_filter,
            )
            stats = db.stats()
            size_bytes = db.db_size_bytes()
            resolved_db_path = (
                "隔离演示沙盒临时 SQLite（退出自动清理，不触碰真实数据）"
                if state.demo_mode
                else str(db.db_path.resolve())
            )
            missing_ver_count = db.count_profiles_missing_version(default_provider_key)
            missing_emb_count = db.count_profiles_missing_embedding(default_provider_key)
        return {
            "songs": songs,
            "stats": stats,
            "scope": normalized_scope,
            "account_song_count": len(account_song_ids),
            "total_native_count": stats["native_songs"],
            "active_account_logged_in": bool(auth_info.get("logged_in")),
            "active_account_label": (
                f"{auth_info.get('login_type_label', 'QQ 音乐')} · {auth_info.get('encrypt_uin_masked') or auth_info.get('musicid', '')}"
                if auth_info.get("logged_in")
                else "未登录"
            ),
            "db_path": resolved_db_path,
            "db_size_kb": round(size_bytes / 1024.0, 1),
            "missing_version_count": missing_ver_count,
            "missing_embedding_count": missing_emb_count,
            "default_provider_key": default_provider_key or "",
        }

    @router.get("/api/cache/refresh_versions/progress")
    async def refresh_versions_progress() -> dict[str, Any]:
        prog = state.version_backfill_progress
        return {
            "running": prog.running,
            "stage": prog.stage,
            "current": prog.current,
            "total": prog.total,
            "percent": prog.percent,
            "message": prog.message,
        }

    @router.post("/api/cache/refresh_versions")
    async def refresh_missing_versions(
        req: RefreshVersionsRequest | None = None,
    ) -> dict[str, Any]:
        if state.version_backfill_lock.locked():
            raise HTTPException(
                status_code=409,
                detail="已有版本识别补全任务正在进行中，请等待当前进度完成。",
            )

        override_mode = req.provider if req is not None else None
        prog = state.version_backfill_progress

        def _on_progress(current: int, total: int, message: str) -> None:
            prog.stage = "running"
            prog.current = current
            prog.total = total
            prog.message = message

        async with state.version_backfill_lock:
            prog.running = True
            prog.stage = "starting"
            prog.current = 0
            prog.total = 0
            prog.message = "正在扫描缺少 AI 版本识别的旧缓存曲目..."
            try:
                with SongCacheDB(db_path) as db:
                    outcome = await refresh_missing_version_profiles(
                        state.settings,
                        db,
                        override_mode=override_mode,
                        on_progress=_on_progress,
                    )
                prog.stage = "done"
                prog.current = outcome.updated_count
                prog.total = outcome.updated_count
                prog.message = outcome.message
            except ValueError as exc:
                secrets = [s for s in (state.settings.gemini_api_key, state.settings.openai_api_key) if s]
                safe_msg = redact_secret_text(str(exc), extra_secrets=secrets)
                prog.stage = "error"
                prog.message = safe_msg
                raise HTTPException(status_code=400, detail=safe_msg) from exc
            except Exception as exc:
                secrets = [s for s in (state.settings.gemini_api_key, state.settings.openai_api_key) if s]
                safe_msg = format_safe_upstream_error(
                    exc, action="增量补全版本识别失败", extra_secrets=secrets
                )
                prog.stage = "error"
                prog.message = safe_msg
                raise HTTPException(status_code=500, detail=safe_msg) from exc
            finally:
                prog.running = False

        for dirid in list(state.loaded.keys()):
            if any(t.song_id in outcome.updated_song_ids for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)

        return {
            "ok": outcome.ok,
            "updated_count": outcome.updated_count,
            "provider_key": outcome.provider_key,
            "remaining_missing": outcome.remaining_missing,
            "changed_count": len(outcome.changes),
            "changes": outcome.changes,
            "version_breakdown": outcome.version_breakdown,
            "message": outcome.message,
        }

    @router.post("/api/cache/refresh_embeddings")
    async def refresh_missing_cache_embeddings(
        req: RefreshVersionsRequest | None = None,
    ) -> dict[str, Any]:
        if state.demo_mode:
            return {
                "ok": True,
                "updated_count": 0,
                "provider_key": DEMO_PROVIDER_KEY,
                "remaining_missing": 0,
                "embedding_dim": 768,
                "message": "体验沙盒内置曲库已完整包含 768 维真实语义向量，无需补全。",
            }
        if state.version_backfill_lock.locked():
            raise HTTPException(
                status_code=409,
                detail="已有缓存补全任务正在进行中，请等待当前进度完成。",
            )

        override_mode = req.provider if req is not None else None
        prog = state.version_backfill_progress

        def _on_progress(current: int, total: int, message: str) -> None:
            prog.stage = "running"
            prog.current = current
            prog.total = total
            prog.message = message

        async with state.version_backfill_lock:
            prog.running = True
            prog.stage = "starting"
            prog.current = 0
            prog.total = 0
            prog.message = "正在扫描缺少语义向量的缓存曲目..."
            try:
                with SongCacheDB(db_path) as db:
                    outcome = await refresh_missing_embeddings(
                        state.settings,
                        db,
                        override_mode=override_mode,
                        on_progress=_on_progress,
                    )
                prog.stage = "done" if outcome.ok else "error"
                prog.current = outcome.updated_count
                prog.total = outcome.updated_count + outcome.remaining_missing
                prog.message = outcome.message
            except ValueError as exc:
                secrets = [s for s in (state.settings.gemini_api_key, state.settings.openai_api_key) if s]
                safe_msg = redact_secret_text(str(exc), extra_secrets=secrets)
                prog.stage = "error"
                prog.message = safe_msg
                raise HTTPException(status_code=400, detail=safe_msg) from exc
            except Exception as exc:
                secrets = [s for s in (state.settings.gemini_api_key, state.settings.openai_api_key) if s]
                safe_msg = format_safe_upstream_error(
                    exc, action="增量补全语义向量失败", extra_secrets=secrets
                )
                prog.stage = "error"
                prog.message = safe_msg
                raise HTTPException(status_code=500, detail=safe_msg) from exc
            finally:
                prog.running = False

        for dirid in list(state.loaded.keys()):
            if any(t.song_id in outcome.updated_song_ids for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)

        return {
            "ok": outcome.ok,
            "updated_count": outcome.updated_count,
            "provider_key": outcome.provider_key,
            "embedding_model": outcome.embedding_model,
            "embedding_dim": outcome.embedding_dim,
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
        mgr = SnapshotManager(state.settings.snapshot_dir)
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
        mgr = SnapshotManager(state.settings.snapshot_dir)
        try:
            snapshot = mgr.load_snapshot(snapshot_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if state.demo_mode:
            with SongCacheDB(db_path) as db:
                cached_pl = db.load_playlist_tracks_cache(snapshot.dirid)
                if cached_pl is None:
                    raise HTTPException(status_code=404, detail="沙盒中未找到该快照对应的歌单。")
                live_tracks = [TrackMeta.from_dict(t) for t in cached_pl.tracks]
                live_song_stubs = [
                    SimpleNamespace(id=t.song_id, type=t.song_type) for t in live_tracks
                ]
                try:
                    target_pairs, _note = compute_undo_restore_pairs(
                        live_song_stubs,  # type: ignore[arg-type]
                        snapshot,
                        allow_diff=req.allow_diff,
                    )
                except PlaylistSafetyError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                buckets: dict[tuple[int, int], list[TrackMeta]] = {}
                for t in live_tracks:
                    buckets.setdefault((t.song_id, t.song_type), []).append(t)
                restored_tracks = [buckets[pair].pop(0) for pair in target_pairs]
                db.save_playlist_tracks_cache(
                    dirid=snapshot.dirid,
                    tid=snapshot.tid,
                    title=snapshot.playlist_title,
                    declared_total=len(restored_tracks),
                    tracks=[t.to_dict() for t in restored_tracks],
                    cloud_update_time=0,
                )
                db.save_playlist_state(
                    dirid=snapshot.dirid,
                    tid=snapshot.tid,
                    title=snapshot.playlist_title,
                    song_ids=[t.song_id for t in restored_tracks],
                )
            state.loaded.pop(snapshot.dirid, None)
            return {
                "ok": True,
                "snapshot_id": snapshot.snapshot_id,
                "playlist_title": snapshot.playlist_title,
                "cloud_update_time": 0,
                "message": f"（沙盒演练）已将「{snapshot.playlist_title}」一键无损还原到快照前顺序！",
            }

        async with state.io_lock:
            client = await state.ensure_healthy_client_for_write()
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
