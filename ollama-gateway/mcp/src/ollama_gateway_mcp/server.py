"""FastMCP stdio server ``ollama-gateway-status`` with one read-only tool.

The tool never raises: every failure maps to ``state=UNKNOWN, available=false,
source="fallback"`` with a short error string.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

SERVER_NAME = "ollama-gateway-status"
MAX_TIMEOUT_S = 2.0
DEFAULT_TIMEOUT_S = 2.0
VALID_STATES = {"IDLE", "COLD", "BUSY", "UNKNOWN"}

# Test hook: an httpx transport (e.g. httpx.MockTransport). None = real network.
_TRANSPORT: httpx.AsyncBaseTransport | None = None


def resolve_timeout(raw: str | None) -> float:
    """Parse OLLAMA_GW_STATUS_TIMEOUT_S; default 2, invalid -> 2, capped at 2."""
    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_S
    if not (value > 0):  # also rejects NaN
        return DEFAULT_TIMEOUT_S
    return min(value, MAX_TIMEOUT_S)


def _fallback(error: str) -> dict[str, Any]:
    return {
        "state": "UNKNOWN",
        "available": False,
        "busy_reason": None,
        "loaded_model": None,
        "cache_age_ms": None,
        "source": "fallback",
        "error": error[:300],
    }


def _parse(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        return _fallback("invalid response: not a JSON object")
    state = body.get("state")
    available = body.get("available")
    if not isinstance(state, str) or state.upper() not in VALID_STATES:
        return _fallback(f"invalid response: bad or missing state ({state!r})")
    if not isinstance(available, bool):
        return _fallback("invalid response: bad or missing available")
    upstream = body.get("upstream")
    cache_age = upstream.get("cache_age_ms") if isinstance(upstream, dict) else None
    if isinstance(cache_age, bool) or not isinstance(cache_age, (int, float)):
        cache_age = None
    busy_reason = body.get("busy_reason")
    loaded = body.get("loaded_model")
    return {
        "state": state.upper(),
        "available": available,
        "busy_reason": busy_reason if isinstance(busy_reason, str) else None,
        "loaded_model": loaded if isinstance(loaded, str) else None,
        "cache_age_ms": cache_age,
        "source": "gateway",
        "error": None,
    }


async def fetch_status(
    url: str | None,
    api_key: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    cold_is_available: bool | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Query the gateway status endpoint. Never raises."""
    try:
        if not url:
            return _fallback("not configured")
        timeout_s = min(max(float(timeout_s), 0.001), MAX_TIMEOUT_S)
        params = {}
        if cold_is_available is True:
            params["cold"] = "available"
        elif cold_is_available is False:
            params["cold"] = "unavailable"
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with asyncio.timeout(timeout_s):  # whole-call deadline
            async with httpx.AsyncClient(
                timeout=timeout_s, transport=transport, follow_redirects=False
            ) as client:
                resp = await client.get(url, params=params, headers=headers)
        if resp.status_code != 200:
            return _fallback(f"gateway returned HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError:
            return _fallback("invalid response: bad JSON")
        return _parse(body)
    except TimeoutError:
        return _fallback(f"timeout after {timeout_s}s")
    except httpx.TimeoutException:
        return _fallback(f"timeout after {timeout_s}s")
    except httpx.HTTPError as exc:
        return _fallback(f"connection error: {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 - tool must never raise
        return _fallback(f"unexpected error: {type(exc).__name__}")


mcp = FastMCP(SERVER_NAME)


@mcp.tool(
    annotations=ToolAnnotations(
        title="Local model status",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def local_model_status(cold_is_available: bool | None = None) -> dict:
    """Report whether the local Ollama model (behind ollama-gateway) can take work now.

    Routing rule: if `available` is true, delegate the chunk to the local worker
    (qwen-worker); otherwise (BUSY, UNKNOWN, or available false) delegate to
    cloud-worker. Never wait or retry locally. If `state` is COLD the model is
    not loaded: expect a model-load delay (tens of seconds) before the first token.

    Args:
        cold_is_available: omit to use the gateway default. true treats COLD as
            available; false treats COLD as unavailable (latency-sensitive chunks).

    Returns: {state: IDLE|COLD|BUSY|UNKNOWN, available, busy_reason, loaded_model,
    cache_age_ms, source: "gateway"|"fallback", error}. Any failure to reach the
    gateway returns state UNKNOWN, available false, source "fallback".
    """
    try:
        return await fetch_status(
            os.environ.get("OLLAMA_GW_STATUS_URL"),
            os.environ.get("OLLAMA_GW_API_KEY") or None,
            resolve_timeout(os.environ.get("OLLAMA_GW_STATUS_TIMEOUT_S")),
            cold_is_available,
            transport=_TRANSPORT,
        )
    except Exception as exc:  # noqa: BLE001
        return _fallback(f"unexpected error: {type(exc).__name__}")


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
