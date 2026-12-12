"""Cross-platform (Windows & macOS) fast launcher for QQmusic-Smart-Sorter Web Studio.

Features:
- Sub-millisecond single-instance detection via local `bind()` probe + `data/studio_runtime.json`
  (avoids Windows TCP SYN retry timeouts on unused ports, cutting cold startup by ~3 seconds).
- Opens in the user's OS default browser by default (instant, zero extra browser RAM), while
  still supporting optional `--app` standalone Chromium window mode.
- Supports completely console-free execution (Windows `pythonw.exe` / macOS `.app`) by safely
  redirecting stdout/stderr to `data/studio_launcher.log` and disabling uvicorn TTY checks.
- Integrates with `StudioLifecycleManager` (WebSocket presence) for background-safe auto-exit.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_STUDIO_PORT = 8799
DEFAULT_AUTO_EXIT_GRACE = 14.0
_MAX_LOG_BYTES = 2 * 1024 * 1024  # 2 MB cap for launcher log

logger = logging.getLogger(__name__)


def _default_runtime_file() -> Path:
    from .runtime_paths import default_data_dir

    return default_data_dir() / "studio_runtime.json"


def _is_port_occupied_fast(port: int) -> bool:
    """Return True iff `127.0.0.1:port` is currently bound (~0.1 ms on Windows, zero SYN retries)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return False
        except OSError:
            return True


def is_studio_running(
    port: int,
    *,
    timeout: float = 0.45,
    demo_mode: bool | None = None,
) -> bool:
    """Return True if QQmusic-Smart-Sorter Studio is healthy and listening on `127.0.0.1:port`.

    Probes the side-effect-free `/api/health` endpoint so `--demo` startup never triggers
    keyring or SQLite reads on an already-running production instance.
    """
    if not _is_port_occupied_fast(port):
        return False
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            if not (isinstance(data, dict) and data.get("app") == "qqmusic-smart-sorter"):
                return False
            if demo_mode is not None and bool(data.get("demo_mode", False)) != bool(demo_mode):
                return False
            return True
    except Exception:
        return False


def _read_runtime_port(runtime_file: Path) -> int | None:
    try:
        if not runtime_file.is_file():
            return None
        data = json.loads(runtime_file.read_text(encoding="utf-8"))
        port = int(data.get("port", 0))
        return port if 1024 <= port <= 65535 else None
    except Exception:
        return None


def _write_runtime_info(runtime_file: Path, port: int) -> None:
    try:
        runtime_file.parent.mkdir(parents=True, exist_ok=True)
        runtime_file.write_text(
            json.dumps({"port": int(port), "pid": os.getpid()}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _clear_runtime_info(runtime_file: Path, expected_port: int) -> None:
    try:
        if not runtime_file.is_file():
            return
        data = json.loads(runtime_file.read_text(encoding="utf-8"))
        if int(data.get("pid", -1)) == os.getpid() and int(data.get("port", -1)) == expected_port:
            runtime_file.unlink(missing_ok=True)
    except Exception:
        pass


def find_running_studio_port(
    base_port: int = DEFAULT_STUDIO_PORT,
    *,
    span: int = 8,
    runtime_file: Path | None = None,
    demo_mode: bool = False,
) -> int | None:
    """Instantly detect an already-running Studio instance (<1 ms when none is running)."""
    rt_path = runtime_file if runtime_file is not None else _default_runtime_file()
    hinted_port = None if demo_mode else _read_runtime_port(rt_path)
    if hinted_port is not None and is_studio_running(
        hinted_port, timeout=0.35, demo_mode=demo_mode
    ):
        return hinted_port

    for candidate in range(base_port, min(base_port + span, 65536)):
        if candidate == hinted_port:
            continue
        if not _is_port_occupied_fast(candidate):
            continue
        if is_studio_running(candidate, timeout=0.35, demo_mode=demo_mode):
            return candidate
    return None


def find_free_port(start_port: int = DEFAULT_STUDIO_PORT, *, span: int = 20) -> int:
    """Find the first bindable localhost port in `[start_port, start_port + span)`."""
    for candidate in range(start_port, min(start_port + span, 65535)):
        if not _is_port_occupied_fast(candidate):
            return candidate
    return start_port


def _windows_browser_candidates() -> list[Path]:
    roots = [
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("PROGRAMFILES"),
        os.environ.get("LOCALAPPDATA"),
    ]
    rel_paths = (
        Path("Google") / "Chrome" / "Application" / "chrome.exe",
        Path("Microsoft") / "Edge" / "Application" / "msedge.exe",
        Path("BraveSoftware") / "Brave-Browser" / "Application" / "brave.exe",
        Path("Chromium") / "Application" / "chrome.exe",
    )
    candidates: list[Path] = []
    for root in roots:
        if not root:
            continue
        base = Path(root)
        for rel in rel_paths:
            candidates.append(base / rel)
    return candidates


def _macos_browser_candidates() -> list[Path]:
    homes = [Path("/Applications"), Path.home() / "Applications"]
    rel_paths = (
        Path("Google Chrome.app") / "Contents" / "MacOS" / "Google Chrome",
        Path("Microsoft Edge.app") / "Contents" / "MacOS" / "Microsoft Edge",
        Path("Brave Browser.app") / "Contents" / "MacOS" / "Brave Browser",
        Path("Chromium.app") / "Contents" / "MacOS" / "Chromium",
    )
    return [base / rel for base in homes for rel in rel_paths]


def find_app_mode_browser(*, platform_name: str | None = None) -> str | None:
    """Locate a Chromium-based browser (Chrome / Edge / Brave) supporting `--app=<url>`."""
    plat = platform_name or sys.platform

    if plat == "win32":
        for path in _windows_browser_candidates():
            if path.is_file():
                return str(path)
        for cmd in ("chrome", "msedge", "brave"):
            found = shutil.which(cmd)
            if found:
                return found
        return None

    if plat == "darwin":
        for path in _macos_browser_candidates():
            if path.is_file():
                return str(path)
        return None

    for cmd in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def build_app_window_command(
    browser_executable: str,
    url: str,
    *,
    width: int = 1360,
    height: int = 880,
) -> list[str]:
    """Build Chromium `--app` independent window invocation arguments."""
    return [
        browser_executable,
        f"--app={url}",
        f"--window-size={width},{height}",
        "--new-window",
    ]


def open_studio_window(
    url: str,
    *,
    prefer_app_window: bool = False,
    width: int = 1360,
    height: int = 880,
) -> str:
    """Open Studio in the default browser (fast, default) or optional independent `--app` window."""
    if prefer_app_window:
        browser = find_app_mode_browser()
        if browser:
            cmd = build_app_window_command(browser, url, width=width, height=height)
            try:
                popen_kwargs: dict[str, object] = {
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                    "close_fds": True,
                }
                if sys.platform == "win32":
                    popen_kwargs["creationflags"] = (
                        getattr(subprocess, "DETACHED_PROCESS", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    )
                else:
                    popen_kwargs["start_new_session"] = True
                subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]
                return f"app_window:{Path(browser).name}"
            except Exception as exc:
                logger.warning("Failed to open independent app window via %s: %s", browser, exc)

    webbrowser.open(url)
    return "default_browser"


def configure_headless_logging(log_path: Path) -> bool:
    """Safely bind stdout/stderr and Python logging to a file when running without a console.

    Returns True when running in no-console mode (`pythonw.exe` / macOS `.app` bundle).
    """
    no_console = sys.stdout is None or sys.stderr is None
    if not no_console:
        if hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
        if hasattr(sys.stderr, "reconfigure"):
            try:
                sys.stderr.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
        return False

    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists() and log_path.stat().st_size > _MAX_LOG_BYTES:
        try:
            log_path.write_text("", encoding="utf-8")
        except OSError:
            pass

    stream = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=stream,
        force=True,
    )
    return True


def show_fatal_error_dialog(title: str, message: str) -> None:
    """Display a native OS alert dialog when startup fails in no-console desktop mode."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
            return
        except Exception:
            pass
    elif sys.platform == "darwin":
        try:
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    "on run argv\ndisplay alert (item 1 of argv) message (item 2 of argv) as critical\nend run",
                    title,
                    message,
                ],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except Exception:
            pass


def _open_window_when_ready(
    port: int,
    url: str,
    *,
    prefer_app_window: bool,
    timeout_seconds: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if is_studio_running(port, timeout=0.3):
            mode = open_studio_window(url, prefer_app_window=prefer_app_window)
            logger.info("Opened Studio UI at %s via %s", url, mode)
            return
        time.sleep(0.08)
    open_studio_window(url, prefer_app_window=prefer_app_window)


def run_studio_server(
    *,
    port: int = DEFAULT_STUDIO_PORT,
    open_browser: bool = True,
    prefer_app_window: bool = False,
    auto_exit_grace_seconds: float = 0.0,
    headless: bool = False,
    demo: bool = False,
    on_started: object = None,
) -> int:
    """Start the 127.0.0.1 Studio server (or attach to an already-running instance)."""
    runtime_file = _default_runtime_file()
    running_port = find_running_studio_port(
        port, runtime_file=runtime_file, demo_mode=demo
    )
    if running_port is not None:
        url = f"http://127.0.0.1:{running_port}"
        logger.info("Studio already running on %s; opening browser tab.", url)
        if open_browser:
            open_studio_window(url, prefer_app_window=prefer_app_window)
        return 0

    chosen_port = find_free_port(port)
    url = f"http://127.0.0.1:{chosen_port}"

    import uvicorn

    if demo:
        from .web import create_demo_web_app

        web_app = create_demo_web_app(
            auto_exit_grace_seconds=auto_exit_grace_seconds,
        )
    else:
        from .config import get_settings
        from .web import create_web_app

        settings = get_settings()
        web_app = create_web_app(
            settings,
            auto_exit_grace_seconds=auto_exit_grace_seconds,
        )

    use_plain_log = headless or (sys.stderr is None) or (not hasattr(sys.stderr, "isatty"))
    config = uvicorn.Config(
        web_app,
        host="127.0.0.1",
        port=chosen_port,
        log_level="warning",
        log_config=None if use_plain_log else uvicorn.config.LOGGING_CONFIG,
    )
    server = uvicorn.Server(config)

    def _trigger_exit() -> None:
        server.should_exit = True

    web_app.state.studio.lifecycle.set_shutdown_callback(_trigger_exit)

    if callable(on_started):
        on_started(chosen_port, url)

    if open_browser:
        opener = threading.Thread(
            target=_open_window_when_ready,
            args=(chosen_port, url),
            kwargs={"prefer_app_window": prefer_app_window},
            daemon=True,
            name="qmss-window-opener",
        )
        opener.start()

    if not demo:
        _write_runtime_info(runtime_file, chosen_port)
    try:
        server.run()
    finally:
        if not demo:
            _clear_runtime_info(runtime_file, chosen_port)
    return 0
