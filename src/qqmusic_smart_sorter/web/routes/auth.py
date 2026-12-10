"""Status and built-in browser QR authentication routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ... import __version__
from ...config import SortMode
from ...services import MODE_LABELS, format_provider_chip_text
from ...sorting import default_loop_closure_for_mode
from ...storage import SongCacheDB
from ..schemas import StartQRLoginRequest
from ..state import StudioState


def build_auth_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["auth"])

    @router.get("/api/status")
    async def get_status() -> dict[str, Any]:
        cfg = state.settings
        auth_info = state.get_auth_summary()
        with SongCacheDB(state.db_path) as db:
            cache_stats = db.stats()

        return {
            "version": __version__,
            "auth": auth_info,
            "default_provider": cfg.ai_provider.value,
            "provider_chip": format_provider_chip_text(cfg),
            "gemini_model": cfg.gemini_model,
            "gemini_embedding_model": cfg.gemini_embedding_model,
            "gemini_thinking_level": cfg.gemini_thinking_level,
            "openai_model": cfg.openai_model or "",
            "has_gemini_key": bool(cfg.gemini_api_key),
            "has_openai_endpoint": bool(cfg.openai_base_url and cfg.openai_model),
            "auto_exit_enabled": state.lifecycle.enabled,
            "cache_stats": cache_stats,
            "modes": [
                {
                    "id": m.value,
                    "label": MODE_LABELS[m],
                    "default_loop_closure": default_loop_closure_for_mode(m),
                }
                for m in SortMode
            ],
        }

    @router.post("/api/auth/qr/start")
    async def start_qr_login(req: StartQRLoginRequest | None = None) -> dict[str, Any]:
        method = req.method if req is not None else "wx"
        try:
            return await state.qr_auth.start_session(
                method=method,
                on_authenticated=state.on_login_authenticated,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"获取 QQ 音乐登录二维码失败：{exc}") from exc

    @router.get("/api/auth/qr/{session_id}")
    async def poll_qr_login(session_id: str) -> dict[str, Any]:
        status = state.qr_auth.get_status(session_id)
        if status is None:
            raise HTTPException(status_code=404, detail="扫码会话不存在或已过期，请重新获取二维码。")
        return status

    @router.post("/api/auth/qr/{session_id}/cancel")
    async def cancel_qr_login(session_id: str) -> dict[str, Any]:
        cancelled = await state.qr_auth.cancel_session(session_id)
        return {"ok": cancelled, "session_id": session_id}

    @router.post("/api/auth/logout")
    async def logout_account() -> dict[str, Any]:
        removed = await state.logout()
        return {
            "ok": True,
            "removed": removed,
            "auth": state.get_auth_summary(force_reload=True),
            "message": "已清除本机系统钥匙串中的 QQ 音乐登录凭证。" if removed else "当前未保存登录凭证。",
        }

    return router
