import socket
import time

import httpx
import pytest

from fake_ollama import FakeOllama, ServerThread
from ollama_gateway.config import Settings
from ollama_gateway.routes import create_app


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
        srv = ServerThread(create_app(settings)).start()
        started.append(srv)
        return srv

    yield make
    for s in started:
        s.stop()


def test_json_passthrough_and_headers(fake, make_gw):
    gw = make_gw(fake.srv.url)
    r = httpx.get(gw.url + "/api/tags")
    assert r.status_code == 200
    assert r.json() == {"models": [{"name": "m:latest"}]}
    assert r.headers["x-upstream"] == "yes"
    r = httpx.get(gw.url + "/")
    assert r.text == "Ollama is running"


def test_post_body_and_status_passthrough(fake, make_gw):
    gw = make_gw(fake.srv.url)
    r = httpx.post(gw.url + "/api/show", json={"model": "m"})
    assert r.status_code == 201
    assert r.json() == {"model": "m"}


def test_ndjson_streams_incrementally(fake, make_gw):
    fake.chunks, fake.delay = 5, 0.3
    gw = make_gw(fake.srv.url)
    with httpx.stream("POST", gw.url + "/api/chat", json={"model": "m"}) as r:
        assert r.headers["content-type"].startswith("application/x-ndjson")
        it = r.iter_raw()
        first = next(it)
        t_first = time.monotonic()
        rest = b"".join(it)
    assert first.startswith(b'{"response":"t0"}')
    # The first chunk was seen well before the upstream finished producing.
    assert fake.finished_at is not None and t_first < fake.finished_at - 0.5
    assert (first + rest).endswith(b'{"done":true}\n')


def test_sse_passthrough(fake, make_gw):
    fake.chunks, fake.delay = 3, 0.05
    gw = make_gw(fake.srv.url)
    r = httpx.post(gw.url + "/v1/chat/completions", json={"stream": True})
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.content == b'data: {"i":0}\n\ndata: {"i":1}\n\ndata: {"i":2}\n\ndata: [DONE]\n\n'


def test_host_rewritten(fake, make_gw):
    gw = make_gw(fake.srv.url)
    httpx.get(gw.url + "/api/tags", headers={"Host": "tailnet-box:11434"})
    assert fake.requests[-1]["headers"]["host"] == f"127.0.0.1:{fake.srv.port}"


def test_auth_stripped_by_default(fake, make_gw):
    gw = make_gw(fake.srv.url)
    httpx.get(gw.url + "/api/tags", headers={"Authorization": "Bearer x"})
    assert "authorization" not in fake.requests[-1]["headers"]


def test_auth_forwarded_when_enabled(fake, make_gw):
    gw = make_gw(fake.srv.url, upstream={"forward_auth": True})
    httpx.get(gw.url + "/api/tags", headers={"Authorization": "Bearer x"})
    assert fake.requests[-1]["headers"]["authorization"] == "Bearer x"


def _dead_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def test_502_ollama_shape_when_upstream_down(make_gw):
    gw = make_gw(_dead_url())
    r = httpx.post(gw.url + "/api/chat", json={})
    assert r.status_code == 502
    assert r.headers["x-gateway-state"] == "UNKNOWN"
    assert r.headers["x-should-retry"] == "false"
    body = r.json()
    assert body["code"] == "LOCAL_MODEL_UNAVAILABLE"
    assert "LOCAL_MODEL_UNAVAILABLE" in body["error"]


def test_502_openai_shape_when_upstream_down(make_gw):
    gw = make_gw(_dead_url())
    r = httpx.post(gw.url + "/v1/chat/completions", json={})
    assert r.status_code == 502
    body = r.json()
    assert body["error"]["code"] == "LOCAL_MODEL_UNAVAILABLE"
    assert body["error"]["type"] == "local_model_unavailable"
    assert "LOCAL_MODEL_UNAVAILABLE" in body["error"]["message"]
    assert body["gateway"]["state"] == "UNKNOWN"


def test_upstream_closed_on_client_disconnect(fake, make_gw):
    fake.chunks, fake.delay = 200, 0.05
    gw = make_gw(fake.srv.url)
    with httpx.stream("POST", gw.url + "/api/chat", json={}) as r:
        next(r.iter_raw())
    # leaving the context closes the client connection mid-stream
    assert fake.disconnected.wait(timeout=5), "upstream was not closed after client disconnect"


def test_unknown_routes_proxy_by_default(fake, make_gw):
    gw = make_gw(fake.srv.url)
    assert httpx.get(gw.url + "/odd/route").status_code == 200


def test_unknown_routes_deny(fake, make_gw):
    gw = make_gw(fake.srv.url, security={"unknown_routes": "deny"})
    r = httpx.get(gw.url + "/odd/route")
    assert r.status_code == 404
    assert not any(q["path"] == "/odd/route" for q in fake.requests)
    # known routes still pass
    assert httpx.get(gw.url + "/api/tags").status_code == 200
