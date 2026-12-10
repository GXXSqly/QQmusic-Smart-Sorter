"""Runtime state container for the localhost FastAPI Studio backend."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from fastapi import HTTPException
from qqmusic_api import Credential

from ..auth import KeyringCredentialStore, summarize_credential
from ..config import Settings
from ..qqmusic import SafeQQMusicClient
from ..services import LoadedPlaylistContext, WebQRAuthManager
from ..storage import PlaylistCatalogItem, SongCacheDB

_T = TypeVar("_T")


@dataclass
class LoadProgressState:
    """Live status for polling while an uncached playlist is being enriched."""

    stage: str = "idle"
    message: str = ""
    current: int = 0
    total: int = 0


@dataclass
class VersionBackfillProgressState:
    """Live status for polling while legacy cached profiles are being version-backfilled."""

    running: bool = False
    stage: str = "idle"
    current: int = 0
    total: int = 0
    message: str = ""

    @property
    def percent(self) -> int:
        if self.total <= 0:
            return 100 if self.stage == "done" else 0
        return max(0, min(100, int(round((self.current / self.total) * 100))))


class StudioState:
    """Shared per-app runtime state holding persistent QQ Music client, caches, and QR auth manager."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.ensure_local_dirs()
        self.db_path: Path = self.settings.data_dir / "songs_profile.db"
        self.loaded: dict[int, LoadedPlaylistContext] = {}
        self.progress: dict[int, LoadProgressState] = {}
        self.version_backfill_progress = VersionBackfillProgressState()
        self.version_backfill_lock = asyncio.Lock()
        self.io_lock = asyncio.Lock()
        self._keyring_cred: Credential | None = None
        self._keyring_loaded_at: float = 0.0
        self._cred_checked_at: float = 0.0
        self._last_musicid: int | None = None
        self._client: SafeQQMusicClient | None = None
        self.catalog_by_dirid: dict[int, PlaylistCatalogItem] = {}
        self.qr_auth = WebQRAuthManager(
            store_factory=self.make_store,
            device_path=self.settings.device_cache_path,
        )

    def make_store(self) -> KeyringCredentialStore:
        return KeyringCredentialStore(
            service_name=self.settings.keyring_service_name,
            account_name=self.settings.keyring_account_name,
        )

    def load_keyring_credential(
        self,
        *,
        force_reload: bool = False,
    ) -> tuple[Credential | None, str]:
        """Read credential from OS keyring with a 60s in-memory TTL for valid logins."""
        store = self.make_store()
        backend = store.backend_description()
        now = time.monotonic()
        if (
            not force_reload
            and self._keyring_cred is not None
            and (now - self._keyring_loaded_at) < 60.0
        ):
            return self._keyring_cred, backend

        cred = store.load()
        if cred is not None and cred.is_valid():
            self._keyring_cred = cred
            self._keyring_loaded_at = now
            if self._last_musicid is None and cred.musicid > 0:
                self._last_musicid = cred.musicid
            return cred, backend

        self._keyring_cred = None
        self._keyring_loaded_at = 0.0
        return None, backend

    def get_auth_summary(self, *, force_reload: bool = False) -> dict[str, Any]:
        """Return safe masked auth summary (NEVER raw cookies or musickey)."""
        cred, backend = self.load_keyring_credential(force_reload=force_reload)
        auth_info: dict[str, Any] = {
            "logged_in": False,
            "keyring_backend": backend,
        }
        if cred is not None and cred.is_valid():
            summary = summarize_credential(cred)
            auth_info.update(
                {
                    "logged_in": True,
                    "musicid": summary.musicid,
                    "encrypt_uin_masked": summary.encrypt_uin_masked,
                    "login_type_label": summary.login_type_label,
                }
            )
        return auth_info

    def ensure_active_account(self, musicid: int) -> bool:
        """Archive/restore per-account playlist tables if the active `musicid` changed."""
        if musicid <= 0:
            return False
        prev_id = self._last_musicid
        with SongCacheDB(self.db_path) as db:
            changed = db.switch_active_account(musicid, previous_account_id=prev_id)
        self._last_musicid = musicid
        if changed:
            self.loaded.clear()
            self.catalog_by_dirid.clear()
            self.progress.clear()
        return changed

    async def on_login_authenticated(self, credential: Credential) -> bool:
        """Apply freshly scanned credential, switch per-account caches if needed, and reset client."""
        async with self.io_lock:
            await self.close_client()
            now = time.monotonic()
            changed = self.ensure_active_account(credential.musicid)
            self._keyring_cred = credential
            self._keyring_loaded_at = now
            self._cred_checked_at = now
            return changed

    async def logout(self) -> bool:
        """Delete local keyring credential and close active QQ Music client."""
        async with self.io_lock:
            await self.close_client()
            if self._keyring_cred is not None and self._keyring_cred.musicid > 0:
                self._last_musicid = self._keyring_cred.musicid
            self._keyring_cred = None
            self._keyring_loaded_at = 0.0
            self._cred_checked_at = 0.0
            self.loaded.clear()
            self.catalog_by_dirid.clear()
            return self.make_store().delete()

    async def get_client(self) -> SafeQQMusicClient:
        """Return a persistent, device-cached `SafeQQMusicClient` (caller must hold `self.io_lock`)."""
        cred, _ = self.load_keyring_credential()
        if cred is None:
            await self.close_client()
            raise HTTPException(
                status_code=401,
                detail="未检测到有效 QQ 音乐登录态，请点击右上角「扫码登录」完成微信 / QQ 扫码。",
            )

        if self._client is None:
            client = SafeQQMusicClient(
                cred,
                delay_min=self.settings.request_delay_min,
                delay_max=self.settings.request_delay_max,
                device_path=self.settings.device_cache_path,
            )
            await client.open()
            self._client = client

        now = time.monotonic()
        if (now - self._cred_checked_at) >= 1800.0:
            expired = await self._client.check_expired()
            if expired:
                refreshed = await self._client.refresh_credential()
                if refreshed is None:
                    await self.close_client()
                    self._keyring_cred = None
                    self._keyring_loaded_at = 0.0
                    self._cred_checked_at = 0.0
                    raise HTTPException(
                        status_code=401,
                        detail="QQ 音乐登录态已过期且自动刷新失败，请点击右上角「扫码登录」重新授权。",
                    )
                self.make_store().save(refreshed)
                self._keyring_cred = refreshed
                self._keyring_loaded_at = now
                await self.close_client()
                new_client = SafeQQMusicClient(
                    refreshed,
                    delay_min=self.settings.request_delay_min,
                    delay_max=self.settings.request_delay_max,
                    device_path=self.settings.device_cache_path,
                )
                await new_client.open()
                self._client = new_client
            self._cred_checked_at = now

        return self._client

    async def close_client(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            try:
                await client.close()
            except Exception:
                pass

    async def close(self) -> None:
        """Gracefully close all background QR tasks and persistent HTTP connections."""
        await self.qr_auth.close_all()
        await self.close_client()

    async def run_cloud_read(
        self,
        op: Callable[[SafeQQMusicClient], Awaitable[_T]],
    ) -> _T:
        """Execute an idempotent cloud read on the persistent client; reconnect once if stale."""
        async with self.io_lock:
            was_warm = self._client is not None
            try:
                client = await self.get_client()
                return await op(client)
            except HTTPException:
                raise
            except Exception:
                await self.close_client()
                if not was_warm:
                    raise
                client = await self.get_client()
                return await op(client)
