"""Status and built-in browser QR authentication routes."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException

from ... import __version__
from ...config import SortMode
from ...services import (
    DEMO_HERO_DIRID,
    MODE_LABELS,
    format_provider_chip_text,
    make_demo_qr_data_url,
)
from ...services.account_service import snapshot
from ...sorting import default_loop_closure_for_mode
from ...storage import SongCacheDB
from ..schemas import StartQRLoginRequest
from ..state import StudioState


def build_auth_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["auth"])

    @router.get("/api/status")
    async def get_status() -> dict[str, Any]:
        cfg = state.settings
        auth_info = state.get_auth_summary(force_reload=True)
        with SongCacheDB(state.db_path) as db:
            cache_stats = db.stats()

        return {
            "version": __version__,
            "demo_mode": state.demo_mode,
            "demo_default_dirid": DEMO_HERO_DIRID if state.demo_mode else None,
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
        method = (req.method if req is not None else "wx").strip().lower()
        if state.demo_mode:
            if method not in {"wx", "qq", "mobile"}:
                raise HTTPException(status_code=400, detail=f"不支持的扫码通道：{method}")
            sid = f"demo-{uuid.uuid4().hex[:10]}"
            channel_names = {"wx": "微信扫码", "qq": "QQ 扫码", "mobile": "QQ 音乐 App 扫码"}
            payload = {
                "session_id": sid,
                "method": method,
                "status": "scan",
                "qr_data_url": make_demo_qr_data_url(method),
                "message": (
                    f"体验沙盒预览（{channel_names[method]}）：正式使用时运行 `qmss ui` "
                    "即可直接扫码登录，凭证仅加密存入本机系统钥匙串。"
                ),
            }
            state.demo_qr_sessions[sid] = payload
            return payload
        try:
            before = snapshot(state.db_path, state.make_store())
            return await state.qr_auth.start_session(
                method=method,
                on_authenticated=lambda cred: state.on_login_authenticated(cred, before),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="扫码登录失败，请检查登录方式与网络。") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail="扫码登录失败，请检查登录方式与网络。") from exc

    @router.get("/api/auth/qr/{session_id}")
    async def poll_qr_login(session_id: str) -> dict[str, Any]:
        if state.demo_mode:
            demo_sess = state.demo_qr_sessions.get(session_id)
            if demo_sess is None:
                raise HTTPException(status_code=404, detail="演示扫码预览已关闭。")
            return {
                "session_id": session_id,
                "method": demo_sess["method"],
                "status": "scan",
                "message": demo_sess["message"],
            }
        status = state.qr_auth.get_status(session_id)
        if status is None:
            raise HTTPException(status_code=404, detail="扫码会话不存在或已过期，请重新获取二维码。")
        return status

    @router.post("/api/auth/qr/{session_id}/cancel")
    async def cancel_qr_login(session_id: str) -> dict[str, Any]:
        if state.demo_mode:
            existed = state.demo_qr_sessions.pop(session_id, None) is not None
            return {"ok": existed, "session_id": session_id}
        cancelled = await state.qr_auth.cancel_session(session_id)
        return {"ok": cancelled, "session_id": session_id}

    @router.post("/api/auth/logout")
    async def logout_account() -> dict[str, Any]:
        if state.demo_mode:
            return {
                "ok": True,
                "removed": False,
                "auth": state.get_auth_summary(),
                "message": "当前处于零账号体验沙盒，未读取或修改任何真实系统钥匙串凭证。",
            }
        removed = await state.logout()
        return {
            "ok": True,
            "removed": removed,
            "auth": state.get_auth_summary(force_reload=True),
            "message": "已清除本机系统钥匙串中的 QQ 音乐登录凭证。" if removed else "当前未保存登录凭证。",
        }

    return router
