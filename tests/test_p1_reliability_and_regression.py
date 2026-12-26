"""Comprehensive P1 reliability, incremental insert, restore diff, upgrade/rollback, and 42-matrix regressions."""

from __future__ import annotations

import asyncio
import itertools
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest
from fixtures_offline import StudioClient as TestClient
from qqmusic_api import Credential
from rich.text import Text
from test_phase26 import _FakeCloudClient, _make_fake_song, _seed_playlist_db
from typer.testing import CliRunner

from qqmusic_smart_sorter.cli import app as cli_app
from qqmusic_smart_sorter.config import Settings, SortMode
from qqmusic_smart_sorter.providers.base import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.qqmusic.client import PlaylistSafetyError
from qqmusic_smart_sorter.services.demo_sandbox import DEMO_NEW_SONGS_DIRID
from qqmusic_smart_sorter.services.models import TrackMeta, compute_baseline_diff, select_playlist
from qqmusic_smart_sorter.services.writeback import restore_order_details
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.storage import (
    PlaylistSnapshot,
    SnapshotManager,
    SnapshotSongEntry,
    SongCacheDB,
)
from qqmusic_smart_sorter.storage.operations import Journal
from qqmusic_smart_sorter.web import create_demo_web_app, create_web_app

BASE = "/api/playlists/54/"


def _make_studio_env(tmp_path: Path, monkeypatch, songs):
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path,
        QMSS_SNAPSHOT_DIR=tmp_path / "backups",
        QMSS_AI_PROVIDER="native_only",
    )
    cloud = _FakeCloudClient(songs)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.state.SafeQQMusicClient", lambda *a, **kw: cloud)
    monkeypatch.setattr(
        "qqmusic_smart_sorter.web.state.KeyringCredentialStore.load",
        lambda _: Credential(musicid=12345, musickey="dummy"),
    )
    _seed_playlist_db(tmp_path / "songs_profile.db", cloud)
    app = create_web_app(settings)
    return settings, cloud, app


def _preview_order(client: TestClient, order: list[int]) -> dict:
    p = client.post(BASE + "evaluate_custom", json={"ordered_indices": order}).json()
    return {k: p[k] for k in ("ordered_indices", "mode", "operation_id")}


# ---------------------------------------------------------------------------
# A. Four Step-6 Verification Handoff Defects
# ---------------------------------------------------------------------------


def test_cli_undo_damaged_and_missing_snapshot_reports_exact_reason(tmp_path: Path, monkeypatch) -> None:
    snap_dir = tmp_path / "snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / "broken_snap.json").write_text("{not-valid-json", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=snap_dir,
        QMSS_AI_PROVIDER="native_only",
    )
    monkeypatch.setattr("qqmusic_smart_sorter.cli.get_settings", lambda: settings)
    runner = CliRunner()

    res_broken = runner.invoke(cli_app, ["undo", "broken_snap"])
    assert res_broken.exit_code == 1
    assert "快照损坏或版本不兼容" in res_broken.output
    assert "API 配置与网络连接" not in res_broken.output

    res_missing = runner.invoke(cli_app, ["undo", "nonexistent_snap"])
    assert res_missing.exit_code == 1
    assert "快照不存在" in res_missing.output
    assert "API 配置与网络连接" not in res_missing.output


def test_local_record_failure_keeps_status_pending_consistent_with_db(tmp_path: Path, monkeypatch) -> None:
    songs = [_make_fake_song(i, f"Track {i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        body = _preview_order(client, [2, 1, 0])

        orig_record = Journal.record

        def fail_local(self, key, status, result=None):
            if status == "local":
                raise sqlite3.OperationalError("simulated disk busy")
            return orig_record(self, key, status, result)

        monkeypatch.setattr(Journal, "record", fail_local)
        resp = client.post(BASE + "apply", json=body)
        assert resp.is_success
        payload = resp.json()
        assert payload["ok"] is False
        assert payload["status"] == "pending"

        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            row = db._conn.execute(
                "SELECT status FROM playlist_operations WHERE operation=?", (body["operation_id"],)
            ).fetchone()
            assert row == ("pending",)


def test_recovery_distinguishes_conflicts_and_requires_explicit_dismiss(tmp_path: Path, monkeypatch) -> None:
    # 1) still_source (pre-send crash) -> explicit dismiss unblocks without retrying
    songs = [_make_fake_song(i, f"Track {i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        body = _preview_order(client, [2, 1, 0])
        orig_claim = Journal.claim
        with monkeypatch.context() as mp:
            def crash_after_claim(self, *a, **kw):
                orig_claim(self, *a, **kw)
                raise OSError("crash before send")

            mp.setattr(Journal, "claim", crash_after_claim)
            res = client.post(BASE + "apply", json=body).json()
            assert res["ok"] is False and res["status"] == "pending"

        rec = client.post(BASE + "recover", json={}).json()
        assert rec["ok"] is False
        assert rec["conflict_kind"] == "still_source"
        assert rec["can_dismiss"] is True
        assert cloud.reorder_calls == 0

        # Mismatched operation_id is rejected
        bad = client.post(
            BASE + "recover",
            json={"acknowledge_conflict": True, "operation_id": "wrong-op"},
        )
        assert bad.status_code == 409

        # Network error during recover refuses dismiss and keeps paused
        orig_read = cloud.get_playlist_all_songs
        with monkeypatch.context() as mp:
            async def net_fail(*a, **kw):
                raise TimeoutError("offline")

            mp.setattr(cloud, "get_playlist_all_songs", net_fail)
            net_rec = client.post(
                BASE + "recover",
                json={"acknowledge_conflict": True, "operation_id": body["operation_id"]},
            ).json()
            assert net_rec["ok"] is False
            assert net_rec["conflict_kind"] == "network_error"
            assert net_rec["can_dismiss"] is False

        cloud.get_playlist_all_songs = orig_read
        # Explicit user-confirmed dismiss unblocks without auto-retrying cloud write
        dismissed = client.post(
            BASE + "recover",
            json={
                "acknowledge_conflict": True,
                "operation_id": body["operation_id"],
                "conflict_token": rec["conflict_token"],
            },
        ).json()
        assert dismissed["ok"] is True
        assert dismissed["dismissed"] is True
        assert dismissed["status"] == "dismissed"
        assert cloud.reorder_calls == 0

        # Playlist can now be freshly loaded & synced cleanly
        assert client.post(BASE + "load", json={"force_cloud": True}).is_success
        body2 = _preview_order(client, [2, 1, 0])
        assert client.post(BASE + "apply", json=body2).json()["ok"] is True
        assert cloud.reorder_calls == 1

    # 2) third_order (partial write) & cloud_drifted_after_verify (status='local' + external drift)
    sub2 = tmp_path / "case2"
    songs2 = [_make_fake_song(i, f"Song {i}") for i in (1, 2, 3)]
    settings2, cloud2, app2 = _make_studio_env(sub2, monkeypatch, songs2)
    with TestClient(app2) as client2:
        assert client2.post(BASE + "load", json={}).is_success
        b_third = _preview_order(client2, [2, 1, 0])
        orig_reorder = cloud2.reorder_songs_safe

        async def partial_reorder(**kwargs):
            await orig_reorder(**kwargs)
            cloud2.songs[1:] = reversed(cloud2.songs[1:])
            return True

        cloud2.reorder_songs_safe = partial_reorder
        r_part = client2.post(BASE + "apply", json=b_third).json()
        assert r_part["ok"] is False and r_part["conflict_kind"] == "third_order"
        rec_third = client2.post(BASE + "recover", json={}).json()
        assert rec_third["conflict_kind"] == "third_order"
        assert rec_third["can_dismiss"] is True
        assert rec_third["snapshot_id"]
        assert client2.post(
            BASE + "recover",
            json={
                "acknowledge_conflict": True,
                "operation_id": b_third["operation_id"],
                "conflict_token": rec_third["conflict_token"],
            },
        ).json()["dismissed"] is True
        assert cloud2.reorder_calls == 1

        # Restore normal reorder, trigger local persist failure -> external phone drift -> recover
        cloud2.reorder_songs_safe = orig_reorder
        assert client2.post(BASE + "load", json={"force_cloud": True}).is_success
        b_local = _preview_order(client2, [2, 1, 0])
        with monkeypatch.context() as mp:
            mp.setattr(SongCacheDB, "save_playlist_tracks_cache", lambda *a, **kw: 1 / 0)
            r_loc = client2.post(BASE + "apply", json=b_local).json()
            assert r_loc["ok"] is False and r_loc["status"] == "local"

        # External phone edit after cloud verification
        cloud2.songs.reverse()
        rec_drift = client2.post(BASE + "recover", json={}).json()
        assert rec_drift["ok"] is False
        assert rec_drift["status"] == "local"
        assert rec_drift["conflict_kind"] == "cloud_drifted_after_verify"
        assert rec_drift["can_dismiss"] is True
        assert cloud2.reorder_calls == 2


def test_legacy_v1_unowned_snapshot_listed_readonly_and_foreign_hidden(tmp_path: Path, monkeypatch) -> None:
    songs = [_make_fake_song(i, f"Track {i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    mgr = SnapshotManager(settings.snapshot_dir)
    entries = [SnapshotSongEntry(song_id=s.id, song_type=s.type, title=s.name) for s in songs]

    # 1) Legacy v1 snapshot (owner=None, version=1)
    v1_snap = PlaylistSnapshot(
        snapshot_id="54_20260101-120000_smooth_flow",
        version=1,
        owner=None,
        dirid=54,
        tid=cloud.tid,
        playlist_title="Legacy Playlist",
        mode="smooth_flow",
        created_at="2026-01-01T12:00:00",
        before_songs=entries,
        after_songs=list(reversed(entries)),
    )
    (mgr.snapshot_dir / f"{v1_snap.snapshot_id}.json").write_text(v1_snap.model_dump_json(indent=2), encoding="utf-8")

    # 2) Foreign-owned v2 snapshot (owner=999)
    mgr.create_snapshot(
        owner=999,
        dirid=54,
        tid=cloud.tid,
        playlist_title="Foreign Playlist",
        mode="smooth_flow",
        provider_key="native_only",
        before_songs=entries,
        after_songs=entries,
    )
    # 3) Current-user v2 snapshot (owner=12345)
    own_snap, _ = mgr.create_snapshot(
        owner=12345,
        dirid=54,
        tid=cloud.tid,
        playlist_title="Own Playlist",
        mode="smooth_flow",
        provider_key="native_only",
        before_songs=entries,
        after_songs=entries,
    )

    with TestClient(app) as client:
        data = client.get("/api/snapshots").json()
        by_id = {s["snapshot_id"]: s for s in data["snapshots"]}
        assert own_snap.snapshot_id in by_id and by_id[own_snap.snapshot_id]["read_only"] is False
        assert v1_snap.snapshot_id in by_id
        assert by_id[v1_snap.snapshot_id]["read_only"] is True
        assert "归属不明" in by_id[v1_snap.snapshot_id]["read_only_reason"]
        assert len(by_id) == 2  # Foreign owner=999 remains hidden

        # Legacy v1 remains strictly blocked from restore
        assert client.post(f"/api/snapshots/{v1_snap.snapshot_id}/preview", json={}).status_code == 409
        assert client.post(f"/api/snapshots/{v1_snap.snapshot_id}/undo", json={}).status_code == 409
        assert cloud.reorder_calls == 0


# ---------------------------------------------------------------------------
# B. Item 06 — Multiset Diff, 24 Permutations, Locks & Restore Diff
# ---------------------------------------------------------------------------


def test_multiset_diff_ab_abb_both_directions(tmp_path: Path, monkeypatch) -> None:
    assert compute_baseline_diff([1, 2, 2], [1, 2]) == (1, 0)
    assert compute_baseline_diff([1, 2], [1, 2, 2]) == (0, 1)

    # Web /api/diff & /load: AB -> ABB (+1) and ABB -> AB (-1)
    ab_songs = [_make_fake_song(1, "Song A"), _make_fake_song(2, "Song B")]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, ab_songs)
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_state(
            dirid=54,
            tid=cloud.tid,
            title="Test",
            song_ids=[1, 2],
            song_pairs=[(1, 0), (2, 0)],
        )

    # AB -> ABB
    cloud.songs = [_make_fake_song(1, "Song A"), _make_fake_song(2, "Song B"), _make_fake_song(2, "Song B")]
    cloud.update_time += 10
    with TestClient(app) as client:
        diff_resp = client.post("/api/diff", json={}).json()
        assert diff_resp["diffs"][0]["added_count"] == 1
        assert diff_resp["diffs"][0]["removed_count"] == 0
        assert diff_resp["diffs"][0]["added_titles"] == ["Song B"]

        loaded = client.post(BASE + "load", json={"force_cloud": True}).json()
        assert loaded["added_since_baseline"] == 1
        assert loaded["removed_since_baseline"] == 0
        assert loaded["mode"] == "incremental_insert"

        # Now set baseline to ABB, change cloud back to AB -> removed=1
        with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
            db.save_playlist_state(
                dirid=54,
                tid=cloud.tid,
                title="Test",
                song_ids=[1, 2, 2],
                song_pairs=[(1, 0), (2, 0), (2, 0)],
            )
        cloud.songs = [_make_fake_song(1, "Song A"), _make_fake_song(2, "Song B")]
        cloud.update_time += 10
        diff_back = client.post("/api/diff", json={}).json()
        assert diff_back["diffs"][0]["added_count"] == 0
        assert diff_back["diffs"][0]["removed_count"] == 1


def _make_synthetic_track(song_id: int, energy: float, *, song_type: int = 0, seed_dim: int = 0):
    rng = np.random.default_rng(song_id * 100 + song_type * 10 + seed_dim)
    vec = rng.normal(size=16).astype(float)
    vec = (vec / (np.linalg.norm(vec) + 1e-8)).tolist()
    nat = SongNativeFeatures(
        song_id=song_id,
        song_mid=f"mid_{song_id}_{song_type}",
        song_type=song_type,
        title=f"Track {song_id}-{song_type}",
        singers=[f"Singer {song_id % 5}"],
        album="Album",
        bpm=80 + (song_id % 6) * 10,
        language="国语",
        pub_time="2020-01-01",
    )
    prof = SongMusicProfile(
        song_id=song_id,
        primary_genre="流行",
        sub_genre="抒情",
        instrumentation="钢琴",
        energy=energy,
        valence=5.0,
        tempo_feel=energy,
        acousticness=5.0,
        vibe_summary="测试曲目",
        embedding=vec,
        embedding_model="test-emb",
    )
    return nat, prof


def test_incremental_insert_all_24_permutations_current_vs_history() -> None:
    # History baseline: [A(1), B(2), C(3)]; newly added track: D(4)
    catalog = {
        1: _make_synthetic_track(1, 2.0),
        2: _make_synthetic_track(2, 5.0),
        3: _make_synthetic_track(3, 8.0),
        4: _make_synthetic_track(4, 5.2),
    }
    history_pairs = [(1, 0), (2, 0), (3, 0)]
    conflict_count = 0
    no_conflict_count = 0

    for perm in itertools.permutations([1, 2, 3, 4]):
        natives = [catalog[sid][0] for sid in perm]
        profiles = [catalog[sid][1] for sid in perm]
        track_pairs = [(sid, 0) for sid in perm]
        current_old_ids = [sid for sid in perm if sid in (1, 2, 3)]

        # Default user-confirmed preference: preserve current cloud old-track order
        res_cur = sort_playlist(
            natives,
            profiles,
            mode=SortMode.INCREMENTAL_INSERT,
            anchor_song_ids=[1, 2, 3],
            anchor_song_pairs=history_pairs,
            track_pairs=track_pairs,
            incremental_order_source="current",
        )
        out_cur_ids = [perm[i] for i in res_cur.ordered_indices]
        assert sorted(out_cur_ids) == [1, 2, 3, 4]
        assert [sid for sid in out_cur_ids if sid != 4] == current_old_ids
        assert [perm[i] for i in res_cur.inserted_indices] == [4]

        if res_cur.has_old_order_conflict:
            conflict_count += 1
        else:
            no_conflict_count += 1
            assert current_old_ids == [1, 2, 3]

        # Explicit switch to history order: preserve [1, 2, 3]
        res_hist = sort_playlist(
            natives,
            profiles,
            mode=SortMode.INCREMENTAL_INSERT,
            anchor_song_ids=[1, 2, 3],
            anchor_song_pairs=history_pairs,
            track_pairs=track_pairs,
            incremental_order_source="history",
        )
        out_hist_ids = [perm[i] for i in res_hist.ordered_indices]
        assert [sid for sid in out_hist_ids if sid != 4] == [1, 2, 3]

    assert no_conflict_count == 4
    assert conflict_count == 20


def test_incremental_no_baseline_cross_position_lock_and_ambiguous_legacy_baseline(
    tmp_path: Path, monkeypatch
) -> None:
    songs = [_make_fake_song(i, f"Track {i}") for i in (1, 2, 3, 4)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db._conn.execute("DELETE FROM playlist_last_state")
        db._commit()

    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        # Cross-position lock with NO baseline must NEVER 500
        resp = client.post(
            BASE + "preview",
            json={
                "mode": "incremental_insert",
                "locked_positions": {"2": 0},
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ordered_indices"][0] == 2
        assert sorted(data["ordered_indices"]) == [0, 1, 2, 3]
        assert 2 in data["incremental_info"]["lock_conflict_indices"]

        # Specifying new_top_count without baseline inserts top track cleanly
        resp_top = client.post(
            BASE + "preview",
            json={"mode": "incremental_insert", "new_top_count": 1},
        )
        assert resp_top.status_code == 200
        assert resp_top.json()["inserted_count"] == 1
        assert len(resp_top.json()["incremental_info"]["inserted_details"]) == 1

    # Ambiguous legacy ID-only baseline with same-ID different-type tracks
    sub = tmp_path / "ambig"
    s1_a = _make_fake_song(1, "SameID Type0")
    s1_a.type = 0
    s1_b = _make_fake_song(1, "SameID Type1")
    s1_b.type = 1
    s2 = _make_fake_song(2, "Other")
    settings_a, cloud_a, app_a = _make_studio_env(sub, monkeypatch, [s1_a, s1_b, s2])
    with SongCacheDB(settings_a.data_dir / "songs_profile.db") as db:
        db.save_playlist_state(dirid=54, tid=cloud_a.tid, title="Ambig", song_ids=[1, 2], song_pairs=None)

    with TestClient(app_a) as client_a:
        loaded = client_a.post(BASE + "load", json={"force_cloud": True}).json()
        assert loaded["baseline_ambiguous"] is True
        prev = client_a.post(BASE + "preview", json={"mode": "incremental_insert"}).json()
        assert prev["incremental_info"]["baseline_ambiguous"] is True
        # Old baseline record preserved intact
        with SongCacheDB(settings_a.data_dir / "songs_profile.db") as db:
            assert db.get_playlist_state(54).song_ids == [1, 2]


def _track(sid: int, stype: int, label: str) -> TrackMeta:
    return TrackMeta(song_id=sid, song_type=stype, song_mid=f"m_{sid}_{stype}", title=label)


@pytest.mark.parametrize(
    ("base_pairs", "current_pairs"),
    [
        # Group A: Regular duplicate songs (6 member-change cases)
        ([(1, 0), (1, 0), (2, 0)], [(2, 0), (1, 0), (1, 0), (1, 0)]),  # add dup
        ([(1, 0), (1, 0), (2, 0)], [(2, 0), (3, 0), (1, 0), (1, 0)]),  # add distinct
        ([(1, 0), (1, 0), (2, 0)], [(2, 0), (1, 0)]),  # remove dup
        ([(1, 0), (1, 0), (2, 0)], [(1, 0), (1, 0)]),  # remove distinct
        ([(1, 0), (1, 0), (2, 0)], [(3, 0), (2, 0), (1, 0)]),  # add + remove
        ([(1, 0), (1, 0), (2, 0)], [(2, 0), (1, 0), (4, 0)]),  # replace dup
        # Group B: Same-ID different-type songs (6 member-change cases)
        ([(1, 0), (1, 1), (2, 0)], [(2, 0), (1, 1), (1, 0), (1, 1)]),  # add dup type 1
        ([(1, 0), (1, 1), (2, 0)], [(2, 0), (1, 2), (1, 1), (1, 0)]),  # add new type 2
        ([(1, 0), (1, 1), (2, 0)], [(2, 0), (1, 0)]),  # remove type 1
        ([(1, 0), (1, 1), (2, 0)], [(2, 0), (1, 1)]),  # remove type 0
        ([(1, 0), (1, 1), (2, 0)], [(1, 2), (2, 0), (1, 0)]),  # replace type 1 -> type 2
        ([(1, 0), (1, 1), (2, 0)], [(1, 2), (1, 3), (2, 0), (1, 1)]),  # multi-add + remove
    ],
)
def test_restore_order_12_member_change_cases_duplicates_and_same_id_diff_type(
    base_pairs: list[tuple[int, int]],
    current_pairs: list[tuple[int, int]],
) -> None:
    snap = PlaylistSnapshot(
        snapshot_id="54_20260101-000000_smooth_flow_test",
        version=2,
        owner=12345,
        declared_total=len(base_pairs),
        dirid=54,
        tid=1,
        playlist_title="DupTest",
        mode="smooth_flow",
        created_at="2026-01-01T00:00:00",
        before_songs=[
            SnapshotSongEntry(song_id=sid, song_type=st, title=f"S{sid}t{st}")
            for sid, st in base_pairs
        ],
        after_songs=[
            SnapshotSongEntry(song_id=sid, song_type=st, title=f"S{sid}t{st}")
            for sid, st in base_pairs
        ],
    )
    current = [_track(sid, st, f"S{sid}t{st}#{idx}") for idx, (sid, st) in enumerate(current_pairs)]

    # Strict restore MUST reject all 12 member-change cases
    with pytest.raises(PlaylistSafetyError):
        restore_order_details(current, snap, allow_diff=False)

    # Diff restore MUST preserve exact multiplicity, pin ALL new items to top, and keep surviving order
    details = restore_order_details(current, snap, allow_diff=True)
    order = details["order"]
    assert sorted(order) == list(range(len(current)))
    out_pairs = [(current[i].song_id, current[i].song_type) for i in order]
    assert Counter(out_pairs) == Counter(current_pairs)

    expected_added = sum((Counter(current_pairs) - Counter(base_pairs)).values())
    expected_removed = sum((Counter(base_pairs) - Counter(current_pairs)).values())
    assert details["added_count"] == expected_added
    assert details["removed_count"] == expected_removed
    assert "已删除的歌曲无法找回" in details["note"]

    # Top `expected_added` items must match the exact multiset of added pairs
    top_pairs = out_pairs[:expected_added]
    assert Counter(top_pairs) == (Counter(current_pairs) - Counter(base_pairs))


# ---------------------------------------------------------------------------
# C. Item 07 — 42-Matrix, Upgrade/Rollback, Old Client, CLI Parsing & Demo
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("n", [10, 20, 40])
@pytest.mark.parametrize("mode", list(SortMode))
@pytest.mark.parametrize("loop_closure", [False, True])
def test_42_group_scale_mode_loop_lock_permutation_matrix(
    n: int, mode: SortMode, loop_closure: bool
) -> None:
    rng = np.random.default_rng(42)
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []
    for i in range(n):
        vec = rng.normal(size=768)
        vec = (vec / (np.linalg.norm(vec) + 1e-8)).tolist()
        natives.append(
            SongNativeFeatures(
                song_id=1000 + i,
                song_mid=f"mid_{i}",
                song_type=i % 2,
                title=f"Track {i}",
                singers=[f"Artist {i % 7}"],
                album=f"Album {i % 4}",
                bpm=75 + (i % 8) * 10,
                language="国语" if i % 3 else "英语",
                pub_time=f"{2010 + (i % 15)}-05-01",
            )
        )
        profiles.append(
            SongMusicProfile(
                song_id=1000 + i,
                primary_genre=["流行", "摇滚", "民谣", "电子"][i % 4],
                sub_genre="合成样本",
                instrumentation="合成编曲",
                energy=round(1.5 + (i % 9) * 0.9, 1),
                valence=round(2.0 + ((i * 3) % 8) * 0.9, 1),
                tempo_feel=round(2.0 + (i % 8) * 0.9, 1),
                acousticness=round(8.0 - (i % 7) * 0.9, 1),
                vibe_summary="合成测试",
                embedding=vec,
                embedding_model="synthetic-768",
            )
        )
    sim = compute_fusion_similarity_matrix(natives, profiles)
    locks = {n - 1: n - 1}
    kwargs = dict(
        mode=mode,
        new_top_count=2 if mode == SortMode.INCREMENTAL_INSERT else 0,
        shuffle_seed=42,
        locked_positions=locks,
        precomputed_sim=sim,
        loop_closure=loop_closure,
    )
    res1 = sort_playlist(natives, profiles, **kwargs)
    res2 = sort_playlist(natives, profiles, **kwargs)
    assert len(res1.ordered_indices) == n
    assert sorted(res1.ordered_indices) == list(range(n))
    assert res1.ordered_indices[n - 1] == n - 1
    assert res1.ordered_indices == res2.ordered_indices
    assert res1.loop_closure is loop_closure


def test_old_db_double_upgrade_idempotent_and_rollback_readable(tmp_path: Path) -> None:
    db_path = tmp_path / "songs_profile.db"
    # Seed a legacy v0.1.0 database (no playlist_operations, no cloud_update_time, no song_pairs_json)
    with closing(sqlite3.connect(db_path)) as legacy:
        legacy.executescript(
            """
            CREATE TABLE songs_native (song_id INTEGER PRIMARY KEY, payload_json TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE songs_profile (song_id INTEGER NOT NULL, provider_key TEXT NOT NULL, payload_json TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (song_id, provider_key));
            CREATE TABLE playlist_last_state (dirid INTEGER PRIMARY KEY, tid INTEGER NOT NULL, title TEXT NOT NULL, song_ids_json TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE playlist_catalog (dirid INTEGER PRIMARY KEY, tid INTEGER NOT NULL, title TEXT NOT NULL, songnum INTEGER NOT NULL, sort_order INTEGER NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE playlist_tracks_cache (dirid INTEGER PRIMARY KEY, tid INTEGER NOT NULL, title TEXT NOT NULL, declared_total INTEGER NOT NULL, tracks_json TEXT NOT NULL, updated_at TEXT NOT NULL);
            """
        )
        nat = SongNativeFeatures(song_id=101, song_mid="m101", title="OldSong")
        prof = SongMusicProfile(song_id=101, vibe_summary="legacy")
        legacy.execute("INSERT INTO songs_native VALUES (101, ?, '2026-01-01')", (nat.model_dump_json(),))
        legacy.execute("INSERT INTO songs_profile VALUES (101, 'native_only', ?, '2026-01-01')", (prof.model_dump_json(),))
        legacy.execute("INSERT INTO playlist_last_state VALUES (54, 999, 'OldList', '[101]', '2026-01-01')")
        legacy.execute("INSERT INTO playlist_catalog VALUES (54, 999, 'OldList', 1, 0, '2026-01-01')")
        legacy.execute(
            "INSERT INTO playlist_tracks_cache VALUES (54, 999, 'OldList', 1, ?, '2026-01-01')",
            ('[{"song_id": 101, "song_type": 0, "title": "OldSong"}]',),
        )
        legacy.commit()

    # First upgrade
    with SongCacheDB(db_path) as db1:
        assert db1.get_playlist_state(54).song_ids == [101]
        assert db1.get_native_map([101])[101].title == "OldSong"

    # Second upgrade (idempotent: no second backup, no duplicate rows)
    with SongCacheDB(db_path) as db2:
        assert db2.stats() == {"native_songs": 1, "ai_profiles": 1, "tracked_playlists": 1}

    backups = list(tmp_path.glob("*.bak"))
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as bak:
        assert bak.execute("PRAGMA quick_check").fetchone() == ("ok",)

    # Rollback readability: v0.1.0 SQL queries still read every legacy table without error
    with closing(sqlite3.connect(db_path)) as old_reader:
        assert old_reader.execute("SELECT dirid, tid, title, song_ids_json, updated_at FROM playlist_last_state").fetchall() == [
            (54, 999, "OldList", "[101]", "2026-01-01")
        ]
        assert old_reader.execute("SELECT song_id FROM songs_native").fetchall() == [(101,)]
        assert old_reader.execute("SELECT dirid, songnum FROM playlist_catalog").fetchall() == [(54, 1)]


def test_old_client_missing_operation_id_rejected_while_readonly_works(tmp_path: Path, monkeypatch) -> None:
    songs = [_make_fake_song(i, f"Track {i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with TestClient(app) as client:
        assert client.get("/api/playlists").status_code == 200
        assert client.post(BASE + "load", json={}).status_code == 200
        assert client.post(BASE + "preview", json={"mode": "smooth_flow"}).status_code == 200
        assert client.get("/api/snapshots").status_code == 200

        # Old client payload missing operation_id is rejected 409 with 0 writes
        r_apply = client.post(BASE + "apply", json={"mode": "smooth_flow", "ordered_indices": [2, 1, 0]})
        assert r_apply.status_code == 409
        assert cloud.reorder_calls == 0


def test_cli_argument_parsing_dry_run_base_order_and_numeric_disambiguation() -> None:
    runner = CliRunner()

    # Explicit --dry-run is NOT supported (safe preview is the default)
    res_dry = runner.invoke(cli_app, ["sort", "dir:54", "--dry-run"])
    assert res_dry.exit_code != 0

    # --help exposes --base-order, --operation, --dismiss
    sort_help = runner.invoke(cli_app, ["sort", "--help"])
    assert sort_help.exit_code == 0
    # Rich can style the two leading dashes separately on CI terminals.
    sort_text = Text.from_ansi(sort_help.output).plain
    assert "--base-order" in sort_text
    assert "--operation" in sort_text

    rec_help = runner.invoke(cli_app, ["recover", "--help"])
    assert rec_help.exit_code == 0
    rec_text = Text.from_ansi(rec_help.output).plain
    assert "--dismiss" in rec_text
    assert "--operation" in rec_text

    # Numeric playlist collision disambiguation
    pls = [
        SimpleNamespace(dirid=37, id=10037, title="我的摇滚"),
        SimpleNamespace(dirid=53, id=10053, title="37"),
    ]
    with pytest.raises(ValueError, match="dir:53"):
        select_playlist(pls, "37")  # type: ignore[arg-type]
    assert select_playlist(pls, "dir:53").title == "37"  # type: ignore[arg-type]
    assert select_playlist(pls, "dir:37").title == "我的摇滚"  # type: ignore[arg-type]


def test_demo_sandbox_shares_writeback_and_incremental_defaults() -> None:
    app = create_demo_web_app()
    with TestClient(app) as client:
        # Load the "+2 new songs" demo playlist
        loaded = client.post(f"/api/playlists/{DEMO_NEW_SONGS_DIRID}/load", json={}).json()
        assert loaded["mode"] == "incremental_insert"
        assert loaded["incremental_info"]["order_source"] == "current"
        assert loaded["added_since_baseline"] == 2
        assert len(loaded["incremental_info"]["inserted_details"]) == 2
        assert loaded["operation_id"]

        # Apply + replay uses the exact same writeback protection
        body = {
            "mode": loaded["mode"],
            "ordered_indices": loaded["ordered_indices"],
            "operation_id": loaded["operation_id"],
        }
        r1 = client.post(f"/api/playlists/{DEMO_NEW_SONGS_DIRID}/apply", json=body).json()
        assert r1["ok"] is True and r1["snapshot_id"]
        r2 = client.post(f"/api/playlists/{DEMO_NEW_SONGS_DIRID}/apply", json=body).json()
        assert r2["ok"] is True and r2.get("replay") is True

        # Undo preview exposes rich diff & warning, then executes cleanly
        snap_id = r1["snapshot_id"]
        uprev = client.post(f"/api/snapshots/{snap_id}/preview", json={}).json()
        assert uprev["operation_id"]
        assert "已删除的歌曲无法找回" in uprev["warning"]
        ures = client.post(
            f"/api/snapshots/{snap_id}/undo",
            json={"operation_id": uprev["operation_id"]},
        ).json()
        assert ures["ok"] is True


def test_web_incremental_conflict_source_switch_current_vs_history(tmp_path: Path, monkeypatch) -> None:
    # History: [1, 2, 3]; cloud reordered old songs on phone to [3, 1, 2] and added new song 4 at top
    songs = [_make_fake_song(sid, f"Song {sid}") for sid in (4, 3, 1, 2)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_state(
            dirid=54,
            tid=cloud.tid,
            title="ConflictTest",
            song_ids=[1, 2, 3],
            song_pairs=[(1, 0), (2, 0), (3, 0)],
        )

    with TestClient(app) as client:
        loaded = client.post(BASE + "load", json={"force_cloud": True}).json()
        assert loaded["mode"] == "incremental_insert"
        assert loaded["incremental_info"]["order_source"] == "current"
        assert loaded["incremental_info"]["has_old_order_conflict"] is True
        cur_old = [t["song_id"] for t in loaded["tracks"] if t["song_id"] in (1, 2, 3)]
        assert cur_old == [3, 1, 2]

        # Switch to history order
        hist = client.post(
            BASE + "preview",
            json={"mode": "incremental_insert", "incremental_order_source": "history"},
        ).json()
        assert hist["incremental_info"]["order_source"] == "history"
        assert hist["incremental_info"]["has_old_order_conflict"] is True
        hist_old = [t["song_id"] for t in hist["tracks"] if t["song_id"] in (1, 2, 3)]
        assert hist_old == [1, 2, 3]


def test_cli_snapshots_and_recover_dismiss_end_to_end(tmp_path: Path, monkeypatch) -> None:
    songs = [_make_fake_song(i, f"Track {i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    mgr = SnapshotManager(settings.snapshot_dir)
    entries = [SnapshotSongEntry(song_id=s.id, song_type=s.type, title=s.name) for s in songs]

    v1_snap = PlaylistSnapshot(
        snapshot_id="54_20260101-010101_smooth_flow",
        version=1,
        owner=None,
        dirid=54,
        tid=cloud.tid,
        playlist_title="LegacyV1",
        mode="smooth_flow",
        created_at="2026-01-01T01:01:01",
        before_songs=entries,
        after_songs=entries,
    )
    (mgr.snapshot_dir / f"{v1_snap.snapshot_id}.json").write_text(v1_snap.model_dump_json(indent=2), encoding="utf-8")
    mgr.create_snapshot(
        owner=999,
        dirid=54,
        tid=cloud.tid,
        playlist_title="HiddenForeign",
        mode="smooth_flow",
        provider_key="native_only",
        before_songs=entries,
        after_songs=entries,
    )

    class _MockClientCtx:
        async def __aenter__(self):
            return cloud

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr("qqmusic_smart_sorter.cli.get_settings", lambda: settings)
    monkeypatch.setattr(
        "qqmusic_smart_sorter.workflow.KeyringCredentialStore.load",
        lambda _: Credential(musicid=12345, musickey="dummy"),
    )
    monkeypatch.setattr(
        "qqmusic_smart_sorter.workflow._require_credential",
        AsyncMock(return_value=Credential(musicid=12345, musickey="dummy")),
    )
    monkeypatch.setattr("qqmusic_smart_sorter.workflow.SafeQQMusicClient", lambda *a, **kw: _MockClientCtx())

    runner = CliRunner(env={"COLUMNS": "180"})
    snaps_out = runner.invoke(cli_app, ["snapshots"])
    assert snaps_out.exit_code == 0
    assert "LegacyV1" in snaps_out.output
    assert "归属不明" in snaps_out.output
    assert "HiddenForeign" not in snaps_out.output

    # Create a pending still_source conflict via TestClient, then recover + dismiss via CLI
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        body = _preview_order(client, [2, 1, 0])
        orig_claim = Journal.claim
        with monkeypatch.context() as mp:
            def crash(self, *a, **kw):
                orig_claim(self, *a, **kw)
                raise OSError("pre-send crash")

            mp.setattr(Journal, "claim", crash)
            assert client.post(BASE + "apply", json=body).json()["ok"] is False

    rec1 = runner.invoke(cli_app, ["recover", "54"])
    assert rec1.exit_code == 1
    assert "Track 1" in rec1.output and "Track 2" in rec1.output and "第 1 位" in rec1.output
    assert "--dismiss --operation" in rec1.output
    assert body["operation_id"] in rec1.output
    assert cloud.reorder_calls == 0
    token = re.search(r"--token (\S+)", rec1.output).group(1)

    cloud.songs[0], cloud.songs[1] = cloud.songs[1], cloud.songs[0]
    stale = runner.invoke(
        cli_app, ["recover", "54", "--dismiss", "--operation", body["operation_id"], "--token", token]
    )
    assert stale.exit_code == 1 and "Track 2" in stale.output and "第 1 位" in stale.output
    assert cloud.reorder_calls == 0
    updated = re.search(r"--token (\S+)", stale.output).group(1)
    assert updated != token
    token = updated
    rec2 = runner.invoke(
        cli_app, ["recover", "54", "--dismiss", "--operation", body["operation_id"], "--token", token]
    )
    assert rec2.exit_code == 0
    assert "解除暂停" in rec2.output
    assert cloud.reorder_calls == 0
