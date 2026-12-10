"""Browser-tab heartbeat & sleep-wake lifecycle endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..schemas import ByeRequest, HeartbeatRequest
from ..state import StudioState


def build_lifecycle_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["lifecycle"])

    @router.post("/api/lifecycle/heartbeat")
    async def heartbeat(req: HeartbeatRequest) -> dict[str, Any]:
        return state.lifecycle.record_heartbeat(req.client_id, wake=req.wake)

    @router.post("/api/lifecycle/bye")
    async def bye(req: ByeRequest) -> dict[str, Any]:
        return state.lifecycle.record_bye(req.client_id)

    @router.get("/api/lifecycle/status")
    async def lifecycle_status() -> dict[str, Any]:
        return state.lifecycle.snapshot()

    return router
