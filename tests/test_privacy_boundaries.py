"""Offline outbound-boundary regressions. No real SDK connections."""

import logging
from types import SimpleNamespace

import pytest
from fixtures_offline import StudioClient as TestClient

from qqmusic_smart_sorter.config import Settings
from qqmusic_smart_sorter.providers import SongNativeFeatures
from qqmusic_smart_sorter.providers.prompts import serialize_songs_for_prompt
from qqmusic_smart_sorter.providers.retry import async_retry_with_backoff
from qqmusic_smart_sorter.services.playlist_service import enrich_playlist_tracks, refresh_missing_version_profiles
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web.app import create_web_app


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:9001/v1",
        "http://localhost:9000/v2",
        "https://localhost:9000/v1",
        "http://other.invalid:9000/v1",
    ],
)
def test_key_bound_to_service(tmp_path, monkeypatch, endpoint):
    secret = "opaque-test-marker"
    original = "http://localhost:9000/v1"
    env = tmp_path / ".env"
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path,
        QMSS_SNAPSHOT_DIR=tmp_path / "snap",
        QMSS_AI_PROVIDER="openai_compatible",
        QMSS_OPENAI_MODEL="local",
        QMSS_OPENAI_API_KEY=secret,
        QMSS_OPENAI_BASE_URL=original,
    )
    keys = []

    async def probe(candidate):
        keys.append(candidate.openai_api_key)
        raise RuntimeError(secret)

    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.settings.test_ai_provider_connectivity", probe)
    with TestClient(create_web_app(settings, env_path=env)) as client:
        for url in (original + "/", endpoint):
            r = client.post("/api/settings/test_ai", json={"openai_base_url": url, "openai_api_key": ""})
            assert r.status_code == 502 and secret not in r.text
        assert keys == [secret, None]
        assert client.put("/api/settings", json={"config_version": client.get("/api/settings").json()["config_version"], "openai_base_url": endpoint, "include_lyric": False}).is_success
        saved = Settings(_env_file=env)
        assert not saved.openai_api_key and not saved.include_lyric
        assert client.put("/api/settings", json={"config_version": client.get("/api/settings").json()["config_version"], "openai_api_key": "replacement"}).is_success
        assert Settings(_env_file=env).openai_api_key == "replacement"
        assert client.put("/api/settings", json={"config_version": client.get("/api/settings").json()["config_version"], "clear_openai_api_key": True}).is_success
        assert not Settings(_env_file=env).openai_api_key
        for bad in ("https://user:pass@localhost", "https://localhost/?key=x", "https://localhost/#x"):
            assert client.put("/api/settings", json={"config_version": client.get("/api/settings").json()["config_version"], "openai_base_url": bad}).status_code == 400
        assert secret not in client.post("/api/settings/test_ai", json={"gemini_api_key": [secret]}).text


@pytest.mark.asyncio
async def test_cached_lyrics_never_reach_disabled_requests_or_retries(tmp_path, caplog):
    marker = "test-lyric-marker"
    native = SongNativeFeatures(
        song_id=1, title="fixture", lyric_snippet=marker * 20, related_playlist_titles=[f"list{i}" for i in range(6)]
    )
    requests = []

    class Provider:
        cache_key = "test"

        async def enrich_profiles(self, songs):
            async def request():
                requests.append(serialize_songs_for_prompt(songs))
                raise TimeoutError("opaque-error-marker")

            await async_retry_with_backoff(request, max_retries=1, base_delay=0)

    with SongCacheDB(tmp_path / "cache") as db, caplog.at_level(logging.WARNING):
        db.upsert_native([native])
        with pytest.raises(TimeoutError):
            await enrich_playlist_tracks(
                songs=[SimpleNamespace(id=1)],
                tracks=[],
                db=db,
                provider=Provider(),
                fetch_native_fn=None,
                include_lyric=False,
            )
        db.list_natives_missing_version = lambda key: [native]
        with pytest.raises(TimeoutError):
            await refresh_missing_version_profiles(
                Settings(_env_file=None, QMSS_INCLUDE_LYRIC=False), db, provider=Provider()
            )
        assert db.get_native_map([1])[1].lyric_snippet == native.lyric_snippet
    assert len(requests) == 4 and all(marker not in body for body in requests)
    assert "opaque-error-marker" not in caplog.text
    body = serialize_songs_for_prompt([native])
    assert native.lyric_snippet[:140] in body and native.lyric_snippet[:141] not in body
    assert "list3" in body and "list4" not in body


def test_runtime_sdk_binding_and_clear(monkeypatch, tmp_path):
    from qqmusic_smart_sorter.providers import create_provider
    from qqmusic_smart_sorter.services import merge_settings_patch, update_env_file

    calls = []
    monkeypatch.setattr(
        "qqmusic_smart_sorter.providers.openai_compat.AsyncOpenAI",
        lambda **kw: calls.append((kw["base_url"], kw["api_key"])),
    )
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.DefaultAsyncHttpxClient", lambda **kw: None)
    cfg = Settings(
        _env_file=None,
        QMSS_AI_PROVIDER="openai_compatible",
        QMSS_OPENAI_MODEL="test",
        QMSS_OPENAI_BASE_URL="https://host.invalid/v1",
        QMSS_OPENAI_API_KEY="old-marker",
    )
    create_provider(cfg)
    for url in ("https://host.invalid/v2", "http://localhost:8001/v1"):
        create_provider(cfg.model_copy(update={"openai_base_url": url}))
    assert calls[0][1] == "old-marker"
    assert all(key == "local-no-key-required" for _, key in calls[1:])
    _, patch = merge_settings_patch(cfg, openai_api_key="new-marker", openai_base_url="https://host.invalid/v2")
    env = tmp_path / ".env"
    update_env_file(env, patch)
    update_env_file(env, {"QMSS_OPENAI_BASE_URL": "https://different.invalid/v2"})
    assert not Settings(_env_file=env).openai_api_key
