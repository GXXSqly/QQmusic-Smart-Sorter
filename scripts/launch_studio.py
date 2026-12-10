"""One-click Windows & macOS launcher for QQmusic-Smart-Sorter Independent App Studio.

Behavior:
- Supports completely console-free startup (Windows `pythonw.exe` / macOS `.app` or `.command`)
  by redirecting logs cleanly to `data/studio_launcher.log`.
- If the local Studio is already running on 127.0.0.1:8799+, immediately opens an independent
  Edge/Chrome `--app` window (fallback: default browser) without launching a duplicate server.
- Otherwise starts the strictly 127.0.0.1 backend with sleep-safe auto-exit (closes cleanly
  ~14s after all Studio windows are closed, while protecting F5 refreshes, OS sleep/wake, and
  in-flight cloud sync / AI enrichment tasks).
"""

from __future__ import annotations

import argparse
import os
import traceback
from pathlib import Path


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch QQmusic-Smart-Sorter Web Studio")
    parser.add_argument("--port", type=int, default=8799, help="Preferred localhost port (default 8799)")
    parser.add_argument(
        "--app",
        action="store_true",
        help="Optional: open in a standalone Chromium --app window instead of the OS default browser",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Start the local server without automatically opening a browser tab",
    )
    parser.add_argument(
        "--no-auto-exit",
        action="store_true",
        help="Keep backend running even after all Studio windows are closed",
    )
    parser.add_argument(
        "--grace",
        type=float,
        default=14.0,
        help="Auto-exit grace window in seconds after all windows close (default 14s)",
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="Verbose console mode (for debugging in a terminal)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONUTF8", "1")

    project_root = Path(__file__).resolve().parent.parent
    os.chdir(project_root)

    args = _parse_args(argv)
    log_path = project_root / "data" / "studio_launcher.log"

    from qqmusic_smart_sorter.launcher import (
        configure_headless_logging,
        run_studio_server,
        show_fatal_error_dialog,
    )

    is_headless = configure_headless_logging(log_path) and not args.console
    grace = 0.0 if (args.no_auto_exit or args.console) else max(5.0, float(args.grace))

    if not is_headless:
        print("============================================================")
        print("  QQ 音乐智能理歌台 (QQmusic-Smart-Sorter Studio)")
        print("  • 仅监听 127.0.0.1 本机回环地址，保护账号与密钥安全")
        if grace > 0:
            print(f"  • 浏览器自动托管模式：关闭所有理歌台页面约 {int(round(grace))} 秒后自动退出")
        else:
            print("  • 调试控制台模式：按 Ctrl+C 停止服务")
        print("============================================================")
        print()

    try:
        return run_studio_server(
            port=args.port,
            open_browser=not args.no_open,
            prefer_app_window=bool(args.app),
            auto_exit_grace_seconds=grace,
            headless=is_headless,
        )
    except KeyboardInterrupt:
        if not is_headless:
            print("\n服务已安全停止。")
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
                f"启动本地服务时遇到错误：{exc}\n\n详细日志已保存至：\n{log_path}",
            )
        else:
            print(f"\n启动失败：{exc}")
            try:
                input("按回车键退出...")
            except EOFError:
                pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
