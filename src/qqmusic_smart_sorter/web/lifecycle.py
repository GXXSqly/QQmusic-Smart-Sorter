"""Browser-tab heartbeat & sleep-safe auto-exit lifecycle manager for desktop window mode.

Design highlights:
- Tracks active browser tabs via lightweight `POST /api/lifecycle/heartbeat` & `bye` beacons.
- When `enabled=True` (independent app window / no-console desktop mode), shuts down the
  local backend cleanly after `grace_seconds` (default 14s) once all tabs have closed.
- F5 page reloads never trigger exit because the refreshed tab reconnects well inside the
  grace period.
- OS sleep / hibernate wake protection: compares monotonic and wall-clock deltas every tick;
  any jump > `sleep_jump_threshold` activates a 25s wake shield, refreshes active client leases,
  and notifies the backend to proactively self-heal stale TCP sockets and re-check credentials.
- In-flight work guard: never shuts down while a cloud sync, playlist load, or AI backfill is running.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class StudioLifecycleManager:
    """Sleep-safe tab heartbeat tracker and optional auto-exit watchdog."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        grace_seconds: float = 14.0,
        client_ttl_seconds: float = 12.0,
        initial_connect_timeout: float = 45.0,
        wake_shield_seconds: float = 25.0,
        sleep_jump_threshold: float = 5.0,
        tick_interval: float = 1.0,
        has_active_work: Callable[[], bool] | None = None,
        on_sleep_wake: Callable[[], None] | None = None,
        on_shutdown: Callable[[], None] | None = None,
        mono_clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.enabled = bool(enabled)
        self.grace_seconds = max(3.0, float(grace_seconds))
        self.client_ttl_seconds = max(4.0, float(client_ttl_seconds))
        self.initial_connect_timeout = max(10.0, float(initial_connect_timeout))
        self.wake_shield_seconds = max(5.0, float(wake_shield_seconds))
        self.sleep_jump_threshold = max(2.5, float(sleep_jump_threshold))
        self.tick_interval = max(0.1, float(tick_interval))

        self._has_active_work = has_active_work or (lambda: False)
        self._on_sleep_wake = on_sleep_wake
        self._on_shutdown = on_shutdown
        self._mono = mono_clock
        self._wall = wall_clock

        now_mono = self._mono()
        now_wall = self._wall()
        self._started_at: float = now_mono
        self._last_non_empty_at: float = now_mono
        self._last_tick_mono: float = now_mono
        self._last_tick_wall: float = now_wall
        self._wake_shield_until: float = 0.0
        self._ever_connected: bool = False
        self._shutdown_requested: bool = False
        self._wake_events: int = 0
        self._clients: dict[str, float] = {}
        self._task: asyncio.Task[None] | None = None

    def set_shutdown_callback(self, callback: Callable[[], None] | None) -> None:
        self._on_shutdown = callback

    def _activate_wake_shield(self, now_mono: float, *, reason: str) -> None:
        self._wake_events += 1
        self._wake_shield_until = max(self._wake_shield_until, now_mono + self.wake_shield_seconds)
        self._last_non_empty_at = now_mono
        # Refresh existing client leases so browser tabs unfreezing after sleep have time to heartbeat
        for cid in list(self._clients.keys()):
            self._clients[cid] = now_mono
        logger.info(
            "Detected sleep/wake event (%s); wake shield extended by %.0fs and client self-heal armed.",
            reason,
            self.wake_shield_seconds,
        )
        if self._on_sleep_wake is not None:
            try:
                self._on_sleep_wake()
            except Exception as exc:
                logger.warning("on_sleep_wake callback failed: %s", exc)

    def record_heartbeat(self, client_id: str, *, wake: bool = False) -> dict[str, Any]:
        """Register or refresh an active browser tab."""
        now_mono = self._mono()
        self._ever_connected = True
        self._clients[client_id] = now_mono
        self._last_non_empty_at = now_mono
        if wake:
            self._activate_wake_shield(now_mono, reason="client_wake")
        return self.snapshot()

    def record_bye(self, client_id: str) -> dict[str, Any]:
        """Record explicit tab close (`pagehide` / `sendBeacon`) and start grace timer if empty."""
        now_mono = self._mono()
        self._clients.pop(client_id, None)
        if not self._clients:
            self._last_non_empty_at = now_mono
        return self.snapshot()

    def evaluate_tick(self) -> bool:
        """Advance watchdog by one tick; return True when clean auto-exit is triggered."""
        now_mono = self._mono()
        now_wall = self._wall()
        mono_gap = now_mono - self._last_tick_mono
        wall_gap = now_wall - self._last_tick_wall
        self._last_tick_mono = now_mono
        self._last_tick_wall = now_wall

        # 1) Sleep / hibernate clock-jump detection (NEVER kill on wake!)
        if (
            mono_gap > self.sleep_jump_threshold
            or wall_gap > self.sleep_jump_threshold
            or abs(wall_gap - mono_gap) > self.sleep_jump_threshold
        ):
            self._activate_wake_shield(now_mono, reason="clock_jump")
            return False

        if not self.enabled or self._shutdown_requested:
            return False

        # 2) Never interrupt active in-flight work (cloud sync, playlist enrichment, AI backfill)
        if self._has_active_work():
            self._last_non_empty_at = now_mono
            return False

        # 3) Respect post-wake shield window
        if now_mono < self._wake_shield_until:
            return False

        # 4) Expire crashed/unresponsive tabs whose heartbeats stopped
        stale_ids = [
            cid
            for cid, last_seen in self._clients.items()
            if (now_mono - last_seen) > self.client_ttl_seconds
        ]
        for cid in stale_ids:
            self._clients.pop(cid, None)

        if self._clients:
            self._last_non_empty_at = now_mono
            return False

        # 5) Check shutdown grace window
        if self._ever_connected:
            if (now_mono - self._last_non_empty_at) >= self.grace_seconds:
                self._request_shutdown("all_tabs_closed")
                return True
        else:
            if (now_mono - self._started_at) >= self.initial_connect_timeout:
                self._request_shutdown("initial_connect_timeout")
                return True

        return False

    def _request_shutdown(self, reason: str) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        logger.info("Triggering graceful Studio auto-exit (%s).", reason)
        if self._on_shutdown is not None:
            try:
                self._on_shutdown()
            except Exception as exc:
                logger.warning("on_shutdown callback failed: %s", exc)

    def snapshot(self) -> dict[str, Any]:
        now_mono = self._mono()
        return {
            "enabled": self.enabled,
            "active_clients": len(self._clients),
            "ever_connected": self._ever_connected,
            "grace_seconds": self.grace_seconds,
            "wake_events": self._wake_events,
            "wake_shield_remaining": round(max(0.0, self._wake_shield_until - now_mono), 1),
            "has_active_work": bool(self._has_active_work()),
            "shutdown_requested": self._shutdown_requested,
        }

    def start(self) -> None:
        if not self.enabled:
            return
        if self._task is not None and not self._task.done():
            return

        async def _loop() -> None:
            while not self._shutdown_requested:
                await asyncio.sleep(self.tick_interval)
                self.evaluate_tick()

        self._task = asyncio.create_task(_loop(), name="qmss-lifecycle-watchdog")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
