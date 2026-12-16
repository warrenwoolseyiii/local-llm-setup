import asyncio
import json

import httpx
import pytest

from ollama_gateway_mcp import server
from ollama_gateway_mcp.server import local_model_status, resolve_timeout

URL = "http://gw.test:11434/gateway/status"


def body(state="IDLE", available=True, busy_reason=None, model="qwen:latest", age=800):
    return {
        "state": state,
        "available": available,
        "busy_reason": busy_reason,
        "loaded_models": [],
        "loaded_model": model,
        "upstream": {"reachable": True, "cache_age_ms": age, "error": None},
    }


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("OLLAMA_GW_STATUS_URL", URL)
    monkeypatch.delenv("OLLAMA_GW_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_GW_STATUS_TIMEOUT_S", raising=False)
    yield
    server._TRANSPORT = None


def use(handler):
    server._TRANSPORT = httpx.MockTransport(handler)


def assert_fallback(r, needle=None):
    assert r["state"] == "UNKNOWN"
    assert r["available"] is False
    assert r["source"] == "fallback"
    assert r["error"]
    if needle:
        assert needle in r["error"]


@pytest.mark.parametrize(
    "state,available,reason",
    [
        ("IDLE", True, None),
        ("COLD", True, None),
        ("BUSY", False, "inference"),
        ("BUSY", False, "held"),
        ("UNKNOWN", False, None),
    ],
)
async def test_states_pass_through(state, available, reason):
    use(lambda req: httpx.Response(200, json=body(state, available, reason, age=42)))
    r = await local_model_status()
    assert r == {
        "state": state,
        "available": available,
        "busy_reason": reason,
        "loaded_model": "qwen:latest",
        "cache_age_ms": 42,
        "source": "gateway",
        "error": None,
    }


async def test_available_not_recomputed():
    use(lambda req: httpx.Response(200, json=body("COLD", False)))
    r = await local_model_status()
    assert r["state"] == "COLD" and r["available"] is False


@pytest.mark.parametrize(
    "arg,expected", [(None, None), (True, "available"), (False, "unavailable")]
)
async def test_cold_mapping(arg, expected):
    seen = []

    def handler(req):
        seen.append(req.url)
        return httpx.Response(200, json=body())

    use(handler)
    await local_model_status(arg)
    assert seen[0].params.get("cold") == expected
    assert seen[0].path == "/gateway/status"


async def test_api_key_header(monkeypatch):
    seen = []
    use(lambda req: (seen.append(req.headers.get("authorization")), httpx.Response(200, json=body()))[1])
    await local_model_status()
    assert seen == [None]
    monkeypatch.setenv("OLLAMA_GW_API_KEY", "sekret")
    await local_model_status()
    assert seen[1] == "Bearer sekret"


async def test_timeout_exception():
    def handler(req):
        raise httpx.ReadTimeout("slow", request=req)

    use(handler)
    assert_fallback(await local_model_status(), "timeout")


async def test_real_hang_hits_deadline(monkeypatch):
    monkeypatch.setenv("OLLAMA_GW_STATUS_TIMEOUT_S", "0.1")

    async def handler(req):
        await asyncio.sleep(5)
        return httpx.Response(200, json=body())

    use(handler)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert_fallback(await local_model_status(), "timeout")
    assert loop.time() - t0 < 1.5


async def test_connection_error():
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    use(handler)
    assert_fallback(await local_model_status(), "connection error")


@pytest.mark.parametrize("code", [403, 404, 500, 503])
async def test_non_200(code):
    use(lambda req: httpx.Response(code, json={"error": "x"}))
    assert_fallback(await local_model_status(), str(code))


async def test_bad_json():
    use(lambda req: httpx.Response(200, content=b"<html>nope"))
    assert_fallback(await local_model_status(), "bad JSON")


@pytest.mark.parametrize(
    "payload",
    [[], {"available": True}, {"state": "IDLE"}, {"state": "WEIRD", "available": True},
     {"state": "IDLE", "available": "yes"}],
)
async def test_invalid_shape(payload):
    use(lambda req: httpx.Response(200, json=payload))
    assert_fallback(await local_model_status())


async def test_unset_url(monkeypatch):
    monkeypatch.delenv("OLLAMA_GW_STATUS_URL")
    called = []
    use(lambda req: called.append(1) or httpx.Response(200, json=body()))
    assert_fallback(await local_model_status(), "not configured")
    assert not called


async def test_unexpected_error_never_raises():
    def handler(req):
        raise RuntimeError("boom")

    use(handler)
    assert_fallback(await local_model_status())


def test_timeout_capped_and_defaults():
    assert resolve_timeout(None) == 2.0
    assert resolve_timeout("") == 2.0
    assert resolve_timeout("10") == 2.0
    assert resolve_timeout("0.5") == 0.5
    assert resolve_timeout("abc") == 2.0
    assert resolve_timeout("0") == 2.0
    assert resolve_timeout("-1") == 2.0
    assert resolve_timeout("nan") == 2.0


async def test_timeout_passed_to_httpx_is_capped(monkeypatch):
    monkeypatch.setenv("OLLAMA_GW_STATUS_TIMEOUT_S", "30")
    captured = {}
    orig = httpx.AsyncClient

    class Spy(orig):
        def __init__(self, *a, **kw):
            captured["timeout"] = kw.get("timeout")
            super().__init__(*a, **kw)

    monkeypatch.setattr(server.httpx, "AsyncClient", Spy)
    use(lambda req: httpx.Response(200, json=body()))
    await local_model_status()
    assert captured["timeout"] == 2.0


async def test_via_mcp_server_api():
    from mcp.shared.memory import create_connected_server_and_client_session

    use(lambda req: httpx.Response(200, json=body("BUSY", False, "inference")))
    async with create_connected_server_and_client_session(server.mcp._mcp_server) as client:
        tools = (await client.list_tools()).tools
        assert [t.name for t in tools] == ["local_model_status"]
        tool = tools[0]
        assert tool.annotations.readOnlyHint is True
        assert "cloud-worker" in tool.description and "COLD" in tool.description
        res = await client.call_tool("local_model_status", {"cold_is_available": False})
        assert not res.isError
        data = json.loads(res.content[0].text)
        assert data["state"] == "BUSY" and data["available"] is False
        assert data["source"] == "gateway"
