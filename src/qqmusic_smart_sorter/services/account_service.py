"""One account service for every entry (CLI commands, whoami, login/logout, phase0 tool).

Rule: capture the account generation and the keyring credential BEFORE any slow (network)
credential check; after it returns, re-check both inside the shared short account mutex
(SQLite `BEGIN IMMEDIATE`, the same lock the web login/logout/refresh paths take) and only
then save a refreshed credential or activate the account. A stale result is never saved
and never re-activates an old account.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from qqmusic_api import Credential

from ..auth import KeyringCredentialStore
from ..domain import PlaylistSafetyError
from ..storage import SongCacheDB

logger = logging.getLogger(__name__)

LOGIN_CHANGED = "登录状态在校验期间发生变化（可能已切换或退出账号），请重新运行命令。"


class LoginChangedError(PlaylistSafetyError):
    def __init__(self) -> None:
        super().__init__(LOGIN_CHANGED)


def same_login(a: Credential | None, b: Credential | None) -> bool:
    if a is None or b is None:
        return a is b
    return (a.musicid, a.musickey) == (b.musicid, b.musickey)


@dataclass(frozen=True)
class AccountSnapshot:
    session: tuple[int, int]
    credential: Credential | None


def snapshot(db_path: Path, store: KeyringCredentialStore) -> AccountSnapshot:
    """Read generation and keyring together inside the account mutex."""
    with SongCacheDB(db_path) as db, db.read_atomic():
        try:
            cred = store.load()
        except PlaylistSafetyError:
            raise
        except Exception as exc:
            logger.warning("OS keyring read failed in account snapshot: %s", type(exc).__name__)
            cred = None
        return AccountSnapshot(db.session(), cred)


def commit_validated(
    db_path: Path,
    store: KeyringCredentialStore,
    before: AccountSnapshot,
    cred: Credential,
    *,
    activate: bool = True,
) -> tuple[int, int]:
    """Save a refreshed credential / activate the account only if nothing changed meanwhile."""
    with SongCacheDB(db_path) as db, db.atomic():
        current = store.load()
        if (
            db.session() != before.session
            or not same_login(current, before.credential)
            or current is None
            or current.musicid != cred.musicid
        ):
            raise LoginChangedError()
        if not same_login(current, cred):
            store.save(cred)  # refreshed credential of the very same account
        return db.activate(cred.musicid) if activate else db.session()


async def validate_and_commit(
    db_path: Path,
    store: KeyringCredentialStore,
    validate: Callable[[], Awaitable[Credential | None]],
    *,
    activate: bool = True,
) -> tuple[Credential | None, tuple[int, int] | None]:
    """Snapshot -> slow validation (must NOT save) -> guarded commit."""
    before = snapshot(db_path, store)
    cred = await validate()
    if cred is None:
        return None, None
    return cred, commit_validated(db_path, store, before, cred, activate=activate)


def save_new_login(
    db_path: Path,
    store: KeyringCredentialStore,
    cred: Credential,
    before: AccountSnapshot,
) -> tuple[int, int]:
    """Fresh QR login: keyring write, generation bump and activation in one mutex."""
    with SongCacheDB(db_path) as db, db.atomic():
        if db.session() != before.session or not same_login(store.load(), before.credential):
            raise LoginChangedError()
        store.save(cred)
        db.renew_session()
        return db.activate(cred.musicid)


def logout(db_path: Path, store: KeyringCredentialStore) -> bool:
    """Bump the generation and delete the credential in one mutex."""
    with SongCacheDB(db_path) as db, db.atomic():
        db.renew_session()
        return store.delete()
