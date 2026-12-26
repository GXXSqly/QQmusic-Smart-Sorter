"""SQLite local cache coordinator combining schema, account, song, and playlist stores.

Each song is fetched from QQ Music and analyzed by the AI provider ONCE globally,
then shared across all playlists and future re-sorts, while playlist catalogs/tracks/baselines
are isolated per account via lossless archival.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .account_store import _AccountStoreMixin
from .playlist_store import _PlaylistStoreMixin
from .schema import (
    SCHEMA_VERSION,
    backup_before_upgrade,
    init_schema,
)
from .schema import (
    CachedPlaylistTracks as CachedPlaylistTracks,
)
from .schema import (
    PlaylistCatalogItem as PlaylistCatalogItem,
)
from .schema import (
    PlaylistStateRecord as PlaylistStateRecord,
)
from .song_store import _SongStoreMixin


class SongCacheDB(_AccountStoreMixin, _SongStoreMixin, _PlaylistStoreMixin):
    """Lightweight SQLite store (zero external dependencies) for global song caching."""

    def __init__(self, db_path: Path) -> None:
        self._atomic = False
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        try:
            self._conn.execute("PRAGMA busy_timeout = 10000")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.execute("PRAGMA temp_store = MEMORY")
            self._conn.execute("PRAGMA cache_size = -8000")
            current_version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if current_version < SCHEMA_VERSION:
                backup_before_upgrade(self._conn, self.db_path)
                self._conn.execute("PRAGMA journal_mode = WAL")
                init_schema(self._conn)
                self._commit()
        except BaseException:
            self._conn.close()
            raise

    def _commit(self) -> None:
        if not self._atomic:
            self._conn.commit()

    @contextmanager
    def atomic(self, session: tuple[int, int] | None = None):
        """Short exclusive write transaction (`BEGIN IMMEDIATE`). Never await network I/O here."""
        if self._atomic:
            self.check_session(session)
            yield
            return
        self._conn.execute("BEGIN IMMEDIATE")
        self._atomic = True
        try:
            self.check_session(session)
            yield
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            self._atomic = False

    @contextmanager
    def read_atomic(self, session: tuple[int, int] | None = None):
        """Consistent WAL MVCC read snapshot (`BEGIN`) without acquiring the global write lock."""
        if self._atomic:
            self.check_session(session)
            yield
            return
        self._conn.execute("BEGIN")
        self._atomic = True
        try:
            self.check_session(session)
            yield
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            self._atomic = False

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SongCacheDB:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
