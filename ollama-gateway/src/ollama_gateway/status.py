"""StatusTracker: background ps poller, cache, state derivation (M5); swap detection is M7.

``/gateway/status`` only reads in-memory state (:meth:`StatusTracker.view`); it never
awaits the slot or Ollama. A background task polls ``/api/ps`` and is woken (without
blocking) after every slot release. Precedence: BUSY > UNKNOWN > COLD > IDLE.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx

from ollama_gateway import __version__
from ollama_gateway.config import GatewayState, Settings
from ollama_gateway.slot import BusySlot

logger = logging.getLogger("ollama_gateway.status")


def derive_state(
    *,
    busy: bool,
    reachable: bool,
    cache_age_s: float | None,
    loaded_count: int,
    stale_after_s: float,
) -> GatewayState:
    """Pure state derivation. ``cache_age_s`` is None when no poll has ever succeeded."""
    if busy:
        return GatewayState.BUSY
    if not reachable or cache_age_s is None or cache_age_s > stale_after_s:
        return GatewayState.UNKNOWN
    if loaded_count == 0:
        return GatewayState.COLD
    return GatewayState.IDLE


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


class StatusTracker:
    def __init__(
        self,
        settings: Settings,
        proxy: Any,
        slot: BusySlot,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._cfg = settings.status
        self._proxy = proxy
        self._slot = slot
        self._clock = clock
        self._models: list[dict[str, Any]] = []
        self._reachable = False
        self._error: str | None = "no poll yet"
        self._last_ok_mono: float | None = None
        self._last_ok_wall: datetime | None = None
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        slot.add_release_listener(self._on_release)

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._task is None:
            self._wake = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="status-poller")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    @property
    def task(self) -> asyncio.Task | None:
        return self._task

    def request_refresh(self) -> None:
        """Non-blocking: wake the poller for an immediate re-poll."""
        if self._wake is not None:
            self._wake.set()

    def _on_release(self, lease: Any, outcome: str, forced: bool) -> None:
        self.request_refresh()

    # -- polling -----------------------------------------------------------
    async def poll_once(self) -> None:
        timeout = self._cfg.poll_timeout_s
        try:
            async with asyncio.timeout(timeout):
                resp = await self._proxy.client.get(
                    self._proxy.base_url + "/api/ps",
                    headers={"host": self._proxy.upstream_host},
                    timeout=httpx.Timeout(timeout),
                )
                resp.raise_for_status()
                data = resp.json()
            raw = data.get("models") or []
            models = [
                {
                    "name": m.get("name") or m.get("model"),
                    "size_vram": m.get("size_vram"),
                    "expires_at": m.get("expires_at"),
                }
                for m in raw
                if isinstance(m, dict)
            ]
        except TimeoutError:
            self._fail("timeout")
            return
        except Exception as exc:  # unreachable, HTTP error, bad JSON, ...
            self._fail(type(exc).__name__)
            return
        self._models = models
        self._reachable = True
        self._error = None
        self._last_ok_mono = self._clock()
        self._last_ok_wall = datetime.now(timezone.utc)

    def _fail(self, error: str) -> None:
        self._reachable = False
        self._error = error
        logger.debug("ps poll failed: %s", error)

    async def _run(self) -> None:
        assert self._wake is not None
        while True:
            self._wake.clear()  # before polling so a release during the poll is not lost
            if not self._slot.is_busy:  # state already known while BUSY; a hold still needs polls
                await self.poll_once()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._cfg.poll_interval_s)

    # -- read-only view ----------------------------------------------------
    def loaded_names(self) -> list[str] | None:
        """Normalized loaded model names from the cache; None if unknown (no/stale/failed poll)."""
        from ollama_gateway.models import normalize_model

        age = self.cache_age_s()
        if not self._reachable or age is None or age > self._cfg.stale_after_s:
            return None
        return [normalize_model(m["name"]) for m in self._models if m.get("name")]

    def cache_age_s(self) -> float | None:
        if self._last_ok_mono is None:
            return None
        return self._clock() - self._last_ok_mono

    def state(self, client_ip: str | None = None) -> GatewayState:
        # busy covers a running request or a sticky hold held by someone else; the hold
        # owner (client_ip match) is not busy, since its next call will succeed (D6).
        return derive_state(
            busy=self._slot.busy_reason(client_ip if client_ip is not None else "") is not None,
            reachable=self._reachable,
            cache_age_s=self.cache_age_s(),
            loaded_count=len(self._models),
            stale_after_s=self._cfg.stale_after_s,
        )

    def view(
        self, cold_override: bool | None = None, client_ip: str | None = None
    ) -> tuple[GatewayState, dict[str, Any]]:
        """In-memory status document (PLAN.md D6). Never awaits. Owner-aware for holds."""
        state = self.state(client_ip)
        states = set(self._cfg.available_states)
        if cold_override is True:
            states.add(GatewayState.COLD)
        elif cold_override is False:
            states.discard(GatewayState.COLD)
        cold_effective = GatewayState.COLD in states
        snap = self._slot.snapshot(client_ip)
        age = self.cache_age_s()
        models = list(self._models)
        body = {
            "state": state.value,
            "available": state in states,
            "busy_reason": snap["busy_reason"],
            "loaded_models": models,
            "loaded_model": models[0]["name"] if models else None,
            "current_request": snap["current_request"],
            "sticky_hold": snap.get("sticky_hold"),
            "retry_hint_ms": snap["retry_hint_ms"],
            "counters": self._slot.metrics.snapshot(),
            "upstream": {
                "reachable": self._reachable,
                "last_poll_at": _iso(self._last_ok_wall) if self._last_ok_wall else None,
                "cache_age_ms": int(age * 1000) if age is not None else None,
                "error": self._error,
            },
            "gateway": {
                "version": __version__,
                "cold_is_available": cold_effective,
                "reject_status": self.settings.busy.reject_status,
            },
        }
        return state, body
