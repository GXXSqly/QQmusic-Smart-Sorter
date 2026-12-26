"""Regression tests for the 13 findings of the independent review (art_01MAQ3MBGTF06PCS0Z8BK2W60P).

Everything is offline: fake cloud, fake SDKs, in-memory keyring, temporary SQLite.
No real account, playlist write, or external AI endpoint is ever touched.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fixtures_offline import StudioClient as TestClient
from qqmusic_api import Credential
from rich.console import Console
from test_p1_reliability_and_regression import BASE, _make_studio_env, _preview_order
from test_phase26 import _FakeCloudClient, _make_fake_song, _seed_playlist_db
from typer.testing import CliRunner

from qqmusic_smart_sorter import workflow
from qqmusic_smart_sorter.cli import app as cli_app
from qqmusic_smart_sorter.config import Settings, SortMode
from qqmusic_smart_sorter.domain import PlaylistSafetyError
from qqmusic_smart_sorter.providers import (
    OutboundCancelled,
    SongMusicProfile,
    SongNativeFeatures,
    create_provider,
    provider_cache_key,
)
from qqmusic_smart_sorter.services.playlist_loader import compare_playlist_modes
from qqmusic_smart_sorter.services.playlist_service import (
    coalesce_ai_enrichment,
    ordered_identity,
    patrol_playlists_diff,
)
from qqmusic_smart_sorter.services.writeback import conflict_token_matches, issue_conflict_token
from qqmusic_smart_sorter.storage import SongCacheDB
from qqmusic_smart_sorter.web import create_web_app

REPO_ROOT = Path(__file__).resolve().parents[1]
LYRIC_MARKER = "SYNTH-LYRIC-MARKER"


def _env_file(path: Path, **values: str) -> Path:
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. [High · 02] Key and its endpoint binding always come from ONE source
# ---------------------------------------------------------------------------


def test_restart_never_pairs_old_env_key_with_new_file_endpoint(tmp_path, monkeypatch):
    for k in ("QMSS_OPENAI_API_KEY", "QMSS_OPENAI_KEY_ENDPOINT", "QMSS_OPENAI_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("QMSS_OPENAI_API_KEY", "old-A-synthetic-marker")
    env = _env_file(
        tmp_path / ".env",
        QMSS_OPENAI_BASE_URL="https://b.example.test/v1",
        QMSS_OPENAI_KEY_ENDPOINT="https://b.example.test:443/v1",
        QMSS_OPENAI_API_KEY="",
    )
    s = Settings(_env_file=env)
    assert s.openai_api_key is None  # old key from the environment is never paired with B

    # Unbound legacy key from the env + endpoint from the file: different sources -> dropped.
    env2 = _env_file(tmp_path / ".env2", QMSS_OPENAI_BASE_URL="https://b.example.test/v1")
    assert Settings(_env_file=env2).openai_api_key is None

    # A freshly bound pair in .env outranks the stale unbound env key.
    env3 = _env_file(
        tmp_path / ".env3",
        QMSS_OPENAI_BASE_URL="https://b.example.test/v1",
        QMSS_OPENAI_KEY_ENDPOINT="https://b.example.test:443/v1",
        QMSS_OPENAI_API_KEY="new-B-synthetic",
    )
    assert Settings(_env_file=env3).openai_api_key == "new-B-synthetic"

    # Environment variables can be edited independently. Require an explicit binding.
    monkeypatch.setenv("QMSS_OPENAI_BASE_URL", "https://a.example.test/v1")
    assert Settings(_env_file=None).openai_api_key is None
    monkeypatch.setenv("QMSS_OPENAI_KEY_ENDPOINT", "https://a.example.test/v1")
    s4 = Settings(_env_file=None)
    assert s4.openai_api_key == "old-A-synthetic-marker"
    assert s4.openai_key_endpoint == "https://a.example.test:443/v1"


def test_web_endpoint_switch_then_restart_sends_no_old_key(tmp_path, monkeypatch):
    for k in ("QMSS_OPENAI_API_KEY", "QMSS_OPENAI_KEY_ENDPOINT", "QMSS_OPENAI_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    # Review scenario: the old key also lives in the process environment, the address in .env.
    monkeypatch.setenv("QMSS_OPENAI_API_KEY", "old-A-synthetic-marker")
    env = _env_file(
        tmp_path / ".env",
        QMSS_AI_PROVIDER="openai_compatible",
        QMSS_OPENAI_MODEL="m",
        QMSS_OPENAI_BASE_URL="https://a.example.test/v1",
        QMSS_OPENAI_KEY_ENDPOINT="https://a.example.test:443/v1",
        QMSS_OPENAI_API_KEY="old-A-synthetic-marker",
        QMSS_DATA_DIR=str(tmp_path).replace("\\", "/"),
    )
    settings = Settings(_env_file=env)
    assert settings.openai_api_key == "old-A-synthetic-marker"
    with TestClient(create_web_app(settings, env_path=env)) as client:
        r = client.put("/api/settings", json={"config_version": client.get("/api/settings").json()["config_version"], "openai_base_url": "https://b.example.test/v1", "openai_api_key": ""})
        assert r.is_success
    # Simulated restart: the env var still holds A's key, the file now says B.
    restarted = Settings(_env_file=env)
    assert restarted.openai_base_url == "https://b.example.test/v1"
    assert restarted.openai_api_key is None
    sent = []
    monkeypatch.setattr(
        "qqmusic_smart_sorter.providers.openai_compat.AsyncOpenAI",
        lambda **kw: sent.append(kw) or SimpleNamespace(close=AsyncMock()),
    )
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.DefaultAsyncHttpxClient", lambda **kw: None)
    create_provider(restarted)
    assert sent[0]["api_key"] == "local-no-key-required"
    assert sent[0]["max_retries"] == 0  # SDK auto-retry off: every resend passes our policy check


# ---------------------------------------------------------------------------
# 2. [High · 02] Lyric switch-off applies to every later send of a running task
# ---------------------------------------------------------------------------


class _FakeCompletions:
    def __init__(self, script):
        self.bodies: list[str] = []
        self.script = list(script)

    async def create(self, **kw):
        self.bodies.append(json.dumps(kw["messages"], ensure_ascii=False))
        action = self.script.pop(0) if self.script else "ok"
        if callable(action):
            action()
            action = "timeout"
        if action == "timeout":
            raise TimeoutError("transient")
        if action == "format":
            err = RuntimeError("response_format unsupported")
            err.status_code = 400
            raise err
        content = json.dumps({"profiles": []})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def _openai_provider(monkeypatch, completions, *, batch_size=12):
    from qqmusic_smart_sorter.providers.openai_compat import OpenAICompatibleProvider

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
        embeddings=SimpleNamespace(create=AsyncMock()),
        close=AsyncMock(),
    )
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.AsyncOpenAI", lambda **kw: fake_client)
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.DefaultAsyncHttpxClient", lambda **kw: None)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    return OpenAICompatibleProvider(base_url="http://localhost:9/v1", model="m", batch_size=batch_size,
                                    retry_base_delay=0)


def _song(i: int) -> SongNativeFeatures:
    return SongNativeFeatures(song_id=i, title=f"s{i}", lyric_snippet=f"{LYRIC_MARKER}-{i}")


@pytest.mark.asyncio
async def test_lyric_switch_off_during_retry_next_batch_and_fallback(tmp_path, monkeypatch):
    allowed = {"v": True}

    def flip():
        allowed["v"] = False

    # (a) own retry after a timeout, (b) format fallback, (c) a later batch
    for script, batch in (([flip], 12), (["format_flip"], 12), ([flip, "ok"], 1)):
        allowed["v"] = True
        if script == ["format_flip"]:
            def fmt():
                flip()
            completions = _FakeCompletions([])

            async def create(_c=completions, **kw):
                _c.bodies.append(json.dumps(kw["messages"], ensure_ascii=False))
                if "response_format" in kw:
                    fmt()
                    err = RuntimeError("response_format unsupported")
                    err.status_code = 400
                    raise err
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"profiles":[]}'))])

            completions.create = create
        else:
            completions = _FakeCompletions(script)
        provider = _openai_provider(monkeypatch, completions, batch_size=batch)
        with SongCacheDB(tmp_path / f"c{batch}{len(script)}.db") as db:
            await coalesce_ai_enrichment(
                missing_ai=[_song(1), _song(2)],
                db=db,
                provider=provider,
                include_lyric=True,
                lyric_gate=lambda: allowed["v"],
            )
        assert LYRIC_MARKER in completions.bodies[0]
        assert len(completions.bodies) >= 2
        assert all(LYRIC_MARKER not in body for body in completions.bodies[1:])


@pytest.mark.asyncio
async def test_settings_change_cancels_old_task_before_next_send(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s",
                        QMSS_AI_PROVIDER="native_only")
    studio = create_web_app(settings).state.studio
    gate = studio.outbound_gate(studio.settings)
    assert gate() is True
    completions = _FakeCompletions([lambda: studio.apply_updated_settings(
        studio.settings.model_copy(update={"include_lyric": False}))])
    provider = _openai_provider(monkeypatch, completions)
    with SongCacheDB(tmp_path / "c.db") as db, pytest.raises(OutboundCancelled):
        await coalesce_ai_enrichment(missing_ai=[_song(1)], db=db, provider=provider,
                                     include_lyric=True, lyric_gate=gate)
    assert len(completions.bodies) == 1  # nothing else was sent after the change


def test_gemini_sdk_auto_retry_disabled(monkeypatch):
    captured = {}
    monkeypatch.setattr("qqmusic_smart_sorter.providers.gemini.genai.Client",
                        lambda **kw: captured.update(kw) or SimpleNamespace())
    create_provider(Settings(_env_file=None, GEMINI_API_KEY="synthetic", QMSS_AI_PROVIDER="gemini_ai_studio"))
    assert captured["http_options"].retry_options.attempts == 1


# ---------------------------------------------------------------------------
# 3. [High · 03] A late CLI login check never re-activates an old account
# ---------------------------------------------------------------------------


def _cli_env(tmp_path, monkeypatch, initial: Credential | None):
    settings = Settings(_env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s",
                        QMSS_AI_PROVIDER="native_only")
    box = {"cred": initial, "saves": []}
    monkeypatch.setattr(workflow.KeyringCredentialStore, "load", lambda self: box["cred"])

    def save(self, cred):
        box["cred"] = cred
        box["saves"].append(cred)

    monkeypatch.setattr(workflow.KeyringCredentialStore, "save", save)
    db_path = tmp_path / "songs_profile.db"
    if initial is not None:
        with SongCacheDB(db_path) as db:
            db.activate(initial.musicid)
    return settings, box, db_path


A = Credential(musicid=101, musickey="key-A")
A2 = Credential(musicid=101, musickey="key-A-refreshed")
B = Credential(musicid=202, musickey="key-B")


@pytest.mark.parametrize("scenario", ["switch_to_B", "B_then_back_to_A", "logout"])
@pytest.mark.parametrize("returned", [A, A2], ids=["valid", "refreshed"])
def test_cli_late_validation_cannot_reactivate_old_account(tmp_path, monkeypatch, scenario, returned):
    settings, box, db_path = _cli_env(tmp_path, monkeypatch, A)

    async def slow_validation(*args, **kwargs):
        assert kwargs.get("persist_refreshed") is False
        with SongCacheDB(db_path) as db, db.atomic():  # web/CLI login or logout happening meanwhile
            if scenario == "logout":
                box["cred"] = None
                db.renew_session()
            else:
                box["cred"] = B
                db.renew_session()
                db.activate(B.musicid)
                if scenario == "B_then_back_to_A":
                    box["cred"] = Credential(musicid=101, musickey="key-A-new-login")
                    db.renew_session()
                    db.activate(101)
        return returned

    monkeypatch.setattr(workflow, "load_or_refresh_credential", slow_validation)
    before_cred = box["cred"]
    with pytest.raises(PlaylistSafetyError):
        asyncio.run(workflow._require_account(settings, console=SimpleNamespace(print=lambda *a, **k: None)))
    with SongCacheDB(db_path) as db:
        active = db.session()[0]
    expected = {"switch_to_B": (202, B), "B_then_back_to_A": (101, None), "logout": (101, None)}[scenario]
    assert active == expected[0]
    assert A2 not in box["saves"]  # a stale refresh is never written to the keyring
    if scenario == "switch_to_B":
        assert box["cred"] == B
    if scenario == "logout":
        assert box["cred"] is None
    _ = before_cred


def test_cli_refresh_without_interference_is_saved_and_activated(tmp_path, monkeypatch):
    settings, box, db_path = _cli_env(tmp_path, monkeypatch, A)
    monkeypatch.setattr(workflow, "load_or_refresh_credential", AsyncMock(return_value=A2))
    cred, session = asyncio.run(
        workflow._require_account(settings, console=SimpleNamespace(print=lambda *a, **k: None))
    )
    assert cred == A2 and box["cred"] == A2 and session[0] == 101


def test_web_refresh_result_discarded_if_login_changed_meanwhile(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s",
                        QMSS_AI_PROVIDER="native_only")
    studio = create_web_app(settings).state.studio
    old = Credential(musicid=555, musickey="old_expired_key")
    store = SimpleNamespace(cred=old, saved=[])
    store.load = lambda: store.cred
    store.save = lambda c: (store.saved.append(c), setattr(store, "cred", c))
    store.backend_description = lambda: "memory"
    studio.make_store = lambda: store

    class _Client:
        def __init__(self, cred, **_):
            self.cred = cred

        async def open(self):
            return self

        async def close(self):
            pass

        async def check_expired(self):
            return True

        async def refresh_credential(self):
            store.cred = Credential(musicid=777, musickey="someone-else")  # login changed meanwhile
            return Credential(musicid=555, musickey="fresh")

    monkeypatch.setattr("qqmusic_smart_sorter.web.state.SafeQQMusicClient", _Client)
    with SongCacheDB(studio.db_path) as db:
        studio.account_session = db.activate(555)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(studio.get_client())
    assert exc.value.status_code == 409
    assert store.saved == [] and store.cred.musicid == 777


# ---------------------------------------------------------------------------
# 4 + 5. [Mid · 01/05] Honest post-send wording; dismissal bound to what the user saw
# ---------------------------------------------------------------------------


def _fail_reads_after_send(cloud):
    orig_read = cloud.get_playlist_all_songs
    writes_before = cloud.reorder_calls

    async def read(*a, **kw):
        if cloud.reorder_calls > writes_before:
            return SimpleNamespace(total=len(cloud.songs) + 1), list(cloud.songs)  # declares 4, gives 3
        return await orig_read(*a, **kw)

    cloud.get_playlist_all_songs = read
    return orig_read


def test_post_send_readback_failure_is_not_called_unmodified(tmp_path, monkeypatch):
    songs = [_make_fake_song(i, f"T{i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        body = _preview_order(client, [2, 1, 0])
        orig = _fail_reads_after_send(cloud)
        res = client.post(BASE + "apply", json=body).json()
        assert res["ok"] is False and res["status"] == "pending"
        assert res["conflict_kind"] == "readback_failed"
        assert "未修改云端" not in res["message"] and "已发出" in res["message"]
        assert cloud.reorder_calls == 1
        # A pure read-only check that fails says it did not resend, and still sends nothing.
        rec = client.post(BASE + "recover", json={}).json()
        assert rec["conflict_kind"] == "network_error" and "没有重发" in rec["message"]
        assert cloud.reorder_calls == 1
        cloud.get_playlist_all_songs = orig
        assert client.post(BASE + "recover", json={}).json()["ok"] is True
        assert cloud.reorder_calls == 1

        # Undo shares the executor: same honest wording and still exactly one write.
        snap_id = client.get("/api/snapshots").json()["snapshots"][0]["snapshot_id"]
        prev = client.post(f"/api/snapshots/{snap_id}/preview", json={}).json()
        assert prev["playlist_title"] == cloud.title and prev["total"] == 3  # item 12
        _fail_reads_after_send(cloud)
        und = client.post(f"/api/snapshots/{snap_id}/undo", json={"operation_id": prev["operation_id"]}).json()
        assert und["ok"] is False and und["conflict_kind"] == "readback_failed"
        assert "未修改云端" not in und["message"]
        assert cloud.reorder_calls == 2


def test_dismiss_requires_token_for_the_exact_conflict_seen(tmp_path, monkeypatch):
    from qqmusic_smart_sorter.storage.operations import Journal

    songs = [_make_fake_song(i, f"T{i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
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
        seen = client.post(BASE + "recover", json={}).json()
        assert seen["conflict_kind"] == "still_source" and seen["conflict_token"]
        assert seen["cloud_diff"]["playlist_title"] == cloud.title
        assert seen["cloud_diff"]["changed_positions"][0] == {
            "position": 1, "title": "T1", "previous": None, "next": "T2",
        }
        assert client.post(BASE + "recover", json={"preview_id": "expired"}).status_code == 409

        cloud.songs = [cloud.songs[1], cloud.songs[0], cloud.songs[2]]  # phone edit after the user looked
        stale = client.post(BASE + "recover", json={
            "acknowledge_conflict": True, "operation_id": body["operation_id"],
            "conflict_token": seen["conflict_token"]}).json()
        assert stale["ok"] is False and stale.get("dismissed") is not True
        assert stale["conflict_changed"] is True and stale["conflict_kind"] == "third_order"
        assert stale["conflict_token"] != seen["conflict_token"]
        missing = client.post(BASE + "recover", json={
            "acknowledge_conflict": True, "operation_id": body["operation_id"]}).json()
        assert missing.get("dismissed") is not True
        ok = client.post(BASE + "recover", json={
            "acknowledge_conflict": True, "operation_id": body["operation_id"],
            "conflict_token": stale["conflict_token"]}).json()
        assert ok["dismissed"] is True
        assert cloud.reorder_calls == 0

    live = [SimpleNamespace(song_id=1, song_type=0)]
    tok = issue_conflict_token(1, 54, "op", live, "third_order", now=1000)
    assert conflict_token_matches(tok, 1, 54, "op", live, "third_order", now=1100)
    assert not conflict_token_matches(tok, 1, 54, "op", live, "third_order", now=1000 + 601)
    assert not conflict_token_matches(tok, 2, 54, "op", live, "third_order", now=1100)


# ---------------------------------------------------------------------------
# 6. [Mid · 07] The released v0.1.0 code can still switch accounts on the new DB
# ---------------------------------------------------------------------------

# Verbatim excerpts of v0.1.0 (67e2b11) storage/cache.py switch_active_account SQL.
_V010_ARCHIVE = """
    INSERT INTO account_playlist_archive (account_id, catalog_json, tracks_cache_json, last_state_json, updated_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(account_id) DO UPDATE SET catalog_json = excluded.catalog_json,
        tracks_cache_json = excluded.tracks_cache_json, last_state_json = excluded.last_state_json,
        updated_at = excluded.updated_at
"""


def _v010_switch(conn: sqlite3.Connection, current_id: int, new_id: int) -> None:
    cat = conn.execute("SELECT dirid, tid, title, songnum, sort_order, updated_at, cloud_update_time "
                       "FROM playlist_catalog ORDER BY sort_order ASC").fetchall()
    trk = conn.execute("SELECT dirid, tid, title, declared_total, tracks_json, updated_at, cloud_update_time "
                       "FROM playlist_tracks_cache").fetchall()
    st = conn.execute("SELECT dirid, tid, title, song_ids_json, updated_at FROM playlist_last_state").fetchall()
    conn.execute(_V010_ARCHIVE, (current_id, json.dumps([list(r) for r in cat]),
                                 json.dumps([list(r) for r in trk]), json.dumps([list(r) for r in st]), "t"))
    for t in ("playlist_catalog", "playlist_tracks_cache", "playlist_last_state"):
        conn.execute(f"DELETE FROM {t}")
    row = conn.execute("SELECT catalog_json, tracks_cache_json, last_state_json FROM account_playlist_archive "
                       "WHERE account_id = ?", (new_id,)).fetchone()
    if row is not None:
        conn.executemany("INSERT INTO playlist_catalog (dirid, tid, title, songnum, sort_order, updated_at, "
                         "cloud_update_time) VALUES (?, ?, ?, ?, ?, ?, ?)", [tuple(r) for r in json.loads(row[0])])
        conn.executemany("INSERT INTO playlist_tracks_cache (dirid, tid, title, declared_total, tracks_json, "
                         "updated_at, cloud_update_time) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [tuple(r) for r in json.loads(row[1])])
        conn.executemany("INSERT INTO playlist_last_state (dirid, tid, title, song_ids_json, updated_at) "
                         "VALUES (?, ?, ?, ?, ?)", [tuple(r) for r in json.loads(row[2])])
    conn.execute("INSERT INTO app_meta (key, value) VALUES ('active_account_id', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(new_id),))
    conn.commit()


def test_new_archive_stays_switchable_by_v010_and_types_survive_round_trip(tmp_path):
    db_path = tmp_path / "songs_profile.db"
    with SongCacheDB(db_path) as db:
        db.activate(1)
        db.save_playlist_state(dirid=54, tid=9, title="t", song_ids=[1, 1], song_pairs=[(1, 0), (1, 1)])
        db.activate(2)  # A archived by the NEW code
        rows = json.loads(db._conn.execute(
            "SELECT last_state_json FROM account_playlist_archive WHERE account_id=1").fetchone()[0])
        assert all(len(r) == 5 for r in rows)
        db.activate(1)
        assert db.get_playlist_state(54).song_pairs == [(1, 0), (1, 1)]
        db.activate(2)
    with sqlite3.connect(db_path) as conn:  # downgrade: the old build switches back to A without error
        _v010_switch(conn, 2, 1)
        assert conn.execute("SELECT song_ids_json FROM playlist_last_state WHERE dirid=54").fetchone()
        _v010_switch(conn, 1, 2)  # old build re-archives A (side type map now possibly stale)
    with SongCacheDB(db_path) as db:  # upgrade again
        db.activate(1)
        assert db.get_playlist_state(54).song_pairs == [(1, 0), (1, 1)]  # unchanged row -> types kept
        db.save_playlist_state(dirid=54, tid=9, title="t", song_ids=[1, 1], song_pairs=[(1, 1), (1, 0)])
        db.activate(2)
    with sqlite3.connect(db_path) as conn:
        _v010_switch(conn, 2, 1)
        conn.execute("UPDATE playlist_last_state SET song_ids_json='[1]', updated_at='later' WHERE dirid=54")
        conn.commit()
        _v010_switch(conn, 1, 2)
    with SongCacheDB(db_path) as db:
        db.activate(1)
        state = db.get_playlist_state(54)
        assert state.song_ids == [1] and state.song_pairs is None  # stale side data is ignored


def test_wide_archive_rows_are_narrowed_on_upgrade(tmp_path):
    db_path = tmp_path / "songs_profile.db"
    with SongCacheDB(db_path) as db:
        db.activate(1)
        db._conn.execute(
            "INSERT INTO account_playlist_archive (account_id, catalog_json, tracks_cache_json, last_state_json, "
            "updated_at) VALUES (7, '[]', '[]', ?, 't')",
            (json.dumps([[54, 9, "t", "[1, 1]", "u", "[[1, 0], [1, 1]]"]]),),
        )
        db._conn.execute("PRAGMA user_version = 3")
        db._conn.commit()
    with SongCacheDB(db_path) as db:
        rows = json.loads(db._conn.execute(
            "SELECT last_state_json FROM account_playlist_archive WHERE account_id=7").fetchone()[0])
        assert rows == [[54, 9, "t", "[1, 1]", "u"]]
        db.activate(7)
        assert db.get_playlist_state(54).song_pairs == [(1, 0), (1, 1)]


# ---------------------------------------------------------------------------
# 7. [Mid · 03/06] Same-ID different-type swaps invalidate the loaded preview
# ---------------------------------------------------------------------------


def test_patrol_detects_same_id_type_swap(tmp_path):
    songs = [_make_fake_song(1, "a", song_type=0), _make_fake_song(1, "a-live", song_type=1),
             _make_fake_song(2, "b")]
    cloud = _FakeCloudClient(songs)
    db_path = tmp_path / "songs_profile.db"
    _seed_playlist_db(db_path, cloud)
    loaded = {54: ordered_identity(cloud.tid, [(s.id, s.type) for s in songs])}
    cloud.songs = [songs[1], songs[0], songs[2]]
    cloud.update_time += 60
    assert ordered_identity(1, [(1, 0), (1, 1)]) != ordered_identity(1, [(1, 1), (1, 0)])
    with SongCacheDB(db_path) as db:
        res = asyncio.run(patrol_playlists_diff(cloud, db, active_dirid=54, loaded_identity_by_dirid=loaded))
    assert 54 in res.changed_dirids and res.active_changed is True


# ---------------------------------------------------------------------------
# 8. [Mid · 04/06] Hand tweaks keep the chosen old-song order source
# ---------------------------------------------------------------------------


def test_custom_tweak_keeps_current_source_and_conflict(tmp_path, monkeypatch):
    songs = [_make_fake_song(i, f"T{i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with SongCacheDB(settings.data_dir / "songs_profile.db") as db:
        db.save_playlist_state(dirid=54, tid=cloud.tid, title=cloud.title, song_ids=[2, 1],
                               song_pairs=[(2, 0), (1, 0)])  # history 2,1 ; current 1,2 ; 3 is new
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        prev = client.post(BASE + "preview", json={"mode": "incremental_insert",
                                                    "incremental_order_source": "current"}).json()
        assert prev["incremental_info"]["order_source"] == "current"
        assert prev["incremental_info"]["has_old_order_conflict"] is True
        order = list(prev["ordered_indices"])
        order[0], order[-1] = order[-1], order[0]
        for source in ("current", "history"):
            tweak = client.post(BASE + "evaluate_custom", json={
                "ordered_indices": order, "base_mode": "incremental_insert",
                "incremental_order_source": source}).json()
            assert tweak["incremental_info"]["order_source"] == source
            assert tweak["incremental_info"]["has_old_order_conflict"] is True
        top = client.post(BASE + "evaluate_custom", json={
            "ordered_indices": [0, 1, 2], "base_mode": "incremental_insert", "new_top_count": 1}).json()
        assert top["inserted_count"] == 1
    js = (REPO_ROOT / "src/qqmusic_smart_sorter/web/static/js/track_table.js").read_text(encoding="utf-8")
    assert "incremental_order_source: state.incrementalOrderSource" in js
    assert "new_top_count:" in js


# ---------------------------------------------------------------------------
# 9. [Mid · 02] CLI undo never prints raw upstream exception text
# ---------------------------------------------------------------------------


def test_cli_undo_redacts_unexpected_value_errors(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s",
                        QMSS_AI_PROVIDER="native_only")
    monkeypatch.setattr("qqmusic_smart_sorter.cli.get_settings", lambda: settings)
    monkeypatch.setattr(workflow.SnapshotManager, "load_snapshot", lambda self, sid: SimpleNamespace())

    async def boom(*a, **kw):
        raise ValueError("SYNTH-SECRET-MARKER token=abc")

    monkeypatch.setattr(workflow, "_require_account", boom)
    out = CliRunner().invoke(cli_app, ["undo", "any_snap"])
    assert out.exit_code == 1
    assert "SYNTH-SECRET-MARKER" not in out.output and "ValueError" in out.output


# ---------------------------------------------------------------------------
# 10. [Mid · 11] Promoting an earlier build requires same commit + real gate + both builds
# ---------------------------------------------------------------------------


def test_release_guard_rejects_unsafe_reuse_and_wrong_versions():
    import importlib.util

    spec = importlib.util.spec_from_file_location("release_guard", REPO_ROOT / "scripts" / "release_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    good = {
        "workflowName": guard.WORKFLOW_NAME,
        "conclusion": "success",
        "headSha": "abc123",
        "jobs": [{"name": n, "conclusion": "success"} for n in guard.REQUIRED_JOBS],
    }
    assert guard.check_reuse_run(good, expected_sha="abc123") == []
    assert guard.check_reuse_run(good, expected_sha="def456")  # other commit
    old_layout = dict(good, jobs=[j for j in good["jobs"] if "Gate" not in j["name"]])
    assert guard.check_reuse_run(old_layout, expected_sha="abc123")  # older workflow without gate
    skipped = dict(good, jobs=[dict(j, conclusion="skipped") for j in good["jobs"]])
    assert guard.check_reuse_run(skipped, expected_sha="abc123")  # a reuse-of-a-reuse
    assert guard.check_reuse_run(dict(good, workflowName="Other"), expected_sha="abc123")
    names = ["QQMusicSmartSorter-v0.1.0-Windows-x64.zip", "QQMusicSmartSorter-v0.1.0-macOS-arm64.dmg"]
    assert guard.check_asset_versions(names, version="0.1.0", tag="v0.1.0-rc.1") == []
    assert guard.check_asset_versions(names, version="0.2.0")
    assert guard.check_asset_versions(names, version="0.1.0", tag="v9.9.9")
    wf = (REPO_ROOT / ".github/workflows/release-package.yml").read_text(encoding="utf-8")
    assert "scripts/release_guard.py run" in wf and '--expected-sha "$GITHUB_SHA"' in wf
    assert "scripts/release_guard.py assets" in wf
    assert "needs.verify-release-gate.result == 'skipped'" not in wf


# ---------------------------------------------------------------------------
# 11. [Mid · 08] One comparison basis everywhere; "adopt" keeps it
# ---------------------------------------------------------------------------


def test_compare_uses_one_loop_basis_and_adopt_keeps_it(tmp_path, monkeypatch):
    songs = [_make_fake_song(i, f"T{i}") for i in range(1, 6)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success
        data = client.post(BASE + "compare", json={}).json()
        assert data["loop_closure"] is True and data["shuffle_seed"] == 42
        assert len({row["score_before"] for row in data["comparisons"]}) == 1
        assert all(row["loop_closure"] is True for row in data["comparisons"])
        ctx = app.state.studio.loaded[54]
    rows = compare_playlist_modes(ctx, loop_closure=None)
    assert len({r["score_before"] for r in rows}) == 1
    js = (REPO_ROOT / "src/qqmusic_smart_sorter/web/static/js/proof_modal.js").read_text(encoding="utf-8")
    assert "adoptComparedMode(" in js and "switchMode('${c.mode}')" not in js
    app_js = (REPO_ROOT / "src/qqmusic_smart_sorter/web/static/js/app.js").read_text(encoding="utf-8")
    assert re.search(r"async function adoptComparedMode\(mode, loopClosure, shuffleSeed\)", app_js)


def test_cli_compare_default_rows_share_one_basis(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(workflow, "render_compare_table", lambda **kw: captured.update(kw))
    songs = [_make_fake_song(i, f"T{i}") for i in range(1, 6)]
    cloud = _FakeCloudClient(songs)
    settings = Settings(_env_file=None, QMSS_DATA_DIR=tmp_path, QMSS_SNAPSHOT_DIR=tmp_path / "s",
                        QMSS_AI_PROVIDER="native_only")
    _seed_playlist_db(tmp_path / "songs_profile.db", cloud)

    class _Ctx:
        async def __aenter__(self):
            return cloud

        async def __aexit__(self, *a):
            return None

    monkeypatch.setattr(workflow, "_require_account", AsyncMock(return_value=(A, (12345, 1))))
    monkeypatch.setattr(workflow, "SafeQQMusicClient", lambda *a, **k: _Ctx())
    with SongCacheDB(tmp_path / "songs_profile.db") as db:
        session = db.session()
    workflow._require_account.return_value = (A, session)
    results = asyncio.run(workflow.compare_playlist_workflow(
        settings, playlist_selector="dir:54", console=Console(file=io.StringIO())))
    assert captured["loop_closure"] is True
    assert len({round(r.score_before, 6) for r in results.values()}) == 1
    assert all(r.loop_closure is True for r in results.values()) and SortMode.SMOOTH_FLOW in results


# ---------------------------------------------------------------------------
# 13. [Low · 10/13] Cache keys are pure; providers are created lazily and closed
# ---------------------------------------------------------------------------


def test_provider_cache_key_matches_real_providers_without_clients(monkeypatch):
    monkeypatch.setattr("qqmusic_smart_sorter.providers.gemini.genai.Client", lambda **kw: SimpleNamespace())
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.AsyncOpenAI", lambda **kw: SimpleNamespace())
    monkeypatch.setattr("qqmusic_smart_sorter.providers.openai_compat.DefaultAsyncHttpxClient", lambda **kw: None)
    for cfg in (
        Settings(_env_file=None, QMSS_AI_PROVIDER="native_only"),
        Settings(_env_file=None, QMSS_AI_PROVIDER="gemini_ai_studio", GEMINI_API_KEY="x"),
        Settings(_env_file=None, QMSS_AI_PROVIDER="openai_compatible", QMSS_OPENAI_MODEL="m",
                 QMSS_OPENAI_BASE_URL="http://localhost:1/v1", QMSS_OPENAI_EMBEDDING_MODEL="e"),
    ):
        assert provider_cache_key(cfg) == create_provider(cfg).cache_key


def test_memory_and_library_paths_create_no_provider(tmp_path, monkeypatch):
    songs = [_make_fake_song(i, f"T{i}") for i in (1, 2, 3)]
    settings, cloud, app = _make_studio_env(tmp_path, monkeypatch, songs)
    with TestClient(app) as client:
        assert client.post(BASE + "load", json={}).is_success

        def forbidden(*a, **k):
            raise AssertionError("provider must not be created on cache hits")

        monkeypatch.setattr("qqmusic_smart_sorter.web.routes.playlists.create_provider", forbidden)
        assert client.post(BASE + "load", json={}).is_success
        assert client.get("/api/cache/songs").is_success


@pytest.mark.asyncio
async def test_coalesced_providers_are_each_closed_exactly_once(tmp_path):
    gate = asyncio.Event()

    class _P:
        cache_key = "k"

        def __init__(self):
            self.closed = 0
            self.calls = 0

        async def enrich_profiles(self, songs):
            self.calls += 1
            await gate.wait()
            return [SongMusicProfile(song_id=s.song_id) for s in songs]

        async def aclose(self):
            self.closed += 1

    p1, p2 = _P(), _P()
    with SongCacheDB(tmp_path / "c.db") as db:
        kw = dict(missing_ai=[_song(1)], db=db, include_lyric=False, provider_scope="same", close_after=True)
        t1 = asyncio.create_task(coalesce_ai_enrichment(provider=p1, **kw))
        await asyncio.sleep(0)
        t2 = asyncio.create_task(coalesce_ai_enrichment(provider=p2, **kw))
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(t1, t2)
    assert p1.calls + p2.calls == 1
    assert p1.closed == 1 and p2.closed == 1
