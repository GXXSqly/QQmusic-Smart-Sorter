"""Cached songs library, incremental AI version/embedding backfill, and snapshot undo routes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ...providers import OutboundCancelled, format_safe_upstream_error, provider_cache_key
from ...services import (
    DEMO_PROVIDER_KEY,
    refresh_missing_embeddings,
    refresh_missing_version_profiles,
)
from ...services.writeback import execute, prepare_undo
from ...storage import SnapshotManager, SongCacheDB
from ...storage.operations import Journal
from ..schemas import RefreshVersionsRequest, UndoSnapshotRequest
from ..state import StudioState


def build_cache_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["cache"])
    db_path = state.db_path

    def _active_secrets() -> list[str]:
        return [s for s in (state.settings.gemini_api_key, state.settings.openai_api_key) if s]

    def _invalidate_loaded_for_songs(song_ids: set[int]) -> None:
        for dirid in list(state.loaded.keys()):
            if any(t.song_id in song_ids for t in state.loaded[dirid].tracks):
                state.loaded.pop(dirid, None)

    async def _run_backfill_job(
        *,
        conflict_detail: str,
        start_message: str,
        error_action: str,
        guard_settings_change: bool,
        runner: Callable[[SongCacheDB, Callable[[int, int, str], None]], Awaitable[Any]],
        on_done: Callable[[Any], None],
    ) -> Any:
        if state.version_backfill_lock.locked():
            raise HTTPException(status_code=409, detail=conflict_detail)

        state.check_config()
        cfg = state.settings
        prog = state.version_backfill_progress

        def _on_progress(current: int, total: int, message: str) -> None:
            if guard_settings_change and state.settings is not cfg:
                raise ValueError("设置已变化，请重新开始补全。")
            prog.stage = "running"
            prog.current = current
            prog.total = total
            prog.message = message

        async with state.version_backfill_lock:
            prog.running = True
            prog.stage = "starting"
            prog.current = 0
            prog.total = 0
            prog.message = start_message
            try:
                with SongCacheDB(db_path) as db:
                    outcome = await runner(db, _on_progress)
                on_done(outcome)
            except asyncio.CancelledError:
                prog.stage = "error"
                prog.message = "补全任务已取消"
                raise
            except OutboundCancelled as exc:
                prog.stage = "error"
                prog.message = str(exc)
                raise HTTPException(status_code=409, detail=prog.message) from None
            except ValueError as exc:
                safe_msg = format_safe_upstream_error(exc, extra_secrets=_active_secrets())
                prog.stage = "error"
                prog.message = safe_msg
                raise HTTPException(status_code=400, detail=safe_msg) from exc
            except Exception as exc:
                safe_msg = format_safe_upstream_error(
                    exc, action=error_action, extra_secrets=_active_secrets()
                )
                prog.stage = "error"
                prog.message = safe_msg
                raise HTTPException(status_code=500, detail=safe_msg) from exc
            finally:
                prog.running = False

        _invalidate_loaded_for_songs(outcome.updated_song_ids)
        return outcome

    def _snapshot(db, session, key, scope, ids):
        cfg = state.settings
        rows = db.backfill_rows(key, ids if scope == "account" else None)
        policy = db.lyric_privacy()
        source = ("backfill", scope, key, cfg.model_dump_json(), policy, rows)
        return rows, state.page_version(session, 0, 0, source), policy

    def _authorize(req, column):
        state.check_config()
        if (not req or not req.task_version or req.scope not in ("account", "all")
                or req.scope == "all" and not req.confirm_all
                or req.provider and req.provider != state.settings.ai_provider):
            raise HTTPException(409, "请刷新曲库并重新确认补全范围。")
        cred, session = state.sync_account()
        key = provider_cache_key(state.settings)

        def validate(db, actual_key):
            ids = db.get_active_account_song_ids() if cred and req.scope == "account" else set()
            rows, version, policy = _snapshot(db, session, actual_key, req.scope, ids)
            if session != db.session() or version != req.task_version:
                raise OutboundCancelled("账号、设置或曲库已变化，请刷新并重新确认。")
            return {row[0] for row in rows if row[column]}, policy[1]

        try:
            with SongCacheDB(db_path) as db, db.atomic(session):
                _, privacy_version = validate(db, key)
        except OutboundCancelled as exc:
            raise HTTPException(409, str(exc)) from None
        gate = state.outbound_gate(state.settings, session=session, start_version=privacy_version)
        return gate, lambda db, key: validate(db, key)[0]

    @router.get("/api/cache/songs")
    async def list_cache_songs(
        q: str = Query(default=""),
        version: str = Query(default=""),
        scope: str = Query(default="all"),
        limit: int = Query(default=300, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        state.check_config()
        cfg = state.settings
        normalized_scope = "account" if scope.strip().lower() == "account" else "all"
        cred, session = state.sync_account()  # keyring read + activation in one account mutex
        auth_info = state.get_auth_summary(force_reload=False)

        default_provider_key: str | None = None
        if state.demo_mode:
            default_provider_key = DEMO_PROVIDER_KEY
        else:
            try:
                default_provider_key = provider_cache_key(cfg)  # no SDK client is created
            except Exception:
                default_provider_key = None

        def _query_db():
            with SongCacheDB(db_path) as db, db.read_atomic(session):
                account_song_ids = (
                    db.get_active_account_song_ids(local_view=True)
                    if state.demo_mode or cred
                    else set()
                )
                authorized = (
                    db.get_active_account_song_ids()
                    if normalized_scope == "account" and (state.demo_mode or cred)
                    else set()
                )
                song_filter = account_song_ids if normalized_scope == "account" else None
                songs, total_matched = db.list_cached_songs_page(
                    search=q,
                    version_filter=version,
                    limit=limit,
                    offset=offset,
                    song_ids_filter=song_filter,
                )
                stats = db.stats()
                size_bytes = db.db_size_bytes()
                resolved_db_path = (
                    "隔离演示沙盒临时 SQLite（退出自动清理，不触碰真实数据）"
                    if state.demo_mode
                    else str(db.db_path.resolve())
                )
                rows, version_token, policy = _snapshot(
                    db, session, default_provider_key, normalized_scope, authorized
                )
                return (
                    account_song_ids,
                    songs,
                    total_matched,
                    stats,
                    size_bytes,
                    resolved_db_path,
                    rows,
                    version_token,
                    policy,
                )

        (
            account_song_ids,
            songs,
            total_matched,
            stats,
            size_bytes,
            resolved_db_path,
            rows,
            version_token,
            policy,
        ) = await asyncio.to_thread(_query_db)
        missing_ver_count = sum(r[3] for r in rows)
        missing_emb_count = sum(r[4] for r in rows)
        return {
            "task_version": version_token,
            "include_lyric": cfg.include_lyric and policy[0] is not False,
            "service": (cfg.openai_base_url if cfg.ai_provider.value == "openai_compatible"
                        else cfg.ai_provider.value) if not state.demo_mode else "演示",
            "songs": songs,
            "stats": stats,
            "scope": normalized_scope,
            "offset": offset,
            "total_matched": total_matched,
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
        if state.demo_mode:
            return {
                "ok": True, "updated_count": 0, "provider_key": DEMO_PROVIDER_KEY,
                "remaining_missing": 0, "changed_count": 0, "changes": [],
                "version_breakdown": {}, "message": "演示曲库已提供版本信息，无需联网补全。",
            }
        override_mode = req.provider if req is not None else None
        prog = state.version_backfill_progress

        def _done(outcome: Any) -> None:
            prog.stage = "done" if outcome.ok else "error"
            prog.current = outcome.updated_count
            prog.total = outcome.updated_count + outcome.remaining_missing
            prog.message = outcome.message

        gate, selection = _authorize(req, 3)
        outcome = await _run_backfill_job(
            conflict_detail="已有版本识别补全任务正在进行中，请等待当前进度完成。",
            start_message="正在扫描缺少 AI 版本识别的旧缓存曲目...",
            error_action="增量补全版本识别失败",
            guard_settings_change=True,
            runner=lambda db, cb: refresh_missing_version_profiles(
                state.settings,
                db,
                override_mode=override_mode,
                on_progress=cb,
                lyric_gate=gate,
                selection=selection,
                account_only=req.scope == "account",
            ),
            on_done=_done,
        )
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

        override_mode = req.provider if req is not None else None
        prog = state.version_backfill_progress

        def _done(outcome: Any) -> None:
            prog.stage = "done" if outcome.ok else "error"
            prog.current = outcome.updated_count
            prog.total = outcome.updated_count + outcome.remaining_missing
            prog.message = outcome.message

        gate, selection = _authorize(req, 4)
        outcome = await _run_backfill_job(
            conflict_detail="已有缓存补全任务正在进行中，请等待当前进度完成。",
            start_message="正在扫描缺少语义向量的缓存曲目...",
            error_action="增量补全语义向量失败",
            guard_settings_change=False,
            runner=lambda db, cb: refresh_missing_embeddings(
                state.settings,
                db,
                override_mode=override_mode,
                on_progress=cb,
                lyric_gate=gate,
                selection=selection,
                account_only=req.scope == "account",
            ),
            on_done=_done,
        )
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
        _invalidate_loaded_for_songs({song_id})
        return {"ok": deleted, "song_id": song_id}

    @router.get("/api/snapshots")
    async def list_snapshots(
        dirid: int | None = Query(default=None),
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, Any]:
        mgr = SnapshotManager(state.settings.snapshot_dir)
        owner = state.begin_session()[0]
        snaps = mgr.list_snapshots(
            dirid=dirid,
            limit=limit,
            owner=owner,
            include_unowned=not state.demo_mode,
        )
        items = []
        for s in snaps:
            read_only = (s.owner != owner) or (not state.demo_mode and s.version != 2)
            items.append(
                {
                    "snapshot_id": s.snapshot_id,
                    "version": s.version,
                    "owner": s.owner,
                    "read_only": read_only,
                    "read_only_reason": "归属不明 · 仅只读查看" if read_only else "",
                    "dirid": s.dirid,
                    "tid": s.tid,
                    "playlist_title": s.playlist_title,
                    "mode": s.mode,
                    "track_count": len(s.before_songs),
                    "score_before": s.score_before,
                    "score_after": s.score_after,
                    "created_at": s.created_at,
                }
            )
        return {
            "damaged_count": mgr.damaged_count,
            "snapshots": items,
        }

    @router.post("/api/snapshots/{snapshot_id}/preview")
    @router.post("/api/snapshots/{snapshot_id}/undo")
    async def undo_snapshot(
        snapshot_id: str, req: UndoSnapshotRequest, request: Request
    ) -> dict[str, Any]:
        session = state.begin_session(require_login=True)
        try:
            snapshot = SnapshotManager(state.settings.snapshot_dir).load_snapshot(snapshot_id)
        except FileNotFoundError:
            raise HTTPException(404, "找不到快照。") from None
        except (ValueError, OSError):
            raise HTTPException(409, "快照损坏或无法读取，未还原。") from None
        if snapshot.owner != session[0] or (not state.demo_mode and snapshot.version != 2):
            raise HTTPException(409, "无法确认快照归属，仅可只读查看。")
        async with state.io_lock:
            with SongCacheDB(db_path) as db:
                journal = Journal(db, session)
                client = None if state.demo_mode else await state.ensure_healthy_client_for_write()
                if request.url.path.endswith("/preview"):
                    return await prepare_undo(client, journal, snapshot, req.allow_diff)
                op = journal.get(req.operation_id)
                if (
                    op.plan["undo"] != snapshot.snapshot_id
                    or op.dirid != snapshot.dirid
                    or op.tid != snapshot.tid
                    or op.plan["params"]["allow_diff"] != req.allow_diff
                ):
                    raise HTTPException(409, "还原目标已变化，请重新确认。")
                result, live = await execute(client, journal, state.settings.snapshot_dir, op)
                if live is not None:
                    state.catalog_by_dirid = {p.dirid: p for p in db.load_playlist_catalog()}
                    state.loaded.pop(op.dirid, None)
                return result

    return router
