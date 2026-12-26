"""Global song native feature & AI profile cache, backfill queries, and library browsing."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from ..domain import VERSION_LABELS, detect_song_version
from ..providers.base import SongMusicProfile, SongNativeFeatures
from .schema import (
    build_native_search_fields,
    pack_embedding_blob,
    unpack_embedding_blob,
    utc_now_iso,
)

logger = logging.getLogger(__name__)

_SQLITE_IN_CHUNK = 500
_STREAM_BATCH_SIZE = 128

_SQL_TRIM_WS = "' ' || char(9) || char(10) || char(13) || char(12288)"
_SQL_MISSING_VERSION_PRED = (
    f"(p.detected_version IS NULL OR p.detected_version = '') "
    f"AND json_valid(p.payload_json) "
    f"AND TRIM(COALESCE(json_extract(p.payload_json, '$.detected_version'), ''), {_SQL_TRIM_WS}) = '' "
    "AND COALESCE(json_extract(p.payload_json, '$.provider_tag'), '') NOT LIKE 'native_only%'"
)
_SQL_MISSING_EMBEDDING_PRED = (
    "p.embedding_dim <= 0 AND json_valid(p.payload_json) "
    "AND COALESCE(json_array_length(p.payload_json, '$.embedding'), 0) = 0"
)

_SQL_NATIVE_LIGHT_COLS = """
    n.song_id,
    n.updated_at,
    COALESCE(json_extract(n.payload_json, '$.title'), ''),
    COALESCE(json_extract(n.payload_json, '$.subtitle'), ''),
    COALESCE(json_extract(n.payload_json, '$.singers'), '[]'),
    COALESCE(json_extract(n.payload_json, '$.album'), ''),
    COALESCE(json_extract(n.payload_json, '$.cover_url'), ''),
    json_extract(n.payload_json, '$.is_original'),
    COALESCE(json_extract(n.payload_json, '$.bpm'), 0),
    COALESCE(json_extract(n.payload_json, '$.genre'), ''),
    COALESCE(json_extract(n.payload_json, '$.language'), ''),
    COALESCE(json_extract(n.payload_json, '$.pub_time'), '')
"""

_SQL_PROFILE_SUMMARY_COLS = """
    song_id,
    provider_key,
    updated_at,
    json_extract(
        payload_json,
        '$.primary_genre',
        '$.sub_genre',
        '$.instrumentation',
        '$.detected_version',
        '$.energy',
        '$.valence',
        '$.tempo_feel',
        '$.acousticness',
        '$.vibe_summary'
    ),
    CASE
        WHEN embedding_dim > 0 THEN embedding_dim
        ELSE COALESCE(json_array_length(payload_json, '$.embedding'), 0)
    END
"""

_VERSION_LABEL_LOWER = tuple(lbl.lower() for lbl in VERSION_LABELS.values())


def _safe_float(val: object, default: float = 5.0) -> float:
    if val is None:
        return default
    try:
        fv = float(val)
        return fv if math.isfinite(fv) else default
    except (TypeError, ValueError):
        return default


def _parse_singers_json(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(s) for s in raw]
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(s) for s in parsed]
        except Exception:
            pass
    return []


def _safe_parse_native(song_id: int, raw: object) -> SongNativeFeatures | None:
    if not isinstance(raw, str):
        return None
    try:
        return SongNativeFeatures.model_validate_json(raw)
    except (ValueError, TypeError) as exc:
        logger.warning("Skipping corrupt songs_native row song_id=%s: %s", song_id, type(exc).__name__)
        return None


def _safe_parse_profile(
    song_id: int,
    raw: object,
    *,
    embedding_blob: bytes | memoryview | None = None,
) -> SongMusicProfile | None:
    if not isinstance(raw, str):
        return None
    try:
        prof = SongMusicProfile.model_validate_json(raw)
    except (ValueError, TypeError) as exc:
        logger.warning("Skipping corrupt songs_profile row song_id=%s: %s", song_id, type(exc).__name__)
        return None
    if embedding_blob is not None:
        unpacked = unpack_embedding_blob(embedding_blob)
        if unpacked:
            return prof.model_copy(update={"embedding": unpacked})
    return prof


def _prepare_profile_row(
    profile: SongMusicProfile,
    provider_key: str,
    now: str,
) -> tuple[int, str, str, str, bytes | None, int, str, str, str]:
    blob = pack_embedding_blob(profile.embedding) if profile.embedding else None
    if blob is not None:
        dim = len(profile.embedding)
        compact = profile.model_copy(update={"embedding": []})
        payload_json = compact.model_dump_json()
    else:
        dim = 0
        compact = profile.model_copy(update={"embedding": []}) if profile.embedding else profile
        payload_json = compact.model_dump_json()
    det_ver = (profile.detected_version or "").strip()
    ptag = profile.provider_tag or ""
    search_text = " ".join(
        [profile.primary_genre, profile.sub_genre, profile.vibe_summary, det_ver]
    ).lower()
    return (profile.song_id, provider_key, payload_json, now, blob, dim, det_ver, ptag, search_text)


class _SongStoreMixin:
    """Mixin for `SongCacheDB` owning global song tables (`songs_native`, `songs_profile`) & stats."""

    _conn: sqlite3.Connection
    db_path: Path

    def _commit(self) -> None: ...  # Provided by SongCacheDB

    # --- Native features ---

    def get_native_map(self, song_ids: Sequence[int]) -> dict[int, SongNativeFeatures]:
        if not song_ids:
            return {}
        unique_ids = list(dict.fromkeys(int(sid) for sid in song_ids))
        result: dict[int, SongNativeFeatures] = {}
        for start in range(0, len(unique_ids), _SQLITE_IN_CHUNK):
            chunk = unique_ids[start : start + _SQLITE_IN_CHUNK]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT song_id, payload_json FROM songs_native WHERE song_id IN ({placeholders})",
                chunk,
            ).fetchall()
            for row in rows:
                sid = int(row[0])
                parsed = _safe_parse_native(sid, row[1])
                if parsed is not None:
                    result[sid] = parsed
        return result

    def native_versions(self, song_ids):
        """Read in the same transaction as the corresponding analysis inputs."""
        versions = {}
        ids = list(set(song_ids))
        for i in range(0, len(ids), _SQLITE_IN_CHUNK):
            batch = ids[i : i + _SQLITE_IN_CHUNK]
            marks = ",".join("?" for _ in batch)
            versions.update(
                self._conn.execute(
                    "SELECT song_id, COALESCE(generation,'legacy') FROM songs_native "
                    f"LEFT JOIN native_generation USING(song_id) WHERE song_id IN ({marks})",
                    batch,
                )
            )
        return versions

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
        now = utc_now_iso()
        rows = []
        for f in eligible:
            ver_code, search_text = build_native_search_fields(
                f.song_id,
                title=f.title,
                subtitle=f.subtitle,
                singers=list(f.singers),
                album=f.album,
                genre=f.genre,
                is_original=f.is_original,
            )
            rows.append((f.song_id, f.model_dump_json(), now, int(f.song_type), ver_code, search_text))
        cursor = self._conn.executemany(
            """
            INSERT INTO songs_native (song_id, payload_json, updated_at, song_type, version_type, search_text)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(song_id) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at,
                song_type = excluded.song_type,
                version_type = excluded.version_type,
                search_text = excluded.search_text
            WHERE COALESCE(
                songs_native.song_type,
                CASE WHEN json_valid(songs_native.payload_json)
                     THEN json_extract(songs_native.payload_json, '$.song_type') END,
                0
            ) = excluded.song_type
            """,
            rows,
        )
        self._commit()
        return cursor.rowcount

    # --- AI / Native structured profiles + embeddings ---

    def get_profile_map(
        self,
        song_ids: Sequence[int],
        provider_key: str,
    ) -> dict[int, SongMusicProfile]:
        if not song_ids:
            return {}
        unique_ids = list(dict.fromkeys(int(sid) for sid in song_ids))
        result: dict[int, SongMusicProfile] = {}
        for start in range(0, len(unique_ids), _SQLITE_IN_CHUNK):
            chunk = unique_ids[start : start + _SQLITE_IN_CHUNK]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT song_id, payload_json, embedding_blob FROM songs_profile "
                f"WHERE provider_key = ? AND song_id IN ({placeholders})",
                [provider_key, *chunk],
            ).fetchall()
            for row in rows:
                sid = int(row[0])
                parsed = _safe_parse_profile(sid, row[1], embedding_blob=row[2])
                if parsed is not None:
                    result[sid] = parsed
        return result

    def patch_missing_version(self, song_id: int, provider_key: str, version: str) -> bool:
        """Keep even unknown profile fields and vectors from the latest row."""
        clean_ver = (version or "").strip()
        cursor = self._conn.execute(
            "UPDATE songs_profile "
            "SET payload_json=json_set(payload_json, '$.detected_version', ?), "
            "    detected_version=?, updated_at=? "
            "WHERE song_id=? AND provider_key=? "
            "AND json_valid(payload_json) "
            "AND (detected_version IS NULL OR detected_version='') "
            "AND trim(COALESCE(json_extract(payload_json, '$.detected_version'), ''))=''",
            (clean_ver, clean_ver, utc_now_iso(), song_id, provider_key),
        )
        self._commit()
        return cursor.rowcount == 1

    def upsert_profiles(
        self,
        profiles: Sequence[SongMusicProfile],
        provider_key: str,
    ) -> None:
        if not profiles:
            return
        now = utc_now_iso()
        rows = [_prepare_profile_row(p, provider_key, now) for p in profiles]
        self._conn.executemany(
            """
            INSERT INTO songs_profile (
                song_id, provider_key, payload_json, updated_at,
                embedding_blob, embedding_dim, detected_version, provider_tag, search_text
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(song_id, provider_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at,
                embedding_blob = excluded.embedding_blob,
                embedding_dim = excluded.embedding_dim,
                detected_version = excluded.detected_version,
                provider_tag = excluded.provider_tag,
                search_text = excluded.search_text
            """,
            rows,
        )
        self._commit()

    # --- Cache library stats & browsing ---

    def stats(self) -> dict[str, int]:
        row = self._conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM songs_native),
                (SELECT COUNT(*) FROM songs_profile),
                (SELECT COUNT(*) FROM playlist_last_state)
            """
        ).fetchone()
        return {
            "native_songs": int(row[0]),
            "ai_profiles": int(row[1]),
            "tracked_playlists": int(row[2]),
        }

    def db_size_bytes(self) -> int:
        return self.db_path.stat().st_size if self.db_path.exists() else 0

    def get_active_account_song_ids(self, *, local_view: bool = False) -> set[int]:
        """Only a unique, typed association can authorize the shared native row.

        Prefer current details over history. A legacy ID-only baseline cannot
        authorize either type and missing or stale directories are excluded.
        """
        types: dict[int, set[int]] = {}
        catalog = {p.dirid: p.tid for p in self.load_playlist_catalog()}
        details = self.load_all_playlist_tracks_cache()
        history = self.list_playlist_states()
        # Very old caches have no directory or typed rows. Keep the local
        # browser useful, but never let ID-only associations authorize a send.
        legacy = set()
        if local_view and not catalog:
            for d, detail in details.items():
                if not self.tracks_stale(d) and len(detail.tracks) == detail.declared_total:
                    legacy.update(
                        t["song_id"]
                        for t in detail.tracks
                        if "song_type" not in t and type(t.get("song_id")) is int
                    )
        for d, tid in catalog.items():
            if self.tracks_stale(d):
                continue
            detail = details.get(d)
            baseline = history.get(d)
            if detail is not None:
                if detail.tid != tid or len(detail.tracks) != detail.declared_total:
                    continue
                pairs = [
                    (t.get("song_id"), t.get("song_type"))
                    for t in detail.tracks
                    if isinstance(t, dict)
                ]
            elif baseline and baseline.tid == tid and baseline.song_pairs:
                pairs = baseline.song_pairs
            else:
                continue
            for sid, kind in pairs:
                if type(sid) is int and type(kind) is int:
                    types.setdefault(sid, set()).add(kind)
        return legacy | {
            sid
            for sid, kind in self._conn.execute(
                "SELECT song_id, COALESCE(song_type, "
                "CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.song_type') END) "
                "FROM songs_native"
            )
            if type(kind) is int and types.get(sid) == {kind}
        }

    def _fetch_profile_summaries(
        self,
        song_ids: Sequence[int],
    ) -> dict[int, list[dict[str, object]]]:
        """Fetch lightweight profile summaries via SQLite JSON1 without transferring embeddings."""
        if not song_ids:
            return {}
        unique_ids = list(dict.fromkeys(int(sid) for sid in song_ids))
        grouped: dict[int, list[dict[str, object]]] = {}
        for start in range(0, len(unique_ids), _SQLITE_IN_CHUNK):
            chunk = unique_ids[start : start + _SQLITE_IN_CHUNK]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT {_SQL_PROFILE_SUMMARY_COLS} "
                f"FROM songs_profile "
                f"WHERE song_id IN ({placeholders}) AND json_valid(payload_json) "
                f"ORDER BY updated_at DESC",
                chunk,
            ).fetchall()
            for sid, pkey, pupdated, fields_json, emb_dim in rows:
                try:
                    fields = json.loads(fields_json) if isinstance(fields_json, str) else []
                except (ValueError, TypeError):
                    fields = []
                if not isinstance(fields, list) or len(fields) < 9:
                    fields = [None] * 9
                grouped.setdefault(int(sid), []).append(
                    {
                        "provider_key": str(pkey),
                        "primary_genre": str(fields[0] or ""),
                        "sub_genre": str(fields[1] or ""),
                        "instrumentation": str(fields[2] or ""),
                        "detected_version": str(fields[3] or ""),
                        "energy": _safe_float(fields[4], 5.0),
                        "valence": _safe_float(fields[5], 5.0),
                        "tempo_feel": _safe_float(fields[6], 5.0),
                        "acousticness": _safe_float(fields[7], 5.0),
                        "vibe_summary": str(fields[8] or ""),
                        "embedding_dim": int(emb_dim or 0),
                        "updated_at": str(pupdated),
                    }
                )
        return grouped

    @staticmethod
    def _assemble_cached_song_item(
        native_row: tuple[object, ...],
        song_profiles: list[dict[str, object]],
        *,
        needle: str,
        ver_need: str,
    ) -> dict[str, object] | None:
        (
            sid,
            nupdated,
            title,
            subtitle,
            singers_raw,
            album,
            cover_url,
            is_original,
            bpm,
            genre,
            language,
            pub_time,
        ) = native_row
        song_id = int(sid)
        title_s = str(title)
        subtitle_s = str(subtitle)
        singers = _parse_singers_json(singers_raw)
        album_s = str(album)
        cover_s = str(cover_url)
        is_orig_val = int(is_original) if is_original is not None else None
        bpm_val = int(bpm)
        genre_s = str(genre)
        lang_s = str(language)
        pub_s = str(pub_time)

        primary_prof = song_profiles[0] if song_profiles else None
        ai_ver = str(primary_prof.get("detected_version", "")) if primary_prof else ""
        ver_code, ver_label = detect_song_version(
            title_s,
            subtitle=subtitle_s,
            album=album_s,
            singers=singers,
            is_original=is_orig_val,
            ai_detected_version=ai_ver,
        )
        if ver_need:
            if ver_need == "live":
                if not ver_code.startswith("live"):
                    return None
            elif ver_code != ver_need:
                return None

        if needle:
            haystack = " ".join(
                [
                    str(song_id),
                    title_s,
                    subtitle_s,
                    " ".join(singers),
                    album_s,
                    genre_s,
                    ver_label,
                    str(primary_prof.get("primary_genre", "")) if primary_prof else "",
                    str(primary_prof.get("sub_genre", "")) if primary_prof else "",
                    str(primary_prof.get("vibe_summary", "")) if primary_prof else "",
                ]
            ).lower()
            if needle not in haystack:
                return None

        return {
            "song_id": song_id,
            "title": title_s,
            "subtitle": subtitle_s,
            "singers": singers,
            "album": album_s,
            "cover_url": cover_s,
            "version_type": ver_code,
            "version_label": ver_label,
            "bpm": bpm_val,
            "genre": genre_s,
            "language": lang_s,
            "pub_time": pub_s,
            "native_updated_at": str(nupdated),
            "profile": primary_prof,
            "provider_keys": [str(p["provider_key"]) for p in song_profiles],
        }

    def _query_cached_songs(
        self,
        *,
        search: str = "",
        version_filter: str = "",
        limit: int = 300,
        offset: int = 0,
        song_ids_filter: set[int] | None = None,
        count_total: bool = False,
    ) -> tuple[list[dict[str, object]], int]:
        limit_n = max(0, int(limit))
        offset_n = max(0, int(offset))
        if song_ids_filter is not None and not song_ids_filter:
            return [], 0

        needle = search.strip().lower()
        ver_need = version_filter.strip().lower()
        in_pushdown = song_ids_filter is not None and len(song_ids_filter) <= _SQLITE_IN_CHUNK

        # Fast path: no text search or version filter -> push LIMIT/OFFSET directly into SQLite
        if not needle and not ver_need:
            if song_ids_filter is None:
                total_matched = (
                    int(
                        self._conn.execute(
                            "SELECT COUNT(*) FROM songs_native WHERE json_valid(payload_json)"
                        ).fetchone()[0]
                    )
                    if count_total
                    else 0
                )
                if limit_n == 0:
                    return [], total_matched
                native_rows = self._conn.execute(
                    f"SELECT {_SQL_NATIVE_LIGHT_COLS} "
                    f"FROM songs_native AS n "
                    f"WHERE json_valid(n.payload_json) "
                    f"ORDER BY n.updated_at DESC "
                    f"LIMIT ? OFFSET ?",
                    (limit_n, offset_n),
                ).fetchall()
            elif in_pushdown:
                filter_ids = sorted(int(sid) for sid in song_ids_filter)
                placeholders = ",".join("?" for _ in filter_ids)
                total_matched = (
                    int(
                        self._conn.execute(
                            f"SELECT COUNT(*) FROM songs_native "
                            f"WHERE song_id IN ({placeholders}) AND json_valid(payload_json)",
                            filter_ids,
                        ).fetchone()[0]
                    )
                    if count_total
                    else 0
                )
                if limit_n == 0:
                    return [], total_matched
                native_rows = self._conn.execute(
                    f"SELECT {_SQL_NATIVE_LIGHT_COLS} "
                    f"FROM songs_native AS n "
                    f"WHERE n.song_id IN ({placeholders}) AND json_valid(n.payload_json) "
                    f"ORDER BY n.updated_at DESC "
                    f"LIMIT ? OFFSET ?",
                    [*filter_ids, limit_n, offset_n],
                ).fetchall()
            else:
                # Large song_ids_filter (>500): stream lightweight rows without loading profiles upfront
                native_rows = []
                matched_seen = 0
                cur = self._conn.execute(
                    f"SELECT {_SQL_NATIVE_LIGHT_COLS} FROM songs_native AS n "
                    f"WHERE json_valid(n.payload_json) ORDER BY n.updated_at DESC"
                )
                while True:
                    batch = cur.fetchmany(_STREAM_BATCH_SIZE)
                    if not batch:
                        break
                    for row in batch:
                        if int(row[0]) not in song_ids_filter:
                            continue
                        if matched_seen >= offset_n and len(native_rows) < limit_n:
                            native_rows.append(row)
                        matched_seen += 1
                        if not count_total and len(native_rows) >= limit_n:
                            break
                    if not count_total and len(native_rows) >= limit_n:
                        break
                total_matched = matched_seen

            profiles_by_song = self._fetch_profile_summaries([int(r[0]) for r in native_rows])
            items: list[dict[str, object]] = []
            for row in native_rows:
                item = self._assemble_cached_song_item(
                    row,
                    profiles_by_song.get(int(row[0]), []),
                    needle="",
                    ver_need="",
                )
                if item is not None:
                    items.append(item)
            return items, total_matched

        # Filtered path: push candidate pre-filtering into SQLite using indexed scalar columns
        where_clauses: list[str] = ["json_valid(n.payload_json)"]
        params: list[object] = []
        if in_pushdown:
            assert song_ids_filter is not None
            filter_ids = sorted(int(sid) for sid in song_ids_filter)
            placeholders = ",".join("?" for _ in filter_ids)
            where_clauses.append(f"n.song_id IN ({placeholders})")
            params.extend(filter_ids)
            post_filter_ids: set[int] | None = None
        else:
            post_filter_ids = song_ids_filter

        if ver_need:
            if ver_need == "live":
                where_clauses.append(
                    "(n.version_type IS NULL OR n.version_type LIKE 'live%' OR EXISTS ("
                    "SELECT 1 FROM songs_profile p WHERE p.song_id = n.song_id "
                    "AND (p.detected_version IS NULL OR p.detected_version LIKE 'live%')))"
                )
            else:
                where_clauses.append(
                    "(n.version_type IS NULL OR n.version_type = ? OR EXISTS ("
                    "SELECT 1 FROM songs_profile p WHERE p.song_id = n.song_id "
                    "AND (p.detected_version IS NULL OR p.detected_version = ?)))"
                )
                params.extend([ver_need, ver_need])

        if needle:
            like_pat = f"%{needle}%"
            matches_ver_label = any(needle in lbl for lbl in _VERSION_LABEL_LOWER)
            if matches_ver_label:
                where_clauses.append(
                    "(n.search_text IS NULL OR n.search_text LIKE ? OR EXISTS ("
                    "SELECT 1 FROM songs_profile p WHERE p.song_id = n.song_id "
                    "AND (p.search_text IS NULL OR p.search_text LIKE ? OR p.detected_version IS NULL OR p.detected_version != '')))"
                )
                params.extend([like_pat, like_pat])
            else:
                where_clauses.append(
                    "(n.search_text IS NULL OR n.search_text LIKE ? OR EXISTS ("
                    "SELECT 1 FROM songs_profile p WHERE p.song_id = n.song_id "
                    "AND (p.search_text IS NULL OR p.search_text LIKE ?)))"
                )
                params.extend([like_pat, like_pat])

        where_sql = " AND ".join(where_clauses)
        cur = self._conn.execute(
            f"SELECT {_SQL_NATIVE_LIGHT_COLS} "
            f"FROM songs_native AS n "
            f"WHERE {where_sql} "
            f"ORDER BY n.updated_at DESC",
            params,
        )

        items = []
        matched_seen = 0
        while True:
            batch = cur.fetchmany(_STREAM_BATCH_SIZE)
            if not batch:
                break
            if post_filter_ids is not None:
                batch = [row for row in batch if int(row[0]) in post_filter_ids]
                if not batch:
                    continue
            profiles_by_song = self._fetch_profile_summaries([int(r[0]) for r in batch])
            for row in batch:
                item = self._assemble_cached_song_item(
                    row,
                    profiles_by_song.get(int(row[0]), []),
                    needle=needle,
                    ver_need=ver_need,
                )
                if item is None:
                    continue
                if matched_seen >= offset_n and len(items) < limit_n:
                    items.append(item)
                matched_seen += 1
                if not count_total and len(items) >= limit_n:
                    return items, matched_seen
        return items, matched_seen

    def list_cached_songs_page(
        self,
        *,
        search: str = "",
        version_filter: str = "",
        limit: int = 300,
        offset: int = 0,
        song_ids_filter: set[int] | None = None,
    ) -> tuple[list[dict[str, object]], int]:
        """Return `(page_items, total_matched)` using SQLite pushdown and lightweight JSON1 projection."""
        return self._query_cached_songs(
            search=search,
            version_filter=version_filter,
            limit=limit,
            offset=offset,
            song_ids_filter=song_ids_filter,
            count_total=True,
        )

    def list_cached_songs(
        self,
        *,
        search: str = "",
        version_filter: str = "",
        limit: int = 300,
        offset: int = 0,
        song_ids_filter: set[int] | None = None,
    ) -> list[dict[str, object]]:
        """List cached songs joined with lightweight AI/Native profile summaries (newest first)."""
        items, _ = self._query_cached_songs(
            search=search,
            version_filter=version_filter,
            limit=limit,
            offset=offset,
            song_ids_filter=song_ids_filter,
            count_total=False,
        )
        return items

    # --- Incremental backfill queries ---

    def backfill_rows(self, provider_key, scope_ids=None):
        """Snapshot of eligible inputs using v7 partial index (zero embedding deserialization)."""
        if not provider_key or provider_key.startswith("native_only"):
            return []
        rows = self._conn.execute(
            f"""SELECT p.song_id, COALESCE(g.generation,'legacy'), p.updated_at,
                       ({_SQL_MISSING_VERSION_PRED}), ({_SQL_MISSING_EMBEDDING_PRED})
                FROM songs_profile p JOIN songs_native n USING(song_id)
                LEFT JOIN native_generation g USING(song_id)
                WHERE p.provider_key=?
                  AND (p.embedding_dim <= 0 OR p.detected_version IS NULL OR p.detected_version = '')
                ORDER BY p.song_id""",
            (provider_key,),
        )
        return [
            row
            for row in rows
            if (scope_ids is None or row[0] in scope_ids) and (row[3] or row[4])
        ]

    def list_natives_missing_version(self, provider_key: str) -> list[SongNativeFeatures]:
        """Return native features for songs whose cached AI profile under `provider_key` lacks `detected_version`."""
        if provider_key.startswith("native_only"):
            return []
        rows = self._conn.execute(
            f"""
            SELECT p.song_id, p.payload_json, p.embedding_blob, n.payload_json
            FROM songs_profile AS p
            INNER JOIN songs_native AS n ON n.song_id = p.song_id
            WHERE p.provider_key = ?
              AND (p.detected_version IS NULL OR p.detected_version = '')
              AND {_SQL_MISSING_VERSION_PRED}
            ORDER BY p.updated_at ASC
            """,
            (provider_key,),
        ).fetchall()
        missing: list[SongNativeFeatures] = []
        for sid, pjson, eblob, njson in rows:
            prof = _safe_parse_profile(int(sid), pjson, embedding_blob=eblob)
            if prof is not None and prof.needs_version_backfill:
                nat = _safe_parse_native(int(sid), njson)
                if nat is not None:
                    missing.append(nat)
        return missing

    def count_profiles_missing_version(self, provider_key: str | None = None) -> int:
        """Count cached AI profiles missing `detected_version` (all AI providers if `provider_key` is None)."""
        if provider_key is not None and provider_key.startswith("native_only"):
            return 0
        if provider_key is not None:
            row = self._conn.execute(
                f"SELECT COUNT(*) FROM songs_profile AS p "
                f"WHERE p.provider_key = ? "
                f"AND (p.detected_version IS NULL OR p.detected_version = '') "
                f"AND {_SQL_MISSING_VERSION_PRED}",
                (provider_key,),
            ).fetchone()
        else:
            row = self._conn.execute(
                f"SELECT COUNT(*) FROM songs_profile AS p "
                f"WHERE p.provider_key NOT LIKE 'native_only%' "
                f"AND (p.detected_version IS NULL OR p.detected_version = '') "
                f"AND {_SQL_MISSING_VERSION_PRED}"
            ).fetchone()
        return int(row[0])

    def list_profiles_missing_embedding(
        self, provider_key: str
    ) -> list[tuple[SongMusicProfile, SongNativeFeatures | None, str]]:
        """Return `(profile, native, updated_at)` for cached AI profiles lacking semantic embeddings."""
        if provider_key.startswith("native_only"):
            return []
        rows = self._conn.execute(
            f"""
            SELECT p.song_id, p.payload_json, p.embedding_blob, n.payload_json, p.updated_at
            FROM songs_profile AS p
            LEFT JOIN songs_native AS n ON n.song_id = p.song_id
            WHERE p.provider_key = ?
              AND p.embedding_dim <= 0
              AND {_SQL_MISSING_EMBEDDING_PRED}
            ORDER BY p.updated_at ASC
            """,
            (provider_key,),
        ).fetchall()
        missing: list[tuple[SongMusicProfile, SongNativeFeatures | None, str]] = []
        for sid, pjson, eblob, njson, updated_at in rows:
            prof = _safe_parse_profile(int(sid), pjson, embedding_blob=eblob)
            if prof is not None and not prof.embedding:
                native = _safe_parse_native(int(sid), njson) if njson else None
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
        blob = pack_embedding_blob(list(embedding))
        if blob is None:
            return False
        row = self._conn.execute(
            """
            SELECT payload_json, embedding_blob, embedding_dim
            FROM songs_profile
            WHERE song_id = ? AND provider_key = ? AND updated_at = ?
            """,
            (int(song_id), provider_key, expected_updated_at),
        ).fetchone()
        if row is None:
            return False
        if row[1] is not None or int(row[2]) > 0:
            return False
        current_prof = _safe_parse_profile(int(song_id), row[0])
        if current_prof is None or current_prof.embedding:
            return False

        patched = current_prof.model_copy(
            update={
                "embedding": [],
                "embedding_model": embedding_model,
            }
        )
        now = utc_now_iso()
        if now == expected_updated_at:
            now = f"{now}.1"
        cur = self._conn.execute(
            """
            UPDATE songs_profile
            SET payload_json = ?, embedding_blob = ?, embedding_dim = ?, updated_at = ?
            WHERE song_id = ? AND provider_key = ? AND updated_at = ?
            """,
            (
                patched.model_dump_json(),
                blob,
                len(embedding),
                now,
                int(song_id),
                provider_key,
                expected_updated_at,
            ),
        )
        self._commit()
        return cur.rowcount == 1

    def count_profiles_missing_embedding(self, provider_key: str | None = None) -> int:
        """Count cached AI profiles missing semantic embedding vectors."""
        if provider_key is not None and provider_key.startswith("native_only"):
            return 0
        if provider_key is not None:
            row = self._conn.execute(
                f"SELECT COUNT(*) FROM songs_profile AS p "
                f"WHERE p.provider_key = ? AND p.embedding_dim <= 0 AND {_SQL_MISSING_EMBEDDING_PRED}",
                (provider_key,),
            ).fetchone()
        else:
            row = self._conn.execute(
                f"SELECT COUNT(*) FROM songs_profile AS p "
                f"WHERE p.provider_key NOT LIKE 'native_only%' AND p.embedding_dim <= 0 "
                f"AND {_SQL_MISSING_EMBEDDING_PRED}"
            ).fetchone()
        return int(row[0])

    def count_missing_profile_fields(self, provider_key: str | None = None) -> tuple[int, int]:
        """Count `(missing_version, missing_embedding)` in a single partial-index SQLite pass."""
        if provider_key is not None and provider_key.startswith("native_only"):
            return 0, 0
        sql_select = (
            f"SELECT "
            f"COALESCE(SUM(CASE WHEN {_SQL_MISSING_VERSION_PRED} THEN 1 ELSE 0 END), 0), "
            f"COALESCE(SUM(CASE WHEN {_SQL_MISSING_EMBEDDING_PRED} THEN 1 ELSE 0 END), 0) "
            f"FROM songs_profile AS p "
        )
        partial_guard = (
            "(p.embedding_dim <= 0 OR p.detected_version IS NULL OR p.detected_version = '')"
        )
        if provider_key is not None:
            row = self._conn.execute(
                f"{sql_select} WHERE p.provider_key = ? AND {partial_guard}",
                (provider_key,),
            ).fetchone()
        else:
            row = self._conn.execute(
                f"{sql_select} WHERE p.provider_key NOT LIKE 'native_only%' AND {partial_guard}"
            ).fetchone()
        return int(row[0]), int(row[1])

    def delete_song_cache(self, song_id: int) -> bool:
        """Delete both native signals and AI profiles for one song so it can be re-analyzed."""
        cur1 = self._conn.execute("DELETE FROM songs_native WHERE song_id = ?", (song_id,))
        cur2 = self._conn.execute("DELETE FROM songs_profile WHERE song_id = ?", (song_id,))
        self._commit()
        return (cur1.rowcount + cur2.rowcount) > 0
