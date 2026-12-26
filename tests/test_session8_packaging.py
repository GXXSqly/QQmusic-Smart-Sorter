"""Session 8 tests: missing embedding backfill, frozen cross-platform runtime paths,
desktop zero-key first-run default, and Windows/macOS PyInstaller build command generation.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qqmusic_smart_sorter.cli import app as cli_app
from qqmusic_smart_sorter.config import Settings
from qqmusic_smart_sorter.desktop_entry import _apply_zero_key_first_run_default, parse_desktop_args
from qqmusic_smart_sorter.providers.base import FeatureProvider, SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.runtime_paths import get_runtime_base_dir
from qqmusic_smart_sorter.services import refresh_missing_embeddings
from qqmusic_smart_sorter.storage import SongCacheDB


class _EmbeddingOnlyFakeProvider(FeatureProvider):
    """Fake AI provider that fails loudly if `analyze_songs` is called, proving backfill is embedding-only."""

    name = "gemini_ai_studio"

    @property
    def cache_key(self) -> str:
        return "gemini_ai_studio:gemini-4-neon+gemini-embedding-2@768"

    @property
    def embedding_model_name(self) -> str:
        return "gemini-embedding-2"

    async def analyze_songs(self, songs):
        raise AssertionError("refresh_missing_embeddings must NOT re-run LLM analyze_songs!")

    async def embed_texts(self, texts):
        return [[float(idx + 1), 0.25, 0.5, 0.75] for idx, _ in enumerate(texts)]


@pytest.mark.asyncio
async def test_refresh_missing_embeddings_backfills_only_empty_vectors_without_llm_calls(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "songs_profile.db"
    provider = _EmbeddingOnlyFakeProvider()
    pk = provider.cache_key

    with SongCacheDB(db_path) as db:
        natives = [
            SongNativeFeatures(song_id=101, song_mid="m101", title="已有向量", singers=["歌手A"]),
            SongNativeFeatures(song_id=102, song_mid="m102", title="缺向量1", singers=["歌手B"]),
            SongNativeFeatures(song_id=103, song_mid="m103", title="缺向量2", singers=["歌手C"]),
        ]
        db.upsert_native(natives)
        db.upsert_profiles(
            [
                SongMusicProfile(
                    song_id=101,
                    primary_genre="华语流行",
                    sub_genre="抒情",
                    vibe_summary="已有向量曲目",
                    embedding=[0.9, 0.8, 0.7, 0.6],
                    embedding_model="gemini-embedding-2",
                ),
                SongMusicProfile(
                    song_id=102,
                    primary_genre="华语流行",
                    sub_genre="古风抒情",
                    vibe_summary="缺失向量曲目1",
                    embedding=[],
                    embedding_model="",
                ),
                SongMusicProfile(
                    song_id=103,
                    primary_genre="民谣",
                    sub_genre="治愈民谣",
                    vibe_summary="缺失向量曲目2",
                    embedding=[],
                    embedding_model="",
                ),
            ],
            pk,
        )

        assert db.count_profiles_missing_embedding(pk) == 2

        progress_events: list[tuple[int, int, str]] = []
        outcome = await refresh_missing_embeddings(
            Settings(QMSS_DATA_DIR=tmp_path / "data", QMSS_SNAPSHOT_DIR=tmp_path / "snaps"),
            db,
            provider=provider,
            batch_size=1,
            on_progress=lambda c, t, m: progress_events.append((c, t, m)),
        )

        assert outcome.ok is True
        assert outcome.updated_count == 2
        assert outcome.updated_song_ids == {102, 103}
        assert outcome.remaining_missing == 0
        assert outcome.embedding_dim == 4
        assert outcome.embedding_model == "gemini-embedding-2"
        assert db.count_profiles_missing_embedding(pk) == 0
        assert progress_events

        profs = db.get_profile_map([101, 102, 103], pk)
        # Existing song's vector stayed untouched
        assert profs[101].embedding == [0.9, 0.8, 0.7, 0.6]
        # Missing songs now have persisted vectors and embedding_model
        assert len(profs[102].embedding) == 4
        assert len(profs[103].embedding) == 4
        assert profs[102].embedding_model == "gemini-embedding-2"
        assert profs[103].embedding_model == "gemini-embedding-2"

        # Running a second time is a no-op
        second = await refresh_missing_embeddings(
            Settings(QMSS_DATA_DIR=tmp_path / "data", QMSS_SNAPSHOT_DIR=tmp_path / "snaps"),
            db,
            provider=provider,
        )
        assert second.ok is True
        assert second.updated_count == 0


def test_runtime_paths_source_vs_frozen_windows_and_macos(tmp_path: Path) -> None:
    # 1) Source mode without QMSS_HOME keeps CWD
    assert get_runtime_base_dir(frozen=False, env={}) == Path.cwd()

    # 2) Explicit QMSS_HOME override always wins
    custom_home = tmp_path / "custom_qmss_home"
    assert get_runtime_base_dir(frozen=True, platform_name="darwin", env={"QMSS_HOME": str(custom_home)}) == custom_home.resolve()

    # 3) Frozen macOS always uses ~/Library/Application Support/QQmusic-Smart-Sorter
    fake_home = tmp_path / "mac_home"
    mac_base = get_runtime_base_dir(
        frozen=True,
        platform_name="darwin",
        env={},
        home_dir=fake_home,
    )
    assert mac_base == fake_home / "Library" / "Application Support" / "QQmusic-Smart-Sorter"

    # 4) Frozen Windows in a writable portable folder keeps data next to `.exe`
    portable_dir = tmp_path / "PortableApp"
    portable_dir.mkdir()
    win_portable = get_runtime_base_dir(
        frozen=True,
        platform_name="win32",
        exe_path=portable_dir / "QQ音乐智能理歌台.exe",
        env={
            "PROGRAMFILES": str(tmp_path / "Program Files"),
            "LOCALAPPDATA": str(tmp_path / "LocalAppData"),
        },
        home_dir=tmp_path,
    )
    assert win_portable == portable_dir.resolve()

    # 5) Frozen Windows inside Program Files falls back to %LOCALAPPDATA%\QQmusic-Smart-Sorter
    pf_dir = tmp_path / "Program Files" / "QQMusicSmartSorter"
    pf_dir.mkdir(parents=True)
    local_appdata = tmp_path / "LocalAppData"
    win_protected = get_runtime_base_dir(
        frozen=True,
        platform_name="win32",
        exe_path=pf_dir / "QQ音乐智能理歌台.exe",
        env={
            "PROGRAMFILES": str(tmp_path / "Program Files"),
            "LOCALAPPDATA": str(local_appdata),
        },
        home_dir=tmp_path,
    )
    assert win_protected == local_appdata / "QQmusic-Smart-Sorter"


def test_desktop_entry_parse_args_and_zero_key_default(tmp_path: Path, monkeypatch) -> None:
    args = parse_desktop_args(["--demo", "--no-open", "--port", "8810", "--grace", "20"])
    assert args.demo is True
    assert args.no_open is True
    assert args.port == 8810
    assert args.grace == 20.0

    # Frozen + missing .env + no API keys -> defaults to native_only
    for key in (
        "QMSS_AI_PROVIDER",
        "GEMINI_API_KEY",
        "GOOGLE_CLOUD_PROJECT",
        "QMSS_OPENAI_BASE_URL",
        "QMSS_OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("qqmusic_smart_sorter.desktop_entry.is_frozen", lambda: True)
    monkeypatch.setattr(
        "qqmusic_smart_sorter.desktop_entry.get_env_file_path",
        lambda: tmp_path / ".env",
    )
    import os

    try:
        _apply_zero_key_first_run_default()
        assert os.environ.get("QMSS_AI_PROVIDER") == "native_only"

        # If .env already exists, do NOT override
        os.environ.pop("QMSS_AI_PROVIDER", None)
        (tmp_path / ".env").write_text("GEMINI_API_KEY=dummy\n", encoding="utf-8")
        _apply_zero_key_first_run_default()
        assert os.environ.get("QMSS_AI_PROVIDER") is None
    finally:
        os.environ.pop("QMSS_AI_PROVIDER", None)


def test_build_pyinstaller_command_windows_and_macos(tmp_path: Path) -> None:
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "build_release_bundle.py"
    spec = importlib.util.spec_from_file_location("build_release_bundle", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    project_root = Path(__file__).resolve().parent.parent
    win_cmd = mod.build_pyinstaller_command(
        project_root,
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "work",
        spec_dir=tmp_path / "spec",
        platform_name="win32",
    )
    assert "--onedir" in win_cmd
    assert "--windowed" in win_cmd
    assert "keyring.backends.Windows" in win_cmd
    assert "keyring" in win_cmd
    assert any("demo_ost_real_data.json" in part for part in win_cmd)
    assert any("web" in part and "static" in part for part in win_cmd)

    mac_cmd = mod.build_pyinstaller_command(
        project_root,
        dist_dir=tmp_path / "dist",
        work_dir=tmp_path / "work",
        spec_dir=tmp_path / "spec",
        platform_name="darwin",
    )
    assert "--osx-bundle-identifier" in mac_cmd
    assert "keyring.backends.macOS" in mac_cmd


def test_cli_cache_help_exposes_backfill_embeddings_flag() -> None:
    ansi_re = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "140"})
    res = runner.invoke(cli_app, ["cache", "--help"])
    assert res.exit_code == 0
    clean_output = ansi_re.sub("", res.output)
    assert "--backfill-embeddings" in clean_output


def test_r01_health_probe_is_side_effect_free_and_isolates_demo_probe(
    tmp_path: Path, monkeypatch
) -> None:
    """R01: `/api/health` never touches OS keyring or SQLite, so `--demo` port probing never
    triggers keyring/DB reads on an already-running production instance.
    """
    from fastapi.testclient import TestClient

    from qqmusic_smart_sorter.web import create_web_app

    cfg = Settings(
        QMSS_AI_PROVIDER="native_only",
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snaps",
    )
    app = create_web_app(cfg, env_path=tmp_path / ".env")
    keyring_calls = 0

    def _boom_keyring(*_args, **_kwargs):
        nonlocal keyring_calls
        keyring_calls += 1
        raise AssertionError("`/api/health` must NEVER touch OS keyring!")

    monkeypatch.setattr(app.state.studio, "load_keyring_credential", _boom_keyring)
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["app"] == "qqmusic-smart-sorter"
        assert body["demo_mode"] is False
    assert keyring_calls == 0


def test_r03_upstream_error_sanitization_never_leaks_secret_to_browser_or_progress(
    tmp_path: Path, monkeypatch
) -> None:
    """R03: Upstream HTTP/SDK errors echoing API keys are redacted from HTTP responses and progress."""
    from fastapi.testclient import TestClient

    from qqmusic_smart_sorter.providers import format_safe_upstream_error, redact_secret_text
    from qqmusic_smart_sorter.web import create_web_app

    secret = "sk-" + "dummy-proxy-token-99887766"
    fake_google_key = "AIza" + "SyDummySecretValue1234567890"
    raw = f"Unauthorized: Authorization: Bearer {secret} invalid api_key={fake_google_key}"
    redacted = redact_secret_text(raw, extra_secrets=[secret])
    assert secret not in redacted
    assert fake_google_key not in redacted

    class _FakeAuthErr(Exception):
        status_code = 401

    err = _FakeAuthErr(raw)
    safe = format_safe_upstream_error(err, action="增量补全语义向量失败", extra_secrets=[secret])
    assert "HTTP 401" in safe
    assert secret not in safe
    assert "AIzaSy" not in safe

    cfg = Settings(
        QMSS_AI_PROVIDER="openai_compatible",
        QMSS_OPENAI_BASE_URL="https://example.invalid/v1",
        QMSS_OPENAI_API_KEY=secret,
        QMSS_OPENAI_MODEL="gpt-test",
        QMSS_OPENAI_EMBEDDING_MODEL="emb-test",
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snaps",
    )
    app = create_web_app(cfg, env_path=tmp_path / ".env")

    async def _boom(*_a, **_kw):
        raise _FakeAuthErr(raw)

    monkeypatch.setattr("qqmusic_smart_sorter.web.routes.cache.refresh_missing_embeddings", _boom)
    with TestClient(app) as client:
        resp = client.post("/api/cache/refresh_embeddings", json={
            "task_version": client.get("/api/cache/songs").json()["task_version"], "confirm_all": True
        })
        assert resp.status_code == 500
        assert secret not in resp.text
        assert "HTTP 401" in resp.text
        prog = client.get("/api/cache/refresh_versions/progress").json()
        assert secret not in prog["message"]
        assert "HTTP 401" in prog["message"]


def test_r04_windows_packaging_preserves_existing_user_runtime_data(tmp_path: Path) -> None:
    """R04: `_package_windows` stages in a clean temp folder and refuses to rmtree a portable folder
    that already contains user `.env`, `data/`, or `snapshots/`.
    """
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "build_release_bundle.py"
    spec = importlib.util.spec_from_file_location("build_release_bundle_r04", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    dist_dir = tmp_path / "dist"
    raw_dir = dist_dir / mod.APP_INTERNAL_NAME
    raw_dir.mkdir(parents=True)
    (raw_dir / f"{mod.APP_INTERNAL_NAME}.exe").write_bytes(b"fake-exe")

    existing_portable = dist_dir / mod.APP_DISPLAY_NAME_WIN
    (existing_portable / "data").mkdir(parents=True)
    sentinel_db = existing_portable / "data" / "songs_profile.db"
    sentinel_db.write_text("precious-user-cache", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Refusing to overwrite existing portable directory"):
        mod._package_windows(tmp_path, dist_dir, "0.1.0", run_smoke=False)

    # User data survived intact AND clean zip was still written without leaking user data!
    assert sentinel_db.read_text(encoding="utf-8") == "precious-user-cache"
    zips = list(dist_dir.glob("*.zip"))
    assert len(zips) == 1
    import zipfile

    with zipfile.ZipFile(zips[0]) as zf:
        names = zf.namelist()
        assert not any("songs_profile.db" in n for n in names)


@pytest.mark.asyncio
async def test_r05_r07_backfill_skips_deleted_or_updated_rows_and_reports_partial_failure(
    tmp_path: Path,
) -> None:
    """R05 & R07: Conditional UPDATE never resurrects deleted rows or clobbers concurrently updated
    profiles, and partial/empty vector returns set `ok=False` so CLI exits non-zero.
    """
    db_path = tmp_path / "songs_profile.db"
    pk = _EmbeddingOnlyFakeProvider().cache_key

    with SongCacheDB(db_path) as db:
        db.upsert_native(
            [
                SongNativeFeatures(song_id=201, song_mid="m201", title="会被删", singers=["A"]),
                SongNativeFeatures(song_id=202, song_mid="m202", title="会被改", singers=["B"]),
                SongNativeFeatures(song_id=203, song_mid="m203", title="正常补", singers=["C"]),
                SongNativeFeatures(song_id=204, song_mid="m204", title="空向量", singers=["D"]),
            ]
        )
        db.upsert_profiles(
            [
                SongMusicProfile(song_id=201, primary_genre="流行", sub_genre="抒情", vibe_summary="旧1"),
                SongMusicProfile(song_id=202, primary_genre="流行", sub_genre="抒情", vibe_summary="旧2"),
                SongMusicProfile(song_id=203, primary_genre="流行", sub_genre="抒情", vibe_summary="旧3"),
                SongMusicProfile(song_id=204, primary_genre="流行", sub_genre="抒情", vibe_summary="旧4"),
            ],
            pk,
        )

        class _ConcurrentMutatingProvider(_EmbeddingOnlyFakeProvider):
            async def embed_texts(self, texts):
                # Simulate concurrent delete of 201 and profile update of 202 while API call is in flight
                db.delete_song_cache(201)
                db._conn.execute(
                    "UPDATE songs_profile SET payload_json = ?, updated_at = ? WHERE song_id = 202",
                    (
                        SongMusicProfile(
                            song_id=202,
                            primary_genre="爵士",
                            sub_genre="新画像",
                            vibe_summary="并发更新后的新画像",
                            embedding=[9.0, 9.0, 9.0, 9.0],
                            embedding_model="gemini-embedding-2",
                        ).model_dump_json(),
                        "2099-01-01T00:00:00+00:00",
                    ),
                )
                db._conn.commit()
                # Return vectors for 201, 202, 203, and EMPTY vector for 204
                return [[1.0, 1.0, 1.0, 1.0], [2.0, 2.0, 2.0, 2.0], [3.0, 3.0, 3.0, 3.0], []]

        outcome = await refresh_missing_embeddings(
            Settings(QMSS_DATA_DIR=tmp_path / "data", QMSS_SNAPSHOT_DIR=tmp_path / "snaps"),
            db,
            provider=_ConcurrentMutatingProvider(),
            batch_size=12,
        )

        # 201 must NOT be resurrected; 202 must keep its newer profile; 203 updated; 204 still missing -> ok=False
        profs = db.get_profile_map([201, 202, 203, 204], pk)
        assert 201 not in profs
        assert profs[202].vibe_summary == "并发更新后的新画像"
        assert profs[202].embedding == [9.0, 9.0, 9.0, 9.0]
        assert profs[203].embedding == [3.0, 3.0, 3.0, 3.0]
        assert profs[204].embedding == []
        assert outcome.updated_song_ids == {203}
        assert outcome.remaining_missing == 1
        assert outcome.ok is False


def test_r08_ambient_google_cloud_project_still_falls_back_to_native_only(
    tmp_path: Path, monkeypatch
) -> None:
    """R08: Unrelated `GOOGLE_CLOUD_PROJECT` without `QMSS_AI_PROVIDER` or `GEMINI_API_KEY` must
    still activate zero-key `native_only` on first frozen launch.
    """
    import os

    for key in ("QMSS_AI_PROVIDER", "GEMINI_API_KEY", "QMSS_OPENAI_BASE_URL", "QMSS_OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "unrelated-gcp-project")
    monkeypatch.setattr("qqmusic_smart_sorter.desktop_entry.is_frozen", lambda: True)
    monkeypatch.setattr("qqmusic_smart_sorter.desktop_entry.get_env_file_path", lambda: tmp_path / ".env")
    try:
        _apply_zero_key_first_run_default()
        assert os.environ.get("QMSS_AI_PROVIDER") == "native_only"
    finally:
        os.environ.pop("QMSS_AI_PROVIDER", None)


def test_r02_r06_release_workflow_guards_push_tags_and_sha256_verification() -> None:
    """R02 & R06: Official release branch requires `github.event_name == 'push'` and reused runs
    verify workflow identity, conclusion, named artifacts, and sha256 checksums.
    """
    wf = (
        Path(__file__).resolve().parent.parent / ".github" / "workflows" / "release-package.yml"
    ).read_text(encoding="utf-8")
    assert "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')" in wf
    assert "workflowName" in wf and "conclusion" in wf
    assert "-n release-windows-x64" in wf and "-n release-macos-arm64" in wf
    assert "sha256sum -c *.sha256" in wf
