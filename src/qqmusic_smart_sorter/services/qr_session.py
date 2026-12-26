"""Asynchronous QR code login session manager for localhost Web Studio.

Handles all 3 QQ Music QR login channels cleanly in a background asyncio task:
- `wx` (WeChat): 35s long-polling via `client.login.check_qrcode(qr)`
- `qq` (QQ): short-polling via `client.login.check_qrcode(qr)`
- `mobile` (QQ Music App): async stream via `client.login.checking_mobile_qrcode(qr)`

Security invariant:
- Credentials are persisted exclusively to OS keyring (`KeyringCredentialStore`).
- Raw `musickey` / cookies are NEVER returned to the browser; only masked summary metadata is exposed.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import anyio
from qqmusic_api import Client, Credential
from qqmusic_api.models.login import QRCodeLoginEvents, QRLoginType

from ..auth.keyring_store import KeyringCredentialStore, summarize_credential
from ..auth.qr_login import parse_login_type

logger = logging.getLogger(__name__)

_METHOD_LABELS: dict[QRLoginType, str] = {
    QRLoginType.WX: "微信扫码",
    QRLoginType.QQ: "QQ 扫码",
    QRLoginType.MOBILE: "QQ 音乐手机 App 扫码",
}


@dataclass
class QRLoginSession:
    """In-memory state of one active or recently-finished browser QR login attempt."""

    session_id: str
    method: str
    method_label: str
    qr_data_url: str
    expires_in: int
    status: str = "scan"  # scan | confirm | done | refused | timeout | cancelled | error
    message: str = "等待手机扫码中..."
    auth: dict[str, Any] | None = None
    created_at: float = field(default_factory=time.monotonic)
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    def to_status_dict(self, *, include_qr: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "session_id": self.session_id,
            "method": self.method,
            "method_label": self.method_label,
            "status": self.status,
            "message": self.message,
            "expires_in": self.expires_in,
        }
        if include_qr:
            payload["qr_data_url"] = self.qr_data_url
        if self.auth is not None:
            payload["auth"] = self.auth
        return payload


class WebQRAuthManager:
    """Manages ephemeral QR login sessions for the localhost Web UI without blocking HTTP requests."""

    def __init__(
        self,
        *,
        store_factory: Callable[[], KeyringCredentialStore],
        device_path: str | None = None,
        client_factory: Callable[..., Any] = Client,
    ) -> None:
        self._store_factory = store_factory
        self._device_path = device_path
        self._client_factory = client_factory
        self._sessions: dict[str, QRLoginSession] = {}
        self._active_session_id: str | None = None
        self._generation: int = 0

    async def start_session(
        self,
        method: str = "wx",
        *,
        timeout_seconds: float = 180.0,
        on_authenticated: Callable[[Credential], Awaitable[bool | None]] | None = None,
    ) -> dict[str, Any]:
        """Request a fresh QR PNG from QQ Music and launch a background polling task."""
        login_type = parse_login_type(method)
        self._generation += 1
        my_gen = self._generation

        # Cancel any previously pending QR session before opening a new one
        if self._active_session_id is not None:
            await self.cancel_session(self._active_session_id, bump_generation=False)

        self._prune_old_sessions()

        client = self._client_factory(device_path=self._device_path, max_concurrency=1)
        await client.__aenter__()
        try:
            qr = await client.login.get_qrcode(login_type)
            if my_gen != self._generation:
                # A newer QR channel request (or modal close) superseded this slow request
                await client.__aexit__(None, None, None)
                return {
                    "session_id": "",
                    "method": login_type.value,
                    "method_label": _METHOD_LABELS[login_type],
                    "status": "cancelled",
                    "superseded": True,
                    "message": "已切换至其他扫码方式。",
                    "expires_in": 0,
                }
            if not getattr(qr, "data", None):
                raise RuntimeError("未能从 QQ 音乐获取到有效的二维码图片，请稍后重试。")
            mime = getattr(qr, "mimetype", None) or "image/png"
            b64 = base64.b64encode(qr.data).decode("ascii")
            qr_data_url = f"data:{mime};base64,{b64}"
        except BaseException:
            try:
                await client.__aexit__(None, None, None)
            except Exception:
                pass
            raise

        session_id = uuid4().hex
        session = QRLoginSession(
            session_id=session_id,
            method=login_type.value,
            method_label=_METHOD_LABELS[login_type],
            qr_data_url=qr_data_url,
            expires_in=int(timeout_seconds),
            status="scan",
            message=f"请使用【{_METHOD_LABELS[login_type]}】扫描下方二维码...",
        )
        session.task = asyncio.create_task(
            self._poll_session(
                client=client,
                qr=qr,
                login_type=login_type,
                session=session,
                timeout_seconds=timeout_seconds,
                on_authenticated=on_authenticated,
            ),
            name=f"qmss-qr-{login_type.value}-{session_id[:8]}",
        )
        self._sessions[session_id] = session
        self._active_session_id = session_id
        return session.to_status_dict(include_qr=True)

    async def _poll_session(
        self,
        *,
        client: Any,
        qr: Any,
        login_type: QRLoginType,
        session: QRLoginSession,
        timeout_seconds: float,
        on_authenticated: Callable[[Credential], Awaitable[bool | None]] | None,
    ) -> None:
        try:
            credential = await self._wait_for_confirmation(
                client=client,
                qr=qr,
                login_type=login_type,
                session=session,
                timeout_seconds=timeout_seconds,
            )
            if credential is None:
                return
            if not credential.is_valid():
                session.status = "error"
                session.message = "登录返回的凭证缺少有效字段，请重新扫码尝试。"
                return

            store = self._store_factory()
            account_changed = False
            if on_authenticated is not None:
                account_changed = bool(await on_authenticated(credential))
            else:
                store.save(credential)

            summary = summarize_credential(credential)
            session.auth = {
                "logged_in": True,
                "musicid": summary.musicid,
                "encrypt_uin_masked": summary.encrypt_uin_masked,
                "login_type_label": summary.login_type_label,
                "keyring_backend": store.backend_description(),
                "account_changed": account_changed,
            }
            session.status = "done"
            session.message = f"登录成功！凭证已加密保存至本机钥匙串（{store.backend_description()}）。"
        except asyncio.CancelledError:
            if session.status in {"scan", "confirm"}:
                session.status = "cancelled"
                session.message = "已取消本次扫码登录。"
            raise
        except Exception as exc:
            logger.warning("Web QR login session %s failed: %s", session.session_id, type(exc).__name__)
            session.status = "error"
            session.message = "扫码登录出现异常，请重新扫码。"
        finally:
            if self._active_session_id == session.session_id:
                self._active_session_id = None
            try:
                await client.__aexit__(None, None, None)
            except Exception:
                pass

    async def _wait_for_confirmation(
        self,
        *,
        client: Any,
        qr: Any,
        login_type: QRLoginType,
        session: QRLoginSession,
        timeout_seconds: float,
    ) -> Credential | None:
        if login_type == QRLoginType.MOBILE:
            deadline = anyio.current_time() + timeout_seconds
            async for result in client.login.checking_mobile_qrcode(qr, deadline=deadline):
                cred = self._apply_event(result.event, result.credential, session)
                if cred is not None:
                    return cred
                if session.status in {"refused", "timeout", "error"}:
                    return None
            session.status = "timeout"
            session.message = "手机 App 扫码通道已过期，请点击刷新重试。"
            return None

        deadline_mono = time.monotonic() + timeout_seconds
        poll_sleep = 0.5 if login_type == QRLoginType.WX else 2.0
        while time.monotonic() < deadline_mono:
            result = await client.login.check_qrcode(qr)
            cred = self._apply_event(result.event, result.credential, session)
            if cred is not None:
                return cred
            if session.status in {"refused", "timeout", "error"}:
                return None
            await asyncio.sleep(poll_sleep)

        session.status = "timeout"
        session.message = "二维码已过期，请点击刷新重新获取。"
        return None

    @staticmethod
    def _apply_event(
        event: QRCodeLoginEvents,
        credential: Credential | None,
        session: QRLoginSession,
    ) -> Credential | None:
        if event == QRCodeLoginEvents.SCAN:
            session.status = "scan"
            session.message = f"等待手机扫码中（{session.method_label}）..."
            return None
        if event == QRCodeLoginEvents.CONF:
            session.status = "confirm"
            session.message = "已检测到扫码！请在手机上点击【确认登录】..."
            return None
        if event == QRCodeLoginEvents.DONE:
            if credential is None:
                session.status = "error"
                session.message = "二维码状态已完成，但未返回登录凭证，请重试。"
                return None
            return credential
        if event == QRCodeLoginEvents.REFUSE:
            session.status = "refused"
            session.message = "你在手机端取消了本次登录授权，可重新获取二维码。"
            return None
        if event == QRCodeLoginEvents.TIMEOUT:
            session.status = "timeout"
            session.message = "登录二维码已过期，请点击刷新重新扫码。"
            return None
        return None

    def get_status(self, session_id: str) -> dict[str, Any] | None:
        """Return instantaneous in-memory status for `session_id` (no blocking I/O)."""
        session = self._sessions.get(session_id)
        if session is None:
            return None
        return session.to_status_dict(include_qr=False)

    async def cancel_session(
        self,
        session_id: str,
        *,
        bump_generation: bool = True,
    ) -> bool:
        """Cancel an active QR polling session cleanly."""
        if bump_generation:
            self._generation += 1
        session = self._sessions.get(session_id)
        if session is None:
            return False
        task = session.task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        if session.status in {"scan", "confirm"}:
            session.status = "cancelled"
            session.message = "已取消本次扫码登录。"
        if self._active_session_id == session_id:
            self._active_session_id = None
        return True

    async def close_all(self) -> None:
        """Cancel all active background QR polling tasks during server shutdown."""
        self._generation += 1
        for sid in list(self._sessions.keys()):
            await self.cancel_session(sid, bump_generation=False)
        self._sessions.clear()

    def _prune_old_sessions(self) -> None:
        now = time.monotonic()
        stale = [
            sid
            for sid, sess in self._sessions.items()
            if (sess.task is None or sess.task.done()) and (now - sess.created_at) > 600.0
        ]
        for sid in stale:
            self._sessions.pop(sid, None)
