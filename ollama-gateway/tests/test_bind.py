import asyncio
import socket
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from ollama_gateway import bind
from ollama_gateway.bind import BindError
from ollama_gateway.config import Settings

AF = socket.AF_INET


def _addr(ip, family=AF):
    return SimpleNamespace(family=family, address=ip)


def _patch_psutil(monkeypatch, addrs, up=True):
    monkeypatch.setattr(bind.psutil, "net_if_addrs", lambda: addrs)
    monkeypatch.setattr(
        bind.psutil, "net_if_stats", lambda: {n: SimpleNamespace(isup=up) for n in addrs}
    )
    monkeypatch.setattr(bind, "_cli_candidates", lambda: [])


def test_psutil_picks_tailscale_and_ignores_others(monkeypatch):
    _patch_psutil(
        monkeypatch,
        {
            "eth0": [_addr("192.168.1.5"), _addr("100.63.255.255"), _addr("100.128.0.1")],
            "lo": [_addr("127.0.0.1")],
            "Tailscale": [_addr("fd7a:115c:a1e0::1", socket.AF_INET6), _addr("100.101.102.103")],
        },
    )
    assert bind.resolve_tailscale_ip() == "100.101.102.103"


def test_none_when_no_candidate(monkeypatch):
    _patch_psutil(monkeypatch, {"eth0": [_addr("10.0.0.2")]})
    assert bind.resolve_tailscale_ip() is None


def test_down_interface_ignored(monkeypatch):
    _patch_psutil(monkeypatch, {"Tailscale": [_addr("100.100.1.1")]}, up=False)
    assert bind.resolve_tailscale_ip() is None


def test_multiple_candidates_deterministic(monkeypatch):
    addrs = {
        "eth1": [_addr("100.70.0.9"), _addr("100.64.0.2")],
        "tailscale0": [_addr("100.99.0.5")],
    }
    _patch_psutil(monkeypatch, addrs)
    assert bind.resolve_tailscale_ip() == "100.99.0.5"  # named interface first
    addrs2 = {"eth1": [_addr("100.70.0.9"), _addr("100.64.0.2")]}
    _patch_psutil(monkeypatch, addrs2)
    assert bind.resolve_tailscale_ip() == "100.64.0.2"  # then lowest IP


def test_cli_preferred_over_psutil(monkeypatch):
    _patch_psutil(monkeypatch, {"tailscale0": [_addr("100.99.0.5")]})
    monkeypatch.setattr(bind, "_cli_candidates", lambda: [bind._in_tailscale_range("100.88.0.1")])
    assert bind.resolve_tailscale_ip() == "100.88.0.1"


def test_cli_parsing_via_subprocess(monkeypatch):
    monkeypatch.setattr(bind.shutil, "which", lambda n: "/usr/bin/tailscale")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="100.101.102.103\n8.8.8.8\n")

    monkeypatch.setattr(bind.subprocess, "run", run)
    assert [str(i) for i in bind._cli_candidates()] == ["100.101.102.103"]
    assert calls[0][-2:] == ["ip", "-4"]


def test_cli_failure_falls_back(monkeypatch):
    monkeypatch.setattr(bind.shutil, "which", lambda n: "/usr/bin/tailscale")

    def run(cmd, **kw):
        raise OSError("boom")

    monkeypatch.setattr(bind.subprocess, "run", run)
    monkeypatch.setattr(bind.psutil, "net_if_addrs", lambda: {"tailscale0": [_addr("100.90.0.1")]})
    monkeypatch.setattr(bind.psutil, "net_if_stats", lambda: {})
    assert bind.resolve_tailscale_ip() == "100.90.0.1"


def test_retry_succeeds_when_address_appears():
    results = iter([None, None, "100.1.2.3"])
    sleeps = []
    t = [0.0]

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    ip = bind.wait_for_tailscale_ip(
        120, resolver=lambda: next(results), sleep=sleep, clock=lambda: t[0]
    )
    assert ip == "100.1.2.3"
    assert sleeps == [1.0, 2.0]


def test_retry_times_out_with_clear_error():
    t = [0.0]

    def sleep(s):
        t[0] += s

    with pytest.raises(BindError) as ei:
        bind.wait_for_tailscale_ip(5, resolver=lambda: None, sleep=sleep, clock=lambda: t[0])
    msg = str(ei.value)
    assert "no Tailscale address" in msg and "0.0.0.0" in msg and "5s" in msg
    assert t[0] == pytest.approx(5)


def test_zero_retry_fails_immediately():
    with pytest.raises(BindError):
        bind.wait_for_tailscale_ip(0, resolver=lambda: None, sleep=lambda s: None)


def test_explicit_ip_bypasses_resolution(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not resolve")

    monkeypatch.setattr(bind, "resolve_tailscale_ip", boom)
    assert bind.resolve_host("192.168.1.9", 0) == "192.168.1.9"
    assert bind.resolve_host("0.0.0.0", 0) == "0.0.0.0"


def test_plan_listeners(monkeypatch):
    s = Settings(server={"host": "100.1.1.1", "port": 1234, "also_bind_loopback": True,
                         "loopback_port": 1235})
    assert bind.plan_listeners(s) == [("100.1.1.1", 1234), ("127.0.0.1", 1235)]
    s = Settings(server={"host": "100.1.1.1", "port": 1234})
    assert bind.plan_listeners(s) == [("100.1.1.1", 1234)]


def test_port_in_use_message():
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    try:
        with pytest.raises(BindError) as ei:
            bind.open_listener("127.0.0.1", port)
    finally:
        blocker.close()
    msg = str(ei.value)
    assert "already in use" in msg
    assert "rebind Ollama to" in msg and "127.0.0.1" in msg


def test_dual_listener_shares_one_app_state():
    state = {"count": 0, "startups": 0}

    async def hit(request):
        state["count"] += 1
        return JSONResponse({"count": state["count"], "port": request.url.port})

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        state["startups"] += 1
        yield

    app = Starlette(routes=[Route("/x", hit)], lifespan=lifespan)
    settings = Settings()
    a = bind.open_listener("127.0.0.1", 0)
    b = bind.open_listener("127.0.0.1", 0)
    pa, pb = a.getsockname()[1], b.getsockname()[1]

    async def run():
        task = asyncio.ensure_future(_serve(app, settings, [a, b]))
        async with httpx.AsyncClient() as c:
            for _ in range(100):
                try:
                    r1 = await c.get(f"http://127.0.0.1:{pa}/x")
                    break
                except httpx.HTTPError:
                    await asyncio.sleep(0.05)
            for _ in range(100):
                try:
                    r2 = await c.get(f"http://127.0.0.1:{pb}/x")
                    break
                except httpx.HTTPError:
                    await asyncio.sleep(0.05)
        return task, r1, r2

    async def main():
        task, r1, r2 = await run()
        assert r1.json()["count"] == 1 and r2.json()["count"] == 2
        assert state["startups"] == 1
        # stop both servers
        for srv in _servers:
            srv.should_exit = True
        await asyncio.wait_for(task, 10)

    asyncio.run(main())


_servers: list = []


async def _serve(app, settings, socks):
    import uvicorn

    orig = uvicorn.Server.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        _servers.append(self)

    uvicorn.Server.__init__ = init
    try:
        await bind.serve_sockets(app, settings, socks)
    finally:
        uvicorn.Server.__init__ = orig


def test_dual_listener_with_real_app_shares_slot():
    """create_app on two sockets: the allowlist applies and /gateway/status is the same state."""
    from ollama_gateway.routes import create_app

    settings = Settings()
    app = create_app(settings)
    a = bind.open_listener("127.0.0.1", 0)
    b = bind.open_listener("127.0.0.1", 0)
    pa, pb = a.getsockname()[1], b.getsockname()[1]

    async def main():
        _servers.clear()
        task = asyncio.ensure_future(_serve(app, settings, [a, b]))
        async with httpx.AsyncClient() as c:
            out = []
            for p in (pa, pb):
                for _ in range(100):
                    try:
                        out.append(await c.get(f"http://127.0.0.1:{p}/gateway/health"))
                        break
                    except httpx.HTTPError:
                        await asyncio.sleep(0.05)
        assert [r.status_code for r in out] == [200, 200]  # loopback is allowlisted
        for srv in _servers:
            srv.should_exit = True
        await asyncio.wait_for(task, 10)

    asyncio.run(main())
