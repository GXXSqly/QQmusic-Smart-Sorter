"""Sorting preview, drag-and-drop custom evaluation, empirical proof, mode comparison, and guarded cloud apply routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ...config import SortMode
from ...qqmusic import PlaylistSafetyError
from ...services import (
    FULL_COMPARE_MODES,
    MODE_LABELS,
    apply_playlist_order_safe,
    build_sort_proof_report,
    get_or_compute_sort,
)
from ...sorting import (
    SortResult,
    compute_fusion_similarity_matrix,
    default_loop_closure_for_mode,
    evaluate_order_smoothness,
)
from ...storage import SnapshotManager, SnapshotSongEntry, SongCacheDB
from ..schemas import (
    ApplySortRequest,
    CompareModesRequest,
    EvaluateCustomOrderRequest,
    PreviewSortRequest,
    SortProofRequest,
)
from ..serializers import serialize_preview
from ..state import StudioState


def build_sort_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["sort"])
    db_path = state.db_path

    @router.post("/api/playlists/{dirid}/preview")
    async def preview_sort(dirid: int, req: PreviewSortRequest) -> dict[str, Any]:
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先点击左侧歌单完成加载。")
        try:
            res = get_or_compute_sort(
                ctx,
                mode=req.mode,
                new_top_count=req.new_top_count,
                shuffle_seed=req.shuffle_seed,
                locked_positions=req.locked_positions,
                loop_closure=req.loop_closure,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return serialize_preview(ctx, res, load_source="memory")

    @router.post("/api/playlists/{dirid}/evaluate_custom")
    async def evaluate_custom_order(
        dirid: int, req: EvaluateCustomOrderRequest
    ) -> dict[str, Any]:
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
        if ctx.anchor_song_ids is not None and ctx.added_since_baseline > 0:
            old_set = set(ctx.anchor_song_ids)
            inserted_indices = [
                idx for idx, track in enumerate(ctx.tracks) if track.song_id not in old_set
            ]

        cleaned_locks = {
            int(k): int(v)
            for k, v in req.locked_positions.items()
            if 0 <= int(k) < n and 0 <= int(v) < n
        }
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
        payload = serialize_preview(ctx, res, load_source="memory")
        payload["is_custom_order"] = True
        payload["mode_label"] = f"{MODE_LABELS.get(req.base_mode, req.base_mode.value)}（已手动微调）"
        return payload

    @router.post("/api/playlists/{dirid}/proof")
    async def sort_proof(dirid: int, req: SortProofRequest) -> dict[str, Any]:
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
        ctx = state.loaded.get(dirid)
        if ctx is None:
            raise HTTPException(status_code=404, detail="请先加载并预览歌单后再执行同步。")

        n = len(ctx.tracks)
        if len(req.ordered_indices) != n or sorted(req.ordered_indices) != list(range(n)):
            raise HTTPException(status_code=400, detail="提交的曲目索引不是合法全排列，已拒绝写回。")

        reordered_tracks = [ctx.tracks[i] for i in req.ordered_indices]
        if state.demo_mode:
            if req.ordered_indices == list(range(n)):
                return {
                    "ok": True,
                    "changed": False,
                    "cloud_update_time": 0,
                    "message": "（沙盒演练）当前曲序与目标顺序完全一致，无需重复写回。",
                }
            snap_mgr = SnapshotManager(state.settings.snapshot_dir)
            before_entries = [
                SnapshotSongEntry(
                    song_id=t.song_id,
                    song_type=t.song_type,
                    song_mid=t.song_mid,
                    title=t.title,
                    singers=list(t.singers),
                )
                for t in ctx.tracks
            ]
            after_entries = [
                SnapshotSongEntry(
                    song_id=t.song_id,
                    song_type=t.song_type,
                    song_mid=t.song_mid,
                    title=t.title,
                    singers=list(t.singers),
                )
                for t in reordered_tracks
            ]
            snap, _ = snap_mgr.create_snapshot(
                dirid=ctx.dirid,
                tid=ctx.tid,
                playlist_title=ctx.title,
                mode=req.mode.value,
                provider_key=ctx.provider_key,
                before_songs=before_entries,
                after_songs=after_entries,
                score_before=req.score_before,
                score_after=req.score_after,
            )
            with SongCacheDB(db_path) as db:
                db.save_playlist_tracks_cache(
                    dirid=ctx.dirid,
                    tid=ctx.tid,
                    title=ctx.title,
                    declared_total=n,
                    tracks=[t.to_dict() for t in reordered_tracks],
                    cloud_update_time=0,
                )
                db.save_playlist_state(
                    dirid=ctx.dirid,
                    tid=ctx.tid,
                    title=ctx.title,
                    song_ids=[t.song_id for t in reordered_tracks],
                )
            ctx.tracks = list(reordered_tracks)
            ctx.natives = [ctx.natives[i] for i in req.ordered_indices]
            ctx.profiles = [ctx.profiles[i] for i in req.ordered_indices]
            ctx.sim = compute_fusion_similarity_matrix(ctx.natives, ctx.profiles)
            ctx.anchor_song_ids = [t.song_id for t in ctx.tracks]
            ctx.added_since_baseline = 0
            ctx.removed_since_baseline = 0
            ctx.sort_cache.clear()
            return {
                "ok": True,
                "changed": True,
                "cloud_update_time": 0,
                "snapshot_id": snap.snapshot_id,
                "verified_count": n,
                "total": n,
                "message": "（沙盒演练）已通过 4 道安全锁模拟写回并自动生成快照！可点右上角「历史快照 / 还原」体验一键无损恢复。",
            }

        known_ut = 0
        cat_item = state.catalog_by_dirid.get(ctx.dirid)
        if cat_item is not None and cat_item.cloud_update_time > 0:
            known_ut = cat_item.cloud_update_time

        async with state.io_lock:
            client = await state.ensure_healthy_client_for_write()
            try:
                with SongCacheDB(db_path) as db:
                    outcome = await apply_playlist_order_safe(
                        client=client,
                        db=db,
                        snapshot_dir=state.settings.snapshot_dir,
                        dirid=ctx.dirid,
                        tid=ctx.tid,
                        title=ctx.title,
                        mode_value=req.mode.value,
                        provider_key=ctx.provider_key,
                        target_tracks=reordered_tracks,
                        score_before=req.score_before,
                        score_after=req.score_after,
                        known_cloud_update_time=known_ut,
                    )
            except PlaylistSafetyError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"QQ 音乐云端写回失败（已中止且未损坏歌单）：{exc}") from exc

        if outcome.saved_catalog:
            state.catalog_by_dirid = {pl.dirid: pl for pl in outcome.saved_catalog}

        if outcome.ok:
            if outcome.changed:
                ctx.tracks = list(outcome.verified_tracks)
                ctx.natives = [ctx.natives[i] for i in req.ordered_indices]
                ctx.profiles = [ctx.profiles[i] for i in req.ordered_indices]
                ctx.sim = compute_fusion_similarity_matrix(ctx.natives, ctx.profiles)
            else:
                ctx.tracks = list(outcome.verified_tracks)
            ctx.anchor_song_ids = [t.song_id for t in ctx.tracks]
            ctx.added_since_baseline = 0
            ctx.removed_since_baseline = 0
            ctx.sort_cache.clear()

        payload: dict[str, Any] = {
            "ok": outcome.ok,
            "changed": outcome.changed,
            "cloud_update_time": outcome.cloud_update_time,
            "message": outcome.message,
        }
        if outcome.changed:
            payload.update(
                {
                    "snapshot_id": outcome.snapshot_id,
                    "verified_count": outcome.verified_count,
                    "total": outcome.total,
                }
            )
        return payload

    return router
