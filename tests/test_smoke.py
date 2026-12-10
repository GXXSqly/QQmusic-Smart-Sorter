"""Unit tests for configuration, keyring persistence, and playlist write safety guardrails."""

from __future__ import annotations

import pytest
from qqmusic_api import Credential

from qqmusic_smart_sorter.auth.keyring_store import KeyringCredentialStore, summarize_credential
from qqmusic_smart_sorter.config import AIProviderMode, Settings
from qqmusic_smart_sorter.phase0 import build_distinct_reorder
from qqmusic_smart_sorter.qqmusic.client import (
    FAVORITES_DIRID,
    PHASE0_TEST_PLAYLIST_PREFIX,
    PlaylistSafetyError,
    validate_reorder_permutation,
    validate_test_playlist_deletion,
)


class _InMemoryKeyring:
    """Fake keyring backend for isolated unit tests (never touches real OS vault)."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str) -> str | None:
        return self.data.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        self.data[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        key = (service_name, username)
        if key not in self.data:
            raise KeyError(key)
        del self.data[key]


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.ai_provider == AIProviderMode.GEMINI_AI_STUDIO
    assert settings.gemini_model == "gemini-4-neon"
    assert settings.gemini_embedding_model == "gemini-embedding-2"
    assert settings.request_delay_min <= settings.request_delay_max


def test_keyring_store_roundtrip_small_and_chunked() -> None:
    backend = _InMemoryKeyring()
    store = KeyringCredentialStore(backend=backend)

    # 1) Normal compact credential
    small_cred = Credential.model_validate(
        {
            "musicid": 12345678,
            "str_musicid": "12345678",
            "musickey": "Q_H_L_test_musickey_token",
            "encryptUin": "oK6kowoz7e6s",
            "loginType": 2,
        }
    )
    store.save(small_cred)
    loaded = store.load()
    assert loaded is not None
    assert loaded.musicid == 12345678
    assert loaded.musickey == "Q_H_L_test_musickey_token"

    summary = summarize_credential(loaded)
    assert summary.login_type_label == "QQ"
    assert summary.is_valid is True
    assert "test_musickey" not in str(summary)

    # 2) Oversized credential (> 900 chars -> triggers transparent chunking for Windows vault limit)
    huge_cred = Credential.model_validate(
        {
            "musicid": 87654321,
            "str_musicid": "87654321",
            "musickey": "W_X_" + ("A" * 1200),
            "access_token": "B" * 1000,
            "refresh_token": "C" * 1000,
            "loginType": 1,
        }
    )
    store.save(huge_cred)
    assert len(backend.data) > 2  # header + multiple chunks
    loaded_huge = store.load()
    assert loaded_huge is not None
    assert loaded_huge.musicid == 87654321
    assert loaded_huge.musickey == huge_cred.musickey
    assert loaded_huge.refresh_token == huge_cred.refresh_token

    # 3) Delete clears header AND every chunk cleanly
    assert store.delete() is True
    assert backend.data == {}
    assert store.load() is None


def test_keyring_store_refuses_invalid_credential() -> None:
    store = KeyringCredentialStore(backend=_InMemoryKeyring())
    with pytest.raises(ValueError):
        store.save(Credential())


def test_reorder_guardrail_enforces_exact_permutation() -> None:
    current = [(101, 0), (102, 0), (103, 0), (104, 0)]
    # Exact permutation passes
    validate_reorder_permutation(current, [(104, 0), (102, 0), (101, 0), (103, 0)])

    # Missing track fails (prevents SeqSonglist scrambling)
    with pytest.raises(PlaylistSafetyError):
        validate_reorder_permutation(current, [(101, 0), (102, 0), (103, 0)])

    # Foreign track fails (prevents code=80095)
    with pytest.raises(PlaylistSafetyError):
        validate_reorder_permutation(current, [(101, 0), (102, 0), (103, 0), (999, 0)])

    # Duplicate substitution fails
    with pytest.raises(PlaylistSafetyError):
        validate_reorder_permutation(current, [(101, 0), (101, 0), (103, 0), (104, 0)])


def test_delete_guardrail_protects_real_playlists() -> None:
    # Valid temporary test playlist passes
    validate_test_playlist_deletion(
        dirid=12,
        playlist_name=f"{PHASE0_TEST_PLAYLIST_PREFIX} 20261209-213000",
    )

    # '我喜欢' (dirid=201) is strictly forbidden
    with pytest.raises(PlaylistSafetyError):
        validate_test_playlist_deletion(
            dirid=FAVORITES_DIRID,
            playlist_name=f"{PHASE0_TEST_PLAYLIST_PREFIX} fake",
        )

    # Real user playlist without prefix is strictly forbidden
    with pytest.raises(PlaylistSafetyError):
        validate_test_playlist_deletion(dirid=5, playlist_name="我的通勤歌单")

    # Non-positive dirid is forbidden
    with pytest.raises(PlaylistSafetyError):
        validate_test_playlist_deletion(dirid=0, playlist_name=f"{PHASE0_TEST_PLAYLIST_PREFIX} x")


def test_build_distinct_reorder_moves_every_position() -> None:
    for n in (5, 6, 7, 8, 9, 10):
        items = list(range(n))
        reordered = build_distinct_reorder(items)  # type: ignore[arg-type]
        assert sorted(reordered) == items
        assert all(reordered[i] != items[i] for i in range(n))
