"""Shared async exponential-backoff retry utilities for external AI provider calls."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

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
                exc,
                attempt + 1,
                attempts,
                delay,
            )
            if delay > 0.0:
                await asyncio.sleep(delay)

    raise RuntimeError(f"{op_name} exhausted retry loop unexpectedly.")
