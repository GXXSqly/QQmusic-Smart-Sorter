"""Offline reproductions from the third review."""

import asyncio
import itertools
import sqlite3
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest
from fixtures_offline import StudioClient as TestClient
from test_p1_reliability_and_regression import BASE, _make_studio_env
from test_phase26 import _make_fake_song

from qqmusic_smart_sorter.config import Settings
from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services import settings_service as ss
from qqmusic_smart_sorter.services.playlist_service import enrich_playlist_tracks
from qqmusic_smart_sorter.sorting.algorithms import _sort_incremental_insert
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web import create_demo_web_app, create_web_app
from scripts import audit_privacy


@pytest.mark.parametrize("key", ["qmss_openai_api_key", "Qmss_Openai_Api_Key", "'QMSS_OPENAI_API_KEY'"])
@pytest.mark.parametrize("clear", [True, False])
def test_equivalent_keys_never_survive_save(tmp_path, key, clear):
    path = tmp_path / ".env"
    a = "https://a.invalid/v1"
    path.write_text(f"QMSS_OPENAI_BASE_URL={a}\nQMSS_OPENAI_KEY_ENDPOINT={a}\nQMSS_OPENAI_API_KEY=old\n{key}=marker\n")
    cfg = Settings(_env_file=path)
    _, patch = ss.merge_settings_patch(
        cfg, openai_base_url=a if clear else "https://b.invalid/v1", clear_openai_api_key=clear
    )
    ss.update_env_file(path, patch)
    assert Settings(_env_file=path).openai_api_key is None
    assert "marker" not in path.read_text()


def test_no_version_cannot_restore_lyrics(tmp_path):
    path = tmp_path / ".env"
    cfg = Settings(_env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s")
    with TestClient(create_web_app(cfg, env_path=path)) as client:
        url = "/api/settings"
        v = client.get(url).json()["config_version"]
        assert client.put(url, json=dict(config_version=v, include_lyric=False)).is_success
        before = path.read_bytes()
        for body in [dict(include_lyric=True), dict(include_lyric=True, config_version=v)]:
            assert client.put(url, json=body).status_code == 409
        assert path.read_bytes() == before
        with SongCacheDB(tmp_path / "songs_profile.db") as db:
            assert db.lyric_privacy()[0] is False


def test_temporary_files_and_audit(tmp_path, monkeypatch):
    def fail(src, dst):
        assert src.name.startswith(".env.tmp.")
        raise OSError

    monkeypatch.setattr(ss.os, "replace", fail)
    with pytest.raises(OSError):
        ss.update_env_file(tmp_path / ".env", {"GEMINI_API_KEY": "synthetic"})
    names = ["..env.tmp.1.2", ".env.tmp.1.2"]
    for name in names:
        assert (
            subprocess.run(
                ["git", "check-ignore", name], capture_output=True, env=audit_privacy._sanitized_git_env()
            ).returncode
            == 0
        )
    assert not list(tmp_path.glob(".env.tmp.*"))

    # Simulate cleanup failure, then force both naming conventions into a throwaway index.
    def blocked(*args):
        raise PermissionError

    with monkeypatch.context() as m:
        m.setattr(type(tmp_path), "unlink", blocked)
        with pytest.raises(OSError):
            ss.update_env_file(tmp_path / ".env", {"GEMINI_API_KEY": "synthetic"})
    (leftover,) = tmp_path.glob(".env.tmp.*")
    (tmp_path / names[0]).write_bytes(leftover.read_bytes())
    (tmp_path / ".gitignore").write_text(".env.*\n..env.tmp.*\n")
    for args in [["init", "-q"], ["add", "-f", names[0], leftover.name]]:
        subprocess.run(["git", *args], cwd=tmp_path, env=audit_privacy._sanitized_git_env(), check=True)
    assert len(audit_privacy.audit_repository(tmp_path)) == 2


def test_audit_never_echoes(tmp_path, monkeypatch, capsys):
    markers = ["sk-" + "x" * 28, "AIza" + "a" * 32, "ghp_" + "b" * 24, "AKIA" + "Z" * 16, "123456" + "7@qq.com"]
    (tmp_path / "bad.mjs").write_text("\n".join(markers))
    monkeypatch.setattr(audit_privacy, "_git_candidate_files", lambda root: ["bad.mjs"])
    monkeypatch.setattr(audit_privacy, "REPO_ROOT", tmp_path)
    findings = audit_privacy.audit_repository(tmp_path)
    assert len(findings) == len(markers)
    assert audit_privacy.main() == 1
    out, err = capsys.readouterr()
    assert all(m not in str(findings) + out + err for m in markers)


@pytest.mark.parametrize("change", ["switch", "logout", "back", "replace"])
def test_cache_revalidates_before_provider(tmp_path, monkeypatch, change):
    _, cloud, app = _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(i, str(i)) for i in [1, 2, 3]])
    provider = SimpleNamespace(cache_key="native_only", enrich_profiles=AsyncMock(return_value=[]), aclose=AsyncMock())

    def create(*a, **kw):
        with SongCacheDB(tmp_path / "songs_profile.db") as db:
            if change == "logout":
                db.renew_session()
            elif change == "replace":
                db.save_playlist_catalog([(54, 99, "other", 3, 1)])
            else:
                db.activate(202)
                if change == "back":
                    db.activate(12345)
        return provider

    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", create)
    with TestClient(app) as c:
        result = c.post(BASE + "load", json={"refresh_ai": True})
        provider.enrich_profiles.assert_not_awaited()
        assert result.status_code == 409


def _provider():
    async def analyze(batch):
        return [SongMusicProfile(song_id=x.song_id, primary_genre=x.title) for x in batch]

    return SimpleNamespace(cache_key="test", enrich_profiles=analyze, aclose=AsyncMock())


async def _run(db, kinds, provider, fetch):
    return await enrich_playlist_tracks(
        songs=[_make_fake_song(1, str(k), song_type=k) for k in kinds],
        tracks=[],
        db=db,
        provider=provider,
        fetch_native_fn=fetch,
        provider_scope="shared",
        close_provider=True,
    )


async def _fetch(s):
    return SongNativeFeatures(song_id=s.id, song_type=s.type, title=s.name)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [0, 1])
async def test_dual_cold_type_owner(tmp_path, first):
    with SongCacheDB(tmp_path / "s.db") as a, SongCacheDB(tmp_path / "s.db") as b:

        async def slow(song):
            await _run(a, [first], _provider(), _fetch)
            return await _fetch(song)

        for k, fetch in [(1 - first, slow), (first, _fetch), (1 - first, _fetch)]:
            natives, profiles, *_ = await _run(b, [k], _provider(), fetch)
            assert natives[0].song_type == k and profiles[0].primary_genre == str(k)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["leader", "all", "error"])
async def test_multibatch_lifetime(tmp_path, mode):
    start, release = asyncio.Event(), asyncio.Event()
    one, two = _provider(), _provider()
    analyze = one.enrich_profiles

    async def blocked(songs):
        start.set()
        await release.wait()
        if mode == "error":
            raise ValueError
        assert not one.aclose.await_count
        return await analyze(songs)

    one.enrich_profiles = blocked
    with SongCacheDB(tmp_path / "s.db") as db:
        a = asyncio.create_task(_run(db, [0, 1], one, _fetch))
        await asyncio.wait_for(start.wait(), 2)
        b = asyncio.create_task(_run(db, [0, 1], two, _fetch))
        for _ in range(30):
            await asyncio.sleep(0)
        if mode != "error":
            a.cancel()
            await asyncio.gather(a, return_exceptions=True)
        if mode == "all":
            b.cancel()
        early = one.aclose.await_count
        release.set()
        results = await asyncio.gather(a, b, return_exceptions=True)
        await asyncio.sleep(0)
        assert early == 0
        if mode == "leader":
            assert len(results[1][1]) == 2
        if mode == "error":
            assert all(isinstance(r, ValueError) for r in results)
        one.aclose.assert_awaited_once()
        two.aclose.assert_awaited_once()


@pytest.mark.parametrize("source", ["current", "history"])
@pytest.mark.parametrize("cyclic", [False, True])
@pytest.mark.parametrize("size,history", [(3, [0, 1]), (4, [2, 0, 1]), (4, [1, 0])])
def test_feasible_locks(source, cyclic, size, history):
    ids = range(size)
    old = sorted(history) if source == "current" else history
    for candidate in itertools.permutations(ids):
        if [i for i in candidate if i in old] != old:
            continue
        for n in range(size + 1):
            for subset in itertools.combinations(ids, n):
                locks = {i: candidate.index(i) for i in subset}
                order, *_, conflicts = _sort_incremental_insert(
                    np.eye(size),
                    [None] * size,
                    locks,
                    track_pairs=[(i, 0) for i in ids],
                    anchor_song_ids=history,
                    incremental_order_source=source,
                    cyclic=cyclic,
                )
                assert not conflicts and [i for i in order if i in old] == old
                assert all(order[pos] == i for i, pos in locks.items())


def test_exact_baseline_disables_top_and_deleted_invalidates(tmp_path, monkeypatch):
    _, cloud, app = _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(i, str(i)) for i in [1, 2, 3]])
    with TestClient(app) as c:
        assert c.post(BASE + "load", json={}).is_success
        params = dict(mode="incremental_insert", new_top_count=1)
        assert c.post(BASE + "preview", json=params).json()["inserted_count"] == 0
        original = cloud.list_created_playlists
        cloud.list_created_playlists = AsyncMock(return_value=[])
        data = c.post("/api/diff", json={"active_dirid": 54}).json()
        assert data["active_changed"] and 54 not in app.state.studio.loaded
        assert c.post(BASE + "load", json={}).status_code in (404, 409)
        assert c.post(BASE + "preview", json=params).status_code in (404, 409)
        cloud.list_created_playlists = original
        assert c.post("/api/diff", json={"active_dirid": 54}).is_success
        assert c.post(BASE + "load", json={}).is_success
        cloud.tid += 1
        assert c.post("/api/diff", json={"active_dirid": 54}).is_success
        assert c.post(BASE + "load", json={}).json()["has_baseline"] is False


def test_demo_no_process_settings(monkeypatch):
    for key in ["QMSS_OPENAI_BASE_URL", "QMSS_OPENAI_KEY_ENDPOINT"]:
        monkeypatch.setenv(key, "https://private.invalid")
    monkeypatch.setenv("QMSS_OPENAI_API_KEY", "marker")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "private-project")
    factory = AsyncMock()
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.cache.refresh_missing_version_profiles", factory)
    with TestClient(create_demo_web_app()) as c:
        view = c.get("/api/settings").json()
        assert not view["openai_base_url"] and not view["has_openai_api_key"] and not view["google_cloud_project"]
        for suffix in ["versions", "embeddings"]:
            assert c.post("/api/cache/refresh_" + suffix, json={}).json()["ok"]
        factory.assert_not_awaited()


def test_v4_backup(tmp_path):
    path = tmp_path / "s.db"
    with SongCacheDB(path) as db:
        db.activate(123)
        db.save_playlist_catalog([(54, 111, "demo", 3, 1)])
        db.activate(456)
        db._conn.execute("DROP TABLE playlist_revision")
        db._conn.execute("DROP TRIGGER clear_legacy_pairs")
        db._conn.execute("ALTER TABLE account_playlist_archive DROP COLUMN last_state_pairs_json")
        db._conn.execute("PRAGMA user_version=4")
    for _ in range(2):
        with SongCacheDB(path) as db:
            assert db.session()[0] == 456
            db.activate(123)
            assert db.load_playlist_catalog()[0].tid == 111
            db.activate(456)
    (backup,) = tmp_path.glob("*.bak")
    with sqlite3.connect(backup) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT count(*) FROM account_playlist_archive").fetchone()[0] == 1
        assert "last_state_pairs_json" not in {
            row[1] for row in conn.execute("PRAGMA table_info(account_playlist_archive)")
        }


def test_v4_backup_failure_preserves_source(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    with SongCacheDB(path) as db:
        db._conn.execute("PRAGMA user_version=4")

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr("qqmusic_smart_sorter.storage.cache.backup_before_upgrade", fail)
    with pytest.raises(OSError):
        SongCacheDB(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4


def test_account_switch_during_retry(tmp_path, monkeypatch):
    from test_review_regressions import _FakeCompletions, _openai_provider

    _, _, app = _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(1, "first")])

    def switch():
        with SongCacheDB(tmp_path / "songs_profile.db") as db:
            db.activate(202)
            db.activate(12345)

    fake = _FakeCompletions([switch])
    provider = _openai_provider(monkeypatch, fake)
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as client:
        response = client.post(BASE + "load", json={"refresh_ai": True})
        assert response.status_code == 409
        assert len(fake.bodies) == 1


def test_privacy_toggle_during_cloud_read(tmp_path, monkeypatch):
    _, cloud, app = _make_studio_env(tmp_path, monkeypatch, [_make_fake_song(1, "first")])
    read = cloud.get_playlist_all_songs

    async def delayed(*a, **kw):
        with SongCacheDB(tmp_path / "songs_profile.db") as db, db.atomic():
            db.set_lyric_privacy(False)
            db.set_lyric_privacy(True)
        return await read(*a, **kw)

    cloud.get_playlist_all_songs = delayed
    provider = SimpleNamespace(cache_key="test", enrich_profiles=AsyncMock(), aclose=AsyncMock())
    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", lambda *a, **kw: provider)
    with TestClient(app) as client:
        response = client.post(BASE + "load", json={"force_cloud": True, "refresh_ai": True})
        assert response.status_code == 409
        provider.enrich_profiles.assert_not_awaited()
