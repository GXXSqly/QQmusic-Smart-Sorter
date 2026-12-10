#!/usr/bin/env bash
# Double-click macOS launcher for QQ 音乐智能理歌台 (QQmusic-Smart-Sorter Studio)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

PYTHON_BIN=""
if [[ -x "$SCRIPT_DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
elif [[ -x "$SCRIPT_DIR/.venv/bin/python3" ]]; then
  PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  osascript -e 'display alert "QQ 音乐智能理歌台" message "未找到 .venv 或 python3 环境，请先在项目目录执行 uv sync 或 pip install -e .。" as critical'
  exit 1
fi

mkdir -p "$SCRIPT_DIR/data"
nohup "$PYTHON_BIN" "$SCRIPT_DIR/scripts/launch_studio.py" >>"$SCRIPT_DIR/data/studio_launcher.log" 2>&1 </dev/null &
disown || true

# Close this helper Terminal tab quietly if launched via Finder double-click
if [[ -t 1 ]]; then
  echo "QQ 音乐智能理歌台已在后台独立窗口启动（关闭理歌台窗口约 14 秒后自动退出）。"
fi
