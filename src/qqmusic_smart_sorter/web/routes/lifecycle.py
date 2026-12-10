"""Browser-tab WebSocket presence & HTTP fallback lifecycle endpoints."""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..schemas import ByeRequest, HeartbeatRequest
from ..state import StudioState


def build_lifecycle_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["lifecycle"])

    @router.websocket("/api/lifecycle/ws")
    async def lifecycle_ws(websocket: WebSocket) -> None:
        """Persistent tab presence channel (immune to Chromium background timer throttling)."""
        await websocket.accept()
        conn_id = uuid.uuid4().hex
        state.lifecycle.register_ws(conn_id)
        try:
            await websocket.send_json({"type": "hello", "ok": True})
            while not state.lifecycle.is_closing:
                raw = await websocket.receive_text()
                try:
                    msg = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    msg = {}
                msg_type = msg.get("type") if isinstance(msg, dict) else ""
                if msg_type == "wake":
                    snap = state.lifecycle.record_client_wake()
                    await websocket.send_json({"type": "wake_ack", "ok": True, "wake_events": snap["wake_events"]})
                elif msg_type == "ping":
                    await websocket.send_json({"type": "pong", "ok": True})
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            state.lifecycle.unregister_ws(conn_id)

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
