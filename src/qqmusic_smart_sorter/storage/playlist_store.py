"""Active-account playlist catalog, track order cache, and sync baseline storage."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime

from ..domain import PlaylistSafetyError
from .schema import CachedPlaylistTracks, PlaylistCatalogItem, PlaylistStateRecord, utc_now_iso

logger = logging.getLogger(__name__)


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
        now = datetime.now(UTC).isoformat(timespec="microseconds")
        # Types are bound to this exact row (timestamp + IDs): an older build that rewrites only
        # the 5 legacy columns leaves them stale, and they are then ignored on read.
        pairs_json = (
            json.dumps({"at": now, "pairs": [[int(a), int(b)] for a, b in song_pairs]})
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
        self._bump_revision(dirid)
        self._commit()

    # --- Per-playlist local revision (detects stale cloud responses racing newer local writes) ---

    def _bump_revision(self, dirid: int) -> None:
        self._conn.execute(
            "INSERT INTO playlist_revision (dirid, rev) VALUES (?, 1) "
            "ON CONFLICT(dirid) DO UPDATE SET rev = rev + 1",
            (int(dirid),),
        )

    def playlist_revisions(self) -> dict[int, int]:
        return dict(self._conn.execute("SELECT dirid, rev FROM playlist_revision"))

    def check_revision(self, dirid: int, expected: int) -> None:
        if self.playlist_revision(dirid) != expected:
            raise PlaylistSafetyError("歌单在读取期间已变化，请重新加载。")

    def check_catalog(self, expected: dict[int, int]) -> None:
        if self.playlist_revisions() != expected:
            raise PlaylistSafetyError("歌单目录已变化，请刷新。")

    def playlist_revision(self, dirid: int) -> int:
        row = self._conn.execute(
            "SELECT rev FROM playlist_revision WHERE dirid = ?", (int(dirid),)
        ).fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _parse_song_pairs(
        raw: str | None, song_ids: list[int], updated_at: str
    ) -> list[tuple[int, int]] | None:
        """Return the type sequence only if it still describes exactly this baseline row."""
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, dict):
            if parsed.get("at") != updated_at:
                return None
            parsed = parsed.get("pairs")
        if not isinstance(parsed, list):
            return None
        try:
            pairs = [(int(p[0]), int(p[1])) for p in parsed]
        except (TypeError, ValueError, IndexError, KeyError):
            return None
        if [sid for sid, _ in pairs] != list(song_ids):
            return None
        return pairs

    def get_playlist_state(self, dirid: int) -> PlaylistStateRecord | None:
        row = self._conn.execute(
            "SELECT dirid, tid, title, song_ids_json, updated_at, song_pairs_json "
            "FROM playlist_last_state WHERE dirid = ?",
            (dirid,),
        ).fetchone()
        if row is None:
            return None
        try:
            raw_ids = json.loads(row[3])
            if not isinstance(raw_ids, list):
                return None
            song_ids = [int(x) for x in raw_ids]
        except (TypeError, ValueError):
            logger.warning("Skipping corrupt playlist_last_state row dirid=%s.", dirid)
            return None
        return PlaylistStateRecord(
            dirid=int(row[0]),
            tid=int(row[1]),
            title=str(row[2]),
            song_ids=song_ids,
            updated_at=str(row[4]),
            song_pairs=self._parse_song_pairs(row[5], song_ids, str(row[4])),
        )

    def list_playlist_states(self) -> dict[int, PlaylistStateRecord]:
        rows = self._conn.execute(
            "SELECT dirid, tid, title, song_ids_json, updated_at, song_pairs_json FROM playlist_last_state"
        ).fetchall()
        out: dict[int, PlaylistStateRecord] = {}
        for row in rows:
            try:
                raw_ids = json.loads(row[3])
                if not isinstance(raw_ids, list):
                    continue
                song_ids = [int(x) for x in raw_ids]
            except (TypeError, ValueError):
                logger.warning("Skipping corrupt playlist_last_state row dirid=%s.", row[0])
                continue
            out[int(row[0])] = PlaylistStateRecord(
                dirid=int(row[0]),
                tid=int(row[1]),
                title=str(row[2]),
                song_ids=song_ids,
                updated_at=str(row[4]),
                song_pairs=self._parse_song_pairs(row[5], song_ids, str(row[4])),
            )
        return out

    # --- Instant-load sidebar catalog & playlist track order cache ---

    def check_source_order(self, dirid, tid, pairs):
        self.check_playlist(dirid, tid)
        cached = self.load_playlist_tracks_cache(dirid)
        if (not cached or cached.tid != tid or self.tracks_stale(dirid)
                or [(r["song_id"], r.get("song_type", 0)) for r in cached.tracks] != pairs):
            raise PlaylistSafetyError("歌单源顺序已变化，请重新加载。")

    def _stale_key(self, dirid):
        return f"stale:{self.get_active_account_id() or 0}:{dirid}"

    def mark_tracks_stale(self, dirid):
        self._conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?, '1')", (self._stale_key(dirid),))
        self._bump_revision(dirid)
        self._commit()

    def tracks_stale(self, dirid):
        return bool(self._conn.execute(
            "SELECT 1 FROM app_meta WHERE key=?", (self._stale_key(dirid),)
        ).fetchone())

    def save_playlist_catalog(self, items: Sequence[tuple[int, ...]]) -> None:
        """Persist `(dirid, tid, title, songnum[, cloud_update_time])` in display order."""
        now = utc_now_iso()
        previous = {p.dirid: (p.tid, p.title, p.songnum, p.cloud_update_time)
                    for p in self.load_playlist_catalog()}
        incoming = {p[0]: (p[1], p[2], p[3], p[4] if len(p) > 4 else 0) for p in items}
        owner = self.get_active_account_id() or 0
        known = previous.keys() | {
            row[0] for row in self._conn.execute(
                "SELECT dirid FROM playlist_tracks_cache UNION SELECT dirid FROM playlist_last_state"
            )
        }
        # An empty response can be temporary. Retain history but require a new
        # catalog observation before issuing previews or accepting cached data.
        for dirid in known - incoming.keys():
            self._conn.execute(
                "INSERT OR IGNORE INTO app_meta VALUES (?, '1')", (f"missing:{owner}:{dirid}",)
            )
            self._conn.execute(
                "UPDATE playlist_tracks_cache SET cloud_update_time=0 WHERE dirid=?", (dirid,)
            )
        self._conn.executemany(
            "DELETE FROM app_meta WHERE key=?", [(f"missing:{owner}:{d}",) for d in incoming]
        )
        for dirid in previous.keys() | incoming.keys():
            if previous.get(dirid) != incoming.get(dirid):
                self._bump_revision(dirid)
        for dirid, tid, count, stamp in self._conn.execute(
            "SELECT dirid, tid, declared_total, cloud_update_time FROM playlist_tracks_cache"
        ).fetchall():
            info = incoming.get(dirid)
            if not info or info[0] != tid or info[2] != count or (info[3] and info[3] != stamp):
                self._conn.execute("INSERT OR REPLACE INTO app_meta VALUES (?, '1')", (self._stale_key(dirid),))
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
        self._conn.execute("DELETE FROM app_meta WHERE key=?", (self._stale_key(dirid),))
        self._bump_revision(dirid)
        self._commit()

    def load_playlist_tracks_cache(self, dirid: int) -> CachedPlaylistTracks | None:
        row = self._conn.execute(
            "SELECT dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time "
            "FROM playlist_tracks_cache WHERE dirid = ?",
            (int(dirid),),
        ).fetchone()
        if row is None:
            return None
        try:
            parsed_tracks = json.loads(row[4])
            if not isinstance(parsed_tracks, list):
                return None
        except (TypeError, ValueError):
            logger.warning("Skipping corrupt playlist_tracks_cache row dirid=%s.", dirid)
            return None
        return CachedPlaylistTracks(
            dirid=int(row[0]),
            tid=int(row[1]),
            title=str(row[2]),
            declared_total=int(row[3]),
            tracks=list(parsed_tracks),
            updated_at=str(row[5]),
            cloud_update_time=int(row[6] or 0),
        )

    def load_all_playlist_tracks_cache(self) -> dict[int, CachedPlaylistTracks]:
        rows = self._conn.execute(
            "SELECT dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time "
            "FROM playlist_tracks_cache"
        ).fetchall()
        out: dict[int, CachedPlaylistTracks] = {}
        for row in rows:
            try:
                parsed_tracks = json.loads(row[4])
                if not isinstance(parsed_tracks, list):
                    continue
            except (TypeError, ValueError):
                logger.warning("Skipping corrupt playlist_tracks_cache row dirid=%s.", row[0])
                continue
            out[int(row[0])] = CachedPlaylistTracks(
                dirid=int(row[0]),
                tid=int(row[1]),
                title=str(row[2]),
                declared_total=int(row[3]),
                tracks=list(parsed_tracks),
                updated_at=str(row[5]),
                cloud_update_time=int(row[6] or 0),
            )
        return out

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
        self._bump_revision(dirid)
        self._commit()

    def invalidate_playlist_tracks_cache(self, dirid: int) -> None:
        self._conn.execute("DELETE FROM playlist_tracks_cache WHERE dirid = ?", (int(dirid),))
        self._bump_revision(dirid)
        self._commit()
