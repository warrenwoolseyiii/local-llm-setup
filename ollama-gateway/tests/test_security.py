import httpx
import pytest
from starlette.testclient import TestClient

from ollama_gateway.config import Settings, UpstreamConfig
from ollama_gateway.netutil import normalize_ip, parse_networks, resolve_client_ip
from ollama_gateway.proxy import UpstreamProxy
from ollama_gateway.routes import create_app


def _stream_resp() -> httpx.Response:
    # Stream-backed so the proxy's aiter_raw() works (json= content is pre-consumed).
    return httpx.Response(
        200, headers={"content-type": "application/json"}, stream=httpx.ByteStream(b'{"ok": true}')
    )


def make_client(peer="127.0.0.1", transport=None, **security):
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path != "/api/ps":  # ignore the M5 background status poller
            seen.append(req)
        return _stream_resp()

    settings = Settings(security=security)
    proxy = UpstreamProxy(UpstreamConfig(), transport=transport or httpx.MockTransport(handler))
    app = create_app(settings, proxy=proxy)
    return TestClient(app, client=(peer, 50000)), seen


def get(client, path, **kw):
    with client as c:
        return c.get(path, **kw)


# ---- netutil unit tests ----


def test_normalize_mapped_ipv6():
    assert str(normalize_ip("::ffff:10.1.2.3")) == "10.1.2.3"
    assert str(normalize_ip("[::1]")) == "::1"
    assert normalize_ip("junk") is None


def test_resolve_ignores_xff_without_trusted_proxy():
    ip = resolve_client_ip("8.8.8.8", {"x-forwarded-for": "127.0.0.1"}, [])
    assert str(ip) == "8.8.8.8"


def test_resolve_rightmost_untrusted_hop():
    trusted = parse_networks(["10.0.0.0/8"])
    hdr = {"x-forwarded-for": "127.0.0.1, 100.1.1.1, 10.0.0.5"}
    assert str(resolve_client_ip("10.0.0.9", hdr, trusted)) == "100.1.1.1"


def test_resolve_untrusted_peer_ignores_headers():
    trusted = parse_networks(["10.0.0.0/8"])
    assert str(resolve_client_ip("9.9.9.9", {"x-forwarded-for": "1.1.1.1"}, trusted)) == "9.9.9.9"


def test_resolve_x_real_ip_and_garbage():
    trusted = parse_networks(["10.0.0.1/32"])
    assert str(resolve_client_ip("10.0.0.1", {"x-real-ip": "5.5.5.5"}, trusted)) == "5.5.5.5"
    # garbage hop must not let an attacker-chosen left value win
    hdr = {"x-forwarded-for": "127.0.0.1, not-an-ip"}
    assert str(resolve_client_ip("10.0.0.1", hdr, trusted)) == "10.0.0.1"


def test_resolve_mapped_peer():
    assert str(resolve_client_ip("::ffff:127.0.0.1", {}, [])) == "127.0.0.1"


# ---- allowlist ----


def test_allowed_default_loopback_and_metadata_works():
    c, seen = make_client("127.0.0.1")
    r = get(c, "/api/tags")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert len(seen) == 1


def test_denied_ip_403_ollama_shape_no_upstream_call():
    c, seen = make_client("8.8.8.8")
    r = get(c, "/api/tags")
    assert r.status_code == 403
    assert r.json() == {"error": "forbidden", "client_ip": "8.8.8.8"}
    assert seen == []


def test_denied_ip_openai_shape():
    c, seen = make_client("8.8.8.8")
    r = get(c, "/v1/models")
    assert r.status_code == 403
    body = r.json()
    assert body["error"]["code"] == "forbidden" and body["error"]["type"] == "forbidden"
    assert body["gateway"]["client_ip"] == "8.8.8.8"
    assert seen == []


def test_denied_on_gateway_routes_too():
    c, _ = make_client("8.8.8.8")
    assert get(c, "/gateway/status").status_code == 403


def test_cidr_matching():
    c, _ = make_client("100.101.5.6", allowlist=["100.64.0.0/10"])
    assert get(c, "/api/tags").status_code == 200
    c, _ = make_client("100.128.0.1", allowlist=["100.64.0.0/10"])
    assert get(c, "/api/tags").status_code == 403


def test_single_ip_entry():
    c, _ = make_client("100.1.1.1", allowlist=["100.1.1.1"])
    assert get(c, "/api/tags").status_code == 200


def test_ipv6_allowed_and_denied():
    c, _ = make_client("fd7a:115c:a1e0::5", allowlist=["fd7a:115c:a1e0::/48"])
    assert get(c, "/api/tags").status_code == 200
    c, _ = make_client("2001:db8::1", allowlist=["fd7a:115c:a1e0::/48"])
    assert get(c, "/api/tags").status_code == 403
    c, _ = make_client("::1")
    assert get(c, "/api/tags").status_code == 200


def test_ipv4_mapped_peer_matches_ipv4_allowlist():
    c, _ = make_client("::ffff:127.0.0.1")
    assert get(c, "/api/tags").status_code == 200


def test_spoofed_xff_ignored_without_trusted_proxy():
    c, seen = make_client("8.8.8.8")
    r = get(c, "/api/tags", headers={"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"})
    assert r.status_code == 403 and seen == []


def test_xff_honoured_with_trusted_proxy():
    c, _ = make_client("10.0.0.1", trusted_proxies=["10.0.0.1"], allowlist=["100.1.1.1"])
    assert get(c, "/api/tags", headers={"X-Forwarded-For": "100.1.1.1"}).status_code == 200
    c, _ = make_client("10.0.0.1", trusted_proxies=["10.0.0.1"], allowlist=["100.1.1.1"])
    r = get(c, "/api/tags", headers={"X-Forwarded-For": "100.1.1.1, 8.8.8.8"})
    assert r.status_code == 403 and r.json()["client_ip"] == "8.8.8.8"


def test_client_ip_exposed_on_request_state():
    from ollama_gateway.middleware import get_client_ip
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from ollama_gateway.middleware import SecurityMiddleware

    async def h(request):
        return PlainTextResponse(f"{request.state.client_ip}|{get_client_ip(request)}")

    app = Starlette(
        routes=[Route("/x", h)],
        middleware=[Middleware(SecurityMiddleware, settings=Settings())],
    )
    with TestClient(app, client=("::ffff:127.0.0.1", 1)) as c:
        assert c.get("/x").text == "127.0.0.1|127.0.0.1"


# ---- admin routes ----

ADMIN = [
    ("POST", "/api/pull"),
    ("POST", "/api/push"),
    ("POST", "/api/create"),
    ("POST", "/api/copy"),
    ("DELETE", "/api/delete"),
    ("POST", "/api/blobs/sha256:abc"),
    ("HEAD", "/api/blobs/sha256:abc"),
]


@pytest.mark.parametrize("method,path", ADMIN)
def test_admin_blocked_by_default_even_for_allowlisted(method, path):
    c, seen = make_client("127.0.0.1")
    with c:
        r = c.request(method, path)
    assert r.status_code == 403 and seen == []


def test_admin_body_shapes():
    c, _ = make_client("127.0.0.1")
    with c:
        r = c.post("/api/pull")
    assert r.json() == {"error": "forbidden", "client_ip": "127.0.0.1"}


@pytest.mark.parametrize("method,path", ADMIN)
def test_admin_allowed_for_admin_allowlist(method, path):
    c, seen = make_client("127.0.0.1", admin_allowlist=["127.0.0.1"])
    with c:
        r = c.request(method, path)
    assert r.status_code == 200 and len(seen) == 1


def test_admin_allowlist_does_not_bypass_main_allowlist():
    c, _ = make_client("8.8.8.8", admin_allowlist=["8.8.8.8"])
    assert get(c, "/api/tags").status_code == 403
    c, _ = make_client("8.8.8.8", admin_allowlist=["8.8.8.8"])
    with c:
        assert c.post("/api/pull").status_code == 403


# ---- API keys ----


def test_api_key_disabled_by_default():
    c, _ = make_client()
    assert get(c, "/api/tags").status_code == 200


def test_api_key_missing_wrong_and_right():
    kw = dict(api_keys=["s3cret", "other"])
    c, seen = make_client(**kw)
    r = get(c, "/api/tags")
    assert r.status_code == 401
    assert r.json() == {"error": "unauthorized", "client_ip": "127.0.0.1"}
    assert r.headers["www-authenticate"] == "Bearer"
    c, _ = make_client(**kw)
    assert get(c, "/api/tags", headers={"Authorization": "Bearer nope"}).status_code == 401
    c, _ = make_client(**kw)
    assert get(c, "/api/tags", headers={"Authorization": "Basic s3cret"}).status_code == 401
    c, seen = make_client(**kw)
    assert get(c, "/api/tags", headers={"Authorization": "Bearer other"}).status_code == 200
    assert len(seen) == 1


def test_api_key_openai_shape_and_gateway_route():
    c, _ = make_client(api_keys=["k"])
    r = get(c, "/v1/models")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    c, _ = make_client(api_keys=["k"])
    assert get(c, "/gateway/status").status_code == 401


def test_denied_ip_wins_over_api_key():
    c, _ = make_client("8.8.8.8", api_keys=["k"])
    assert get(c, "/api/tags", headers={"Authorization": "Bearer k"}).status_code == 403


def test_api_key_stripped_upstream_unless_forward_auth():
    seen: list[httpx.Request] = []

    def handler(req):
        if req.url.path != "/api/ps":  # ignore the M5 background status poller
            seen.append(req)
        return _stream_resp()

    for forward, expect in ((False, None), (True, "Bearer k")):
        seen.clear()
        settings = Settings(security={"api_keys": ["k"]}, upstream={"forward_auth": forward})
        proxy = UpstreamProxy(settings.upstream, transport=httpx.MockTransport(handler))
        app = create_app(settings, proxy=proxy)
        with TestClient(app, client=("127.0.0.1", 1)) as c:
            c.get("/api/tags", headers={"Authorization": "Bearer k"})
        assert seen[0].headers.get("authorization") == expect
