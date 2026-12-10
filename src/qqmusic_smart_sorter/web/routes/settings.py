"""Browser-safe settings inspection, atomic `.env` persistence, and AI connectivity probe routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ...services import (
    build_settings_view,
    merge_settings_patch,
    test_ai_provider_connectivity,
    update_env_file,
)
from ...storage import SongCacheDB
from ..schemas import TestAIConnectivityRequest, UpdateSettingsRequest
from ..state import StudioState


def build_settings_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["settings"])

    @router.get("/api/settings")
    async def get_settings_view() -> dict[str, Any]:
        with SongCacheDB(state.db_path) as db:
            stats = db.stats()
            size_kb = round(db.db_size_bytes() / 1024.0, 1)
            resolved_db_path = str(db.db_path.resolve())
        view = build_settings_view(state.settings, env_path=state.env_path)
        view["cache_stats"] = stats
        view["db_path"] = resolved_db_path
        view["db_size_kb"] = size_kb
        return view

    @router.put("/api/settings")
    async def save_settings(req: UpdateSettingsRequest) -> dict[str, Any]:
        try:
            new_settings, env_updates = merge_settings_patch(
                state.settings,
                ai_provider=req.ai_provider,
                gemini_api_key=req.gemini_api_key,
                clear_gemini_api_key=req.clear_gemini_api_key,
                gemini_model=req.gemini_model,
                gemini_embedding_model=req.gemini_embedding_model,
                gemini_thinking_level=req.gemini_thinking_level,
                google_cloud_project=req.google_cloud_project,
                google_cloud_location=req.google_cloud_location,
                openai_base_url=req.openai_base_url,
                openai_api_key=req.openai_api_key,
                clear_openai_api_key=req.clear_openai_api_key,
                openai_model=req.openai_model,
                openai_embedding_model=req.openai_embedding_model,
            )
            update_env_file(state.env_path, env_updates)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"写入本地 .env 配置文件失败：{exc}") from exc

        state.apply_updated_settings(new_settings)
        view = build_settings_view(state.settings, env_path=state.env_path)
        return {
            "ok": True,
            "message": "设置已安全保存至本地 .env 并即时生效！",
            "settings": view,
        }

    @router.post("/api/settings/test_ai")
    async def test_ai_settings(req: TestAIConnectivityRequest | None = None) -> dict[str, Any]:
        try:
            if req is not None:
                candidate, _ = merge_settings_patch(
                    state.settings,
                    ai_provider=req.ai_provider,
                    gemini_api_key=req.gemini_api_key,
                    clear_gemini_api_key=req.clear_gemini_api_key,
                    gemini_model=req.gemini_model,
                    gemini_embedding_model=req.gemini_embedding_model,
                    gemini_thinking_level=req.gemini_thinking_level,
                    google_cloud_project=req.google_cloud_project,
                    google_cloud_location=req.google_cloud_location,
                    openai_base_url=req.openai_base_url,
                    openai_api_key=req.openai_api_key,
                    clear_openai_api_key=req.clear_openai_api_key,
                    openai_model=req.openai_model,
                    openai_embedding_model=req.openai_embedding_model,
                )
            else:
                candidate = state.settings
            return await test_ai_provider_connectivity(candidate)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"AI 连通性测试失败：{exc}") from exc

    return router
