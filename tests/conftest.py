"""No test may fall through to the developer's keyring or a live QQ Music client."""

import keyring
import pytest

from qqmusic_smart_sorter.qqmusic import SafeQQMusicClient


@pytest.fixture(autouse=True)
def offline_only(monkeypatch, tmp_path):
    # A TestClient saving settings must never touch the developer's .env.
    monkeypatch.setattr("qqmusic_smart_sorter.web.state.get_env_file_path", lambda: tmp_path / ".env")
    monkeypatch.setattr("qqmusic_smart_sorter.config.get_env_file_path", lambda: tmp_path / ".env")

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected access to a live service during an offline test")

    monkeypatch.setattr(keyring, "get_password", lambda *_: None)
    monkeypatch.setattr(keyring, "get_keyring", lambda: None)
    monkeypatch.setattr(keyring, "set_password", forbidden)
    monkeypatch.setattr(keyring, "delete_password", forbidden)
    monkeypatch.setattr(SafeQQMusicClient, "open", forbidden)
    monkeypatch.setattr(SafeQQMusicClient, "reorder_songs_safe", forbidden)
