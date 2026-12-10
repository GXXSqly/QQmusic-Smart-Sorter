"""Secure local credential persistence backed by OS keyring (Windows Credential Manager)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol

import keyring
from keyring.errors import PasswordDeleteError
from qqmusic_api import Credential

# Windows Credential Manager (WinVaultKeyring) has a 2560-byte UTF-16LE blob limit (~1280 chars).
# Keep each stored entry strictly <= 900 ASCII chars to guarantee zero size-limit failures.
_MAX_CHUNK_CHARS = 900
_CHUNK_HEADER_PREFIX = "__QMSS_CHUNKED_V1__:"


class KeyringBackendLike(Protocol):
    """Minimal subset of the `keyring` module interface (for testability)."""

    def get_password(self, service_name: str, username: str) -> str | None: ...

    def set_password(self, service_name: str, username: str, password: str) -> None: ...

    def delete_password(self, service_name: str, username: str) -> None: ...


@dataclass(frozen=True)
class CredentialSummary:
    """Sanitized, non-secret summary of a Credential safe for terminal display."""

    musicid: int
    encrypt_uin_masked: str
    login_type: int
    login_type_label: str
    is_valid: bool
    is_expired_local: bool


def summarize_credential(cred: Credential) -> CredentialSummary:
    """Return a masked summary without exposing sensitive tokens."""
    euin = cred.encrypt_uin or ""
    if len(euin) > 8:
        masked_euin = f"{euin[:4]}...{euin[-4:]}"
    elif euin:
        masked_euin = "***"
    else:
        masked_euin = "(empty)"

    label_map = {
        1: "WeChat (微信)",
        2: "QQ",
        6: "QQ Music Mobile App",
    }
    label = label_map.get(cred.login_type, f"Unknown({cred.login_type})")

    # Only trust local expiry timestamp when server provided both fields > 0
    is_expired_local = (
        cred.is_expired()
        if (cred.musickey_create_time > 0 and cred.key_expires_in > 0)
        else False
    )

    return CredentialSummary(
        musicid=cred.musicid,
        encrypt_uin_masked=masked_euin,
        login_type=cred.login_type,
        login_type_label=label,
        is_valid=cred.is_valid(),
        is_expired_local=is_expired_local,
    )


class KeyringCredentialStore:
    """Stores and retrieves QQ Music `Credential` securely in the OS keyring."""

    def __init__(
        self,
        service_name: str = "qqmusic-smart-sorter",
        account_name: str = "default-credential",
        backend: KeyringBackendLike | None = None,
    ) -> None:
        self.service_name = service_name
        self.account_name = account_name
        self._backend: KeyringBackendLike = backend or keyring

    def _chunk_key(self, index: int) -> str:
        return f"{self.account_name}#chunk{index}"

    def _delete_key_silent(self, username: str) -> None:
        try:
            self._backend.delete_password(self.service_name, username)
        except PasswordDeleteError:
            pass
        except Exception as exc:
            # Some custom/platform backends raise KeyError when missing
            if isinstance(exc, KeyError):
                return
            raise

    def _cleanup_existing_chunks(self) -> None:
        raw = self._backend.get_password(self.service_name, self.account_name)
        if raw and raw.startswith(_CHUNK_HEADER_PREFIX):
            try:
                meta = json.loads(raw.removeprefix(_CHUNK_HEADER_PREFIX))
                count = int(meta.get("chunks", 0))
            except (ValueError, TypeError):
                count = 0
            for idx in range(count):
                self._delete_key_silent(self._chunk_key(idx))

    def save(self, credential: Credential) -> None:
        """Persist `Credential` JSON into the OS keyring (auto-chunked if large)."""
        if not credential.is_valid():
            raise ValueError("Refusing to save an invalid Credential (missing musicid or musickey).")

        # Clean up any prior chunk entries before writing new value
        self._cleanup_existing_chunks()

        payload = credential.model_dump_json(by_alias=True, exclude_defaults=True)
        if len(payload) <= _MAX_CHUNK_CHARS:
            self._backend.set_password(self.service_name, self.account_name, payload)
            return

        chunks = [
            payload[i : i + _MAX_CHUNK_CHARS]
            for i in range(0, len(payload), _MAX_CHUNK_CHARS)
        ]
        for idx, part in enumerate(chunks):
            self._backend.set_password(self.service_name, self._chunk_key(idx), part)
        header = _CHUNK_HEADER_PREFIX + json.dumps({"chunks": len(chunks)}, separators=(",", ":"))
        self._backend.set_password(self.service_name, self.account_name, header)

    def load(self) -> Credential | None:
        """Load `Credential` from the OS keyring, or return `None` if absent."""
        raw = self._backend.get_password(self.service_name, self.account_name)
        if not raw:
            return None

        if raw.startswith(_CHUNK_HEADER_PREFIX):
            meta = json.loads(raw.removeprefix(_CHUNK_HEADER_PREFIX))
            count = int(meta["chunks"])
            parts: list[str] = []
            for idx in range(count):
                part = self._backend.get_password(self.service_name, self._chunk_key(idx))
                if part is None:
                    raise RuntimeError(
                        f"Incomplete credential chunks in keyring (missing chunk {idx}/{count}). "
                        "Please run `qmss login` again."
                    )
                parts.append(part)
            raw = "".join(parts)

        return Credential.model_validate_json(raw)

    def delete(self) -> bool:
        """Remove stored credential (and all chunks) from the OS keyring."""
        existing = self._backend.get_password(self.service_name, self.account_name)
        if existing is None:
            return False
        self._cleanup_existing_chunks()
        self._delete_key_silent(self.account_name)
        return True

    def backend_description(self) -> str:
        """Return a human-readable description of the active keyring backend."""
        if self._backend is keyring:
            active = keyring.get_keyring()
            return f"{type(active).__name__}"
        return type(self._backend).__name__
