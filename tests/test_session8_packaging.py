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
