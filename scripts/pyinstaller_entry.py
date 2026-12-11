"""Top-level PyInstaller entrypoint shim for QQmusic-Smart-Sorter standalone desktop bundles."""

from __future__ import annotations

from qqmusic_smart_sorter.desktop_entry import main

if __name__ == "__main__":
    raise SystemExit(main())
