"""Active-account playlist catalog, track order cache, and sync baseline storage."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence

from ..domain import PlaylistSafetyError
from .schema import CachedPlaylistTracks, PlaylistCatalogItem, PlaylistStateRecord, utc_now_iso


class _PlaylistStoreMixin:
    """Mixin for `SongCacheDB` owning per-account playlist tables."""

    _conn: sqlite3.Connection

    def _commit(self) -> None: ...  # Provided by SongCacheDB

    def check_playlist(self, dirid: int, tid: int) -> None: ...  # Provided by _AccountStoreMixin

    # --- Playlist last-known state (for incremental insert & diffing) ---

    def save_playlist_state(
        self,
        *,
        dirid: int,
        tid: int,
        title: str,
        song_ids: Sequence[int],
        song_pairs: Sequence[tuple[int, int]] | None = None,
    ) -> None:
        now = utc_now_iso()
        pairs_json = (
            json.dumps([[int(a), int(b)] for a, b in song_pairs])
            if song_pairs is not None
            else None
        )
        self._conn.execute(
            """
            INSERT INTO playlist_last_state (dirid, tid, title, song_ids_json, updated_at, song_pairs_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(dirid) DO UPDATE SET
                tid = excluded.tid,
                title = excluded.title,
                song_ids_json = excluded.song_ids_json,
                updated_at = excluded.updated_at,
                song_pairs_json = excluded.song_pairs_json
            """,
            (dirid, tid, title, json.dumps([int(x) for x in song_ids]), now, pairs_json),
        )
        self._commit()

    @staticmethod
    def _parse_song_pairs(raw: str | None) -> list[tuple[int, int]] | None:
        if not raw:
            return None
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return None
        return [
            (int(pair[0]), int(pair[1]))
            for pair in parsed
            if isinstance(pair, list) and len(pair) >= 2
        ]

    def get_playlist_state(self, dirid: int) -> PlaylistStateRecord | None:
        row = self._conn.execute(
            "SELECT dirid, tid, title, song_ids_json, updated_at, song_pairs_json "
            "FROM playlist_last_state WHERE dirid = ?",
            (dirid,),
        ).fetchone()
        if row is None:
            return None
        return PlaylistStateRecord(
            dirid=int(row[0]),
            tid=int(row[1]),
            title=str(row[2]),
            song_ids=[int(x) for x in json.loads(row[3])],
            updated_at=str(row[4]),
            song_pairs=self._parse_song_pairs(row[5]),
        )

    def list_playlist_states(self) -> dict[int, PlaylistStateRecord]:
        rows = self._conn.execute(
            "SELECT dirid, tid, title, song_ids_json, updated_at, song_pairs_json FROM playlist_last_state"
        ).fetchall()
        return {
            int(row[0]): PlaylistStateRecord(
                dirid=int(row[0]),
                tid=int(row[1]),
                title=str(row[2]),
                song_ids=[int(x) for x in json.loads(row[3])],
                updated_at=str(row[4]),
                song_pairs=self._parse_song_pairs(row[5]),
            )
            for row in rows
        }

    # --- Instant-load sidebar catalog & playlist track order cache ---

    def save_playlist_catalog(self, items: Sequence[tuple[int, ...]]) -> None:
        """Persist `(dirid, tid, title, songnum[, cloud_update_time])` in display order."""
        now = utc_now_iso()
        for item in items:
            for table in ("playlist_last_state", "playlist_tracks_cache"):
                self._conn.execute(
                    f"DELETE FROM {table} WHERE dirid=? AND tid<>?", (item[0], item[1])
                )
        self._conn.execute("DELETE FROM playlist_catalog")
        rows = []
        for idx, item in enumerate(items):
            dirid, tid, title, songnum = item[0], item[1], item[2], item[3]
            cloud_ut = int(item[4]) if len(item) >= 5 else 0
            rows.append((int(dirid), int(tid), str(title), int(songnum), idx, now, cloud_ut))
        self._conn.executemany(
            """
            INSERT INTO playlist_catalog (dirid, tid, title, songnum, sort_order, updated_at, cloud_update_time)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._commit()

    def load_playlist_catalog(self) -> list[PlaylistCatalogItem]:
        rows = self._conn.execute(
            "SELECT dirid, tid, title, songnum, updated_at, cloud_update_time "
            "FROM playlist_catalog ORDER BY sort_order ASC"
        ).fetchall()
        return [
            PlaylistCatalogItem(
                dirid=int(r[0]),
                tid=int(r[1]),
                title=str(r[2]),
                songnum=int(r[3]),
                updated_at=str(r[4]),
                cloud_update_time=int(r[5] or 0),
            )
            for r in rows
        ]

    def save_playlist_tracks_cache(
        self,
        *,
        dirid: int,
        tid: int,
        title: str,
        declared_total: int,
        tracks: Sequence[dict[str, object]],
        cloud_update_time: int = 0,
    ) -> None:
        if declared_total != len(tracks):
            raise PlaylistSafetyError("歌单曲目不完整，未缓存。")
        self.check_playlist(dirid, tid)
        now = utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO playlist_tracks_cache (
                dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dirid) DO UPDATE SET
                tid = excluded.tid,
                title = excluded.title,
                declared_total = excluded.declared_total,
                tracks_json = excluded.tracks_json,
                updated_at = excluded.updated_at,
                cloud_update_time = excluded.cloud_update_time
            """,
            (
                int(dirid),
                int(tid),
                str(title),
                int(declared_total),
                json.dumps(list(tracks), ensure_ascii=False),
                now,
                int(cloud_update_time),
            ),
        )
        self._commit()

    def load_playlist_tracks_cache(self, dirid: int) -> CachedPlaylistTracks | None:
        row = self._conn.execute(
            "SELECT dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time "
            "FROM playlist_tracks_cache WHERE dirid = ?",
            (int(dirid),),
        ).fetchone()
        if row is None:
            return None
        return CachedPlaylistTracks(
            dirid=int(row[0]),
            tid=int(row[1]),
            title=str(row[2]),
            declared_total=int(row[3]),
            tracks=list(json.loads(row[4])),
            updated_at=str(row[5]),
            cloud_update_time=int(row[6] or 0),
        )

    def load_all_playlist_tracks_cache(self) -> dict[int, CachedPlaylistTracks]:
        rows = self._conn.execute(
            "SELECT dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time "
            "FROM playlist_tracks_cache"
        ).fetchall()
        return {
            int(row[0]): CachedPlaylistTracks(
                dirid=int(row[0]),
                tid=int(row[1]),
                title=str(row[2]),
                declared_total=int(row[3]),
                tracks=list(json.loads(row[4])),
                updated_at=str(row[5]),
                cloud_update_time=int(row[6] or 0),
            )
            for row in rows
        }

    def update_playlist_catalog_entry(
        self,
        *,
        dirid: int,
        cloud_update_time: int,
        songnum: int | None = None,
    ) -> None:
        """Update cached catalog timestamp (and optional songnum) after a cloud write-back."""
        now = utc_now_iso()
        if songnum is not None:
            self._conn.execute(
                """
                UPDATE playlist_catalog
                SET cloud_update_time = ?, songnum = ?, updated_at = ?
                WHERE dirid = ?
                """,
                (int(cloud_update_time), int(songnum), now, int(dirid)),
            )
        else:
            self._conn.execute(
                """
                UPDATE playlist_catalog
                SET cloud_update_time = ?, updated_at = ?
                WHERE dirid = ?
                """,
                (int(cloud_update_time), now, int(dirid)),
            )
        self._commit()

    def invalidate_playlist_tracks_cache(self, dirid: int) -> None:
        self._conn.execute("DELETE FROM playlist_tracks_cache WHERE dirid = ?", (int(dirid),))
        self._commit()
