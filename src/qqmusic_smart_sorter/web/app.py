"""Localhost-only FastAPI backend assembler for QQmusic-Smart-Sorter Studio (`qmss ui`).

Security invariants:
- Intended strictly for 127.0.0.1 loopback binding.
- NEVER returns raw account cookies, keyring tokens, or LLM API keys.
- All cloud writes enforce total-count check, exact multiset validation, automatic snapshot
  backup, and cloud read-back verification via shared `services/`.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import Settings, get_settings
from .routes import (
    build_auth_router,
    build_cache_router,
    build_playlists_router,
    build_sort_router,
)
from .state import StudioState

STATIC_DIR = Path(__file__).parent / "static"
STATIC_INDEX_PATH = STATIC_DIR / "index.html"
APP_ICON_PATH = Path(__file__).resolve().parents[3] / "assets" / "app_icon.ico"


def create_web_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the modular localhost FastAPI app."""
    cfg = settings or get_settings()
    state = StudioState(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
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

    @app.middleware("http")
    async def _no_cache_static(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/") or request.url.path == "/":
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

    app.include_router(build_auth_router(state))
    app.include_router(build_playlists_router(state))
    app.include_router(build_sort_router(state))
    app.include_router(build_cache_router(state))

    return app
