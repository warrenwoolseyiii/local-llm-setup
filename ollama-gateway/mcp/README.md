# ollama-gateway-mcp

MCP stdio server `ollama-gateway-status` exposing one read-only tool, `local_model_status`. A supervisor calls it before delegating a chunk to decide local vs cloud. It has no dependency on the gateway package (only `mcp<2` and `httpx`; Python ≥3.11). See [`../PLAN.md`](../PLAN.md) §11–12.3.

## Install

```powershell
cd ollama-gateway/mcp
python -m venv .venv
.venv\Scripts\python -m pip install -e .[test]   # Linux/macOS: .venv/bin/python
.venv\Scripts\python -m pytest -q
```

Entry points: `.venv\Scripts\ollama-gateway-mcp.exe` or `python -m ollama_gateway_mcp`.

## Configuration (environment)

| Var | Required | Meaning |
|---|---|---|
| `OLLAMA_GW_STATUS_URL` | yes | e.g. `http://<ts-ip>:11434/gateway/status`. Unset → every call returns UNKNOWN (`error: "not configured"`). |
| `OLLAMA_GW_API_KEY` | no | Sent as `Authorization: Bearer <key>` (when the gateway has `security.api_keys`). |
| `OLLAMA_GW_STATUS_TIMEOUT_S` | no | Total timeout in seconds. Default 2, capped at 2 (invalid/≤0 → 2). |

The caller machine's tailnet IP must be in the gateway's `security.allowlist`.

## Tool

`local_model_status(cold_is_available: bool | None = None) -> dict` (read-only; `readOnlyHint`).

- `None`: no query parameter (gateway default). `true` → `?cold=available`. `false` → `?cold=unavailable`.

Output contract:

```json
{"state": "IDLE|COLD|BUSY|UNKNOWN", "available": true, "busy_reason": null,
 "loaded_model": "qwen3.5:latest", "cache_age_ms": 800, "source": "gateway", "error": null}
```

- `available` is taken from the gateway; it is not recomputed. `busy_reason`, `loaded_model`, `cache_age_ms` may be null. `busy_reason` is passed through uninterpreted (`inference|loading|swapping|held`).
- **Never raises.** Timeout, connection error, non-200, bad JSON, invalid/missing `state` or `available`, or unset URL → `{state: "UNKNOWN", available: false, busy_reason: null, loaded_model: null, cache_age_ms: null, source: "fallback", error: "<short reason>"}`.

Routing rule (also in the tool description): `available: true` → local worker; otherwise → `cloud-worker`; `COLD` → expect a model-load delay. Never wait or retry locally.

## Registration

See [`mcp.example.json`](mcp.example.json). Put the `ollama-gateway-status` entry under `mcpServers` in Zoo's global `mcp_settings.json` (recommended) or project `.roo/mcp.json`. Use the full venv path on Windows; it includes `alwaysAllow: ["local_model_status"]`. Registration in the real Zoo settings is milestone H5 and is not done here.

## Tests

`pytest -q` — httpx `MockTransport`, no network: state passthrough, `?cold=` mapping, API key header, each fallback path, timeout cap, and an in-process call through the MCP server API.
