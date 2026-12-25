"""Global song native feature & AI profile cache, backfill queries, and library browsing."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from ..domain import detect_song_version
from ..providers.base import SongMusicProfile, SongNativeFeatures
from .schema import utc_now_iso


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
        now = utc_now_iso()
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
        now = utc_now_iso()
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

    # --- Cache library stats & browsing ---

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

    # --- Incremental backfill queries ---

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
        now = utc_now_iso()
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
