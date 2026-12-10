"""Phase 2.8 tests: built-in Web QR login, modular static/router endpoints, and shared services."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from qqmusic_api import Credential
from qqmusic_api.models.login import QR, QRCodeLoginEvents, QRLoginResult, QRLoginType
from typer.testing import CliRunner

from qqmusic_smart_sorter.cli import app as cli_app
from qqmusic_smart_sorter.config import AIProviderMode, Settings
from qqmusic_smart_sorter.services import WebQRAuthManager
from qqmusic_smart_sorter.web import create_web_app


class _InMemoryKeyringStore:
    """In-memory stand-in for OS keyring during unit tests (never touches real OS vault)."""

    def __init__(self) -> None:
        self.cred: Credential | None = None

    def backend_description(self) -> str:
        return "InMemoryTestKeyring"

    def load(self) -> Credential | None:
        return self.cred

    def save(self, cred: Credential) -> None:
        self.cred = cred

    def delete(self) -> bool:
        existed = self.cred is not None
        self.cred = None
        return existed


class _FakeQRClient:
    """Mock `qqmusic_api.Client` driving scripted QR login state sequences."""

    def __init__(self, events: list[QRLoginResult], *, delay: float = 0.01) -> None:
        self._events = list(events)
        self._delay = delay
        self.closed = False
        self.login = SimpleNamespace(
            get_qrcode=self._get_qrcode,
            check_qrcode=self._check_qrcode,
            checking_mobile_qrcode=self._checking_mobile_qrcode,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.closed = True
        return None

    async def _get_qrcode(self, login_type: QRLoginType) -> QR:
        return QR(
            data=b"\x89PNG\r\n\x1a\nfakepngbytes",
            qr_type=login_type,
            mimetype="image/png",
            identifier="fake-qr-id",
        )

    async def _check_qrcode(self, _qr: QR) -> QRLoginResult:
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        if len(self._events) > 1:
            return self._events.pop(0)
        return self._events[0]

    async def _checking_mobile_qrcode(self, _qr: QR, *, deadline: float = 0.0):
        _ = deadline
        for item in self._events:
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            yield item


def test_web_qr_login_wx_flow_persists_credential_without_leaking_secrets(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    app = create_web_app(settings)
    studio = app.state.studio
    mem_store = _InMemoryKeyringStore()
    studio.make_store = lambda: mem_store  # type: ignore[method-assign]

    secret_token = "W_X_super_secret_musickey_must_never_leak"
    fake_cred = Credential(
        musicid=888888,
        musickey=secret_token,
        encrypt_uin="oK4i7e6P7e4q",
        login_type=1,
    )
    fake_client = _FakeQRClient(
        [
            QRLoginResult(event=QRCodeLoginEvents.SCAN),
            QRLoginResult(event=QRCodeLoginEvents.CONF),
            QRLoginResult(event=QRCodeLoginEvents.DONE, credential=fake_cred),
        ],
        delay=0.01,
    )
    studio.qr_auth = WebQRAuthManager(
        store_factory=studio.make_store,
        device_path=settings.device_cache_path,
        client_factory=lambda **_kwargs: fake_client,
    )

    with TestClient(app) as client:
        # Initially logged out
        st0 = client.get("/api/status").json()
        assert st0["auth"]["logged_in"] is False

        # Start WX QR session
        r_start = client.post("/api/auth/qr/start", json={"method": "wx"})
        assert r_start.status_code == 200
        start_body = r_start.json()
        assert start_body["method"] == "wx"
        assert start_body["qr_data_url"].startswith("data:image/png;base64,")
        assert secret_token not in r_start.text
        sid = start_body["session_id"]

        # Poll until DONE (fast mocked sequence)
        final_body = None
        for _ in range(40):
            r_poll = client.get(f"/api/auth/qr/{sid}")
            assert r_poll.status_code == 200
            assert secret_token not in r_poll.text
            body = r_poll.json()
            if body["status"] == "done":
                final_body = body
                break
            time.sleep(0.05)

        assert final_body is not None
        assert final_body["auth"]["logged_in"] is True
        assert final_body["auth"]["musicid"] == 888888
        assert final_body["auth"]["login_type_label"] == "WeChat (微信)"
        assert mem_store.cred is not None
        assert mem_store.cred.musickey == secret_token
        assert fake_client.closed is True

        # /api/status now reflects logged-in state cleanly without secrets
        r_st1 = client.get("/api/status")
        assert secret_token not in r_st1.text
        assert r_st1.json()["auth"]["logged_in"] is True

        # Logout clears keyring & flips status back to logged_out
        r_out = client.post("/api/auth/logout")
        assert r_out.status_code == 200
        assert r_out.json()["removed"] is True
        assert r_out.json()["auth"]["logged_in"] is False
        assert mem_store.cred is None


def test_web_qr_login_mobile_stream_refuse_and_cancel(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    app = create_web_app(settings)
    studio = app.state.studio
    mem_store = _InMemoryKeyringStore()
    studio.make_store = lambda: mem_store  # type: ignore[method-assign]

    # 1) Mobile channel returning REFUSE
    mobile_client = _FakeQRClient(
        [
            QRLoginResult(event=QRCodeLoginEvents.SCAN),
            QRLoginResult(event=QRCodeLoginEvents.REFUSE),
        ],
        delay=0.01,
    )
    studio.qr_auth = WebQRAuthManager(
        store_factory=studio.make_store,
        client_factory=lambda **_kwargs: mobile_client,
    )

    with TestClient(app) as client:
        # Invalid login method returns 400
        r_bad = client.post("/api/auth/qr/start", json={"method": "unknown"})
        assert r_bad.status_code == 400

        r_start = client.post("/api/auth/qr/start", json={"method": "mobile"})
        assert r_start.status_code == 200
        sid = r_start.json()["session_id"]

        refused = False
        for _ in range(30):
            body = client.get(f"/api/auth/qr/{sid}").json()
            if body["status"] == "refused":
                refused = True
                break
            time.sleep(0.03)
        assert refused is True
        assert mobile_client.closed is True

        # 2) Long-running SCAN session can be cancelled cleanly
        slow_client = _FakeQRClient(
            [QRLoginResult(event=QRCodeLoginEvents.SCAN)],
            delay=0.2,
        )
        studio.qr_auth = WebQRAuthManager(
            store_factory=studio.make_store,
            client_factory=lambda **_kwargs: slow_client,
        )
        r_s2 = client.post("/api/auth/qr/start", json={"method": "qq"})
        assert r_s2.status_code == 200
        sid2 = r_s2.json()["session_id"]

        r_cancel = client.post(f"/api/auth/qr/{sid2}/cancel")
        assert r_cancel.status_code == 200
        assert r_cancel.json()["ok"] is True
        assert client.get(f"/api/auth/qr/{sid2}").json()["status"] == "cancelled"
        assert slow_client.closed is True


def test_web_serves_modular_static_assets_with_no_cache(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    app = create_web_app(settings)
    with TestClient(app) as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "/static/styles.css" in r_idx.text
        assert "/static/js/app.js" in r_idx.text
        assert "authModal" in r_idx.text

        for path in (
            "/static/styles.css",
            "/static/js/api.js",
            "/static/js/charts.js",
            "/static/js/qr_auth.js",
            "/static/js/cache_view.js",
            "/static/js/modals.js",
            "/static/js/app.js",
        ):
            r = client.get(path)
            assert r.status_code == 200, f"Static asset failed: {path}"
            assert r.headers.get("cache-control") == "no-cache"


@pytest.mark.asyncio
async def test_web_qr_auth_manager_supersedes_slow_request_when_switching_tabs() -> None:
    """Rapidly switching from slow WX to fast QQ must discard the late WX session and close its client."""
    mem_store = _InMemoryKeyringStore()
    clients_created: list[_FakeQRClient] = []

    class _SlowThenFastClient(_FakeQRClient):
        def __init__(self, qr_delay: float) -> None:
            super().__init__([QRLoginResult(event=QRCodeLoginEvents.SCAN)], delay=0.05)
            self._qr_delay = qr_delay

        async def _get_qrcode(self, login_type: QRLoginType) -> QR:
            await asyncio.sleep(self._qr_delay)
            return await super()._get_qrcode(login_type)

    delays = iter([0.12, 0.01])  # First call (wx) is slow, second call (qq) is fast

    def _factory(**_kwargs):
        c = _SlowThenFastClient(next(delays))
        clients_created.append(c)
        return c

    mgr = WebQRAuthManager(store_factory=lambda: mem_store, client_factory=_factory)
    wx_task = asyncio.create_task(mgr.start_session("wx"))
    await asyncio.sleep(0.02)  # Let slow wx enter get_qrcode
    qq_res = await mgr.start_session("qq")
    wx_res = await wx_task

    assert qq_res["method"] == "qq"
    assert qq_res["status"] == "scan"
    assert qq_res["session_id"]
    # Late WX request MUST be superseded & its client closed without overwriting active QQ session!
    assert wx_res["superseded"] is True
    assert wx_res["status"] == "cancelled"
    assert clients_created[0].closed is True
    assert mgr.get_status(qq_res["session_id"])["method"] == "qq"

    await mgr.close_all()
    assert clients_created[1].closed is True


def test_multi_account_switch_archives_and_restores_playlists_preserving_global_song_cache(
    tmp_path: Path,
) -> None:
    from qqmusic_smart_sorter.providers import SongNativeFeatures
    from qqmusic_smart_sorter.storage import SongCacheDB

    db_path = tmp_path / "songs_profile.db"
    with SongCacheDB(db_path) as db:
        # Global song cache shared across all accounts
        db.upsert_native([SongNativeFeatures(song_id=1001, title="晴天", singers=["周杰伦"])])

        # Account A (WeChat, musicid=11111)
        assert db.switch_active_account(11111) is False
        db.save_playlist_catalog([(53, 9001, "微信歌单37", 16, 1700001000)])
        db.save_playlist_state(dirid=53, tid=9001, title="微信歌单37", song_ids=[1001])

        # Switch to Account B (QQ, musicid=22222) -> archives A, clears active playlist tables
        assert db.switch_active_account(22222) is True
        assert db.load_playlist_catalog() == []
        assert db.list_playlist_states() == {}
        # Global song cache is preserved!
        assert 1001 in db.get_native_map([1001])

        db.save_playlist_catalog([(10, 8001, "QQ歌单A", 5, 1700002000)])
        db.save_playlist_state(dirid=10, tid=8001, title="QQ歌单A", song_ids=[1001])

        # Switch BACK to Account A (11111) -> restores A's catalog & baseline losslessly!
        assert db.switch_active_account(11111) is True
        cat_a = db.load_playlist_catalog()
        assert len(cat_a) == 1 and cat_a[0].title == "微信歌单37"
        st_a = db.get_playlist_state(53)
        assert st_a is not None and st_a.song_ids == [1001]
        assert db.get_playlist_state(10) is None

        # Switch BACK to Account B (22222) -> restores B's catalog & baseline too!
        assert db.switch_active_account(22222) is True
        cat_b = db.load_playlist_catalog()
        assert len(cat_b) == 1 and cat_b[0].title == "QQ歌单A"
        assert db.get_playlist_state(10) is not None


def test_cli_exposes_proof_and_cache_backfill_commands() -> None:
    import re

    ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "140"})

    r_proof = runner.invoke(cli_app, ["proof", "--help"])
    assert r_proof.exit_code == 0
    proof_out = ansi_re.sub("", r_proof.output).lower()
    assert "empirical sort proof" in proof_out

    r_cache = runner.invoke(cli_app, ["cache", "--help"])
    assert r_cache.exit_code == 0
    cache_out = ansi_re.sub("", r_cache.output)
    assert "--backfill-versions" in cache_out
