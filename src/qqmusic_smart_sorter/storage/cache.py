"""SQLite local cache for song native features, AI music profiles, and playlist history.

Each song is fetched from QQ Music and analyzed by the AI provider ONCE globally,
then shared across all playlists and future re-sorts.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ..providers.base import SongMusicProfile, SongNativeFeatures
from ..qqmusic.client import PlaylistSafetyError, detect_song_version


@dataclass(frozen=True)
class PlaylistStateRecord:
    """Last-known cloud state of a playlist (used for diffing & incremental insert)."""

    dirid: int
    tid: int
    title: str
    song_ids: list[int]
    updated_at: str
    song_pairs: list[tuple[int, int]] | None = None


@dataclass(frozen=True)
class PlaylistCatalogItem:
    """Cached sidebar metadata for a user's created playlist."""

    dirid: int
    tid: int
    title: str
    songnum: int
    updated_at: str
    cloud_update_time: int = 0


@dataclass(frozen=True)
class CachedPlaylistTracks:
    """Cached track order snapshot for instant (<30 ms) local playlist reopening."""

    dirid: int
    tid: int
    title: str
    declared_total: int
    tracks: list[dict[str, object]]
    updated_at: str
    cloud_update_time: int = 0


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class SongCacheDB:
    """Lightweight SQLite store (zero external dependencies) for global song caching."""

    def __init__(self, db_path: Path) -> None:
        self._atomic = False
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        try:
            self._backup_before_upgrade()
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._init_schema()
        except BaseException:
            self._conn.close()
            raise

    def _backup_before_upgrade(self) -> None:
        """Include committed WAL pages. An interrupted backup never replaces the live DB."""
        names = {r[0] for r in self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('songs_native','playlist_catalog','playlist_tracks_cache','playlist_last_state','playlist_operations')"
        )}
        if not names or "playlist_operations" in names:
            return
        dest = self.db_path.with_name(f"{self.db_path.name}.before-operations-{uuid4().hex}.bak")
        temp = dest.with_suffix(".tmp")
        try:
            with closing(sqlite3.connect(temp)) as copy:
                self._conn.backup(copy)
                if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise RuntimeError("旧库备份校验失败，升级已停止。")
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS songs_native (
                song_id INTEGER PRIMARY KEY,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS songs_profile (
                song_id INTEGER NOT NULL,
                provider_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (song_id, provider_key)
            );

            CREATE TABLE IF NOT EXISTS playlist_last_state (
                dirid INTEGER PRIMARY KEY,
                tid INTEGER NOT NULL,
                title TEXT NOT NULL,
                song_ids_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                song_pairs_json TEXT
            );

            CREATE TABLE IF NOT EXISTS playlist_catalog (
                dirid INTEGER PRIMARY KEY,
                tid INTEGER NOT NULL,
                title TEXT NOT NULL,
                songnum INTEGER NOT NULL,
                sort_order INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                cloud_update_time INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS playlist_tracks_cache (
                dirid INTEGER PRIMARY KEY,
                tid INTEGER NOT NULL,
                title TEXT NOT NULL,
                declared_total INTEGER NOT NULL,
                tracks_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                cloud_update_time INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS playlist_operations (
                operation TEXT PRIMARY KEY, owner INTEGER NOT NULL, generation INTEGER NOT NULL,
                dirid INTEGER NOT NULL, tid INTEGER NOT NULL, status TEXT NOT NULL,
                plan TEXT NOT NULL, snapshot TEXT, result TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS one_unresolved_write
                ON playlist_operations(owner, dirid) WHERE status IN ('pending', 'local');

            CREATE TABLE IF NOT EXISTS account_playlist_archive (
                account_id INTEGER PRIMARY KEY,
                catalog_json TEXT NOT NULL,
                tracks_cache_json TEXT NOT NULL,
                last_state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        # Safe in-place migration for existing local databases created before cloud_update_time / song_pairs_json
        for table in ("playlist_catalog", "playlist_tracks_cache"):
            cols = {
                row[1]
                for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "cloud_update_time" not in cols:
                self._conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN cloud_update_time INTEGER NOT NULL DEFAULT 0"
                )
        state_cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(playlist_last_state)").fetchall()
        }
        if "song_pairs_json" not in state_cols:
            self._conn.execute("ALTER TABLE playlist_last_state ADD COLUMN song_pairs_json TEXT")
        self._commit()

    def _commit(self):
        if not self._atomic:
            self._conn.commit()

    @contextmanager
    def atomic(self, session: tuple[int, int] | None = None):
        """Only short SQLite transactions. Never await network I/O in this block."""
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

    def session(self) -> tuple[int, int]:
        row = self._conn.execute(
            "SELECT (SELECT value FROM app_meta WHERE key='active_account_id'),"
            "(SELECT value FROM app_meta WHERE key='session_generation')"
        ).fetchone()
        return int(row[0] or 0), int(row[1] or 0)

    def check_session(self, expected: tuple[int, int] | None):
        if expected is not None and self.session() != expected:
            raise PlaylistSafetyError("账号会话已变化，请重新加载。")

    def renew_session(self):
        self._conn.execute(
            "INSERT INTO app_meta VALUES ('session_generation','1') "
            "ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1"
        )
        self._commit()

    def activate(self, owner: int) -> tuple[int, int]:
        if owner <= 0:
            raise PlaylistSafetyError("无法确认账号归属。")
        with self.atomic():
            self.switch_active_account(owner)
            return self.session()

    def check_playlist(self, dirid: int, tid: int):
        row = self._conn.execute("SELECT tid FROM playlist_catalog WHERE dirid=?", (dirid,)).fetchone()
        if row and row[0] != tid:
            raise PlaylistSafetyError("歌单身份已变化，请刷新目录。")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SongCacheDB:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    # --- Native features ---

    def get_native_map(self, song_ids: Sequence[int]) -> dict[int, SongNativeFeatures]:
        if not song_ids:
            return {}
        unique_ids = list(dict.fromkeys(int(sid) for sid in song_ids))
        placeholders = ",".join("?" for _ in unique_ids)
        rows = self._conn.execute(
            f"SELECT song_id, payload_json FROM songs_native WHERE song_id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        return {int(row[0]): SongNativeFeatures.model_validate_json(row[1]) for row in rows}

    def upsert_native(
        self,
        features: Sequence[SongNativeFeatures],
        *,
        skip_degraded: bool = True,
    ) -> int:
        if not features:
            return 0
        eligible = [f for f in features if not (skip_degraded and f.fetch_degraded)]
        if not eligible:
            return 0
        now = _utc_now_iso()
        rows = [(f.song_id, f.model_dump_json(), now) for f in eligible]
        self._conn.executemany(
            """
            INSERT INTO songs_native (song_id, payload_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(song_id) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            rows,
        )
        self._commit()
        return len(rows)

    # --- AI / Native structured profiles + embeddings ---

    def get_profile_map(
        self,
        song_ids: Sequence[int],
        provider_key: str,
    ) -> dict[int, SongMusicProfile]:
        if not song_ids:
            return {}
        unique_ids = list(dict.fromkeys(int(sid) for sid in song_ids))
        placeholders = ",".join("?" for _ in unique_ids)
        rows = self._conn.execute(
            f"SELECT song_id, payload_json FROM songs_profile "
            f"WHERE provider_key = ? AND song_id IN ({placeholders})",
            [provider_key, *unique_ids],
        ).fetchall()
        return {int(row[0]): SongMusicProfile.model_validate_json(row[1]) for row in rows}

    def upsert_profiles(
        self,
        profiles: Sequence[SongMusicProfile],
        provider_key: str,
    ) -> None:
        if not profiles:
            return
        now = _utc_now_iso()
        rows = [(p.song_id, provider_key, p.model_dump_json(), now) for p in profiles]
        self._conn.executemany(
            """
            INSERT INTO songs_profile (song_id, provider_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(song_id, provider_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            rows,
        )
        self._commit()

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
        now = _utc_now_iso()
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
        return [(int(pair[0]), int(pair[1])) for pair in parsed if isinstance(pair, list) and len(pair) >= 2]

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

    def stats(self) -> dict[str, int]:
        native_cnt = int(self._conn.execute("SELECT COUNT(*) FROM songs_native").fetchone()[0])
        profile_cnt = int(self._conn.execute("SELECT COUNT(*) FROM songs_profile").fetchone()[0])
        playlist_cnt = int(
            self._conn.execute("SELECT COUNT(*) FROM playlist_last_state").fetchone()[0]
        )
        return {
            "native_songs": native_cnt,
            "ai_profiles": profile_cnt,
            "tracked_playlists": playlist_cnt,
        }

    def db_size_bytes(self) -> int:
        return self.db_path.stat().st_size if self.db_path.exists() else 0

    def get_active_account_song_ids(self) -> set[int]:
        """Collect distinct `song_id` values belonging to the active account's cached/tracked playlists."""
        ids: set[int] = set()
        for (tracks_json,) in self._conn.execute(
            "SELECT tracks_json FROM playlist_tracks_cache"
        ).fetchall():
            try:
                for item in json.loads(tracks_json):
                    sid = item.get("song_id") if isinstance(item, dict) else None
                    if sid is not None:
                        ids.add(int(sid))
            except Exception:
                continue
        for (song_ids_json,) in self._conn.execute(
            "SELECT song_ids_json FROM playlist_last_state"
        ).fetchall():
            try:
                for sid in json.loads(song_ids_json):
                    ids.add(int(sid))
            except Exception:
                continue
        return ids

    def list_cached_songs(
        self,
        *,
        search: str = "",
        version_filter: str = "",
        limit: int = 300,
        song_ids_filter: set[int] | None = None,
    ) -> list[dict[str, object]]:
        """List all cached songs joined with their AI/Native music profiles (newest first)."""
        native_rows = self._conn.execute(
            "SELECT song_id, payload_json, updated_at FROM songs_native ORDER BY updated_at DESC"
        ).fetchall()
        profile_rows = self._conn.execute(
            "SELECT song_id, provider_key, payload_json, updated_at FROM songs_profile ORDER BY updated_at DESC"
        ).fetchall()

        profiles_by_song: dict[int, list[dict[str, object]]] = {}
        for sid, pkey, pjson, pupdated in profile_rows:
            prof = SongMusicProfile.model_validate_json(pjson)
            profiles_by_song.setdefault(int(sid), []).append(
                {
                    "provider_key": str(pkey),
                    "primary_genre": prof.primary_genre,
                    "sub_genre": prof.sub_genre,
                    "instrumentation": prof.instrumentation,
                    "detected_version": prof.detected_version,
                    "energy": prof.energy,
                    "valence": prof.valence,
                    "tempo_feel": prof.tempo_feel,
                    "acousticness": prof.acousticness,
                    "vibe_summary": prof.vibe_summary,
                    "embedding_dim": len(prof.embedding),
                    "updated_at": str(pupdated),
                }
            )

        needle = search.strip().lower()
        ver_need = version_filter.strip().lower()
        items: list[dict[str, object]] = []

        for sid, njson, nupdated in native_rows:
            if song_ids_filter is not None and int(sid) not in song_ids_filter:
                continue
            feat = SongNativeFeatures.model_validate_json(njson)
            song_profiles = profiles_by_song.get(int(sid), [])
            primary_prof = song_profiles[0] if song_profiles else None
            ai_ver = str(primary_prof.get("detected_version", "")) if primary_prof else ""
            ver_code, ver_label = detect_song_version(
                feat.title,
                subtitle=feat.subtitle,
                album=feat.album,
                singers=feat.singers,
                is_original=feat.is_original,
                ai_detected_version=ai_ver,
            )
            if ver_need:
                if ver_need == "live":
                    if not ver_code.startswith("live"):
                        continue
                elif ver_code != ver_need:
                    continue

            if needle:
                haystack = " ".join(
                    [
                        str(feat.song_id),
                        feat.title,
                        feat.subtitle,
                        " ".join(feat.singers),
                        feat.album,
                        feat.genre,
                        ver_label,
                        str(primary_prof.get("primary_genre", "")) if primary_prof else "",
                        str(primary_prof.get("sub_genre", "")) if primary_prof else "",
                        str(primary_prof.get("vibe_summary", "")) if primary_prof else "",
                    ]
                ).lower()
                if needle not in haystack:
                    continue

            items.append(
                {
                    "song_id": feat.song_id,
                    "title": feat.title,
                    "subtitle": feat.subtitle,
                    "singers": feat.singers,
                    "album": feat.album,
                    "cover_url": feat.cover_url,
                    "version_type": ver_code,
                    "version_label": ver_label,
                    "bpm": feat.bpm,
                    "genre": feat.genre,
                    "language": feat.language,
                    "pub_time": feat.pub_time,
                    "native_updated_at": str(nupdated),
                    "profile": primary_prof,
                    "provider_keys": [str(p["provider_key"]) for p in song_profiles],
                }
            )
            if len(items) >= limit:
                break

        return items

    def list_natives_missing_version(self, provider_key: str) -> list[SongNativeFeatures]:
        """Return native features for songs whose cached AI profile under `provider_key` lacks `detected_version`."""
        if provider_key.startswith("native_only"):
            return []
        rows = self._conn.execute(
            """
            SELECT p.song_id, p.payload_json, n.payload_json
            FROM songs_profile AS p
            INNER JOIN songs_native AS n ON n.song_id = p.song_id
            WHERE p.provider_key = ?
            ORDER BY p.updated_at ASC
            """,
            (provider_key,),
        ).fetchall()
        missing: list[SongNativeFeatures] = []
        for _sid, pjson, njson in rows:
            prof = SongMusicProfile.model_validate_json(pjson)
            if prof.needs_version_backfill:
                missing.append(SongNativeFeatures.model_validate_json(njson))
        return missing

    def count_profiles_missing_version(self, provider_key: str | None = None) -> int:
        """Count cached AI profiles missing `detected_version` (all AI providers if `provider_key` is None)."""
        if provider_key is not None:
            if provider_key.startswith("native_only"):
                return 0
            rows = self._conn.execute(
                "SELECT payload_json FROM songs_profile WHERE provider_key = ?",
                (provider_key,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT payload_json FROM songs_profile WHERE provider_key NOT LIKE 'native_only%'"
            ).fetchall()
        count = 0
        for (pjson,) in rows:
            prof = SongMusicProfile.model_validate_json(pjson)
            if prof.needs_version_backfill:
                count += 1
        return count

    def list_profiles_missing_embedding(
        self, provider_key: str
    ) -> list[tuple[SongMusicProfile, SongNativeFeatures | None, str]]:
        """Return `(profile, native, updated_at)` for cached AI profiles lacking semantic embeddings."""
        if provider_key.startswith("native_only"):
            return []
        rows = self._conn.execute(
            """
            SELECT p.payload_json, n.payload_json, p.updated_at
            FROM songs_profile AS p
            LEFT JOIN songs_native AS n ON n.song_id = p.song_id
            WHERE p.provider_key = ?
            ORDER BY p.updated_at ASC
            """,
            (provider_key,),
        ).fetchall()
        missing: list[tuple[SongMusicProfile, SongNativeFeatures | None, str]] = []
        for pjson, njson, updated_at in rows:
            prof = SongMusicProfile.model_validate_json(pjson)
            if not prof.embedding:
                native = SongNativeFeatures.model_validate_json(njson) if njson else None
                missing.append((prof, native, str(updated_at)))
        return missing

    def patch_missing_embedding_if_unchanged(
        self,
        song_id: int,
        provider_key: str,
        *,
        expected_updated_at: str,
        embedding: Sequence[float],
        embedding_model: str,
    ) -> bool:
        """Conditionally UPDATE a still-existing, unmodified, embedding-less profile row (NEVER INSERT).

        Protects against concurrent cache deletes or profile updates arriving while an async
        embedding API request is in flight.
        """
        if not embedding:
            return False
        row = self._conn.execute(
            """
            SELECT payload_json
            FROM songs_profile
            WHERE song_id = ? AND provider_key = ? AND updated_at = ?
            """,
            (int(song_id), provider_key, expected_updated_at),
        ).fetchone()
        if row is None:
            return False
        current_prof = SongMusicProfile.model_validate_json(row[0])
        if current_prof.embedding:
            return False

        patched = current_prof.model_copy(
            update={
                "embedding": list(embedding),
                "embedding_model": embedding_model,
            }
        )
        now = _utc_now_iso()
        if now == expected_updated_at:
            now = f"{now}.1"
        cur = self._conn.execute(
            """
            UPDATE songs_profile
            SET payload_json = ?, updated_at = ?
            WHERE song_id = ? AND provider_key = ? AND updated_at = ?
            """,
            (patched.model_dump_json(), now, int(song_id), provider_key, expected_updated_at),
        )
        self._commit()
        return cur.rowcount == 1

    def count_profiles_missing_embedding(self, provider_key: str | None = None) -> int:
        """Count cached AI profiles missing semantic embedding vectors."""
        if provider_key is not None:
            if provider_key.startswith("native_only"):
                return 0
            rows = self._conn.execute(
                "SELECT payload_json FROM songs_profile WHERE provider_key = ?",
                (provider_key,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT payload_json FROM songs_profile WHERE provider_key NOT LIKE 'native_only%'"
            ).fetchall()
        count = 0
        for (pjson,) in rows:
            prof = SongMusicProfile.model_validate_json(pjson)
            if not prof.embedding:
                count += 1
        return count

    def delete_song_cache(self, song_id: int) -> bool:
        """Delete both native signals and AI profiles for one song so it can be re-analyzed."""
        cur1 = self._conn.execute("DELETE FROM songs_native WHERE song_id = ?", (song_id,))
        cur2 = self._conn.execute("DELETE FROM songs_profile WHERE song_id = ?", (song_id,))
        self._commit()
        return (cur1.rowcount + cur2.rowcount) > 0

    # --- Instant-load sidebar catalog & playlist track order cache ---

    def save_playlist_catalog(self, items: Sequence[tuple[int, ...]]) -> None:
        """Persist `(dirid, tid, title, songnum[, cloud_update_time])` in display order."""
        now = _utc_now_iso()
        for item in items:
            for table in ("playlist_last_state", "playlist_tracks_cache"):
                self._conn.execute(f"DELETE FROM {table} WHERE dirid=? AND tid<>?", (item[0],item[1]))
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
        now = _utc_now_iso()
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
        now = _utc_now_iso()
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

    # --- Multi-account playlist isolation (lossless archive & restore per musicid) ---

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

    def switch_active_account(self, new_account_id: int, *, previous_account_id: int | None = None) -> bool:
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
        new_id = int(new_account_id)
        if new_id <= 0:
            return False

        current_id = self.get_active_account_id()
        if current_id is None:
            # Never attribute unowned legacy playlists to whoever logs in first.
            if not any(self._conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                       for table in ("playlist_catalog", "playlist_tracks_cache", "playlist_last_state")):
                self.set_active_account_id(new_id)
                self.renew_session()
                return False
            current_id = 0

        if current_id == new_id:
            return False

        now = _utc_now_iso()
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

        self._conn.execute(
            """
            INSERT INTO account_playlist_archive (
                account_id, catalog_json, tracks_cache_json, last_state_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                catalog_json = excluded.catalog_json,
                tracks_cache_json = excluded.tracks_cache_json,
                last_state_json = excluded.last_state_json,
                updated_at = excluded.updated_at
            """,
            (
                current_id,
                json.dumps([list(r) for r in catalog_rows], ensure_ascii=False),
                json.dumps([list(r) for r in tracks_rows], ensure_ascii=False),
                json.dumps([list(r) for r in state_rows], ensure_ascii=False),
                now,
            ),
        )

        # 2) Clear active per-account tables
        self._conn.execute("DELETE FROM playlist_catalog")
        self._conn.execute("DELETE FROM playlist_tracks_cache")
        self._conn.execute("DELETE FROM playlist_last_state")

        # 3) Restore incoming account's archived playlist tables if previously seen
        archived = self._conn.execute(
            "SELECT catalog_json, tracks_cache_json, last_state_json "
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
                normalized_state = [
                    (tuple(r) if len(r) >= 6 else (*tuple(r), None))
                    for r in restored_state
                ]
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
