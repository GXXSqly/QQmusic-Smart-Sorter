"""Interactive QQ / WeChat / Mobile App QR code login workflow."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import anyio
from qqmusic_api import Client, Credential, CredentialRefreshError
from qqmusic_api.models.login import QRCodeLoginEvents, QRLoginType

from .keyring_store import KeyringCredentialStore

StatusCallback = Callable[[str], None]


def parse_login_type(method: str) -> QRLoginType:
    """Parse user-facing login method string into `QRLoginType`."""
    normalized = method.strip().lower()
    mapping = {
        "qq": QRLoginType.QQ,
        "wx": QRLoginType.WX,
        "wechat": QRLoginType.WX,
        "weixin": QRLoginType.WX,
        "mobile": QRLoginType.MOBILE,
        "app": QRLoginType.MOBILE,
    }
    if normalized not in mapping:
        raise ValueError(f"Unsupported login method '{method}'. Choose from: qq, wx, mobile.")
    return mapping[normalized]


def _open_image_viewer(image_path: Path) -> bool:
    """Open the saved QR image in the OS default image viewer (Windows / macOS / Linux)."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(image_path))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(
                ["open", str(image_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        xdg_open = shutil.which("xdg-open")
        if xdg_open:
            subprocess.Popen(
                [xdg_open, str(image_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    except OSError:
        return False
    return False


async def qr_login_interactive(
    login_type: QRLoginType,
    store: KeyringCredentialStore | None = None,
    *,
    open_viewer: bool = True,
    timeout_seconds: float = 180.0,
    on_status: StatusCallback | None = None,
) -> Credential:
    """Run QR code login, open the QR image for scanning, poll status, and persist to keyring."""

    def emit(msg: str) -> None:
        if on_status is not None:
            on_status(msg)

    method_label = {
        QRLoginType.QQ: "QQ 扫码",
        QRLoginType.WX: "微信扫码",
        QRLoginType.MOBILE: "QQ 音乐手机 App 扫码",
    }[login_type]

    async with Client(max_concurrency=1) as client:
        emit(f"正在向 QQ 音乐申请【{method_label}】登录二维码...")
        qr = await client.login.get_qrcode(login_type)

        with tempfile.TemporaryDirectory(prefix="qmss_qr_") as tmp_dir:
            qr_path = qr.save(tmp_dir)
            if qr_path is None:
                raise RuntimeError("未能获取到有效的二维码图片数据。")

            opened = _open_image_viewer(qr_path) if open_viewer else False
            if opened:
                emit(f"已自动弹出二维码窗口（文件位置：{qr_path}），请使用手机扫码并在手机端确认登录...")
            else:
                emit(f"二维码已保存至：{qr_path}，请打开该图片并用手机扫码确认登录...")

            credential = await _wait_for_qr_confirmation(
                client=client,
                qr=qr,
                login_type=login_type,
                timeout_seconds=timeout_seconds,
                emit=emit,
            )

        if not credential.is_valid():
            raise RuntimeError("登录返回的 Credential 缺少有效的 musicid 或 musickey。")

        if store is not None:
            store.save(credential)
            emit(
                f"登录凭证已加密保存至本机系统钥匙串（{store.backend_description()}），"
                "未写入任何明文文件。"
            )

        return credential


async def _wait_for_qr_confirmation(
    client: Client,
    qr,
    login_type: QRLoginType,
    timeout_seconds: float,
    emit: StatusCallback,
) -> Credential:
    """Wait until QR scan is confirmed, refused, or timed out."""
    last_event: QRCodeLoginEvents | None = None

    if login_type == QRLoginType.MOBILE:
        deadline = anyio.current_time() + timeout_seconds
        async for result in client.login.checking_mobile_qrcode(qr, deadline=deadline):
            if result.event != last_event:
                _emit_event(result.event, emit)
                last_event = result.event
            if result.event == QRCodeLoginEvents.DONE and result.credential is not None:
                return result.credential
            if result.event == QRCodeLoginEvents.REFUSE:
                raise RuntimeError("你在手机端取消了本次登录授权。")
            if result.event == QRCodeLoginEvents.TIMEOUT:
                raise TimeoutError("登录二维码已过期，请重新运行登录命令。")
        raise TimeoutError("手机 App 扫码通道已关闭，未能完成登录。")

    # QQ (short poll) & WX (35s long poll)
    deadline_mono = time.monotonic() + timeout_seconds
    poll_sleep = 0.5 if login_type == QRLoginType.WX else 2.0

    while time.monotonic() < deadline_mono:
        result = await client.login.check_qrcode(qr)
        if result.event != last_event:
            _emit_event(result.event, emit)
            last_event = result.event

        if result.event == QRCodeLoginEvents.DONE:
            if result.credential is None:
                raise RuntimeError("二维码状态为 DONE，但未返回登录凭证。")
            return result.credential
        if result.event == QRCodeLoginEvents.REFUSE:
            raise RuntimeError("你在手机端拒绝了本次登录授权。")
        if result.event == QRCodeLoginEvents.TIMEOUT:
            raise TimeoutError("登录二维码已过期，请重新运行登录命令。")

        await asyncio.sleep(poll_sleep)

    raise TimeoutError(f"等待扫码超时（>{int(timeout_seconds)} 秒），请重新运行登录命令。")


def _emit_event(event: QRCodeLoginEvents, emit: StatusCallback) -> None:
    if event == QRCodeLoginEvents.SCAN:
        emit("等待手机扫码中...")
    elif event == QRCodeLoginEvents.CONF:
        emit("已检测到扫码！请在手机上点击【确认登录】...")
    elif event == QRCodeLoginEvents.DONE:
        emit("手机端确认成功，正在完成鉴权...")


async def load_or_refresh_credential(
    store: KeyringCredentialStore,
    *,
    device_path: str | None = None,
    on_status: StatusCallback | None = None,
    persist_refreshed: bool = True,
) -> Credential | None:
    """Load credential from keyring, validate against QQ Music, and auto-refresh if expired.

    With `persist_refreshed=False` a refreshed credential is only returned; the caller must
    re-check the account under the shared account mutex before saving it.
    """

    def emit(msg: str) -> None:
        if on_status is not None:
            on_status(msg)

    cred = store.load()
    if cred is None or not cred.is_valid():
        return None

    async with Client(credential=cred, device_path=device_path, max_concurrency=1) as client:
        expired = await client.login.check_expired(cred)
        if not expired:
            return cred

        emit("检测到本机登录凭证已过期，正在尝试自动刷新...")
        try:
            refreshed = await client.login.refresh_credential(cred)
            if refreshed.is_valid():
                if not persist_refreshed:
                    return refreshed
                store.save(refreshed)
                emit("登录凭证已自动刷新并更新到系统钥匙串。")
                return refreshed
        except CredentialRefreshError:
            emit("自动刷新凭证失败，需要重新扫码登录。")
            return None

    return None
