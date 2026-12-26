"""Cross-process lyric privacy: one shared, versioned record per data directory.

The record lives in the shared SQLite `app_meta` table, so every CLI run, every web
process and every background task on the same data directory sees the same choice.
A task captures the version when it starts; before EVERY lyric fetch and EVERY AI
send it re-reads the record. If the version changed, the task stops before sending
anything else (`OutboundCancelled`). Requests that already left cannot be recalled.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from ..domain import PlaylistSafetyError
from ..providers.send_policy import LyricGate, OutboundCancelled
from ..storage import SongCacheDB


def sync_lyric_privacy(db_path: Path, include_lyric: bool) -> bool:
    """Reconcile the configured value with the shared record; returns the effective value.

    Only ever moves towards MORE privacy: a missing record is initialised, a configured
    "off" switches the shared record off, but a configured "on" never re-enables a shared
    "off" (that needs an explicit save in the settings page, see `set_lyric_privacy`).
    """
    with SongCacheDB(db_path) as db, db.atomic():
        value, _ = db.lyric_privacy()
        if value is None or (value and not include_lyric):
            db.set_lyric_privacy(bool(include_lyric))
            return bool(include_lyric)
        return bool(value) and bool(include_lyric)


def set_lyric_privacy(db_path: Path, include_lyric: bool) -> int:
    """Explicit user choice (settings page): record it and bump the shared version."""
    with SongCacheDB(db_path) as db, db.atomic():
        return db.set_lyric_privacy(bool(include_lyric))


def shared_lyric_gate(
    db_path: Path,
    include_lyric: bool,
    *,
    extra: Callable[[], bool] | None = None,
    session: tuple[int, int] | None = None,
    playlist: tuple[int, int, int] | None = None,
    start_version: int | None = None,
) -> LyricGate:
    """Per-send policy bound to the shared record version captured now.

    Returns whether lyrics may be fetched/sent for THIS request; raises `OutboundCancelled`
    once the shared privacy version changed (any process saved a different choice).
    `extra` adds a caller-local check (e.g. the web process's own settings object).
    """
    if start_version is None:
        with SongCacheDB(db_path) as db:
            _, start_version = db.lyric_privacy()

    def _gate(active_db=None) -> bool:
        local_ok = True if extra is None else bool(extra())
        if not local_ok:
            raise OutboundCancelled("配置已变化，请重新选择。")
        try:
            connection = nullcontext(active_db) if active_db is not None else SongCacheDB(db_path)
            with connection as db, db.read_atomic(session):
                if playlist is not None:
                    dirid, tid, revision = playlist
                    db.check_playlist(dirid, tid)
                    db.check_revision(dirid, revision)
                value, version = db.lyric_privacy()
        except PlaylistSafetyError:
            raise OutboundCancelled("账号或歌单已变化，已停止旧任务，请重新加载。") from None
        if version != start_version:
            raise OutboundCancelled("歌词隐私设置已在其他窗口或进程中变更，已停止旧任务，请重新开始。")
        return bool(include_lyric) and value is not False and local_ok

    _gate.in_transaction = _gate
    return _gate
