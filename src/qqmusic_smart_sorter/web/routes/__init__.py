"""Modular FastAPI routers for the localhost Studio backend."""

from .auth import build_auth_router
from .cache import build_cache_router
from .lifecycle import build_lifecycle_router
from .playlists import build_playlists_router
from .settings import build_settings_router
from .sort import build_sort_router

__all__ = [
    "build_auth_router",
    "build_cache_router",
    "build_lifecycle_router",
    "build_playlists_router",
    "build_settings_router",
    "build_sort_router",
]
