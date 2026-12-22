"""M9: access log, response headers, counters, dynamic retry_hint_ms."""

import json
import logging
import threading
import time

import httpx
import pytest

from fake_ollama import FakeOllama, ServerThread
from ollama_gateway.config import Settings
from ollama_gateway.logging_setup import JsonFormatter
from ollama_gateway.routes import create_app
from ollama_gateway.slot import (
    DEFAULT_RETRY_HINT_MS,
    RETRY_HINT_MAX_MS,
    RETRY_HINT_MIN_MS,
    estimate_retry_hint_ms,
)


def wait_until(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def access():
    h = Capture()
    lg = logging.getLogger("ollama_gateway.access")
    old = lg.level
    lg.setLevel(logging.INFO)
    lg.addHandler(h)
    yield h
    lg.removeHandler(h)
    lg.setLevel(old)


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
        settings = Settings(upstream={"base_url": upstream_url}, **overrides)
        app = create_app(settings)
        srv = ServerThread(app).start()
        srv.app = app
        started.append(srv)
        return srv

    yield make
    for s in started:
        s.stop()


def recs(h, path=None):
    out = [r.access for r in h.records if hasattr(r, "access")]
    return [r for r in out if path is None or r["path"] == path]


# ------------------------------------------------------------------ unit
def test_retry_hint_estimate_bounds():
    assert estimate_retry_hint_ms([], 5) == DEFAULT_RETRY_HINT_MS
    assert estimate_retry_hint_ms([20.0, 40.0], 10) == 20000  # avg 30s - 10s
    assert estimate_retry_hint_ms([20.0], 100) == RETRY_HINT_MIN_MS  # floor
    assert estimate_retry_hint_ms([9999.0], 0) == RETRY_HINT_MAX_MS  # ceiling


def test_json_formatter_includes_access_fields():
    rec = logging.LogRecord("ollama_gateway.access", logging.INFO, "", 0, "msg", None, None)
    rec.access = {"status": 200, "outcome": "ok"}
    data = json.loads(JsonFormatter().format(rec))
    assert data["status"] == 200 and data["outcome"] == "ok" and data["message"] == "msg"


# ------------------------------------------------------------------ access log
def test_success_and_stream_logged_once_after_finish(fake, make_gw, access):
    fake.chunks, fake.delay = 4, 0.2
    gw = make_gw(fake.srv.url, clients={"127.0.0.1": "local"})
    with httpx.stream("POST", gw.url + "/api/chat", json={"model": "m"}, timeout=30) as r:
        assert r.status_code == 200
        it = r.iter_raw()
        next(it)
        assert recs(access, "/api/chat") == []  # not logged mid-stream
        for _ in it:
            pass
        rid = r.headers["x-request-id"]
        assert r.headers["x-gateway-state"]
    assert wait_until(lambda: len(recs(access, "/api/chat")) == 1)
    time.sleep(0.2)
    (rec,) = recs(access, "/api/chat")
    assert rec["outcome"] == "ok" and rec["status"] == 200 and rec["method"] == "POST"
    assert rec["route_class"] == "inference" and rec["model"] == "m:latest"
    assert rec["client_ip"] == "127.0.0.1" and rec["client_name"] == "local"
    assert rec["request_id"] == rid and rec["bytes"] > 0
    assert rec["duration_ms"] >= 600 and rec["ttfb_ms"] is not None
    assert rec["duration_ms"] >= rec["ttfb_ms"]
    text = [r.getMessage() for r in access.records][0]
    assert "outcome=ok" in text and "status=200" in text


def test_busy_423_logged_and_counted(fake, make_gw, access):
    fake.chunks, fake.delay = 5, 0.4
    gw = make_gw(fake.srv.url)
    release = threading.Event()

    def run():
        with httpx.stream("POST", gw.url + "/api/chat", json={"model": "m"}, timeout=30) as r:
            for _ in r.iter_raw():
                if release.is_set():
                    break

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert wait_until(lambda: gw.app.state.slot.is_busy)
    r = httpx.post(gw.url + "/api/chat", json={"model": "m"})
    release.set()
    assert r.status_code == 423 and r.headers["x-request-id"]
    assert wait_until(lambda: any(x["status"] == 423 for x in recs(access)))
    rec = [x for x in recs(access) if x["status"] == 423][0]
    assert rec["outcome"] == "rejected_busy" and rec["busy_reason"] == "inference"
    t.join(5)
    assert wait_until(lambda: not gw.app.state.slot.is_busy)
    c = httpx.get(gw.url + "/gateway/status").json()["counters"]
    assert c["rejected_busy"] == 1 and c["rejected_busy_by_reason"] == {"inference": 1}
    assert c["by_outcome"]["rejected_busy"] == 1


def test_forbidden_403_logged(fake, make_gw, access):
    gw = make_gw(fake.srv.url, security={"allowlist": ["10.9.9.9/32"]})
    r = httpx.get(gw.url + "/api/tags")
    assert r.status_code == 403
    assert wait_until(lambda: len(recs(access)) == 1)
    rec = recs(access)[0]
    assert rec["outcome"] == "forbidden" and rec["status"] == 403
    assert rec["route_class"] == "metadata"
    assert fake.requests == []


def test_upstream_502_logged_and_counted(make_gw, access):
    gw = make_gw("http://127.0.0.1:9")
    r = httpx.post(gw.url + "/api/chat", json={"model": "m"})
    assert r.status_code == 502 and r.headers["x-gateway-state"] == "UNKNOWN"
    assert wait_until(lambda: len(recs(access, "/api/chat")) == 1)
    assert recs(access, "/api/chat")[0]["outcome"] == "upstream_unavailable"
    assert wait_until(lambda: not gw.app.state.slot.is_busy)
    c = httpx.get(gw.url + "/gateway/status").json()["counters"]
    assert c["upstream_errors"] == 1 and c["by_outcome"]["upstream_unavailable"] == 1


def test_access_log_false_suppresses_but_counts(fake, make_gw, access):
    gw = make_gw(fake.srv.url, logging={"access_log": False})
    r = httpx.get(gw.url + "/api/tags")
    assert r.status_code == 200 and r.headers["x-request-id"]
    c = None
    assert wait_until(
        lambda: httpx.get(gw.url + "/gateway/status").json()["counters"]["requests_total"] >= 1
    )
    time.sleep(0.2)
    assert recs(access) == []


# ------------------------------------------------------------------ headers / passthrough
def test_proxied_response_headers_and_passthrough(fake, make_gw):
    gw = make_gw(fake.srv.url)
    r = httpx.get(gw.url + "/api/tags")
    assert r.headers["x-upstream"] == "yes"  # upstream header preserved
    assert r.headers["x-gateway-state"] in {"IDLE", "COLD", "UNKNOWN", "BUSY"}
    assert len(r.headers["x-request-id"]) == 8
    s = httpx.get(gw.url + "/gateway/status")
    assert s.headers["x-request-id"] and s.headers["x-gateway-state"]


# ------------------------------------------------------------------ counters / hint
def test_counters_ok_swap_and_hold(fake, make_gw):
    fake.chunks, fake.delay = 1, 0.01
    fake.ps_models = ["a:latest"]
    gw = make_gw(fake.srv.url, busy={"sticky_hold_s": 30})
    assert wait_until(lambda: gw.app.state.status.loaded_names() == ["a:latest"])
    httpx.post(gw.url + "/api/chat", json={"model": "a"})
    assert wait_until(lambda: gw.app.state.metrics.served == 1)
    httpx.post(gw.url + "/api/chat", json={"model": "b"})  # swap, owner reacquires hold
    assert wait_until(lambda: gw.app.state.metrics.served == 2)
    c = httpx.get(gw.url + "/gateway/status").json()["counters"]
    assert c["swaps"] == 1 and c["sticky_hits"] == 1 and c["hold_starts"] == 2
    assert c["served"] == 2 and c["requests_total"] >= 2


def test_hold_expiry_counter():
    import asyncio

    from ollama_gateway.slot import BusySlot

    async def go():
        slot = BusySlot(60, sticky_hold_s=0.05)
        slot.try_acquire("1.1.1.1", "/x").release("ok")
        await asyncio.sleep(0.15)
        return slot.metrics

    m = asyncio.run(go())
    assert m.hold_starts == 1 and m.hold_expiries == 1


def test_watchdog_counter():
    import asyncio

    from ollama_gateway.slot import BusySlot

    async def go():
        slot = BusySlot(0.05)
        slot.try_acquire("1.1.1.1", "/x")
        await asyncio.sleep(0.15)
        return slot.metrics

    assert asyncio.run(go()).watchdog_force_releases == 1


def test_dynamic_retry_hint_from_history():
    import asyncio

    from ollama_gateway.slot import BusySlot

    async def go():
        slot = BusySlot(60)
        slot.durations.extend([30.0, 30.0])
        lease = slot.try_acquire("1.1.1.1", "/x")
        lease.started_mono -= 10  # 10s elapsed
        hint = slot.snapshot()["retry_hint_ms"]
        lease.release("ok")
        return hint

    hint = asyncio.run(go())
    assert 19000 <= hint <= 20000


def test_status_latency_with_counters(fake, make_gw):
    gw = make_gw(fake.srv.url)
    httpx.get(gw.url + "/gateway/status")
    worst = 0.0
    for _ in range(20):
        t0 = time.monotonic()
        assert httpx.get(gw.url + "/gateway/status").status_code == 200
        worst = max(worst, time.monotonic() - t0)
    assert worst < 0.25
