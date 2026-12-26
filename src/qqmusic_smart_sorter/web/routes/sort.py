"""Sorting preview, drag-and-drop custom evaluation, empirical proof, mode comparison, and guarded cloud apply routes."""

from __future__ import annotations

import asyncio
from secrets import randbelow
from typing import Any

from fastapi import APIRouter, HTTPException

from ...config import SortMode
from ...services import (
    MODE_LABELS,
    build_sort_proof_report,
    compare_playlist_modes,
    evaluate_custom_order_result,
    get_or_compute_sort,
    refresh_context_after_apply,
)
from ...services.playlist_loader import resolve_compare_loop_closure
from ...services.writeback import execute, identities
from ...sorting import default_loop_closure_for_mode
from ...storage import SongCacheDB
from ...storage.operations import Journal
from ..schemas import (
    ApplySortRequest,
    CompareModesRequest,
    EvaluateCustomOrderRequest,
    PreviewSortRequest,
    RecoverRequest,
    SortProofRequest,
)
from ..serializers import confirmable_preview, source_version
from ..state import StudioState


def build_sort_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["sort"])
    db_path = state.db_path

    def check_source(req, session, ctx):
        state.check_config()
        expected = source_version(state, session, ctx)
        if ((session[0] and (not req.source_version or not req.operation_id))
                or (req.source_version and req.source_version != expected)
                or (req.operation_id and req.operation_id != ctx.operation_id)):
            raise HTTPException(409, "歌单源顺序已变化，请重新加载。")
        with SongCacheDB(db_path) as db, db.read_atomic(session):
            if req.operation_id and Journal(db, session).get(req.operation_id).status != "preview":
                raise HTTPException(409, "预览已处理，请重新加载。")
            if not ctx.inputs_current(db):
                raise HTTPException(409, "歌曲分析输入已改变，请重新加载。")
            db.check_source_order(ctx.dirid, ctx.tid, [(t.song_id, t.song_type) for t in ctx.tracks])

    @router.post("/api/playlists/{dirid}/preview")
    async def preview_sort(dirid: int, req: PreviewSortRequest) -> dict[str, Any]:
        session = state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        check_source(req, session, ctx)
        if req.mode == SortMode.SMART_SHUFFLE and req.shuffle_seed is None:
            req.shuffle_seed = randbelow(2**31)
        try:
            res = await asyncio.to_thread(
                get_or_compute_sort,
                ctx,
                mode=req.mode,
                new_top_count=req.new_top_count,
                incremental_order_source=req.incremental_order_source,
                shuffle_seed=req.shuffle_seed,
                locked_positions=req.locked_positions,
                loop_closure=req.loop_closure,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return await asyncio.to_thread(
            confirmable_preview,
            state,
            session,
            ctx,
            res,
            load_source="memory",
            params=req.model_dump(mode="json"),
        )

    @router.post("/api/playlists/{dirid}/evaluate_custom")
    async def evaluate_custom_order(
        dirid: int, req: EvaluateCustomOrderRequest
    ) -> dict[str, Any]:
        session = state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        check_source(req, session, ctx)

        try:
            res = await asyncio.to_thread(
                evaluate_custom_order_result,
                ctx,
                req.ordered_indices,
                base_mode=req.base_mode,
                locked_positions=req.locked_positions,
                loop_closure=req.loop_closure,
                new_top_count=req.new_top_count,
                incremental_order_source=req.incremental_order_source,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        payload = await asyncio.to_thread(
            confirmable_preview,
            state,
            session,
            ctx,
            res,
            load_source="memory",
            params=req.model_dump(mode="json"),
        )
        payload["is_custom_order"] = True
        payload["mode_label"] = f"{MODE_LABELS.get(req.base_mode, req.base_mode.value)}（已手动微调）"
        return payload

    @router.post("/api/playlists/{dirid}/proof")
    async def sort_proof(dirid: int, req: SortProofRequest) -> dict[str, Any]:
        session = state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        check_source(req, session, ctx)

        use_loop = (
            default_loop_closure_for_mode(req.mode)
            if req.loop_closure is None
            else bool(req.loop_closure)
        )
        if req.ordered_indices is not None:
            order = list(req.ordered_indices)
            n = len(ctx.tracks)
            if len(order) != n or sorted(order) != list(range(n)):
                raise HTTPException(status_code=400, detail="提交的曲目顺序不是合法全排列。")
        else:
            try:
                res = await asyncio.to_thread(
                    get_or_compute_sort,
                    ctx,
                    mode=req.mode,
                    new_top_count=req.new_top_count,
                    incremental_order_source=req.incremental_order_source,
                    shuffle_seed=req.shuffle_seed,
                    locked_positions=req.locked_positions,
                    loop_closure=use_loop,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            order = list(res.ordered_indices)
            use_loop = res.loop_closure

        mode_label = req.mode_label or MODE_LABELS.get(req.mode, req.mode.value)
        if req.is_custom_order and "已手动微调" not in mode_label:
            mode_label = f"{mode_label}（已手动微调）"

        return await asyncio.to_thread(
            build_sort_proof_report,
            dirid=ctx.dirid,
            title=ctx.title,
            mode_value=req.mode.value,
            mode_label=mode_label,
            tracks=ctx.tracks,
            natives=ctx.natives,
            profiles=ctx.profiles,
            sim=ctx.sim,
            ordered_indices=order,
            loop_closure=use_loop,
            is_custom_order=req.is_custom_order,
            provider_key=ctx.provider_key,
        )

    @router.post("/api/playlists/{dirid}/compare")
    async def compare_modes(dirid: int, req: CompareModesRequest) -> dict[str, Any]:
        session = state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先加载目标歌单。")

        check_source(req, session, ctx)
        comparisons = await asyncio.to_thread(
            compare_playlist_modes,
            ctx,
            shuffle_seed=req.shuffle_seed,
            locked_positions=req.locked_positions,
            loop_closure=req.loop_closure,
        )
        return {
            "dirid": dirid,
            "title": ctx.title,
            "loop_closure": resolve_compare_loop_closure(req.loop_closure),
            "shuffle_seed": req.shuffle_seed,
            "comparisons": comparisons,
        }

    @router.post("/api/playlists/{dirid}/apply")
    async def apply_sort(dirid: int, req: ApplySortRequest) -> dict[str, Any]:
        session = state.begin_session(require_login=True)
        async with state.io_lock:
            with SongCacheDB(db_path) as db:
                journal = Journal(db, session)
                ctx = state.loaded.get(dirid)
                if ctx and sorted(req.ordered_indices) != list(range(len(ctx.tracks))):
                    raise HTTPException(400, "目标不是合法全排列。")
                op = journal.get(req.operation_id)
                if (
                    op.dirid != dirid
                    or op.plan["undo"]
                    or op.plan["mode"] != req.mode.value
                    or op.plan["order"] != req.ordered_indices
                ):
                    raise HTTPException(409, "确认目标不一致，请重新预览。")
                if op.status == "preview" and (
                    ctx is None
                    or ctx.operation_id != op.key
                    or ctx.tid != op.tid
                    or identities(ctx.tracks) != op.plan["source"]
                ):
                    raise HTTPException(409, "预览已过期，请重新加载。")
                client = None if state.demo_mode else await state.ensure_healthy_client_for_write()
                result, live = await execute(client, journal, state.settings.snapshot_dir, op)
                if live is not None:
                    state.catalog_by_dirid = {p.dirid: p for p in db.load_playlist_catalog()}
                    if (
                        not result.get('details_stale')
                        and ctx is not None
                        and ctx.operation_id == op.key
                        and state.loaded.get(dirid) is ctx
                    ):
                        refresh_context_after_apply(ctx, live, op.plan["order"])
                    else:
                        state.loaded.pop(dirid, None)
                return result

    @router.post("/api/playlists/{dirid}/recover")
    async def recover(dirid: int, req: RecoverRequest | None = None):
        session = state.begin_session(require_login=True)
        acknowledge = bool(req and req.acknowledge_conflict)
        req_op_id = req.operation_id if req else ""
        async with state.io_lock:
            with SongCacheDB(db_path) as db:
                journal = Journal(db, session)
                key = journal.pending(dirid)
                if not key:
                    raise HTTPException(409, "没有待核验操作，请重新加载。")
                if req and req.preview_id:
                    preview = journal.get(req.preview_id)
                    if preview.dirid != dirid or preview.tid != journal.get(key).tid or (
                        preview.status != "preview" and preview.key != key
                    ):
                        raise HTTPException(409, "核验预览已变化，请重新加载。")
                if acknowledge and req_op_id != key:
                    raise HTTPException(409, "核验操作号不匹配，请先执行只读核验再确认解除暂停。")
                client = None if state.demo_mode else await state.get_client()
                result, live = await execute(
                    client,
                    journal,
                    state.settings.snapshot_dir,
                    journal.get(key),
                    recover=True,
                    acknowledge_conflict=acknowledge,
                    conflict_token=req.conflict_token if req else "",
                )
                if live is not None or result.get("dismissed"):
                    state.loaded.pop(dirid, None)
                    state.catalog_by_dirid.clear()
                return result

    return router
