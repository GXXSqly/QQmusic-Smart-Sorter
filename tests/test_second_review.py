"""Second-review reproductions. Fake clients, isolated settings and temporary SQLite only."""

import asyncio
import io
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fixtures_offline import StudioClient as TestClient
from rich.console import Console
from test_p1_reliability_and_regression import BASE, _make_studio_env
from test_phase26 import _FakeCloudClient, _make_fake_song, _seed_playlist_db
from test_review_regressions import (
    A2,
    LYRIC_MARKER,
    A,
    B,
    _cli_env,
    _FakeCompletions,
    _openai_provider,
    _song,
)
from typer.testing import CliRunner

from qqmusic_smart_sorter import cli, phase0, workflow
from qqmusic_smart_sorter.config import Settings
from qqmusic_smart_sorter.providers import OutboundCancelled, create_provider
from qqmusic_smart_sorter.providers.gemini import GeminiProvider
from qqmusic_smart_sorter.providers.send_policy import reset_lyric_gate, set_lyric_gate
from qqmusic_smart_sorter.qqmusic import SafeQQMusicClient
from qqmusic_smart_sorter.services import account_service
from qqmusic_smart_sorter.services.playlist_service import ordered_identity, patrol_playlists_diff
from qqmusic_smart_sorter.services.privacy import set_lyric_privacy, shared_lyric_gate
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web import create_web_app

ROOT = Path(__file__).resolve().parents[1]


def test_settings_stale_save_and_restart(tmp_path, monkeypatch):
    for name in ("API_KEY", "KEY_ENDPOINT", "BASE_URL"):
        monkeypatch.delenv("QMSS_OPENAI_" + name, raising=False)
    env = tmp_path / ".env"
    a, b = "https://a.invalid/v1", "https://b.invalid/v2"
    env.write_text(f"QMSS_OPENAI_BASE_URL={a}\nQMSS_OPENAI_API_KEY=legacy\n", encoding="utf8")

    def load():
        return Settings(
            _env_file=env,
            QMSS_DATA_DIR=tmp_path,
            QMSS_SNAPSHOT_DIR=tmp_path / "s",
            QMSS_AI_PROVIDER="openai_compatible",
            QMSS_OPENAI_MODEL="test",
        )

    assert load().openai_api_key is None
    with (
        TestClient(create_web_app(load(), env_path=env)) as one,
        TestClient(create_web_app(load(), env_path=env)) as two,
    ):
        old = one.get("/api/settings").json()["config_version"]
        assert two.put("/api/settings", json={"config_version": two.get("/api/settings").json()["config_version"], "openai_base_url": b, "openai_api_key": "marker-b"}).is_success
        stale = dict(openai_base_url=a, openai_api_key="", include_lyric=False, config_version=old)
        assert one.put("/api/settings", json=stale).status_code == 409
        assert two.put("/api/settings", json=stale).status_code == 409
        assert one.get("/api/settings").json()["openai_base_url"] == b
        assert one.put("/api/settings", json={"config_version": one.get("/api/settings").json()["config_version"], "include_lyric": False}).is_success
    sdk = Mock()
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.AsyncOpenAI", sdk)
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.DefaultAsyncHttpxClient", Mock())
    create_provider(load())
    assert sdk.call_args.kwargs["api_key"] == "marker-b"
    assert sdk.call_args.kwargs["base_url"].rstrip("/") == b
    env.write_text(env.read_text().replace("b.invalid/v2", "a.invalid/v1", 1), encoding="utf8")
    assert load().openai_api_key is None


@pytest.mark.asyncio
async def test_other_process_disables_lyrics_during_cli_retry(tmp_path, monkeypatch):
    path = tmp_path / "songs_profile.db"
    set_lyric_privacy(path, True)

    def disable():
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; "
                "from qqmusic_smart_sorter.services.privacy import set_lyric_privacy; "
                "set_lyric_privacy(Path(sys.argv[1]), False)",
                str(path),
            ],
            check=True,
        )

    calls = _FakeCompletions([disable, "ok"])
    provider = _openai_provider(monkeypatch, calls)
    client = SimpleNamespace(fetch_song_native_features=AsyncMock(return_value=_song(1)))
    with SongCacheDB(path) as db, pytest.raises(OutboundCancelled):
        await workflow._enrich_with_rich_progress(
            client=client,
            songs=[_make_fake_song(1, "A")],
            tracks=[],
            db=db,
            provider=provider,
            include_lyric=True,
            refresh_native=False,
            refresh_ai=False,
            console=Console(file=io.StringIO()),
        )
    assert len(calls.bodies) == 1 and LYRIC_MARKER in calls.bodies[0]
    assert not shared_lyric_gate(path, True)()


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
async def test_native_lyric_policy_after_pause_and_before_retry(tmp_path, retry):
    path = tmp_path / "songs_profile.db"
    set_lyric_privacy(path, True)
    client = SafeQQMusicClient(A, delay_min=0, delay_max=0)
    pauses = 0

    async def pause():
        nonlocal pauses
        pauses += 1
        if pauses == 1 + int(retry):
            set_lyric_privacy(path, False)

    client._polite_pause = pause
    call = AsyncMock(side_effect=TimeoutError())
    token = set_lyric_gate(shared_lyric_gate(path, True))
    try:
        with pytest.raises(OutboundCancelled):
            await client._call_native_endpoint("get_lyric", 1, call, max_retries=1, retry_delay=0)
        assert call.await_count == int(retry)
    finally:
        reset_lyric_gate(token)


@pytest.mark.parametrize("back", [False, True])
def test_phase0_late_refresh_and_qr_callback(tmp_path, monkeypatch, back):
    settings, box, path = _cli_env(tmp_path, monkeypatch, A)
    studio = create_web_app(settings, env_path=tmp_path / ".env").state.studio
    before = account_service.snapshot(path, studio.make_store())

    async def validate(store, **kwargs):
        assert not kwargs["persist_refreshed"]
        account_service.save_new_login(path, store, B, before)
        if back:
            account_service.save_new_login(path, store, A, account_service.snapshot(path, store))
        return A2

    monkeypatch.setattr(phase0, "load_or_refresh_credential", validate)
    with pytest.raises(account_service.LoginChangedError):
        asyncio.run(phase0._ensure_credential(settings, login_method="wx", console=Console(file=io.StringIO())))
    with pytest.raises(account_service.LoginChangedError):
        asyncio.run(studio.on_login_authenticated(A2, before))
    assert box["cred"] == (A if back else B) and A2 not in box["saves"]
    assert studio.begin_session()[0] == box["cred"].musicid


@pytest.mark.parametrize("command", ["whoami", "login", "logout"])
def test_cli_auth_errors_are_redacted(tmp_path, monkeypatch, command):
    settings, _, _ = _cli_env(tmp_path, monkeypatch, A)
    marker = "SYNTHETIC-AUTH-ERROR"
    store = Mock()
    store.load.return_value = A
    store.save.side_effect = store.delete.side_effect = ValueError(marker)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "_build_store", lambda: store)
    monkeypatch.setattr(cli, "qr_login_interactive", AsyncMock(return_value=A))
    monkeypatch.setattr(cli, "load_or_refresh_credential", AsyncMock(side_effect=ValueError(marker)))
    res = CliRunner().invoke(cli.app, [command])
    assert res.exit_code == 1 and "失败" in res.output
    assert marker not in res.output + res.stderr
    if command == "login":
        store.save.assert_called_once()
    elif command == "logout":
        store.delete.assert_called_once()
    else:
        cli.load_or_refresh_credential.assert_awaited_once()


def _newer_order(path, cloud):
    with SongCacheDB(path) as db, db.atomic():
        tracks = db.load_playlist_tracks_cache(54).tracks[::-1]
        db.save_playlist_tracks_cache(
            dirid=54,
            tid=cloud.tid,
            tracks=tracks,
            title=cloud.title,
            declared_total=3,
            cloud_update_time=cloud.update_time + 20,
        )
        db.save_playlist_state(dirid=54, tid=cloud.tid, title=cloud.title, song_ids=[3, 2, 1])
        db.update_playlist_catalog_entry(dirid=54, cloud_update_time=cloud.update_time + 20)


def test_patrol_and_cloud_load_drop_stale_results(tmp_path, monkeypatch):
    songs = [_make_fake_song(i, str(i)) for i in (1, 2, 3)]
    _, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    path = tmp_path / "songs_profile.db"
    original = cloud.get_playlist_all_songs

    async def late(**kwargs):
        _newer_order(path, cloud)
        return await original(**kwargs)

    cloud.get_playlist_all_songs = late
    cloud.update_time += 1
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={"force_cloud": True}).status_code == 409
    with SongCacheDB(path) as db:
        assert db.load_playlist_tracks_cache(54).tracks[0]["song_id"] == 3
        _seed_playlist_db(path, cloud)
        cloud.update_time += 1
        result = asyncio.run(patrol_playlists_diff(cloud, db, active_dirid=54))
        assert result.active_changed and 54 in result.changed_dirids
        assert db.load_playlist_tracks_cache(54).tracks[0]["song_id"] == 3
        assert db.load_playlist_catalog()[0].cloud_update_time == cloud.update_time + 20
        cloud.update_time += 20
        loaded = {54: ordered_identity(cloud.tid, [(i, 0) for i in (1, 2, 3)])}
        result = asyncio.run(patrol_playlists_diff(cloud, db, active_dirid=54, loaded_identity_by_dirid=loaded))
        assert result.active_changed and result.skipped_count == 1 and 54 in result.changed_dirids


@pytest.mark.parametrize("ids", ["[2,1]", "[1]", "[1,2,3]", "[1,2]"])
def test_five_column_update_invalidates_pairs(tmp_path, ids):
    with SongCacheDB(tmp_path / "songs_profile.db") as db:
        db.save_playlist_state(dirid=4, tid=40, title="T", song_ids=[1, 2], song_pairs=[(1, 0), (2, 1)])
        before = db.get_playlist_state(4)
        assert before.song_pairs == [(1, 0), (2, 1)]
        db._conn.execute(
            """INSERT INTO playlist_last_state(dirid,tid,title,song_ids_json,updated_at)
            VALUES(4,40,'T',?,?) ON CONFLICT(dirid) DO UPDATE SET song_ids_json=excluded.song_ids_json,
            updated_at=excluded.updated_at""",
            (ids, before.updated_at),
        )
        assert db.get_playlist_state(4).song_pairs is None
        assert db.list_playlist_states()[4].song_pairs is None


@pytest.mark.parametrize("force", [False, True])
def test_variant_types_bypass_single_id_cache(tmp_path, monkeypatch, force):
    songs = [_make_fake_song(1, "A"), _make_fake_song(1, "B", song_type=1), _make_fake_song(2, "C")]
    _, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    cloud.fetch_song_native_features = AsyncMock(wraps=cloud.fetch_song_native_features)
    with TestClient(app) as client:
        res = client.post(BASE + "load", json={"force_cloud": force})
        assert res.is_success, res.text
        ctx = app.state.studio.loaded[54]
        assert [(f.title, f.song_type) for f in ctx.natives[:2]] == [("A", 0), ("B", 1)]
        assert cloud.fetch_song_native_features.await_count == 2
        with SongCacheDB(tmp_path / "songs_profile.db") as db:
            assert db.get_native_map([1])[1].title == "A"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, RuntimeError(), asyncio.CancelledError()])
async def test_gemini_closes_both_clients_once(error):
    client = SimpleNamespace(aio=SimpleNamespace(aclose=AsyncMock(side_effect=error)), close=Mock())
    provider = GeminiProvider.__new__(GeminiProvider)
    provider._client = client
    if error:
        with pytest.raises(type(error)):
            await provider.aclose()
    else:
        await provider.aclose()
    await provider.aclose()
    client.aio.aclose.assert_awaited_once()
    client.close.assert_called_once()


def test_draft_pins_verified_sha_and_checks_peeled_tag(tmp_path):
    workflow_text = (ROOT / ".github/workflows/release-package.yml").read_text("utf8")
    assert '--target "$GITHUB_SHA"' in workflow_text
    assert workflow_text.index("release_guard.py tag") < workflow_text.rindex("gh release create")
    refs = tmp_path / "refs"
    for data, allowed in [
        ("", True),
        ("good refs/tags/v1", True),
        ("bad refs/tags/v1", False),
        ("obj refs/tags/v1\ngood refs/tags/v1^{}", True),
        ("obj refs/tags/v1\nbad refs/tags/v1^{}", False),
    ]:
        refs.write_text(data, encoding="utf8")
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/release_guard.py"),
                "tag",
                "--refs",
                str(refs),
                "--tag",
                "v1",
                "--expected-sha",
                "good",
            ],
            capture_output=True,
        )
        assert result.returncode == (0 if allowed else 1)


@pytest.mark.asyncio
async def test_cold_cli_variant_analysis_is_aligned_and_deduplicates_equal_pairs(tmp_path):
    songs = [_make_fake_song(1, "A"), _make_fake_song(1, "B", song_type=1), _make_fake_song(1, "A")]
    cloud = _FakeCloudClient(songs)
    cloud.fetch_song_native_features = AsyncMock(wraps=cloud.fetch_song_native_features)
    provider = create_provider(Settings(_env_file=None, QMSS_AI_PROVIDER="native_only"))
    with SongCacheDB(tmp_path / "songs_profile.db") as db:
        natives, profiles, hits, ai_hits, _ = await workflow._enrich_with_rich_progress(
            client=cloud,
            songs=songs,
            tracks=[],
            db=db,
            provider=provider,
            include_lyric=False,
            refresh_native=False,
            refresh_ai=False,
            console=Console(file=io.StringIO()),
        )
        assert [n.song_type for n in natives] == [0, 1, 0]
        assert profiles[0] is profiles[2] and profiles[0] is not profiles[1]
        assert hits == ai_hits == 0 and cloud.fetch_song_native_features.await_count == 2
        assert not db.get_native_map([1])
        assert not db.get_profile_map([1], provider.cache_key)


def test_same_config_writers_are_serialized(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from qqmusic_smart_sorter.services.settings_service import ConfigConflictError, update_env_file

    env = tmp_path / ".env"
    ready = Barrier(2)

    def save(name):
        ready.wait(timeout=5)
        address = f"https://{name}.invalid/v1"
        patch = {"QMSS_OPENAI_BASE_URL": address, "QMSS_OPENAI_KEY_ENDPOINT": address, "QMSS_OPENAI_API_KEY": name}
        try:
            update_env_file(env, patch, expected_fingerprint="missing")
        except ConfigConflictError:
            return None
        return name

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [w for w in pool.map(save, ["alpha", "beta"]) if w is not None]
    assert len(winners) == 1
    assert f"QMSS_OPENAI_API_KEY={winners[0]}" in env.read_text()
    assert f"QMSS_OPENAI_BASE_URL=https://{winners[0]}.invalid/v1" in env.read_text()
