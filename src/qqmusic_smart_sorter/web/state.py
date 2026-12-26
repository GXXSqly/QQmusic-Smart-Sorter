"""Runtime state container for the localhost FastAPI Studio backend."""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from secrets import token_bytes
from typing import Any, TypeVar

from fastapi import HTTPException
from qqmusic_api import (
    Credential,
    CredentialExpiredError,
    CredentialInvalidError,
    HTTPError,
    LoginAuthExpiredError,
    NetworkError,
    TimeoutNetworkError,
)

from ..auth import KeyringCredentialStore, summarize_credential
from ..config import Settings
from ..providers.send_policy import OutboundCancelled
from ..qqmusic import SafeQQMusicClient
from ..runtime_paths import get_env_file_path
from ..services import LoadedPlaylistContext, WebQRAuthManager, account_service
from ..services.privacy import shared_lyric_gate, sync_lyric_privacy
from ..services.settings_service import env_fingerprint
from ..storage import PlaylistCatalogItem, SongCacheDB
from .lifecycle import StudioLifecycleManager

logger = logging.getLogger(__name__)
_T = TypeVar("_T")
_K = TypeVar("_K")
_V = TypeVar("_V")


class _BoundedLRUDict(OrderedDict[_K, _V]):
    """Drop-in dict with bounded LRU eviction so long-lived sessions never grow unbounded."""

    def __init__(self, maxsize: int) -> None:
        super().__init__()
        self.maxsize = max(1, int(maxsize))

    def __setitem__(self, key: _K, value: _V) -> None:
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.maxsize:
            self.popitem(last=False)

    def get(self, key: _K, default: Any = None) -> Any:
        if key in self:
            self.move_to_end(key)
            return self[key]
        return default

_AUTH_RECOVERABLE_ERRORS = (
    CredentialExpiredError,
    CredentialInvalidError,
    LoginAuthExpiredError,
)
_NETWORK_RECOVERABLE_ERRORS = (
    NetworkError,
    TimeoutNetworkError,
    HTTPError,
    ConnectionError,
    TimeoutError,
    OSError,
)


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
    """Shared per-app runtime state holding persistent QQ Music client, caches, lifecycle, and QR auth."""

    def __init__(
        self,
        settings: Settings,
        *,
        env_path: Path | None = None,
        auto_exit_grace_seconds: float = 0.0,
        shutdown_callback: Callable[[], None] | None = None,
        demo_mode: bool = False,
        demo_cleanup: Callable[[], None] | None = None,
    ) -> None:
        self.settings = settings
        self.demo_mode: bool = bool(demo_mode)
        self._demo_cleanup: Callable[[], None] | None = demo_cleanup
        self.demo_qr_sessions: dict[str, dict[str, Any]] = _BoundedLRUDict(16)
        self.env_path: Path = env_path if env_path is not None else get_env_file_path()
        self.settings.ensure_local_dirs()
        self.db_path: Path = self.settings.data_dir / "songs_profile.db"
        # Version of `.env` this process's settings correspond to (stale saves are refused).
        self._page_key = token_bytes(32)
        snapshot = settings._env_snapshot
        self.env_fingerprint = (snapshot[1] if snapshot and snapshot[0] == self.env_path.resolve()
                                else env_fingerprint(self.env_path))
        effective_lyric = sync_lyric_privacy(self.db_path, self.settings.include_lyric)
        if effective_lyric != self.settings.include_lyric:
            self.settings = self.settings.model_copy(update={"include_lyric": effective_lyric})
        self.loaded: dict[int, LoadedPlaylistContext] = _BoundedLRUDict(8)
        self.progress: dict[int, LoadProgressState] = _BoundedLRUDict(16)
        self.version_backfill_progress = VersionBackfillProgressState()
        self.version_backfill_lock = asyncio.Lock()
        self.io_lock = asyncio.Lock()
        self.in_flight_requests: int = 0
        self._keyring_cred: Credential | None = None
        self._keyring_loaded_at: float = 0.0
        self._cred_checked_mono: float = 0.0
        self._cred_checked_wall: float = 0.0
        self._client_stale: bool = False
        self._force_recheck_cred: bool = False
        self.account_session: tuple[int,int] | None = None
        self._last_musicid: int | None = None
        self._client: SafeQQMusicClient | None = None
        self.catalog_by_dirid: dict[int, PlaylistCatalogItem] = {}
        self.qr_auth = WebQRAuthManager(
            store_factory=self.make_store,
            device_path=self.settings.device_cache_path,
        )
        self.lifecycle = StudioLifecycleManager(
            enabled=auto_exit_grace_seconds > 0.0,
            grace_seconds=auto_exit_grace_seconds if auto_exit_grace_seconds > 0.0 else 14.0,
            has_active_work=self.has_active_work,
            on_sleep_wake=self.mark_sleep_wake,
            on_shutdown=shutdown_callback,
        )

    def has_active_work(self) -> bool:
        """True if any user-visible request, cloud IO, or AI enrichment is currently running."""
        if self.in_flight_requests > 0:
            return True
        if self.io_lock.locked() or self.version_backfill_lock.locked():
            return True
        if self.version_backfill_progress.running:
            return True
        return any(
            prog.stage not in {"idle", "done", "error"}
            for prog in self.progress.values()
        )

    def mark_sleep_wake(self) -> None:
        """Flag persistent QQ Music socket & credential for proactive self-healing on next use."""
        self._client_stale = True
        self._force_recheck_cred = True

    def apply_updated_settings(self, new_settings: Settings) -> None:
        """Hot-apply updated settings without restarting the server.

        Replacing `self.settings` also stops outdated AI tasks: their `outbound_gate`
        raises `OutboundCancelled` before the next send (already-sent requests cannot be recalled).
        """
        old = self.settings
        provider_changed = (
            old.include_lyric != new_settings.include_lyric
            or old.ai_provider != new_settings.ai_provider
            or old.gemini_model != new_settings.gemini_model
            or old.gemini_embedding_model != new_settings.gemini_embedding_model
            or old.gemini_thinking_level != new_settings.gemini_thinking_level
            or old.gemini_api_key != new_settings.gemini_api_key
            or old.google_cloud_project != new_settings.google_cloud_project
            or old.google_cloud_location != new_settings.google_cloud_location
            or old.openai_base_url != new_settings.openai_base_url
            or old.openai_api_key != new_settings.openai_api_key
            or old.openai_model != new_settings.openai_model
            or old.openai_embedding_model != new_settings.openai_embedding_model
        )
        delay_changed = (
            old.request_delay_min != new_settings.request_delay_min
            or old.request_delay_max != new_settings.request_delay_max
        )
        self.settings = new_settings
        if provider_changed:
            self.loaded.clear()
        if delay_changed:
            self._client_stale = True

    def page_version(self, session, dirid, tid, source=None) -> str:
        parts = (session, dirid, tid, self.env_fingerprint, source)
        return hmac.digest(self._page_key, repr(parts).encode(), "sha256").hex()

    def check_config(self):
        if not self.demo_mode and env_fingerprint(self.env_path) != self.env_fingerprint:
            raise HTTPException(409, "配置已在其他窗口变化，请刷新设置并重新选择。")

    def outbound_gate(
        self, cfg: Settings, *, session: tuple[int, int] | None = None,
        playlist: tuple[int, int, int] | None = None,
        start_version: int | None = None,
    ) -> Callable[[], bool]:
        """Per-send policy for an AI task started under `cfg`.

        Returns whether lyrics may be fetched/sent for THIS request. Raises
        `OutboundCancelled` once this process replaced its settings, or once ANY process on
        the same data directory changed the shared lyric privacy version.
        """

        def _local() -> bool:
            if not self.demo_mode and env_fingerprint(self.env_path) != self.env_fingerprint:
                raise OutboundCancelled("配置已变化，请刷新设置并重新选择。")
            if self.settings is not cfg:
                raise OutboundCancelled()
            return True

        return shared_lyric_gate(
            self.db_path, cfg.include_lyric, extra=_local, session=session, playlist=playlist,
            start_version=start_version,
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
        if self.demo_mode:
            return None, "隔离体验沙盒（不读取本机钥匙串）"
        store = self.make_store()
        backend = store.backend_description()
        now = time.monotonic()
        if (
            not force_reload
            and self._keyring_cred is not None
            and (now - self._keyring_loaded_at) < 60.0
        ):
            return self._keyring_cred, backend

        try:
            cred = store.load()
        except Exception as exc:
            logger.warning("Unable to read credential from OS keyring (%s): %s", backend, type(exc).__name__)
            self._keyring_cred = None
            self._keyring_loaded_at = 0.0
            return None, backend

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
        if self.demo_mode:
            return {
                "logged_in": True,
                "demo_mode": True,
                "musicid": 0,
                "encrypt_uin_masked": "Demo-Sandbox",
                "login_type_label": "体验沙盒",
                "keyring_backend": "隔离演示沙盒（零真实凭证）",
            }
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

    def _adopt_session(self, before: tuple[int, int], session: tuple[int, int]) -> bool:
        musicid = session[0]
        changed = (self.account_session is not None and self.account_session != session) or (
            before[0] != 0 and before != session)
        self.account_session = session
        self._last_musicid = musicid
        if changed:
            self._client_stale = True
            self.loaded.clear()
            self.catalog_by_dirid.clear()
            self.progress.clear()
        return changed

    def sync_account(self) -> tuple[Credential | None, tuple[int, int]]:
        """Read the keyring AND activate its account inside one short account mutex.

        Fast-paths unchanged sessions with a MVCC read snapshot (`read_atomic`), upgrading
        to `BEGIN IMMEDIATE` (`atomic`) only when account activation/switching is needed.
        """
        with SongCacheDB(self.db_path) as db:
            with db.read_atomic():
                previous = self._keyring_cred
                cred, _ = self.load_keyring_credential(force_reload=True)
                if not account_service.same_login(previous, cred):
                    self._client_stale = True
                current_session = db.session()
                if not cred or cred.musicid <= 0 or self.demo_mode:
                    return None, current_session
                if current_session[0] == cred.musicid:
                    self._adopt_session(current_session, current_session)
                    assert self.account_session is not None
                    return cred, self.account_session
            with db.atomic():
                previous = self._keyring_cred
                cred, _ = self.load_keyring_credential(force_reload=True)
                if not account_service.same_login(previous, cred):
                    self._client_stale = True
                if cred and cred.musicid > 0 and not self.demo_mode:
                    self._adopt_session(db.session(), db.activate(cred.musicid))
                    assert self.account_session is not None
                    return cred, self.account_session
                return None, db.session()

    def begin_session(self, *, require_login: bool = False) -> tuple[int, int]:
        if self.demo_mode:
            return (0, 0)
        cred, session = self.sync_account()
        if cred is not None:
            return session
        if session[0] or require_login:
            self.loaded.clear()
            self.catalog_by_dirid.clear()
            self.progress.clear()
            self.account_session = None
            self._client_stale = True
            raise HTTPException(401, "请先登录当前账号。")
        self.account_session = session
        return session  # Unowned legacy data is read-only.

    async def on_login_authenticated(
        self, credential: Credential, before: account_service.AccountSnapshot
    ) -> bool:
        """Apply freshly scanned credential, switch per-account caches if needed, and reset client."""
        async with self.io_lock:
            await self.close_client()
            now_mono = time.monotonic()
            now_wall = time.time()
            # Keyring write, generation bump and account switch share one short mutex with
            # CLI login/logout/refresh, so a late validation can never re-activate an old account.
            session = account_service.save_new_login(self.db_path, self.make_store(), credential, before)
            changed = self._adopt_session(before.session, session)
            self._keyring_cred = credential
            self._keyring_loaded_at = now_mono
            self._cred_checked_mono = now_mono
            self._cred_checked_wall = now_wall
            self._client_stale = False
            self._force_recheck_cred = False
            return changed

    async def logout(self) -> bool:
        """Delete local keyring credential and close active QQ Music client."""
        async with self.io_lock:
            await self.close_client()
            if self._keyring_cred is not None and self._keyring_cred.musicid > 0:
                self._last_musicid = self._keyring_cred.musicid
            self._keyring_cred = None
            self._keyring_loaded_at = 0.0
            self._cred_checked_mono = 0.0
            self._cred_checked_wall = 0.0
            self._client_stale = False
            self._force_recheck_cred = False
            self.loaded.clear()
            self.catalog_by_dirid.clear()
            self.progress.clear()
            return account_service.logout(self.db_path, self.make_store())

    async def _open_fresh_client(self, cred: Credential) -> SafeQQMusicClient:
        await self.close_client()
        client = SafeQQMusicClient(
            cred,
            delay_min=self.settings.request_delay_min,
            delay_max=self.settings.request_delay_max,
            device_path=self.settings.device_cache_path,
        )
        await client.open()
        self._client = client
        self._client_stale = False
        return client

    async def get_client(self, *, force_fresh: bool = False) -> SafeQQMusicClient:
        """Return a persistent, sleep-resilient `SafeQQMusicClient` (caller must hold `self.io_lock`)."""
        before = account_service.snapshot(self.db_path, self.make_store())
        if self.account_session is not None and before.session != self.account_session:
            raise HTTPException(409, "登录状态已变化，请重新加载。")
        cred = before.credential
        if cred and before.session[0] and before.session[0] != cred.musicid:
            raise HTTPException(409, "登录状态已变化，请重新加载。")
        if cred and not cred.is_valid():
            cred = None
        if not account_service.same_login(cred, self._keyring_cred):
            self._client_stale = True
            self._keyring_cred = cred
        if cred is None:
            await self.close_client()
            raise HTTPException(
                status_code=401,
                detail="未检测到有效 QQ 音乐登录态，请点击右上角「扫码登录」完成微信 / QQ 扫码。",
            )

        if self._client is None or force_fresh or self._client_stale:
            await self._open_fresh_client(cred)

        now_mono = time.monotonic()
        now_wall = time.time()
        need_recheck = (
            self._force_recheck_cred
            or self._cred_checked_mono <= 0.0
            or (now_mono - self._cred_checked_mono) >= 1800.0
            or (self._cred_checked_wall > 0.0 and (now_wall - self._cred_checked_wall) >= 1800.0)
        )

        if need_recheck:
            assert self._client is not None
            try:
                expired = await self._client.check_expired()
            except _NETWORK_RECOVERABLE_ERRORS:
                logger.info("Transient socket error during check_expired; rebuilding QQ Music client once.")
                await self._open_fresh_client(cred)
                assert self._client is not None
                expired = await self._client.check_expired()

            if expired:
                refreshed = await self._client.refresh_credential()
                if refreshed is None:
                    await self.close_client()
                    self._keyring_cred = None
                    self._keyring_loaded_at = 0.0
                    self._cred_checked_mono = 0.0
                    self._cred_checked_wall = 0.0
                    self._force_recheck_cred = False
                    raise HTTPException(
                        status_code=401,
                        detail="QQ 音乐登录态已过期且自动刷新失败，请点击右上角「扫码登录」重新授权。",
                    )
                if refreshed.musicid != cred.musicid:
                    raise HTTPException(409, "登录账号变化，请重新加载。")
                try:
                    account_service.commit_validated(
                        self.db_path, self.make_store(), before, refreshed, activate=False
                    )
                except account_service.LoginChangedError:
                    # Someone logged in/out while we were refreshing: never save stale results.
                    self._keyring_cred = None
                    self._keyring_loaded_at = 0.0
                    await self.close_client()
                    raise HTTPException(409, "登录状态已变化，请重新加载。") from None
                self._keyring_cred = refreshed
                self._keyring_loaded_at = now_mono
                await self._open_fresh_client(refreshed)

            self._cred_checked_mono = time.monotonic()
            self._cred_checked_wall = time.time()
            self._force_recheck_cred = False

        assert self._client is not None
        return self._client

    async def ensure_healthy_client_for_write(self) -> SafeQQMusicClient:
        """Prepare a verified, fresh-if-stale client BEFORE starting a guarded cloud write."""
        return await self.get_client(force_fresh=self._client_stale or self._force_recheck_cred)

    async def close_client(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            try:
                await client.close()
            except Exception:
                pass

    async def close(self) -> None:
        """Gracefully close watchdog, background QR tasks, and persistent HTTP connections."""
        await self.lifecycle.stop()
        await self.qr_auth.close_all()
        await self.close_client()
        if self._demo_cleanup is not None:
            cleanup = self._demo_cleanup
            self._demo_cleanup = None
            cleanup()

    async def run_cloud_read(
        self,
        op: Callable[[SafeQQMusicClient], Awaitable[_T]],
    ) -> _T:
        """Execute an idempotent cloud read with automatic sleep-wake reconnect & auth refresh."""
        async with self.io_lock:
            was_warm = self._client is not None
            try:
                client = await self.get_client()
                return await op(client)
            except HTTPException:
                raise
            except _AUTH_RECOVERABLE_ERRORS:
                logger.info("Auth error during cloud read; forcing credential recheck/refresh once.")
                self._force_recheck_cred = True
                self._client_stale = True
                client = await self.get_client(force_fresh=True)
                return await op(client)
            except Exception as exc:
                await self.close_client()
                is_net_err = isinstance(exc, _NETWORK_RECOVERABLE_ERRORS)
                if not was_warm and not is_net_err:
                    raise
                logger.info("Cloud read interrupted (%s); reconnecting QQ Music client once.", type(exc).__name__)
                client = await self.get_client(force_fresh=True)
                return await op(client)
