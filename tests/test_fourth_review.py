"""Fourth review: stale clients, conditional cache writes and recovery."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from test_p1_reliability_and_regression import BASE, _make_studio_env
from test_phase26 import _make_fake_song

from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services.playlist_service import refresh_missing_embeddings, refresh_missing_version_profiles
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.storage.operations import Journal
from qqmusic_smart_sorter.web import create_web_app


@pytest.fixture
def studio(tmp_path, monkeypatch):
    return _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(i, str(i)) for i in [1, 2, 3]])


def catalog(c):
    return c.get("/api/playlists").json()["playlists"][0].get("catalog_version")


@pytest.mark.parametrize("change", ["back", "missing", "replace"])
def test_old_directory(studio, change, monkeypatch):
    _, cloud, app = studio
    create = AsyncMock()
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", create)
    with TestClient(app) as c:
        v = catalog(c)
        with SongCacheDB(app.state.studio.db_path) as db:
            if change == "back":
                db.activate(202)
                db.activate(12345)
            elif change == "replace":
                db.save_playlist_catalog([(54, 222, "next", 3, 1)])
        r = c.post(BASE + "load", json={"catalog_version": None if change == "missing" else v, "refresh_ai": True})
        assert r.status_code == 409 and not cloud.get_detail_calls
        create.assert_not_called()


def test_other_instance(studio, tmp_path, monkeypatch):
    cfg, _, _ = studio
    path = tmp_path / ".env"
    a, b = [create_web_app(cfg, env_path=path) for _ in range(2)]
    with TestClient(a) as c, TestClient(b) as d:
        v = catalog(c)
        old = d.get("/api/settings").json()["config_version"]
        assert d.put(
            "/api/settings",
            json=dict(
                config_version=old,
                ai_provider="native_only",
                clear_openai_api_key=True,
                openai_base_url="https://b.invalid",
            ),
        ).is_success
        assert c.post(BASE + "load", json=dict(catalog_version=v, refresh_ai=True)).status_code == 409


def test_unknown_read_only(studio, monkeypatch):
    _, _, app = studio
    monkeypatch.setattr("qqmusic_smart_sorter.web.state.KeyringCredentialStore.load", lambda _: None)
    with SongCacheDB(app.state.studio.db_path) as db:
        db._conn.execute("DELETE FROM app_meta")
        db._commit()
    with TestClient(app) as c:
        v = catalog(c)
        p = c.post(BASE + "load", json=dict(catalog_version=v)).json()
        assert p["read_only"] and not p.get("operation_id")
        assert c.post(BASE + "load", json=dict(catalog_version=v, refresh_ai=True)).status_code in (401, 409)
        with SongCacheDB(app.state.studio.db_path) as db:
            db.delete_song_cache(1)
        assert c.post(BASE + "load", json=dict(catalog_version=v, refresh_ai=True)).status_code in (401, 409)


@pytest.mark.parametrize("route", ["evaluate_custom", "preview", "compare", "proof"])
def test_old_positions(studio, route):
    _, cloud, app = studio
    with TestClient(app) as c:
        body = dict(catalog_version=catalog(c))
        first = c.post(BASE + "load", json=body).json()
        cloud.songs.reverse()
        current = c.post(BASE + "load", json=dict(**body, force_cloud=True)).json()
        response = c.post(
            BASE + route,
            json=dict(source_version=first.get("source_version"), mode="smooth_flow", ordered_indices=[1, 0, 2]),
        )
        assert response.status_code == 409
        assert app.state.studio.loaded[54].operation_id == current["operation_id"]


def test_pending_identity(studio):
    _, cloud, app = studio
    with SongCacheDB(app.state.studio.db_path) as db:
        j = Journal(db, db.activate(12345))
        old = j.prepare(54, cloud.tid, {})
        j.claim(old, "before")
        db.save_playlist_catalog([(54, 222, "new", 3, 1)])
        assert not j.pending(54)
        j.claim(j.prepare(54, 222, {}), "after")
        assert j.get(old).snapshot == "before"


@pytest.mark.parametrize("cause", ["catalog", "dismiss"])
def test_force_reread(studio, cause):
    _, cloud, app = studio
    with TestClient(app) as c:
        v = catalog(c)
        p = c.post(BASE + "load", json=dict(catalog_version=v)).json()
        cloud.songs.reverse()
        cloud.update_time += 1
        if cause == "catalog":
            c.get("/api/playlists?force_cloud=true")
        else:
            with SongCacheDB(app.state.studio.db_path) as db:
                j = Journal(db, db.session())
                j.claim(p["operation_id"], "test")
                j.dismiss(p["operation_id"], {})
        r = c.post(BASE + "load", json=dict(catalog_version=catalog(c)))
        assert r.json()["load_source"] == "cloud"
        assert app.state.studio.loaded[54].tracks[0].song_id == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("vector", [False, True])
@pytest.mark.parametrize("change", ["switch", "logout", "back", "recreate"])
async def test_late_batch(studio, monkeypatch, vector, change):
    settings, _, app = studio
    path = app.state.studio.db_path
    calls = []

    def interrupt():
        calls.append(1)
        with SongCacheDB(path) as other:
            if change == "recreate":
                other.delete_song_cache(20)
                other.upsert_native([SongNativeFeatures(song_id=20, song_type=1, title="new")])
                other.upsert_profiles([SongMusicProfile(song_id=20, primary_genre="new")], "mock")
            elif change == "logout":
                other.renew_session()
            else:
                other.activate(202)
                if change == "back":
                    other.activate(12345)

    async def analyze(batch):
        interrupt()
        return [SongMusicProfile(song_id=n.song_id, primary_genre="late", detected_version="original") for n in batch]

    async def embed(texts):
        interrupt()
        return [[1.0, 2.0]] * len(texts)

    provider = SimpleNamespace(
        cache_key="mock", embedding_model_name="fake", enrich_profiles=analyze, embed_texts=embed, aclose=AsyncMock()
    )
    monkeypatch.setattr("qqmusic_smart_sorter.services.playlist_service.create_provider", lambda *a, **kw: provider)
    with SongCacheDB(path) as db:
        db.activate(12345)
        db.upsert_native([SongNativeFeatures(song_id=i, title=str(i)) for i in range(20, 33)])
        db.upsert_profiles([SongMusicProfile(song_id=i) for i in range(20, 33)], "mock")
        fn = refresh_missing_embeddings if vector else refresh_missing_version_profiles
        from qqmusic_smart_sorter.providers import OutboundCancelled

        with pytest.raises(OutboundCancelled):
            await fn(settings, db, batch_size=12)
        provider.aclose.assert_awaited_once()
        assert len(calls) == 1
        assert db.get_profile_map([20], "mock")[20].primary_genre != "late"


@pytest.mark.parametrize("kind", [0, 1])
def test_cache_recreated_during_refresh(studio, monkeypatch, kind):
    _, _, app = studio

    async def analyze(batch):
        with SongCacheDB(app.state.studio.db_path) as db:
            db.delete_song_cache(1)
            db.upsert_native([SongNativeFeatures(song_id=1, song_type=kind, title="new")])
            db.upsert_profiles([SongMusicProfile(song_id=1, primary_genre="new")], "native_only")
        return [SongMusicProfile(song_id=n.song_id, primary_genre="late") for n in batch]

    provider = SimpleNamespace(cache_key="native_only", enrich_profiles=analyze, aclose=AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as c:
        r = c.post(BASE + "load", json=dict(catalog_version=catalog(c), refresh_ai=True))
        assert r.status_code == 409
    with SongCacheDB(app.state.studio.db_path) as db:
        assert db.get_profile_map([1], "native_only")[1].primary_genre == "new"


def test_click_after_switch(studio, monkeypatch):
    from qqmusic_api import Credential

    _, cloud, app = studio
    with TestClient(app) as c:
        v = catalog(c)
        monkeypatch.setattr(
            "qqmusic_smart_sorter.web.state.KeyringCredentialStore.load",
            lambda _: Credential(musicid=202, musickey="fake"),
        )
        with SongCacheDB(app.state.studio.db_path) as db:
            db.activate(202)
            db.save_playlist_catalog([(54, 222, "other", 3, 1)])
        create = AsyncMock()
        monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", create)
        assert c.get("/api/status").json()["auth"]["musicid"] == 202
        assert c.post(BASE + "load", json=dict(catalog_version=v, refresh_ai=True)).status_code == 409
        assert not cloud.get_detail_calls
        create.assert_not_called()


def test_configuration_changed_at_startup(tmp_path):
    from qqmusic_smart_sorter.config import Settings

    env = tmp_path / ".env"
    env.write_text("QMSS_AI_PROVIDER=native_only")
    cfg = Settings(_env_file=env, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s")
    env.write_text("QMSS_INCLUDE_LYRIC=false")
    with TestClient(create_web_app(cfg, env_path=env)) as c:
        assert c.post("/api/cache/refresh_versions", json={}).status_code == 409
        assert not c.get("/api/settings").json()["include_lyric"]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["current", "history"])
@pytest.mark.parametrize("count", [0, 1, 2])
async def test_cli_exact_baseline(studio, monkeypatch, source, count):
    import io

    from rich.console import Console

    from qqmusic_smart_sorter import workflow
    from qqmusic_smart_sorter.config import SortMode

    cfg, cloud, app = studio

    class Local:
        async def __aenter__(self):
            return cloud

        async def __aexit__(self, *a):
            pass

    monkeypatch.setattr(workflow, "SafeQQMusicClient", lambda *a, **kw: Local())
    monkeypatch.setattr(workflow, "_require_account", AsyncMock(return_value=(None, app.state.studio.begin_session())))
    out = io.StringIO()
    result = await workflow.sort_playlist_workflow(
        cfg,
        playlist_selector="dir:54",
        mode=SortMode.INCREMENTAL_INSERT,
        new_top_count=count,
        incremental_order_source=source,
        console=Console(file=out, width=160),
    )
    assert not result.inserted_indices and result.ordered_indices == [0, 1, 2]
    assert ("已忽略 --new-count" in out.getvalue()) == bool(count)
    assert cloud.reorder_calls == 0


def test_cancel_then_interrupt_undo(studio, monkeypatch):
    from test_writeback import undo_request

    _, cloud, app = studio
    with TestClient(app) as c:
        load = dict(catalog_version=catalog(c))
        p = c.post(BASE + "load", json=load).json()
        custom = c.post(
            BASE + "evaluate_custom", json=dict(ordered_indices=[2, 1, 0], source_version=p["source_version"],
                                                operation_id=p["operation_id"])
        ).json()
        body = {k: custom[k] for k in ("mode", "ordered_indices", "operation_id")}
        snap = c.post(BASE + "apply", json=body).json()["snapshot_id"]
        before = c.post(BASE + "load", json=load).json()
        undo_request(c, snap)
        with SongCacheDB(app.state.studio.db_path) as db:
            assert Journal(db, db.session()).get(before["operation_id"]).status == "preview"
        url, request = undo_request(c, snap)
        claim = Journal.claim

        def interrupt(self, *a):
            claim(self, *a)
            raise TimeoutError

        monkeypatch.setattr(Journal, "claim", interrupt)
        assert c.post(url, json=request).json()["status"] == "pending"
        result = c.post(BASE + "recover", json={"preview_id": request["operation_id"]})
        assert result.json()["conflict_kind"] == "still_source" and cloud.reorder_calls == 1


def test_upgrade_pending(studio):
    _, cloud, app = studio
    path = app.state.studio.db_path
    with SongCacheDB(path) as db:
        j = Journal(db, db.activate(12345))
        key = j.prepare(54, cloud.tid, {})
        j.claim(key, "keep")
        db._conn.executescript(
            "DROP INDEX unresolved_by_playlist; CREATE UNIQUE INDEX one_unresolved_write ON playlist_operations(owner,dirid) WHERE status IN ('pending','local'); PRAGMA user_version=5;"
        )
    for _ in range(2):
        with SongCacheDB(path) as db:
            j = Journal(db, db.session())
            assert j.pending(54, cloud.tid) == key and j.get(key).snapshot == "keep"
            assert not db._conn.execute("SELECT 1 FROM sqlite_master WHERE name='one_unresolved_write'").fetchone()
    assert len(list(path.parent.glob("*.before-operations-v5-*.bak"))) == 1


def test_stale_read_failure_after_restart(studio):
    cfg, cloud, app = studio
    with TestClient(app) as c:
        v = catalog(c)
        assert c.post(BASE + "load", json=dict(catalog_version=v)).is_success
        cloud.update_time += 1
        c.get("/api/playlists?force_cloud=true")
    with TestClient(create_web_app(cfg)) as c:
        cloud.get_playlist_all_songs = AsyncMock(side_effect=TimeoutError)
        r = c.post(BASE + "load", json=dict(catalog_version=catalog(c)))
        assert r.status_code == 502 and "本地历史" in r.json()["detail"]
        assert "operation_id" not in r.json()
        with SongCacheDB(app.state.studio.db_path) as db:
            assert db.tracks_stale(54) and db.get_playlist_state(54).song_ids == [1, 2, 3]


def test_other_instance_during_retry(studio, monkeypatch, tmp_path):
    from test_review_regressions import _FakeCompletions, _openai_provider

    cfg, _, _ = studio
    path = tmp_path / ".env"
    with TestClient(create_web_app(cfg, env_path=path)) as a, TestClient(create_web_app(cfg, env_path=path)) as b:

        def change():
            v = b.get("/api/settings").json()["config_version"]
            assert b.put(
                "/api/settings", json=dict(config_version=v, clear_openai_api_key=True, ai_provider="native_only")
            ).is_success

        fake = _FakeCompletions([change])
        provider = _openai_provider(monkeypatch, fake)
        monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
        r = a.post(BASE + "load", json=dict(catalog_version=catalog(a), refresh_ai=True))
        assert r.status_code == 409 and len(fake.bodies) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ambiguous", [False, True])
async def test_cli_top_count_without_exact_baseline(studio, monkeypatch, ambiguous):
    from contextlib import asynccontextmanager

    from rich.console import Console

    from qqmusic_smart_sorter import workflow
    from qqmusic_smart_sorter.config import SortMode

    cfg, cloud, app = studio

    @asynccontextmanager
    async def local(*a, **kw):
        yield cloud

    monkeypatch.setattr(workflow, "SafeQQMusicClient", local)
    monkeypatch.setattr(workflow, "_require_account", AsyncMock(return_value=(None, app.state.studio.begin_session())))
    with SongCacheDB(app.state.studio.db_path) as db, db.atomic():
        if ambiguous:
            db._conn.execute("UPDATE playlist_last_state SET song_pairs_json=NULL")
            cloud.songs[0] = _make_fake_song(2, "other", song_type=1)
        else:
            db._conn.execute("DELETE FROM playlist_last_state")
    result = await workflow.sort_playlist_workflow(
        cfg, playlist_selector="dir:54", mode=SortMode.INCREMENTAL_INSERT, new_top_count=1, console=Console()
    )
    assert result.inserted_indices == [0] and result.baseline_ambiguous == ambiguous


def test_demo_patrol_preserves_page_versions():
    from qqmusic_smart_sorter.web import create_demo_web_app

    with TestClient(create_demo_web_app()) as c:
        items = c.get("/api/playlists").json()["playlists"]
        refreshed = c.post("/api/diff", json={}).json()["playlists"]
        assert [i["catalog_version"] for i in items] == [i["catalog_version"] for i in refreshed]


@pytest.mark.parametrize("vector", [False, True])
def test_web_batch_switch(studio, monkeypatch, vector):
    _, _, app = studio
    path = app.state.studio.db_path
    calls = []

    async def send(batch):
        calls.append(len(batch))
        with SongCacheDB(path) as db:
            db.activate(202)
        if vector:
            return [[1.0]] * len(batch)
        return [SongMusicProfile(song_id=n.song_id) for n in batch]

    provider = SimpleNamespace(
        cache_key="mock", embedding_model_name="fake", enrich_profiles=send, embed_texts=send, aclose=AsyncMock()
    )
    monkeypatch.setattr("qqmusic_smart_sorter.services.playlist_service.create_provider", lambda *a, **kw: provider)
    with SongCacheDB(path) as db:
        db.activate(12345)
        db.upsert_native([SongNativeFeatures(song_id=i, title=str(i)) for i in range(20, 33)])
        db.upsert_profiles([SongMusicProfile(song_id=i) for i in range(20, 33)], "mock")
    with TestClient(app) as c:
        suffix = "embeddings" if vector else "versions"
        monkeypatch.setattr("qqmusic_smart_sorter.web.routes.cache.provider_cache_key", lambda cfg: "mock")
        page = c.get("/api/cache/songs").json()
        response = c.post("/api/cache/refresh_" + suffix, json=dict(task_version=page["task_version"], confirm_all=True))
        assert response.status_code == 409 and len(calls) == 1
        if not vector:
            assert calls == [12]
        provider.aclose.assert_awaited_once()
