"""Release-pipeline guards that can be unit-tested offline.

`run`    - verify a previous run is safe to promote without rebuilding: same workflow,
           same commit as this dispatch, and the quality gate plus BOTH platform builds
           actually ran and succeeded (not skipped, not an older workflow layout).
`assets` - verify the release asset set carries the package version (and tag, if any).

Usage (from the release workflow):
    python3 scripts/release_guard.py run --meta reuse_meta.json --expected-sha "$GITHUB_SHA"
    python3 scripts/release_guard.py assets --dir release_assets --version 0.1.0 [--tag v0.1.0]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

WORKFLOW_NAME = "Build Release Packages (Windows + macOS)"
REQUIRED_JOBS = (
    "Pre-Release Quality, Privacy & Version Gate",
    "Build Windows x64 Portable (.zip)",
    "Build macOS Apple Silicon (.dmg)",
)


def check_reuse_run(meta: dict, *, expected_sha: str) -> list[str]:
    """Return human-readable reasons to refuse promoting this run (empty list = OK)."""
    errors: list[str] = []
    if meta.get("workflowName") != WORKFLOW_NAME:
        errors.append(f"workflow is {meta.get('workflowName')!r}, expected {WORKFLOW_NAME!r}")
    if meta.get("conclusion") != "success":
        errors.append(f"run conclusion is {meta.get('conclusion')!r}, expected 'success'")
    head = str(meta.get("headSha") or "")
    if not expected_sha or head != expected_sha:
        errors.append(f"run was built from {head[:12] or '?'}, not this commit {expected_sha[:12] or '?'}")
    jobs = {str(j.get("name")): j for j in meta.get("jobs") or [] if isinstance(j, dict)}
    for name in REQUIRED_JOBS:
        job = jobs.get(name)
        if job is None:
            errors.append(f"required job {name!r} is missing (older workflow layout?)")
        elif job.get("conclusion") != "success":
            errors.append(f"required job {name!r} concluded {job.get('conclusion')!r}, expected 'success'")
    return errors


def check_asset_versions(names: list[str], *, version: str, tag: str = "") -> list[str]:
    errors: list[str] = []
    bundles = [n for n in names if not n.endswith(".sha256")]
    for name in bundles:
        if f"QQMusicSmartSorter-v{version}-" not in name:
            errors.append(f"asset {name!r} does not carry package version v{version}")
    if tag and tag != f"v{version}" and not tag.startswith(f"v{version}-"):
        errors.append(f"release tag {tag!r} does not match package version v{version}")
    return errors


def check_tag_target(refs: str, tag: str, expected_sha: str) -> list[str]:
    """Allow an absent draft tag, or the exact commit (peel annotated tags)."""
    name = f"refs/tags/{tag}"
    targets = {}
    for line in refs.splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[1] not in (name, name + "^{}") or fields[1] in targets:
            return ["unexpected remote tag reference"]
        targets[fields[1]] = fields[0]
    if targets and (name not in targets or targets.get(name + "^{}", targets[name]) != expected_sha):
        return ["existing tag does not point at the verified commit"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--meta", required=True)
    run_p.add_argument("--expected-sha", required=True)
    tag = sub.add_parser("tag")
    tag.add_argument("--refs", required=True)
    tag.add_argument("--tag", required=True)
    tag.add_argument("--expected-sha", required=True)
    assets_p = sub.add_parser("assets")
    assets_p.add_argument("--dir", required=True)
    assets_p.add_argument("--version", required=True)
    assets_p.add_argument("--tag", default="")
    args = parser.parse_args(argv)

    if args.cmd == "tag":
        errors = check_tag_target(Path(args.refs).read_text(encoding="utf-8"), args.tag, args.expected_sha)
    elif args.cmd == "run":
        meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
        errors = check_reuse_run(meta, expected_sha=args.expected_sha)
    else:
        names = sorted(p.name for p in Path(args.dir).iterdir() if p.is_file())
        errors = check_asset_versions(names, version=args.version, tag=args.tag)
    for err in errors:
        print(f"Refusing release: {err}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
