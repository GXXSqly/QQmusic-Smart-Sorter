"""One-click Windows launcher for QQmusic-Smart-Sorter local Web UI Studio.

Behavior:
- If the local studio is already running on http://127.0.0.1:8799, immediately open the
  browser tab without launching a duplicate process.
- Otherwise, start the local studio server (strictly 127.0.0.1 loopback) and open the
  browser automatically. Closing the console window stops the server cleanly.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8799


def _is_studio_running(port: int) -> bool:
    url = f"http://127.0.0.1:{port}/api/status"
    try:
        with urllib.request.urlopen(url, timeout=0.6) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict) and "modes" in data and "auth" in data
    except Exception:
        return False


def main() -> int:
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONUTF8", "1")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    project_root = Path(__file__).resolve().parent.parent
    os.chdir(project_root)

    if _is_studio_running(DEFAULT_PORT):
        url = f"http://127.0.0.1:{DEFAULT_PORT}"
        print(f"检测到 QQ 音乐智能理歌台已在运行，正在打开浏览器：{url}")
        webbrowser.open(url)
        time.sleep(1.5)
        return 0

    print("============================================================")
    print("  QQ 音乐智能理歌台 (QQmusic-Smart-Sorter Studio)")
    print("  • 仅运行在 127.0.0.1 本机回环地址，保护账号与密钥安全")
    print("  • 启动后将自动打开浏览器；不用时直接关闭本窗口即可停止服务")
    print("============================================================")
    print()

    try:
        from qqmusic_smart_sorter.cli import ui

        ui(port=DEFAULT_PORT, no_open=False)
        return 0
    except KeyboardInterrupt:
        print("\n服务已安全停止。")
        return 0
    except Exception as exc:
        print(f"\n启动失败：{exc}")
        input("按回车键退出...")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
