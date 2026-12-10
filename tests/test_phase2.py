"""Unit tests for Phase 2 features: position locking, tuned shuffle/blocks, and Web UI API."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qqmusic_smart_sorter.config import Settings, SortMode
from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.sorting import sort_playlist
from qqmusic_smart_sorter.web import create_web_app
from qqmusic_smart_sorter.workflow import parse_lock_specs


def _make_majority_artist_playlist() -> tuple[list[SongNativeFeatures], list[SongMusicProfile]]:
    """Simulate a 16-track playlist where 9/16 tracks belong to one dominant artist (like Jay Chou)."""
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []
    for i in range(16):
        is_dominant = i < 9
        singer = "周杰伦" if is_dominant else f"其他歌手{i}"
        energy = 4.0 + (i % 5) * 1.1
        valence = 3.0 + ((i * 2) % 6)
        natives.append(
            SongNativeFeatures(
                song_id=100 + i,
                title=f"歌曲{i + 1}",
                singers=[singer],
                bpm=70 + (i % 4) * 12,
                genre="Pop" if i < 12 else "Rock",
                language="国语",
                pub_time=f"{2005 + (i % 15)}-01-01",
            )
        )
        profiles.append(
            SongMusicProfile(
                song_id=100 + i,
                primary_genre="华语流行" if i < 12 else "流行摇滚",
                sub_genre="抒情流行" if i % 2 == 0 else "节奏流行",
                energy=energy,
                valence=valence,
                tempo_feel=energy * 0.9,
                acousticness=9.0 - energy * 0.6,
                vibe_summary=f"测试听感描述 {i}",
                embedding=[
                    1.0 if i < 6 else 0.2,
                    1.0 if 6 <= i < 12 else 0.2,
                    1.0 if i >= 12 else 0.1,
                    energy / 10.0,
                ],
            )
        )
    return natives, profiles


def test_parse_lock_specs() -> None:
    assert parse_lock_specs(["1", "14:2"], 16) == {0: 0, 13: 1}
    with pytest.raises(ValueError):
        parse_lock_specs(["0:1"], 16)
    with pytest.raises(ValueError):
        parse_lock_specs(["1:17"], 16)


def test_position_locking_honored_across_all_modes() -> None:
    natives, profiles = _make_majority_artist_playlist()
    locks = {15: 0, 0: 15, 7: 4}  # Pin orig #16 to #1, orig #1 to #16, orig #8 to #5

    for mode in (
        SortMode.SMOOTH_FLOW,
        SortMode.STYLE_BLOCKS,
        SortMode.MOOD_ARC,
        SortMode.ACTIVE_TO_CALM,
        SortMode.CALM_TO_ACTIVE,
        SortMode.SMART_SHUFFLE,
    ):
        res = sort_playlist(
            natives,
            profiles,
            mode=mode,
            shuffle_seed=42,
            locked_positions=locks,
        )
        assert sorted(res.ordered_indices) == list(range(16))
        for orig_idx, target_slot in locks.items():
            assert res.ordered_indices[target_slot] == orig_idx, f"Lock broken in {mode}"
        assert len(res.seams_after) == 15


def test_smart_shuffle_prevents_tail_clumping_for_majority_artist() -> None:
    natives, profiles = _make_majority_artist_playlist()
    res = sort_playlist(natives, profiles, mode=SortMode.SMART_SHUFFLE, shuffle_seed=42)
    singers = [natives[i].singers[0] for i in res.ordered_indices]

    # Compute max consecutive streak of the dominant 9/16 artist
    max_streak = 0
    cur_streak = 0
    for s in singers:
        if s == "周杰伦":
            cur_streak += 1
            max_streak = max(max_streak, cur_streak)
        else:
            cur_streak = 0

    # With 9/16 dominant tracks and 7 non-dominant tracks, theoretical minimum streak is 2
    # (vs old greedy version clumping 6 in a row at the tail)
    assert max_streak <= 3


def test_style_blocks_produces_balanced_blocks() -> None:
    natives, profiles = _make_majority_artist_playlist()
    res = sort_playlist(natives, profiles, mode=SortMode.STYLE_BLOCKS)
    assert res.block_labels is not None
    unique_blocks = set(res.block_labels)
    assert len(unique_blocks) >= 2
    max_block = max(res.block_labels.count(b) for b in unique_blocks)
    # Complete-linkage balancing avoids dumping 14/16 tracks into one giant cluster
    assert max_block <= 11


def test_web_app_serves_ui_and_safe_status(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        GEMINI_API_KEY="secret-test-key-must-never-leak",
    )
    app = create_web_app(settings)
    client = TestClient(app)

    # 1) Index HTML loads cleanly
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "QQmusic-Smart-Sorter" in r_index.text

    # 2) /api/status never leaks raw API keys
    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert "secret-test-key-must-never-leak" not in r_status.text
    payload = r_status.json()
    assert payload["gemini_model"] == "gemini-4-neon"
    assert payload["has_gemini_key"] is True
    assert len(payload["modes"]) == 7

    # 3) /api/snapshots works on empty dir
    r_snaps = client.get("/api/snapshots")
    assert r_snaps.status_code == 200
    assert r_snaps.json()["snapshots"] == []

    # 4) /api/cache/songs & DELETE /api/cache/songs/{id} work cleanly
    from qqmusic_smart_sorter.storage import SongCacheDB

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.upsert_native(
            [
                SongNativeFeatures(
                    song_id=4962983,
                    title="搁浅",
                    singers=["周杰伦"],
                    album="周杰伦 2004 无与伦比 演唱会 Live CD",
                ),
                SongNativeFeatures(
                    song_id=566464107,
                    title="烟火里的尘埃",
                    singers=["黄霄雲"],
                    album="烟火里的尘埃 (原唱: 华晨宇)",
                ),
            ]
        )

    r_cache = client.get("/api/cache/songs")
    assert r_cache.status_code == 200
    songs_data = r_cache.json()["songs"]
    assert len(songs_data) == 2
    by_id = {s["song_id"]: s for s in songs_data}
    assert by_id[4962983]["version_type"] == "live_original"
    assert by_id[566464107]["version_type"] == "cover"

    r_live = client.get("/api/cache/songs?version=live")
    assert len(r_live.json()["songs"]) == 1

    r_del = client.delete("/api/cache/songs/4962983")
    assert r_del.status_code == 200 and r_del.json()["ok"] is True
    assert len(client.get("/api/cache/songs").json()["songs"]) == 1


def test_detect_song_version_real_qqmusic_patterns() -> None:
    from qqmusic_smart_sorter.qqmusic import detect_song_version

    assert detect_song_version("搁浅", album="周杰伦 2004 无与伦比 演唱会 Live CD")[0] == "live_original"
    assert detect_song_version("是你", album="天赐的声音第四季 第5期")[0] == "live"
    assert detect_song_version("是你", album="天赐的声音第四季 第5期", ai_detected_version="live_cover")[0] == "live_cover"
    assert (
        detect_song_version(
            "江南 (Live)",
            album="音乐节 (原唱: 林俊杰)",
            singers=["林俊杰", "嘉宾歌手"],
        )[0]
        == "live_collab"
    )
    assert detect_song_version("Talking to the Moon", album="Talking to the Moon (Cover)")[0] == "cover"
    assert detect_song_version("烟火里的尘埃", album="烟火里的尘埃 (原唱: 华晨宇)")[0] == "cover"
    # Canonical original track inside a "Remixes" single EP MUST remain original
    assert detect_song_version("TiK ToK", album="TiK-Tok - Remixes")[0] == "original"
    # Actual remix track with Remix in title/subtitle IS remix
    assert detect_song_version("TiK ToK (Fred Falke Club Remix)", album="TiK-Tok - Remixes")[0] == "remix"
    assert detect_song_version("晴天", album="叶惠美", is_original=1)[0] == "original"
    assert detect_song_version("晴天", album="叶惠美", is_original=0)[0] == "original"
    assert detect_song_version("某歌曲 (翻唱版)", album="单曲", is_original=0)[0] == "cover"
    assert detect_song_version("晴天 (伴奏)", album="叶惠美")[0] == "instrumental"
    assert detect_song_version("晴天 (不插电)", album="叶惠美")[0] == "acoustic"


def test_sqlite_playlist_catalog_and_tracks_cache(tmp_path: Path) -> None:
    from qqmusic_smart_sorter.storage import SongCacheDB

    with SongCacheDB(tmp_path / "cache.db") as db:
        assert db.load_playlist_catalog() == []
        db.save_playlist_catalog([(53, 9815857819, "37", 16, 1796827323), (54, 999999, "38", 22, 1796835335)])
        cat = db.load_playlist_catalog()
        assert [(c.dirid, c.tid, c.title, c.songnum, c.cloud_update_time) for c in cat] == [
            (53, 9815857819, "37", 16, 1796827323),
            (54, 999999, "38", 22, 1796835335),
        ]

        tracks_payload = [
            {
                "song_id": 1001,
                "song_type": 0,
                "song_mid": "mid1001",
                "title": "晴天",
                "subtitle": "",
                "singers": ["周杰伦"],
                "album": "叶惠美",
                "cover_url": "https://y.gtimg.cn/music/photo_new/T002R150x150M000abc.jpg",
                "ov": 0,
            }
        ]
        db.save_playlist_tracks_cache(
            dirid=53,
            tid=9815857819,
            title="37",
            declared_total=1,
            tracks=tracks_payload,
            cloud_update_time=1796827323,
        )
        loaded = db.load_playlist_tracks_cache(53)
        assert loaded is not None
        assert loaded.title == "37"
        assert loaded.declared_total == 1
        assert loaded.cloud_update_time == 1796827323
        assert loaded.tracks[0]["song_id"] == 1001
        assert 53 in db.load_all_playlist_tracks_cache()

        db.invalidate_playlist_tracks_cache(53)
        assert db.load_playlist_tracks_cache(53) is None


def test_web_instant_local_cache_without_network(tmp_path: Path) -> None:
    from qqmusic_smart_sorter.config import AIProviderMode
    from qqmusic_smart_sorter.storage import SongCacheDB

    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    settings.ensure_local_dirs()

    natives = [
        SongNativeFeatures(
            song_id=201,
            song_mid="mid201",
            title="晴天",
            singers=["周杰伦"],
            album="叶惠美",
            cover_url="https://example.test/cover201.jpg",
            bpm=68,
            genre="Pop",
            language="国语",
        ),
        SongNativeFeatures(
            song_id=202,
            song_mid="mid202",
            title="七里香",
            singers=["周杰伦"],
            album="七里香",
            cover_url="https://example.test/cover202.jpg",
            bpm=76,
            genre="Pop",
            language="国语",
        ),
    ]
    profiles = [
        SongMusicProfile(
            song_id=201,
            primary_genre="华语流行",
            sub_genre="校园抒情",
            energy=4.2,
            valence=4.8,
            tempo_feel=4.0,
            acousticness=7.5,
            vibe_summary="经典校园民谣流行",
            embedding=[0.9, 0.2, 0.1],
        ),
        SongMusicProfile(
            song_id=202,
            primary_genre="华语流行",
            sub_genre="浪漫抒情",
            energy=4.8,
            valence=7.2,
            tempo_feel=4.6,
            acousticness=6.8,
            vibe_summary="夏日温暖情歌",
            embedding=[0.85, 0.3, 0.15],
        ),
    ]

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_catalog([(53, 9815857819, "37", 2)])
        db.save_playlist_tracks_cache(
            dirid=53,
            tid=9815857819,
            title="37",
            declared_total=2,
            tracks=[
                {
                    "song_id": n.song_id,
                    "song_type": 0,
                    "song_mid": n.song_mid,
                    "title": n.title,
                    "subtitle": "",
                    "singers": n.singers,
                    "album": n.album,
                    "cover_url": n.cover_url,
                    "ov": 0,
                }
                for n in natives
            ],
        )
        db.upsert_native(natives)
        db.upsert_profiles(profiles, "native_only:v1")

    app = create_web_app(settings)
    with TestClient(app) as client:
        # 1) /api/playlists hits SQLite catalog with zero network calls
        r_pl = client.get("/api/playlists")
        assert r_pl.status_code == 200
        pl_data = r_pl.json()
        assert pl_data["from_cache"] is True
        assert len(pl_data["playlists"]) == 1
        assert pl_data["playlists"][0]["title"] == "37"

        # 2) First load of dirid=53 hits SQLite cache with zero network calls
        r_load1 = client.post("/api/playlists/53/load", json={"provider": "native_only"})
        assert r_load1.status_code == 200
        d1 = r_load1.json()
        assert d1["load_source"] == "sqlite"
        assert d1["count"] == 2
        assert len(d1["mosaic_covers"]) == 2

        # 3) Second load hits in-memory cache immediately
        r_load2 = client.post("/api/playlists/53/load", json={"provider": "native_only"})
        assert r_load2.status_code == 200
        assert r_load2.json()["load_source"] == "memory"

        # 4) Preview & compare work seamlessly on cached context
        r_cmp = client.post("/api/playlists/53/compare", json={})
        assert r_cmp.status_code == 200
        assert len(r_cmp.json()["comparisons"]) == 6

        # 5) Custom drag-and-drop evaluation recalculates order & rejects invalid permutations
        r_custom = client.post(
            "/api/playlists/53/evaluate_custom",
            json={"ordered_indices": [1, 0], "base_mode": "smooth_flow"},
        )
        assert r_custom.status_code == 200
        cdata = r_custom.json()
        assert cdata["is_custom_order"] is True
        assert cdata["ordered_indices"] == [1, 0]
        assert len(cdata["seams_after"]) == 1

        r_bad = client.post(
            "/api/playlists/53/evaluate_custom",
            json={"ordered_indices": [0, 0], "base_mode": "smooth_flow"},
        )
        assert r_bad.status_code == 400


def test_sort_proof_endpoint_detects_metrics_cases_and_cross_album_duplicates(tmp_path: Path) -> None:
    from qqmusic_smart_sorter.config import AIProviderMode
    from qqmusic_smart_sorter.storage import SongCacheDB

    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    settings.ensure_local_dirs()

    natives = [
        SongNativeFeatures(
            song_id=301,
            title="晴天",
            singers=["周杰伦"],
            album="叶惠美",
            bpm=68,
            genre="Pop",
            language="国语",
            pub_time="2003-07-31",
            similar_song_ids=[303],
            related_playlist_titles=["华语经典怀旧"],
        ),
        SongNativeFeatures(
            song_id=305,
            title="Hardstyle Rave",
            singers=["DJ X"],
            album="Club Night",
            bpm=160,
            genre="Electronic",
            language="英语",
            pub_time="2023-06-01",
            similar_song_ids=[],
            related_playlist_titles=["电音蹦迪"],
        ),
        SongNativeFeatures(
            song_id=302,
            title="晴天 (Live)",
            singers=["周杰伦"],
            album="无与伦比演唱会",
            bpm=70,
            genre="Pop",
            language="国语",
            pub_time="2005-01-21",
            similar_song_ids=[301],
            related_playlist_titles=["华语经典怀旧"],
        ),
        SongNativeFeatures(
            song_id=303,
            title="七里香",
            singers=["周杰伦"],
            album="七里香",
            bpm=74,
            genre="Pop",
            language="国语",
            pub_time="2004-08-03",
            similar_song_ids=[301, 304],
            related_playlist_titles=["华语经典怀旧"],
        ),
        SongNativeFeatures(
            song_id=304,
            title="夜曲",
            singers=["周杰伦"],
            album="十一月的萧邦",
            bpm=78,
            genre="Pop",
            language="国语",
            pub_time="2005-11-01",
            similar_song_ids=[303],
            related_playlist_titles=["华语经典怀旧"],
        ),
    ]
    profiles = [
        SongMusicProfile(
            song_id=301,
            primary_genre="华语流行",
            sub_genre="校园抒情",
            energy=4.0,
            valence=4.5,
            tempo_feel=4.0,
            acousticness=7.5,
            embedding=[1.0, 0.0, 0.0],
        ),
        SongMusicProfile(
            song_id=305,
            primary_genre="欧美电音",
            sub_genre="硬核舞曲",
            energy=9.6,
            valence=8.5,
            tempo_feel=9.5,
            acousticness=0.5,
            embedding=[0.0, 0.0, 1.0],
        ),
        SongMusicProfile(
            song_id=302,
            primary_genre="华语流行",
            sub_genre="现场抒情",
            energy=4.5,
            valence=4.8,
            tempo_feel=4.2,
            acousticness=6.5,
            detected_version="live_original",
            embedding=[0.96, 0.05, 0.0],
        ),
        SongMusicProfile(
            song_id=303,
            primary_genre="华语流行",
            sub_genre="浪漫抒情",
            energy=4.4,
            valence=6.5,
            tempo_feel=4.5,
            acousticness=7.0,
            embedding=[0.95, 0.1, 0.0],
        ),
        SongMusicProfile(
            song_id=304,
            primary_genre="华语流行",
            sub_genre="暗色抒情",
            energy=4.8,
            valence=3.2,
            tempo_feel=5.0,
            acousticness=6.0,
            embedding=[0.92, 0.15, 0.0],
        ),
    ]

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_catalog([(99, 99001, "ProofTest", len(natives), 1700000000)])
        db.save_playlist_tracks_cache(
            dirid=99,
            tid=99001,
            title="ProofTest",
            declared_total=len(natives),
            tracks=[
                {
                    "song_id": n.song_id,
                    "song_type": 0,
                    "song_mid": f"m{n.song_id}",
                    "title": n.title,
                    "subtitle": "",
                    "singers": n.singers,
                    "album": n.album,
                    "cover_url": "",
                    "ov": 0,
                }
                for n in natives
            ],
            cloud_update_time=1700000000,
        )
        db.upsert_native(natives)
        db.upsert_profiles(profiles, "native_only:v1")

    app = create_web_app(settings)
    with TestClient(app) as client:
        r_load = client.post("/api/playlists/99/load", json={"provider": "native_only"})
        assert r_load.status_code == 200

        r_prev = client.post(
            "/api/playlists/99/preview",
            json={"mode": "smooth_flow", "loop_closure": False},
        )
        assert r_prev.status_code == 200
        preview = r_prev.json()

        # Legacy preachy /health endpoint is removed (ADR-020)
        assert client.get("/api/playlists/99/health").status_code == 404

        r_proof = client.post(
            "/api/playlists/99/proof",
            json={
                "mode": preview["mode"],
                "ordered_indices": preview["ordered_indices"],
                "loop_closure": False,
            },
        )
        assert r_proof.status_code == 200
        p = r_proof.json()
        assert "health_grade" not in p
        assert p["metrics"]["energy_hard_jumps"]["before"] == 2
        assert p["metrics"]["energy_hard_jumps"]["after"] <= 1
        assert p["metrics"]["language_switches"]["before"] == 2
        assert p["metrics"]["language_switches"]["after"] <= 1
        assert p["metrics"]["official_graph_hits"]["after"] > p["metrics"]["official_graph_hits"]["before"]
        assert len(p["jarring_cases"]) >= 2
        # Cross-album same-title duplicate (`晴天` vs `晴天 (Live)`) neutrally surfaced
        assert len(p["cross_album_duplicates"]) == 1
        assert p["cross_album_duplicates"][0]["same_artist"] is True



