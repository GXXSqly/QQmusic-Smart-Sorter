"""Performance, resource-usage, singleflight coalescing, and SQLite pagination regression tests."""

from __future__ import annotations

import asyncio
import gc
import itertools
import random
import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from qqmusic_smart_sorter.config import AIProviderMode, Settings, SortMode
from qqmusic_smart_sorter.providers.base import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services.models import LoadedPlaylistContext, TrackMeta, get_or_compute_sort
from qqmusic_smart_sorter.services.playlist_loader import (
    build_loaded_playlist_context,
    refresh_context_after_apply,
)
from qqmusic_smart_sorter.services.playlist_service import (
    _get_loop_singleflight,
    enrich_playlist_tracks,
)
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web import create_demo_web_app


def _make_fake_songs(n: int) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            id=i,
            mid=f"mid_{i}",
            type=0,
            name=f"Track {i}",
            subtitle="",
            singer=[SimpleNamespace(name=f"Singer {i % 5}")],
            album=SimpleNamespace(name=f"Album {i % 4}"),
            ov=0,
            bpm=75 + (i % 70),
            interval=210,
            time_public="2024-01-01",
            cover_url=lambda size=150, i=i: f"https://example.test/{i}_{size}.jpg",
        )
        for i in range(1, n + 1)
    ]


def _make_synthetic_dataset(
    n: int, *, seed: int = 42, dim: int = 768
) -> tuple[list[SimpleNamespace], list[SongNativeFeatures], list[SongMusicProfile]]:
    rng = random.Random(seed)
    songs = _make_fake_songs(n)
    natives = [
        SongNativeFeatures(
            song_id=s.id,
            song_mid=s.mid,
            title=s.name,
            singers=[f"Singer {s.id % 5}"],
            album=f"Album {s.id % 4}",
            language="国语" if s.id % 2 == 0 else "英语",
            genre="Pop",
            bpm=75 + (s.id % 70),
        )
        for s in songs
    ]
    profiles = [
        SongMusicProfile(
            song_id=nat.song_id,
            primary_genre="华语流行" if nat.song_id % 2 == 0 else "欧美流行",
            sub_genre="抒情",
            detected_version="original",
            energy=rng.uniform(1.0, 9.0),
            valence=rng.uniform(1.0, 9.0),
            vibe_summary=f"Vibe summary for song {nat.song_id}",
            embedding=[rng.uniform(-1.0, 1.0) for _ in range(dim)],
        )
        for nat in natives
    ]
    return songs, natives, profiles


# ---------------------------------------------------------------------------
# 1. Singleflight Coalescing, Auth/Source/Policy Isolation & Cancellation Safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_singleflight_coalesces_concurrent_double_cold_fetch_and_ai(tmp_path: Path) -> None:
    songs, natives, profiles = _make_synthetic_dataset(40, dim=32)
    tracks = [TrackMeta.from_song(s) for s in songs]
    provider = MagicMock(cache_key="mock_ai")

    native_calls: list[int] = []
    ai_batch_calls: list[int] = []

    async def fake_fetch(song: SimpleNamespace) -> SongNativeFeatures:
        native_calls.append(song.id)
        await asyncio.sleep(0)
        return natives[song.id - 1]

    async def fake_ai(batch: list[SongNativeFeatures]) -> list[SongMusicProfile]:
        ai_batch_calls.append(len(batch))
        await asyncio.sleep(0)
        return [profiles[s.song_id - 1] for s in batch]

    provider.enrich_profiles = fake_ai

    async def run_once(db_file: Path):
        with SongCacheDB(db_file) as db:
            return await enrich_playlist_tracks(
                songs=songs,
                tracks=tracks,
                db=db,
                provider=provider,
                fetch_native_fn=fake_fetch,
            )

    # Cold load: 40 native fetches, 1 AI batch
    await run_once(tmp_path / "one.db")
    assert len(native_calls) == 40
    assert len(ai_batch_calls) == 1
    native_calls.clear()
    ai_batch_calls.clear()

    # Warm load: 0 native fetches, 0 AI batches
    warm_res = await run_once(tmp_path / "one.db")
    assert len(native_calls) == 0
    assert len(ai_batch_calls) == 0
    assert warm_res[2] == 40 and warm_res[3] == 40

    # Concurrent double-cold on same DB/auth/source/policy: <= 40 native fetches, 1 AI batch
    res_a, res_b = await asyncio.gather(
        run_once(tmp_path / "two.db"),
        run_once(tmp_path / "two.db"),
    )
    assert len(native_calls) == 40
    assert len(ai_batch_calls) == 1
    assert [n.song_id for n in res_a[0]] == [n.song_id for n in res_b[0]] == list(range(1, 41))
    assert [p.song_id for p in res_a[1]] == [p.song_id for p in res_b[1]] == list(range(1, 41))
    assert _get_loop_singleflight().in_flight_count() == 0


@pytest.mark.asyncio
async def test_singleflight_never_merges_different_auth_source_or_lyric_policy(
    tmp_path: Path,
) -> None:
    songs, natives, profiles = _make_synthetic_dataset(5, dim=8)
    tracks = [TrackMeta.from_song(s) for s in songs]
    natives_with_lyric = [
        nat.model_copy(update={"lyric_snippet": f"secret-lyric-{nat.song_id}"}) for nat in natives
    ]
    provider = MagicMock(cache_key="mock_iso")
    seen_ai_lyrics: list[tuple[bool, list[str]]] = []

    async def fake_ai(batch: list[SongNativeFeatures]) -> list[SongMusicProfile]:
        has_any = any(bool(s.lyric_snippet) for s in batch)
        seen_ai_lyrics.append((has_any, [s.lyric_snippet for s in batch]))
        await asyncio.sleep(0.01)
        return [profiles[s.song_id - 1] for s in batch]

    provider.enrich_profiles = fake_ai

    # 1) Different auth_scope must NEVER coalesce
    auth_calls: list[int] = []
    gate = asyncio.Event()

    async def slow_fetch(song: SimpleNamespace) -> SongNativeFeatures:
        auth_calls.append(song.id)
        if len(auth_calls) >= 2:
            gate.set()
        await asyncio.sleep(0.01)
        return natives_with_lyric[song.id - 1]

    async def load_with_scope(db_file: Path, auth_scope: object, include_lyric: bool = True):
        with SongCacheDB(db_file) as db:
            return await enrich_playlist_tracks(
                songs=songs[:2],
                tracks=tracks[:2],
                db=db,
                provider=provider,
                fetch_native_fn=slow_fetch,
                include_lyric=include_lyric,
                auth_scope=auth_scope,
                source_scope="shared_source",
                provider_scope="shared_provider",
            )

    await asyncio.gather(
        load_with_scope(tmp_path / "auth.db", auth_scope=(1001, 1)),
        load_with_scope(tmp_path / "auth.db", auth_scope=(2002, 1)),
    )
    assert len(auth_calls) >= 4  # Different accounts do not share in-flight native fetches

    # 2) Different include_lyric policy must NEVER coalesce and include_lyric=False must strip lyrics
    policy_calls: list[tuple[bool, int]] = []

    async def policy_fetch(song: SimpleNamespace) -> SongNativeFeatures:
        policy_calls.append((True, song.id))
        await asyncio.sleep(0.01)
        return natives_with_lyric[song.id - 1]

    seen_ai_lyrics.clear()
    db_policy = tmp_path / "policy.db"

    async def load_policy(include_lyric: bool):
        with SongCacheDB(db_policy) as db:
            return await enrich_playlist_tracks(
                songs=songs[:2],
                tracks=tracks[:2],
                db=db,
                provider=provider,
                fetch_native_fn=policy_fetch,
                include_lyric=include_lyric,
                refresh_native=True,
                refresh_ai=True,
                auth_scope=(1001, 1),
                source_scope="shared_source",
                provider_scope="shared_provider",
            )

    await asyncio.gather(load_policy(True), load_policy(False))
    assert len(policy_calls) == 4  # 2 songs x 2 policies, never merged
    assert any(has_any for has_any, _ in seen_ai_lyrics)
    assert any(not has_any for has_any, _ in seen_ai_lyrics)
    assert _get_loop_singleflight().in_flight_count() == 0


@pytest.mark.asyncio
async def test_singleflight_isolates_waiter_cancellation_and_releases_on_failure(
    tmp_path: Path,
) -> None:
    songs, natives, profiles = _make_synthetic_dataset(2, dim=8)
    tracks = [TrackMeta.from_song(s) for s in songs]
    provider = MagicMock(cache_key="mock_cancel")

    async def fake_ai(batch: list[SongNativeFeatures]) -> list[SongMusicProfile]:
        return [profiles[s.song_id - 1] for s in batch]

    provider.enrich_profiles = fake_ai

    started = asyncio.Event()
    release = asyncio.Event()
    fetch_count = 0

    async def controlled_fetch(song: SimpleNamespace) -> SongNativeFeatures:
        nonlocal fetch_count
        fetch_count += 1
        started.set()
        await release.wait()
        return natives[song.id - 1]

    db_cancel = tmp_path / "cancel.db"

    async def run_one():
        with SongCacheDB(db_cancel) as db:
            return await enrich_playlist_tracks(
                songs=songs[:1],
                tracks=tracks[:1],
                db=db,
                provider=provider,
                fetch_native_fn=controlled_fetch,
                auth_scope=(1, 1),
                source_scope="src",
            )

    task_a = asyncio.create_task(run_one())
    task_b = asyncio.create_task(run_one())
    await started.wait()
    await asyncio.sleep(0)  # Let both waiters attach to the same in-flight task

    task_a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_a

    # Cancelling waiter A must NOT abort waiter B!
    release.set()
    res_b = await task_b
    assert res_b[0][0].song_id == 1
    assert fetch_count == 1
    assert _get_loop_singleflight().in_flight_count() == 0

    # Failure must release singleflight entry so subsequent retry succeeds cleanly
    fail_once = {"failed": False}

    async def flaky_fetch(song: SimpleNamespace) -> SongNativeFeatures:
        await asyncio.sleep(0.01)
        if not fail_once["failed"]:
            fail_once["failed"] = True
            raise RuntimeError("transient-upstream-error")
        return natives[song.id - 1]

    db_retry = tmp_path / "retry.db"

    async def run_flaky():
        with SongCacheDB(db_retry) as db:
            return await enrich_playlist_tracks(
                songs=songs[:1],
                tracks=tracks[:1],
                db=db,
                provider=provider,
                fetch_native_fn=flaky_fetch,
                auth_scope=(1, 1),
                source_scope="src_flaky",
            )

    results = await asyncio.gather(run_flaky(), run_flaky(), return_exceptions=True)
    assert all(isinstance(r, RuntimeError) for r in results)
    assert _get_loop_singleflight().in_flight_count() == 0

    recovered = await run_flaky()
    assert recovered[0][0].song_id == 1
    assert _get_loop_singleflight().in_flight_count() == 0


# ---------------------------------------------------------------------------
# 2. SQLite Pushdown Pagination, Parity, Memory Budget & Large-Playlist Chunking
# ---------------------------------------------------------------------------


def test_song_store_pagination_filtering_counts_and_large_chunk_parity(tmp_path: Path) -> None:
    rng = random.Random(7)
    db_path = tmp_path / "library.db"
    natives: list[SongNativeFeatures] = []
    profiles_ai: list[SongMusicProfile] = []
    profiles_native: list[SongMusicProfile] = []

    for i in range(1, 1051):
        title = f"曲目 {i}"
        if i % 50 == 0:
            title = f"曲目 {i} (Live)"
        elif i % 37 == 0:
            title = f"曲目 {i} (Remix)"
        natives.append(
            SongNativeFeatures(
                song_id=i,
                song_mid=f"m{i}",
                title=title,
                singers=[f"歌手{i % 7}"],
                album=f"专辑{i % 11}",
                bpm=80 + (i % 60),
                genre="Pop",
                language="国语",
                pub_time="2023-05-01",
                lyric_snippet="较长的测试歌词片段" * 10,
            )
        )
        # 25 songs missing detected_version, 40 songs missing embedding
        if i <= 25:
            det_ver = ""
        elif i % 50 == 0:
            det_ver = "live_original"
        elif i % 37 == 0:
            det_ver = "remix"
        elif i % 29 == 0:
            det_ver = "cover"
        else:
            det_ver = "original"
        emb = [] if i <= 40 else [rng.uniform(-1.0, 1.0) for _ in range(16)]
        profiles_ai.append(
            SongMusicProfile(
                song_id=i,
                primary_genre="独立摇滚" if i % 13 == 0 else "华语流行",
                sub_genre="氛围",
                detected_version=det_ver,
                energy=5.5,
                valence=6.0,
                vibe_summary=f"独特听感标签_{i}",
                provider_tag="gemini_ai_studio:test",
                embedding=emb,
            )
        )
        if i <= 10:
            profiles_native.append(
                SongMusicProfile(
                    song_id=i,
                    primary_genre="原生流行",
                    detected_version="",
                    provider_tag="native_only",
                    embedding=[],
                )
            )

    with SongCacheDB(db_path) as db:
        db.upsert_native(natives)
        db.upsert_profiles(profiles_ai, "gemini_ai_studio:test")
        db.upsert_profiles(profiles_native, "native_only")

        # Large-playlist IN chunking (>999 IDs) works cleanly
        all_ids = list(range(1, 1051))
        assert len(db.get_native_map(all_ids)) == 1050
        assert len(db.get_profile_map(all_ids, "gemini_ai_studio:test")) == 1050

        # Stats & missing counts match exact dataset construction
        assert db.stats() == {
            "native_songs": 1050,
            "ai_profiles": 1060,
            "tracked_playlists": 0,
        }
        assert db.count_profiles_missing_version("gemini_ai_studio:test") == 25
        assert db.count_profiles_missing_embedding("gemini_ai_studio:test") == 40
        assert db.count_profiles_missing_version("native_only") == 0
        assert db.count_profiles_missing_embedding("native_only") == 0
        assert db.count_missing_profile_fields("gemini_ai_studio:test") == (25, 40)
        assert db.count_missing_profile_fields(None) == (25, 40)
        assert len(db.list_natives_missing_version("gemini_ai_studio:test")) == 25
        assert len(db.list_profiles_missing_embedding("gemini_ai_studio:test")) == 40

        # Pagination via offset/limit is contiguous and complete without duplicates
        p1, total1 = db.list_cached_songs_page(limit=30, offset=0)
        p2, total2 = db.list_cached_songs_page(limit=30, offset=30)
        assert total1 == total2 == 1050
        assert len(p1) == 30 and len(p2) == 30
        assert {x["song_id"] for x in p1}.isdisjoint({x["song_id"] for x in p2})
        assert p1 == db.list_cached_songs(limit=30, offset=0)
        assert p2 == db.list_cached_songs(limit=30, offset=30)

        # Profile summary preserves exact embedding_dim without loading vectors
        by_id = {x["song_id"]: x for x in db.list_cached_songs(limit=1050)}
        assert by_id[10]["profile"]["embedding_dim"] in (0, 16)
        assert by_id[50]["profile"]["embedding_dim"] == 16
        assert by_id[50]["version_type"].startswith("live")
        assert by_id[37]["version_type"] == "remix"

        # Filtered search across profile fields (`vibe_summary`, `primary_genre`) & version_filter
        matched_vibe, vibe_total = db.list_cached_songs_page(search="独特听感标签_500", limit=10)
        assert vibe_total == 1 and len(matched_vibe) == 1 and matched_vibe[0]["song_id"] == 500

        live_rows, live_total = db.list_cached_songs_page(version_filter="live", limit=10, offset=5)
        assert live_total == 21  # 50, 100, ..., 1050
        assert len(live_rows) == 10
        assert all(str(r["version_type"]).startswith("live") for r in live_rows)

        # song_ids_filter both <= 500 (SQL IN pushdown) and > 500 (streaming path)
        small_subset = set(range(1, 201))
        small_rows, small_total = db.list_cached_songs_page(
            limit=25, offset=10, song_ids_filter=small_subset
        )
        assert small_total == 200 and len(small_rows) == 25
        assert all(int(r["song_id"]) in small_subset for r in small_rows)

        large_subset = set(range(1, 701))
        large_rows, large_total = db.list_cached_songs_page(
            limit=25, offset=10, song_ids_filter=large_subset
        )
        assert large_total == 700 and len(large_rows) == 25
        assert all(int(r["song_id"]) in large_subset for r in large_rows)


def test_thousand_song_cache_page_traced_memory_stays_low(tmp_path: Path) -> None:
    """1,000 songs with 768-dim embeddings must stay well below baseline 16.27 MiB traced peak."""
    _, natives, profiles = _make_synthetic_dataset(1000, seed=42, dim=768)
    with SongCacheDB(tmp_path / "perf1000.db") as db:
        db.upsert_native(natives)
        db.upsert_profiles(profiles, "mock")

        gc.collect()
        tracemalloc.start()
        try:
            page = db.list_cached_songs(limit=30)
            st = db.stats()
            miss_v = db.count_profiles_missing_version("mock")
            miss_e = db.count_profiles_missing_embedding("mock")
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert len(page) == 30
        assert st["native_songs"] == 1000 and st["ai_profiles"] == 1000
        assert miss_v == 0 and miss_e == 0
        peak_mib = peak_bytes / (1024 * 1024)
        # Baseline before optimization was ~16.27 MiB; SQLite JSON1 pushdown keeps peak < 1 MiB.
        assert peak_mib < 2.0, f"Unexpected high traced peak memory: {peak_mib:.3f} MiB"


# ---------------------------------------------------------------------------
# 3. Web Cache Route Pagination & Similarity Matrix Permutation Parity
# ---------------------------------------------------------------------------


def test_web_cache_songs_route_supports_offset_and_total_matched() -> None:
    app = create_demo_web_app()
    with TestClient(app) as client:
        page1 = client.get("/api/cache/songs?limit=5&offset=0").json()
        page2 = client.get("/api/cache/songs?limit=5&offset=5").json()
        assert page1["offset"] == 0
        assert page2["offset"] == 5
        assert page1["total_matched"] == page2["total_matched"] >= 10
        assert len(page1["songs"]) == 5 and len(page2["songs"]) == 5
        assert {s["song_id"] for s in page1["songs"]}.isdisjoint(
            {s["song_id"] for s in page2["songs"]}
        )


def test_refresh_context_after_apply_permutes_sim_matrix_identically() -> None:
    songs, natives, profiles = _make_synthetic_dataset(16, seed=99, dim=64)
    tracks = [TrackMeta.from_song(s) for s in songs]
    ctx = build_loaded_playlist_context(
        dirid=77,
        tid=7700,
        title="置换验证歌单",
        declared_total=16,
        tracks=tracks,
        ordered_natives=list(natives),
        ordered_profiles=list(profiles),
        provider_key="mock",
        native_cache_hits=16,
        ai_cache_hits=16,
        saved_state=None,
    )
    order = list(range(15, -1, -1))
    reordered_tracks = [tracks[i] for i in order]
    refresh_context_after_apply(ctx, reordered_tracks, order)

    expected_sim = compute_fusion_similarity_matrix(ctx.natives, ctx.profiles)
    assert np.allclose(ctx.sim, expected_sim, atol=1e-12)


def test_sort_42_matrix_determinism_and_locked_invariants() -> None:
    """Confirm 10/20/40 x 7 modes x loop_closure all preserve permutation, locks, and determinism."""
    for n in (10, 20, 40):
        songs, natives, profiles = _make_synthetic_dataset(n, seed=42, dim=64)
        sim = compute_fusion_similarity_matrix(natives, profiles)
        ctx = LoadedPlaylistContext(
            dirid=1,
            tid=1,
            title="MatrixCheck",
            declared_total=n,
            tracks=[TrackMeta.from_song(s) for s in songs],
            natives=natives,
            profiles=profiles,
            sim=sim,
            provider_key="mock",
            native_cache_hits=n,
            ai_cache_hits=n,
            anchor_song_ids=list(range(3, n + 1)),
        )
        for mode, loop in itertools.product(SortMode, [False, True]):
            kw = {
                "mode": mode,
                "loop_closure": loop,
                "locked_positions": {n - 1: n - 1},
                "shuffle_seed": 42,
            }
            res1 = sort_playlist(
                natives, profiles, precomputed_sim=sim, anchor_song_ids=ctx.anchor_song_ids, **kw
            )
            res2 = get_or_compute_sort(ctx, **kw)
            assert sorted(res1.ordered_indices) == list(range(n))
            assert res1.ordered_indices[-1] == n - 1
            assert res1.ordered_indices == res2.ordered_indices


@pytest.mark.asyncio
async def test_web_routes_concurrent_load_coalesces_and_cleans_cancelled_progress(
    tmp_path: Path,
) -> None:
    """Two concurrent cloud loads with overlapping songs coalesce native fetches, and cancelling
    one waiter leaves neither the sibling load broken nor `has_active_work()` stuck busy.
    """
    from qqmusic_api import Credential

    from qqmusic_smart_sorter.web.routes.playlists import build_playlists_router
    from qqmusic_smart_sorter.web.schemas import LoadPlaylistRequest
    from qqmusic_smart_sorter.web.state import StudioState

    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    state = StudioState(settings, env_path=tmp_path / ".env")
    cred = Credential(musicid=88801, musickey="fake_key", encrypt_uin="oK888", login_type=2)

    class _MemStore:
        def load(self):
            return cred

        def save(self, _c):
            return None

        def delete(self):
            return True

        def backend_description(self):
            return "mem"

    state.make_store = lambda: _MemStore()  # type: ignore[method-assign]
    songs, natives, _ = _make_synthetic_dataset(3, dim=8)
    with SongCacheDB(state.db_path) as db:
        db.activate(88801)
        db.save_playlist_catalog([(10, 1001, "单A", 3, 100), (20, 1002, "单B", 3, 100)])

    fetch_started = asyncio.Event()
    fetch_release = asyncio.Event()
    fetch_calls: list[int] = []

    class _FakeClient:
        async def get_playlist_all_songs(self, *, songlist_id: int, dirid: int):
            return SimpleNamespace(total=3), list(songs)

        async def fetch_song_native_features(
            self, song, *, include_related_playlists=True, include_lyric=True
        ):
            fetch_calls.append(song.id)
            if song.id == 1:
                fetch_started.set()
                await fetch_release.wait()
            return natives[song.id - 1]

    fake_client = _FakeClient()

    async def _get_client(*, force_fresh: bool = False):
        return fake_client

    state.get_client = _get_client  # type: ignore[method-assign]

    router = build_playlists_router(state)
    load_endpoint = next(
        route.endpoint
        for route in router.routes
        if getattr(route, "path", "") == "/api/playlists/{dirid}/load"
    )

    task_a = asyncio.create_task(load_endpoint(10, LoadPlaylistRequest(
        force_cloud=True, catalog_version=state.page_version(state.begin_session(), 10, 1001))))
    task_b = asyncio.create_task(load_endpoint(20, LoadPlaylistRequest(
        force_cloud=True, catalog_version=state.page_version(state.begin_session(), 20, 1002))))

    await fetch_started.wait()
    await asyncio.sleep(0.01)

    # Cancel playlist 10 mid-fetch; playlist 20 must still succeed and fetch each song only ONCE.
    task_a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_a

    fetch_release.set()
    resp_b = await task_b
    assert resp_b["count"] == 3
    assert len(fetch_calls) == 3  # Overlapping 3 songs fetched once across both playlists
    assert state.progress[10].stage == "error"
    assert state.progress[20].stage == "done"
    assert state.has_active_work() is False
