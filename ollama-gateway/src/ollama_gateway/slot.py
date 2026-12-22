"""BusySlot: one inference at a time, never queued (PLAN.md D1/D2/D5).

``try_acquire`` is a synchronous check-and-set with no ``await`` between the check and
the set, so it is atomic within the single event loop (uvicorn runs one worker). It
never waits. The returned :class:`Lease` is released exactly once (idempotent) from the
proxy ``on_finish`` hook; a watchdog force-releases it after ``max_duration_s``.

Sticky hold (M6, D10): after an ``ok`` release that was not forced, the slot stays
reserved for the same client IP for ``sticky_hold_s`` (0 disables). Other IPs are blocked
with reason ``held``; the owner bypasses it (acquiring ends the hold, its next ok release
starts a fresh one). Expiry is timer-driven (with a lazy monotonic check as backstop) and
notifies release listeners (outcome ``hold_expired``) so the status poller re-polls.
"""

from __future__ import annotations

import asyncio
from collections import deque
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from collections.abc import Callable
from typing import Any

from ollama_gateway.metrics import Metrics

logger = logging.getLogger("ollama_gateway.slot")

REASON_INFERENCE = "inference"
REASON_HELD = "held"
DEFAULT_RETRY_HINT_MS = 45000  # used until at least one ok inference duration is known
RETRY_HINT_MIN_MS = 1000
RETRY_HINT_MAX_MS = 300000
DURATION_WINDOW = 20  # rolling window of recent ok inference durations


def estimate_retry_hint_ms(durations_s: "list[float] | deque[float]", elapsed_s: float) -> int:
    """Informational hint: rolling average ok duration minus current elapsed, clamped.

    No history -> :data:`DEFAULT_RETRY_HINT_MS`. Never sent as ``Retry-After``.
    """
    if not durations_s:
        return DEFAULT_RETRY_HINT_MS
    avg_ms = sum(durations_s) / len(durations_s) * 1000
    return int(min(RETRY_HINT_MAX_MS, max(RETRY_HINT_MIN_MS, avg_ms - elapsed_s * 1000)))


@dataclass
class _Hold:
    client_ip: str
    client_name: str | None
    expires_mono: float
    expires_wall: datetime
    last_lease: "Lease"
    timer: asyncio.TimerHandle | None = None


@dataclass
class Lease:
    """The current holder of the slot. ``release`` is idempotent."""

    id: str
    client_ip: str
    client_name: str | None
    endpoint: str
    model: str | None
    stream: bool | None
    started_mono: float
    started_wall: datetime
    _slot: "BusySlot | None" = field(default=None, repr=False)
    _timer: asyncio.TimerHandle | None = field(default=None, repr=False)
    released: bool = False
    reason: str = "inference"  # inference | loading | swapping (M7)
    previous_model: str | None = None

    def release(self, outcome: str = "ok") -> bool:
        """Release the slot. Returns True only for the call that actually released."""
        if self._slot is None:
            return False
        return self._slot._release(self, outcome, forced=False)

    def info(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "client_ip": self.client_ip,
            "client_name": self.client_name,
            "endpoint": self.endpoint,
            "model": self.model,
            "started_at": self.started_wall.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "elapsed_ms": int((time.monotonic() - self.started_mono) * 1000),
            "stream": self.stream,
            "previous_model": self.previous_model,
        }


class BusySlot:
    def __init__(
        self,
        max_duration_s: float,
        clients: dict[str, str] | None = None,
        sticky_hold_s: float = 0,
        metrics: Metrics | None = None,
    ) -> None:
        self.max_duration_s = max_duration_s
        self.clients = clients or {}
        self.sticky_hold_s = sticky_hold_s
        self.metrics = metrics or Metrics()
        self.durations: deque[float] = deque(maxlen=DURATION_WINDOW)
        self._holder: Lease | None = None
        self._hold: _Hold | None = None
        self._release_listeners: list[Callable[[Lease, str, bool], None]] = []

    def add_release_listener(self, fn: Callable[["Lease", str, bool], None]) -> None:
        """Register a non-blocking callback run after every release (M5 status refresh)."""
        self._release_listeners.append(fn)

    # -- acquire ---------------------------------------------------------
    def _active_hold(self) -> _Hold | None:
        hold = self._hold
        if hold is not None and time.monotonic() >= hold.expires_mono:
            self._expire_hold(hold)  # lazy backstop if the timer has not fired yet
            return None
        return self._hold

    def _blocking_reason(self, client_ip: str) -> str | None:
        """Why ``client_ip`` cannot take the slot now, or None (owner bypasses a hold)."""
        if self._holder is not None:
            return self._holder.reason or REASON_INFERENCE
        hold = self._active_hold()
        if hold is not None and hold.client_ip != client_ip:
            return REASON_HELD
        return None

    def busy_reason(self, client_ip: str = "") -> str | None:
        return self._blocking_reason(client_ip)

    @property
    def is_busy(self) -> bool:
        """True only while a request (lease) is running; a hold is not a running request."""
        return self._holder is not None

    @property
    def is_held(self) -> bool:
        return self._active_hold() is not None

    def _clear_hold(self) -> _Hold | None:
        hold, self._hold = self._hold, None
        if hold is not None and hold.timer is not None:
            hold.timer.cancel()
            hold.timer = None
        return hold

    def _start_hold(self, lease: Lease) -> None:
        self._clear_hold()
        now = time.monotonic()
        hold = _Hold(
            client_ip=lease.client_ip,
            client_name=lease.client_name,
            expires_mono=now + self.sticky_hold_s,
            expires_wall=datetime.now(timezone.utc) + timedelta(seconds=self.sticky_hold_s),
            last_lease=lease,
        )
        try:
            hold.timer = asyncio.get_running_loop().call_later(self.sticky_hold_s, self._expire_hold, hold)
        except RuntimeError:
            hold.timer = None
        self._hold = hold
        self.metrics.hold_starts += 1

    def _expire_hold(self, hold: _Hold) -> None:
        if self._hold is not hold:
            return
        self._clear_hold()
        self.metrics.hold_expiries += 1
        self._notify(hold.last_lease, "hold_expired", False)

    def close(self) -> None:
        """Cancel the hold timer and any watchdog (shutdown)."""
        self._clear_hold()
        lease = self._holder
        if lease is not None and lease._timer is not None:
            lease._timer.cancel()
            lease._timer = None

    def try_acquire(
        self,
        client_ip: str,
        endpoint: str,
        model: str | None = None,
        stream: bool | None = None,
        request_id: str | None = None,
    ) -> Lease | None:
        """Take the slot if free. Never blocks or awaits; returns None when busy."""
        if self._blocking_reason(client_ip) is not None:
            return None
        lease = Lease(
            id=request_id or uuid.uuid4().hex[:8],
            client_ip=client_ip,
            client_name=self.clients.get(client_ip),
            endpoint=endpoint,
            model=model,
            stream=stream,
            started_mono=time.monotonic(),
            started_wall=datetime.now(timezone.utc),
            _slot=self,
        )
        if self._hold is not None:  # owner reacquired: the hold ends, a normal lease starts
            self._clear_hold()
            self.metrics.sticky_hits += 1
        self._holder = lease
        try:
            lease._timer = asyncio.get_running_loop().call_later(self.max_duration_s, self._watchdog, lease)
        except RuntimeError:  # no running loop (sync use); no watchdog
            lease._timer = None
        return lease

    # -- release ---------------------------------------------------------
    def _release(self, lease: Lease, outcome: str, forced: bool) -> bool:
        if lease.released:
            return False
        lease.released = True
        if outcome == "ok" and not forced:
            self.durations.append(time.monotonic() - lease.started_mono)
        if lease._timer is not None:
            lease._timer.cancel()
            lease._timer = None
        if self._holder is lease:
            self._holder = None
        self._on_released(lease, outcome, forced)
        return True

    def _on_released(self, lease: Lease, outcome: str, forced: bool) -> None:
        """Hook run after every release: start the sticky hold on ok/not forced."""
        if outcome == "ok" and not forced and self.sticky_hold_s > 0:
            self._start_hold(lease)
        self._notify(lease, outcome, forced)

    def _notify(self, lease: Lease, outcome: str, forced: bool) -> None:
        for fn in self._release_listeners:
            try:
                fn(lease, outcome, forced)
            except Exception:  # a listener must never break the release path
                logger.exception("release listener failed")

    def _watchdog(self, lease: Lease) -> None:
        if lease.released:
            return
        logger.error(
            "watchdog: force-releasing slot held by %s (%s) on %s for >%.1fs (request %s)",
            lease.client_ip,
            lease.client_name,
            lease.endpoint,
            self.max_duration_s,
            lease.id,
        )
        self.metrics.watchdog_force_releases += 1
        self._release(lease, "watchdog", forced=True)

    def retry_hint_ms(self) -> int | None:
        """Hint for the current holder (rolling average minus elapsed), None if no holder."""
        holder = self._holder
        if holder is None:
            return None
        return estimate_retry_hint_ms(self.durations, time.monotonic() - holder.started_mono)

    # -- read-only view (M5 status) ----------------------------------------
    def snapshot(self, client_ip: str | None = None) -> dict[str, Any]:
        """Read-only view. With ``client_ip`` the hold owner sees it as not busy (bypass)."""
        holder = self._holder
        hold = self._active_hold()
        reason = self._blocking_reason(client_ip if client_ip is not None else "")
        sticky = None
        if hold is not None:
            remaining = max(0, int((hold.expires_mono - time.monotonic()) * 1000))
            sticky = {
                "client_ip": hold.client_ip,
                "client_name": hold.client_name,
                "expires_at": hold.expires_wall.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "remaining_ms": remaining,
                "expires_in_ms": remaining,
                "owner": client_ip is not None and client_ip == hold.client_ip,
            }
        if holder is not None:
            hint: int | None = self.retry_hint_ms()
        elif reason == REASON_HELD and sticky is not None:
            hint = sticky["remaining_ms"]
        else:
            hint = None
        return {
            "busy": reason is not None,
            "busy_reason": reason,
            "current_request": holder.info() if holder is not None else None,
            "retry_hint_ms": hint,
            "sticky_hold": sticky,
        }
