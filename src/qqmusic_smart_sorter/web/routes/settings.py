"""Browser-safe settings inspection, atomic `.env` persistence, and AI connectivity probe routes."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException

from ...config import AIProviderMode, Settings
from ...providers import format_safe_upstream_error
from ...services import (
    build_settings_view,
    merge_settings_patch,
    test_ai_provider_connectivity,
    update_env_file,
)
from ...services.privacy import set_lyric_privacy, sync_lyric_privacy
from ...services.settings_service import ConfigConflictError, env_file_lock, env_fingerprint
from ...storage import SongCacheDB
from ..schemas import TestAIConnectivityRequest, UpdateSettingsRequest
from ..state import StudioState


def build_settings_router(state: StudioState) -> APIRouter:
    router = APIRouter(tags=["settings"])

    @router.get("/api/settings")
    async def get_settings_view() -> dict[str, Any]:
        def _load():
            if not state.demo_mode and env_fingerprint(state.env_path) != state.env_fingerprint:
                with env_file_lock(state.env_path):
                    _reload_from_file()
            with SongCacheDB(state.db_path) as db:
                stats = db.stats()
                size_kb = round(db.db_size_bytes() / 1024.0, 1)
                resolved_db_path = str(db.db_path.resolve())
            return stats, size_kb, resolved_db_path

        stats, size_kb, resolved_db_path = await asyncio.to_thread(_load)
        view = build_settings_view(state.settings, env_path=state.env_path)
        if state.demo_mode:
            view["env_path"] = "演示沙盒隔离配置（不读写本机 .env）"
            resolved_db_path = "隔离演示沙盒 SQLite（退出自动清理）"
        view["cache_stats"] = stats
        view["db_path"] = resolved_db_path
        view["db_size_kb"] = size_kb
        view["demo_mode"] = state.demo_mode
        view["config_version"] = state.env_fingerprint
        return view

    def _reload_from_file() -> None:
        """Adopt the latest `.env` (written by another window/instance) without mixing versions."""
        cur = state.settings
        fresh = Settings(_env_file=state.env_path).model_copy(
            update={"data_dir": cur.data_dir, "snapshot_dir": cur.snapshot_dir}
        )
        effective = sync_lyric_privacy(state.db_path, fresh.include_lyric)
        if effective != fresh.include_lyric:
            fresh = fresh.model_copy(update={"include_lyric": effective})
        state.env_fingerprint = fresh._env_snapshot[1]
        state.apply_updated_settings(fresh)

    @router.put("/api/settings")
    async def save_settings(req: UpdateSettingsRequest) -> dict[str, Any]:
        if (
            not state.demo_mode
            and req.config_version != state.env_fingerprint
        ):
            raise HTTPException(409, "设置页内容已过期（其他标签页或窗口已保存过），请重新打开设置后再保存。")
        try:
            new_settings, env_updates = merge_settings_patch(
                state.settings,
                include_lyric=req.include_lyric,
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
            if not state.demo_mode:
                # Locked read-check-write: refuses if `.env` changed since this process read it.
                saved_fingerprint = await asyncio.to_thread(
                    update_env_file,
                    state.env_path,
                    env_updates,
                    expected_fingerprint=state.env_fingerprint,
                    privacy_db=state.db_path,
                )
        except ConfigConflictError as exc:
            def _reload_locked():
                with env_file_lock(state.env_path):
                    _reload_from_file()

            await asyncio.to_thread(_reload_locked)
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="请检查配置值、接口地址和模型设置。") from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail="写入本地配置文件失败。") from exc

        if state.demo_mode and req.include_lyric is not None:
            # Explicit user choice: shared by every CLI / web process / task on this data dir.
            set_lyric_privacy(state.db_path, new_settings.include_lyric)
        if not state.demo_mode:
            # Re-read through the same source rules as a fresh CLI or web instance.
            def _verify_and_read():
                with env_file_lock(state.env_path):
                    if env_fingerprint(state.env_path) != saved_fingerprint:
                        _reload_from_file()
                        return None
                    return Settings(_env_file=state.env_path)

            fresh = await asyncio.to_thread(_verify_and_read)
            if fresh is None:
                raise HTTPException(409, "配置已再次变化，请重新打开设置。")
            saved = {
                name: getattr(fresh, name) for name, field in Settings.model_fields.items()
                if field.alias in env_updates
            }
            new_settings = new_settings.model_copy(update=saved)
            new_settings._environment_fields = fresh._environment_fields
            new_settings._env_snapshot = fresh._env_snapshot
            state.env_fingerprint = saved_fingerprint
        state.apply_updated_settings(new_settings)
        view = build_settings_view(state.settings, env_path=state.env_path)
        view["config_version"] = state.env_fingerprint
        if state.demo_mode:
            view["env_path"] = "演示沙盒隔离配置（不读写本机 .env）"
            view["demo_mode"] = True
        return {
            "ok": True,
            "message": (
                "（沙盒演练）设置已在当前演示会话即时生效，未修改本机真实 .env 文件！"
                if state.demo_mode
                else "设置已安全保存至本地 .env 并即时生效！"
            ),
            "settings": view,
        }

    @router.post("/api/settings/test_ai")
    async def test_ai_settings(req: TestAIConnectivityRequest | None = None) -> dict[str, Any]:
        if not state.demo_mode and (
            (req and req.config_version is not None and req.config_version != state.env_fingerprint)
            or env_fingerprint(state.env_path) != state.env_fingerprint
        ):
            raise HTTPException(409, "设置已变化，请重新打开设置后再测试。")
        try:
            if req is not None:
                candidate, _ = merge_settings_patch(
                    state.settings,
                    include_lyric=req.include_lyric,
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
            if state.demo_mode and candidate.ai_provider != AIProviderMode.NATIVE_ONLY:
                return {
                    "ok": True,
                    "provider": candidate.ai_provider.value,
                    "message": "体验沙盒离线示例响应（正式使用时运行 `qmss ui` 并填入自己的 API Key 即可实时探测）",
                    "primary_genre": "华语流行",
                    "sub_genre": "校园民谣摇滚",
                    "energy": 5.8,
                    "valence": 5.4,
                    "tempo_feel": 5.6,
                    "acousticness": 6.4,
                    "embedding_dim": 768,
                    "embedding_model": candidate.gemini_embedding_model
                    if candidate.ai_provider
                    in {AIProviderMode.GEMINI_AI_STUDIO, AIProviderMode.GEMINI_VERTEX}
                    else (candidate.openai_embedding_model or "TF-IDF"),
                    "vibe_summary": "清亮木吉他扫弦与校园青春律动，情绪温暖怀旧。",
                }
            from ...providers.send_policy import reset_lyric_gate, set_lyric_gate
            gate = state.outbound_gate(state.settings)
            gate()
            token = set_lyric_gate(gate)
            try:
                return await test_ai_provider_connectivity(candidate)
            finally:
                reset_lyric_gate(token)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="请检查配置值、接口地址和模型设置。") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=format_safe_upstream_error(exc, action="AI 连通性测试失败")) from exc

    return router
