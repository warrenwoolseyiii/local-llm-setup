# ollama-gateway-mcp

MCP stdio server `ollama-gateway-status` with one read-only tool, `local_model_status`. A supervisor agent calls it before delegating a chunk to decide local vs cloud. It queries the [gateway](../README.md)'s `/gateway/status` with a hard 2 s cap and never raises. It has no dependency on the gateway package (only `mcp>=1.2,<2` and `httpx`; Python 3.11+).

## Quick start

```powershell
cd ollama-gateway/mcp
python -m venv .venv
.venv\Scripts\python -m pip install -e .
```

Then register it in Zoo (below) with `OLLAMA_GW_STATUS_URL=http://<tailscale-ip>:11434/gateway/status`, and restart Zoo.

## Installation

The MCP server has its own venv, separate from the gateway's.

```powershell
cd ollama-gateway/mcp
python -m venv .venv
.venv\Scripts\python -m pip install -e .[test]   # Linux/macOS: .venv/bin/python
```

Entry points: `.venv\Scripts\ollama-gateway-mcp.exe` or `python -m ollama_gateway_mcp`.

Environment variables:

| Var | Required | Meaning |
|---|---|---|
| `OLLAMA_GW_STATUS_URL` | yes | Full status URL, e.g. `http://<tailscale-ip>:11434/gateway/status`. Unset -> every call returns UNKNOWN (`error: "not configured"`). |
| `OLLAMA_GW_API_KEY` | no | Sent as `Authorization: Bearer <key>`; needed only when the gateway sets `security.api_keys`. |
| `OLLAMA_GW_STATUS_TIMEOUT_S` | no | Whole-call timeout in seconds. Default 2, capped at 2 (invalid or <= 0 -> 2). |

The machine running the MCP server (the Zoo host) must have its tailnet IP in the gateway's `security.allowlist`.

## Registration

Copy the `ollama-gateway-status` entry into `mcpServers` in Zoo's global `mcp_settings.json` (recommended) or a project-local `.roo/mcp.json`. Same shape for both. Replace `<you>`, `<ts-ip>` and the path, and use the full venv path. Keep `"alwaysAllow": ["local_model_status"]` so the supervisor is not prompted on every call. The Windows entry is also in [`mcp.example.json`](mcp.example.json).

Windows:

```json
{
  "mcpServers": {
    "ollama-gateway-status": {
      "command": "C:/Users/<you>/Repos/local-llm-setup/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe",
      "args": [],
      "env": {
        "OLLAMA_GW_STATUS_URL": "http://<ts-ip>:11434/gateway/status",
        "OLLAMA_GW_STATUS_TIMEOUT_S": "2"
      },
      "alwaysAllow": ["local_model_status"],
      "disabled": false
    }
  }
}
```

macOS/Linux:

```json
{
  "mcpServers": {
    "ollama-gateway-status": {
      "command": "<repo>/ollama-gateway/mcp/.venv/bin/ollama-gateway-mcp",
      "args": [],
      "env": {
        "OLLAMA_GW_STATUS_URL": "http://<ts-ip>:11434/gateway/status",
        "OLLAMA_GW_STATUS_TIMEOUT_S": "2"
      },
      "alwaysAllow": ["local_model_status"],
      "disabled": false
    }
  }
}
```

Alternative (no entry point): `command` = `.venv\Scripts\python.exe` (Linux/macOS: `.venv/bin/python`), `args` = `["-m", "ollama_gateway_mcp"]`. If the gateway sets `security.api_keys`, add `"OLLAMA_GW_API_KEY": "<key>"` to `env`.

## Using with Hermes

Register the MCP server in `default` and `code-supervisor`, never in the workers. A delegated child gets MCP tools only from its parent, so `default` passes the tool down (`inherit_mcp_toolsets true`) and `code-supervisor` stops it (`false`). `default` must not call it. See [roles and routing](../../coding-env-setup/hermes-setup/README.md) and [setup commands](../../coding-env-setup/hermes-setup/developer-setup.md).

```bash
hermes -p default mcp add ollama-gateway-status --env OLLAMA_GW_STATUS_URL=http://<gateway-ip>:11434/gateway/status OLLAMA_GW_STATUS_TIMEOUT_S=2 -- <repo>/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe
hermes -p code-supervisor mcp add ollama-gateway-status --env OLLAMA_GW_STATUS_URL=http://<gateway-ip>:11434/gateway/status OLLAMA_GW_STATUS_TIMEOUT_S=2 -- <repo>/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe
hermes -p default config set delegation.inherit_mcp_toolsets true
hermes -p code-supervisor config set delegation.inherit_mcp_toolsets false
```

`<gateway-ip>` and `<repo>` are placeholders. On Linux or macOS the executable path is `.venv/bin/ollama-gateway-mcp`.

Hermes MCP tools are deferred, which costs one extra `tool_describe` round trip. Trust-key and 423 `LOCAL_MODEL_*` behaviour: see [developer setup §14](../../coding-env-setup/hermes-setup/developer-setup.md#14-trust-key-and-423-busy-behaviour).

## Usage

`local_model_status(cold_is_available: bool | None = None) -> dict`. `None` sends no query parameter (gateway default); `true` -> `?cold=available`; `false` -> `?cold=unavailable`.

Output contract:

```json
{"state": "IDLE|COLD|BUSY|UNKNOWN", "available": true, "busy_reason": null,
 "loaded_model": "qwen3.8-27B:163k", "cache_age_ms": 800, "source": "gateway", "error": null}
```

- `available` comes from the gateway and is not recomputed. `busy_reason`, `loaded_model` and `cache_age_ms` may be null; `busy_reason` is passed through (`inference|loading|swapping|held`).
- **Never raises.** Any failure returns `{state: "UNKNOWN", available: false, busy_reason: null, loaded_model: null, cache_age_ms: null, source: "fallback", error: "<short reason>"}`.

Routing rule (also in the tool description): `available: true` -> `qwen-worker` (local); otherwise (BUSY, UNKNOWN) -> `cloud-worker`. `COLD` means expect a model-load delay before the first token. Never wait or retry locally. Mode wiring: [`../../coding-env-setup/zoo-code-model-assignment.md`](../../coding-env-setup/zoo-code-model-assignment.md).

## Architecture

One module, [`src/ollama_gateway_mcp/server.py`](src/ollama_gateway_mcp/server.py): a FastMCP stdio server. `fetch_status` does one `GET` on the status URL (no redirects, whole-call deadline), validates `state` and `available`, and maps everything else to the fallback shape. `__main__.py` runs `main()`.

## Troubleshooting

- **`state: UNKNOWN` with `source: "fallback"`**: read `error`:
  - `not configured`: `OLLAMA_GW_STATUS_URL` is unset in the registration `env`.
  - `gateway returned HTTP 403`: the Zoo host's IP is not in the gateway `security.allowlist` (HTTP 401: API key missing or wrong, set `OLLAMA_GW_API_KEY`).
  - `connection error: ...`: gateway down, wrong IP/port, Tailscale disconnected, or firewall. Test `curl http://<tailscale-ip>:11434/gateway/health`.
  - `timeout after 2.0s`: gateway or network too slow.
  - `invalid response: ...`: URL points at something that is not the gateway status endpoint.
- **Server not green in Zoo**: check the `command` path exists (full path to the venv `.exe` or `python.exe`), the venv has the package installed, and `disabled` is `false`. Run the command by hand; it should wait silently on stdio. Check the MCP server log in Zoo's MCP settings, then restart Zoo.
- **`mcp<2` pin**: the code uses `mcp.server.fastmcp.FastMCP`, which is the 1.x API. Do not upgrade the `mcp` package to 2.x without porting `server.py`.

## Development

```powershell
cd ollama-gateway/mcp
.venv\Scripts\python -m pytest -q
```

Tests use httpx `MockTransport` (no network): state passthrough, `?cold=` mapping, API key header, each fallback path, timeout cap, and an in-process call through the MCP server API.
