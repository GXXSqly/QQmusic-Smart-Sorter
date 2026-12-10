"""Session 5 tests: Settings modal & safe .env, official y.qq.com links, cache account scope,
dirid=201 Favorites read-only protection, sleep-safe heartbeat auto-exit, client self-healing,
and Win/macOS independent app-window launcher.
"""

from __future__ import annotations

import asyncio
import plistlib
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from qqmusic_api import Credential, CredentialExpiredError

from qqmusic_smart_sorter.config import AIProviderMode, Settings
from qqmusic_smart_sorter.launcher import build_app_window_command, find_free_port
from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.qqmusic import (
    FAVORITES_DIRID,
    PlaylistSafetyError,
    SafeQQMusicClient,
    build_qqmusic_song_url,
)
from qqmusic_smart_sorter.services import (
    LoadedPlaylistContext,
    TrackMeta,
    analyze_playlist_health,
    apply_playlist_order_safe,
    mask_secret,
    undo_snapshot_safe,
    update_env_file,
)
from qqmusic_smart_sorter.storage import PlaylistSnapshot, SnapshotSongEntry, SongCacheDB
from qqmusic_smart_sorter.web import create_web_app
from qqmusic_smart_sorter.web.lifecycle import StudioLifecycleManager


class _FakeKeyringStore:
    def __init__(self, cred: Credential | None = None) -> None:
        self.cred = cred
        self.saved_history: list[Credential] = []

    def backend_description(self) -> str:
        return "FakeTestKeyring"

    def load(self) -> Credential | None:
        return self.cred

    def save(self, cred: Credential) -> None:
        self.cred = cred
        self.saved_history.append(cred)

    def delete(self) -> bool:
        had = self.cred is not None
        self.cred = None
        return had


def _make_native(song_id: int, title: str, mid: str = "0039MnYb0qxYhV") -> SongNativeFeatures:
    return SongNativeFeatures(
        song_id=song_id,
        song_mid=mid,
        song_type=1,
        title=title,
        singers=["周杰伦"],
        album="叶惠美",
        genre="Pop",
        language="国语",
        pub_time="2003-07-31",
    )


def _make_profile(song_id: int) -> SongMusicProfile:
    return SongMusicProfile(
        song_id=song_id,
        primary_genre="华语流行",
        sub_genre="校园民谣摇滚",
        instrumentation="木吉他与鼓组",
        detected_version="original",
        energy=5.5,
        valence=6.0,
        tempo_feel=5.5,
        acousticness=6.5,
        vibe_summary="清新怀旧",
        provider_tag="native_only:v1",
    )


# ---------------------------------------------------------------------------
# 1) Settings Service & Safe `.env` Persistence + Live AI Probe
# ---------------------------------------------------------------------------


def test_update_env_file_preserves_comments_and_blocks_injection(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Top comment\n"
        "QMSS_AI_PROVIDER=gemini_ai_studio\n"
        "UNRELATED_KEEP=hello\n"
        "GEMINI_API_KEY=old-secret-123456\n",
        encoding="utf-8",
    )

    update_env_file(
        env_file,
        {
            "QMSS_AI_PROVIDER": "openai_compatible",
            "QMSS_OPENAI_MODEL": "qwen 4 local #comment",
            "QMSS_GEMINI_THINKING_LEVEL": "MEDIUM",
        },
    )
    text = env_file.read_text(encoding="utf-8")
    assert "# Top comment" in text
    assert "UNRELATED_KEEP=hello" in text
    assert "GEMINI_API_KEY=old-secret-123456" in text  # Untouched secret preserved
    assert "QMSS_AI_PROVIDER=openai_compatible" in text
    assert 'QMSS_OPENAI_MODEL="qwen 4 local #comment"' in text
    assert "QMSS_GEMINI_THINKING_LEVEL=MEDIUM" in text

    with pytest.raises(ValueError, match="换行"):
        update_env_file(env_file, {"QMSS_GEMINI_MODEL": "gemini-4-neon\nEVIL=1"})


def test_settings_api_masks_secrets_persists_env_and_tests_ai(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    raw_secret = "AIzaSySUPERSECRETKEY998877"
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.GEMINI_AI_STUDIO,
        GEMINI_API_KEY=raw_secret,
        QMSS_GEMINI_MODEL="gemini-4-neon",
        QMSS_GEMINI_THINKING_LEVEL="LOW",
    )
    app = create_web_app(settings, env_path=env_file)

    with TestClient(app) as client:
        # GET /api/settings never leaks raw secret
        r = client.get("/api/settings")
        assert r.status_code == 200
        assert raw_secret not in r.text
        data = r.json()
        assert data["has_gemini_api_key"] is True
        assert data["gemini_api_key_masked"] == mask_secret(raw_secret)
        assert data["gemini_thinking_level"] == "LOW"

        # PUT with empty gemini_api_key preserves existing secret & hot-updates model/thinking
        r2 = client.put(
            "/api/settings",
            json={
                "ai_provider": "gemini_ai_studio",
                "gemini_api_key": "",
                "gemini_model": "gemini-4-neon",
                "gemini_thinking_level": "HIGH",
            },
        )
        assert r2.status_code == 200
        assert raw_secret not in r2.text
        assert app.state.studio.settings.gemini_api_key == raw_secret
        assert app.state.studio.settings.gemini_thinking_level == "HIGH"
        assert "QMSS_GEMINI_THINKING_LEVEL=HIGH" in env_file.read_text(encoding="utf-8")

        # POST /api/settings/test_ai probes unsaved draft (`native_only`) without mutating saved config
        r_test = client.post("/api/settings/test_ai", json={"ai_provider": "native_only"})
        assert r_test.status_code == 200
        test_data = r_test.json()
        assert test_data["ok"] is True
        assert test_data["provider_key"].startswith("native_only")
        assert app.state.studio.settings.ai_provider == AIProviderMode.GEMINI_AI_STUDIO

        # PUT clear_gemini_api_key removes key and switches to native_only cleanly
        r3 = client.put(
            "/api/settings",
            json={
                "ai_provider": "native_only",
                "clear_gemini_api_key": True,
            },
        )
        assert r3.status_code == 200
        assert r3.json()["settings"]["has_gemini_api_key"] is False
        assert app.state.studio.settings.gemini_api_key is None

        # GET /api/status reflects updated provider_chip dynamically!
        st = client.get("/api/status").json()
        assert st["default_provider"] == "native_only"
        assert st["provider_chip"] == "无 Key 原生模式"

        # Invalid URL scheme rejected cleanly
        r_bad = client.put(
            "/api/settings",
            json={
                "ai_provider": "openai_compatible",
                "openai_base_url": "ftp://invalid-endpoint",
            },
        )
        assert r_bad.status_code == 400


# ---------------------------------------------------------------------------
# 2) Official y.qq.com Safe External Links
# ---------------------------------------------------------------------------


def test_build_qqmusic_song_url_sanitization_and_health_inclusion() -> None:
    assert build_qqmusic_song_url("0039MnYb0qxYhV") == "https://y.qq.com/n/ryqq/songDetail/0039MnYb0qxYhV"
    assert build_qqmusic_song_url("") == ""
    assert build_qqmusic_song_url("../etc/passwd") == ""
    assert build_qqmusic_song_url("javascript:alert(1)") == ""
    assert build_qqmusic_song_url("short") == ""

    tracks = [
        TrackMeta(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天", singers=("周杰伦",)),
        TrackMeta(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天", singers=("周杰伦",)),
        TrackMeta(song_id=2, song_type=1, song_mid="001AbCdEfGhIjK", title="晴天 (Live)", singers=("某翻唱",)),
    ]
    natives = [
        _make_native(1, "晴天", "0039MnYb0qxYhV"),
        _make_native(1, "晴天", "0039MnYb0qxYhV"),
        _make_native(2, "晴天 (Live)", "001AbCdEfGhIjK"),
    ]
    profiles = [_make_profile(1), _make_profile(1), _make_profile(2).model_copy(update={"detected_version": "live_cover"})]
    sim = np.ones((3, 3), dtype=np.float32)

    report = analyze_playlist_health(
        dirid=10,
        title="测试歌单",
        tracks=tracks,
        natives=natives,
        profiles=profiles,
        sim=sim,
    )
    assert report["exact_duplicates"][0]["qqmusic_url"] == "https://y.qq.com/n/ryqq/songDetail/0039MnYb0qxYhV"
    assert report["title_duplicates"][0]["entries"][0]["qqmusic_url"].startswith("https://y.qq.com/n/ryqq/songDetail/")
    assert report["non_original_tracks"][0]["qqmusic_url"] == "https://y.qq.com/n/ryqq/songDetail/001AbCdEfGhIjK"


# ---------------------------------------------------------------------------
# 3) Cache Library Account Scope Filtering
# ---------------------------------------------------------------------------


def test_cache_library_scope_filters_by_active_account(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    db_path = settings.data_dir / "songs_profile.db"
    with SongCacheDB(db_path) as db:
        db.upsert_native([
            _make_native(101, "账号A歌1", "001AAAAAAAA111"),
            _make_native(102, "账号A歌2", "002AAAAAAAA222"),
            _make_native(201, "账号B歌1", "003BBBBBBBB333"),
            _make_native(202, "账号B歌2", "004BBBBBBBB444"),
        ])
        db.set_active_account_id(10001)
        db.save_playlist_tracks_cache(
            dirid=50,
            tid=500,
            title="A歌单",
            declared_total=2,
            tracks=[{"song_id": 101, "title": "账号A歌1"}, {"song_id": 102, "title": "账号A歌2"}],
        )
        # Switch to account B and store its playlist tracks
        db.switch_active_account(20002)
        db.save_playlist_tracks_cache(
            dirid=60,
            tid=600,
            title="B歌单",
            declared_total=2,
            tracks=[{"song_id": 201, "title": "账号B歌1"}, {"song_id": 202, "title": "账号B歌2"}],
        )

    app = create_web_app(settings, env_path=tmp_path / ".env")
    # Simulate logged-in account B (20002)
    cred_b = Credential(musicid=20002, musickey="fake_b_key", encrypt_uin="oK4b1234", login_type=2)
    app.state.studio.make_store = lambda: _FakeKeyringStore(cred_b)  # type: ignore[method-assign]

    with TestClient(app) as client:
        all_resp = client.get("/api/cache/songs?scope=all").json()
        assert all_resp["scope"] == "all"
        assert all_resp["total_native_count"] == 4
        assert all_resp["account_song_count"] == 2
        assert len(all_resp["songs"]) == 4
        assert all_resp["songs"][0]["qqmusic_url"].startswith("https://y.qq.com/n/ryqq/songDetail/")

        acc_resp = client.get("/api/cache/songs?scope=account").json()
        assert acc_resp["scope"] == "account"
        assert {s["song_id"] for s in acc_resp["songs"]} == {201, 202}


# ---------------------------------------------------------------------------
# 4) Favorites (`dirid=201`) Read-Only Protection (Backend + Web API)
# ---------------------------------------------------------------------------


def test_favorites_dirid_201_is_read_only_protected(tmp_path: Path) -> None:
    cred = Credential(musicid=12345, musickey="fake_key", encrypt_uin="oK123", login_type=1)
    safe_client = SafeQQMusicClient(cred)
    with pytest.raises(PlaylistSafetyError, match="我喜欢"):
        asyncio.run(
            safe_client.reorder_songs_safe(
                dirid=FAVORITES_DIRID,
                tid=888,
                current_songs=[(1, 1), (2, 1)],
                target_songs=[(2, 1), (1, 1)],
            )
        )

    db_path = tmp_path / "songs.db"
    with SongCacheDB(db_path) as db:
        with pytest.raises(PlaylistSafetyError, match="我喜欢"):
            asyncio.run(
                apply_playlist_order_safe(
                    client=safe_client,
                    db=db,
                    snapshot_dir=tmp_path / "snaps",
                    dirid=FAVORITES_DIRID,
                    tid=888,
                    title="我喜欢",
                    mode_value="smooth_flow",
                    provider_key="native_only:v1",
                    target_tracks=[TrackMeta(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天")],
                    score_before=0.5,
                    score_after=0.7,
                )
            )

        snap = PlaylistSnapshot(
            snapshot_id="201_test",
            created_at="2026-12-10T00:00:00+00:00",
            dirid=FAVORITES_DIRID,
            tid=888,
            playlist_title="我喜欢",
            mode="smooth_flow",
            provider_key="native_only:v1",
            score_before=0.5,
            score_after=0.7,
            before_songs=[SnapshotSongEntry(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天", singers=["周杰伦"])],
            after_songs=[SnapshotSongEntry(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天", singers=["周杰伦"])],
        )
        with pytest.raises(PlaylistSafetyError, match="我喜欢"):
            asyncio.run(undo_snapshot_safe(client=safe_client, db=db, snapshot=snap))

    # Web API: dirid=201 preview & health work, apply returns HTTP 409!
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    app = create_web_app(settings, env_path=tmp_path / ".env")
    studio = app.state.studio
    studio.make_store = lambda: _FakeKeyringStore(cred)  # type: ignore[method-assign]

    async def _fake_write_client():
        return safe_client

    studio.ensure_healthy_client_for_write = _fake_write_client  # type: ignore[method-assign]
    studio.loaded[FAVORITES_DIRID] = LoadedPlaylistContext(
        dirid=FAVORITES_DIRID,
        tid=888,
        title="我喜欢",
        declared_total=2,
        tracks=[
            TrackMeta(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天", singers=("周杰伦",)),
            TrackMeta(song_id=2, song_type=1, song_mid="001AbCdEfGhIjK", title="七里香", singers=("周杰伦",)),
        ],
        natives=[_make_native(1, "晴天"), _make_native(2, "七里香", "001AbCdEfGhIjK")],
        profiles=[_make_profile(1), _make_profile(2)],
        sim=np.array([[1.0, 0.8], [0.8, 1.0]], dtype=np.float32),
        provider_key="native_only:v1",
        native_cache_hits=2,
        ai_cache_hits=2,
    )

    with TestClient(app) as client:
        prev = client.post(f"/api/playlists/{FAVORITES_DIRID}/preview", json={"mode": "smooth_flow"})
        assert prev.status_code == 200
        pdata = prev.json()
        assert pdata["is_favorites"] is True
        assert pdata["read_only"] is True
        assert "我喜欢" in pdata["read_only_reason"]
        assert pdata["tracks"][0]["qqmusic_url"].startswith("https://y.qq.com/n/ryqq/songDetail/")

        health = client.get(f"/api/playlists/{FAVORITES_DIRID}/health")
        assert health.status_code == 200

        apply_resp = client.post(
            f"/api/playlists/{FAVORITES_DIRID}/apply",
            json={"mode": "smooth_flow", "ordered_indices": [1, 0], "score_before": 0.5, "score_after": 0.8},
        )
        assert apply_resp.status_code == 409
        assert "我喜欢" in apply_resp.json()["detail"]


# ---------------------------------------------------------------------------
# 5) Sleep-Safe Lifecycle Heartbeat & Auto-Exit + Client Self-Healing
# ---------------------------------------------------------------------------


def test_lifecycle_manager_f5_reload_active_work_sleep_wake_and_auto_exit() -> None:
    clock = {"mono": 100.0, "wall": 1_700_000_000.0}
    active_work = {"busy": False}
    events = {"wakes": 0, "shutdowns": 0}

    mgr = StudioLifecycleManager(
        enabled=True,
        grace_seconds=14.0,
        client_ttl_seconds=12.0,
        wake_shield_seconds=25.0,
        sleep_jump_threshold=5.0,
        has_active_work=lambda: active_work["busy"],
        on_sleep_wake=lambda: events.__setitem__("wakes", events["wakes"] + 1),
        on_shutdown=lambda: events.__setitem__("shutdowns", events["shutdowns"] + 1),
        mono_clock=lambda: clock["mono"],
        wall_clock=lambda: clock["wall"],
    )

    # Tab connects
    mgr.record_heartbeat("tab-1")
    clock["mono"] += 1.0
    clock["wall"] += 1.0
    assert mgr.evaluate_tick() is False

    # F5 refresh: tab sends bye, new tab connects 2 seconds later -> NO shutdown
    mgr.record_bye("tab-1")
    clock["mono"] += 2.0
    clock["wall"] += 2.0
    assert mgr.evaluate_tick() is False
    mgr.record_heartbeat("tab-2")
    assert events["shutdowns"] == 0

    # OS sleep/hibernate jump (+600s wall & mono): MUST NOT shut down, activates wake shield & calls on_sleep_wake!
    clock["mono"] += 600.0
    clock["wall"] += 600.0
    assert mgr.evaluate_tick() is False
    assert events["wakes"] == 1
    assert events["shutdowns"] == 0

    # Even if tab-2 immediately sends bye during wake shield, shutdown waits until wake shield ends
    mgr.record_bye("tab-2")
    for _ in range(15):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    assert events["shutdowns"] == 0

    # Active work (e.g. cloud sync / AI backfill) blocks shutdown even after wake shield expires
    active_work["busy"] = True
    for _ in range(20):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    assert events["shutdowns"] == 0

    # Work completes -> 14s grace window elapses cleanly -> triggers auto-exit!
    active_work["busy"] = False
    for _ in range(13):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    clock["mono"] += 1.0
    clock["wall"] += 1.0
    assert mgr.evaluate_tick() is True
    assert events["shutdowns"] == 1


def test_studio_state_sleep_wake_self_heals_and_refreshes_expired_credential(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        _env_file=None,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
    )
    app = create_web_app(settings, env_path=tmp_path / ".env")
    studio = app.state.studio

    old_cred = Credential(musicid=55555, musickey="old_expired_key", encrypt_uin="oK555", login_type=1)
    new_cred = Credential(musicid=55555, musickey="fresh_refreshed_key", encrypt_uin="oK555", login_type=1)
    store = _FakeKeyringStore(old_cred)
    studio.make_store = lambda: store  # type: ignore[method-assign]

    created_clients: list[object] = []

    class _MockSafeClient:
        def __init__(self, cred: Credential, **_kwargs) -> None:
            self.cred = cred
            self.opened = False
            self.closed = False
            created_clients.append(self)

        async def open(self):
            self.opened = True
            return self

        async def close(self):
            self.closed = True

        async def check_expired(self) -> bool:
            return self.cred.musickey == "old_expired_key"

        async def refresh_credential(self) -> Credential | None:
            return new_cred

        async def ping(self) -> str:
            if self.cred.musickey == "old_expired_key":
                raise CredentialExpiredError("expired")
            return f"ok:{self.cred.musickey}"

    monkeypatch.setattr("qqmusic_smart_sorter.web.state.SafeQQMusicClient", _MockSafeClient)

    # Simulate client reporting OS sleep wake via HTTP heartbeat
    with TestClient(app) as client:
        hb = client.post("/api/lifecycle/heartbeat", json={"client_id": "tab-wake", "wake": True})
        assert hb.status_code == 200
        assert hb.json()["wake_events"] == 1
        assert studio._client_stale is True
        assert studio._force_recheck_cred is True

        # Static new ES modules load with no-cache
        for mod in ("/static/js/settings.js", "/static/js/lifecycle.js"):
            resp = client.get(mod)
            assert resp.status_code == 200
            assert resp.headers.get("cache-control") == "no-cache"

    # Next cloud read transparently detects expired cred, refreshes, saves to keyring, and succeeds!
    res = asyncio.run(studio.run_cloud_read(lambda c: c.ping()))
    assert res == "ok:fresh_refreshed_key"
    assert store.cred is not None and store.cred.musickey == "fresh_refreshed_key"
    assert len(store.saved_history) == 1
    assert len(created_clients) == 2  # initial check client + refreshed client


# ---------------------------------------------------------------------------
# 6) Cross-Platform App Window Command & macOS `.app` Bundle Generator
# ---------------------------------------------------------------------------


def test_launcher_app_command_and_macos_bundle_builder(tmp_path: Path) -> None:
    cmd = build_app_window_command(r"C:\Edge\msedge.exe", "http://127.0.0.1:8799", width=1360, height=880)
    assert cmd[0].endswith("msedge.exe")
    assert "--app=http://127.0.0.1:8799" in cmd
    assert "--window-size=1360,880" in cmd

    free_port = find_free_port(18799, span=5)
    assert 18799 <= free_port < 18804

    # Validate macOS `.app` bundle builder output structure & LF script endings
    import importlib.util

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "build_macos_app.py"
    spec = importlib.util.spec_from_file_location("build_macos_app", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    out_app = tmp_path / "QQ 音乐智能理歌台.app"
    built = mod.build_macos_app_bundle(Path(__file__).resolve().parents[1], out_app)
    assert (built / "Contents" / "Info.plist").is_file()
    plist = plistlib.loads((built / "Contents" / "Info.plist").read_bytes())
    assert plist["CFBundleExecutable"] == "launch"
    assert plist["LSUIElement"] is True

    launcher_bytes = (built / "Contents" / "MacOS" / "launch").read_bytes()
    assert b"\r" not in launcher_bytes
    assert b"scripts/launch_studio.py" in launcher_bytes
