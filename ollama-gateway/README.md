# Ollama Gateway

A small Python (Starlette + uvicorn + httpx) reverse proxy in front of a single-GPU Ollama host on a tailnet. It forwards the Ollama (`/api/*`) and OpenAI-compatible (`/v1/*`) APIs unchanged, checks each client IP against an allowlist, and lets **one** inference request run at a time. Any other inference request is **rejected immediately** (HTTP 423 by default); there is no queue. `/gateway/status` reports `IDLE` / `BUSY` / `COLD` / `UNKNOWN` from an in-memory cache, so a supervisor agent can choose local vs cloud without waiting. The point is a fail-fast availability signal: a caller that would have to wait for the local model gets a quick "go to cloud" answer instead.

This README is the main reference for the gateway. The original planning document is archived at [`archive/PLAN.md`](archive/PLAN.md) (historical, superseded). The MCP status tool lives in [`mcp/`](mcp/README.md).

## Quick start

Python 3.11+. On the Ollama host:

1. Bind Ollama to loopback and limit it to one request/model, then restart Ollama (see [Installation](#installation)).
2. Remove any `tailscale serve --tcp=11434` forwarder.
3. Install and run:

   ```powershell
   cd ollama-gateway
   py -3.11 -m venv .venv            # Linux: python3 -m venv .venv
   .venv\Scripts\pip install -e .    # Linux: .venv/bin/pip install -e .
   copy gateway.example.yaml gateway.yaml   # add your tailnet peers to security.allowlist
   .venv\Scripts\ollama-gateway --config gateway.yaml
   ```

4. From an allowlisted peer: `curl http://<tailscale-ip>:11434/gateway/status`.

## Installation

Network layout: Ollama listens on `127.0.0.1:11434`; the gateway listens on `<tailscale-ip>:11434`. The gateway always sends `Host: 127.0.0.1:11434` upstream, which also avoids Ollama's Host-header 403 seen with Tailscale Serve.

1. **venv and package** (Python 3.11+): `py -3.11 -m venv .venv`, then `.venv\Scripts\pip install -e .` (Linux: `python3 -m venv .venv`, `.venv/bin/pip install -e .`).
2. **Config**: copy [`gateway.example.yaml`](gateway.example.yaml) to `gateway.yaml` (git-ignored). Add tailnet peers (or `100.64.0.0/10`) to `security.allowlist`; the default allows loopback only. Config resolution: `--config`/`-c` > `OLLAMA_GW_CONFIG` > `./gateway.yaml` if present > defaults.
3. **Rebind Ollama to loopback** (Windows, then quit and restart Ollama):

   ```powershell
   setx OLLAMA_HOST "127.0.0.1:11434"
   setx OLLAMA_NUM_PARALLEL "1"
   setx OLLAMA_MAX_LOADED_MODELS "1"
   ```

   `OLLAMA_NUM_PARALLEL=1` and `OLLAMA_MAX_LOADED_MODELS=1` keep Ollama consistent with the gateway's one-slot model. On Linux set the same variables in the systemd override ([`service/install-linux.md`](service/install-linux.md), [`../llm-server-setup/`](../llm-server-setup/llm-server-setup-README.md)).
4. **Remove the Tailscale TCP forwarder**: `tailscale serve --tcp=11434 off`. It hides client IPs (every connection arrives from 127.0.0.1) and occupies the port. Do not use `tailscale serve reset` unless you want to drop all Serve config.
5. **Run as a service**: [`service/install-windows.md`](service/install-windows.md) (NSSM or Task Scheduler) or [`service/install-linux.md`](service/install-linux.md) (systemd, unit in [`service/ollama-gateway.service`](service/ollama-gateway.service)).

CLI: `ollama-gateway [--config|-c FILE] [--version]` (also `python -m ollama_gateway`). Exit codes: `2` config error, `3` bind error. The gateway never falls back to another port or to `0.0.0.0`.

## Usage

### Pointing clients at the gateway

Use `http://<tailscale-ip>:11434` (Ollama API) or `http://<tailscale-ip>:11434/v1` (OpenAI-compatible) exactly as you would raw Ollama. The client's tailnet IP must be in `security.allowlist`.

### Status and routing

`GET /gateway/status` returns HTTP 200 while the gateway is up. Branch on `available`; `?cold=available|unavailable` overrides `status.cold_is_available` for that call.

```bash
curl -s -m 2 "http://<tailscale-ip>:11434/gateway/status?cold=available"
```

```json
{
  "state": "BUSY",
  "available": false,
  "busy_reason": "inference",
  "loaded_models": [{"name": "qwen3.8-27B:163k", "size_vram": 11811160064, "expires_at": "2026-12-15T22:40:00Z"}],
  "loaded_model": "qwen3.8-27B:163k",
  "current_request": {"id": "a1b2c3", "client_ip": "100.101.102.103", "client_name": "laptop-a",
                      "endpoint": "/api/chat", "model": "qwen3.8-27B:163k",
                      "started_at": "...", "elapsed_ms": 4521, "stream": true, "previous_model": null},
  "sticky_hold": null,
  "retry_hint_ms": 45000,
  "counters": {"requests_total": 0, "served": 0, "rejected_busy": 0, "swaps": 0, "sticky_hits": 0},
  "upstream": {"reachable": true, "last_poll_at": "...", "cache_age_ms": 800, "error": null},
  "gateway": {"version": "0.1.0", "cold_is_available": true, "reject_status": 423}
}
```

(Abbreviated; the exact fields come from [`src/ollama_gateway/status.py`](src/ollama_gateway/status.py). `counters` also has `by_outcome`, `by_route_class`, `rejected_busy_by_reason`, `swap_denied`, `upstream_errors`, `watchdog_force_releases`, `hold_starts`, `hold_expiries`; they reset on restart.)

Headers: `X-Gateway-State` and, when set, `X-Gateway-Busy-Reason`. `busy_reason` is `inference`, `loading` (first request from COLD), `swapping` (a different model is loaded) or `held` (another client's sticky hold). `retry_hint_ms` is informational and is never sent as `Retry-After`.

| `state` | `available` (default) | Route chunk to | Notes |
|---|---|---|---|
| `IDLE` | true | local (`qwen-worker`) | Model loaded; fastest. |
| `COLD` | true (false when COLD is unavailable) | local, or cloud if COLD counts as unavailable | No model loaded; expect a load delay before the first token. |
| `BUSY` | false | cloud (`cloud-worker`) | Includes `busy_reason: held`. Never wait. |
| `UNKNOWN` | false | cloud (`cloud-worker`) | Ollama down, stale cache (`status.stale_after_s`), gateway unreachable, or the check timed out. |

The check is advisory. Any timeout, connection error, non-200 or unparsable body is treated as `UNKNOWN`.

### `LOCAL_MODEL_*` responses

All gateway-generated errors carry `Cache-Control: no-store` and `x-should-retry: false`, and **never** `Retry-After`.

| Status | Code | When |
|---|---|---|
| 423 (`busy.reject_status`) | `LOCAL_MODEL_BUSY` | Slot taken or held. Also sends `X-Gateway-State: BUSY`, `X-Gateway-Busy-Reason`, `X-Gateway-Retry-Hint-Ms`. |
| 423 | `LOCAL_MODEL_SWAP_DENIED` | `models.swap_policy` rejects the requested model. |
| 502 | `LOCAL_MODEL_UNAVAILABLE` | Ollama unreachable. |
| 504 | `LOCAL_MODEL_TIMEOUT` | Ollama did not answer within `upstream.read_timeout_s`. |
| 403 / 401 | `forbidden` / `unauthorized` | IP not allowlisted or admin route / missing or bad API key. Real errors, not routing signals. |

```json
{"error": "local model busy (LOCAL_MODEL_BUSY): route this request to a cloud model; do not retry",
 "code": "LOCAL_MODEL_BUSY", "state": "BUSY", "busy_reason": "inference", "retry_hint_ms": 45000}
```

`/v1/*` paths use the OpenAI envelope: `{"error": {"message", "type": "local_model_busy", "code", "param": null}, "gateway": {"state", ...}}`. Any `LOCAL_MODEL_*` code or `X-Gateway-State: BUSY` means: resend to cloud immediately, no local retry, no sleep. Every response carries `X-Request-Id`.

### Zoo auto-retry

> **Turn OFF "auto-retry failed API requests" for the Local profile in Zoo.** Zoo retries *any* failure after a delay regardless of status code; that is hidden waiting the gateway cannot prevent. The worker should end the task, and the supervisor re-delegates the same brief (or the remaining scope plus the partial report) to `cloud-worker`. Profiles and mode bindings: [`../coding-env-setup/zoo-code-model-assignment.md`](../coding-env-setup/zoo-code-model-assignment.md).

### Sticky hold

After a **successful** inference request the slot stays reserved for the same client IP for `busy.sticky_hold_s` (30 s). The owner's next request takes the slot immediately and resets the hold; other clients get 423 with `busy_reason: held`. Errors, disconnects, swap denials and forced releases do not start a hold. This protects multi-turn agent tasks during tool runs between LLM calls without client changes. Status is **per caller**: the owner sees IDLE/COLD (its next call will succeed), everyone else sees `BUSY`/`held`. Two agents behind one IP share the hold. `0` disables it.

### MCP tool

Supervisors should not hand-roll the `curl` above: use the MCP tool `local_model_status` ([`mcp/README.md`](mcp/README.md)).

## Configuration reference

YAML file, overridden by environment variables `OLLAMA_GW_<SECTION>__<KEY>` (e.g. `OLLAMA_GW_BUSY__REJECT_STATUS=503`). Precedence: env > YAML > defaults. List values are comma-separated or a JSON array. Unknown keys are rejected. Defaults below are from [`src/ollama_gateway/config.py`](src/ollama_gateway/config.py); the commented example is [`gateway.example.yaml`](gateway.example.yaml).

| Key | Default | Notes |
|---|---|---|
| `server.host` | `tailscale` | `tailscale` (via `tailscale ip -4`, then psutil scan of 100.64.0.0/10; IPv4 only), an IP, or `0.0.0.0` (WARN logged). |
| `server.port` | `11434` | |
| `server.also_bind_loopback` | `false` | Also serve the same app (shared state) on `127.0.0.1:<loopback_port>`. |
| `server.loopback_port` | `11435` | |
| `server.bind_retry_s` | `120` | Retry resolving the Tailscale IP (1 s doubling, cap 10 s). |
| `upstream.base_url` | `http://127.0.0.1:11434` | |
| `upstream.connect_timeout_s` | `5` | |
| `upstream.read_timeout_s` | `600` | Covers cold model load before first byte. |
| `upstream.write_timeout_s` | `30` | |
| `upstream.forward_auth` | `false` | Forward `Authorization` upstream. |
| `security.allowlist` | `[127.0.0.1/32, ::1/128]` | IPs/CIDRs. `100.64.0.0/10` = whole tailnet. |
| `security.admin_allowlist` | `[]` | IPs allowed on pull/push/create/copy/delete/blobs; must also be in `allowlist`. |
| `security.trusted_proxies` | `[]` | Peers whose `X-Forwarded-For`/`X-Real-IP` is honored. |
| `security.api_keys` | `[]` | Bearer tokens; empty = disabled. |
| `security.unknown_routes` | `proxy` | `proxy` (WARN) or `deny` (404). |
| `busy.reject_status` | `423` | 400-599. WARN if retried by common clients (408/409/429/5xx). |
| `busy.send_should_retry_false` | `true` | Send `x-should-retry: false` on gateway rejections. |
| `busy.sticky_hold_s` | `30` | `0` disables. |
| `busy.inference_max_duration_s` | `1800` | Watchdog force-release. |
| `models.swap_policy` | `allow` | `allow` / `deny` / `allowlist_only`. |
| `models.allowed` | `[]` | Used by `allowlist_only`. |
| `status.poll_interval_s` | `5` | Background `/api/ps` poll. |
| `status.poll_timeout_s` | `1` | |
| `status.stale_after_s` | `15` | Older cache => `UNKNOWN`. |
| `status.cold_is_available` | `true` | `false` removes `COLD` from `available_states`. |
| `status.available_states` | `[IDLE, COLD]` | |
| `clients` | `{}` | IP -> friendly name (status/logs). |
| `logging.level` | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL`. |
| `logging.format` | `text` | `text` or `json`. |
| `logging.file` | `null` | Rotating log file. Fixed at 10 MB x 5 backups (`RotatingFileHandler` in `logging_setup.py`); not configurable. |
| `logging.access_log` | `true` | `false` suppresses access records only; counters still run. |

Swap policy: the request's `model` is normalized (`:latest` added if no tag) and compared with the loaded model. `allow` lets swaps/loads through; `deny` rejects a real swap (another model loaded) but passes loads from COLD and unknown cache; `allowlist_only` accepts only `models.allowed`. Bodies over 32 MiB are not inspected (forwarded under `allow`, denied otherwise).

## Architecture

```mermaid
graph LR
    C[Client on tailnet] -->|"&lt;tailscale-ip&gt;:11434"| G[ollama-gateway]
    L[Local tools] -.->|optional loopback listener 127.0.0.1:11435| G
    G -->|"127.0.0.1:11434"| O[Ollama]
    G -.->|poll /api/ps| O
    S[Supervisor / MCP tool] -->|GET /gateway/status| G
```

Request path: security middleware (allowlist 403 -> API key 401 -> admin 403) -> route classification -> for inference, take the slot or reject -> swap policy -> stream to Ollama. Access logging wraps everything.

State machine, evaluated in this precedence: **BUSY** (slot taken or held for another client) > **UNKNOWN** (poll failed or cache older than `stale_after_s`) > **COLD** (reachable, no model loaded) > **IDLE** (a model is loaded). `/gateway/status` only reads in-memory state; a background poller (`poll_interval_s`, woken after every slot release) fills the cache.

| Path | Method | Class | Takes slot | Notes |
|---|---|---|---|---|
| `/gateway/status`, `/gateway/health` | GET/HEAD | gateway | no | Never proxied. Other `/gateway/*` => 404, other methods => 405. |
| `/api/generate`, `/api/chat`, `/api/embed`, `/api/embeddings` | POST | inference | **yes** | |
| `/v1/chat/completions`, `/v1/completions`, `/v1/embeddings` | POST | inference | **yes** | OpenAI error shape. |
| `/`, `/api/tags`, `/api/ps`, `/api/show`, `/api/version`, `/v1/models`, `/v1/models/{id}` | * | metadata | no | Stay fast while BUSY. |
| `/api/pull`, `/api/push`, `/api/create`, `/api/copy`, `/api/delete`, `/api/blobs/*` | * | admin | no | 403 unless the IP is in `admin_allowlist`. |
| anything else | * | unknown | no | `security.unknown_routes`. |

An unload request (`keep_alive: 0`) is an inference call and takes the slot.

| Module (`src/ollama_gateway/`) | Role |
|---|---|
| `cli.py`, `__main__.py` | Entry point, exit codes. |
| `config.py` | Pydantic settings, YAML + env. |
| `bind.py` | Tailscale IP resolution, listeners, bind errors. |
| `routes.py` | Route classes, app factory, slot/swap handling. |
| `middleware.py`, `netutil.py` | Allowlist, API key, admin routes, client IP. |
| `slot.py` | One-slot lease, sticky hold, watchdog. |
| `status.py` | `/api/ps` poller, state derivation, status document. |
| `models.py` | Body buffering, model extraction, swap policy. |
| `proxy.py` | Streaming upstream forwarder. |
| `errors.py` | Error bodies (Ollama and OpenAI shapes). |
| `access_log.py`, `logging_setup.py`, `metrics.py` | Access records, logging, counters. |

Security notes: the allowlist is checked against the socket peer before any body is read; `X-Forwarded-For` is honored only from `trusted_proxies`; with `api_keys` set, `Authorization: Bearer <key>` is required on every path including `/gateway/*`. Traffic between tailnet devices is encrypted by Tailscale; the gateway itself speaks plain HTTP.

## Troubleshooting

- **Exit code 3, "address already in use"**: Ollama (or a Serve forwarder) still holds `<tailscale-ip>:11434`. Rebind Ollama (`OLLAMA_HOST=127.0.0.1:11434`), run `tailscale serve --tcp=11434 off`, restart Ollama, then the gateway. Also exit 3: no Tailscale address after `bind_retry_s` (is Tailscale running and logged in?).
- **Exit code 2**: config error (unknown key, bad IP/CIDR, missing file). The message is printed to stderr.
- **COLD when you expected IDLE**: compare `/gateway/status` with `http://127.0.0.1:11434/api/ps` on the host. If `/api/ps` is empty the model really unloaded: check the client's `keep_alive` (a `keep_alive: 0` request, or Ollama's 5 min default, unloads it). To see what the gateway observed, set `logging.file` and `logging.level: DEBUG` and restart (poll failures are logged at DEBUG).
- **403 `forbidden`**: the client IP is not in `security.allowlist` (or an admin route without `admin_allowlist`). The response body shows `client_ip`; the log has `denied ... not in allowlist (peer=...)`. Add the IP/CIDR and restart. Behind a proxy, set `trusted_proxies`.
- **`UNKNOWN`**: Ollama is down or unreachable, or the cache is stale. Check `upstream.error` in the status JSON and `curl http://127.0.0.1:11434/api/version` on the host. Inference then returns 502 `LOCAL_MODEL_UNAVAILABLE`.
- **Local `ollama run` bypasses the gateway**: direct use of `127.0.0.1:11434` is not tracked as BUSY. Set `server.also_bind_loopback: true` and use `OLLAMA_HOST=127.0.0.1:11435 ollama run <model>` (loopback is allowlisted by default).
- **Restart the Windows scheduled task**: `Stop-ScheduledTask ollama-gateway; Start-ScheduledTask ollama-gateway`. Linux: `sudo systemctl restart ollama-gateway`.
- **Clients show 423 oddly**: if a client mishandles 423, change `busy.reject_status` (note retryable codes can cause hidden retries).
- **A `qwen-worker` task retries forever with `MODEL_NO_ASSISTANT_MESSAGES`** ("The language model did not provide any assistant messages"): this is not a gateway fault. The gateway returns 200 and its counters show no `upstream_errors`. The local model spends its whole output on reasoning and never produces a reply or tool call, and Zoo resends the identical request. It happens on large briefs (for example "write a 200-line file in one go"). The supervisor cannot see a running child task, and the gateway's `busy.inference_max_duration_s` watchdog does not stop it, because each attempt ends on its own. To recover, stop the worker task in Zoo and tell the supervisor it failed; it re-delegates the remaining work to `cloud-worker`. To prevent it:
  - keep briefs small (the supervisor instructions cap one change at about 150 lines);
  - keep reasoning effort on the Local profile at `low`;
  - switch the Local profile's reasoning effort off if it still happens.
  
  To confirm the cause, open the stuck task's history in Zoo (or its `ui_messages.json` under Zoo's `globalStorage/.../tasks/<task-id>/`): repeated `MODEL_NO_ASSISTANT_MESSAGES` errors with large `tokensOut` per attempt and identical `tokensIn` mean this loop.

## Development

```powershell
cd ollama-gateway
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest -q
```

Tests use a fake Ollama (`tests/fake_ollama.py`); no real Ollama needed.

## Design notes / deviations from the original plan

The original plan is archived at [`archive/PLAN.md`](archive/PLAN.md). The points below are the ones that differ from it or that the code settles:

- **Bind:** the gateway never falls back to another port (for example 11435) or to `0.0.0.0`. An address-in-use error exits with code 3. The plan's fallback is not implemented, since a silent port change would break clients. Resolution is IPv4 only (100.64.0.0/10) and lives in `bind.py`.
- **Loopback listener:** `server.also_bind_loopback` runs a second uvicorn server on the same event loop and app, so the lifespan runs once. Signals are handled by the primary server only.
- **Auth order:** allowlist (403) -> API key (401) -> admin routes (403). Security rejections carry `x-should-retry: false` and `Cache-Control: no-store` but no `X-Gateway-State`, because they are not model-state signals. OpenAI paths get the OpenAI error envelope.
- **Retry-hint:** `X-Gateway-Retry-Hint-Ms` is the rolling mean of the last 20 `ok` inference durations minus elapsed time, clamped to 1 s-300 s, default 45 s with no history. It is never sent as `Retry-After`.
- **Sticky hold:** keyed by socket IP. The hold owner's status shows `busy_reason: null`; other callers see `BUSY` / `held`. Expiry notifies the poller so the post-hold state is refreshed promptly.
- **Access log:** one record per request, logged after the response finishes, so streams log once. Outcomes include `ok`, `rejected_busy`, `rejected_swap`, `forbidden`, `unauthorized`, `upstream_unavailable`, `timeout`, `error`, `disconnect`, `not_found`. A mid-stream failure still shows HTTP 200 in the log; the `outcome` field shows the failure.
- **Counters:** exposed only in the `counters` block of `/gateway/status` (there is no `/gateway/metrics`). They reset on restart.
- **Polling:** the poller skips polls only while a request is running, not during a hold. Requests proxied from clients to `/api/ps` do not update the cache; the poller refreshes it.
- **Model extraction:** malformed JSON or a missing `model` is forwarded unchanged and treated as `inference`. Bodies over 32 MiB are not inspected (forwarded under `allow`, denied otherwise).
- **Unknown routes:** handled by `routes.py` (`proxy` default, logged at WARN); the plan's `404` option is `security.unknown_routes: deny`.
- **Not done from the plan:** the `ollama` Python SDK check and the separate test files named in the plan. Tests live in `tests/test_*.py` (for example `test_busy_slot.py`, `test_status.py`, `test_observability.py`, `test_sticky_hold.py`).
- **Not covered by the code:** a manual smoke checklist and a `/gateway/metrics` endpoint are not in the repo.
