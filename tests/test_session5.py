"""Session 5 tests: Settings modal & safe .env, cache account scope, dirid=201 Favorites
read-only protection, cyclic loop-seam sorting (#N -> #1), WebSocket presence & sleep-safe
auto-exit, client self-healing, and fast Win/macOS launchers.
"""

from __future__ import annotations

import asyncio
import plistlib
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from qqmusic_api import Credential, CredentialExpiredError

from qqmusic_smart_sorter.config import AIProviderMode, Settings, SortMode
from qqmusic_smart_sorter.launcher import (
    build_app_window_command,
    find_free_port,
    find_running_studio_port,
)
from qqmusic_smart_sorter.providers import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.qqmusic import (
    FAVORITES_DIRID,
    PlaylistSafetyError,
    SafeQQMusicClient,
)
from qqmusic_smart_sorter.services import (
    LoadedPlaylistContext,
    TrackMeta,
    apply_playlist_order_safe,
    mask_secret,
    undo_snapshot_safe,
    update_env_file,
)
from qqmusic_smart_sorter.sorting import default_loop_closure_for_mode, sort_playlist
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


def _make_native(song_id: int, title: str, mid: str = "0039MnYb0qxYhV", singer: str = "周杰伦") -> SongNativeFeatures:
    return SongNativeFeatures(
        song_id=song_id,
        song_mid=mid,
        song_type=1,
        title=title,
        singers=[singer],
        album="叶惠美",
        genre="Pop",
        language="国语",
        pub_time="2003-07-31",
    )


def _make_profile(song_id: int, energy: float = 5.5, valence: float = 6.0) -> SongMusicProfile:
    return SongMusicProfile(
        song_id=song_id,
        primary_genre="华语流行",
        sub_genre="校园民谣摇滚",
        instrumentation="木吉他与鼓组",
        detected_version="original",
        energy=energy,
        valence=valence,
        tempo_feel=energy,
        acousticness=max(0.0, 10.0 - energy),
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
    assert "GEMINI_API_KEY=old-secret-123456" in text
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
        r = client.get("/api/settings")
        assert r.status_code == 200
        assert raw_secret not in r.text
        data = r.json()
        assert data["has_gemini_api_key"] is True
        assert data["gemini_api_key_masked"] == mask_secret(raw_secret)
        assert data["gemini_thinking_level"] == "LOW"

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

        r_test = client.post("/api/settings/test_ai", json={"ai_provider": "native_only"})
        assert r_test.status_code == 200
        test_data = r_test.json()
        assert test_data["ok"] is True
        assert test_data["provider_key"].startswith("native_only")
        assert app.state.studio.settings.ai_provider == AIProviderMode.GEMINI_AI_STUDIO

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

        st = client.get("/api/status").json()
        assert st["default_provider"] == "native_only"
        assert st["provider_chip"] == "无 Key 原生模式"
        smooth_meta = next(m for m in st["modes"] if m["id"] == "smooth_flow")
        assert smooth_meta["default_loop_closure"] is True
        linear_meta = next(m for m in st["modes"] if m["id"] == "active_to_calm")
        assert linear_meta["default_loop_closure"] is False

        r_bad = client.put(
            "/api/settings",
            json={
                "ai_provider": "openai_compatible",
                "openai_base_url": "ftp://invalid-endpoint",
            },
        )
        assert r_bad.status_code == 400


# ---------------------------------------------------------------------------
# 2) Cyclic Loop-Seam (#N -> #1) Sorting Optimization
# ---------------------------------------------------------------------------


def test_cyclic_loop_closure_optimizes_wrap_around_seam_and_honors_locks() -> None:
    # Construct a 6-song ring graph where true cyclic order is 0-1-2-3-4-5-0 (all cycle edges = 0.95),
    # while non-adjacent pairs have low similarity (0.10), scrambled initially as [0, 3, 1, 4, 2, 5].
    ring_order = [0, 1, 2, 3, 4, 5]
    n = 6
    sim_ring = np.full((n, n), 0.10, dtype=np.float64)
    np.fill_diagonal(sim_ring, 1.0)
    for k in range(n):
        a, b = ring_order[k], ring_order[(k + 1) % n]
        sim_ring[a, b] = 0.95
        sim_ring[b, a] = 0.95

    scramble = [0, 3, 1, 4, 2, 5]
    sim = sim_ring[np.ix_(scramble, scramble)]
    natives = [_make_native(10 + i, f"Song {i}", singer=f"Singer {i}") for i in range(n)]
    profiles = [_make_profile(10 + i, energy=2.0 + i) for i in range(n)]

    assert default_loop_closure_for_mode(SortMode.SMOOTH_FLOW) is True
    assert default_loop_closure_for_mode(SortMode.ACTIVE_TO_CALM) is False

    # Cyclic smooth_flow finds the exact ring with wrap-around seam = 0.95!
    res_loop = sort_playlist(natives, profiles, mode=SortMode.SMOOTH_FLOW, precomputed_sim=sim)
    assert res_loop.loop_closure is True
    assert res_loop.loop_seam_after == pytest.approx(0.95, abs=1e-4)
    assert res_loop.score_after == pytest.approx(0.95, abs=1e-4)
    assert res_loop.min_seam_after == pytest.approx(0.95, abs=1e-4)

    # With locked track at slot 0, cyclic optimization still preserves lock & closes the loop cleanly!
    res_locked = sort_playlist(
        natives,
        profiles,
        mode=SortMode.SMOOTH_FLOW,
        locked_positions={2: 0},
        precomputed_sim=sim,
        loop_closure=True,
    )
    assert res_locked.ordered_indices[0] == 2
    assert res_locked.loop_seam_after == pytest.approx(0.95, abs=1e-4)

    # Explicit open-path mode (`loop_closure=False`) works and still reports telemetry
    res_open = sort_playlist(
        natives,
        profiles,
        mode=SortMode.SMOOTH_FLOW,
        precomputed_sim=sim,
        loop_closure=False,
    )
    assert res_open.loop_closure is False
    assert res_open.loop_seam_after is not None

    # Cyclic incremental insert considers the wrap-around gap between tail and head
    res_inc = sort_playlist(
        natives,
        profiles,
        mode=SortMode.INCREMENTAL_INSERT,
        new_top_count=1,
        precomputed_sim=sim,
        loop_closure=True,
    )
    assert len(res_inc.ordered_indices) == n
    assert sorted(res_inc.ordered_indices) == list(range(n))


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
        db.switch_active_account(20002)
        db.save_playlist_tracks_cache(
            dirid=60,
            tid=600,
            title="B歌单",
            declared_total=2,
            tracks=[{"song_id": 201, "title": "账号B歌1"}, {"song_id": 202, "title": "账号B歌2"}],
        )

    app = create_web_app(settings, env_path=tmp_path / ".env")
    cred_b = Credential(musicid=20002, musickey="fake_b_key", encrypt_uin="oK4b1234", login_type=2)
    app.state.studio.make_store = lambda: _FakeKeyringStore(cred_b)  # type: ignore[method-assign]

    with TestClient(app) as client:
        all_resp = client.get("/api/cache/songs?scope=all").json()
        assert all_resp["scope"] == "all"
        assert all_resp["total_native_count"] == 4
        assert all_resp["account_song_count"] == 2
        assert len(all_resp["songs"]) == 4
        assert "qqmusic_url" not in all_resp["songs"][0]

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
        declared_total=3,
        tracks=[
            TrackMeta(song_id=1, song_type=1, song_mid="0039MnYb0qxYhV", title="晴天", singers=("周杰伦",)),
            TrackMeta(song_id=2, song_type=1, song_mid="001AbCdEfGhIjK", title="七里香", singers=("周杰伦",)),
            TrackMeta(song_id=3, song_type=1, song_mid="002AbCdEfGhIjK", title="稻香", singers=("周杰伦",)),
        ],
        natives=[
            _make_native(1, "晴天"),
            _make_native(2, "七里香", "001AbCdEfGhIjK"),
            _make_native(3, "稻香", "002AbCdEfGhIjK"),
        ],
        profiles=[_make_profile(1), _make_profile(2), _make_profile(3)],
        sim=np.array([[1.0, 0.8, 0.7], [0.8, 1.0, 0.9], [0.7, 0.9, 1.0]], dtype=np.float32),
        provider_key="native_only:v1",
        native_cache_hits=3,
        ai_cache_hits=3,
    )

    with TestClient(app) as client:
        prev = client.post(f"/api/playlists/{FAVORITES_DIRID}/preview", json={"mode": "smooth_flow"})
        assert prev.status_code == 200
        pdata = prev.json()
        assert pdata["is_favorites"] is True
        assert pdata["read_only"] is True
        assert pdata["loop_closure"] is True
        assert pdata["loop_seam_after"] is not None
        assert "qqmusic_url" not in pdata["tracks"][0]

        health = client.get(f"/api/playlists/{FAVORITES_DIRID}/health")
        assert health.status_code == 200

        apply_resp = client.post(
            f"/api/playlists/{FAVORITES_DIRID}/apply",
            json={"mode": "smooth_flow", "ordered_indices": [1, 0, 2], "score_before": 0.5, "score_after": 0.8},
        )
        assert apply_resp.status_code == 409
        assert "我喜欢" in apply_resp.json()["detail"]


# ---------------------------------------------------------------------------
# 5) WebSocket Presence (Background-Safe) + Sleep/Wake Self-Healing
# ---------------------------------------------------------------------------


def test_lifecycle_manager_ws_never_expires_in_background_and_survives_sleep() -> None:
    clock = {"mono": 100.0, "wall": 1_700_000_000.0}
    active_work = {"busy": False}
    events = {"wakes": 0, "shutdowns": 0}

    mgr = StudioLifecycleManager(
        enabled=True,
        grace_seconds=14.0,
        wake_shield_seconds=25.0,
        sleep_jump_threshold=5.0,
        has_active_work=lambda: active_work["busy"],
        on_sleep_wake=lambda: events.__setitem__("wakes", events["wakes"] + 1),
        on_shutdown=lambda: events.__setitem__("shutdowns", events["shutdowns"] + 1),
        mono_clock=lambda: clock["mono"],
        wall_clock=lambda: clock["wall"],
    )

    # Browser opens persistent WebSocket and sits minimized in background for 10 minutes (600 ticks):
    # MUST NEVER falsely expire!
    mgr.register_ws("ws-1")
    for _ in range(600):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    assert events["shutdowns"] == 0

    # F5 refresh: ws-1 closes, ws-2 connects 2s later -> NO shutdown
    mgr.unregister_ws("ws-1")
    clock["mono"] += 2.0
    clock["wall"] += 2.0
    assert mgr.evaluate_tick() is False
    mgr.register_ws("ws-2")
    assert events["shutdowns"] == 0

    # OS sleep/hibernate jump (+600s): activates wake shield & triggers client self-heal
    clock["mono"] += 600.0
    clock["wall"] += 600.0
    assert mgr.evaluate_tick() is False
    assert events["wakes"] == 1
    assert events["shutdowns"] == 0

    # Even if ws-2 disconnects during wake shield, shutdown waits until shield expires
    mgr.unregister_ws("ws-2")
    for _ in range(15):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    assert events["shutdowns"] == 0

    # Active work blocks shutdown even after wake shield expires
    active_work["busy"] = True
    for _ in range(20):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    assert events["shutdowns"] == 0

    # Work finishes -> 14s grace elapses -> clean auto-exit!
    active_work["busy"] = False
    for _ in range(13):
        clock["mono"] += 1.0
        clock["wall"] += 1.0
        assert mgr.evaluate_tick() is False
    clock["mono"] += 1.0
    clock["wall"] += 1.0
    assert mgr.evaluate_tick() is True
    assert events["shutdowns"] == 1


def test_websocket_presence_endpoint_and_sleep_wake_client_self_heal(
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
            created_clients.append(self)

        async def open(self):
            return self

        async def close(self):
            pass

        async def check_expired(self) -> bool:
            return self.cred.musickey == "old_expired_key"

        async def refresh_credential(self) -> Credential | None:
            return new_cred

        async def ping(self) -> str:
            if self.cred.musickey == "old_expired_key":
                raise CredentialExpiredError("expired")
            return f"ok:{self.cred.musickey}"

    monkeypatch.setattr("qqmusic_smart_sorter.web.state.SafeQQMusicClient", _MockSafeClient)

    with TestClient(app) as client:
        with client.websocket_connect("/api/lifecycle/ws") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            status_during = client.get("/api/lifecycle/status").json()
            assert status_during["active_websockets"] == 1

            ws.send_json({"type": "wake"})
            ack = ws.receive_json()
            assert ack["type"] == "wake_ack"
            assert studio._client_stale is True
            assert studio._force_recheck_cred is True

        status_after = client.get("/api/lifecycle/status").json()
        assert status_after["active_websockets"] == 0

        for mod in ("/static/js/settings.js", "/static/js/lifecycle.js"):
            resp = client.get(mod)
            assert resp.status_code == 200
            assert resp.headers.get("cache-control") == "no-cache"

    res = asyncio.run(studio.run_cloud_read(lambda c: c.ping()))
    assert res == "ok:fresh_refreshed_key"
    assert store.cred is not None and store.cred.musickey == "fresh_refreshed_key"
    assert len(store.saved_history) == 1
    assert len(created_clients) == 2


# ---------------------------------------------------------------------------
# 6) Fast Launcher Port Probe & macOS `.app` Bundle Generator
# ---------------------------------------------------------------------------


def test_launcher_fast_probe_and_macos_bundle_builder(tmp_path: Path) -> None:
    cmd = build_app_window_command(r"C:\Chrome\chrome.exe", "http://127.0.0.1:8799", width=1360, height=880)
    assert "--app=http://127.0.0.1:8799" in cmd

    # Scanning 8 unused ports via fast bind() check completes in milliseconds
    assert find_running_studio_port(28799, span=8, runtime_file=tmp_path / "rt.json") is None
    free_port = find_free_port(28799, span=5)
    assert 28799 <= free_port < 28804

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
