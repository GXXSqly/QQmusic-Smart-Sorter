"""Regression tests for performance optimizations, stability hardening, and edge-case safety."""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from qqmusic_smart_sorter.config import Settings, SortMode
from qqmusic_smart_sorter.providers.base import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.providers.openai_compat import OpenAICompatibleProvider
from qqmusic_smart_sorter.services import (
    TrackMeta,
    WebQRAuthManager,
    account_service,
    build_loaded_playlist_context,
    build_sort_proof_report,
    compare_playlist_modes,
)
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.storage.schema import SCHEMA_VERSION
from qqmusic_smart_sorter.web.lifecycle import StudioLifecycleManager
from qqmusic_smart_sorter.web.state import LoadProgressState, StudioState


def _make_sample_songs(count: int = 8) -> tuple[list[TrackMeta], list[SongNativeFeatures], list[SongMusicProfile]]:
    tracks: list[TrackMeta] = []
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []
    for i in range(count):
        sid = 1000 + i
        tracks.append(
            TrackMeta(
                song_id=sid,
                song_type=0,
                song_mid=f"mid{sid}",
                title=f"Song {i}",
                singers=(f"Singer {i % 3}",),
                album=f"Album {i % 2}",
            )
        )
        natives.append(
            SongNativeFeatures(
                song_id=sid,
                song_mid=f"mid{sid}",
                title=f"Song {i}",
                singers=[f"Singer {i % 3}"],
                album=f"Album {i % 2}",
                bpm=80 + (i % 5) * 15,
                language="国语" if i % 2 == 0 else "英语",
                pub_time=f"{2015 + (i % 8)}-01-01",
            )
        )
        vec = [math.sin(i + k * 0.1) for k in range(32)]
        profiles.append(
            SongMusicProfile(
                song_id=sid,
                primary_genre="流行" if i % 2 == 0 else "摇滚",
                sub_genre="抒情" if i % 2 == 0 else "英伦",
                energy=float(2 + (i % 8)),
                valence=float(3 + (i % 6)),
                tempo_feel=float(3 + (i % 7)),
                acousticness=float(2 + (i % 7)),
                vibe_summary=f"vibe {i}",
                detected_version="original",
                provider_tag="gemini_ai_studio:test",
                embedding=vec,
            )
        )
    return tracks, natives, profiles


def test_nan_and_inf_embeddings_do_not_crash_any_mode_or_json() -> None:
    tracks, natives, profiles = _make_sample_songs(10)
    profiles[2] = profiles[2].model_copy(update={"embedding": [float("nan")] * 32})
    profiles[5] = profiles[5].model_copy(update={"embedding": [float("inf")] + [0.1] * 31})

    sim = compute_fusion_similarity_matrix(natives, profiles)
    assert np.all(np.isfinite(sim))
    assert np.all((sim >= 0.0) & (sim <= 1.0))

    ctx = build_loaded_playlist_context(
        dirid=1,
        tid=1,
        title="NaN Safe",
        declared_total=len(tracks),
        tracks=tracks,
        ordered_natives=natives,
        ordered_profiles=profiles,
        provider_key="gemini_ai_studio:test",
        native_cache_hits=len(tracks),
        ai_cache_hits=len(tracks),
        saved_state=None,
    )
    assert np.all(np.isfinite(ctx.sim))

    for mode in SortMode:
        res = sort_playlist(
            natives,
            profiles,
            mode=mode,
            shuffle_seed=42,
            precomputed_sim=sim,
        )
        assert sorted(res.ordered_indices) == list(range(len(tracks)))
        assert math.isfinite(res.score_before) and math.isfinite(res.score_after)
        json.dumps(
            {"score_after": res.score_after, "seams_after": res.seams_after},
            allow_nan=False,
        )

    comparisons = compare_playlist_modes(ctx, shuffle_seed=42)
    assert len(comparisons) == 6
    json.dumps(comparisons, allow_nan=False)

    report = build_sort_proof_report(
        dirid=1,
        title="NaN Safe",
        mode_value=SortMode.STYLE_BLOCKS.value,
        mode_label="曲风分块",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=ctx.sim,
        ordered_indices=list(range(len(tracks))),
        loop_closure=True,
    )
    json.dumps(report, allow_nan=False)


def test_corrupt_sqlite_json_rows_are_skipped_without_crashing(tmp_path: Path) -> None:
    db_path = tmp_path / "corrupt.db"
    _, natives, profiles = _make_sample_songs(4)

    with SongCacheDB(db_path) as db:
        db.upsert_native(natives)
        db.upsert_profiles(profiles, "gemini:test")
        db.save_playlist_catalog([(10, 100, "Good", 1, 100), (11, 101, "Bad", 1, 100)])
        db.save_playlist_tracks_cache(
            dirid=10,
            tid=100,
            title="Good",
            declared_total=1,
            tracks=[{"song_id": 1000, "song_type": 0, "title": "Song 0"}],
        )
        db.save_playlist_state(dirid=10, tid=100, title="Good", song_ids=[1000])
        # Inject corrupt JSON directly into SQLite tables
        db._conn.execute("UPDATE songs_native SET payload_json = '{bad json' WHERE song_id = 1001")
        db._conn.execute(
            "UPDATE songs_profile SET payload_json = '{bad json' WHERE song_id = 1002 AND provider_key = 'gemini:test'"
        )
        db._conn.execute(
            "INSERT INTO playlist_tracks_cache VALUES (11, 101, 'Bad', 1, '{bad', '2026-01-01', 0)"
        )
        db._conn.execute(
            "INSERT INTO playlist_last_state VALUES (11, 101, 'Bad', '{bad', '2026-01-01', NULL)"
        )
        db._conn.commit()

        nat_map = db.get_native_map([1000, 1001, 1002])
        assert 1000 in nat_map and 1002 in nat_map and 1001 not in nat_map

        prof_map = db.get_profile_map([1000, 1001, 1002], "gemini:test")
        assert 1000 in prof_map and 1001 in prof_map and 1002 not in prof_map

        items, total = db.list_cached_songs_page(limit=20)
        assert total == 3
        assert {it["song_id"] for it in items} == {1000, 1002, 1003}

        assert db.load_playlist_tracks_cache(11) is None
        assert 10 in db.load_all_playlist_tracks_cache() and 11 not in db.load_all_playlist_tracks_cache()
        assert db.get_playlist_state(11) is None
        assert 10 in db.list_playlist_states() and 11 not in db.list_playlist_states()


def test_sqlite_v7_blob_storage_and_v6_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "v6_migrate.db"
    _, natives, profiles = _make_sample_songs(3)
    profiles[0] = profiles[0].model_copy(update={"embedding": [0.25, -0.5, 0.75, 1.0], "detected_version": "original"})
    profiles[1] = profiles[1].model_copy(update={"embedding": [], "detected_version": ""})

    # Seed a v6-shaped database with JSON embeddings and no v7 columns
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE songs_native (song_id INTEGER PRIMARY KEY, payload_json TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE songs_profile (
                song_id INTEGER NOT NULL, provider_key TEXT NOT NULL,
                payload_json TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY (song_id, provider_key)
            );
            CREATE TABLE playlist_last_state (dirid INTEGER PRIMARY KEY, tid INTEGER NOT NULL, title TEXT NOT NULL, song_ids_json TEXT NOT NULL, updated_at TEXT NOT NULL, song_pairs_json TEXT);
            CREATE TABLE playlist_catalog (dirid INTEGER PRIMARY KEY, tid INTEGER NOT NULL, title TEXT NOT NULL, songnum INTEGER NOT NULL, sort_order INTEGER NOT NULL, updated_at TEXT NOT NULL, cloud_update_time INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE playlist_tracks_cache (dirid INTEGER PRIMARY KEY, tid INTEGER NOT NULL, title TEXT NOT NULL, declared_total INTEGER NOT NULL, tracks_json TEXT NOT NULL, updated_at TEXT NOT NULL, cloud_update_time INTEGER NOT NULL DEFAULT 0);
            PRAGMA user_version = 6;
            """
        )
        for n in natives:
            conn.execute("INSERT INTO songs_native VALUES (?, ?, '2026-01-01')", (n.song_id, n.model_dump_json()))
        for p in profiles:
            conn.execute(
                "INSERT INTO songs_profile VALUES (?, 'gemini:test', ?, '2026-01-01')",
                (p.song_id, p.model_dump_json()),
            )
        conn.commit()

    with SongCacheDB(db_path) as db:
        assert int(db._conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION
        # Compact BLOB stored; payload_json no longer carries embedding floats
        row = db._conn.execute(
            "SELECT payload_json, embedding_blob, embedding_dim FROM songs_profile WHERE song_id = 1000"
        ).fetchone()
        assert json.loads(row[0])["embedding"] == []
        assert row[1] is not None and len(row[1]) == 32 and row[2] == 4

        # Round-trip float64 exact fidelity
        loaded = db.get_profile_map([1000, 1001], "gemini:test")
        assert loaded[1000].embedding == [0.25, -0.5, 0.75, 1.0]
        assert loaded[1001].embedding == []

        # Partial-index missing counts
        mv, me = db.count_missing_profile_fields("gemini:test")
        assert mv == 1 and me == 1

        # Search pushdown matches both native title and AI profile genre
        by_title, cnt_t = db.list_cached_songs_page(search="Song 0")
        assert cnt_t == 1 and by_title[0]["song_id"] == 1000
        by_genre, cnt_g = db.list_cached_songs_page(search="摇滚")
        assert cnt_g >= 1 and all(item["profile"]["primary_genre"] == "摇滚" for item in by_genre)


def test_qr_session_start_closes_client_on_cancellation() -> None:
    closed = {"flag": False}

    class _SlowQRClient:
        def __init__(self, **_kw):
            self.login = SimpleNamespace(get_qrcode=self._get_qrcode)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            closed["flag"] = True

        async def _get_qrcode(self, _login_type):
            await asyncio.sleep(10)

    async def _run():
        mgr = WebQRAuthManager(store_factory=lambda: None, client_factory=_SlowQRClient)
        task = asyncio.create_task(mgr.start_session("wx"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    assert closed["flag"] is True


def test_studio_state_bounded_lru_and_lifecycle_client_pruning(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snaps",
        QMSS_AI_PROVIDER="native_only",
    )
    state = StudioState(settings, env_path=tmp_path / ".env", demo_mode=True)
    for i in range(20):
        state.loaded[i] = f"ctx-{i}"  # type: ignore[assignment]
        state.progress[i] = LoadProgressState(stage="done")
        state.demo_qr_sessions[f"s-{i}"] = {"id": i}
    assert len(state.loaded) == 8
    assert list(state.loaded.keys()) == list(range(12, 20))
    assert len(state.progress) == 16
    assert len(state.demo_qr_sessions) == 16

    # Lifecycle manager prunes stale HTTP heartbeats even when auto-exit is disabled
    now = [100.0]
    lc = StudioLifecycleManager(enabled=False, client_ttl_seconds=30.0, mono_clock=lambda: now[0])
    lc.record_heartbeat("old-tab")
    now[0] = 200.0
    lc.record_heartbeat("new-tab")
    assert "old-tab" not in lc._clients and "new-tab" in lc._clients


def test_edge_guards_empty_compare_empty_choices_and_keyring_failure(tmp_path: Path) -> None:
    # 1) Empty playlist compare does not raise IndexError
    empty_ctx = build_loaded_playlist_context(
        dirid=1,
        tid=1,
        title="Empty",
        declared_total=0,
        tracks=[],
        ordered_natives=[],
        ordered_profiles=[],
        provider_key="native_only",
        native_cache_hits=0,
        ai_cache_hits=0,
        saved_state=None,
    )
    rows = compare_playlist_modes(empty_ctx)
    assert len(rows) == 6 and all(r["head_title"] == "" and r["tail_title"] == "" for r in rows)

    # 2) OpenAI compatible empty choices degrades cleanly to empty string
    prov = OpenAICompatibleProvider(base_url="http://127.0.0.1:9/v1", model="dummy", max_retries=0)
    prov._client.chat.completions.create = AsyncMock(return_value=SimpleNamespace(choices=[]))
    assert asyncio.run(prov._call_chat_json(lambda: "hi")) == ""
    asyncio.run(prov.aclose())

    # 3) OS keyring error in account_service.snapshot degrades cleanly to credential=None
    class _BrokenStore:
        def load(self):
            raise RuntimeError("keyring locked")

    snap = account_service.snapshot(tmp_path / "acct.db", _BrokenStore())  # type: ignore[arg-type]
    assert snap.credential is None


def test_sorting_and_tfidf_do_not_require_sklearn() -> None:
    _, natives, profiles = _make_sample_songs(12)
    no_emb_profiles = [p.model_copy(update={"embedding": []}) for p in profiles]
    sim = compute_fusion_similarity_matrix(natives, no_emb_profiles)
    res = sort_playlist(natives, no_emb_profiles, mode=SortMode.STYLE_BLOCKS, precomputed_sim=sim)
    assert sorted(res.ordered_indices) == list(range(12))
    assert res.block_labels is not None and len(set(res.block_labels)) >= 2
    assert "sklearn" not in sys.modules
