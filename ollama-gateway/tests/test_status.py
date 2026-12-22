"""M5: status tracker, /gateway/status, /gateway/health, non-blocking guarantees."""

import asyncio
import socket
import threading
import time

import httpx
import pytest

from fake_ollama import FakeOllama, ServerThread
from ollama_gateway.config import GatewayState, Settings
from ollama_gateway.routes import create_app
from ollama_gateway.status import derive_state

FAST = {"poll_interval_s": 100, "poll_timeout_s": 0.3, "stale_after_s": 15}


def wait_until(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture
def fake_srv():
    f = FakeOllama()
    srv = ServerThread(f.app).start()
    f.srv_url = srv.url
    yield f
    srv.stop()


@pytest.fixture
def gw_factory(fake_srv):
    started = []

    def make(url=None, status=None, **kw):
        settings = Settings(upstream={"base_url": url or fake_srv.srv_url}, status={**FAST, **(status or {})}, **kw)
        srv = ServerThread(create_app(settings)).start()
        started.append(srv)
        return srv

    yield make
    for s in started:
        s.stop()


def status(gw, query=""):
    return httpx.get(gw.url + "/gateway/status" + query, timeout=3)


def wait_state(gw, state, timeout=5.0):
    return wait_until(lambda: status(gw).json()["state"] == state, timeout)


def free_port_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def hold_busy(gw):
    release = threading.Event()

    def run():
        try:
            with httpx.stream("POST", gw.url + "/api/chat", json={"model": "m"}, timeout=30) as r:
                for _ in r.iter_raw():
                    if release.is_set():
                        break
        except httpx.HTTPError:
            pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return release, t


# -- pure derivation ----------------------------------------------------------
def test_derive_precedence():
    kw = dict(stale_after_s=15)
    D = derive_state
    assert D(busy=True, reachable=False, cache_age_s=None, loaded_count=0, **kw) is GatewayState.BUSY
    assert D(busy=False, reachable=False, cache_age_s=1, loaded_count=1, **kw) is GatewayState.UNKNOWN
    assert D(busy=False, reachable=True, cache_age_s=None, loaded_count=1, **kw) is GatewayState.UNKNOWN
    assert D(busy=False, reachable=True, cache_age_s=16, loaded_count=1, **kw) is GatewayState.UNKNOWN
    assert D(busy=False, reachable=True, cache_age_s=1, loaded_count=0, **kw) is GatewayState.COLD
    assert D(busy=False, reachable=True, cache_age_s=1, loaded_count=2, **kw) is GatewayState.IDLE


# -- derived states via HTTP --------------------------------------------------
def test_cold(gw_factory):
    gw = gw_factory()
    assert wait_state(gw, "COLD")
    r = status(gw)
    assert r.status_code == 200
    assert r.headers["x-gateway-state"] == "COLD"
    assert r.headers["cache-control"] == "no-store"
    b = r.json()
    assert b["available"] is True and b["loaded_models"] == [] and b["loaded_model"] is None
    assert b["upstream"]["reachable"] is True and b["current_request"] is None


def test_idle_with_model(fake_srv, gw_factory):
    fake_srv.ps_models = ["qwen:latest"]
    gw = gw_factory()
    assert wait_state(gw, "IDLE")
    b = status(gw).json()
    assert b["loaded_model"] == "qwen:latest"
    assert b["loaded_models"][0]["size_vram"] == 1000
    assert b["available"] is True and b["busy_reason"] is None
    assert b["upstream"]["cache_age_ms"] is not None and b["upstream"]["last_poll_at"]
    assert b["gateway"] == {"version": "0.1.0", "cold_is_available": True, "reject_status": 423}


def test_unreachable_is_unknown(gw_factory):
    gw = gw_factory(url=free_port_url())
    assert wait_state(gw, "UNKNOWN")
    r = status(gw)
    b = r.json()
    assert r.status_code == 200 and r.headers["x-gateway-state"] == "UNKNOWN"
    assert b["available"] is False and b["upstream"]["reachable"] is False and b["upstream"]["error"]


def test_stale_cache_is_unknown(fake_srv, gw_factory):
    fake_srv.ps_models = ["m:latest"]
    gw = gw_factory(status={"stale_after_s": 0.3})
    assert wait_state(gw, "IDLE", 2)  # poll interval is 100s, so the cache just ages
    assert wait_state(gw, "UNKNOWN", 3)
    assert status(gw).json()["available"] is False


def test_before_first_poll_unknown(fake_srv, gw_factory):
    fake_srv.ps_hang = True
    gw = gw_factory()
    b = status(gw).json()
    assert b["state"] == "UNKNOWN" and b["upstream"]["cache_age_ms"] is None


# -- ?cold= override ----------------------------------------------------------
def test_cold_override(gw_factory):
    gw = gw_factory()
    assert wait_state(gw, "COLD")
    b = status(gw, "?cold=unavailable").json()
    assert b["state"] == "COLD" and b["available"] is False and b["gateway"]["cold_is_available"] is False
    assert status(gw, "?cold=available").json()["available"] is True
    assert status(gw, "?cold=bogus").json()["available"] is True


def test_cold_override_up_when_configured_off(gw_factory):
    gw = gw_factory(status={"cold_is_available": False})
    assert wait_state(gw, "COLD")
    assert status(gw).json()["available"] is False
    assert status(gw, "?cold=available").json()["available"] is True


# -- BUSY ---------------------------------------------------------------------
def test_busy_status_with_current_request(fake_srv, gw_factory):
    fake_srv.chunks, fake_srv.delay = 20, 0.2
    gw = gw_factory()
    assert wait_state(gw, "COLD")
    release, t = hold_busy(gw)
    assert wait_state(gw, "BUSY")
    t0 = time.perf_counter()
    r = status(gw)
    assert time.perf_counter() - t0 < 0.25
    b = r.json()
    assert r.headers["x-gateway-state"] == "BUSY"
    assert b["available"] is False and b["busy_reason"] == "inference"
    cr = b["current_request"]
    assert cr["endpoint"] == "/api/chat" and cr["client_ip"] == "127.0.0.1" and "elapsed_ms" in cr
    # BUSY wins even when the upstream is unreachable / stale
    assert b["retry_hint_ms"] == 45000
    release.set()
    t.join(5)


def test_busy_precedence_over_unknown(fake_srv, gw_factory):
    fake_srv.chunks, fake_srv.delay = 20, 0.2
    gw = gw_factory(status={"stale_after_s": 0.3})
    assert wait_state(gw, "COLD", 2)
    release, t = hold_busy(gw)
    assert wait_state(gw, "BUSY")
    time.sleep(0.5)  # cache is now stale
    assert status(gw).json()["state"] == "BUSY"
    release.set()
    t.join(5)


def test_repoll_after_release_flips_to_idle(fake_srv, gw_factory):
    fake_srv.chunks, fake_srv.delay = 3, 0.1
    gw = gw_factory()  # interval 100s: only the release can trigger a re-poll
    assert wait_state(gw, "COLD")
    release, t = hold_busy(gw)
    assert wait_state(gw, "BUSY")
    fake_srv.ps_models = ["m:latest"]
    t0 = time.time()
    assert wait_state(gw, "IDLE", 3)
    assert time.time() - t0 < 2.5
    t.join(5)


# -- never blocks -------------------------------------------------------------
def test_status_fast_while_ps_hangs(fake_srv, gw_factory):
    fake_srv.ps_hang = True
    gw = gw_factory()
    time.sleep(0.5)  # a poll is in flight / timed out
    for _ in range(5):
        t0 = time.perf_counter()
        r = status(gw)
        assert time.perf_counter() - t0 < 0.25
        assert r.json()["state"] == "UNKNOWN"


def test_status_fast_during_stream(fake_srv, gw_factory):
    fake_srv.chunks, fake_srv.delay = 20, 0.2
    fake_srv.ps_hang = True
    gw = gw_factory()
    release, t = hold_busy(gw)
    assert wait_state(gw, "BUSY")
    for _ in range(5):
        t0 = time.perf_counter()
        status(gw)
        assert time.perf_counter() - t0 < 0.25
    release.set()
    t.join(5)


def test_health(gw_factory):
    gw = gw_factory(url=free_port_url())  # independent of Ollama
    r = httpx.get(gw.url + "/gateway/health", timeout=3)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    b = r.json()
    assert b["status"] == "ok" and b["version"] == "0.1.0" and b["uptime_s"] >= 0


def test_unknown_gateway_path_404(gw_factory):
    gw = gw_factory()
    assert httpx.get(gw.url + "/gateway/nope", timeout=3).status_code == 404


def test_allowlist_applies_to_status(gw_factory):
    gw = gw_factory(security={"allowlist": ["10.0.0.0/8"]})
    r = httpx.get(gw.url + "/gateway/status", timeout=3)
    assert r.status_code == 403
    assert httpx.get(gw.url + "/gateway/health", timeout=3).status_code == 403


# -- lifespan -----------------------------------------------------------------
def test_lifespan_cancels_poller(fake_srv):
    settings = Settings(upstream={"base_url": fake_srv.srv_url}, status=FAST)
    app = create_app(settings)

    async def go():
        async with app.router.lifespan_context(app):
            task = app.state.status.task
            assert task is not None and not task.done()
        return task

    task = asyncio.run(go())
    assert task.done() and task.cancelled()
    assert app.state.status.task is None


# -- latency ------------------------------------------------------------------
def test_status_latency_p99(fake_srv):
    fake_srv.ps_models = ["m:latest"]
    settings = Settings(upstream={"base_url": fake_srv.srv_url}, status=FAST)
    app = create_app(settings)

    async def go():
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0.3)
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
            async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
                for _ in range(50):  # warm-up
                    await c.get("/gateway/status")
                samples = []
                for _ in range(1000):
                    t0 = time.perf_counter()
                    r = await c.get("/gateway/status")
                    samples.append((time.perf_counter() - t0) * 1000)
                    assert r.status_code == 200
                return samples

    samples = sorted(asyncio.run(go()))
    p99 = samples[int(len(samples) * 0.99) - 1]
    print(f"\nstatus in-process p50={samples[len(samples) // 2]:.3f}ms p99={p99:.3f}ms max={samples[-1]:.3f}ms")
    assert p99 < 25, f"p99 {p99:.2f}ms (plan target 5ms, CI-tolerant 25ms)"
