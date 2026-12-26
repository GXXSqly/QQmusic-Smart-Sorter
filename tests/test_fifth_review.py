"""Offline checks for stale library actions, results and playlist previews."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from rich.console import Console
from test_fourth_review import catalog
from test_p1_reliability_and_regression import BASE, _make_studio_env
from test_phase26 import _make_fake_song
from test_writeback import undo_request

from qqmusic_smart_sorter.config import Settings
from qqmusic_smart_sorter.providers import OutboundCancelled, SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.providers.send_policy import check_outbound
from qqmusic_smart_sorter.services.playlist_service import refresh_missing_version_profiles
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web import create_web_app
from qqmusic_smart_sorter.workflow import check_ai_workflow


@pytest.fixture
def studio(tmp_path, monkeypatch):
    return _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(i, str(i)) for i in (1, 2, 3)])


def seed(db, ids):
    db.upsert_native([SongNativeFeatures(song_id=i, title=str(i), lyric_snippet="private") for i in ids])
    db.upsert_profiles([SongMusicProfile(song_id=i) for i in ids], "mock")


@pytest.mark.parametrize("kind", ["versions", "embeddings"])
@pytest.mark.parametrize("change", ["missing", "scope", "replace", "policy", "account", "valid"])
def test_library_scope(studio, monkeypatch, kind, change):
    _, _, app = studio
    path = app.state.studio.db_path
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.cache.provider_cache_key", lambda *a, **kw: "mock")
    with SongCacheDB(path) as db:
        seed(db, [1, 21])
    calls = []

    async def send(batch):
        calls.append(batch)
        if kind == "embeddings":
            return [[0.1, 0.2]] * len(batch)
        return [SongMusicProfile(song_id=n.song_id, detected_version="original") for n in batch]

    provider = SimpleNamespace(
        cache_key="mock", embedding_model_name="fake", enrich_profiles=send, embed_texts=send, aclose=AsyncMock()
    )
    monkeypatch.setattr("qqmusic_smart_sorter.services.playlist_service.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as c:
        page = c.get("/api/cache/songs?scope=account").json()
        body = dict(scope="account", task_version=page.get("task_version"))
        with SongCacheDB(path) as db:
            if change == "replace":
                db.delete_song_cache(1)
                seed(db, [1])
            if change == "account":
                db.activate(202)
                db.activate(12345)
            if change == "policy":
                db.set_lyric_privacy(False)
        if change == "scope":
            body.update(scope="all", confirm_all=True)
        if change == "missing":
            body = {}
        r = c.post("/api/cache/refresh_" + kind, json=body)
        if change != "valid":
            assert r.status_code == 409 and calls == []
            return
        assert page["missing_version_count"] == page["missing_embedding_count"] == 1
        assert r.is_success and r.json()["updated_count"] == 1 and len(calls[0]) == 1
        if kind == "versions":
            assert calls[0][0].song_id == 1
        with SongCacheDB(path) as db:
            outside = db.get_profile_map([21], "mock")[21]
            assert not outside.embedding and not outside.detected_version


def test_explicit_clear_survives_process_env(tmp_path, monkeypatch):
    url = "https://a.invalid/v1"
    for k, v in dict(
        AI_PROVIDER="openai_compatible",
        OPENAI_BASE_URL=url,
        OPENAI_KEY_ENDPOINT=url,
        OPENAI_API_KEY="old-marker",
        OPENAI_MODEL="test",
    ).items():
        monkeypatch.setenv("QMSS_" + k, v)
    env = tmp_path / ".env"

    def read():
        return Settings(_env_file=env, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s")

    a, b = [create_web_app(read(), env_path=env) for _ in range(2)]
    with TestClient(a) as c, TestClient(b) as d:
        version = c.get("/api/settings").json()["config_version"]
        assert read().openai_api_key == "old-marker"
        result = c.put(
            "/api/settings", json=dict(config_version=version, ai_provider="native_only", clear_openai_api_key=True)
        )
        assert result.is_success
        assert "old-marker" not in env.read_text() and "old-marker" not in result.text
        assert not d.get("/api/settings").json()["has_openai_api_key"]
        assert read().ai_provider.value == "native_only" and not read().openai_api_key


@pytest.mark.asyncio
@pytest.mark.parametrize("lyric", [True, False])
async def test_delete_unsent_batch(studio, lyric):
    cfg, _, app = studio
    path = app.state.studio.db_path
    seen = []

    async def send(batch):
        seen.extend(n.song_id for n in batch)
        if not lyric:
            assert not any(n.lyric_snippet for n in batch)
        with SongCacheDB(path) as other:
            other.delete_song_cache(last)
        return [SongMusicProfile(song_id=n.song_id, detected_version="original") for n in batch]

    provider = SimpleNamespace(cache_key="mock", enrich_profiles=send)
    with SongCacheDB(path) as db:
        seed(db, range(20, 33))
        last = db.list_natives_missing_version("mock")[-1].song_id
        await refresh_missing_version_profiles(cfg.model_copy(update={"include_lyric": lyric}), db, provider=provider)
        assert last not in seen and len(seen) == 12


@pytest.mark.parametrize("cloud", [True, False])
@pytest.mark.parametrize("reason", ["env", "account"])
def test_late_profile(studio, tmp_path, monkeypatch, cloud, reason):
    cfg, _, _ = studio
    env = tmp_path / ".env"
    app = create_web_app(cfg, env_path=env)
    path = app.state.studio.db_path

    async def analyze(batch):
        if reason == "env":
            env.write_text("QMSS_INCLUDE_LYRIC=false")
        else:
            with SongCacheDB(path) as db:
                db.activate(202)
        return [SongMusicProfile(song_id=n.song_id, primary_genre="late") for n in batch]

    provider = SimpleNamespace(cache_key="native_only", enrich_profiles=analyze, aclose=AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as c:
        r = c.post(BASE + "load", json=dict(catalog_version=catalog(c), refresh_ai=True, force_cloud=cloud))
        assert r.status_code == 409
        provider.aclose.assert_awaited_once()
    with SongCacheDB(path) as db:
        for key in ["native_only", "native_only:v1"]:
            assert all(p.primary_genre != "late" for p in db.get_profile_map([1, 2, 3], key).values())


@pytest.mark.parametrize("undo", [False, True])
def test_drift_invalidates(studio, undo):
    cfg, cloud, app = studio
    with TestClient(app) as c:
        p = c.post(BASE + "load", json=dict(catalog_version=catalog(c))).json()
        plan = c.post(
            BASE + "evaluate_custom",
            json=dict(ordered_indices=[1, 0, 2], source_version=p["source_version"], operation_id=p["operation_id"]),
        ).json()
        url = BASE + "apply"
        body = {k: plan[k] for k in ("ordered_indices", "mode", "operation_id")}
        if undo:
            snap = c.post(url, json=body).json()["snapshot_id"]
            url, body = undo_request(c, snap)
        cloud.songs.sort(key=lambda x: -x.id)
        assert c.post(url, json=body).status_code == 409
        assert cloud.reorder_calls == int(undo)
        with SongCacheDB(app.state.studio.db_path) as db:
            assert db.tracks_stale(54)
    new = create_web_app(cfg)
    with TestClient(new) as c:
        assert c.post(BASE + "load", json=dict(catalog_version=catalog(c))).json()["load_source"] == "cloud"
        assert new.state.studio.loaded[54].tracks[0].song_id == 3


@pytest.mark.parametrize("action", ["preview", "evaluate_custom", "compare", "proof"])
def test_same_order_new_context(studio, action, monkeypatch):
    _, _, app = studio
    with TestClient(app) as c:
        body = dict(catalog_version=catalog(c))
        old = c.post(BASE + "load", json=body).json()
        monkeypatch.setattr(
            "qqmusic_smart_sorter.web.routes.playlists.provider_cache_key", lambda *a, **kw: "gemini_ai_studio:sample"
        )
        with SongCacheDB(app.state.studio.db_path) as db:
            db.upsert_profiles([SongMusicProfile(song_id=i) for i in (1, 2, 3)], "gemini_ai_studio:sample")
        version = c.get("/api/playlists").json()["engine"]["version"]
        new = c.post(BASE + "load", json=dict(**body, provider="gemini_ai_studio", engine_version=version)).json()
        assert new["provider_key"] != old["provider_key"]
        r = c.post(
            BASE + action,
            json=dict(source_version=old["source_version"], mode="smooth_flow", ordered_indices=[1, 0, 2]),
        )
        assert r.status_code == 409 and old["source_version"] != new["source_version"]
        for operation in (old["operation_id"], None):
            assert (
                c.post(
                    BASE + action,
                    json=dict(
                        source_version=new["source_version"],
                        operation_id=operation,
                        mode="smooth_flow",
                        ordered_indices=[1, 0, 2],
                    ),
                ).status_code
                == 409
            )
        assert new["operation_id"] == app.state.studio.loaded[54].operation_id


@pytest.mark.asyncio
async def test_cli_rechecks(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    cfg = Settings(_env_file=env, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s")

    async def send(batch):
        check_outbound()
        env.write_text("QMSS_AI_PROVIDER=native_only")
        check_outbound()
        pytest.fail("retry allowed")

    provider = SimpleNamespace(cache_key="mock", enrich_profiles=send, aclose=AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.workflow.create_provider", lambda *a, **kw: provider)
    with pytest.raises(OutboundCancelled):
        await check_ai_workflow(cfg, console=Console())
    provider.aclose.assert_awaited_once()
    check_outbound()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [0, 1])
async def test_native_refresh_does_not_overwrite_rebuilt(studio, kind):
    from qqmusic_smart_sorter.services.playlist_service import enrich_playlist_tracks

    _, cloud, app = studio
    path = app.state.studio.db_path

    async def fetch(song):
        with SongCacheDB(path) as other:
            other.delete_song_cache(1)
            other.upsert_native([SongNativeFeatures(song_id=1, title="new", song_type=kind)])
        return SongNativeFeatures(song_id=1, title="late")

    with SongCacheDB(path) as db:
        with pytest.raises(OutboundCancelled):
            await enrich_playlist_tracks(
                songs=cloud.songs[:1],
                tracks=[],
                db=db,
                fetch_native_fn=fetch,
                refresh_native=True,
                provider=SimpleNamespace(
                    cache_key="mock", enrich_profiles=AsyncMock(return_value=[SongMusicProfile(song_id=1)])
                ),
            )
        assert db.get_native_map([1])[1].title == "new"


@pytest.mark.asyncio
async def test_rebuilt_inputs_do_not_share_task(studio):
    import asyncio

    from qqmusic_smart_sorter.services.playlist_service import enrich_playlist_tracks

    _, cloud, app = studio
    path = app.state.studio.db_path
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def send(batch):
        calls.append(batch[0].title)
        started.set()
        await release.wait()
        return [SongMusicProfile(song_id=1, primary_genre=batch[0].title)]

    async def run():
        with SongCacheDB(path) as db:
            await enrich_playlist_tracks(
                songs=cloud.songs[:1],
                tracks=[],
                db=db,
                fetch_native_fn=AsyncMock(),
                refresh_ai=True,
                provider=SimpleNamespace(cache_key="mock", enrich_profiles=send),
                provider_scope="demo",
            )

    with SongCacheDB(path) as db:
        db.upsert_native([SongNativeFeatures(song_id=1, title="old")])
        task = asyncio.create_task(run())
        await asyncio.wait_for(started.wait(), 3)
        db.delete_song_cache(1)
        db.upsert_native([SongNativeFeatures(song_id=1, title="new")])
        second = asyncio.create_task(run())
        await asyncio.get_running_loop().run_in_executor(None, lambda: None)
        release.set()
        a, b = await asyncio.gather(task, second, return_exceptions=True)
        assert isinstance(a, OutboundCancelled) and b is None
        assert calls == ["old", "new"] and db.get_profile_map([1], "mock")[1].primary_genre == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["QMSS_AI_PROVIDER=native_only", "QMSS_OPENAI_API_KEY=", "QMSS_OPENAI_BASE_URL=https://b.invalid"]
)
@pytest.mark.parametrize("fallback", [False, True])
async def test_cli_sdk_stops_retry(tmp_path, monkeypatch, change, fallback):
    from test_review_regressions import _FakeCompletions, _openai_provider

    env = tmp_path / ".env"
    cfg = Settings(_env_file=env, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s")

    def modify():
        env.write_text(change)
        if fallback:
            exc = RuntimeError("response_format unsupported")
            exc.status_code = 400
            raise exc

    completions = _FakeCompletions([modify])
    provider = _openai_provider(monkeypatch, completions)
    monkeypatch.setattr("qqmusic_smart_sorter.workflow.create_provider", lambda *a, **kw: provider)
    with pytest.raises(OutboundCancelled):
        await check_ai_workflow(cfg, console=Console())
    assert len(completions.bodies) == 1
    check_outbound()


@pytest.mark.parametrize("kind", ["versions", "embeddings"])
def test_all_scope_requires_confirmation_and_same_configuration(studio, kind, monkeypatch):
    _, _, app = studio
    create = AsyncMock()
    monkeypatch.setattr("qqmusic_smart_sorter.services.playlist_service.create_provider", create)
    with TestClient(app) as c:
        task = c.get("/api/cache/songs").json()["task_version"]
        url = "/api/cache/refresh_" + kind
        assert c.post(url, json=dict(task_version=task)).status_code == 409
        state = app.state.studio
        state.apply_updated_settings(state.settings.model_copy(update={"openai_model": "new"}))
        assert c.post(url, json=dict(task_version=task, confirm_all=True)).status_code == 409
        create.assert_not_called()


@pytest.mark.asyncio
async def test_clear_before_sdk_retry(studio, monkeypatch):
    from test_review_regressions import _FakeCompletions, _openai_provider

    cfg, _, app = studio
    path = app.state.studio.db_path

    def delete():
        with SongCacheDB(path) as db:
            db.delete_song_cache(25)

    completions = _FakeCompletions([delete])
    provider = _openai_provider(monkeypatch, completions)
    with SongCacheDB(path) as db:
        seed(db, [25])
        db.upsert_profiles([SongMusicProfile(song_id=25)], provider.cache_key)
        with pytest.raises(OutboundCancelled):
            await refresh_missing_version_profiles(cfg, db, provider=provider)
    assert len(completions.bodies) == 1


def test_late_drift_keeps_newer_cache(studio):
    _, cloud, app = studio
    path = app.state.studio.db_path
    with TestClient(app) as c:
        p = c.post(BASE + "load", json=dict(catalog_version=catalog(c))).json()
        plan = c.post(
            BASE + "evaluate_custom",
            json=dict(ordered_indices=[1, 0, 2], source_version=p["source_version"], operation_id=p["operation_id"]),
        ).json()
        original = cloud.get_playlist_all_songs

        async def read(*args, **kwargs):
            with SongCacheDB(path) as db:
                cached = db.load_playlist_tracks_cache(54)
                db.save_playlist_tracks_cache(
                    dirid=54, tid=cloud.tid, title="newer", declared_total=3, tracks=list(reversed(cached.tracks))
                )
            return await original(*args, **kwargs)

        cloud.songs.reverse()
        cloud.get_playlist_all_songs = read
        assert (
            c.post(BASE + "apply", json={k: plan[k] for k in ("ordered_indices", "mode", "operation_id")}).status_code
            == 409
        )
        assert not cloud.reorder_calls
        with SongCacheDB(path) as db:
            assert not db.tracks_stale(54) and db.load_playlist_tracks_cache(54).title == "newer"
