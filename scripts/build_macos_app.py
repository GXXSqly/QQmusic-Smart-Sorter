"""Generate a zero-Terminal native macOS `.app` bundle (or Windows zero-flash `.lnk` shortcut).

Usage:
    # On macOS (builds `dist/QQ 音乐智能理歌台.app` with crystal mixtape icon):
    python scripts/build_macos_app.py

    # Custom output path (e.g. directly into /Applications):
    python scripts/build_macos_app.py --output "/Applications/QQ 音乐智能理歌台.app"

    # On Windows (prints or creates a zero-flash .lnk shortcut targeting pythonw.exe directly):
    python scripts/build_macos_app.py --windows-shortcut "QQ 音乐智能理歌台.lnk"
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

APP_DISPLAY_NAME = "QQ 音乐智能理歌台"
APP_BUNDLE_ID = "io.github.qqmusic-smart-sorter.studio"


def _build_icns_from_png(png_path: Path, icns_out: Path) -> bool:
    """Convert `assets/app_icon.png` into macOS `.icns` using native `sips` + `iconutil`."""
    if sys.platform != "darwin" or not png_path.is_file():
        return False
    if not (shutil.which("sips") and shutil.which("iconutil")):
        return False

    iconset_dir = icns_out.with_suffix(".iconset")
    if iconset_dir.exists():
        shutil.rmtree(iconset_dir)
    iconset_dir.mkdir(parents=True, exist_ok=True)
    try:
        sizes = [16, 32, 128, 256, 512]
        for sz in sizes:
            subprocess.run(
                ["sips", "-z", str(sz), str(sz), str(png_path), "--out", str(iconset_dir / f"icon_{sz}x{sz}.png")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            sz2 = sz * 2
            subprocess.run(
                [
                    "sips",
                    "-z",
                    str(sz2),
                    str(sz2),
                    str(png_path),
                    "--out",
                    str(iconset_dir / f"icon_{sz}x{sz}@2x.png"),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset_dir), "-o", str(icns_out)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return icns_out.is_file()
    except Exception:
        return False
    finally:
        shutil.rmtree(iconset_dir, ignore_errors=True)


def build_macos_app_bundle(project_root: Path, output_app: Path) -> Path:
    """Create a lightweight zero-Terminal `.app` bundle wrapping `scripts/launch_studio.py`."""
    with (project_root / "pyproject.toml").open("rb") as manifest:
        version = tomllib.load(manifest)["project"]["version"]
    contents = output_app / "Contents"
    macos_dir = contents / "MacOS"
    resources_dir = contents / "Resources"

    if output_app.exists():
        shutil.rmtree(output_app)
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    icon_png = project_root / "assets" / "app_icon.png"
    icns_path = resources_dir / "AppIcon.icns"
    has_icns = _build_icns_from_png(icon_png, icns_path)
    if not has_icns and icon_png.is_file():
        shutil.copy2(icon_png, resources_dir / "app_icon.png")

    plist_data = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": APP_DISPLAY_NAME,
        "CFBundleExecutable": "launch",
        "CFBundleIdentifier": APP_BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": APP_DISPLAY_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "LSUIElement": True,
    }
    if has_icns:
        plist_data["CFBundleIconFile"] = "AppIcon"

    with open(contents / "Info.plist", "wb") as fh:
        plistlib.dump(plist_data, fh)

    root_str = str(project_root.resolve()).replace('"', '\\"')
    launch_script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f'PROJECT_ROOT="{root_str}"\n'
        'cd "$PROJECT_ROOT"\n'
        'export PYTHONIOENCODING=utf-8\n'
        'export PYTHONUTF8=1\n'
        'PYTHON_BIN=""\n'
        'if [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then\n'
        '  PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python"\n'
        'elif [[ -x "$PROJECT_ROOT/.venv/bin/python3" ]]; then\n'
        '  PYTHON_BIN="$PROJECT_ROOT/.venv/bin/python3"\n'
        'elif command -v python3 >/dev/null 2>&1; then\n'
        '  PYTHON_BIN="$(command -v python3)"\n'
        'else\n'
        '  osascript -e \'display alert "QQ 音乐智能理歌台" message "未找到 .venv 或 python3 环境。" as critical\'\n'
        '  exit 1\n'
        'fi\n'
        'mkdir -p "$PROJECT_ROOT/data"\n'
        'exec "$PYTHON_BIN" "$PROJECT_ROOT/scripts/launch_studio.py" >>"$PROJECT_ROOT/data/studio_launcher.log" 2>&1 </dev/null\n'
    )
    launcher_path = macos_dir / "launch"
    launcher_path.write_text(launch_script, encoding="utf-8", newline="\n")
    try:
        mode = launcher_path.stat().st_mode
        os.chmod(launcher_path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        pass
    return output_app


def create_windows_shortcut(project_root: Path, lnk_path: Path) -> Path:
    """Create a zero-flash Windows `.lnk` shortcut targeting `.venv/Scripts/pythonw.exe`."""
    if sys.platform != "win32":
        raise RuntimeError("--windows-shortcut can only run on Windows.")
    pyw = (project_root / ".venv" / "Scripts" / "pythonw.exe").resolve()
    script = (project_root / "scripts" / "launch_studio.py").resolve()
    icon = (project_root / "assets" / "app_icon.ico").resolve()
    if not pyw.is_file():
        raise FileNotFoundError(f"pythonw.exe not found: {pyw}")

    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(lnk_path.resolve()).replace(chr(39), chr(39) * 2)}'); "
        f"$s.TargetPath = '{str(pyw).replace(chr(39), chr(39) * 2)}'; "
        f"$s.Arguments = '\"{str(script).replace(chr(39), chr(39) * 2)}\"'; "
        f"$s.WorkingDirectory = '{str(project_root.resolve()).replace(chr(39), chr(39) * 2)}'; "
        + (f"$s.IconLocation = '{str(icon).replace(chr(39), chr(39) * 2)},0'; " if icon.is_file() else "")
        + "$s.Description = 'QQ 音乐智能理歌台 (无黑框独立窗口)'; "
        "$s.Save();"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    return lnk_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build macOS .app bundle or Windows .lnk shortcut")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=f"Output `.app` bundle path (default: dist/{APP_DISPLAY_NAME}.app)",
    )
    parser.add_argument(
        "--windows-shortcut",
        type=Path,
        default=None,
        help="Optional Windows `.lnk` output path pointing directly to pythonw.exe (0ms flash)",
    )
    args = parser.parse_args(argv)
    project_root = Path(__file__).resolve().parent.parent

    if args.windows_shortcut is not None:
        out_lnk = create_windows_shortcut(project_root, args.windows_shortcut)
        print(f"已生成 Windows 零黑框快捷方式：{out_lnk.resolve()}")
        return 0

    output_app = args.output or (project_root / "dist" / f"{APP_DISPLAY_NAME}.app")
    built = build_macos_app_bundle(project_root, output_app)
    print(f"已生成 macOS 独立应用包：{built.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
