"""Console-free desktop entrypoint for standalone Windows `.exe` & macOS `.app` bundles.

Features:
- Calls `multiprocessing.freeze_support()` for PyInstaller safety.
- Resolves OS-appropriate writable runtime directory (Windows portable beside `.exe` or
  `%LOCALAPPDATA%`; macOS `~/Library/Application Support/QQmusic-Smart-Sorter`).
- Supports `--demo` zero-account offline sandbox (writes zero files to user data dir).
- Auto-exits cleanly ~14s after all browser tabs close (WebSocket sleep-safe presence).
- Displays native OS alert dialogs (`MessageBoxW` / `osascript`) on unexpected startup errors.
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import tempfile
import traceback
from pathlib import Path

from . import __version__
from .launcher import (
    DEFAULT_AUTO_EXIT_GRACE,
    DEFAULT_STUDIO_PORT,
    configure_headless_logging,
    run_studio_server,
    show_fatal_error_dialog,
)
from .runtime_paths import get_env_file_path, get_runtime_base_dir, is_frozen


def _apply_zero_key_first_run_default() -> None:
    """In frozen standalone bundles with no `.env` and no explicit provider/default-provider key,
    default to `native_only` so non-technical users can sort playlists immediately on first launch.

    Respects explicit `QMSS_AI_PROVIDER` and existing `.env`. Ignores unrelated ambient env vars
    such as `GOOGLE_CLOUD_PROJECT` or an incomplete `QMSS_OPENAI_BASE_URL` when `QMSS_AI_PROVIDER`
    is unset (because `Settings` defaults to `gemini_ai_studio`, which requires `GEMINI_API_KEY`).
    """
    if not is_frozen():
        return
    if (os.environ.get("QMSS_AI_PROVIDER") or "").strip():
        return
    if get_env_file_path().is_file():
        return
    if (os.environ.get("GEMINI_API_KEY") or "").strip():
        return
    os.environ["QMSS_AI_PROVIDER"] = "native_only"


def parse_desktop_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI flags accepted by the packaged standalone desktop binary."""
    parser = argparse.ArgumentParser(
        prog="QQ音乐智能理歌台",
        description="QQ 音乐智能理歌台 — 本地 127.0.0.1 个人歌单智能排序工作台",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="启动零账号、零 API Key 离线体验沙盒（绝不触碰真实数据与系统钥匙串）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_STUDIO_PORT,
        help=f"本地回环端口（默认 {DEFAULT_STUDIO_PORT}，占用时自动顺延）",
    )
    parser.add_argument(
        "--app",
        action="store_true",
        help="可选：使用独立无地址栏 Chromium 窗口打开（默认使用系统浏览器标签页）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="仅启动本地服务，不自动弹出浏览器窗口",
    )
    parser.add_argument(
        "--no-auto-exit",
        action="store_true",
        help="关闭所有页面后继续保持后台运行",
    )
    parser.add_argument(
        "--grace",
        type=float,
        default=DEFAULT_AUTO_EXIT_GRACE,
        help="关闭所有页面后自动退出的宽限秒数（默认 14 秒）",
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="控制台调试模式（关闭自动托管退出并输出终端提示）",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"QQmusic-Smart-Sorter {__version__}",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONUTF8", "1")

    args = parse_desktop_args(argv)

    if args.demo:
        log_path = Path(tempfile.gettempdir()) / "qqmusic-smart-sorter-demo.log"
    else:
        runtime_base = get_runtime_base_dir()
        runtime_base.mkdir(parents=True, exist_ok=True)
        try:
            os.chdir(runtime_base)
        except OSError:
            pass
        _apply_zero_key_first_run_default()
        log_path = runtime_base / "data" / "studio_launcher.log"

    is_headless = configure_headless_logging(log_path) and not args.console
    grace = 0.0 if (args.no_auto_exit or args.console) else max(5.0, float(args.grace))

    if not is_headless:
        mode_tag = "【零账号离线体验沙盒】" if args.demo else ""
        print("============================================================")
        print(f"  QQ 音乐智能理歌台 {mode_tag} (v{__version__})")
        print("  • 严格仅监听 127.0.0.1 本机回环地址，保护账号与密钥安全")
        if grace > 0:
            print(f"  • 浏览器自动托管：关闭全部理歌台页面约 {int(round(grace))} 秒后自动退出")
        else:
            print("  • 常驻模式：按 Ctrl+C 停止服务")
        print("============================================================")

    try:
        return run_studio_server(
            port=args.port,
            open_browser=not args.no_open,
            prefer_app_window=bool(args.app),
            auto_exit_grace_seconds=grace,
            headless=is_headless,
            demo=bool(args.demo),
        )
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        tb = traceback.format_exc()
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(f"\n[FATAL] {exc}\n{tb}\n")
        except OSError:
            pass
        if is_headless:
            show_fatal_error_dialog(
                "QQ 音乐智能理歌台启动失败",
                f"启动本地工作台时遇到错误：{exc}\n\n详细日志已保存至：\n{log_path}",
            )
        else:
            print(f"\n启动失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
