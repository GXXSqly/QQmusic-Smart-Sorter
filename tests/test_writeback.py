"""P0 regressions with temporary SQLite, fake cloud, memory credentials and real OS locks."""

import asyncio
import itertools
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest
from fixtures_offline import StudioClient as TestClient
from qqmusic_api import Credential
from test_phase26 import _FakeCloudClient, _make_fake_song, _seed_playlist_db

from qqmusic_smart_sorter.config import Settings
from qqmusic_smart_sorter.qqmusic import PlaylistSafetyError
from qqmusic_smart_sorter.services.models import TrackMeta
from qqmusic_smart_sorter.services.writeback import execute, prepare
from qqmusic_smart_sorter.storage import SnapshotManager, SnapshotSongEntry, SongCacheDB
from qqmusic_smart_sorter.storage.operations import Journal
from qqmusic_smart_sorter.web import create_web_app

BASE = "/api/playlists/54/"
ORDERS = list(itertools.permutations(range(3)))


def fake_cloud():
    return _FakeCloudClient([_make_fake_song(i, f"Track {i}") for i in (1, 2, 3)])


@pytest.fixture()
def env(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "backups", QMSS_AI_PROVIDER="native_only"
    )
    cloud = fake_cloud()
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.state.SafeQQMusicClient", lambda *a, **kw: cloud)
    monkeypatch.setattr(
        "qqmusic_smart_sorter.web.state.KeyringCredentialStore.load",
        lambda _: Credential(musicid=12345, musickey="dummy"),
    )
    _seed_playlist_db(tmp_path / "songs_profile.db", cloud)
    app = create_web_app(settings)
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        yield client, cloud, app.state.studio


def preview(client, order=(2, 1, 0)):
    p = client.post(BASE + "evaluate_custom", json={"ordered_indices": order}).json()
    return {k: p[k] for k in ("ordered_indices", "mode", "operation_id")}


def undo_request(client, snapshot):
    base = f"/api/snapshots/{snapshot}/"
    p = client.post(base + "preview", json={}).json()
    return base + "undo", {"operation_id": p["operation_id"]}


@pytest.mark.parametrize("order", ORDERS)
def test_confirmed_target_replay(env, order):
    client, cloud, studio = env
    body = preview(client, order)
    for i in range(2):
        response = client.post(BASE + "apply", json=body)
        assert response.is_success and response.json()["ok"]
        assert bool(response.json().get("replay")) == bool(i)
    assert [s.id for s in cloud.songs] == [i + 1 for i in order]
    assert cloud.reorder_calls == int(order != ORDERS[0])
    assert studio.loaded[54].operation_id == ""


def test_stale_tampered_and_phone_edit(env):
    client, cloud, _ = env
    old = preview(client)
    current = preview(client, [1, 2, 0])
    for body in (old, dict(current, operation_id=""), dict(current, ordered_indices=[2, 1, 0])):
        assert client.post(BASE + "apply", json=body).status_code == 409
    cloud.songs.reverse()
    assert client.post(BASE + "apply", json=current).status_code == 409
    assert cloud.reorder_calls == 0


def test_already_at_target_rebuilds_context(env):
    import numpy as np

    client, cloud, studio = env
    body = preview(client)
    old = studio.loaded[54].sim.copy()
    cloud.songs.reverse()
    assert client.post(BASE + "apply", json=body).json()["ok"] and not cloud.reorder_calls
    ctx = studio.loaded[54]
    for items in (ctx.tracks, ctx.profiles, ctx.natives):
        assert [t.song_id for t in items] == [3, 2, 1]
    assert np.allclose(ctx.sim, old[::-1, ::-1])


@pytest.mark.parametrize("undo", [True, False])
@pytest.mark.parametrize("failure", ["truncated", "backup", "total", "type", "partial", "timeout", "local"])
def test_interruptions_and_recovery(env, monkeypatch, undo, failure):
    client, cloud, studio = env
    path, body = BASE + "apply", preview(client)
    baseline = [1, 2, 3]
    if undo:
        snap = client.post(path, json=body).json()["snapshot_id"]
        path, body = undo_request(client, snap)
        baseline.reverse()
    original = cloud.reorder_songs_safe
    count = cloud.reorder_calls

    async def write(**kwargs):
        result = await original(**kwargs)
        if failure == "total":
            cloud.declared_total_override = 4
        if failure == "type":
            cloud.songs[0].type += 1
        if failure == "partial":
            cloud.songs[1:] = reversed(cloud.songs[1:])
        if failure == "timeout":
            raise TimeoutError("private-marker")
        return result

    cloud.reorder_songs_safe = write
    with monkeypatch.context() as patch:
        if failure == "truncated":
            cloud.declared_total_override = 4
        if failure == "backup":
            patch.setattr(SnapshotManager, "create_snapshot", lambda *a, **kw: 1 / 0)
        if failure == "local":
            patch.setattr(SongCacheDB, "save_playlist_tracks_cache", lambda *a, **kw: 1 / 0)
        response = client.post(path, json=body)
        assert "private-marker" not in response.text
    if failure in ("truncated", "backup"):
        assert response.status_code == 409 and cloud.reorder_calls == count
        return
    assert not response.json()["ok"]
    assert response.json()["status"] == ("local" if failure == "local" else "pending")
    assert len(SnapshotManager(studio.settings.snapshot_dir).list_snapshots()) == count + 1
    with SongCacheDB(studio.db_path) as db:
        assert db.get_playlist_state(54).song_ids == baseline
        assert [t["song_id"] for t in db.load_playlist_tracks_cache(54).tracks] == baseline
    with TestClient(create_web_app(studio.settings)) as restarted:
        still_different = failure in ("total", "type", "partial")
        check = restarted.post(BASE + "recover").json()
        assert check["ok"] != still_different
        if still_different:
            assert not restarted.post(path, json=body).json()["ok"]
        else:
            with SongCacheDB(studio.db_path) as db:
                assert db.get_playlist_state(54).song_ids == baseline[::-1]
    assert cloud.reorder_calls == count + 1


def test_uncertain_fingerprint_forces_patrol(env):
    client, cloud, studio = env
    read = cloud.get_playlist_all_songs

    async def interleave(*a, **kw):
        result = await read(*a, **kw)
        if cloud.reorder_calls and cloud.get_detail_calls == 2:
            cloud.songs.reverse()
            cloud.update_time += 1
        return result

    cloud.get_playlist_all_songs = interleave
    body = preview(client)
    response = client.post(BASE + "apply", json=body).json()
    assert response["cloud_update_time"] == 0
    assert client.post("/api/diff", json={}).json()["fetched_count"] == 1


def test_switch_away_and_back_invalidates_preview_and_late_results(env):
    client, cloud, studio = env
    body = preview(client)
    with SongCacheDB(studio.db_path) as db:
        old = db.session()
        db.activate(200)
        assert not db.load_playlist_catalog()
        db.save_playlist_catalog([(54, 900, "B", 0, 1)])
        assert db.get_native_map([1])
        db.activate(old[0])
        assert db.load_playlist_catalog()[0].tid == cloud.tid
        with pytest.raises(PlaylistSafetyError), db.atomic(old):
            db.save_playlist_catalog([])
    assert client.post(BASE + "apply", json=body).status_code == 409
    assert cloud.reorder_calls == 0


def test_snapshot_concurrency_corruption_and_foreign_owner(env):
    client, cloud, studio = env
    manager = SnapshotManager(studio.settings.snapshot_dir)

    def create(_):
        songs = [SnapshotSongEntry(song_id=1, song_type=0)]
        return manager.create_snapshot(
            dirid=54,
            tid=cloud.tid,
            playlist_title="fixture",
            mode="undo",
            provider_key="test",
            before_songs=songs,
            after_songs=songs,
            owner=2,
        )

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(create, range(12)))
    assert len(manager.list_snapshots()) == 12
    snap, path = results[0]
    assert client.get("/api/snapshots").json()["snapshots"] == []
    assert client.post(f"/api/snapshots/{snap.snapshot_id}/preview", json={}).status_code == 409
    path.write_text("{", encoding="utf-8")
    assert client.get("/api/snapshots").json()["damaged_count"] == 1
    assert client.post(f"/api/snapshots/{snap.snapshot_id}/undo", json={}).status_code == 409
    assert not cloud.reorder_calls


def _race(db_path, folder, keys, barrier, results):
    async def compete():
        with SongCacheDB(db_path) as db:
            journal = Journal(db, db.session())
            for key in keys:
                cloud = fake_cloud()
                op = journal.get(key)
                cloud.dirid = op.dirid
                barrier.wait(timeout=45)
                try:
                    await execute(cloud, journal, folder, op)
                except PlaylistSafetyError:
                    pass
                results.put((key, cloud.reorder_calls))

    asyncio.run(compete())


def test_two_processes_one_confirmation(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    db_path = tmp_path / "cache.db"
    keys = []
    with SongCacheDB(db_path) as db:
        journal = Journal(db, db.activate(12345))
        tracks = [TrackMeta.from_song(s) for s in fake_cloud().songs]
        for i, order in enumerate(ORDERS):
            # Each round shares one directory and operation across the two workers.
            keys.append(
                prepare(
                    journal, 54 + i, fake_cloud().tid, tracks, order, mode="smooth_flow", provider="test", params={}
                )
            )
    processes = [ctx.Process(target=_race, args=(db_path, tmp_path, keys, barrier, results)) for _ in range(2)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(80)
        assert process.exitcode == 0
    counts = dict.fromkeys(keys, 0)
    for _ in range(12):
        key, count = results.get(timeout=2)
        counts[key] += count
    assert list(counts.values()) == [0, 1, 1, 1, 1, 1]


@pytest.mark.asyncio
async def test_cli_reuses_unseeded_shuffle_and_handles_late_list(tmp_path, monkeypatch):
    import io
    import re

    from rich.console import Console

    from qqmusic_smart_sorter import workflow
    from qqmusic_smart_sorter.config import SortMode

    output = io.StringIO()
    console = Console(file=output, width=180)
    settings = Settings(
        _env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "snap", QMSS_AI_PROVIDER="native_only"
    )
    db_path = tmp_path / "songs_profile.db"
    cloud = fake_cloud()
    _seed_playlist_db(db_path, cloud)

    class MockClient:
        async def __aenter__(self):
            return cloud

        async def __aexit__(self, *args):
            pass

    owner = 12345

    async def login(*args):
        return Credential(musicid=owner, musickey="dummy")

    monkeypatch.setattr(workflow.KeyringCredentialStore, "load",
                        lambda _: Credential(musicid=owner, musickey="dummy"))
    monkeypatch.setattr(workflow, "_require_credential", login)
    monkeypatch.setattr(workflow, "SafeQQMusicClient", lambda *a, **kw: MockClient())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    params = dict(playlist_selector="dir:54", mode=SortMode.SMART_SHUFFLE, console=console, lock_specs=["3:1"])
    result = await workflow.sort_playlist_workflow(settings, **params)
    key = re.search(r"--operation (\w+)", output.getvalue()).group(1)
    assert cloud.reorder_calls == 0
    monkeypatch.setattr(workflow, "sort_playlist", lambda *a, **kw: pytest.fail("unexpected resort"))
    for _ in range(2):
        await workflow.sort_playlist_workflow(settings, **params, apply=True, operation_id=key)
    assert cloud.reorder_calls == 1
    assert [t.id for t in cloud.songs] == [i + 1 for i in result.ordered_indices]
    owner = 2
    cloud.tid = 99
    await workflow.list_playlists_workflow(settings, console=console)
    with SongCacheDB(db_path) as db:
        assert db.session()[0] == 2 and db.load_playlist_catalog()[0].tid == 99
        assert db.get_playlist_state(54) is None
    fetch = cloud.list_created_playlists

    async def late():
        with SongCacheDB(db_path) as db:
            db.activate(12345)
            db.activate(2)
        return await fetch()

    cloud.list_created_playlists = late
    cloud.tid = 100
    with pytest.raises(PlaylistSafetyError):
        await workflow.list_playlists_workflow(settings, console=console)
    with SongCacheDB(db_path) as db:
        assert db.load_playlist_catalog()[0].tid == 99


def test_full_read_and_pre_send_interruption(env, monkeypatch):
    client, cloud, studio = env
    cloud.declared_total_override = 4
    assert client.post(BASE + "load", json={"force_cloud": True}).status_code == 409
    cloud.update_time += 3
    assert client.post("/api/diff", json={}).status_code == 409
    cloud.declared_total_override = None
    body = preview(client)
    claim = Journal.claim

    def crash(self, *args):
        claim(self, *args)
        raise OSError

    monkeypatch.setattr(Journal, "claim", crash)
    client.post(BASE + "apply", json=body)
    with TestClient(create_web_app(studio.settings)) as restarted:
        assert restarted.post(BASE + "load", json={}).json()["pending"]
        assert not restarted.post(BASE + "recover").json()["ok"]
        assert not restarted.post(BASE + "apply", json=body).json()["ok"]
        new = preview(restarted)
        assert restarted.post(BASE + "apply", json=new).status_code == 409
    assert cloud.reorder_calls == 0


def test_switch_during_detail_does_not_cache_old_response(env):
    client, cloud, studio = env
    fetch = cloud.get_playlist_all_songs

    async def late(*a, **kw):
        with SongCacheDB(studio.db_path) as db:
            db.activate(2)
            db.activate(12345)
        cloud.songs.reverse()
        return await fetch(*a, **kw)

    cloud.get_playlist_all_songs = late
    assert client.post(BASE + "load", json={"force_cloud": True}).status_code == 409
    with SongCacheDB(studio.db_path) as db:
        assert db.load_playlist_tracks_cache(54).tracks[0]["song_id"] == 1


def test_progress_and_sqlite_refresh_do_not_leak(env, monkeypatch):
    from qqmusic_smart_sorter.providers.prompts import serialize_songs_for_prompt

    client, cloud, studio = env
    with SongCacheDB(studio.db_path) as db:
        song = db.get_native_map([1])[1]
        song.lyric_snippet = "private-marker"
        db.upsert_native([song])
    sent = []

    class Provider:
        cache_key = "test"

        async def enrich_profiles(self, songs):
            sent.append(serialize_songs_for_prompt(songs))
            raise ValueError("opaque-marker")

    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: Provider())
    response = client.post(BASE + "load", json={"include_lyric": False, "refresh_ai": True})
    assert response.status_code == 502 and "opaque-marker" not in response.text
    assert sent and "private-marker" not in sent[0]
    progress = client.get(BASE + "load_progress")
    assert progress.json()["stage"] == "error" and "opaque-marker" not in progress.text


def test_old_database_backed_up_once_and_unknown_owner_quarantined(tmp_path):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "cache.db"
    with closing(sqlite3.connect(path)) as legacy:
        legacy.execute(
            "CREATE TABLE playlist_last_state(dirid INTEGER PRIMARY KEY,tid INTEGER,"
            "title TEXT,song_ids_json TEXT,updated_at TEXT)"
        )
        legacy.execute("INSERT INTO playlist_last_state VALUES (54,1,'fixture','[1,1,2]','old')")
        legacy.commit()
    with SongCacheDB(path) as db:
        assert db.get_playlist_state(54).song_ids == [1, 1, 2]
        db.activate(123)
        assert db.get_playlist_state(54) is None
    with SongCacheDB(path) as db:
        assert db.get_active_account_id() == 123
    (backup,) = tmp_path.glob("*.bak")
    with closing(sqlite3.connect(backup)) as saved:
        assert saved.execute("SELECT song_ids_json FROM playlist_last_state").fetchone() == ("[1,1,2]",)


def test_undo_replay_and_previews_are_bound_to_source(env):
    client, cloud, studio = env
    snap = client.post(BASE + "apply", json=preview(client)).json()["snapshot_id"]
    path, body = undo_request(client, snap)
    cloud.songs[1:] = reversed(cloud.songs[1:])
    assert client.post(path, json=body).status_code == 409
    assert cloud.reorder_calls == 1
    path, body = undo_request(client, snap)
    assert client.post(path, json=body).json()["ok"]
    assert client.post(path, json=body).json()["replay"]
    assert cloud.reorder_calls == 2
    assert len(SnapshotManager(studio.settings.snapshot_dir).list_snapshots()) == 2
