"""Localhost-only FastAPI backend assembler for QQmusic-Smart-Sorter Studio (`qmss ui`).

Security invariants:
- Intended strictly for 127.0.0.1 loopback binding.
- NEVER returns raw account cookies, keyring tokens, or LLM API keys.
- All cloud writes enforce total-count check, exact multiset validation, automatic snapshot
  backup, and cloud read-back verification via shared `services/`.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import Settings, get_settings
from ..qqmusic import PlaylistSafetyError
from ..runtime_paths import get_asset_path, get_static_dir
from ..services import create_demo_sandbox_workspace
from .routes import (
    build_auth_router,
    build_cache_router,
    build_lifecycle_router,
    build_playlists_router,
    build_settings_router,
    build_sort_router,
)
from .state import StudioState

STATIC_DIR = get_static_dir()
STATIC_INDEX_PATH = STATIC_DIR / "index.html"
APP_ICON_PATH = get_asset_path("assets", "app_icon.ico")


def create_web_app(
    settings: Settings | None = None,
    *,
    env_path: Path | None = None,
    auto_exit_grace_seconds: float = 0.0,
    shutdown_callback: Callable[[], None] | None = None,
    demo_mode: bool = False,
    demo_cleanup: Callable[[], None] | None = None,
) -> FastAPI:
    """Build and configure the modular localhost FastAPI app."""
    cfg = settings or get_settings()
    state = StudioState(
        cfg,
        env_path=env_path,
        auto_exit_grace_seconds=auto_exit_grace_seconds,
        shutdown_callback=shutdown_callback,
        demo_mode=demo_mode,
        demo_cleanup=demo_cleanup,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        state.lifecycle.start()
        try:
            yield
        finally:
            await state.close()

    app = FastAPI(
        title="QQmusic-Smart-Sorter Studio",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.studio = state

    @app.exception_handler(PlaylistSafetyError)
    async def unsafe(_request: Request, exc: PlaylistSafetyError):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _exc: RequestValidationError):
        return JSONResponse({"detail": "请求参数无效，请检查输入。"}, status_code=422)

    @app.middleware("http")
    async def _track_requests_and_no_cache(request: Request, call_next):
        path = request.url.path
        is_lifecycle = path.startswith("/api/lifecycle/")
        if not is_lifecycle:
            state.in_flight_requests += 1
        try:
            response = await call_next(request)
        except Exception:
            # Never let SDK exception bodies reach the ASGI traceback or HTTP client.
            if not path.startswith("/api/"):
                raise
            return JSONResponse({"detail": "请求未完成，请检查连接。如涉及同步，请先核验云端结果。"},
                                status_code=500)
        finally:
            if not is_lifecycle:
                state.in_flight_requests = max(0, state.in_flight_requests - 1)
        if path.startswith("/static/") or path == "/":
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index_page() -> HTMLResponse:
        if not STATIC_INDEX_PATH.exists():
            raise HTTPException(status_code=500, detail="Web UI asset missing.")
        return HTMLResponse(STATIC_INDEX_PATH.read_text(encoding="utf-8"))

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        if not APP_ICON_PATH.exists():
            raise HTTPException(status_code=404, detail="Icon not found.")
        return FileResponse(APP_ICON_PATH, media_type="image/x-icon")

    @app.get("/api/health", include_in_schema=False)
    async def health_check() -> dict[str, object]:
        """Side-effect-free instance probe (NEVER touches OS keyring, SQLite, or user files)."""
        return {
            "ok": True,
            "app": "qqmusic-smart-sorter",
            "version": __version__,
            "demo_mode": state.demo_mode,
        }

    app.include_router(build_auth_router(state))
    app.include_router(build_settings_router(state))
    app.include_router(build_lifecycle_router(state))
    app.include_router(build_playlists_router(state))
    app.include_router(build_sort_router(state))
    app.include_router(build_cache_router(state))

    return app


def create_demo_web_app(
    *,
    auto_exit_grace_seconds: float = 0.0,
    shutdown_callback: Callable[[], None] | None = None,
) -> FastAPI:
    """Build a fully isolated, zero-account, zero-API-key interactive demo Studio app."""
    ws = create_demo_sandbox_workspace()
    return create_web_app(
        ws.settings,
        env_path=ws.env_path,
        auto_exit_grace_seconds=auto_exit_grace_seconds,
        shutdown_callback=shutdown_callback,
        demo_mode=True,
        demo_cleanup=ws.cleanup,
    )
