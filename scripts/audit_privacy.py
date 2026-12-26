"""Pre-release full-repository privacy & secret leak audit script.

Scans all git-tracked files (plus untracked non-ignored files) to guarantee:
1. No forbidden local/secret files (`.env`, `data/`, `snapshots/`, `*.db`, `docs/LOCAL_CONTEXT.md`,
   `qr_*.png`, `*cookie*`, `*credential*`) are tracked by Git.
2. No hardcoded API keys, GitHub tokens, cloud keys, raw QQ Music auth tokens, or personal
   machine filesystem paths (`C:\\Users\\<name>`, `/Users/<name>`, `D:\\QQmusic-Smart-Sorter`)
   appear in any public text file.

Run locally or in GitHub Actions CI:
    python scripts/audit_privacy.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Forbidden git-tracked paths/patterns
FORBIDDEN_PATH_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Legacy settings temp file", re.compile(r"(^|/)\.\.env\.tmp\.", re.IGNORECASE)),
    ("Local .env file", re.compile(r"(^|/)\.env($|\.(?!example$))", re.IGNORECASE)),
    ("Local runtime data/", re.compile(r"(^|/)data/", re.IGNORECASE)),
    ("Local snapshots/", re.compile(r"(^|/)snapshots/", re.IGNORECASE)),
    ("SQLite database file", re.compile(r"\.(db|sqlite|sqlite3)(-wal|-shm|-journal)?$", re.IGNORECASE)),
    ("Machine-local context doc", re.compile(r"(^|/)docs/LOCAL_CONTEXT\.md$", re.IGNORECASE)),
    ("Temporary QR image", re.compile(r"(^|/)qr_.*\.png$", re.IGNORECASE)),
    ("Credential/cookie artifact", re.compile(r"(^|/)[^/]*(cookie|credential)[^/]*\.(json|txt|dat|pem|key)$", re.IGNORECASE)),
]

# Secret & personal-path regex rules for public text files
CONTENT_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Google / Gemini API key", re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b")),
    ("OpenAI / DeepSeek style secret key", re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b")),
    ("GitHub personal access token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private key PEM block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Hardcoded Windows user home path", re.compile(r"[A-Za-z]:\\Users\\(?!<|your|username|example)[^\\\s\"'`]+", re.IGNORECASE)),
    ("Hardcoded macOS user home path", re.compile(r"/Users/(?!<|your|username|example)[^/\s\"'`]+")),
    ("Hardcoded local workspace drive path", re.compile(r"\b[D-Z]:\\QQmusic-Smart-Sorter\b", re.IGNORECASE)),
    ("Raw QQ Music musickey token", re.compile(r'"musickey"\s*:\s*"[^"]{16,}"', re.IGNORECASE)),
    ("Raw QQ Music psrf token", re.compile(r'"psrf_qqaccess_token"\s*:\s*"[^"]{16,}"', re.IGNORECASE)),
    ("Personal numeric QQ email", re.compile(r"\b[0-9]{6,}@qq\.com\b", re.IGNORECASE)),
]

TEXT_EXTENSIONS = {
    ".py", ".md", ".txt", ".toml", ".yml", ".yaml", ".json", ".ini", ".cfg",
    ".html", ".css", ".js", ".mjs", ".bat", ".vbs", ".command", ".sh", ".example",
    ".gitignore", ".gitattributes",
}

# Files that legitimately document test/example patterns or this auditor itself
SELF_FILE = "scripts/audit_privacy.py"
ALLOWLIST_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "tests/": [
        re.compile(
            r"sk-[a-zA-Z0-9\-_]*test|sk-demo|sk-dummy|AIzaSyTest|AIzaSyDemo|AIzaSyFake|test_musickey",
            re.IGNORECASE,
        ),
    ],
}


def _sanitized_git_env(base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Strip malformed `GIT_CONFIG_COUNT` triplets so `git ls-files` never exits 128."""
    env = dict(os.environ if base_env is None else base_env)
    raw_count = env.get("GIT_CONFIG_COUNT")
    if raw_count is None:
        return env
    try:
        count = int(raw_count)
    except ValueError:
        count = -1
    valid = count >= 0 and all(
        f"GIT_CONFIG_KEY_{idx}" in env and f"GIT_CONFIG_VALUE_{idx}" in env
        for idx in range(count)
    )
    if not valid:
        for key in list(env):
            if key == "GIT_CONFIG_COUNT" or key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
                env.pop(key, None)
    return env


def _git_candidate_files(root: Path) -> list[str]:
    """Return tracked + untracked-non-ignored relative POSIX paths from git."""
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        env=_sanitized_git_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _is_text_file(rel_path: str) -> bool:
    p = Path(rel_path)
    if p.name in {"LICENSE", ".gitignore", ".gitattributes", ".env.example"}:
        return True
    return p.suffix.lower() in TEXT_EXTENSIONS


def audit_repository(root: Path = REPO_ROOT) -> list[str]:
    """Scan repository files and return a list of human-readable privacy/secret findings."""
    findings: list[str] = []
    files = _git_candidate_files(root)

    for rel in files:
        norm_rel = rel.replace("\\", "/")
        for label, pat in FORBIDDEN_PATH_PATTERNS:
            if pat.search(norm_rel):
                findings.append(f"[FORBIDDEN FILE] {norm_rel} ({label})")

        if norm_rel == SELF_FILE or not _is_text_file(norm_rel):
            continue

        abs_path = root / norm_rel
        if not abs_path.is_file():
            continue

        try:
            text = abs_path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            findings.append(f"[READ ERROR] {norm_rel}: {exc}")
            continue

        allow_pats: list[re.Pattern[str]] = []
        for prefix, pats in ALLOWLIST_PATTERNS.items():
            if norm_rel.startswith(prefix):
                allow_pats.extend(pats)

        for lineno, line in enumerate(text.splitlines(), start=1):
            for label, pat in CONTENT_RULES:
                match = pat.search(line)
                if match:
                    matched_text = match.group(0)
                    if any(ap.search(matched_text) or ap.search(line) for ap in allow_pats):
                        continue
                    findings.append(
                        f"[LEAK] {norm_rel}:{lineno} — {label}"
                    )

    return findings


def main() -> int:
    findings = audit_repository(REPO_ROOT)
    if findings:
        print(f"Privacy audit FAILED with {len(findings)} finding(s):", file=sys.stderr)
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("Privacy audit PASSED: 0 secrets, 0 forbidden files, 0 personal path leaks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
