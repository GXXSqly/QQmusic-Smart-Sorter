"""Sorting preview, drag-and-drop custom evaluation, empirical proof, mode comparison, and guarded cloud apply routes."""

from __future__ import annotations

from secrets import randbelow
from typing import Any

from fastapi import APIRouter, HTTPException

from ...config import SortMode
from ...services import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    build_sort_proof_report,
    compute_track_baseline_diff,
    get_or_compute_sort,
)
from ...services.writeback import execute, identities
from ...sorting import (
    SortResult,
    compute_fusion_similarity_matrix,
    default_loop_closure_for_mode,
    evaluate_order_smoothness,
)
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
from ..serializers import confirmable_preview
from ..state import StudioState


def build_sort_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["sort"])
    db_path = state.db_path

    @router.post("/api/playlists/{dirid}/preview")
    async def preview_sort(dirid: int, req: PreviewSortRequest) -> dict[str, Any]:
        session = state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        if req.mode == SortMode.SMART_SHUFFLE and req.shuffle_seed is None:
            req.shuffle_seed = randbelow(2**31)
        try:
            res = get_or_compute_sort(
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
        return confirmable_preview(state, session, ctx, res, load_source="memory", params=req.model_dump(mode="json"))

    @router.post("/api/playlists/{dirid}/evaluate_custom")
    async def evaluate_custom_order(
        dirid: int, req: EvaluateCustomOrderRequest
    ) -> dict[str, Any]:
        session = state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")

        n = len(ctx.tracks)
        if len(req.ordered_indices) != n or sorted(req.ordered_indices) != list(range(n)):
            raise HTTPException(status_code=400, detail="提交的自定义曲目顺序不是合法全排列。")

        orig_order = list(range(n))
        custom_order = list(req.ordered_indices)
        use_loop = (
            default_loop_closure_for_mode(req.base_mode)
            if req.loop_closure is None
            else bool(req.loop_closure)
        )
        score_before, min_before = evaluate_order_smoothness(orig_order, ctx.sim, cyclic=use_loop)
        score_after, min_after = evaluate_order_smoothness(custom_order, ctx.sim, cyclic=use_loop)
        seams_before = [
            round(float(ctx.sim[orig_order[i], orig_order[i + 1]]), 4) for i in range(n - 1)
        ]
        seams_after = [
            round(float(ctx.sim[custom_order[i], custom_order[i + 1]]), 4) for i in range(n - 1)
        ]
        loop_before = round(float(ctx.sim[orig_order[-1], orig_order[0]]), 4) if n >= 2 else None
        loop_after = round(float(ctx.sim[custom_order[-1], custom_order[0]]), 4) if n >= 2 else None

        inserted_indices: list[int] = []
        if ctx.anchor_song_ids is not None or ctx.anchor_song_pairs is not None:
            _a, _r, inserted_indices, _ambig, _drifted = compute_track_baseline_diff(
                [(t.song_id, t.song_type) for t in ctx.tracks],
                ctx.anchor_song_ids,
                ctx.anchor_song_pairs,
            )

        cleaned_locks = {
            int(k): int(v)
            for k, v in req.locked_positions.items()
            if 0 <= int(k) < n and 0 <= int(v) < n
        }
        if len(cleaned_locks) != len(req.locked_positions):
            raise HTTPException(400, "锁定位置超出歌单范围。")
        res = SortResult(
            mode=req.base_mode,
            ordered_indices=custom_order,
            score_before=score_before,
            score_after=score_after,
            min_seam_before=min_before,
            min_seam_after=min_after,
            seams_before=seams_before,
            seams_after=seams_after,
            loop_closure=use_loop,
            loop_seam_before=loop_before,
            loop_seam_after=loop_after,
            block_labels=None,
            inserted_indices=inserted_indices,
            locked_positions=cleaned_locks,
        )
        payload = confirmable_preview(state, session, ctx, res, load_source="memory", params=req.model_dump(mode="json"))
        payload["is_custom_order"] = True
        payload["mode_label"] = f"{MODE_LABELS.get(req.base_mode, req.base_mode.value)}（已手动微调）"
        return payload

    @router.post("/api/playlists/{dirid}/proof")
    async def sort_proof(dirid: int, req: SortProofRequest) -> dict[str, Any]:
        state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")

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
                res = get_or_compute_sort(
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

        return build_sort_proof_report(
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
        )

    @router.post("/api/playlists/{dirid}/compare")
    async def compare_modes(dirid: int, req: CompareModesRequest) -> dict[str, Any]:
        state.begin_session()
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先加载目标歌单。")

        comparisons = []
        for mode in FULL_COMPARE_MODES:
            res = get_or_compute_sort(
                ctx,
                mode=mode,
                shuffle_seed=req.shuffle_seed if mode == SortMode.SMART_SHUFFLE else None,
                locked_positions=req.locked_positions,
                loop_closure=req.loop_closure,
            )
            delta_pct = (
                ((res.score_after - res.score_before) / res.score_before * 100.0)
                if res.score_before > 1e-6
                else 0.0
            )
            comparisons.append(
                {
                    "mode": mode.value,
                    "label": MODE_LABELS[mode],
                    "score_before": round(res.score_before, 4),
                    "score_after": round(res.score_after, 4),
                    "delta_pct": round(delta_pct, 1),
                    "min_seam_before": round(res.min_seam_before, 4),
                    "min_seam_after": round(res.min_seam_after, 4),
                    "loop_closure": res.loop_closure,
                    "loop_seam_before": res.loop_seam_before,
                    "loop_seam_after": res.loop_seam_after,
                    "after_energies": [round(ctx.profiles[i].energy, 2) for i in res.ordered_indices],
                    "head_title": ctx.tracks[res.ordered_indices[0]].title,
                    "mid_title": ctx.tracks[res.ordered_indices[len(ctx.tracks) // 2]].title,
                    "tail_title": ctx.tracks[res.ordered_indices[-1]].title,
                    "block_count": len(set(res.block_labels)) if res.block_labels else None,
                }
            )
        return {"dirid": dirid, "title": ctx.title, "comparisons": comparisons}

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
                if (op.dirid != dirid or op.plan["undo"] or op.plan["mode"] != req.mode.value
                        or op.plan["order"] != req.ordered_indices):
                    raise HTTPException(409, "确认目标不一致，请重新预览。")
                if op.status == "preview" and (ctx is None or ctx.operation_id != op.key
                        or ctx.tid != op.tid or identities(ctx.tracks) != op.plan["source"]):
                    raise HTTPException(409, "预览已过期，请重新加载。")
                client = None if state.demo_mode else await state.ensure_healthy_client_for_write()
                result, live = await execute(client, journal, state.settings.snapshot_dir, op)
                if live is not None:
                    state.catalog_by_dirid = {p.dirid:p for p in db.load_playlist_catalog()}
                    if ctx is not None and ctx.operation_id == op.key and state.loaded.get(dirid) is ctx:
                        order = op.plan["order"]
                        ctx.tracks = live
                        ctx.natives = [ctx.natives[i] for i in order]
                        ctx.profiles = [ctx.profiles[i] for i in order]
                        ctx.sim = compute_fusion_similarity_matrix(ctx.natives, ctx.profiles)
                        ctx.anchor_song_ids = [t.song_id for t in live]
                        ctx.anchor_song_pairs = [(t.song_id, t.song_type) for t in live]
                        ctx.baseline_ambiguous = False
                        ctx.added_since_baseline = ctx.removed_since_baseline = 0
                        ctx.sort_cache.clear()
                        ctx.operation_id = ""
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
                )
                if live is not None or result.get("dismissed"):
                    state.loaded.pop(dirid, None)
                    state.catalog_by_dirid.clear()
                return result

    return router
