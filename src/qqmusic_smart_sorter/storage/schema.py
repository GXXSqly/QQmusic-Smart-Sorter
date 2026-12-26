"""SQLite schema, pre-upgrade WAL backup, migrations, and storage record DTOs."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from array import array
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ..domain import detect_song_version

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 7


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


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def pack_embedding_blob(vec: list[float] | tuple[float, ...]) -> bytes | None:
    """Pack a sequence of finite floats into lossless little-endian float64 bytes."""
    if not vec:
        return None
    buf = array("d")
    for val in vec:
        fv = float(val)
        if not math.isfinite(fv):
            return None
        buf.append(fv)
    if buf.itemsize != 8:  # pragma: no cover - standard IEEE-754 float64
        return None
    return buf.tobytes()


def unpack_embedding_blob(blob: bytes | memoryview | None) -> list[float]:
    """Unpack float64 bytes back into a Python list[float] (empty on malformed length)."""
    if not blob:
        return []
    raw = bytes(blob)
    if len(raw) % 8 != 0:
        return []
    buf = array("d")
    buf.frombytes(raw)
    return buf.tolist()


def build_native_search_fields(
    song_id: int,
    *,
    title: str,
    subtitle: str,
    singers: list[str],
    album: str,
    genre: str,
    is_original: int | None,
) -> tuple[str, str]:
    """Compute `(version_type, lowercase_search_text)` for fast SQLite pushdown."""
    ver_code, ver_label = detect_song_version(
        title,
        subtitle=subtitle,
        album=album,
        singers=singers,
        is_original=is_original,
    )
    search_text = " ".join(
        [
            str(song_id),
            title,
            subtitle,
            " ".join(singers),
            album,
            genre,
            ver_label,
        ]
    ).lower()
    return ver_code, search_text


def backup_before_upgrade(conn: sqlite3.Connection, db_path: Path) -> None:
    """Include committed WAL pages. An interrupted backup never replaces the live DB."""
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('songs_native','playlist_catalog','playlist_tracks_cache','playlist_last_state','playlist_operations')"
        )
    }
    if not names:
        return
    source = int(conn.execute("PRAGMA user_version").fetchone()[0])
    dest = db_path.with_name(f"{db_path.name}.before-operations-v{source}-{uuid4().hex}.bak")
    temp = dest.with_suffix(".tmp")
    try:
        with closing(sqlite3.connect(temp)) as copy:
            conn.backup(copy)
            if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("旧库备份校验失败，升级已停止。")
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)


def init_schema(conn: sqlite3.Connection) -> None:
    """Initialize core SQLite tables and run safe in-place additive migrations."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS songs_native (
            song_id INTEGER PRIMARY KEY,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            song_type INTEGER,
            version_type TEXT,
            search_text TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_songs_native_updated_at
            ON songs_native(updated_at DESC);

        CREATE TABLE IF NOT EXISTS native_generation (
            song_id INTEGER PRIMARY KEY, generation TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS native_insert AFTER INSERT ON songs_native BEGIN
            INSERT INTO native_generation VALUES(NEW.song_id, hex(randomblob(16)))
            ON CONFLICT(song_id) DO UPDATE SET generation=excluded.generation;
        END;
        CREATE TRIGGER IF NOT EXISTS native_update AFTER UPDATE ON songs_native
        WHEN NEW.payload_json != OLD.payload_json BEGIN
            INSERT INTO native_generation VALUES(NEW.song_id, hex(randomblob(16)))
            ON CONFLICT(song_id) DO UPDATE SET generation=excluded.generation;
        END;
        CREATE TRIGGER IF NOT EXISTS native_delete AFTER DELETE ON songs_native BEGIN
            DELETE FROM native_generation WHERE song_id=OLD.song_id;
        END;

        CREATE TABLE IF NOT EXISTS songs_profile (
            song_id INTEGER NOT NULL,
            provider_key TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            embedding_blob BLOB,
            embedding_dim INTEGER NOT NULL DEFAULT -1,
            detected_version TEXT,
            provider_tag TEXT,
            search_text TEXT,
            PRIMARY KEY (song_id, provider_key)
        );
        CREATE INDEX IF NOT EXISTS idx_songs_profile_provider
            ON songs_profile(provider_key);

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

        CREATE TABLE IF NOT EXISTS playlist_revision (
            dirid INTEGER PRIMARY KEY,
            rev INTEGER NOT NULL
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
        CREATE UNIQUE INDEX IF NOT EXISTS unresolved_by_playlist
            ON playlist_operations(owner, dirid, tid) WHERE status IN ('pending', 'local');

        DROP INDEX IF EXISTS one_unresolved_write;

        CREATE TABLE IF NOT EXISTS account_playlist_archive (
            account_id INTEGER PRIMARY KEY,
            catalog_json TEXT NOT NULL,
            tracks_cache_json TEXT NOT NULL,
            last_state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_state_pairs_json TEXT
        );
        """
    )
    # Safe in-place migration for existing local databases created before cloud_update_time / song_pairs_json
    for table in ("playlist_catalog", "playlist_tracks_cache"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "cloud_update_time" not in cols:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN cloud_update_time INTEGER NOT NULL DEFAULT 0"
            )
    state_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(playlist_last_state)").fetchall()
    }
    if "song_pairs_json" not in state_cols:
        conn.execute("ALTER TABLE playlist_last_state ADD COLUMN song_pairs_json TEXT")
    # A legacy five-column UPSERT never updates the type metadata. Invalidate it
    # even if the IDs and the legacy second-resolution timestamp are unchanged.
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS clear_legacy_pairs
        AFTER UPDATE OF song_ids_json, tid, updated_at ON playlist_last_state
        WHEN NEW.song_pairs_json IS NOT NULL AND NEW.song_pairs_json = OLD.song_pairs_json
        BEGIN
            UPDATE playlist_last_state SET song_pairs_json = NULL WHERE dirid = NEW.dirid;
        END
    """)
    archive_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(account_playlist_archive)").fetchall()
    }
    if "last_state_pairs_json" not in archive_cols:
        conn.execute("ALTER TABLE account_playlist_archive ADD COLUMN last_state_pairs_json TEXT")
    _split_wide_archive_rows(conn)

    # v7 additive columns: float32 BLOB embeddings + lightweight search/version metadata
    native_cols = {row[1] for row in conn.execute("PRAGMA table_info(songs_native)").fetchall()}
    if "song_type" not in native_cols:
        conn.execute("ALTER TABLE songs_native ADD COLUMN song_type INTEGER")
    if "version_type" not in native_cols:
        conn.execute("ALTER TABLE songs_native ADD COLUMN version_type TEXT")
    if "search_text" not in native_cols:
        conn.execute("ALTER TABLE songs_native ADD COLUMN search_text TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_songs_native_version ON songs_native(version_type)"
    )

    profile_cols = {row[1] for row in conn.execute("PRAGMA table_info(songs_profile)").fetchall()}
    if "embedding_blob" not in profile_cols:
        conn.execute("ALTER TABLE songs_profile ADD COLUMN embedding_blob BLOB")
    if "embedding_dim" not in profile_cols:
        conn.execute("ALTER TABLE songs_profile ADD COLUMN embedding_dim INTEGER NOT NULL DEFAULT -1")
    if "detected_version" not in profile_cols:
        conn.execute("ALTER TABLE songs_profile ADD COLUMN detected_version TEXT")
    if "provider_tag" not in profile_cols:
        conn.execute("ALTER TABLE songs_profile ADD COLUMN provider_tag TEXT")
    if "search_text" not in profile_cols:
        conn.execute("ALTER TABLE songs_profile ADD COLUMN search_text TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_songs_profile_search ON songs_profile(song_id, search_text)"
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_songs_profile_missing_v7
            ON songs_profile(provider_key, song_id)
            WHERE embedding_dim <= 0 OR detected_version IS NULL OR detected_version = ''
        """
    )

    _migrate_v7_rows(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _migrate_v7_rows(conn: sqlite3.Connection) -> None:
    """Backfill v7 metadata columns and compact float32 embedding BLOBs on existing rows."""
    # 1) Migrate songs_native rows missing v7 scalar columns
    native_rows = conn.execute(
        "SELECT song_id, payload_json FROM songs_native "
        "WHERE song_type IS NULL OR version_type IS NULL OR search_text IS NULL"
    ).fetchall()
    if native_rows:
        updates: list[tuple[int, str, str, int]] = []
        for song_id, raw_json in native_rows:
            try:
                data = json.loads(raw_json)
                if not isinstance(data, dict):
                    continue
                singers = [str(s) for s in (data.get("singers") or []) if s]
                raw_orig = data.get("is_original")
                is_orig = int(raw_orig) if raw_orig is not None else None
                ver_code, search_text = build_native_search_fields(
                    int(song_id),
                    title=str(data.get("title") or ""),
                    subtitle=str(data.get("subtitle") or ""),
                    singers=singers,
                    album=str(data.get("album") or ""),
                    genre=str(data.get("genre") or ""),
                    is_original=is_orig,
                )
                song_type = int(data.get("song_type") or 0)
                updates.append((song_type, ver_code, search_text, int(song_id)))
            except (TypeError, ValueError):
                logger.warning("Skipping corrupt songs_native row %s during v7 migration.", song_id)
        if updates:
            conn.executemany(
                "UPDATE songs_native SET song_type=?, version_type=?, search_text=? WHERE song_id=?",
                updates,
            )

    # 2) Migrate songs_profile rows still carrying JSON embeddings or missing search_text
    profile_rows = conn.execute(
        "SELECT song_id, provider_key, payload_json, embedding_blob, embedding_dim "
        "FROM songs_profile WHERE embedding_dim < 0 OR search_text IS NULL"
    ).fetchall()
    if profile_rows:
        p_updates: list[tuple[str, bytes | None, int, str, str, str, int, str]] = []
        for song_id, pkey, raw_json, existing_blob, existing_dim in profile_rows:
            try:
                data = json.loads(raw_json)
                if not isinstance(data, dict):
                    continue
                if existing_dim is not None and int(existing_dim) >= 0:
                    blob = existing_blob
                    dim = int(existing_dim)
                    compact_json = raw_json
                else:
                    emb = data.get("embedding")
                    blob = None
                    dim = 0
                    if isinstance(emb, list) and emb:
                        blob = pack_embedding_blob(emb)
                        dim = len(emb) if blob is not None else 0
                        data["embedding"] = []
                        compact_json = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                    else:
                        compact_json = raw_json
                det_ver = str(data.get("detected_version") or "").strip()
                ptag = str(data.get("provider_tag") or "")
                p_search = " ".join(
                    [
                        str(data.get("primary_genre") or ""),
                        str(data.get("sub_genre") or ""),
                        str(data.get("vibe_summary") or ""),
                        det_ver,
                    ]
                ).lower()
                p_updates.append((compact_json, blob, dim, det_ver, ptag, p_search, int(song_id), str(pkey)))
            except (TypeError, ValueError):
                logger.warning(
                    "Skipping corrupt songs_profile row (%s, %s) during v7 migration.", song_id, pkey
                )
        if p_updates:
            conn.executemany(
                "UPDATE songs_profile SET payload_json=?, embedding_blob=?, embedding_dim=?, "
                "detected_version=?, provider_tag=?, search_text=? WHERE song_id=? AND provider_key=?",
                p_updates,
            )


def split_state_rows(rows) -> tuple[list[list[object]], dict[str, list[object]]]:
    """Keep archived baselines in the 5-column layout every released version can restore.

    Song types go to a side map `{dirid: [updated_at, song_ids_json, song_pairs_json]}` so an
    older build that re-archives the account simply leaves stale side data, which is then
    ignored on restore because it no longer matches the 5-column row.
    """
    narrow: list[list[object]] = []
    pairs: dict[str, list[object]] = {}
    for row in rows:
        values = list(row)
        narrow.append(values[:5])
        if len(values) >= 6 and values[5]:
            pairs[str(values[0])] = [values[4], values[3], values[5]]
    return narrow, pairs


def join_state_rows(rows, pairs_json: str | None) -> list[tuple[object, ...]]:
    """Re-attach song types only when they still describe exactly the same baseline row."""
    try:
        side = json.loads(pairs_json) if pairs_json else {}
    except (TypeError, ValueError):
        side = {}
    joined: list[tuple[object, ...]] = []
    for row in rows:
        values = list(row)
        base = values[:5]
        inline = values[5] if len(values) >= 6 else None
        extra = side.get(str(base[0])) if isinstance(side, dict) else None
        pairs = inline
        if pairs is None and isinstance(extra, list) and len(extra) == 3:
            if extra[0] == base[4] and extra[1] == base[3]:
                pairs = extra[2]
        joined.append((*base, pairs))
    return joined


def _split_wide_archive_rows(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT account_id, last_state_json, last_state_pairs_json FROM account_playlist_archive"
    ).fetchall()
    for account_id, state_json, pairs_json in rows:
        try:
            state = json.loads(state_json)
        except (TypeError, ValueError):
            continue
        if not any(len(r) > 5 for r in state):
            continue
        narrow, pairs = split_state_rows(join_state_rows(state, pairs_json))
        conn.execute(
            "UPDATE account_playlist_archive SET last_state_json=?, last_state_pairs_json=? "
            "WHERE account_id=?",
            (json.dumps(narrow, ensure_ascii=False), json.dumps(pairs, ensure_ascii=False), account_id),
        )
