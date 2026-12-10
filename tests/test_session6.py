"""Session 6 tests: Non-circular empirical sort proof (Direction B / ADR-020)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qqmusic_smart_sorter.config import AIProviderMode, Settings, SortMode
from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services import (
    TrackMeta,
    build_sort_proof_report,
    octave_aware_bpm_gap,
)
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web import create_web_app


def _make_sample_tracks() -> tuple[list[TrackMeta], list[SongNativeFeatures], list[SongMusicProfile]]:
    """Create 8 interleaved tracks (4 calm Mandarin ballads alternated with 4 high-energy English rock/EDM)."""
    raw = [
        # id, title, singer, album, bpm, lang, pub, genre, sub, e, v, sim_ids, rel_pls, emb
        (1, "夜色慢歌A", ["陈慢"], "晚风集", 70, "国语", "2008-05-01", "华语抒情", "钢琴慢歌", 2.4, 3.2, [3, 5], ["深夜疗愈"], [1.0, 0.0, 0.0]),
        (2, "Thunder Rock A", ["Volt Band"], "High Voltage", 142, "英语", "2022-03-10", "欧美摇滚", "硬摇滚", 8.9, 7.6, [4, 6], ["燃系运动"], [0.0, 1.0, 0.0]),
        (3, "夜色慢歌B", ["林静"], "微光", 72, "国语", "2009-10-12", "华语抒情", "民谣抒情", 2.8, 3.6, [1, 5], ["深夜疗愈"], [0.97, 0.04, 0.0]),
        (4, "Neon Pulse B", ["Pulse DJ"], "Club 24", 138, "英语", "2023-07-01", "欧美电音", "节奏舞曲", 9.1, 8.2, [2, 6], ["燃系运动"], [0.02, 0.98, 0.0]),
        (5, "夜色慢歌C", ["苏柔"], "雨夜", 69, "国语", "2010-02-14", "华语抒情", "原声抒情", 2.6, 3.4, [1, 3, 7], ["深夜疗愈"], [0.95, 0.05, 0.0]),
        (6, "Turbo Beat C", ["Hyper X"], "Rush Hour", 144, "英语", "2021-11-20", "欧美电音", "高能电音", 8.7, 7.9, [2, 4, 8], ["燃系运动"], [0.04, 0.96, 0.0]),
        (7, "夜色慢歌D", ["周暖"], "归途", 74, "国语", "2011-08-08", "华语抒情", "吉他抒情", 3.0, 4.0, [5], ["深夜疗愈"], [0.94, 0.08, 0.0]),
        (8, "Electric Sky D", ["Skyline"], "Festival", 140, "英语", "2024-01-15", "欧美摇滚", "流行摇滚", 8.5, 8.0, [6], ["燃系运动"], [0.05, 0.95, 0.0]),
    ]
    tracks: list[TrackMeta] = []
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []
    for sid, title, singers, album, bpm, lang, pub, g, sub, e, v, sids, rpls, emb in raw:
        tracks.append(
            TrackMeta(
                song_id=sid,
                song_type=0,
                song_mid=f"mid_{sid}",
                title=title,
                singers=tuple(singers),
                album=album,
                cover_url=f"https://example.com/{sid}.jpg",
            )
        )
        natives.append(
            SongNativeFeatures(
                song_id=sid,
                song_mid=f"mid_{sid}",
                title=title,
                singers=singers,
                album=album,
                bpm=bpm,
                language=lang,
                pub_time=pub,
                similar_song_ids=sids,
                related_playlist_titles=rpls,
            )
        )
        profiles.append(
            SongMusicProfile(
                song_id=sid,
                primary_genre=g,
                sub_genre=sub,
                energy=e,
                valence=v,
                tempo_feel=e,
                acousticness=10.0 - e,
                embedding=emb,
            )
        )
    return tracks, natives, profiles


def test_octave_aware_bpm_gap_handles_half_and_double_time() -> None:
    assert octave_aware_bpm_gap(70, 140) == 0
    assert octave_aware_bpm_gap(72, 140) == 4
    assert octave_aware_bpm_gap(120, 128) == 8
    assert octave_aware_bpm_gap(0, 120) is None
    assert octave_aware_bpm_gap(30, 120) is None
    assert octave_aware_bpm_gap(260, 120) is None


def test_sort_proof_proves_dramatic_objective_improvement_and_separates_top3() -> None:
    tracks, natives, profiles = _make_sample_tracks()
    sim = compute_fusion_similarity_matrix(natives, profiles)
    res = sort_playlist(natives, profiles, mode=SortMode.SMOOTH_FLOW, precomputed_sim=sim, loop_closure=False)

    report = build_sort_proof_report(
        dirid=77,
        title="混搭测试歌单",
        mode_value=SortMode.SMOOTH_FLOW.value,
        mode_label="丝滑渐变流",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=sim,
        ordered_indices=res.ordered_indices,
        loop_closure=False,
    )

    assert report["order_changed"] is True
    assert report["cross_album_duplicates"] == []  # Zero presence when clean!
    assert "health_grade" not in report
    assert "non_original_tracks" not in report

    m = report["metrics"]
    # Before: every adjacent transition jumped ~6 energy & switched language & had 0 graph hits
    assert m["energy_hard_jumps"]["before"] == 7
    assert m["energy_hard_jumps"]["after"] <= 1
    assert m["energy_hard_jumps"]["avg_step_after"] < m["energy_hard_jumps"]["avg_step_before"] * 0.35

    assert m["language_switches"]["before"] == 7
    assert m["language_switches"]["after"] == 1
    assert m["language_switches"]["single_language"] is False

    assert m["official_graph_hits"]["has_graph_data"] is True
    assert m["official_graph_hits"]["before"] == 0
    assert m["official_graph_hits"]["after"] >= 5
    assert m["official_graph_hits"]["direct_after"] >= 4

    assert m["release_era_span"]["available"] is True
    assert m["release_era_span"]["after_avg"] < m["release_era_span"]["before_avg"]

    # Top 3 jarring original transitions are non-overlapping and separated after sorting
    cases = report["jarring_cases"]
    assert len(cases) == 3
    used_orig_edges = set()
    for c in cases:
        assert c["resolution_status"] == "separated"
        assert c["still_adjacent"] is False
        assert c["new_gap"] >= 2
        assert c["before_transition"]["energy_diff"] >= 5.0
        assert c["before_transition"]["language_switch"] is True
        assert c["before_transition"]["contrast_tags"]
        # After contexts populated
        assert c["track_a_after"]["prev_neighbor"] or c["track_a_after"]["next_neighbor"]
        assert c["track_b_after"]["prev_neighbor"] or c["track_b_after"]["next_neighbor"]
        used_orig_edges.add((c["orig_pos_a"], c["orig_pos_b"]))
    assert len(used_orig_edges) == 3


def test_sort_proof_handles_already_optimal_order_and_loop_wrap_honestly() -> None:
    tracks, natives, profiles = _make_sample_tracks()
    # Arrange cleanly in clustered order already
    clean_perm = [0, 2, 4, 6, 1, 3, 5, 7]
    tracks_c = [tracks[i] for i in clean_perm]
    natives_c = [natives[i] for i in clean_perm]
    profiles_c = [profiles[i] for i in clean_perm]
    sim = compute_fusion_similarity_matrix(natives_c, profiles_c)

    report = build_sort_proof_report(
        dirid=78,
        title="已排好歌单",
        mode_value=SortMode.SMOOTH_FLOW.value,
        mode_label="丝滑渐变流",
        tracks=tracks_c,
        natives=natives_c,
        profiles=profiles_c,
        sim=sim,
        ordered_indices=list(range(len(tracks_c))),
        loop_closure=True,
    )

    assert report["order_changed"] is False
    assert "与排前一致" in report["headline"]
    assert report["metrics"]["loop_seam"] is not None
    assert report["metrics"]["loop_seam"]["enabled"] is True
    for c in report["jarring_cases"]:
        assert c["resolution_status"] == "unchanged_order"


def test_sort_proof_edge_cases_and_cross_album_duplicate_rules() -> None:
    # Single-track playlist + missing BPM/era/graph should not divide by zero
    t1 = TrackMeta(song_id=1, song_type=0, song_mid="m1", title="唯一曲", singers=("A",), album="专辑1")
    n1 = SongNativeFeatures(song_id=1, title="唯一曲", singers=["A"], album="专辑1")
    p1 = SongMusicProfile(song_id=1, primary_genre="流行", energy=5.0, valence=5.0)
    sim1 = compute_fusion_similarity_matrix([n1], [p1])
    rep1 = build_sort_proof_report(
        dirid=1,
        title="单曲歌单",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=[t1],
        natives=[n1],
        profiles=[p1],
        sim=sim1,
        ordered_indices=[0],
    )
    assert rep1["metrics"]["total_pairs"] == 0
    assert rep1["metrics"]["official_bpm_span"]["available"] is False
    assert rep1["metrics"]["loop_seam"] is None
    assert rep1["jarring_cases"] == []
    assert rep1["cross_album_duplicates"] == []

    # Invalid permutation raises ValueError
    with pytest.raises(ValueError):
        build_sort_proof_report(
            dirid=1,
            title="非法顺序",
            mode_value="smooth_flow",
            mode_label="丝滑渐变流",
            tracks=[t1],
            natives=[n1],
            profiles=[p1],
            sim=sim1,
            ordered_indices=[0, 0],
        )

    # Same song_id repeated is NOT flagged as cross-album duplicate; distinct song_ids with same normalized title ARE
    t2_same_id = TrackMeta(song_id=1, song_type=0, song_mid="m1", title="唯一曲", singers=("A",), album="专辑1")
    t3_cross = TrackMeta(
        song_id=2,
        song_type=0,
        song_mid="m2",
        title="唯一曲 (精选版)",
        singers=("A",),
        album="精选合集",
    )
    t4_other_artist = TrackMeta(
        song_id=3,
        song_type=0,
        song_mid="m3",
        title="远方",
        singers=("歌手甲",),
        album="甲专",
    )
    t5_other_artist = TrackMeta(
        song_id=4,
        song_type=0,
        song_mid="m4",
        title="远方 (Live)",
        singers=("歌手乙",),
        album="现场辑",
    )
    all_t = [t1, t2_same_id, t3_cross, t4_other_artist, t5_other_artist]
    all_n = [
        SongNativeFeatures(song_id=t.song_id, title=t.title, singers=list(t.singers), album=t.album, language="国语")
        for t in all_t
    ]
    all_p = [SongMusicProfile(song_id=t.song_id, primary_genre="华语流行", energy=5.0, valence=5.0) for t in all_t]
    sim5 = compute_fusion_similarity_matrix(all_n, all_p)
    rep5 = build_sort_proof_report(
        dirid=2,
        title="跨专辑去重测",
        mode_value="smooth_flow",
        mode_label="丝滑渐变流",
        tracks=all_t,
        natives=all_n,
        profiles=all_p,
        sim=sim5,
        ordered_indices=[0, 1, 2, 3, 4],
    )
    dups = rep5["cross_album_duplicates"]
    assert len(dups) == 2
    # Same-artist cross-album duplicate sorted first!
    assert dups[0]["same_artist"] is True
    assert dups[0]["normalized_title"] == "唯一曲"
    assert dups[1]["same_artist"] is False
    assert dups[1]["normalized_title"] == "远方"
    assert rep5["metrics"]["language_switches"]["single_language"] is True


def test_web_proof_route_supports_mode_fallback_and_rejects_bad_permutation(tmp_path: Path) -> None:
    tracks, natives, profiles = _make_sample_tracks()
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    settings.ensure_local_dirs()

    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_catalog([(88, 88001, "WebProof", len(tracks), 1700000000)])
        db.save_playlist_tracks_cache(
            dirid=88,
            tid=88001,
            title="WebProof",
            declared_total=len(tracks),
            tracks=[t.to_dict() for t in tracks],
            cloud_update_time=1700000000,
        )
        db.upsert_native(natives)
        db.upsert_profiles(profiles, "native_only:v1")

    app = create_web_app(settings)
    with TestClient(app) as client:
        # Unloaded playlist -> 404
        assert client.post("/api/playlists/88/proof", json={"mode": "smooth_flow"}).status_code == 404

        assert client.post("/api/playlists/88/load", json={"provider": "native_only"}).status_code == 200

        # Calling /proof without explicit ordered_indices computes via mode seamlessly
        r_auto = client.post("/api/playlists/88/proof", json={"mode": "smooth_flow"})
        assert r_auto.status_code == 200
        data_auto = r_auto.json()
        assert data_auto["order_changed"] is True
        assert data_auto["metrics"]["energy_hard_jumps"]["after"] < data_auto["metrics"]["energy_hard_jumps"]["before"]

        # Calling /proof with custom order marks is_custom_order and reflects exact permutation
        r_custom = client.post(
            "/api/playlists/88/proof",
            json={
                "mode": "smooth_flow",
                "ordered_indices": [0, 2, 4, 6, 1, 3, 5, 7],
                "is_custom_order": True,
                "loop_closure": True,
            },
        )
        assert r_custom.status_code == 200
        data_custom = r_custom.json()
        assert data_custom["is_custom_order"] is True
        assert "已手动微调" in data_custom["mode_label"]
        assert data_custom["loop_closure"] is True

        # Bad permutation -> 400
        r_bad = client.post(
            "/api/playlists/88/proof",
            json={"mode": "smooth_flow", "ordered_indices": [0, 0, 1]},
        )
        assert r_bad.status_code == 400


def test_privacy_audit_script_passes_on_repository() -> None:
    import importlib.util

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "audit_privacy.py"
    spec = importlib.util.spec_from_file_location("audit_privacy", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    findings = mod.audit_repository(script_path.parent.parent)
    assert findings == [], f"Unexpected privacy findings: {findings}"


def test_web_status_degrades_gracefully_when_keyring_unavailable(tmp_path: Path) -> None:
    from keyring.errors import NoKeyringError

    from qqmusic_smart_sorter.auth import KeyringCredentialStore

    class _FailingKeyring:
        def get_password(self, service_name: str, username: str) -> str | None:
            raise NoKeyringError("No recommended backend was available.")

        def set_password(self, service_name: str, username: str, password: str) -> None:
            raise NoKeyringError("No recommended backend was available.")

        def delete_password(self, service_name: str, username: str) -> None:
            raise NoKeyringError("No recommended backend was available.")

    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    settings.ensure_local_dirs()
    app = create_web_app(settings)
    app.state.studio.make_store = lambda: KeyringCredentialStore(backend=_FailingKeyring())

    with TestClient(app) as client:
        r = client.get("/api/status")
        assert r.status_code == 200
        body = r.json()
        assert body["auth"]["logged_in"] is False


