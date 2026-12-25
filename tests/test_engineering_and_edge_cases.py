"""Engineering guardrails, CI/release workflow contracts, and offline edge-case tests."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from qqmusic_api import Credential

from qqmusic_smart_sorter.auth.keyring_store import (
    _CHUNK_HEADER_PREFIX,
    KeyringCredentialStore,
    summarize_credential,
)
from qqmusic_smart_sorter.config import AIProviderMode, Settings, SortMode, endpoint_identity
from qqmusic_smart_sorter.domain import (
    VERSION_LABELS,
    clean_official_labels,
    detect_song_version,
    extract_lyric_snippet,
)
from qqmusic_smart_sorter.providers import create_provider, redact_secret_text
from qqmusic_smart_sorter.providers.native import NativeOnlyProvider
from qqmusic_smart_sorter.sorting import compute_fusion_similarity_matrix, sort_playlist
from qqmusic_smart_sorter.web import create_demo_web_app, create_web_app
from tests.fixtures_offline import (
    InMemoryKeyringBackend,
    load_script_module,
    make_synthetic_playlist,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. Privacy auditor & Git environment hardening
# ---------------------------------------------------------------------------


def test_audit_privacy_sanitizes_malformed_git_config_env() -> None:
    mod = load_script_module("audit_privacy.py", "audit_privacy_env_test")

    broken = {
        "PATH": "/usr/bin",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        # Deliberately missing GIT_CONFIG_VALUE_0
    }
    cleaned = mod._sanitized_git_env(broken)
    assert "GIT_CONFIG_COUNT" not in cleaned
    assert "GIT_CONFIG_KEY_0" not in cleaned
    assert cleaned["PATH"] == "/usr/bin"

    non_numeric = {"GIT_CONFIG_COUNT": "oops", "GIT_CONFIG_KEY_0": "a", "GIT_CONFIG_VALUE_0": "b"}
    assert "GIT_CONFIG_COUNT" not in mod._sanitized_git_env(non_numeric)

    valid = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.quotepath",
        "GIT_CONFIG_VALUE_0": "false",
    }
    preserved = mod._sanitized_git_env(valid)
    assert preserved == valid


def test_audit_privacy_detects_forbidden_files_and_secret_leaks(tmp_path: Path, monkeypatch) -> None:
    mod = load_script_module("audit_privacy.py", "audit_privacy_rules_test")

    (tmp_path / ".env").write_text("GEMINI_API_KEY=placeholder\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    fake_secret = "sk-" + "liveRealLookingSecretValue1234567890"
    fake_qq_email = "12345678" + "@qq.com"
    (tmp_path / "src" / "leak.py").write_text(
        f'TOKEN = "{fake_secret}"\nEMAIL = "{fake_qq_email}"\n',
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "ok_test.py").write_text(
        'DUMMY = "sk-test-placeholder-1234567890abcdef"\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(
        mod,
        "_git_candidate_files",
        lambda _root: [".env", "src/leak.py", "tests/ok_test.py"],
    )
    findings = mod.audit_repository(tmp_path)
    joined = "\n".join(findings)
    assert "[FORBIDDEN FILE] .env" in joined
    assert "src/leak.py:1" in joined
    assert "src/leak.py:2" in joined
    assert "tests/ok_test.py" not in joined


# ---------------------------------------------------------------------------
# 2. Engineering scripts, version sync, .env.example & CI workflow contracts
# ---------------------------------------------------------------------------


def test_version_consistency_and_env_example_coverage() -> None:
    check_mod = load_script_module("check_all.py", "check_all_test")
    ver = check_mod.check_version_consistency(REPO_ROOT)
    assert ver and "." in ver

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    # Every user-facing Settings alias (except internal key-endpoint binding) must be documented.
    internal_aliases = {"QMSS_OPENAI_KEY_ENDPOINT"}
    for field_info in Settings.model_fields.values():
        alias = field_info.alias
        if not alias or alias in internal_aliases:
            continue
        assert f"{alias}=" in env_example, f"Missing {alias} in .env.example"


def test_ci_and_release_workflows_enforce_locked_deps_and_pre_release_gates() -> None:
    ci_wf = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "uv lock --check" in ci_wf
    assert "uv sync --locked" in ci_wf
    assert "ruff check src tests scripts" in ci_wf
    assert "node --check" in ci_wf
    assert "pytest -q" in ci_wf
    assert "scripts/audit_privacy.py" in ci_wf
    assert "uv build --wheel" in ci_wf
    assert "floating-compat:" in ci_wf

    mac_wf = (REPO_ROOT / ".github" / "workflows" / "macos-ci.yml").read_text(encoding="utf-8")
    assert "uv lock --check" in mac_wf
    assert "uv sync --locked" in mac_wf
    assert "node --check" in mac_wf

    rel_wf = (REPO_ROOT / ".github" / "workflows" / "release-package.yml").read_text(encoding="utf-8")
    assert "verify-release-gate:" in rel_wf
    assert "needs: [verify-release-gate]" in rel_wf
    assert "needs: [verify-release-gate, build-windows, build-macos]" in rel_wf
    assert "uv lock --check" in rel_wf
    assert "uv sync --locked" in rel_wf
    assert "scripts/audit_privacy.py" in rel_wf
    assert "sha256sum -c *.sha256" in rel_wf
    assert "QQMusicSmartSorter-${TAG_NAME}-Windows-*.zip" in rel_wf
    assert "QQMusicSmartSorter-${TAG_NAME}-macOS-*.dmg" in rel_wf


# ---------------------------------------------------------------------------
# 3. Degenerate & boundary sorting invariants (all 7 modes x loop toggle)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [0, 1, 2, 3])
@pytest.mark.parametrize("mode", list(SortMode))
@pytest.mark.parametrize("loop_closure", [False, True])
def test_sort_playlist_handles_tiny_and_degenerate_inputs_safely(
    count: int, mode: SortMode, loop_closure: bool
) -> None:
    _, natives, profiles = make_synthetic_playlist(count, identical=True, zero_embeddings=True)
    sim = compute_fusion_similarity_matrix(natives, profiles)
    assert sim.shape == (count, count)
    assert np.all(np.isfinite(sim))

    res = sort_playlist(
        natives,
        profiles,
        mode=mode,
        precomputed_sim=sim,
        loop_closure=loop_closure,
        shuffle_seed=42,
        new_top_count=1 if (mode == SortMode.INCREMENTAL_INSERT and count > 0) else 0,
    )
    assert sorted(res.ordered_indices) == list(range(count))
    assert math.isfinite(res.score_before)
    assert math.isfinite(res.score_after)


# ---------------------------------------------------------------------------
# 4. Pure domain rules edge cases (8 version classes, EP protection, labels, LRC)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "subtitle", "album", "singers", "expected_code"),
    [
        ("TiK ToK", "", "TiK-Tok - Remixes", ["Ke$ha"], "original"),
        ("普通原唱", "", "专辑名含不插电与伴奏", ["歌手甲"], "original"),
        ("夜曲 (Remix)", "", "单曲", ["歌手甲"], "remix"),
        ("夜曲", "伴奏", "单曲", ["歌手甲"], "instrumental"),
        ("夜曲 (不插电)", "", "单曲", ["歌手甲"], "acoustic"),
        ("夜曲 (翻唱)", "", "单曲", ["翻唱者"], "cover"),
        ("夜曲", "", "2024世界巡回演唱会", ["周杰伦"], "live_original"),
        ("夜曲 (Live)", "原唱: 周杰伦", "天赐的声音 第3期", ["林俊杰"], "live_cover"),
        ("夜曲 (Live)", "原唱: 周杰伦", "天赐的声音 第3期", ["周杰伦", "林俊杰"], "live_collab"),
    ],
)
def test_detect_song_version_covers_all_classes_and_ep_guardrail(
    title: str,
    subtitle: str,
    album: str,
    singers: list[str],
    expected_code: str,
) -> None:
    code, label = detect_song_version(
        title,
        subtitle=subtitle,
        album=album,
        singers=singers,
        is_original=0,  # Must never trust unreliable ov==0
    )
    assert code == expected_code
    assert label == VERSION_LABELS[expected_code]


def test_clean_official_labels_and_extract_lyric_snippet_boundaries() -> None:
    raw = ["12345", "10万人在听", "热歌榜No.1", "治愈", "治愈", "民谣", "  ", "超级长超级长超级长超过十六个字标签"]
    assert clean_official_labels(raw) == ["治愈", "民谣"]

    raw_lrc = (
        "[00:00.00]作词：测试\n"
        "[00:01.00]作曲：测试\n"
        "[00:10.00]风吹过夏夜的街角\n"
        "[00:15.00]灯光落在安静的石板路\n"
        "[00:20.00]" + "很长的一句歌词" * 30 + "\n"
    )
    snippet = extract_lyric_snippet(raw_lrc, max_chars=140)
    assert "作词" not in snippet
    assert "风吹过夏夜的街角" in snippet
    assert len(snippet) <= 140
    assert extract_lyric_snippet("") == ""


# ---------------------------------------------------------------------------
# 5. Keyring chunked storage & credential summary edge cases
# ---------------------------------------------------------------------------


def test_keyring_store_handles_corrupted_header_missing_chunk_and_delete() -> None:
    backend = InMemoryKeyringBackend()
    store = KeyringCredentialStore(backend=backend)

    # Multi-chunk roundtrip & clean delete
    big_cred = Credential(
        musicid=123456,
        musickey="Q_H_L_" + ("x" * 1600),
        encrypt_uin="oK4A7e6z8899",
        login_type=1,
    )
    store.save(big_cred)
    assert len(backend.data) >= 3  # header + >=2 chunks
    loaded = store.load()
    assert loaded is not None and loaded.musicid == 123456

    # Missing middle chunk raises controlled RuntimeError
    backend.data.pop((store.service_name, f"{store.account_name}#chunk1"))
    with pytest.raises(RuntimeError, match="Incomplete credential chunks"):
        store.load()

    # Delete removes header & remaining chunks cleanly
    assert store.delete() is True
    assert backend.data == {}
    assert store.delete() is False

    # Corrupted header JSON raises JSONDecodeError rather than silently returning bad data
    backend.data[(store.service_name, store.account_name)] = _CHUNK_HEADER_PREFIX + "{bad"
    with pytest.raises(json.JSONDecodeError):
        store.load()

    summary = summarize_credential(big_cred)
    assert summary.musicid == 123456
    assert summary.encrypt_uin_masked == "oK4A...8899"
    assert "WeChat" in summary.login_type_label


# ---------------------------------------------------------------------------
# 6. Config, endpoint identity, provider factory & redaction edge cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/v1",
        "https://user:pass@example.com/v1",
        "https://example.com/v1?api_key=123",
        "https://example.com/v1#frag",
        "https://example.com/v1 bad",
    ],
)
def test_endpoint_identity_rejects_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        endpoint_identity(bad_url)


def test_endpoint_identity_normalization_and_settings_validation() -> None:
    assert endpoint_identity("https://api.example.com/v1/") == "https://api.example.com:443/v1"
    assert endpoint_identity("http://127.0.0.1:11434/v1/") == "http://127.0.0.1:11434/v1"
    assert endpoint_identity(None) == ""

    # Mismatched key endpoint clears openai_api_key; delay_max clamped to delay_min
    cfg = Settings(
        _env_file=None,
        QMSS_AI_PROVIDER=AIProviderMode.OPENAI_COMPATIBLE,
        QMSS_OPENAI_BASE_URL="https://new.example.com/v1",
        QMSS_OPENAI_KEY_ENDPOINT="https://old.example.com:443/v1",
        QMSS_OPENAI_API_KEY="sk-test-should-be-cleared-1234567890",
        QMSS_REQUEST_DELAY_MIN=1.2,
        QMSS_REQUEST_DELAY_MAX=0.3,
    )
    assert cfg.openai_api_key is None
    assert cfg.request_delay_max == 1.2


def test_provider_factory_and_secret_redaction_boundaries() -> None:
    native_cfg = Settings(_env_file=None, QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY)
    assert isinstance(create_provider(native_cfg), NativeOnlyProvider)

    missing_gemini = Settings(
        _env_file=None,
        QMSS_AI_PROVIDER=AIProviderMode.GEMINI_AI_STUDIO,
        GEMINI_API_KEY=None,
    )
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        create_provider(missing_gemini)

    missing_openai = Settings(
        _env_file=None,
        QMSS_AI_PROVIDER=AIProviderMode.OPENAI_COMPATIBLE,
        QMSS_OPENAI_BASE_URL=None,
        QMSS_OPENAI_MODEL=None,
    )
    with pytest.raises(ValueError):
        create_provider(missing_openai)

    assert redact_secret_text("") == ""
    assert "sk-test-hidden" not in redact_secret_text(
        "Bearer sk-test-hidden-123456789012345",
        extra_secrets=["sk-test-hidden-123456789012345"],
    )


# ---------------------------------------------------------------------------
# 7. Web security & offline demo endpoint contracts
# ---------------------------------------------------------------------------


def test_web_unauthenticated_guards_and_demo_compare_isolation(tmp_path: Path) -> None:
    cfg = Settings(
        _env_file=None,
        QMSS_AI_PROVIDER=AIProviderMode.NATIVE_ONLY,
        QMSS_DATA_DIR=tmp_path / "data",
        QMSS_SNAPSHOT_DIR=tmp_path / "snapshots",
    )
    app = create_web_app(cfg, env_path=tmp_path / ".env")
    with TestClient(app) as client:
        assert client.get("/api/playlists").status_code == 401
        assert client.post("/api/playlists/10/load", json={}).status_code == 401
        assert client.post("/api/playlists/10/apply", json={}).status_code in (401, 422)

    demo_app = create_demo_web_app()
    with TestClient(demo_app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["demo_mode"] is True

        load = client.post("/api/playlists/9001/load", json={})
        assert load.status_code == 200
        assert load.json()["count"] == 12

        cmp_resp = client.post("/api/playlists/9001/compare", json={})
        assert cmp_resp.status_code == 200
        assert len(cmp_resp.json()["comparisons"]) == 6
