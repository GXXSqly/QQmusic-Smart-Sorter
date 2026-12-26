"""Account session generation, playlist identity guards, and multi-account archival storage."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..domain import PlaylistSafetyError
from .schema import join_state_rows, split_state_rows, utc_now_iso


class _AccountStoreMixin:
    """Mixin for `SongCacheDB` owning active account session & lossless account archival."""

    _conn: sqlite3.Connection

    def _commit(self) -> None: ...  # Provided by SongCacheDB

    def atomic(self, session: tuple[int, int] | None = None) -> Any: ...  # Provided by SongCacheDB

    def session(self) -> tuple[int, int]:
        row = self._conn.execute(
            "SELECT (SELECT value FROM app_meta WHERE key='active_account_id'),"
            "(SELECT value FROM app_meta WHERE key='session_generation')"
        ).fetchone()
        return int(row[0] or 0), int(row[1] or 0)

    def check_session(self, expected: tuple[int, int] | None) -> None:
        if expected is not None and self.session() != expected:
            raise PlaylistSafetyError("账号会话已变化，请重新加载。")

    def renew_session(self) -> None:
        self._conn.execute(
            "INSERT INTO app_meta VALUES ('session_generation','1') "
            "ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1"
        )
        self._commit()

    # --- Shared privacy settings (same data dir => every CLI / web process / task sees it) ---

    def lyric_privacy(self) -> tuple[bool | None, int]:
        """Return `(include_lyric or None if never recorded, version)`."""
        row = self._conn.execute(
            "SELECT (SELECT value FROM app_meta WHERE key='privacy_include_lyric'),"
            "(SELECT value FROM app_meta WHERE key='privacy_version')"
        ).fetchone()
        value = None if row[0] is None else row[0] == "1"
        return value, int(row[1] or 0)

    def set_lyric_privacy(self, include_lyric: bool) -> int:
        """Record the lyric choice; bumps the version only when the value actually changes."""
        value, version = self.lyric_privacy()
        if value is not None and value == bool(include_lyric):
            return version
        version += 1
        self._conn.executemany(
            "INSERT INTO app_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [("privacy_include_lyric", "1" if include_lyric else "0"), ("privacy_version", str(version))],
        )
        self._commit()
        return version

    def activate(self, owner: int) -> tuple[int, int]:
        if owner <= 0:
            raise PlaylistSafetyError("无法确认账号归属。")
        with self.atomic():
            self.switch_active_account(owner)
            return self.session()

    def check_playlist(self, dirid: int, tid: int) -> None:
        row = self._conn.execute(
            "SELECT tid FROM playlist_catalog WHERE dirid=?", (dirid,)
        ).fetchone()
        if not row and self._conn.execute(
            "SELECT 1 FROM app_meta WHERE key=?",
            (f"missing:{self.get_active_account_id() or 0}:{dirid}",),
        ).fetchone():
            raise PlaylistSafetyError("当前目录中未找到歌单，历史记录仅供查看，请重新检查云端变化。")
        if row and row[0] != tid:
            raise PlaylistSafetyError("歌单身份已变化，请刷新目录。")

    def get_active_account_id(self) -> int | None:
        row = self._conn.execute(
            "SELECT value FROM app_meta WHERE key = 'active_account_id'"
        ).fetchone()
        if row is None:
            return None
        try:
            val = int(row[0])
            return val if val > 0 else None
        except (TypeError, ValueError):
            return None

    def set_active_account_id(self, account_id: int) -> None:
        self._conn.execute(
            """
            INSERT INTO app_meta (key, value)
            VALUES ('active_account_id', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(int(account_id)),),
        )
        self._commit()

    def switch_active_account(
        self, new_account_id: int, *, previous_account_id: int | None = None
    ) -> bool:
        with self.atomic():
            changed = self._switch(new_account_id, previous_account_id=previous_account_id)
            if changed:
                self.renew_session()
            return changed

    def _switch(
        self,
        new_account_id: int,
        *,
        previous_account_id: int | None = None,
    ) -> bool:
        """Archive outgoing account's playlist tables and restore `new_account_id`'s archive if any.

        Global song tables (`songs_native`, `songs_profile`) remain shared across accounts.
        Returns True when an actual account switch occurred.
        """
        _ = previous_account_id
        new_id = int(new_account_id)
        if new_id <= 0:
            return False

        current_id = self.get_active_account_id()
        if current_id is None:
            # Never attribute unowned legacy playlists to whoever logs in first.
            if not any(
                self._conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                for table in ("playlist_catalog", "playlist_tracks_cache", "playlist_last_state")
            ):
                self.set_active_account_id(new_id)
                self.renew_session()
                return False
            current_id = 0

        if current_id == new_id:
            return False

        now = utc_now_iso()
        # 1) Archive outgoing account's per-account playlist tables
        catalog_rows = self._conn.execute(
            "SELECT dirid, tid, title, songnum, sort_order, updated_at, cloud_update_time "
            "FROM playlist_catalog ORDER BY sort_order ASC"
        ).fetchall()
        tracks_rows = self._conn.execute(
            "SELECT dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time "
            "FROM playlist_tracks_cache"
        ).fetchall()
        state_rows = self._conn.execute(
            "SELECT dirid, tid, title, song_ids_json, updated_at, song_pairs_json FROM playlist_last_state"
        ).fetchall()
        # Archive rows stay 5 columns wide so the released v0.1.0 build can still switch back.
        narrow_state, state_pairs = split_state_rows(state_rows)

        self._conn.execute(
            """
            INSERT INTO account_playlist_archive (
                account_id, catalog_json, tracks_cache_json, last_state_json, updated_at,
                last_state_pairs_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                catalog_json = excluded.catalog_json,
                tracks_cache_json = excluded.tracks_cache_json,
                last_state_json = excluded.last_state_json,
                updated_at = excluded.updated_at,
                last_state_pairs_json = excluded.last_state_pairs_json
            """,
            (
                current_id,
                json.dumps([list(r) for r in catalog_rows], ensure_ascii=False),
                json.dumps([list(r) for r in tracks_rows], ensure_ascii=False),
                json.dumps(narrow_state, ensure_ascii=False),
                now,
                json.dumps(state_pairs, ensure_ascii=False),
            ),
        )

        # 2) Clear active per-account tables
        self._conn.execute("DELETE FROM playlist_catalog")
        self._conn.execute("DELETE FROM playlist_tracks_cache")
        self._conn.execute("DELETE FROM playlist_last_state")

        # 3) Restore incoming account's archived playlist tables if previously seen
        archived = self._conn.execute(
            "SELECT catalog_json, tracks_cache_json, last_state_json, last_state_pairs_json "
            "FROM account_playlist_archive WHERE account_id = ?",
            (new_id,),
        ).fetchone()
        if archived is not None:
            restored_cat = json.loads(archived[0])
            restored_tracks = json.loads(archived[1])
            restored_state = json.loads(archived[2])
            if restored_cat:
                self._conn.executemany(
                    """
                    INSERT INTO playlist_catalog (
                        dirid, tid, title, songnum, sort_order, updated_at, cloud_update_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [tuple(r) for r in restored_cat],
                )
            if restored_tracks:
                self._conn.executemany(
                    """
                    INSERT INTO playlist_tracks_cache (
                        dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [tuple(r) for r in restored_tracks],
                )
            if restored_state:
                normalized_state = join_state_rows(restored_state, archived[3])
                self._conn.executemany(
                    """
                    INSERT INTO playlist_last_state (
                        dirid, tid, title, song_ids_json, updated_at, song_pairs_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    normalized_state,
                )

        # 4) Record newly active account
        self._conn.execute(
            """
            INSERT INTO app_meta (key, value)
            VALUES ('active_account_id', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(new_id),),
        )
        self._commit()
        return True
