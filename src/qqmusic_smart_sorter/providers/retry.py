"""Shared async exponential-backoff retry utilities for external AI provider calls."""

from __future__ import annotations

import asyncio
import logging
import random
import re
from collections.abc import Awaitable, Callable, Iterable
from typing import TypeVar

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s,'\";}]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|x-api-key|access[_-]?token|refresh[_-]?token|musickey|cookie)\s*[:=]\s*[\"']?)[^\s,'\";}&]+"), r"\1[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:Q_H_L_|W_X_)[A-Za-z0-9_=-]{10,}\b"), "[REDACTED_CREDENTIAL]"),
)


def redact_secret_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub potential API keys, bearer tokens, and credentials from upstream error text."""
    cleaned = str(text or "")
    for secret in extra_secrets:
        token = (secret or "").strip()
        if len(token) >= 6:
            cleaned = cleaned.replace(token, "[REDACTED]")
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def format_safe_upstream_error(
    exc: BaseException,
    *,
    action: str = "上游 AI 请求失败",
    extra_secrets: Iterable[str] = (),
) -> str:
    """Return a browser- and log-safe error summary that NEVER leaks upstream response bodies or keys."""
    status = _extract_status_code(exc)
    exc_name = type(exc).__name__
    if status in (401, 403):
        return f"{action}：认证或权限校验失败（HTTP {status}），请检查 API Key 或模型权限设置。"
    if status == 404:
        return f"{action}：目标模型或接口地址不存在（HTTP 404），请检查模型名称与 Base URL。"
    if status == 429:
        return f"{action}：触发频率或额度限制（HTTP 429），请稍后重试。"
    if status is not None and 500 <= status <= 599:
        return f"{action}：上游服务暂时异常（HTTP {status}），请稍后重试。"
    if status is not None:
        return f"{action}（HTTP {status} · {exc_name}）。"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return f"{action}：请求超时，请检查网络连接或代理设置。"
    if isinstance(exc, ConnectionError):
        return f"{action}：网络连接失败，请检查网络或端点地址。"
    # For local validation / contract RuntimeErrors without HTTP bodies, still redact aggressively
    if isinstance(exc, (ValueError, RuntimeError)):
        safe_msg = redact_secret_text(str(exc), extra_secrets=extra_secrets)
        if len(safe_msg) > 180:
            safe_msg = safe_msg[:180] + "..."
        return f"{action}：{safe_msg}" if safe_msg else f"{action}（{exc_name}）。"
    return f"{action}（{exc_name}），详细排查请检查 API 配置与网络连接。"

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_NON_RETRYABLE_STATUS_CODES = {400, 401, 403, 404, 422}
_RETRYABLE_MESSAGE_TOKENS = (
    "429",
    "rate limit",
    "ratelimit",
    "too many requests",
    "resource_exhausted",
    "quota exceeded",
    "temporarily unavailable",
    "service unavailable",
    "overloaded",
    "bad gateway",
    "gateway timeout",
    "timed out",
    "timeout",
    "connection reset",
    "connection aborted",
    "connection error",
    "remote protocol error",
)


def _extract_status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", None)
        if isinstance(code, int) and 100 <= code <= 599:
            return code
    return None


def is_retryable_api_error(exc: BaseException) -> bool:
    """Return True when `exc` represents a transient 429/5xx/network error safe to retry."""
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return False

    status = _extract_status_code(exc)
    if status is not None:
        if status in _NON_RETRYABLE_STATUS_CODES:
            return False
        if status in _RETRYABLE_STATUS_CODES:
            return True

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return True

    cls_name = type(exc).__name__.lower()
    if any(
        token in cls_name
        for token in (
            "ratelimit",
            "timeout",
            "apiconnection",
            "internalserver",
            "serviceunavailable",
            "networkerror",
            "connecterror",
            "readerror",
        )
    ):
        return True

    msg = str(exc).lower()
    if any(token in msg for token in _RETRYABLE_MESSAGE_TOKENS):
        return True

    return False


async def async_retry_with_backoff(
    operation: Callable[[], Awaitable[_T]],
    *,
    max_retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 16.0,
    op_name: str = "provider_call",
) -> _T:
    """Execute `operation` with exponential backoff + jitter on transient API errors."""
    attempts = max(0, int(max_retries))
    for attempt in range(attempts + 1):
        try:
            return await operation()
        except Exception as exc:
            if attempt >= attempts or not is_retryable_api_error(exc):
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            if delay > 0.0:
                delay = delay * random.uniform(0.75, 1.25)
            logger.warning(
                "%s failed with transient error (%s: %s); retrying (%d/%d) in %.2fs",
                op_name,
                type(exc).__name__,
                redact_secret_text(str(exc)),
                attempt + 1,
                attempts,
                delay,
            )
            if delay > 0.0:
                await asyncio.sleep(delay)

    raise RuntimeError(f"{op_name} exhausted retry loop unexpectedly.")
