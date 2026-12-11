"""Minimal localhost-only Web UI for interactive playlist sorting, energy curves, and position locking."""

from .app import create_demo_web_app, create_web_app

__all__ = ["create_demo_web_app", "create_web_app"]
