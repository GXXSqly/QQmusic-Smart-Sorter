"""Unified local & CI engineering verification script.

Runs the full offline quality gate in one deterministic command:
1. Package version consistency (`pyproject.toml` == `qqmusic_smart_sorter.__version__`)
2. Lockfile integrity (`uv lock --check --offline`, when `uv` is available)
3. Static lint (`ruff check src tests scripts`)
4. Frontend ES module syntax verification (`node --check` on `web/static/js/*.js`)
5. Unit & integration test suite (`pytest -q`)
6. Repository privacy & secret leak audit (`scripts/audit_privacy.py`)

Usage:
    python scripts/check_all.py
    python scripts/check_all.py --skip-tests
    python scripts/check_all.py --version-only
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def check_version_consistency(root: Path = REPO_ROOT) -> str:
    """Ensure `pyproject.toml` version matches `qqmusic_smart_sorter.__version__`."""
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    declared = str(pyproject["project"]["version"])

    src_dir = str(root / "src")
    added = False
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
        added = True
    try:
        from qqmusic_smart_sorter import __version__

        runtime = str(__version__)
    finally:
        if added and sys.path and sys.path[0] == src_dir:
            sys.path.pop(0)

    if declared != runtime:
        raise RuntimeError(
            f"Version mismatch: pyproject.toml={declared!r} != qqmusic_smart_sorter.__version__={runtime!r}"
        )
    return declared


def _run_step(label: str, cmd: list[str], *, cwd: Path = REPO_ROOT, env: dict[str, str] | None = None) -> None:
    print(f"[check] {label}: {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=cwd, env=env)
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)


def _find_tool(name: str) -> str | None:
    """Prefer tools inside the active Python environment's Scripts/bin directory."""
    py_dir = Path(sys.executable).resolve().parent
    for suffix in ("", ".exe", ".cmd"):
        candidate = py_dir / f"{name}{suffix}"
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run full local engineering & privacy quality checks.")
    parser.add_argument("--version-only", action="store_true", help="Only verify package version consistency.")
    parser.add_argument("--skip-tests", action="store_true", help="Skip pytest execution (lint/syntax/privacy only).")
    parser.add_argument("--skip-lock", action="store_true", help="Skip `uv lock --check --offline`.")
    parser.add_argument("--skip-node", action="store_true", help="Skip `node --check` on frontend ES modules.")
    args = parser.parse_args(argv)

    version = check_version_consistency(REPO_ROOT)
    print(f"[check] Version consistency OK: v{version}")
    if args.version_only:
        return 0

    if not args.skip_lock:
        uv_bin = shutil.which("uv")
        if uv_bin:
            _run_step("Lockfile integrity", [uv_bin, "lock", "--check", "--offline"])
        else:
            print("[check] Skipping uv lock check (`uv` not found on PATH)")

    ruff_bin = _find_tool("ruff")
    if not ruff_bin:
        print("[check] ERROR: `ruff` not found in environment.", file=sys.stderr)
        return 1
    _run_step("Ruff lint", [ruff_bin, "check", "src", "tests", "scripts"])

    if not args.skip_node:
        node_bin = shutil.which("node")
        if node_bin:
            js_files = sorted((REPO_ROOT / "src" / "qqmusic_smart_sorter" / "web" / "static" / "js").glob("*.js"))
            if not js_files:
                print("[check] ERROR: No frontend JS modules found.", file=sys.stderr)
                return 1
            for js_file in js_files:
                _run_step(f"JS syntax ({js_file.name})", [node_bin, "--check", str(js_file)])
            _run_step("Recovery modal race", [node_bin, str(REPO_ROOT / "tests" / "recovery_modal.mjs")])
        else:
            print("[check] Skipping JS syntax check (`node` not found on PATH)")

    if not args.skip_tests:
        pytest_bin = _find_tool("pytest")
        if not pytest_bin:
            print("[check] ERROR: `pytest` not found in environment.", file=sys.stderr)
            return 1
        env = dict(os.environ)
        env["NO_COLOR"] = "1"
        _run_step("Pytest suite", [pytest_bin, "-q"], env=env)

    _run_step("Privacy & secret audit", [sys.executable, str(REPO_ROOT / "scripts" / "audit_privacy.py")])
    print("[check] ALL ENGINEERING CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
