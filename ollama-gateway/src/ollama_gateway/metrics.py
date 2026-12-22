"""In-memory counters (PLAN.md M9). Cheap, synchronous, never blocks.

Exposed as the ``counters`` block of ``/gateway/status``. Counters reset on restart.
"""

from __future__ import annotations

from typing import Any

# Outcomes that mean "Ollama misbehaved" (counted in ``upstream_errors``).
UPSTREAM_ERROR_OUTCOMES = frozenset({"upstream_unavailable", "timeout", "error"})


class Metrics:
    def __init__(self) -> None:
        self.requests_total = 0
        self.by_outcome: dict[str, int] = {}
        self.by_route_class: dict[str, int] = {}
        self.rejected_busy_by_reason: dict[str, int] = {}
        self.served = 0  # inference requests that finished ok
        self.swaps = 0  # allowed model swaps
        self.swap_denied = 0
        self.sticky_hits = 0  # hold owner re-acquired during its hold
        self.upstream_errors = 0
        self.watchdog_force_releases = 0
        self.hold_starts = 0
        self.hold_expiries = 0

    def record_request(
        self, *, outcome: str, route_class: str, busy_reason: str | None = None
    ) -> None:
        self.requests_total += 1
        self.by_outcome[outcome] = self.by_outcome.get(outcome, 0) + 1
        self.by_route_class[route_class] = self.by_route_class.get(route_class, 0) + 1
        if outcome == "rejected_busy":
            reason = busy_reason or "inference"
            self.rejected_busy_by_reason[reason] = self.rejected_busy_by_reason.get(reason, 0) + 1
        elif outcome == "rejected_swap":
            self.swap_denied += 1
        elif outcome == "ok" and route_class == "inference":
            self.served += 1
        if outcome in UPSTREAM_ERROR_OUTCOMES:
            self.upstream_errors += 1

    def snapshot(self) -> dict[str, Any]:
        return {
            "requests_total": self.requests_total,
            "by_outcome": dict(self.by_outcome),
            "by_route_class": dict(self.by_route_class),
            "served": self.served,
            "rejected_busy": self.by_outcome.get("rejected_busy", 0),
            "rejected_busy_by_reason": dict(self.rejected_busy_by_reason),
            "swaps": self.swaps,
            "swap_denied": self.swap_denied,
            "sticky_hits": self.sticky_hits,
            "upstream_errors": self.upstream_errors,
            "watchdog_force_releases": self.watchdog_force_releases,
            "hold_starts": self.hold_starts,
            "hold_expiries": self.hold_expiries,
        }
