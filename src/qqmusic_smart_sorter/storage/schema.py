"""SQLite schema, pre-upgrade WAL backup, migrations, and storage record DTOs."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

SCHEMA_VERSION = 3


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
    if not names or "playlist_operations" in names:
        return
    dest = db_path.with_name(f"{db_path.name}.before-operations-{uuid4().hex}.bak")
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
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
