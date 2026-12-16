# Ollama Gateway

A small Python (Starlette + uvicorn + httpx) gateway in front of a single-GPU Ollama host on a tailnet. Design: [`PLAN.md`](PLAN.md).

## What and why

- Forwards the Ollama API (`/api/*`) and the OpenAI-compatible API (`/v1/*`) unchanged, streaming included.
- Checks each client IP against an allowlist (optional API key too).
- Lets **one** inference request run at a time. Any other inference request is **rejected immediately** (HTTP 423 by default). There is no queue.
- Reports `IDLE` / `BUSY` / `COLD` / `UNKNOWN` from an in-memory cache at `/gateway/status`, so a multi-agent supervisor can choose local vs cloud without waiting.

The point is a fail-fast availability signal. If a caller would have to wait for the local model, it should get a quick "go to cloud" answer instead.

Network layout: Ollama listens on `127.0.0.1:11434`; the gateway listens on `<tailscale-ip>:11434`. The gateway always sends `Host: 127.0.0.1:11434` upstream, which also avoids Ollama's Host-header 403 seen with Tailscale Serve.

> **Do not use `tailscale serve --tcp=11434`** with the gateway. It hides client IPs (all connections arrive from 127.0.0.1) and conflicts with the port.

## Install

Python 3.11+.

```powershell
cd ollama-gateway
py -3.11 -m venv .venv            # Linux: python3 -m venv .venv
.venv\Scripts\pip install -e .    # Linux: .venv/bin/pip install -e .
copy gateway.example.yaml gateway.yaml
.venv\Scripts\ollama-gateway --config gateway.yaml
```

CLI: `ollama-gateway [--config|-c FILE] [--version]` (also `python -m ollama_gateway`). Config file resolution: `--config` > `OLLAMA_GW_CONFIG` > `./gateway.yaml` if present > defaults. Exit codes: `2` config error, `3` bind error.

Run as a service: [`service/install-windows.md`](service/install-windows.md) (NSSM or Task Scheduler), [`service/install-linux.md`](service/install-linux.md) (systemd, unit in [`service/ollama-gateway.service`](service/ollama-gateway.service)).

Ollama prerequisites (see the migration notes in [`../llm-server-setup/`](../llm-server-setup/llm-server-setup-README.md)): `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`. If Ollama still holds the Tailscale IP:11434 the gateway exits with code 3 ("rebind Ollama to 127.0.0.1 / remove `tailscale serve --tcp=11434`"). It never falls back to another port or to `0.0.0.0`.

## Configuration reference

YAML file, overridden by environment variables `OLLAMA_GW_<SECTION>__<KEY>` (e.g. `OLLAMA_GW_BUSY__REJECT_STATUS=503`). List values are comma-separated or a JSON array. Unknown keys are rejected. Values below are the defaults in [`src/ollama_gateway/config.py`](src/ollama_gateway/config.py); a full commented example is [`gateway.example.yaml`](gateway.example.yaml).

| Key | Default | Notes |
|---|---|---|
| `server.host` | `tailscale` | `tailscale` (resolve via `tailscale ip -4`, then psutil scan of 100.64.0.0/10), or an IP, or `0.0.0.0` (WARN logged). IPv4 only for auto-resolution. |
| `server.port` | `11434` | |
| `server.also_bind_loopback` | `false` | Also serve the same app on `127.0.0.1:<loopback_port>` (shared state). |
| `server.loopback_port` | `11435` | |
| `server.bind_retry_s` | `120` | Retry bind with backoff (1 s doubling, cap 10 s) while Tailscale comes up. |
| `upstream.base_url` | `http://127.0.0.1:11434` | |
| `upstream.connect_timeout_s` | `5` | |
| `upstream.read_timeout_s` | `600` | Covers cold model load before first byte. |
| `upstream.write_timeout_s` | `30` | |
| `upstream.forward_auth` | `false` | Forward `Authorization` upstream. |
| `security.allowlist` | `[127.0.0.1/32, ::1/128]` | IPs/CIDRs. Add tailnet peers explicitly (`100.64.0.0/10` = whole tailnet). |
| `security.admin_allowlist` | `[]` | IPs allowed on pull/push/create/copy/delete/blobs. Must also be in `allowlist`. |
| `security.trusted_proxies` | `[]` | Peers whose `X-Forwarded-For`/`X-Real-IP` is honored. |
| `security.api_keys` | `[]` | Bearer tokens; empty = disabled. |
| `security.unknown_routes` | `proxy` | `proxy` or `deny`. |
| `busy.reject_status` | `423` | WARN if retryable (408/409/429/5xx). |
| `busy.send_should_retry_false` | `true` | Send `x-should-retry: false` on BUSY rejections. |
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
| `logging.level` | `INFO` | |
| `logging.format` | `text` | `text` or `json`. |
| `logging.file` | `null` | Path for a log file. |
| `logging.access_log` | `true` | `false` suppresses access records only; counters still run. |

## Endpoints

| Path | Method | Class | Takes slot | Notes |
|---|---|---|---|---|
| `/gateway/status` | GET/HEAD | gateway | no | Cache read only, never proxied. `?cold=available\|unavailable` overrides `cold_is_available`. |
| `/gateway/health` | GET/HEAD | gateway | no | `{"status":"ok","version","uptime_s"}`. Unknown `/gateway/*` => 404, other methods => 405. |
| `/api/generate`, `/api/chat`, `/api/embed`, `/api/embeddings` | POST | inference | **yes** | |
| `/v1/chat/completions`, `/v1/completions`, `/v1/embeddings` | POST | inference | **yes** | OpenAI error shape. |
| `/`, `/api/tags`, `/api/ps`, `/api/show`, `/api/version`, `/v1/models`, `/v1/models/{id}` | * | metadata | no | Stay fast while BUSY. |
| `/api/pull`, `/api/push`, `/api/create`, `/api/copy`, `/api/delete`, `/api/blobs/*` | * | admin | no | 403 unless the IP is in `admin_allowlist`. |
| anything else | * | unknown | no | `security.unknown_routes`: proxied (WARN) or denied. |

The status endpoint is subject to the same allowlist/API key. An unload request (`keep_alive: 0`) is an inference call and takes the slot.

## Status JSON

`GET /gateway/status` always returns HTTP 200 while the gateway is up, with headers `X-Gateway-State` and (when set) `X-Gateway-Busy-Reason`. Precedence: BUSY > UNKNOWN > COLD > IDLE.

```json
{
  "state": "BUSY",
  "available": false,
  "busy_reason": "inference",
  "loaded_models": [{"name": "qwen3.5:latest", "size_vram": 11811160064, "expires_at": "2026-12-15T22:40:00Z"}],
  "loaded_model": "qwen3.5:latest",
  "current_request": {"id": "a1b2c3", "client_ip": "100.101.102.103", "client_name": "laptop-a",
                      "endpoint": "/api/chat", "model": "qwen3.5:latest",
                      "started_at": "...", "elapsed_ms": 4521, "stream": true, "previous_model": null},
  "sticky_hold": null,
  "retry_hint_ms": 45000,
  "upstream": {"reachable": true, "last_poll_at": "...", "cache_age_ms": 800, "error": null},
  "gateway": {"version": "0.1.0", "cold_is_available": true, "reject_status": 423},
  "counters": {"requests_total": 0, "served": 0, "rejected_busy": 0, "swaps": 0, "sticky_hits": 0}
}
```

(Abbreviated; the exact field set is produced by [`src/ollama_gateway/status.py`](src/ollama_gateway/status.py).)

- `busy_reason`: `inference`, `loading` (first request from COLD), `swapping` (different model loaded), `held` (another client's sticky hold).
- `available = state in available_states` (with `?cold=` applied). Branch on `available`.
- `retry_hint_ms` is informational only (never sent as `Retry-After`).
- `sticky_hold`: `{client_ip, client_name, expires_at, remaining_ms, expires_in_ms, owner}`. The status is **per caller**: the hold owner sees IDLE/COLD (its next call will succeed); everyone else sees `BUSY`/`held`.
- `counters` (reset on restart): `requests_total, by_outcome, by_route_class, served, rejected_busy, rejected_busy_by_reason, swaps, swap_denied, sticky_hits, upstream_errors, watchdog_force_releases, hold_starts, hold_expiries`.
- The status never polls Ollama on demand; a background poller (`poll_interval_s`) fills the cache.

## Error responses

All gateway-generated errors carry `Cache-Control: no-store` and `x-should-retry: false`, and **never** `Retry-After`.

| Status | Code | When | `X-Gateway-State` |
|---|---|---|---|
| 423 (`busy.reject_status`) | `LOCAL_MODEL_BUSY` | slot taken or held; also sends `X-Gateway-Busy-Reason`, `X-Gateway-Retry-Hint-Ms` | `BUSY` |
| 423 | `LOCAL_MODEL_SWAP_DENIED` | `swap_policy` denies the model | current state |
| 502 | `LOCAL_MODEL_UNAVAILABLE` | Ollama unreachable | `UNKNOWN` |
| 504 | `LOCAL_MODEL_TIMEOUT` | read timeout from Ollama | `UNKNOWN` |
| 403 | `forbidden` | IP not allowlisted / admin route | none |
| 401 | `unauthorized` | missing/bad API key (`WWW-Authenticate: Bearer`) | none |

Ollama paths (`/api/*`):

```json
{"error": "local model busy (LOCAL_MODEL_BUSY): route this request to a cloud model; do not retry",
 "code": "LOCAL_MODEL_BUSY", "state": "BUSY", "busy_reason": "inference", "retry_hint_ms": 45000}
```

OpenAI paths (`/v1/*`):

```json
{"error": {"message": "local model busy (LOCAL_MODEL_BUSY): ...", "type": "local_model_busy",
           "code": "LOCAL_MODEL_BUSY", "param": null},
 "gateway": {"state": "BUSY", "busy_reason": "inference", "retry_hint_ms": 45000}}
```

Swap denial adds `requested_model` and `loaded_model`. 403/401 bodies: `{"error": "forbidden", "client_ip": "..."}` (OpenAI paths use the envelope with `gateway.client_ip`). Every response carries `X-Request-Id`; proxied responses without a gateway state header get `X-Gateway-State`.

A caller tells a routing signal from a real failure: `X-Gateway-State: BUSY` **or** `code` in `LOCAL_MODEL_BUSY | LOCAL_MODEL_SWAP_DENIED | LOCAL_MODEL_UNAVAILABLE | LOCAL_MODEL_TIMEOUT` => go to cloud, do not retry locally. Anything else (400, 401, 403) is a real error.

## Sticky hold

After a **successful** inference request the slot stays reserved for the same client IP for `busy.sticky_hold_s` (30 s). The owner's next request takes the slot immediately and resets the hold; other clients get 423 with `busy_reason: held`. Errors, disconnects and forced releases do not start a hold. This protects multi-turn agent tasks during tool runs between LLM calls, without client changes. Limitation: two agents behind the same IP share the hold. `0` disables it.

## Swap policy

The `model` field of the request body is normalized (`:latest` added if no tag) and compared to the loaded model.

- `allow` (default): swaps and loads proceed; `busy_reason` is `loading` or `swapping`; counted and logged.
- `deny`: a real swap (another model is loaded) is rejected with `LOCAL_MODEL_SWAP_DENIED`. Loading from COLD and an unknown cache pass.
- `allowlist_only`: only models in `models.allowed` are accepted in any state.

Bodies over 32 MiB are not inspected: forwarded under `allow`, denied (fail closed) otherwise. Bodies without a parsable model are forwarded unchanged.

## Security

- **Allowlist** (`security.allowlist`): checked against the socket peer before any body is read. Default is loopback only; add tailnet peers explicitly.
- **Admin routes** are 403 unless the IP is in `security.admin_allowlist` (which does not bypass `allowlist`).
- **Trusted proxies**: `X-Forwarded-For`/`X-Real-IP` are honored only if the peer is in `security.trusted_proxies` (right-most untrusted hop). Uvicorn runs with proxy headers off.
- **API key** (`security.api_keys`): when set, `Authorization: Bearer <key>` is required (also on `/gateway/*`). Check order: allowlist (403) -> key (401) -> admin (403). `Authorization` is not forwarded to Ollama unless `upstream.forward_auth`.
- Traffic between tailnet devices is encrypted by Tailscale; the gateway itself speaks plain HTTP.

## Logging and counters

One access record per request after the response finishes (streams log once at the end), logger `ollama_gateway.access`, fields: `client_ip, client_name, method, path, route_class, model, status, outcome, busy_reason, duration_ms, ttfb_ms, bytes, request_id`. Outcomes: `ok, rejected_busy, rejected_swap, forbidden, unauthorized, upstream_unavailable, timeout, error, disconnect, not_found`. A mid-stream upstream failure logs status 200 with outcome `error`/`timeout`. `logging.format: json` merges these as top-level fields; `logging.file` enables rotation. Counters are exposed in `/gateway/status` (`counters`); there is no separate metrics endpoint.

## Client routing (supervisor integration)

The supervisor decides once per chunk, before delegating. Use the MCP tool `local_model_status` (planned H1; until then a plain `GET`):

```bash
curl -s -m 2 "http://<TS_IP>:11434/gateway/status?cold=available"
```

Any timeout, connection error, non-200 or unparsable body is treated as `UNKNOWN`.

| `state` | `available` (default) | Route chunk to | Notes |
|---|---|---|---|
| `IDLE` | true | local (`qwen-worker`) | Model loaded; fastest. |
| `COLD` | true (false with `cold_is_available=false`) | local, or cloud if COLD counts as unavailable | Expect a model-load delay before the first token. |
| `BUSY` | false | cloud (`cloud-worker`) | Includes `busy_reason: held`. Never wait. |
| `UNKNOWN` | false | cloud (`cloud-worker`) | Ollama down, stale cache, gateway unreachable, tool timed out. |

The check is advisory. If the send itself returns 423 / `LOCAL_MODEL_BUSY` (or another `LOCAL_MODEL_*` code), resend the same chunk to cloud immediately: no local retry, no sleep.

```bash
curl -si http://<TS_IP>:11434/api/chat -H 'Content-Type: application/json' \
  -d '{"model":"qwen3.5:latest","messages":[{"role":"user","content":"hi"}],"stream":false}'
# 423 + X-Gateway-State: BUSY + "code":"LOCAL_MODEL_BUSY"  => send to cloud
```

> **Turn OFF Zoo's "auto-retry failed API requests" for the local (Simple) profile.** Zoo retries *any* failure after a delay regardless of status code; that is hidden waiting the gateway cannot prevent. The worker should end the task, and the supervisor re-delegates the same brief (or the remaining scope plus the partial report) to `cloud-worker`. The supervisor/mode/MCP pieces (H1-H5) are separate work; see PLAN.md §11-12.

## Known limitations

- **Local `ollama run` and any client talking directly to Ollama on `127.0.0.1:11434` bypass the gateway** and are not tracked as BUSY (`/api/ps` will still show the model loaded). Workaround: point local tools at the loopback listener (`server.also_bind_loopback: true`, default `127.0.0.1:11435`, `OLLAMA_HOST=127.0.0.1:11435 ollama run <model>`). Add `127.0.0.1/32` to the allowlist (default).
- The sticky hold is keyed on IP only.
- `/api/ps` requests proxied from clients do not refresh the status cache (the poller does).
- Counters reset on restart.

## Smoke checklist

1. `/gateway/health` and `/gateway/status` from an allowlisted peer return 200; from a non-listed peer, 403.
2. `curl` an inference call: 200. Two simultaneous calls: one 200, one 423 in a few ms.
3. Stop Ollama: status becomes `UNKNOWN` within about `poll_interval_s + poll_timeout_s`; inference returns 502 `LOCAL_MODEL_UNAVAILABLE`.
4. Continue / Open WebUI / Zoo (auto-retry off) work against `http://<TS_IP>:11434`.
5. A 423 is displayed sensibly by each client in use; if not, change `busy.reject_status` per deployment.

## Tests

```powershell
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest -q
```
