"""Standalone Phase 0 protocol verification runner.

Examples:
    # Interactive full verification (creates temp playlist, tests signals & reorder, prompts to delete):
    .\\.venv\\Scripts\\python.exe scripts\\verify_phase0.py

    # Non-prompting run (keeps temp playlist so you can inspect it in QQ Music App first):
    .\\.venv\\Scripts\\python.exe scripts\\verify_phase0.py --method qq --keep

    # Safe guarded cleanup of ONLY the last temporary test playlist:
    .\\.venv\\Scripts\\python.exe scripts\\verify_phase0.py --cleanup
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from rich.console import Console

from qqmusic_smart_sorter.config import get_settings
from qqmusic_smart_sorter.phase0 import cleanup_last_phase0_playlist, run_phase0_verification


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Phase 0 safe protocol verification for QQmusic-Smart-Sorter.",
    )
    parser.add_argument(
        "--method",
        "-m",
        choices=["qq", "wx", "mobile"],
        default=None,
        help="QR login method if no valid keyring credential exists (qq / wx / mobile).",
    )
    parser.add_argument(
        "--count",
        "-n",
        type=int,
        default=8,
        help="Number of sample public tracks for the temporary test playlist (5~10, default: 8).",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Do not prompt to delete; leave the temp test playlist for inspection and clean up later with --cleanup.",
    )
    parser.add_argument(
        "--auto-delete",
        action="store_true",
        help="Immediately delete the temporary test playlist after verification.",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="Safely delete the temporary test playlist recorded from the previous Phase 0 run.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    settings = get_settings()
    console = Console()

    try:
        if args.cleanup:
            ok = asyncio.run(cleanup_last_phase0_playlist(settings, console=console))
            return 0 if ok else 1

        ok = asyncio.run(
            run_phase0_verification(
                settings,
                song_count=args.count,
                login_method=args.method,
                prompt_delete=not args.keep and not args.auto_delete,
                auto_delete=args.auto_delete,
                console=console,
            )
        )
        return 0 if ok else 1
    except KeyboardInterrupt:
        console.print("\n[yellow]已手动中断。如已创建临时测试歌单，可运行 `--cleanup` 安全删除。[/yellow]")
        return 130
    except Exception as exc:
        console.print(f"[bold red]运行失败：[/bold red]{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
