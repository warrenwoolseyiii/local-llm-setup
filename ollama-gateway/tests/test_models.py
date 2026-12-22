"""M7: model extraction, swap policy, loading/swapping reasons (PLAN.md D4)."""

import threading
import time

import httpx
import pytest

from fake_ollama import FakeOllama, ServerThread
from ollama_gateway import models as models_mod
from ollama_gateway.config import Settings, SwapPolicy
from ollama_gateway.models import (
    evaluate_swap,
    extract_model,
    normalize_model,
)
from ollama_gateway.routes import create_app


# ------------------------------------------------------------------ unit
@pytest.mark.parametrize(
    "name,expected",
    [("qwen", "qwen:latest"), ("qwen:7b", "qwen:7b"), ("hf.co/a/b", "hf.co/a/b:latest"),
     ("host:5000/a/b", "host:5000/a/b:latest"), (" m ", "m:latest")],
)
def test_normalize(name, expected):
    assert normalize_model(name) == expected


@pytest.mark.parametrize(
    "path",
    ["/api/generate", "/api/chat", "/api/embed", "/api/embeddings",
     "/v1/chat/completions", "/v1/completions", "/v1/embeddings"],
)
def test_extract_each_endpoint(path):
    assert extract_model(path, b'{"model": "foo"}').model == "foo:latest"
    assert extract_model(path, b'{"model": "foo:7b"}').model == "foo:7b"


def test_extract_stream_defaults():
    assert extract_model("/api/chat", b'{"model":"m"}').stream is True
    assert extract_model("/api/chat", b'{"model":"m","stream":false}').stream is False
    assert extract_model("/v1/chat/completions", b'{"model":"m"}').stream is False
    assert extract_model("/v1/chat/completions", b'{"model":"m","stream":true}').stream is True
    assert extract_model("/api/embed", b'{"model":"m"}').stream is None


@pytest.mark.parametrize("raw", [b"", b"{not json", b"[1,2]", b'"x"', b"{}", b'{"model": 5}',
                                 b'{"model": "  "}', b"\xff\xfe"])
def test_extract_malformed(raw):
    assert extract_model("/api/chat", raw).model is None


def test_evaluate_swap_matrix():
    A, D, L = SwapPolicy.allow, SwapPolicy.deny, SwapPolicy.allowlist_only
    assert evaluate_swap(A, [], "b:latest", ["a:latest"]).reason == "swapping"
    assert evaluate_swap(A, [], "b:latest", ["a:latest"]).previous_model == "a:latest"
    assert evaluate_swap(A, [], "b:latest", []).reason == "loading"
    assert evaluate_swap(A, [], "a:latest", ["a:latest"]).reason == "inference"
    assert evaluate_swap(A, [], "b:latest", None).reason == "inference"
    assert evaluate_swap(D, [], "b:latest", ["a:latest"]).allowed is False
    assert evaluate_swap(D, [], "a:latest", ["a:latest"]).allowed is True
    d = evaluate_swap(D, [], "b:latest", [])  # COLD: a load, not a swap
    assert d.allowed and d.reason == "loading"
    assert evaluate_swap(D, [], "b:latest", None).allowed is True  # unknown cache: fail open
    assert evaluate_swap(L, ["ok"], "ok:latest", ["x:latest"]).allowed is True
    assert evaluate_swap(L, ["ok"], "no:latest", []).allowed is False
    assert evaluate_swap(L, ["ok"], "no:latest", None).allowed is False
    assert evaluate_swap(A, [], None, ["a:latest"]).allowed is True
    assert evaluate_swap(A, [], None, [], body_complete=False).allowed is True
    assert evaluate_swap(D, [], None, [], body_complete=False).allowed is False
    assert evaluate_swap(L, ["a"], None, [], body_complete=False).allowed is False


# ------------------------------------------------------------------ integration
@pytest.fixture
def fake():
    f = FakeOllama()
    f.chunks, f.delay = 2, 0.01
    srv = ServerThread(f.app).start()
    f.srv = srv
    yield f
    srv.stop()


@pytest.fixture
def make_gw(fake):
    started = []

    def make(loaded=(), policy="allow", allowed=(), **kw):
        fake.ps_models = list(loaded)
        s = Settings(
            upstream={"base_url": fake.srv.url},
            busy={"sticky_hold_s": 0},
            models={"swap_policy": policy, "allowed": list(allowed)},
            status={"poll_interval_s": 100, "poll_timeout_s": 0.5, "stale_after_s": 60},
            **kw,
        )
        srv = ServerThread(create_app(s)).start()
        started.append(srv)
        end = time.time() + 5
        while time.time() < end:
            if status(srv).json()["state"] != "UNKNOWN":
                break
            time.sleep(0.02)
        return srv

    yield make
    for s in started:
        s.stop()


def status(gw):
    return httpx.get(gw.url + "/gateway/status", timeout=3)


def post(gw, path, **kw):
    return httpx.post(gw.url + path, timeout=10, **kw)


def test_body_forwarded_byte_identical(fake, make_gw):
    gw = make_gw()
    raw = b'{ "model" :"m" ,\n "messages":[{"role":"user","content":"h\xc3\xa9llo"}] }  '
    r = post(gw, "/api/chat", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 200
    assert fake.requests[-1]["body"] == raw


def test_malformed_body_still_forwarded(fake, make_gw):
    gw = make_gw(loaded=["a:latest"], policy="allow")
    r = post(gw, "/api/chat", content=b"{not json")
    assert r.status_code == 200 and fake.requests[-1]["body"] == b"{not json"


def test_oversized_body_forwarded_identically(fake, make_gw, monkeypatch):
    monkeypatch.setattr(models_mod, "MAX_BODY_BYTES", 1024)
    gw = make_gw()
    raw = b'{"model":"m","pad":"' + b"x" * 200_000 + b'"}'
    r = post(gw, "/api/chat", content=raw)
    assert r.status_code == 200 and fake.requests[-1]["body"] == raw


def test_oversized_body_denied_under_deny(fake, make_gw, monkeypatch):
    monkeypatch.setattr(models_mod, "MAX_BODY_BYTES", 1024)
    gw = make_gw(loaded=["a:latest"], policy="deny")
    r = post(gw, "/api/chat", content=b'{"model":"a","pad":"' + b"x" * 5000 + b'"}')
    assert r.status_code == 423 and r.json()["code"] == "LOCAL_MODEL_SWAP_DENIED"
    assert fake.requests == []


@pytest.mark.parametrize(
    "path", ["/api/generate", "/api/chat", "/api/embed", "/api/embeddings", "/v1/embeddings",
             "/v1/completions", "/v1/chat/completions"],
)
def test_all_endpoints_forward_with_model(fake, make_gw, path):
    gw = make_gw(loaded=["m:latest"])
    r = post(gw, path, json={"model": "m"})
    assert r.status_code in (200, 201)
    assert fake.requests[-1]["path"] == path


def test_loading_reason_from_cold_then_inference(fake, make_gw):
    fake.first_delay = 1.0
    gw = make_gw(loaded=[])
    t = threading.Thread(target=lambda: post(gw, "/api/chat", json={"model": "big"}))
    t.start()
    try:
        end = time.time() + 3
        b = status(gw).json()
        while b["state"] != "BUSY" and time.time() < end:
            time.sleep(0.02)
            b = status(gw).json()
        assert b["busy_reason"] == "loading"
        assert b["current_request"]["model"] == "big:latest"
        assert b["current_request"]["endpoint"] == "/api/chat"
        r = post(gw, "/api/chat", json={"model": "big"})
        assert r.status_code == 423
        assert r.headers["x-gateway-busy-reason"] == "loading"
        assert r.json()["busy_reason"] == "loading"
    finally:
        t.join(10)
    # response headers arrived -> reason flips to inference while streaming
    fake.first_delay, fake.chunks, fake.delay = 0, 30, 0.1
    t = threading.Thread(target=lambda: post(gw, "/api/chat", json={"model": "big"}))
    t.start()
    try:
        end = time.time() + 3
        b = status(gw).json()
        while b["busy_reason"] != "inference" and time.time() < end:
            time.sleep(0.02)
            b = status(gw).json()
        assert b["busy_reason"] == "inference"
    finally:
        t.join(10)


def test_swapping_reason_and_repoll_after(fake, make_gw):
    fake.first_delay = 1.0
    gw = make_gw(loaded=["a:latest"])
    t = threading.Thread(target=lambda: post(gw, "/api/chat", json={"model": "b"}))
    t.start()
    try:
        end = time.time() + 3
        b = status(gw).json()
        while b["state"] != "BUSY" and time.time() < end:
            time.sleep(0.02)
            b = status(gw).json()
        assert b["busy_reason"] == "swapping"
        assert b["current_request"]["model"] == "b:latest"
        assert b["current_request"]["previous_model"] == "a:latest"
        r = post(gw, "/v1/chat/completions", json={"model": "b"})
        assert r.status_code == 423 and r.headers["x-gateway-busy-reason"] == "swapping"
        assert r.json()["gateway"]["busy_reason"] == "swapping"
        fake.ps_models = ["b:latest"]  # what Ollama will report after the swap
    finally:
        t.join(10)
    end = time.time() + 5
    while time.time() < end and status(gw).json()["loaded_model"] != "b:latest":
        time.sleep(0.05)
    assert status(gw).json()["loaded_model"] == "b:latest"


def test_same_model_is_plain_inference(fake, make_gw):
    fake.first_delay = 0.6
    gw = make_gw(loaded=["a:latest"])
    t = threading.Thread(target=lambda: post(gw, "/api/chat", json={"model": "a"}))
    t.start()
    try:
        end = time.time() + 3
        b = status(gw).json()
        while b["state"] != "BUSY" and time.time() < end:
            time.sleep(0.02)
            b = status(gw).json()
        assert b["busy_reason"] == "inference"
    finally:
        t.join(10)


def test_allow_default_forwards_swap(fake, make_gw):
    gw = make_gw(loaded=["a:latest"])
    assert Settings().models.swap_policy is SwapPolicy.allow
    assert post(gw, "/api/chat", json={"model": "other"}).status_code == 200


def test_deny_rejects_swap_ollama_shape(fake, make_gw):
    gw = make_gw(loaded=["a:latest"], policy="deny")
    r = post(gw, "/api/chat", json={"model": "b"})
    assert r.status_code == 423
    assert r.headers["x-gateway-state"] == "IDLE"
    assert r.headers["x-should-retry"] == "false"
    assert "retry-after" not in r.headers
    j = r.json()
    assert j["code"] == "LOCAL_MODEL_SWAP_DENIED" and j["state"] == "IDLE"
    assert "LOCAL_MODEL_SWAP_DENIED" in j["error"] and "cloud" in j["error"]
    assert j["requested_model"] == "b:latest" and j["loaded_model"] == "a:latest"
    assert fake.requests == []
    # slot was released, not held: the loaded model still works, and no sticky hold
    assert post(gw, "/api/chat", json={"model": "a"}).status_code == 200
    assert status(gw).json()["current_request"] is None


def test_deny_rejects_swap_openai_shape(fake, make_gw):
    gw = make_gw(loaded=["a:latest"], policy="deny")
    r = post(gw, "/v1/chat/completions", json={"model": "b"})
    assert r.status_code == 423 and r.headers["x-gateway-state"] == "IDLE"
    j = r.json()
    assert j["error"]["code"] == "LOCAL_MODEL_SWAP_DENIED"
    assert j["error"]["type"] == "local_model_swap_denied" and j["error"]["param"] is None
    assert j["gateway"]["state"] == "IDLE" and j["gateway"]["requested_model"] == "b:latest"
    assert fake.requests == []


def test_deny_allows_load_from_cold(fake, make_gw):
    gw = make_gw(loaded=[], policy="deny")
    assert post(gw, "/api/chat", json={"model": "b"}).status_code == 200


def test_deny_implicit_latest_matches(fake, make_gw):
    gw = make_gw(loaded=["a:latest"], policy="deny")
    assert post(gw, "/api/chat", json={"model": "a"}).status_code == 200


def test_allowlist_only(fake, make_gw):
    gw = make_gw(loaded=["a:latest"], policy="allowlist_only", allowed=["a", "emb:v2"])
    assert post(gw, "/api/chat", json={"model": "a"}).status_code == 200
    assert post(gw, "/api/embed", json={"model": "emb:v2"}).status_code in (200, 201)
    r = post(gw, "/api/chat", json={"model": "zzz"})
    assert r.status_code == 423 and r.json()["code"] == "LOCAL_MODEL_SWAP_DENIED"
    r2 = post(gw, "/v1/chat/completions", json={"model": "zzz"})
    assert r2.status_code == 423 and r2.json()["error"]["code"] == "LOCAL_MODEL_SWAP_DENIED"


def test_allowlist_only_denies_even_when_cold(fake, make_gw):
    gw = make_gw(loaded=[], policy="allowlist_only", allowed=["a"])
    r = post(gw, "/api/chat", json={"model": "zzz"})
    assert r.status_code == 423 and r.headers["x-gateway-state"] == "COLD"
    assert fake.requests == []
