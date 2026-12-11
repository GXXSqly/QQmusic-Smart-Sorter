"""Frozen-bundle & cross-platform runtime path resolution (source, Windows portable, macOS `.app`).

Design invariants:
- In source/developer mode (not frozen & no `QMSS_HOME`), returns relative/CWD paths (`data`,
  `snapshots`, `.env`) for 100% backward compatibility with CLI workflows and unit tests.
- In frozen macOS `.app` mode, ALWAYS stores writable data (`.env`, `data/`, `snapshots/`) under
  `~/Library/Application Support/QQmusic-Smart-Sorter` because `.app` inside `/Applications` or
  App Translocation mounts is read-only.
- In frozen Windows portable mode (`--onedir` unzipped folder), prefers keeping data right beside
  the executable if that directory is writable (true portable green package), automatically
  falling back to `%LOCALAPPDATA%\\QQmusic-Smart-Sorter` if placed in a read-only location such
  as `C:\\Program Files`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

APP_DATA_FOLDER_NAME = "QQmusic-Smart-Sorter"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen bundle."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_bundle_root() -> Path:
    """Return the read-only root containing bundled static assets and data files."""
    if is_frozen():
        return Path(str(sys._MEIPASS))  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2]


def get_asset_path(*parts: str) -> Path:
    """Resolve a bundled read-only asset (e.g. `assets`, `app_icon.ico`)."""
    bundle_candidate = get_bundle_root().joinpath(*parts)
    if bundle_candidate.exists():
        return bundle_candidate
    pkg_parent_candidate = Path(__file__).resolve().parents[2].joinpath(*parts)
    if pkg_parent_candidate.exists():
        return pkg_parent_candidate
    return bundle_candidate


def get_static_dir() -> Path:
    """Resolve the Web Studio `static/` directory in both source and frozen bundles."""
    local_candidate = Path(__file__).resolve().parent / "web" / "static"
    if local_candidate.is_dir():
        return local_candidate
    frozen_candidate = get_bundle_root() / "qqmusic_smart_sorter" / "web" / "static"
    if frozen_candidate.is_dir():
        return frozen_candidate
    return local_candidate


def get_demo_ost_data_path() -> Path:
    """Resolve `demo_ost_real_data.json` in both source and frozen bundles."""
    local_candidate = Path(__file__).resolve().parent / "services" / "demo_ost_real_data.json"
    if local_candidate.is_file():
        return local_candidate
    frozen_candidate = (
        get_bundle_root() / "qqmusic_smart_sorter" / "services" / "demo_ost_real_data.json"
    )
    if frozen_candidate.is_file():
        return frozen_candidate
    return local_candidate


def _is_dir_writable(directory: Path) -> bool:
    """Probe whether `directory` allows creating and removing a tiny sentinel file."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".qmss_write_probe_{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_runtime_base_dir(
    *,
    frozen: bool | None = None,
    platform_name: str | None = None,
    exe_path: Path | None = None,
    env: Mapping[str, str] | None = None,
    home_dir: Path | None = None,
) -> Path:
    """Return the writable base directory for `.env`, `data/`, and `snapshots/`."""
    environ = os.environ if env is None else env
    explicit_home = (environ.get("QMSS_HOME") or "").strip()
    if explicit_home:
        return Path(explicit_home).expanduser().resolve()

    running_frozen = is_frozen() if frozen is None else bool(frozen)
    if not running_frozen:
        return Path.cwd()

    plat = platform_name or sys.platform
    home = home_dir if home_dir is not None else Path.home()

    if plat == "darwin":
        return home / "Library" / "Application Support" / APP_DATA_FOLDER_NAME

    if plat == "win32":
        exe = exe_path if exe_path is not None else Path(sys.executable)
        exe_dir = exe.resolve().parent
        # Treat Program Files / Windows directories as read-only install roots even if elevated
        exe_lower = str(exe_dir).lower()
        protected_prefixes = (
            str(environ.get("PROGRAMFILES", "")).lower(),
            str(environ.get("PROGRAMFILES(X86)", "")).lower(),
            str(environ.get("WINDIR", "")).lower(),
        )
        in_protected = any(p and exe_lower.startswith(p) for p in protected_prefixes)
        if not in_protected and _is_dir_writable(exe_dir):
            return exe_dir

        local_appdata = (environ.get("LOCALAPPDATA") or "").strip()
        if local_appdata:
            return Path(local_appdata) / APP_DATA_FOLDER_NAME
        return home / "AppData" / "Local" / APP_DATA_FOLDER_NAME

    xdg_data = (environ.get("XDG_DATA_HOME") or "").strip()
    if xdg_data:
        return Path(xdg_data) / "qqmusic-smart-sorter"
    return home / ".local" / "share" / "qqmusic-smart-sorter"


def _use_resolved_runtime_paths() -> bool:
    return is_frozen() or bool((os.environ.get("QMSS_HOME") or "").strip())


def default_data_dir() -> Path:
    """Return default `data/` path (relative in source mode, resolved in frozen/`QMSS_HOME` mode)."""
    if _use_resolved_runtime_paths():
        return get_runtime_base_dir() / "data"
    return Path("data")


def default_snapshot_dir() -> Path:
    """Return default `snapshots/` path (relative in source mode, resolved in frozen/`QMSS_HOME` mode)."""
    if _use_resolved_runtime_paths():
        return get_runtime_base_dir() / "snapshots"
    return Path("snapshots")


def get_env_file_path() -> Path:
    """Return default `.env` path (relative in source mode, resolved in frozen/`QMSS_HOME` mode)."""
    if _use_resolved_runtime_paths():
        return get_runtime_base_dir() / ".env"
    return Path(".env")
