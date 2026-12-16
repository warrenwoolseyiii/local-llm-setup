"""Bind resolution and server startup (PLAN.md D7, M8).

* ``resolve_tailscale_ip`` finds this host's Tailscale IPv4 address (CLI first, then psutil).
* ``wait_for_tailscale_ip`` retries for ``server.bind_retry_s`` and never falls back to 0.0.0.0.
* ``open_listener`` pre-binds a socket so port conflicts are reported with a clear message.
* ``serve`` runs the primary listener and the optional loopback listener as two
  ``uvicorn.Server`` instances on one event loop, sharing one ASGI app (one slot, one tracker).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import ipaddress
import logging
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable

import psutil
import uvicorn

from ollama_gateway.config import Settings

logger = logging.getLogger("ollama_gateway.bind")

TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_NAME_HINTS = ("tailscale", "utun")
_CLI_FALLBACK_PATHS = (
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    r"C:\Program Files\Tailscale\tailscale.exe",
)


class BindError(RuntimeError):
    """Startup bind failure; the message is shown to the operator as-is."""


def _in_tailscale_range(text: str) -> ipaddress.IPv4Address | None:
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv4Address) and ip in TAILSCALE_V4:
        return ip
    return None


def _cli_candidates() -> list[ipaddress.IPv4Address]:
    exe = shutil.which("tailscale")
    exes = [exe] if exe else [p for p in _CLI_FALLBACK_PATHS]
    for path in exes:
        try:
            proc = subprocess.run(
                [path, "ip", "-4"], capture_output=True, text=True, timeout=5, check=False
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        found = [ip for line in proc.stdout.splitlines() if (ip := _in_tailscale_range(line))]
        if found:
            return found
    return []


def _psutil_candidates() -> list[ipaddress.IPv4Address]:
    try:
        addrs = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001 - platform quirks must not crash startup
        return []
    try:
        stats = psutil.net_if_stats()
    except Exception:  # noqa: BLE001
        stats = {}
    ranked: list[tuple[int, ipaddress.IPv4Address]] = []
    for name, entries in addrs.items():
        st = stats.get(name)
        if st is not None and not st.isup:
            continue
        hinted = any(h in name.lower() for h in _NAME_HINTS)
        for entry in entries:
            if entry.family != socket.AF_INET:
                continue
            ip = _in_tailscale_range(entry.address)
            if ip is not None:
                ranked.append((0 if hinted else 1, ip))
    # Deterministic: interfaces named like Tailscale first, then numerically lowest IP.
    ranked.sort(key=lambda t: (t[0], int(t[1])))
    return [ip for _, ip in ranked]


def resolve_tailscale_ip() -> str | None:
    """Return this host's Tailscale IPv4 address, or None if there is none yet.

    Order: ``tailscale ip -4`` (authoritative), then psutil interface scan for an address in
    100.64.0.0/10. Only addresses in that range are accepted. With several candidates the
    first is used (CLI order; psutil: Tailscale-named interface first, then lowest IP) and
    the choice is logged.
    """
    for source, finder in (("tailscale CLI", _cli_candidates), ("interface scan", _psutil_candidates)):
        cands = finder()
        if cands:
            if len(cands) > 1:
                logger.warning(
                    "multiple Tailscale addresses via %s (%s); using %s",
                    source,
                    ", ".join(str(c) for c in cands),
                    cands[0],
                )
            return str(cands[0])
    return None


def wait_for_tailscale_ip(
    retry_s: float,
    *,
    resolver: Callable[[], str | None] = resolve_tailscale_ip,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Resolve the Tailscale IP, retrying with backoff (1s doubling, max 10s) for ``retry_s``."""
    deadline = clock() + retry_s
    delay = 1.0
    attempt = 0
    while True:
        attempt += 1
        ip = resolver()
        if ip:
            if attempt > 1:
                logger.info("Tailscale address %s became available (attempt %d)", ip, attempt)
            return ip
        remaining = deadline - clock()
        if remaining <= 0:
            raise BindError(
                f"no Tailscale address (100.64.0.0/10) found after {retry_s:g}s "
                "(server.host=tailscale). Is Tailscale installed, running and logged in? "
                "Refusing to fall back to 0.0.0.0; set server.host to an explicit IP if intended."
            )
        if attempt == 1:
            logger.warning("no Tailscale address yet; retrying for up to %gs", retry_s)
        wait = min(delay, 10.0, remaining)
        sleep(wait)
        delay = min(delay * 2, 10.0)


def resolve_host(host: str, retry_s: float, **kw) -> str:
    """``tailscale`` is resolved (with retry); any explicit IP/host bypasses resolution."""
    if host.strip().lower() == "tailscale":
        return wait_for_tailscale_ip(retry_s, **kw)
    return host


def open_listener(host: str, port: int) -> socket.socket:
    """Bind and listen on host:port, converting failures into a clear ``BindError``."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            # On Windows SO_REUSEADDR would allow hijacking a port; leave it off there.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(2048)
        sock.set_inheritable(True)
        sock.setblocking(False)
    except OSError as exc:
        sock.close()
        in_use = exc.errno in (errno.EADDRINUSE, 10048) or getattr(exc, "winerror", None) == 10048
        if in_use:
            raise BindError(
                f"cannot bind {host}:{port}: address already in use. If Ollama is still bound "
                f"to this address/port (e.g. OLLAMA_HOST=0.0.0.0:11434), rebind Ollama to "
                f"127.0.0.1 (OLLAMA_HOST=127.0.0.1:11434) and remove any "
                f"'tailscale serve --tcp=11434' forwarder, then restart. "
                f"Otherwise change server.port."
            ) from exc
        raise BindError(f"cannot bind {host}:{port}: {exc}") from exc
    return sock


class _LifespanShield:
    """ASGI wrapper for the secondary server: answers lifespan itself so the shared app's
    lifespan (slot, tracker, proxy client) runs exactly once, under the primary server."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return


class _SecondaryServer(uvicorn.Server):
    def capture_signals(self):  # signals are handled by the primary server
        return contextlib.nullcontext()


def _config(app, settings: Settings) -> uvicorn.Config:
    return uvicorn.Config(
        app,
        workers=1,
        proxy_headers=False,
        access_log=False,  # the gateway writes its own access record (M9)
        http="h11",
        log_level=settings.logging.level.lower(),
    )


def plan_listeners(settings: Settings, **kw) -> list[tuple[str, int]]:
    """Resolve the (host, port) listeners: primary first, optional loopback second."""
    s = settings.server
    host = resolve_host(s.host, s.bind_retry_s, **kw)
    if host == "0.0.0.0":
        logger.warning("binding 0.0.0.0: only the IP allowlist protects the gateway")
    listeners = [(host, s.port)]
    if s.also_bind_loopback:
        if host in ("127.0.0.1", "localhost") and s.loopback_port == s.port:
            raise BindError(
                f"server.loopback_port ({s.loopback_port}) equals server.port on 127.0.0.1"
            )
        listeners.append(("127.0.0.1", s.loopback_port))
    return listeners


async def serve_sockets(app, settings: Settings, socks: list[socket.socket]) -> None:
    """Serve ``app`` on the already-bound sockets (first = primary) in this event loop."""
    primary = uvicorn.Server(_config(app, settings))
    secondary = (
        _SecondaryServer(_config(_LifespanShield(app), settings)) if len(socks) > 1 else None
    )
    if secondary is not None:
        orig_exit = primary.handle_exit

        def handle_exit(sig, frame):
            secondary.should_exit = True
            orig_exit(sig, frame)

        primary.handle_exit = handle_exit  # type: ignore[method-assign]

    async def run_secondary():
        assert secondary is not None
        while not primary.started:  # wait for the shared lifespan startup
            if primary.should_exit or primary_task.done():
                return
            await asyncio.sleep(0.01)
        await secondary.serve(sockets=[socks[1]])

    primary_task = asyncio.ensure_future(primary.serve(sockets=[socks[0]]))
    tasks = [primary_task]
    if secondary is not None:
        tasks.append(asyncio.ensure_future(run_secondary()))
    try:
        # When any listener ends (or fails), stop the other one.
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if secondary is not None:
            secondary.should_exit = True
        primary.should_exit = True
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException) and not isinstance(r, asyncio.CancelledError):
                raise r
    finally:
        for s in socks:
            s.close()


def serve(app, settings: Settings) -> None:
    """Resolve addresses, bind with clear errors, and run until shutdown."""
    listeners = plan_listeners(settings)
    socks: list[socket.socket] = []
    try:
        for host, port in listeners:
            socks.append(open_listener(host, port))
            logger.info("listening on %s:%d", host, port)
    except BindError:
        for s in socks:
            s.close()
        raise
    asyncio.run(serve_sockets(app, settings, socks))
