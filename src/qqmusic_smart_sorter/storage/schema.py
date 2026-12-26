"""SQLite schema, pre-upgrade WAL backup, migrations, and storage record DTOs."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

SCHEMA_VERSION = 6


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
            updated_at TEXT NOT NULL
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
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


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
