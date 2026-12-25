"""No test may fall through to the developer's keyring or a live QQ Music client."""

import keyring
import pytest

from qqmusic_smart_sorter.qqmusic import SafeQQMusicClient


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected access to a live service during an offline test")

    monkeypatch.setattr(keyring, "get_password", lambda *_: None)
    monkeypatch.setattr(keyring, "get_keyring", lambda: None)
    monkeypatch.setattr(keyring, "set_password", forbidden)
    monkeypatch.setattr(keyring, "delete_password", forbidden)
    monkeypatch.setattr(SafeQQMusicClient, "open", forbidden)
    monkeypatch.setattr(SafeQQMusicClient, "reorder_songs_safe", forbidden)
