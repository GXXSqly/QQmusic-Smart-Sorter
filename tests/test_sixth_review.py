"""Sixth review: offline races at the send, verification and reuse boundaries."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from fixtures_offline import StudioClient
from test_fifth_review import seed
from test_p1_reliability_and_regression import BASE, _make_studio_env
from test_phase26 import _make_fake_song
from test_writeback import preview, undo_request

from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.providers.send_policy import check_outbound
from qqmusic_smart_sorter.qqmusic.client import SafeQQMusicClient
from qqmusic_smart_sorter.services.playlist_service import patrol_playlists_diff, refresh_missing_version_profiles
from qqmusic_smart_sorter.storage import SongCacheDB

# Bind only to the in-memory fake, never open a live client.
_fake_reorder = SafeQQMusicClient.reorder_songs_safe


@pytest.fixture
def studio(tmp_path, monkeypatch):
    return _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(i, str(i)) for i in (1, 2, 3)])


def confirmation(client, undo):
    assert client.post(BASE + "load", json={}).is_success
    body = preview(client, [1, 0, 2])
    if undo:
        return undo_request(client, client.post(BASE + "apply", json=body).json()["snapshot_id"])
    return BASE + "apply", body


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize("phase", ["before_claim", "rate_limit", "finish", "drift"])
def test_cloud_races(studio, monkeypatch, undo, phase):
    _, cloud, app = studio
    path = app.state.studio.db_path
    with StudioClient(app) as c:
        url, body = confirmation(c, undo)
        original = cloud.reorder_calls

        async def patrol():
            cloud.songs.sort(key=lambda x: -x.id)
            cloud.update_time += 10
            with SongCacheDB(path) as db:
                await patrol_playlists_diff(cloud, db, active_dirid=54)

        if phase == "rate_limit":
            monkeypatch.setattr("qqmusic_smart_sorter.services.writeback.SafeQQMusicClient", type(cloud))
            cloud._polite_pause = patrol

            async def send(**kwargs):
                cloud.reorder_calls += 1
                return True

            cloud.raw = SimpleNamespace(songlist=SimpleNamespace(reorder_songs=send))
            cloud.reorder_songs_safe = _fake_reorder.__get__(cloud)
        elif phase == "before_claim":
            read = cloud.get_playlist_all_songs

            async def read_then_change(*args, **kwargs):
                cloud.get_playlist_all_songs = read
                result = await read(*args, **kwargs)
                await patrol()
                return result

            cloud.get_playlist_all_songs = read_then_change
        elif phase == "finish":
            calls = 0
            listing = cloud.list_created_playlists

            async def final():
                nonlocal calls
                calls += 1
                if calls == 3:
                    cloud.list_created_playlists = listing
                    await patrol()
                return await listing()

            cloud.list_created_playlists = final
        else:
            cloud.songs.sort(key=lambda x: -x.id)
        r = c.post(url, json=body)
        assert cloud.reorder_calls == original + int(phase == "finish")
        if phase == "drift":
            assert r.status_code == 409
            before = cloud.get_detail_calls
            result = c.post("/api/diff", json={"active_dirid": 54})
            assert result.is_success and cloud.get_detail_calls == before + 1
            assert result.json()["diffs"][0]["order_drifted"]
        elif phase == "finish":
            assert r.is_success and r.json()["status"] == "verified"
            with SongCacheDB(path) as db:
                assert db.tracks_stale(54)
                assert db.load_playlist_tracks_cache(54).tracks[0]["song_id"] == 3
            assert c.post(BASE + "load", json={}).json()["load_source"] == "cloud"
        else:
            assert r.status_code == 409
        with SongCacheDB(path) as db:
            assert db.load_playlist_tracks_cache(54).tracks[0]["song_id"] == 3
            assert not db._conn.execute("SELECT 1 FROM playlist_operations WHERE status='pending'").fetchone()


@pytest.mark.parametrize("action", ["preview", "load"])
@pytest.mark.parametrize("cloud", [True, False])
def test_rebuild_inputs(studio, cloud, action):
    _, _, app = studio
    with StudioClient(app) as c:
        p = c.post(BASE + "load", json={"force_cloud": cloud}).json()
        with SongCacheDB(app.state.studio.db_path) as db:
            db.delete_song_cache(1)
            db.upsert_native([SongNativeFeatures(song_id=1, title="fresh")])
            db.upsert_profiles([SongMusicProfile(song_id=1, primary_genre="fresh")], p["provider_key"])
        if action == "preview":
            assert c.post(BASE + action, json={"mode": "smooth_flow"}).status_code == 409
        r = c.post(BASE + "load", json={}).json()
        assert r["load_source"] != "memory"
        ctx = app.state.studio.loaded[54]
        assert ctx.tracks[0].title == ctx.natives[0].title == ctx.profiles[0].primary_genre == "fresh"


@pytest.mark.parametrize("kind", ["versions", "embeddings"])
@pytest.mark.parametrize("change", ["type", "membership", "retry"])
def test_account_inputs(studio, monkeypatch, kind, change):
    _, cloud, app = studio
    path = app.state.studio.db_path
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.cache.provider_cache_key", lambda *a, **kw: "mock")
    with SongCacheDB(path) as db:
        ids = list(range(1, 14)) if change != "type" else [1]
        seed(db, ids)
        db.save_playlist_tracks_cache(
            dirid=54,
            tid=cloud.tid,
            title="list",
            declared_total=len(ids),
            tracks=[{"song_id": i, "song_type": 0} for i in ids],
            cloud_update_time=1,
        )
        db.save_playlist_state(dirid=54, tid=cloud.tid, title="list", song_ids=ids, song_pairs=[(i, 0) for i in ids])
        if change == "type":
            db.delete_song_cache(1)
            db.upsert_native([SongNativeFeatures(song_id=1, title="wrong", song_type=1)])
            db.upsert_profiles([SongMusicProfile(song_id=1)], "mock")
    calls = []

    async def send(batch):
        calls.append(len(batch))
        with SongCacheDB(path) as db:
            db.save_playlist_catalog([(54, 123, "replacement", 1, 1)])
        if change == "retry":
            check_outbound()
            calls.append(-1)
        if kind == "embeddings":
            return [[0.2, 0.3]] * len(batch)
        return [SongMusicProfile(song_id=n.song_id, detected_version="original") for n in batch]

    provider = SimpleNamespace(
        cache_key="mock", embedding_model_name="fake", enrich_profiles=send, embed_texts=send, aclose=AsyncMock()
    )
    monkeypatch.setattr("qqmusic_smart_sorter.services.playlist_service.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as c:
        page = c.get("/api/cache/songs?scope=account").json()
        r = c.post("/api/cache/refresh_" + kind, json=dict(scope="account", task_version=page["task_version"]))
        if change == "type":
            assert calls == []
            assert page["missing_version_count"] == page["missing_embedding_count"] == 0
        else:
            assert r.status_code == 409 and len(calls) == 1
            with SongCacheDB(path) as db:
                assert all(not p.embedding and not p.detected_version for p in db.get_profile_map(ids, "mock").values())


@pytest.mark.parametrize("cloud", [True, False])
def test_superseded_consumer_cannot_retry(studio, monkeypatch, cloud):
    _, _, app = studio
    calls = []

    async def analyze(batch):
        check_outbound()
        calls.append(1)
        app.state.studio.progress.pop(54)
        check_outbound()
        calls.append(2)
        return []

    provider = SimpleNamespace(cache_key="native_only", enrich_profiles=analyze, aclose=AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with StudioClient(app) as c:
        r = c.post(BASE + "load", json=dict(force_cloud=cloud, refresh_ai=True))
        assert r.status_code == 409 and calls == [1]
        provider.aclose.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_version_preserves_profile(studio, partial):
    cfg, _, app = studio

    async def analyze(batch):
        return [
            SongMusicProfile(
                song_id=n.song_id, energy=5.5, detected_version="original" if partial and n.song_id == 1 else ""
            )
            for n in batch
        ]

    provider = SimpleNamespace(cache_key="mock", enrich_profiles=analyze)
    with SongCacheDB(app.state.studio.db_path) as db:
        db.upsert_profiles([SongMusicProfile(song_id=i, energy=9, embedding=[0.1, 0.2]) for i in [1, 2]], "mock")
        result = await refresh_missing_version_profiles(cfg, db, provider=provider)
        rows = db.get_profile_map([1, 2], "mock")
        assert all(p.energy == 9 and p.embedding == [0.1, 0.2] for p in rows.values())
        assert not result.ok and result.updated_count == int(partial) and result.remaining_missing == 2 - int(partial)


@pytest.mark.parametrize("patrol", [True, False])
def test_override_requires_current_selection(studio, monkeypatch, patrol, tmp_path):
    from qqmusic_smart_sorter.web import create_web_app

    cfg, _, _ = studio
    app = create_web_app(cfg, env_path=tmp_path / ".env")
    calls = []

    async def analyze(batch):
        calls.extend(n.title for n in batch)
        return [SongMusicProfile(song_id=n.song_id) for n in batch]

    provider = SimpleNamespace(cache_key="mock", enrich_profiles=analyze, aclose=AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as c:
        previous = c.get("/api/playlists").json().get("engine", {}).get("version")
        v = c.get("/api/settings").json()["config_version"]
        assert c.put(
            "/api/settings", json={"config_version": v, "include_lyric": False, "ai_provider": "native_only"}
        ).is_success
        data = (c.post("/api/diff", json={}) if patrol else c.get("/api/playlists")).json()
        body = dict(
            provider="gemini_ai_studio", catalog_version=data["playlists"][0]["catalog_version"], refresh_ai=True
        )
        for version in [None, previous]:
            assert c.post(BASE + "load", json=dict(**body, engine_version=version)).status_code == 409
        assert not calls
        default = c.post(BASE + "load", json={"catalog_version": body["catalog_version"]})
        assert default.is_success and default.json()["is_native_engine"] and not calls
        assert data["engine"]["default_provider"] == "native_only" and not data["engine"]["include_lyric"]
        assert c.post(BASE + "load", json=dict(**body, engine_version=data["engine"]["version"])).is_success
        assert len(calls) == 3


@pytest.mark.parametrize("undo", [False, True])
def test_cli_drift_patrol(studio, monkeypatch, undo):
    import asyncio
    import io
    from contextlib import asynccontextmanager

    from rich.console import Console

    from qqmusic_smart_sorter import workflow

    cfg, cloud, app = studio
    with StudioClient(app) as client:
        url, body = confirmation(client, undo)
        cloud.songs.sort(key=lambda s: -s.id)
        assert client.post(url, json=body).status_code == 409

    @asynccontextmanager
    async def opened(*args, **kwargs):
        yield cloud

    with SongCacheDB(app.state.studio.db_path) as db:
        session = db.session()
    monkeypatch.setattr(workflow, "_require_account", AsyncMock(return_value=(object(), session)))
    monkeypatch.setattr(workflow, "SafeQQMusicClient", opened)
    before = cloud.get_detail_calls
    stream = io.StringIO()
    asyncio.run(workflow.diff_playlists_workflow(cfg, console=Console(file=stream, width=160)))
    assert "顺序已在外部调整" in stream.getvalue()
    assert cloud.get_detail_calls == before + 1
    with SongCacheDB(app.state.studio.db_path) as db:
        assert not db.tracks_stale(54)


@pytest.mark.parametrize("engine", ["openai", "gemini"])
@pytest.mark.parametrize("partial", [False, True])
def test_real_adapter_version_patch(studio, monkeypatch, engine, partial):
    import json

    from test_review_regressions import _openai_provider

    from qqmusic_smart_sorter.providers.gemini import GeminiProvider

    _, _, app = studio
    item = SongMusicProfile(song_id=1, energy=3, detected_version="cover").model_dump()
    reply = json.dumps({"profiles": [item] if partial else []})
    if engine == "openai":
        send = AsyncMock(
            return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])
        )
        provider = _openai_provider(monkeypatch, SimpleNamespace(create=send))
    else:
        send = AsyncMock(return_value=SimpleNamespace(text=reply))
        client = SimpleNamespace(
            aio=SimpleNamespace(models=SimpleNamespace(generate_content=send), aclose=AsyncMock()), close=lambda: None
        )
        monkeypatch.setattr("qqmusic_smart_sorter.providers.gemini.genai.Client", lambda **kw: client)
        provider = GeminiProvider(api_key="mock")
    key = provider.cache_key
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.cache.provider_cache_key", lambda *a, **kw: key)
    monkeypatch.setattr("qqmusic_smart_sorter.services.playlist_service.create_provider", lambda *a, **kw: provider)
    path = app.state.studio.db_path
    with SongCacheDB(path) as db:
        db.upsert_profiles([SongMusicProfile(song_id=i, energy=9, embedding=[0.1, 0.2]) for i in (1, 2)], key)
    with TestClient(app) as c:
        token = c.get("/api/cache/songs").json()["task_version"]
        r = c.post("/api/cache/refresh_versions", json=dict(task_version=token, confirm_all=True))
        assert r.status_code == 200, r.text
        result = r.json()
        assert not result["ok"] and result["remaining_missing"] == 2 - int(partial)
        assert result["updated_count"] == int(partial) and "仍缺" in result["message"]
        send.assert_awaited_once()
    with SongCacheDB(path) as db:
        rows = db.get_profile_map([1, 2], key)
        assert all(p.energy == 9 and p.embedding == [0.1, 0.2] for p in rows.values())
        assert rows[2].detected_version == ""
        assert rows[1].detected_version == ("cover" if partial else "")


@pytest.mark.asyncio
async def test_shared_task_with_one_live_waiter(tmp_path):
    import asyncio

    from qqmusic_smart_sorter.services.playlist_service import coalesce_ai_enrichment

    db_path = tmp_path / "songs.db"
    started, release = asyncio.Event(), asyncio.Event()
    allowed = [True, True]
    calls = []

    async def send(songs):
        started.set()
        await release.wait()
        check_outbound()
        calls.append(len(songs))
        return [SongMusicProfile(song_id=1)]

    provider = SimpleNamespace(cache_key="mock", enrich_profiles=send)

    async def load(i):
        with SongCacheDB(db_path) as db:
            return await coalesce_ai_enrichment(
                missing_ai=[SongNativeFeatures(song_id=1, title="same")],
                db=db,
                provider=provider,
                include_lyric=True,
                is_current=lambda: allowed[i],
            )

    a = asyncio.create_task(load(0))
    await asyncio.wait_for(started.wait(), 2)
    b = asyncio.create_task(load(1))
    await asyncio.sleep(0)
    allowed[0] = False
    release.set()
    await asyncio.gather(a, b)
    assert calls == [1]


def test_settings_default_path_is_sandboxed(studio, tmp_path):
    _, _, app = studio
    assert app.state.studio.env_path == tmp_path / ".env"


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("cloud", [True, False])
def test_superseded_sdk_send(studio, monkeypatch, cloud, fallback):
    from test_review_regressions import _FakeCompletions, _openai_provider

    _, _, app = studio

    def change():
        app.state.studio.progress.pop(54)
        if fallback:
            exc = RuntimeError("response_format unsupported")
            exc.status_code = 400
            raise exc

    completions = _FakeCompletions([change])
    provider = _openai_provider(monkeypatch, completions)
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with StudioClient(app) as c:
        r = c.post(BASE + "load", json=dict(force_cloud=cloud, refresh_ai=True))
        assert r.status_code == 409 and len(completions.bodies) == 1
        with SongCacheDB(app.state.studio.db_path) as db:
            assert not db.get_profile_map([1, 2, 3], provider.cache_key)


@pytest.mark.parametrize("variant", ["mixed", "legacy", "stale", "removed"])
def test_ambiguous_membership_is_not_authority(studio, variant):
    _, cloud, app = studio
    with SongCacheDB(app.state.studio.db_path) as db:
        if variant == "stale":
            db.mark_tracks_stale(54)
        elif variant == "removed":
            db.save_playlist_catalog([])
        else:
            tracks = (
                [{"song_id": 1}]
                if variant == "legacy"
                else [{"song_id": 1, "song_type": 0}, {"song_id": 1, "song_type": 1}]
            )
            db.save_playlist_tracks_cache(
                dirid=54, tid=cloud.tid, title="list", declared_total=len(tracks), tracks=tracks
            )
        assert not db.get_active_account_song_ids()
