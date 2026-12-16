"""M6: sticky hold (PLAN.md D10)."""

import asyncio
import time

import httpx
import pytest

from fake_ollama import FakeOllama, ServerThread
from ollama_gateway.config import Settings
from ollama_gateway.routes import create_app
from ollama_gateway.slot import BusySlot

A, B = "1.1.1.1", "2.2.2.2"


def wait_until(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# ------------------------------------------------------------------ unit
async def test_hold_starts_on_ok_blocks_others_owner_bypasses():
    slot = BusySlot(60, {A: "alice"}, sticky_hold_s=5)
    seen = []
    slot.add_release_listener(lambda l, o, f: seen.append(o))
    lease = slot.try_acquire(A, "/api/chat")
    lease.release("ok")
    assert not slot.is_busy and slot.is_held
    assert slot.try_acquire(B, "/api/chat") is None
    assert slot.busy_reason(B) == "held" and slot.busy_reason(A) is None
    snap_b, snap_a = slot.snapshot(B), slot.snapshot(A)
    assert snap_b["busy"] and snap_b["busy_reason"] == "held"
    assert snap_a["busy"] is False and snap_a["sticky_hold"]["owner"] is True
    sh = snap_b["sticky_hold"]
    assert sh["client_ip"] == A and sh["client_name"] == "alice" and sh["owner"] is False
    assert 0 < sh["remaining_ms"] <= 5000 and sh["expires_at"].endswith("Z")
    again = slot.try_acquire(A, "/api/chat")  # owner reacquires: hold ends
    assert again is not None and not slot.is_held
    assert slot.busy_reason(B) == "inference"
    again.release("ok")  # new hold
    assert slot.is_held
    slot.close()
    assert not slot.is_held and seen == ["ok", "ok"]


@pytest.mark.parametrize("outcome", ["disconnect", "error", "timeout"])
async def test_no_hold_on_failed_outcome(outcome):
    slot = BusySlot(60, sticky_hold_s=5)
    slot.try_acquire(A, "/x").release(outcome)
    assert not slot.is_held and slot.try_acquire(B, "/x") is not None


async def test_no_hold_on_forced_release(caplog):
    slot = BusySlot(0.05, sticky_hold_s=5)
    slot.try_acquire(A, "/x")
    await asyncio.sleep(0.15)  # watchdog
    assert not slot.is_busy and not slot.is_held


async def test_zero_disables():
    slot = BusySlot(60, sticky_hold_s=0)
    slot.try_acquire(A, "/x").release("ok")
    assert not slot.is_held and slot.try_acquire(B, "/x") is not None


async def test_expiry_notifies_listener_and_clears():
    slot = BusySlot(60, sticky_hold_s=0.1)
    seen = []
    slot.add_release_listener(lambda l, o, f: seen.append(o))
    slot.try_acquire(A, "/x").release("ok")
    await asyncio.sleep(0.25)
    assert not slot.is_held and "hold_expired" in seen
    assert slot.try_acquire(B, "/x") is not None


async def test_close_cancels_timer():
    slot = BusySlot(60, sticky_hold_s=30)
    slot.try_acquire(A, "/x").release("ok")
    timer = slot._hold.timer
    slot.close()
    assert timer.cancelled() and slot._hold is None


# ------------------------------------------------------------------ integration
@pytest.fixture
def fake():
    f = FakeOllama()
    srv = ServerThread(f.app).start()
    f.srv = srv
    yield f
    srv.stop()


@pytest.fixture
def make_gw(fake):
    started = []

    def make(hold=0.6, **kw):
        s = Settings(
            upstream={"base_url": fake.srv.url},
            busy={"sticky_hold_s": hold},
            status={"poll_interval_s": 100, "poll_timeout_s": 0.3, "stale_after_s": 15},
            **kw,
        )
        srv = ServerThread(create_app(s)).start()
        started.append(srv)
        return srv

    yield make
    for s in started:
        s.stop()


def chat(gw, path="/api/chat"):
    return httpx.post(gw.url + path, json={"model": "m"}, timeout=10)


def status(gw):
    return httpx.get(gw.url + "/gateway/status", timeout=3)


def test_http_hold_status_and_expiry(fake, make_gw):
    fake.chunks, fake.delay = 2, 0.01
    gw = make_gw(hold=0.8)
    assert chat(gw).status_code == 200
    # the test client is 127.0.0.1 = holder, so it sees IDLE/available (owner view)
    r = status(gw)
    b = r.json()
    assert b["state"] != "BUSY" and b["sticky_hold"]["owner"] is True
    assert b["sticky_hold"]["client_ip"] == "127.0.0.1"
    assert 0 < b["sticky_hold"]["remaining_ms"] <= 800
    assert "x-gateway-busy-reason" not in r.headers
    # holder reacquires immediately
    assert chat(gw).status_code == 200
    # expiry -> no hold, state returns to IDLE/COLD after prompt re-poll
    assert wait_until(lambda: status(gw).json()["sticky_hold"] is None, 3)
    assert wait_until(lambda: status(gw).json()["state"] in ("IDLE", "COLD"), 3)



def test_http_held_for_foreign_ip(fake):
    fake.chunks, fake.delay = 1, 0.01
    srv_f = ServerThread(fake.app).start()
    try:
        s = Settings(
            upstream={"base_url": srv_f.url},
            busy={"sticky_hold_s": 5},
            status={"poll_interval_s": 100, "poll_timeout_s": 0.3},
        )
        app = create_app(s)
        gw = ServerThread(app).start()
        try:
            wait_until(lambda: hasattr(app.state, "slot"))
            lease = app.state.slot.try_acquire(B, "/api/chat")
            lease.release("ok")  # B holds; test client 127.0.0.1 is "another IP"
            r = chat(gw)
            assert r.status_code == 423
            assert r.headers["x-gateway-state"] == "BUSY"
            assert r.headers["x-gateway-busy-reason"] == "held"
            assert r.json()["busy_reason"] == "held" and r.json()["code"] == "LOCAL_MODEL_BUSY"
            assert "retry-after" not in r.headers
            assert len(fake.requests) == 0
            st = status(gw)
            body = st.json()
            assert body["state"] == "BUSY" and body["available"] is False
            assert body["busy_reason"] == "held"
            assert st.headers["x-gateway-state"] == "BUSY"
            assert st.headers["x-gateway-busy-reason"] == "held"
            sh = body["sticky_hold"]
            assert sh["client_ip"] == B and sh["owner"] is False and sh["remaining_ms"] > 0
            assert body["current_request"] is None
            # the holder IP itself would see IDLE/COLD, available
            _, ob = app.state.status.view(None, B)
            assert ob["available"] is True and ob["busy_reason"] is None
            # shutdown with active hold timer is clean (see fixture teardown below)
        finally:
            gw.stop()
        assert app.state.slot._hold is None  # lifespan shutdown closed the slot
    finally:
        srv_f.stop()


def test_http_no_hold_after_disconnect(fake, make_gw):
    fake.chunks, fake.delay = 50, 0.2
    gw = make_gw(hold=5)
    with httpx.stream("POST", gw.url + "/api/chat", json={"model": "m"}) as r:
        next(r.iter_raw())
    assert fake.disconnected.wait(5)
    assert wait_until(lambda: status(gw).json()["sticky_hold"] is None and status(gw).json()["busy_reason"] is None)


def test_http_hold_disabled(fake, make_gw):
    fake.chunks, fake.delay = 1, 0.01
    gw = make_gw(hold=0)
    assert chat(gw).status_code == 200
    assert status(gw).json()["sticky_hold"] is None
