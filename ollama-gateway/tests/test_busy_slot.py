"""M4: busy slot, BUSY rejection, release paths, watchdog, SDK retry behaviour."""

import asyncio
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from fake_ollama import FakeOllama, ServerThread
from ollama_gateway.config import Settings
from ollama_gateway.routes import create_app
from ollama_gateway.slot import BusySlot


def wait_until(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class CountingApp:
    """ASGI wrapper counting HTTP requests per path (for SDK retry check)."""

    def __init__(self, inner):
        self.inner = inner
        self.counts: dict[str, int] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            self.counts[scope["path"]] = self.counts.get(scope["path"], 0) + 1
        await self.inner(scope, receive, send)


@pytest.fixture
def fake():
    f = FakeOllama()
    srv = ServerThread(f.app).start()
    f.srv = srv
    yield f
    srv.stop()


@pytest.fixture
def make_gw():
    started = []

    def make(upstream_url, **overrides):
        up = {"base_url": upstream_url, **overrides.pop("upstream", {})}
        settings = Settings(upstream=up, **overrides)
        app = create_app(settings)
        counter = CountingApp(app)
        srv = ServerThread(counter).start()
        srv.app = app
        srv.counter = counter
        started.append(srv)
        return srv

    yield make
    for s in started:
        s.stop()


def hold_busy(gw, path="/api/chat"):
    """Occupy the slot with a long streaming request in a background thread."""
    release = threading.Event()

    def run():
        try:
            with httpx.stream("POST", gw.url + path, json={"model": "m"}, timeout=30) as r:
                for _ in r.iter_raw():
                    if release.is_set():
                        break
        except httpx.HTTPError:
            pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert wait_until(lambda: gw.app.state.slot.is_busy)
    return release, t


# ---------------------------------------------------------------- race
def test_race_exactly_one_wins(fake, make_gw):
    fake.chunks, fake.delay = 5, 0.4  # ~2s upstream
    gw = make_gw(fake.srv.url)
    n = 10
    barrier = threading.Barrier(n)

    def call(_):
        with httpx.Client(timeout=30) as c:
            barrier.wait()
            t0 = time.monotonic()
            with c.stream("POST", gw.url + "/api/chat", json={"model": "m"}) as r:
                status = r.status_code
                t_headers = time.monotonic() - t0
                r.read()
            return status, t_headers, time.monotonic() - t0

    with ThreadPoolExecutor(n) as ex:
        results = list(ex.map(call, range(n)))
    ok = [r for r in results if r[0] == 200]
    busy = [r for r in results if r[0] == 423]
    assert len(ok) == 1 and len(busy) == n - 1
    assert max(r[2] for r in busy) < 0.5, [r[2] for r in busy]
    assert ok[0][2] > 1.5
    assert len(fake.requests) == 1
    assert wait_until(lambda: not gw.app.state.slot.is_busy)


# ---------------------------------------------------------------- shapes
def test_busy_shape_ollama(fake, make_gw):
    gw = make_gw(fake.srv.url)
    release, t = hold_busy(gw)
    r = httpx.post(gw.url + "/api/chat", json={"model": "m"})
    release.set()
    assert r.status_code == 423
    h = r.headers
    assert h["x-gateway-state"] == "BUSY"
    assert h["x-gateway-busy-reason"] == "inference"
    assert h["x-should-retry"] == "false"
    assert h["cache-control"] == "no-store"
    assert h["x-gateway-retry-hint-ms"].isdigit()
    assert "retry-after" not in h
    body = r.json()
    assert body["code"] == "LOCAL_MODEL_BUSY"
    assert body["state"] == "BUSY"
    assert body["busy_reason"] == "inference"
    assert body["retry_hint_ms"] == int(h["x-gateway-retry-hint-ms"])
    assert "LOCAL_MODEL_BUSY" in body["error"]
    assert len(fake.requests) == 1  # only the holder reached upstream


def test_busy_shape_openai(fake, make_gw):
    gw = make_gw(fake.srv.url)
    release, t = hold_busy(gw)
    r = httpx.post(gw.url + "/v1/chat/completions", json={"model": "m"})
    release.set()
    assert r.status_code == 423
    assert r.headers["x-gateway-state"] == "BUSY"
    assert r.headers["x-should-retry"] == "false"
    assert "retry-after" not in r.headers
    body = r.json()
    assert body["error"]["type"] == "local_model_busy"
    assert body["error"]["code"] == "LOCAL_MODEL_BUSY"
    assert body["error"]["param"] is None
    assert "LOCAL_MODEL_BUSY" in body["error"]["message"]
    assert body["gateway"]["state"] == "BUSY"
    assert body["gateway"]["busy_reason"] == "inference"
    assert isinstance(body["gateway"]["retry_hint_ms"], int)


def test_busy_config_status_and_header_off(fake, make_gw):
    gw = make_gw(fake.srv.url, busy={"reject_status": 503, "send_should_retry_false": False})
    release, t = hold_busy(gw)
    r = httpx.post(gw.url + "/api/chat", json={})
    release.set()
    assert r.status_code == 503
    assert "x-should-retry" not in r.headers
    assert "retry-after" not in r.headers


def test_metadata_unaffected_while_busy(fake, make_gw):
    gw = make_gw(fake.srv.url)
    release, t = hold_busy(gw)
    t0 = time.monotonic()
    r1 = httpx.get(gw.url + "/api/tags")
    r2 = httpx.post(gw.url + "/api/show", json={"model": "m"})
    r3 = httpx.get(gw.url + "/")
    elapsed = time.monotonic() - t0
    release.set()
    assert (r1.status_code, r2.status_code, r3.status_code) == (200, 201, 200)
    assert elapsed < 1.0
    # metadata never took the slot: still held by the single inference only
    assert gw.app.state.slot.snapshot()["current_request"]["endpoint"] == "/api/chat"


# ---------------------------------------------------------------- release paths
def test_release_after_normal_completion(fake, make_gw):
    fake.chunks, fake.delay = 2, 0.02
    gw = make_gw(fake.srv.url)
    r = httpx.post(gw.url + "/api/chat", json={"model": "m"})
    assert r.status_code == 200
    assert wait_until(lambda: not gw.app.state.slot.is_busy)
    assert httpx.post(gw.url + "/api/chat", json={"model": "m"}).status_code == 200


def test_release_after_client_disconnect(fake, make_gw):
    fake.chunks, fake.delay = 50, 0.2
    gw = make_gw(fake.srv.url)
    with httpx.stream("POST", gw.url + "/api/chat", json={"model": "m"}) as r:
        next(r.iter_raw())
        assert gw.app.state.slot.is_busy
    assert wait_until(lambda: not gw.app.state.slot.is_busy, 5)
    assert fake.disconnected.wait(5)
    assert httpx.post(gw.url + "/api/chat", json={"model": "m"}, timeout=1).status_code in (200, 423)


def test_release_after_upstream_connect_failure_502(make_gw):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here
    gw = make_gw(f"http://127.0.0.1:{port}")
    r = httpx.post(gw.url + "/api/chat", json={"model": "m"})
    assert r.status_code == 502
    assert r.headers["x-gateway-state"] == "UNKNOWN"
    assert r.json()["code"] == "LOCAL_MODEL_UNAVAILABLE"
    assert not gw.app.state.slot.is_busy
    # second request is a 502 again, not a stuck BUSY
    assert httpx.post(gw.url + "/api/chat", json={"model": "m"}).status_code == 502


def test_release_after_upstream_midstream_error(fake, make_gw):
    fake.chunks, fake.delay, fake.fail_after = 5, 0.02, 1
    gw = make_gw(fake.srv.url)
    try:
        httpx.post(gw.url + "/api/chat", json={"model": "m"})
    except httpx.HTTPError:
        pass
    assert wait_until(lambda: not gw.app.state.slot.is_busy)
    fake.fail_after = None
    assert httpx.post(gw.url + "/api/chat", json={"model": "m"}).status_code == 200


def test_release_after_upstream_timeout_504(fake, make_gw):
    fake.first_delay = 1.5
    gw = make_gw(fake.srv.url, upstream={"read_timeout_s": 0.3})
    r = httpx.post(gw.url + "/api/chat", json={"model": "m"}, timeout=10)
    assert r.status_code == 504
    assert not gw.app.state.slot.is_busy
    fake.first_delay = 0
    assert httpx.post(gw.url + "/api/chat", json={"model": "m"}).status_code == 200


# ---------------------------------------------------------------- watchdog
def test_watchdog_force_release_end_to_end(fake, make_gw, caplog):
    fake.chunks, fake.delay = 100, 0.2
    gw = make_gw(fake.srv.url, busy={"inference_max_duration_s": 0.3})
    with caplog.at_level("ERROR", logger="ollama_gateway.slot"):
        release, t = hold_busy(gw)
        assert wait_until(lambda: not gw.app.state.slot.is_busy, 3)
    release.set()
    assert any("watchdog" in m for m in caplog.messages)


async def test_slot_unit_watchdog_and_idempotent_release(caplog):
    slot = BusySlot(0.05, {"1.2.3.4": "laptop"})
    lease = slot.try_acquire("1.2.3.4", "/api/chat", model="m", stream=True)
    assert lease is not None and lease.client_name == "laptop"
    assert slot.try_acquire("5.6.7.8", "/api/chat") is None
    snap = slot.snapshot()
    assert snap["busy"] and snap["current_request"]["client_ip"] == "1.2.3.4"
    assert snap["current_request"]["endpoint"] == "/api/chat"
    with caplog.at_level("ERROR", logger="ollama_gateway.slot"):
        await asyncio.sleep(0.15)
    assert not slot.is_busy and lease.released
    assert any("watchdog" in m for m in caplog.messages)
    assert lease.release("ok") is False  # late release is a no-op
    new = slot.try_acquire("5.6.7.8", "/x")
    assert new is not None
    assert lease.release("ok") is False
    assert slot.is_busy  # stale lease must not free the new holder
    assert new.release() is True and new.release() is False
    assert slot.snapshot() == {
        "busy": False,
        "busy_reason": None,
        "current_request": None,
        "retry_hint_ms": None,
        "sticky_hold": None,
    }


async def test_slot_try_acquire_atomic_in_loop():
    slot = BusySlot(60)

    async def grab():
        return slot.try_acquire("1.1.1.1", "/api/chat")

    got = await asyncio.gather(*(grab() for _ in range(50)))
    assert sum(g is not None for g in got) == 1
    for g in got:
        if g:
            g.release()


# ---------------------------------------------------------------- SDK
def test_openai_sdk_does_not_retry_on_busy(fake, make_gw):
    openai = pytest.importorskip("openai")
    gw = make_gw(fake.srv.url)
    release, t = hold_busy(gw, "/v1/chat/completions")
    gw.counter.counts.clear()
    client = openai.OpenAI(base_url=gw.url + "/v1", api_key="x")  # default max_retries=2
    t0 = time.monotonic()
    with pytest.raises(openai.APIStatusError) as ei:
        client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
    elapsed = time.monotonic() - t0
    release.set()
    assert ei.value.status_code == 423
    assert ei.value.code == "LOCAL_MODEL_BUSY"
    assert gw.counter.counts.get("/v1/chat/completions") == 1
    assert elapsed < 1.0
