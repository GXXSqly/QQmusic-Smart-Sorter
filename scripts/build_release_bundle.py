"""Build standalone zero-Python desktop bundles for Windows (`.zip`) and macOS (`.dmg`).

Usage:
    # Build for the current OS (Windows -> dist/QQMusicSmartSorter-<ver>-Windows-x64.zip,
    # macOS -> dist/QQMusicSmartSorter-<ver>-macOS-<arch>.dmg):
    python scripts/build_release_bundle.py

    # Build AND run a real headless smoke test against the frozen executable (`--demo --no-open`):
    python scripts/build_release_bundle.py --smoke-test

Design notes:
- Uses PyInstaller `--onedir --windowed` (fast ~1s startup, zero `%TEMP%` extraction overhead,
  far fewer antivirus false positives compared to `--onefile`).
- Copies package metadata (`--copy-metadata keyring` etc.) so OS Keychain backend entry points
  work seamlessly inside the frozen bundle on both Windows and macOS.
- Generates ASCII release archive names for GitHub Releases compatibility while preserving clear
  Chinese app/launcher names inside the unzipped folder / mounted `.dmg`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import socket
import stat
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

APP_INTERNAL_NAME = "QQMusicSmartSorter"
APP_DISPLAY_NAME_WIN = "QQ音乐智能理歌台"
APP_DISPLAY_NAME_MAC = "QQ 音乐智能理歌台"
APP_BUNDLE_ID = "io.github.qqmusic-smart-sorter.studio"

COMMON_HIDDEN_IMPORTS: tuple[str, ...] = (
    # Uvicorn dynamic ASGI / WebSocket loaders
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "websockets.legacy",
    "websockets.legacy.server",
    # Keyring backends
    "keyring.backends",
    "keyring.backends.fail",
    "keyring.backends.null",
    "keyring.backends.chainer",
    # QQ Music / HTTP / AI SDK dynamic modules
    "qqmusic_api",
    "orjson",
    "jsonpath_ng",
    "paho.mqtt.client",
    "google.genai",
    "openai",
    "httpx",
    "anyio._backends._asyncio",
    # Lazy TF-IDF fallback in sorting/similarity.py
    "sklearn.feature_extraction.text",
    "sklearn.metrics.pairwise",
    "scipy.sparse._csr",
    "scipy.sparse._csc",
    "scipy.special._ufuncs",
)

WINDOWS_HIDDEN_IMPORTS: tuple[str, ...] = (
    "keyring.backends.Windows",
    "win32ctypes",
    "win32ctypes.pywin32",
    "win32ctypes.core.ctypes",
)

MACOS_HIDDEN_IMPORTS: tuple[str, ...] = (
    "keyring.backends.macOS",
    "keyring.backends.macOS.api",
)

COPY_METADATA_PACKAGES: tuple[str, ...] = (
    "qqmusic-smart-sorter",
    "keyring",
    "qqmusic-api-python",
    "google-genai",
    "openai",
    "fastapi",
    "uvicorn",
)

COLLECT_SUBMODULES_PACKAGES: tuple[str, ...] = (
    "qqmusic_api",
    "niquests",
    "urllib3_future",
    "jh2",
    "qh3",
    "wassima",
)

COLLECT_DATA_PACKAGES: tuple[str, ...] = (
    "qqmusic_api",
    "wassima",
    "certifi",
)

EXCLUDED_MODULES: tuple[str, ...] = (
    "tkinter",
    "_tkinter",
    "matplotlib",
    "pytest",
    "ruff",
    "IPython",
    "notebook",
    "torch",
    "torchvision",
    "tensorflow",
    "PyQt5",
    "PyQt6",
    "PySide6",
)


def _read_app_version(project_root: Path) -> str:
    sys.path.insert(0, str(project_root / "src"))
    try:
        from qqmusic_smart_sorter import __version__

        return str(__version__)
    finally:
        if sys.path and sys.path[0] == str(project_root / "src"):
            sys.path.pop(0)


def _norm_arch() -> str:
    m = platform.machine().lower()
    if m in ("amd64", "x86_64", "x64"):
        return "x64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return m or "unknown"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_sha256_sidecar(archive_path: Path) -> Path:
    digest = _sha256_file(archive_path)
    sidecar = archive_path.with_name(f"{archive_path.name}.sha256")
    sidecar.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8", newline="\n")
    return sidecar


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
        for sz in (16, 32, 128, 256, 512):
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


def build_pyinstaller_command(
    project_root: Path,
    *,
    dist_dir: Path,
    work_dir: Path,
    spec_dir: Path,
    platform_name: str | None = None,
    mac_icns: Path | None = None,
) -> list[str]:
    """Assemble the PyInstaller CLI invocation for Windows or macOS."""
    plat = platform_name or sys.platform
    sep = ";" if plat == "win32" else ":"

    entry_script = project_root / "scripts" / "pyinstaller_entry.py"
    static_src = project_root / "src" / "qqmusic_smart_sorter" / "web" / "static"
    demo_json = project_root / "src" / "qqmusic_smart_sorter" / "services" / "demo_ost_real_data.json"
    icon_ico = project_root / "assets" / "app_icon.ico"
    icon_png = project_root / "assets" / "app_icon.png"

    cmd: list[str] = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        APP_INTERNAL_NAME,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(project_root / "src"),
        "--add-data",
        f"{static_src}{sep}qqmusic_smart_sorter/web/static",
        "--add-data",
        f"{demo_json}{sep}qqmusic_smart_sorter/services",
        "--add-data",
        f"{icon_ico}{sep}assets",
        "--add-data",
        f"{icon_png}{sep}assets",
    ]

    if plat == "win32" and icon_ico.is_file():
        cmd.extend(["--icon", str(icon_ico)])
    elif plat == "darwin":
        cmd.extend(["--osx-bundle-identifier", APP_BUNDLE_ID])
        if mac_icns is not None and mac_icns.is_file():
            cmd.extend(["--icon", str(mac_icns)])

    hidden = list(COMMON_HIDDEN_IMPORTS)
    if plat == "win32":
        hidden.extend(WINDOWS_HIDDEN_IMPORTS)
    elif plat == "darwin":
        hidden.extend(MACOS_HIDDEN_IMPORTS)
    for mod in hidden:
        cmd.extend(["--hidden-import", mod])

    for pkg in COPY_METADATA_PACKAGES:
        cmd.extend(["--copy-metadata", pkg])

    for pkg in COLLECT_SUBMODULES_PACKAGES:
        cmd.extend(["--collect-submodules", pkg])

    for pkg in COLLECT_DATA_PACKAGES:
        cmd.extend(["--collect-data", pkg])

    for mod in EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])

    cmd.append(str(entry_script))
    return cmd


def _windows_readme_text(version: str) -> str:
    return (
        f"QQ 音乐智能理歌台 (v{version}) — Windows 免安装绿色版\r\n"
        "==========================================================\r\n"
        "\r\n"
        "【快速开始（无需安装 Python）】\r\n"
        f"1. 双击「{APP_DISPLAY_NAME_WIN}.exe」即可打开本地工作台（无黑框，自动弹出浏览器）。\r\n"
        "2. 首次想先零账号体验排序效果？双击「零账号体验演示.bat」（0 登录、0 API Key、纯离线沙盒）。\r\n"
        "3. 首次打开未配置 API Key 时默认启用「无 Key 原生模式」，扫码后直接可用；\r\n"
        "   如需体验 Gemini / DeepSeek / OpenAI / Ollama 深度听感分析，点网页右上角「⚙」填入即可。\r\n"
        "4. 关闭全部理歌台浏览器标签页约 14 秒后，后台会自动退出并释放内存。\r\n"
        "\r\n"
        "【安全与数据位置】\r\n"
        "- 程序严格只监听本机 127.0.0.1，扫码直连 QQ 音乐官方，登录态加密存入 Windows 凭据管理器。\r\n"
        "- 缓存与写前备份快照默认保存在本文件夹内的 data/ 与 snapshots/（绿色便携，整包移动不丢数据）；\r\n"
        "  若放在只读系统目录，会自动改存至 %LOCALAPPDATA%\\QQmusic-Smart-Sorter。\r\n"
        "- 若 Windows Defender SmartScreen 首次弹窗提示“未知发布者”，点击「更多信息 -> 仍要运行」即可。\r\n"
        "\r\n"
        "开源主页（GPL-3.0）：https://github.com/GXXSqly/QQmusic-Smart-Sorter\r\n"
    )


def _macos_readme_text(version: str) -> str:
    return (
        f"QQ 音乐智能理歌台 (v{version}) — macOS 免安装版\n"
        "==========================================================\n"
        "\n"
        "【安装与启动（无需安装 Python）】\n"
        f"1. 将「{APP_DISPLAY_NAME_MAC}.app」拖入右侧「Applications（应用程序）」文件夹。\n"
        "2. 由于开源免费版未购买商业苹果开发者签名，首次打开若系统提示“无法验证开发者”或“已损坏”，请任选其一：\n"
        "   - 方法 A：在「应用程序」中右键点击本应用 -> 选「打开」-> 弹窗点「仍要打开」；\n"
        "   - 方法 B：打开「终端」执行一次：\n"
        f'     xattr -cr "/Applications/{APP_DISPLAY_NAME_MAC}.app"\n'
        "3. 想先零账号离线体验？直接双击本镜像中的「零账号体验演示.command」。\n"
        "\n"
        "【安全与数据位置】\n"
        "- 严格只监听本机 127.0.0.1，扫码直连 QQ 音乐官方，登录态加密存入 macOS Keychain（钥匙串）。\n"
        "- 你的配置、缓存与写前快照安全保存在：~/Library/Application Support/QQmusic-Smart-Sorter\n"
        "  （后续覆盖升级 .app 绝不丢失本地缓存与历史快照）。\n"
        "\n"
        "开源主页（GPL-3.0）：https://github.com/GXXSqly/QQmusic-Smart-Sorter\n"
    )


def _find_free_port(start: int = 8866) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def smoke_test_frozen_binary(binary_path: Path, *, timeout_seconds: float = 30.0) -> None:
    """Launch the built frozen binary in `--demo --no-open` mode and verify live HTTP endpoints."""
    if not binary_path.is_file():
        raise FileNotFoundError(f"Frozen executable not found: {binary_path}")

    port = _find_free_port(8866)
    base_url = f"http://127.0.0.1:{port}"
    cmd = [
        str(binary_path),
        "--demo",
        "--no-open",
        "--no-auto-exit",
        "--port",
        str(port),
    ]
    print(f"[smoke-test] Launching frozen binary: {' '.join(cmd)}")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + timeout_seconds
        ready = False
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=3)
                raise RuntimeError(
                    f"Frozen binary exited early (code={proc.returncode}):\n"
                    f"STDOUT: {out.decode('utf-8', errors='replace')}\n"
                    f"STDERR: {err.decode('utf-8', errors='replace')}"
                )
            try:
                with urllib.request.urlopen(f"{base_url}/api/status", timeout=1.5) as resp:
                    if resp.status == 200:
                        status_data = json.loads(resp.read().decode("utf-8"))
                        if status_data.get("demo_mode") is True:
                            ready = True
                            break
            except Exception as exc:
                last_err = exc
            time.sleep(0.25)

        if not ready:
            raise RuntimeError(f"Frozen binary did not become ready within {timeout_seconds}s: {last_err}")

        # 1) Verify index HTML & favicon load from bundled static/assets
        with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "QQ 音乐智能理歌台" in html

        with urllib.request.urlopen(f"{base_url}/favicon.ico", timeout=5) as resp:
            assert resp.status == 200
            assert len(resp.read()) > 100

        # 2) Verify demo hero pure-Mandarin OST playlist loads from bundled real JSON & clusters cleanly
        load_req = urllib.request.Request(
            f"{base_url}/api/playlists/9001/load",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(load_req, timeout=15) as resp:
            assert resp.status == 200
            hero = json.loads(resp.read().decode("utf-8"))
            assert hero["count"] == 12
            assert hero["score_after"] > hero["score_before"] + 0.08

        # 3) Verify independent sort proof works inside frozen bundle
        proof_body = json.dumps(
            {
                "mode": hero["mode"],
                "ordered_indices": hero["ordered_indices"],
                "loop_closure": hero["loop_closure"],
            }
        ).encode("utf-8")
        proof_req = urllib.request.Request(
            f"{base_url}/api/playlists/9001/proof",
            data=proof_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(proof_req, timeout=15) as resp:
            assert resp.status == 200
            proof = json.loads(resp.read().decode("utf-8"))
            assert proof["metrics"]["energy_hard_jumps"]["after"] == 0

        # 4) Verify keyring backend discovery works inside frozen bundle (no crash)
        with urllib.request.urlopen(f"{base_url}/api/settings", timeout=5) as resp:
            assert resp.status == 200
            settings_data = json.loads(resp.read().decode("utf-8"))
            assert settings_data["demo_mode"] is True

        # 5) Verify 6-mode side-by-side comparison works inside frozen bundle
        cmp_req = urllib.request.Request(
            f"{base_url}/api/playlists/9001/compare",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(cmp_req, timeout=15) as resp:
            assert resp.status == 200
            cmp_data = json.loads(resp.read().decode("utf-8"))
            assert len(cmp_data.get("comparisons", [])) == 6

        print(
            f"[smoke-test] PASSED! Frozen bundle served HTML, favicon, 12-track real OST "
            f"({hero['score_before']:.3f} -> {hero['score_after']:.3f}), and sort proof cleanly."
        )
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


def find_user_runtime_entries(directory: Path) -> list[str]:
    """Return user runtime files/directories (`.env`, `data`, `snapshots`) present inside `directory`."""
    if not directory.is_dir():
        return []
    found: list[str] = []
    for name in (".env", "data", "snapshots"):
        if (directory / name).exists():
            found.append(name)
    return found


def _package_windows(
    project_root: Path,
    dist_dir: Path,
    version: str,
    *,
    run_smoke: bool,
) -> Path:
    raw_dir = dist_dir / APP_INTERNAL_NAME
    if not raw_dir.is_dir():
        raise FileNotFoundError(f"Expected PyInstaller output folder missing: {raw_dir}")

    # Stage inside an isolated temp directory so we NEVER pack user data into `.zip`
    # and NEVER destroy an existing portable folder containing `.env`, `data/`, or `snapshots/`.
    stage_root = dist_dir / "_win_stage"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    staged_dir = stage_root / APP_DISPLAY_NAME_WIN
    stage_root.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(raw_dir), str(staged_dir))

        raw_exe = staged_dir / f"{APP_INTERNAL_NAME}.exe"
        staged_exe = staged_dir / f"{APP_DISPLAY_NAME_WIN}.exe"
        if raw_exe.is_file():
            raw_exe.rename(staged_exe)

        # Companion one-click offline demo launcher (exits immediately, zero hanging console)
        demo_bat = staged_dir / "零账号体验演示.bat"
        demo_bat.write_text(
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f'start "" "%~dp0{APP_DISPLAY_NAME_WIN}.exe" --demo\r\n',
            encoding="utf-8",
        )

        readme_txt = staged_dir / "使用说明.txt"
        readme_txt.write_text(_windows_readme_text(version), encoding="utf-8-sig")

        if run_smoke:
            smoke_test_frozen_binary(staged_exe)

        arch = _norm_arch()
        zip_path = dist_dir / f"{APP_INTERNAL_NAME}-v{version}-Windows-{arch}.zip"
        if zip_path.exists():
            zip_path.unlink()

        print(f"[package] Creating portable zip: {zip_path}")
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for file_path in sorted(staged_dir.rglob("*")):
                if file_path.is_file():
                    arcname = Path(APP_DISPLAY_NAME_WIN) / file_path.relative_to(staged_dir)
                    zf.write(file_path, arcname.as_posix())

        with zipfile.ZipFile(zip_path, "r") as zf:
            corrupted_member = zf.testzip()
            if corrupted_member is not None:
                raise RuntimeError(f"Zip integrity check failed on member: {corrupted_member}")

        sidecar = _write_sha256_sidecar(zip_path)
        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"[package] Done: {zip_path} ({size_mb:.1f} MB) + {sidecar.name}")

        friendly_dir = dist_dir / APP_DISPLAY_NAME_WIN
        user_entries = find_user_runtime_entries(friendly_dir)
        if user_entries:
            raise RuntimeError(
                f"Refusing to overwrite existing portable directory {friendly_dir} because it contains "
                f"user data ({', '.join(user_entries)}). Clean zip was already written to {zip_path}; "
                "move your user data out before replacing the unpacked folder."
            )
        if friendly_dir.exists():
            shutil.rmtree(friendly_dir)
        shutil.move(str(staged_dir), str(friendly_dir))
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)

    return zip_path


def _package_macos(
    project_root: Path,
    dist_dir: Path,
    version: str,
    *,
    run_smoke: bool,
) -> Path:
    raw_app = dist_dir / f"{APP_INTERNAL_NAME}.app"
    if not raw_app.is_dir():
        raise FileNotFoundError(f"Expected PyInstaller `.app` bundle missing: {raw_app}")

    # Polish Info.plist metadata (display name, LSUIElement, high-DPI, min macOS 12)
    plist_path = raw_app / "Contents" / "Info.plist"
    if plist_path.is_file():
        with open(plist_path, "rb") as fh:
            plist_data = plistlib.load(fh)
        plist_data["CFBundleDevelopmentRegion"] = "zh_CN"
        plist_data["CFBundleDisplayName"] = APP_DISPLAY_NAME_MAC
        plist_data["CFBundleName"] = APP_DISPLAY_NAME_MAC
        plist_data["CFBundleIdentifier"] = APP_BUNDLE_ID
        plist_data["CFBundleShortVersionString"] = version
        plist_data["CFBundleVersion"] = version
        plist_data["LSMinimumSystemVersion"] = "12.0"
        plist_data["NSHighResolutionCapable"] = True
        plist_data["LSUIElement"] = True
        with open(plist_path, "wb") as fh:
            plistlib.dump(plist_data, fh)

    friendly_app = dist_dir / f"{APP_DISPLAY_NAME_MAC}.app"
    if friendly_app.exists():
        shutil.rmtree(friendly_app)
    raw_app.rename(friendly_app)

    # Ad-hoc sign so Apple Silicon macOS runs the modified plist cleanly locally
    if shutil.which("codesign"):
        subprocess.run(
            ["codesign", "--force", "--deep", "--sign", "-", str(friendly_app)],
            check=False,
        )

    binary_path = friendly_app / "Contents" / "MacOS" / APP_INTERNAL_NAME
    if run_smoke:
        smoke_test_frozen_binary(binary_path)

    # Stage DMG folder with .app + Applications symlink + offline demo launcher + README
    stage_dir = dist_dir / "_dmg_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(friendly_app, stage_dir / friendly_app.name, symlinks=True)
        os.symlink("/Applications", stage_dir / "Applications")

        demo_cmd = stage_dir / "零账号体验演示.command"
        demo_cmd.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'DIR="$(cd "$(dirname "$0")" && pwd)"\n'
            f'APP_BIN="$DIR/{APP_DISPLAY_NAME_MAC}.app/Contents/MacOS/{APP_INTERNAL_NAME}"\n'
            f'if [[ ! -x "$APP_BIN" ]]; then APP_BIN="/Applications/{APP_DISPLAY_NAME_MAC}.app/Contents/MacOS/{APP_INTERNAL_NAME}"; fi\n'
            'exec "$APP_BIN" --demo\n',
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(demo_cmd, demo_cmd.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        (stage_dir / "首次打开必读.txt").write_text(
            _macos_readme_text(version),
            encoding="utf-8",
            newline="\n",
        )

        arch = _norm_arch()
        dmg_path = dist_dir / f"{APP_INTERNAL_NAME}-v{version}-macOS-{arch}.dmg"
        if dmg_path.exists():
            dmg_path.unlink()

        print(f"[package] Creating macOS DMG: {dmg_path}")
        subprocess.run(
            [
                "hdiutil",
                "create",
                "-volname",
                APP_DISPLAY_NAME_MAC,
                "-srcfolder",
                str(stage_dir),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ],
            check=True,
        )
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    sidecar = _write_sha256_sidecar(dmg_path)
    size_mb = dmg_path.stat().st_size / (1024 * 1024)
    print(f"[package] Done: {dmg_path} ({size_mb:.1f} MB) + {sidecar.name}")
    return dmg_path


def main(argv: list[str] | None = None) -> int:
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

    parser = argparse.ArgumentParser(
        description="Build zero-Python standalone Windows (.zip) or macOS (.dmg) release bundle."
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=None,
        help="Output dist directory (default: <repo>/dist)",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Launch the built frozen binary in --demo --no-open mode and verify HTTP endpoints.",
    )
    args = parser.parse_args(argv)

    project_root = Path(__file__).resolve().parent.parent
    dist_dir = (args.dist_dir or (project_root / "dist")).resolve()
    work_dir = (project_root / "build" / "pyinstaller").resolve()
    spec_dir = work_dir / "spec"
    dist_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    spec_dir.mkdir(parents=True, exist_ok=True)

    version = _read_app_version(project_root)
    mac_icns: Path | None = None
    if sys.platform == "darwin":
        icns_candidate = work_dir / "AppIcon.icns"
        if _build_icns_from_png(project_root / "assets" / "app_icon.png", icns_candidate):
            mac_icns = icns_candidate

    cmd = build_pyinstaller_command(
        project_root,
        dist_dir=dist_dir,
        work_dir=work_dir,
        spec_dir=spec_dir,
        mac_icns=mac_icns,
    )
    print(f"[build] Running PyInstaller for {sys.platform} ({_norm_arch()}), version {version}...")
    subprocess.run(cmd, cwd=str(project_root), check=True)

    if sys.platform == "win32":
        _package_windows(project_root, dist_dir, version, run_smoke=args.smoke_test)
    elif sys.platform == "darwin":
        _package_macos(project_root, dist_dir, version, run_smoke=args.smoke_test)
    else:
        print(f"[build] Unsupported release OS {sys.platform}; raw bundle is at {dist_dir / APP_INTERNAL_NAME}")
        if args.smoke_test:
            smoke_test_frozen_binary(dist_dir / APP_INTERNAL_NAME / APP_INTERNAL_NAME)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
