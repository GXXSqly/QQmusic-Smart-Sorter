"""Per-send outbound policy for AI requests.

The lyric choice is re-checked right before *every* actual network send (first try, our own
retries, response-format fallback and later batches), not only once when a task starts.
A gate may also raise `OutboundCancelled` to stop an outdated task before its next send.
Requests that were already sent cannot be recalled.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextvars import ContextVar

from .base import SongNativeFeatures

LyricGate = Callable[[], bool]

_LYRIC_GATE: ContextVar[LyricGate | None] = ContextVar("qmss_lyric_gate", default=None)


class OutboundCancelled(RuntimeError):
    """Raised before a send when the settings that started this task are no longer current."""

    def __init__(self, message: str = "设置已变更，已停止旧的分析请求，请重新加载。") -> None:
        super().__init__(message)


def set_lyric_gate(gate: LyricGate | None):
    """Bind `gate` to the current context; returns a token for `reset_lyric_gate`."""
    return _LYRIC_GATE.set(gate)


def reset_lyric_gate(token) -> None:
    _LYRIC_GATE.reset(token)


def lyrics_allowed_now() -> bool:
    """Ask the active gate (may raise `OutboundCancelled`). No gate means the caller pre-filtered."""
    gate = _LYRIC_GATE.get()
    return True if gate is None else bool(gate())


def outbound_songs(songs: Sequence[SongNativeFeatures]) -> list[SongNativeFeatures]:
    """Return the songs exactly as they may leave the machine for this one send."""
    if lyrics_allowed_now():
        return list(songs)
    return [s.model_copy(update={"lyric_snippet": ""}) if s.lyric_snippet else s for s in songs]


def check_outbound() -> None:
    """Re-check the gate before a send that carries no lyric text (e.g. embeddings)."""
    lyrics_allowed_now()
