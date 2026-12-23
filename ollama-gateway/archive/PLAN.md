> **Archived: historical, superseded by [`../README.md`](../README.md).** This was the original implementation plan (pre-code). The gateway code and its README are the reference. Known errors in this document:
> - Test filenames in §7, §9 and D9 (e.g. `test_busy_reject.py`, `test_release_cancel.py`, `test_status_state.py`, `test_status_latency.py`, `test_allowlist.py`, `test_routes.py`) were not kept. The real files are in `ollama-gateway/tests/` (see the M4–M9 notes in §7 and §D7 for the mapping).
> - The cloud-worker profile and model in §12.2 (for example `copilot/claude-sonnet-5.5`) are planning values and may not match the current `zoo-code-settings.json` / `zoo-code-model-assignment.md`.
> - Milestone status, "plan only" wording and Approved/Removed notes are out of date.
> - Relative links were adjusted for this location (`archive/`).

# Ollama Gateway: Implementation Plan

An OS-agnostic Python gateway that sits in front of a single-GPU Ollama host on the tailnet. It:

- forwards the Ollama and OpenAI-compatible APIs unchanged
- checks each client IP against an allowlist
- allows only one inference request at a time and **rejects** other requests right away instead of queueing them
- reports `IDLE` / `BUSY` / `COLD` / `UNKNOWN` status quickly, so a multi-agent supervisor can choose between the local model and a cloud model without waiting

> Status: **plan only**. This document contains no application code.
>
> **Approved: the sticky hold (D10, milestone M6), default `busy.sticky_hold_s = 30`.** Every other milestone is still designed to work without M6.

**Purpose.** The gateway gives a fail-fast availability signal for multi-agent routing. It is not a queue. If a caller would have to wait for the local model, the gateway has failed at its job. When the local model is busy, the caller should get a quick, unambiguous "go to cloud" answer.

---

## 1. Current state (from repo docs)

| Aspect | Windows dev desktop ([`windows-ollama-setup.md`](../../llm-server-setup/windows-ollama-setup.md)) | Linux server ([`llm-server-setup.sh`](../../llm-server-setup/llm-server-setup.sh), [`llm-server.conf`](../../llm-server-setup/llm-server.conf)) |
|---|---|---|
| Ollama bind | `127.0.0.1:11434` (default) | `OLLAMA_HOST=0.0.0.0:11434` via systemd override |
| Remote access | `tailscale serve --bg --tcp=11434 tcp://localhost:11434` | Direct access on `tailscale0`, which UFW allows |
| Keep-alive | Optional `OLLAMA_KEEP_ALIVE=30m` or `-1` | Default (5m) |
| `OLLAMA_MAX_LOADED_MODELS` / `OLLAMA_NUM_PARALLEL` | **Not set** | **Not set** |
| Known issue | The Host header is preserved through TCP Serve, so Ollama can return 403. The docs say "a reverse proxy that rewrites Host may be needed." | — |

Implications:

1. **Tailscale Serve TCP forwarding hides the client IP.** Every connection would reach the gateway from `127.0.0.1`, which makes an IP allowlist useless. The gateway must **bind directly to the Tailscale IP**. The existing `serve` forwarder on 11434 must be removed.
2. On Linux, Ollama must be rebound from `0.0.0.0` to `127.0.0.1`.
3. The gateway always sends `Host: 127.0.0.1:11434` upstream. This also fixes the documented 403 Host-header problem.
4. Recommended Ollama env: `OLLAMA_NUM_PARALLEL=1` and `OLLAMA_MAX_LOADED_MODELS=1`. These match the hardware and serve as a second line of defense behind the gateway.

---

## 2. Architecture

```mermaid
flowchart LR
    subgraph Tailnet
        C1[Code supervisor harness]
        C2[Qwen worker - Zoo]
        C3[Open WebUI or curl]
    end
    subgraph Host[LLM host - Windows or Linux]
        GW[Gateway - uvicorn on TS_IP port 11434]
        subgraph GWInternals[Gateway internals]
            AL[IP allowlist middleware]
            RT[Router - classify route]
            SL[Busy slot - non-blocking try-acquire]
            ST[Status cache plus background ps poller]
            PX[Streaming proxy - httpx]
        end
        OL[Ollama on 127.0.0.1 port 11434]
        GPU[(GPU - one model)]
    end
    C1 --> GW
    C2 --> GW
    C3 --> GW
    GW --> AL --> RT
    RT -->|metadata| PX
    RT -->|inference| SL --> PX
    SL -->|slot taken| RJ[Immediate BUSY rejection]
    RT -->|gateway status - cache read only| ST
    PX --> OL --> GPU
    ST -->|background poll api ps| OL
```

Port choice: the gateway takes over **11434 on the Tailscale IP**. Ollama keeps 11434 on loopback. The two bind to different interfaces, so the ports don't conflict and clients keep their existing URLs. If binding on the same port fails (for example because Ollama was left on `0.0.0.0`), fall back to `11435`. The port is configurable.

---

## 3. State machine

The reported state is derived from these inputs:

- `slot_holder`: the active inference request, or none
- `sticky_owner`: the client that holds a short post-request hold (D10), with its expiry, or none
- `ps_result`: the last `/api/ps` poll result, with a timestamp
- `upstream_ok`: whether Ollama was reachable on the last poll or proxy call

Precedence: **BUSY > UNKNOWN > COLD > IDLE**. BUSY comes first because a running request (or an active sticky hold) proves the slot is taken, even if a poll just failed.

```mermaid
stateDiagram-v2
    [*] --> UNKNOWN : startup before first poll
    UNKNOWN --> COLD : ps ok and no models
    UNKNOWN --> IDLE : ps ok and model loaded
    COLD --> BUSY : inference acquires slot
    IDLE --> BUSY : inference acquires slot
    UNKNOWN --> BUSY : inference acquires slot
    BUSY --> BUSY : request ends, sticky hold starts
    BUSY --> IDLE : slot and hold released, ps shows model
    BUSY --> COLD : slot and hold released, ps shows none
    BUSY --> UNKNOWN : slot released, upstream error
    IDLE --> COLD : keep_alive expired, poll shows none
    IDLE --> UNKNOWN : poll fails or cache stale
    COLD --> UNKNOWN : poll fails or cache stale
```

Sub-states are reported as `busy_reason`, not as top-level states:

- `inference`: a normal request is running.
- `loading`: the first request after COLD. This is set until the first upstream byte arrives.
- `swapping`: the request names a model that differs from the loaded model.
- `held`: no request is running, but a sticky hold (D10) reserves the slot for the agent that just used it.

**Polling (background only):**

- A background task polls `/api/ps` every `status.poll_interval_s` (default 5s), with a hard timeout of `status.poll_timeout_s` (default 1s).
- It also polls right after each slot release, without blocking the release.
- It skips the poll while BUSY, because the state is already known.
- The status endpoint **never** polls on demand. If the cache is older than `status.stale_after_s` (default 15s) and no request holds the slot, the reported state is `UNKNOWN`.
- Startup state is `UNKNOWN` until the first poll succeeds or times out.

**Answer to "is the local model available?":** `available = state in status.available_states`. The default set is `[IDLE, COLD]`. Callers that care about latency can treat COLD as unavailable, either in the config or per request (§6, D6).

Requests that bypass the gateway (for example local `ollama run`) are not tracked as BUSY. `/api/ps` still shows the model as loaded. This is a known limitation (Q6).

---

## 4. Endpoint table

| Path | Method | Class | Takes busy slot | Notes |
|---|---|---|---|---|
| `/gateway/status` | GET | gateway | no | State JSON (D6). Reads the cache only. Never waits on the lock or on Ollama. Never proxied. |
| `/gateway/health` | GET | gateway | no | Liveness of the gateway process only. |
| `/api/generate` | POST | inference | **yes** | NDJSON stream. Special case: an empty prompt with `keep_alive: 0` is an unload request (see below). |
| `/api/chat` | POST | inference | **yes** | NDJSON stream |
| `/api/embed` | POST | inference | **yes** | Uses the GPU and can swap the model |
| `/api/embeddings` | POST | inference | **yes** | Legacy endpoint |
| `/v1/chat/completions` | POST | inference | **yes** | SSE when `stream:true`. BUSY rejection uses the OpenAI error shape. |
| `/v1/completions` | POST | inference | **yes** | SSE. OpenAI error shape. |
| `/v1/embeddings` | POST | inference | **yes** | OpenAI error shape |
| `/v1/models`, `/v1/models/{id}` | GET | metadata | no | |
| `/api/tags` | GET | metadata | no | |
| `/api/ps` | GET | metadata | no | Raw passthrough. Also updates the status cache. |
| `/api/show` | POST | metadata | no | |
| `/api/version` | GET | metadata | no | |
| `HEAD /`, `GET /` | — | metadata | no | Ollama's "Ollama is running" response. Some clients probe it. |
| `/api/pull`, `/api/push`, `/api/create`, `/api/copy`, `/api/delete`, `/api/blobs/*` | * | admin | no | **Blocked by default (403)**. Allowed only for IPs in `admin_allowlist`. |
| any other path | * | unknown | no | Configurable as `proxy` or `404`. Default `proxy`, so new Ollama routes keep working. Logged at WARN. |

Any inference request that cannot take the slot right away gets the **BUSY rejection** (D2). There is no waiting path.

**Unload requests.** A `/api/generate` or `/api/chat` call with an empty prompt or messages and `keep_alive: 0` asks Ollama to unload the model. It still takes the slot, so it can't run in the middle of another request. It finishes quickly. If the slot is taken, it gets the BUSY rejection like any other inference call.

---

## 5. Design decisions

### D1. Check-then-send race: Option A, an atomic try-acquire on the inference call (no reservation tokens)

- There is one `BusySlot`. Uvicorn runs **1 worker**, so a single event loop owns all state. `try_acquire()` is a synchronous check-and-set with no `await` between the check and the set. That makes it atomic within the loop, and it never waits.
- **The status check is advisory.** Two supervisors can both see IDLE. The first one to reach `try_acquire()` wins. The other gets the BUSY rejection (D2) and **falls back to cloud**. A failed send is now a routing outcome, not an error. It costs one round-trip of a few milliseconds and no GPU time.
- **Option B (`POST /gateway/acquire` → short-TTL token → header on the inference call) is rejected:**
  - Zoo, Continue, and the OpenAI SDK can't add a per-call dynamic header. The token would never reach the inference call from the real harness, which is the main consumer.
  - A token only moves the race from the send to the acquire call. The loser still falls back. The fallback outcome is the same.
  - An acquired but unused token blocks the GPU until its TTL expires. That is exactly the kind of hidden unavailability this design is meant to remove.
  - It needs TTL, expiry, and leak handling, which adds failure modes.
- The one real gap in Option A is *between* calls of a multi-turn agent task (tool runs between LLM turns). That gap is handled by the sticky hold (D10), keyed by client IP. It needs no client changes.
- **M10 (reservation tokens) is removed** from the milestones. It is kept only as a rejected alternative.

### D2. Behavior when BUSY: reject immediately (no queue)

**Policy: always reject.** The queue is **removed entirely**, not kept as an opt-in. Reasons:

- Waiting defeats the purpose of the gateway. A queue that is off by default still adds a hidden-wait code path, config, status fields, and tests.
- Clients that really want to wait can poll `/gateway/status` themselves, or use Ollama directly on the host, where Ollama already queues.
- With no queue, `BusySlot` is a flag plus holder info. That is simpler, easier to test, and has no fairness or disconnect-while-queued edge cases.
- If a queue is ever needed, it can come back as a separate feature (Q1).

#### Rejection response design

**Retry analysis.** The rejection must not trigger hidden retry-waiting.

| Client | Retries on | Honors `Retry-After` | Notes |
|---|---|---|---|
| OpenAI Python/JS SDK | 408, 409, 429, ≥500, connection errors (default 2 retries, exponential backoff) | yes | Respects the `x-should-retry: false` response header, which turns off retries for that response. |
| Ollama Python/JS client | no automatic retry | no | Raises `ResponseError(status_code, error)`. |
| Zoo/Roo | Optional "auto-retry failed API requests" with a delay. This retries **any** failure regardless of the status code. | Some providers use `Retry-After` on 429 | The setting must be off for the local profile (§11). The status code can't prevent it. |
| Continue | Retries some 429/5xx responses | partially | Shows the error after that. |

Conclusions:

- **Don't use 429 or 503.** Every SDK treats them as retryable, and with `Retry-After` they become an explicit invitation to wait.
- **Don't use 409.** The OpenAI SDK retries it.
- **Don't send `Retry-After`.** It is the main trigger for waiting in SDKs. Send `X-Gateway-Retry-Hint-Ms` instead, which no SDK reads. It carries an informational estimate only.
- Send **`x-should-retry: false`** to turn off OpenAI-SDK retries even if the operator configures a retryable status code.

**Default status code: `423 Locked`** (`busy.reject_status`, configurable). It means "the resource is locked by someone else" in plain HTTP terms, no major client retries it, and it is clearly different from 5xx (real failures) and 403 (security). `409` and `503` are allowed config values for clients that need them. A startup WARN is logged if a retryable code is chosen.

**Headers on every BUSY rejection:**

```
HTTP/1.1 423 Locked
Content-Type: application/json
X-Gateway-State: BUSY
X-Gateway-Busy-Reason: inference        # inference | loading | swapping | held
X-Gateway-Retry-Hint-Ms: 45000          # informational only; never Retry-After
x-should-retry: false
Cache-Control: no-store
```

**Body, Ollama paths (`/api/*`).** It keeps the top-level `error` string, which Ollama clients display, and adds machine-readable fields:

```json
{
  "error": "local model busy (LOCAL_MODEL_BUSY): route this request to a cloud model; do not retry",
  "code": "LOCAL_MODEL_BUSY",
  "state": "BUSY",
  "busy_reason": "inference",
  "retry_hint_ms": 45000
}
```

**Body, OpenAI paths (`/v1/*`).** It uses the OpenAI error envelope, so SDKs parse it into `APIError.code` and `APIError.type`:

```json
{
  "error": {
    "message": "local model busy (LOCAL_MODEL_BUSY): route this request to a cloud model; do not retry",
    "type": "local_model_busy",
    "code": "LOCAL_MODEL_BUSY",
    "param": null
  },
  "gateway": {"state": "BUSY", "busy_reason": "inference", "retry_hint_ms": 45000}
}
```

- The text `LOCAL_MODEL_BUSY` is always in the human-readable message too. Harnesses such as Zoo often show only the message string, and an LLM supervisor that reads a failed subtask report can still recognize it.
- **How a caller tells this apart from real failures:** `X-Gateway-State: BUSY` header **or** `code == "LOCAL_MODEL_BUSY"` → go to cloud. Anything else (5xx/502/504 upstream failures, 403, 400) is a real failure and is handled as one.
- Model-swap denial (D4, `swap_policy=deny`) uses the same mechanism with `code: "LOCAL_MODEL_SWAP_DENIED"` and `X-Gateway-State: <current state>`. It is also a "go to cloud" signal.
- **Upstream unreachable on send** (Ollama down → 502) adds `X-Gateway-State: UNKNOWN` and `code: "LOCAL_MODEL_UNAVAILABLE"`, so supervisors can treat it the same way as BUSY.
- The rejection is produced **before** reading or forwarding the body to Ollama. It needs no upstream I/O. Target latency is the same as `/gateway/status`.

### D3. Busy classification

Section 4 defines the classes. Classification is a static path table plus prefix matching. Metadata routes never touch the slot, so `/api/tags` and `/api/ps` stay fast while BUSY. This matters because harnesses call `/api/tags` often.

### D4. Requests for a different model: allow, flag, optional block

- The gateway parses the `model` field from the JSON body. It buffers the request body only; requests are small.
- Model names are normalized before comparison: a missing tag becomes `:latest`.
- If the requested model is not in the latest `ps` result and a model is loaded, the request is a **swap**. The gateway sets `busy_reason="swapping"` and records `requested_model` and `previous_model`. It logs at INFO and increments a counter.
- Swap policy `models.swap_policy` has three values:
  - `allow` (**default**)
  - `deny`: rejected with `code: LOCAL_MODEL_SWAP_DENIED`, using the D2 mechanism
  - `allowlist_only`: only models in `models.allowed` can load
- Swaps are allowed by default because blocking them breaks multi-model workflows such as embeddings plus chat. Swaps can't happen concurrently anyway, because only one request holds the slot at a time.
- `busy_reason` is `loading` from COLD, or `swapping` from a different loaded model. It switches to `inference` when the first upstream byte arrives, which means the load is finished.

### D5. Releasing the slot

- Each inference request runs inside `slot.hold(request_info)`, which is entered only after `try_acquire()` succeeds. The proxy returns a Starlette `StreamingResponse` whose async generator owns the hold. The slot is released in the generator's `finally`, which runs on:
  - **normal completion** (upstream EOF)
  - **upstream error or timeout**: an `httpx` exception becomes an error chunk if headers were already sent, or a 502/504 if not
  - **client disconnect**: Starlette cancels the generator, or `request.is_disconnected()` is checked between chunks
- In every case, `finally` calls `await upstream_response.aclose()`. Closing the httpx stream closes the TCP connection to Ollama, and **Ollama cancels generation when its client connection drops**.
- After a successful release, a sticky hold may start (D10). An error or disconnect release does **not** start a sticky hold.
- **Safety net:** an `inference.max_duration_s` watchdog (default 1800s) force-cancels the task and releases the slot. Releasing the slot schedules a `ps` refresh.
- Timeouts:
  - `connect=5s`
  - `read=inference.read_timeout_s` (default 600s). This covers model load time, because the first byte can take a while on a cold 256K-context load.
  - `write=30s`
- Non-streaming requests (`stream:false`) use the same path: the gateway awaits the full upstream body and then releases the slot.

### D6. Status endpoint `/gateway/status`: fast and safe

The `/gateway/` prefix can't collide with Ollama, which uses only `/`, `/api/*`, and `/v1/*`.

**Guarantees:**

- It reads in-memory state only: the slot holder, the sticky hold, and the cached `ps` result. **No `await` on the lock, no upstream I/O.**
- **Latency target:** server-side handling time p99 **< 5 ms**. End-to-end over the tailnet p99 **< 50 ms**. Clients should use a **1–2 s** total timeout and treat a timeout or connection error as `UNKNOWN` (→ cloud).
- When Ollama is unreachable, the background poller's 1 s timeout marks `upstream_ok=false`. Status returns `UNKNOWN` immediately from then on. Stale cache (> `stale_after_s`) also returns `UNKNOWN`. So UNKNOWN is always fast, and the worst case for detecting an outage is about `poll_interval_s + poll_timeout_s`.
- The HTTP status is always `200` when the gateway is up, whatever the state. The response carries `X-Gateway-State` so a `HEAD` or headers-only check works.

**Query parameters:**

- `?cold=available|unavailable` overrides `status.cold_is_available` for this call. This is for callers that care about latency.
- No long-poll / `wait=` parameter. It was removed because it is a waiting primitive.

```json
{
  "state": "BUSY",
  "available": false,
  "busy_reason": "inference",
  "loaded_models": [
    {"name": "qwen3.5:latest", "size_vram": 11811160064, "expires_at": "2026-12-15T22:40:00Z"}
  ],
  "loaded_model": "qwen3.5:latest",
  "current_request": {
    "id": "a1b2c3",
    "client_ip": "100.101.102.103",
    "client_name": "laptop-a",
    "endpoint": "/api/chat",
    "model": "qwen3.5:latest",
    "started_at": "2026-12-15T22:10:01.123Z",
    "elapsed_ms": 4521,
    "stream": true
  },
  "sticky_hold": null,
  "retry_hint_ms": 45000,
  "upstream": {"reachable": true, "last_poll_at": "2026-12-15T22:10:05Z", "cache_age_ms": 800, "error": null},
  "gateway": {"version": "0.1.0", "cold_is_available": true, "reject_status": 423}
}
```

- `available` is computed from `state` and the effective COLD setting. Supervisors should branch on `available`, or on `state` if they need finer control.
- While a sticky hold is active: `state: "BUSY"`, `busy_reason: "held"`, `sticky_hold: {"client_ip": ..., "client_name": ..., "expires_in_ms": ...}`. **For the client that owns the hold**, the status reports `state: "IDLE"` / `available: true`, because its next call will succeed.
- `retry_hint_ms` is informational: the elapsed time of the current request compared with a rolling average duration. It is never sent as `Retry-After`.
- `client_name` comes from an optional `clients:` map in the config (IP to friendly name). Tailscale lookups are not used, which keeps the gateway OS-agnostic.
- The endpoint is subject to the same IP allowlist.

### D7. Network exposure and client IP

- **Ollama** binds to `127.0.0.1:11434`.
  - Windows: this is already the default. Remove `tailscale serve --tcp=11434`.
  - Linux: change `OLLAMA_HOST` to `127.0.0.1` in `llm-server.conf` / the systemd override. This is a doc change, done in a later milestone.
- **Gateway bind:** default `server.host = "tailscale"`. At startup this resolves to the 100.x address by running `tailscale ip -4`, with a fallback that scans interfaces for an address in 100.64.0.0/10 via `psutil`. An explicit IP or `0.0.0.0` is also allowed.
  - If `0.0.0.0` is used, the allowlist still protects the gateway. A startup WARN is logged.
  - Optionally also bind `127.0.0.1` so local tools see status too. Uvicorn supports one host per process, so this uses a second `uvicorn.Server` in the same loop, sharing state. It is gated by `server.also_bind_loopback`.
  - Startup ordering: Tailscale may come up after the gateway. Retry the bind with backoff for up to `server.bind_retry_s` (default 120s).
- **Client IP:** use `request.client.host` (the socket peer) **only**. `X-Forwarded-For` / `X-Real-IP` are honored only if the peer is in `security.trusted_proxies`, which is empty by default. In that case the gateway takes the right-most untrusted hop. Uvicorn runs with `proxy_headers=False` so it never rewrites the client address on its own.
- **Allowlist:** `ipaddress.ip_network` entries (single IPs become /32 or /128). IPv4-mapped IPv6 addresses are normalized. The check runs in ASGI middleware **before** any body read. A rejection returns 403 `{"error":"forbidden","client_ip":...}` and logs at WARN.
  - Default allowlist: `127.0.0.1/32`, `::1/128`. Tailscale ranges (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) are listed in the example config but commented out. The user should name specific peers or deliberately allow the whole tailnet.
- **Upstream headers:**
  - Rewrite `Host` to the upstream host.
  - Strip hop-by-hop headers.
  - Strip `Authorization` unless `upstream.forward_auth`.
  - Forward `Origin` unchanged.
- **Optional bearer token** (`security.api_keys`): off by default. If set, requests must send `Authorization: Bearer <key>`. Harnesses already support API-key fields, so this gives defense in depth beyond IP filtering.
- **M3 implementation notes (deviations/clarifications):**
  - The plan didn't specify a status for a missing or wrong API key. M3 uses **401** `{"error":"unauthorized","client_ip":...}` with `WWW-Authenticate: Bearer` (OpenAI paths: OpenAI envelope, `code: unauthorized`). The check order is allowlist (403) → API key (401) → admin (403).
  - OpenAI paths (`/v1/*`) get the OpenAI envelope for 403/401 (D2 shape-by-path). Ollama paths keep the plan's `{"error":"forbidden","client_ip":...}`. Security rejections carry `x-should-retry: false` and `Cache-Control: no-store`, but no `X-Gateway-State`, because they aren't model-state signals.
  - The allowlist and API key apply to `/gateway/*` as well, as D6 says.
  - The admin check runs in the middleware, so even a request from an allowlisted IP gets 403 on admin routes unless the IP is also in `admin_allowlist`. `admin_allowlist` doesn't bypass `allowlist`.
  - The resolved IP is `request.state.client_ip` (a `str`, IPv4-mapped IPv6 normalized to IPv4), also available through `middleware.get_client_ip(request)`.
  - The unknown-route policy (`proxy|deny`) was already handled in M2's `routes.py`, so M3 didn't change it.

- **M4 implementation notes (deviations/clarifications):**
  - `try_acquire` runs in the route handler right after classification and before the body is read, so no per-request model is recorded yet (`model=None`; M7 fills it). `busy.sticky_hold_s` is ignored until M6.
  - `BusySlot.retry_hint_ms` is a constant 45000 placeholder until M9.
  - Rejection and release tests are in one file, `tests/test_busy_slot.py`, instead of the separate `test_busy_reject.py` / `test_release_cancel.py`. The `ollama` SDK check was not part of M4 and is not done.
  - With `send_should_retry_false=false`, `x-should-retry` is omitted from the BUSY rejection only. 502/504 keep it.

- **M5 implementation notes (deviations/clarifications):**
  - `BusySlot` gained `add_release_listener(fn)`, called from `_on_released` (exceptions swallowed). The tracker uses it to set an `asyncio.Event` that wakes the poller, so the release path never blocks. M6 can still use `_on_released` for the sticky hold.
  - The poller skips polling while BUSY and clears the wake event before each poll, so a release during a poll is not lost.
  - `sticky_hold` is always `null` until M6. `/gateway/health` returns `{"status":"ok","version","uptime_s"}` with `Cache-Control: no-store`. Unknown `/gateway/*` paths return 404, and non-GET/HEAD methods return 405.
  - `gateway.cold_is_available` in the status JSON is the effective value after `?cold=`. An invalid `?cold=` value is ignored.
  - `/api/ps` proxied by clients does not yet update the status cache (the table says it should). That is deferred, since the poller refreshes it anyway.
  - The background `/api/ps` poll also reaches upstream-mock handlers in earlier tests, so `test_security.py` handlers now ignore `/api/ps`. Tests are in `tests/test_status.py`, not the separate `test_status_state.py` / `test_status_latency.py`.

- **M6 implementation notes (deviations/clarifications):**
  - `BusySlot(max_duration_s, clients, sticky_hold_s)` starts a hold on `ok` and not forced, only when `sticky_hold_s > 0`. A `call_later` timer ends it. `BusySlot.close()` cancels the hold and watchdog timers and is called in lifespan shutdown. Expiry notifies release listeners with outcome `hold_expired`, so the poller re-polls promptly.
  - `is_busy` stays "a request is running". `is_held` is new. The poller skips polling only while a request runs. It keeps polling during a hold, which is harmless and keeps the cache fresh for the post-hold state.
  - The status view is per-caller. `snapshot(client_ip)` / `view(override, client_ip)` give the hold owner `busy_reason: null`, so its state follows IDLE/COLD/UNKNOWN and `available` follows the normal rules. Other IPs get `BUSY` / `held`. The hold owner's `sticky_hold` is still shown, with `owner: true`.
  - `sticky_hold` shape: `{client_ip, client_name, expires_at, remaining_ms, expires_in_ms, owner}`. `expires_in_ms` is the D6 name and `remaining_ms` an alias for it.
  - `/gateway/status` now also sends `X-Gateway-Busy-Reason` when `busy_reason` is set. The 423 `retry_hint_ms` while held is the remaining hold time.
  - Tests: `tests/test_sticky_hold.py`.

- **M7 implementation notes (deviations/clarifications):**
  - Order: `try_acquire` (before the body is read, so a BUSY rejection still needs no body I/O) → read the body once (`BufferedBody`, cap `MAX_BODY_BYTES` = 32 MiB) → extract the model → `evaluate_swap` → forward. The buffered chunks are replayed byte-for-byte upstream, followed by any unread remainder of an oversized body. A swap denial releases the lease with outcome `rejected_swap` (no sticky hold, no upstream I/O).
  - Extraction: `json.loads` of the body; `model` must be a non-empty string. Normalized by adding `:latest` when the last path segment has no `:tag`. Malformed JSON, non-object bodies and a missing model give `model=None`: forwarded unchanged (Ollama answers with its own error) and treated as `inference`. `stream` is also recorded (Ollama paths default true, `/v1` default false).
  - Oversized body (> cap, model not inspected): forwarded under `allow`; **denied under `deny`/`allowlist_only`** (fail closed, `LOCAL_MODEL_SWAP_DENIED`).
  - `busy_reason` is stored on the lease (`reason`, plus `previous_model`). From the tracker's cached loaded models: requested model loaded → `inference`; nothing loaded (COLD) → `loading`; a different model loaded → `swapping`. It flips to `inference` when upstream response headers arrive (`on_first_byte` hook in `proxy.forward`). Unknown/stale cache → `inference`. `current_request.model` shows the normalized name; `previous_model` is added to `current_request`.
  - `deny`: only a real swap (a different model loaded) is denied. COLD is a load, so it passes. An unknown cache fails open. `allowlist_only`: the model must be in `models.allowed` (normalized) in every state, including COLD.
  - Denial response: status `busy.reject_status` (423), headers `X-Gateway-State: <current state for the caller>`, `x-should-retry: false` (per config), `Cache-Control: no-store`, no `Retry-After`. Ollama body: `{error, code: LOCAL_MODEL_SWAP_DENIED, state, requested_model, loaded_model}`; OpenAI body: the envelope with `type: local_model_swap_denied` and `gateway: {state, requested_model, loaded_model}`. The message contains the code and "route this request to a cloud model; do not retry".
  - A request without a body (e.g. non-POST) skips extraction. The skipped sticky-hold stub test was removed.
  - Tests: `tests/test_models.py`; `fake_ollama.py` gained `/api/generate`, `/api/embed(dings)`, `/v1/embeddings`, `/v1/completions`.

- **M8 implementation notes (deviations/clarifications):**
  - New module `bind.py` (not `netutil.py`/`cli.py`). `cli.py` only calls `bind.serve`. A `BindError` exits with code 3 and the message on stderr.
  - Resolution is IPv4 only (100.64.0.0/10). The v6 range is not used for binding. Order: `tailscale ip -4` (PATH, then the default Windows/macOS install paths), then a psutil scan of interfaces that are up. Candidates are sorted with Tailscale-named interfaces first, then the lowest IP. Multiple candidates log a WARN.
  - Retry backoff is 1s doubling to a 10s cap, until `bind_retry_s`. On timeout the gateway fails and never falls back to 0.0.0.0.
  - Sockets are pre-bound. EADDRINUSE gives a message telling the operator to rebind Ollama to 127.0.0.1. The "fall back to 11435" idea in §2 is not implemented, because a silent port change would break clients.
  - Loopback listener: a second `uvicorn.Server` on the same event loop with the same app object. It is wrapped so the app lifespan runs once, under the primary server. The secondary server starts after the primary has started. Signals are handled by the primary server only.
  - Tests are in `tests/test_bind.py`.

- **M9 implementation notes (deviations/clarifications):**
  - New modules `access_log.py` (outermost `AccessLogMiddleware`: request id, `X-Request-Id`, `X-Gateway-State` on proxied responses, one access record per request after the response fully finishes, so streams log once at the end) and `metrics.py` (in-memory `Metrics`). Handlers pass `outcome`, `busy_reason` and `model` through `request.state`.
  - Access record fields: `client_ip, client_name, method, path, route_class, model, status, outcome, busy_reason, duration_ms, ttfb_ms, bytes, request_id`. Outcomes: `ok, rejected_busy, rejected_swap, forbidden, unauthorized, upstream_unavailable, timeout, error, disconnect, not_found`. `JsonFormatter` merges these as top-level JSON fields. Logger `ollama_gateway.access`. `logging.access_log=false` suppresses records only; counters still run. Uvicorn's own access log is disabled (`access_log=False` in `bind._config`).
  - Headers added: `X-Request-Id` on every response; `X-Gateway-State` on proxied responses lacking one (gateway-generated 423/502/504/status already set it; security 403/401 intentionally still have none). The slot lease id equals the request id.
  - Counters are exposed only as the `counters` block of `/gateway/status` (no `/gateway/metrics`): `requests_total, by_outcome, by_route_class, served, rejected_busy, rejected_busy_by_reason, swaps, swap_denied, sticky_hits, upstream_errors, watchdog_force_releases, hold_starts, hold_expiries`. They reset on restart.
  - `retry_hint_ms` while a request runs = clamp(mean of the last 20 `ok` inference durations - current elapsed, 1000 ms, 300000 ms); with no history, 45000. For `held` it stays the remaining hold time. Timeouts/disconnects/forced releases are not sampled.
  - A mid-stream upstream failure still reports HTTP status 200 in the access log (headers were already sent); the `outcome` shows `error`/`timeout`.
  - Tests: `tests/test_observability.py`.

### D8. Stack

| Concern | Choice | Rationale |
|---|---|---|
| ASGI framework | **Starlette** (no FastAPI) | Raw passthrough with catch-all routes. No schema validation needed. Lighter. FastAPI is acceptable if the implementer prefers it. |
| Upstream client | **httpx.AsyncClient** with streaming (`client.send(req, stream=True)` + `aiter_raw()`) | Native async streaming. `aiter_raw` forwards bytes unchanged, keeping NDJSON/SSE framing and no re-chunking. |
| Server | **uvicorn**, 1 worker, `--no-proxy-headers`, `h11` | Single-process state is required for the atomic try-acquire. Pure-Python h11 for Windows parity. |
| Config | **YAML** file (`gateway.yaml`) + env overrides `OLLAMA_GW_*` + CLI `--config`; validated with **pydantic v2** `BaseSettings` | YAML handles lists and CIDRs well. Env vars suit services. |
| Logging | stdlib `logging`, JSON or text formatter, rotating file + stdout. One access line per request: ip, name, method, path, model, status, duration_ms, bytes, outcome (`ok/disconnect/timeout/error/rejected_busy/rejected_swap/forbidden`) | No extra dependencies. |
| Packaging | `pyproject.toml`, Python ≥3.11, entry point `ollama-gateway` | `asyncio.timeout`, TaskGroup |
| Windows service | **NSSM** wrapper (documented), or Task Scheduler "At startup, run whether logged on or not". Runs as a non-admin user. | No pywin32 code needed. Matches the repo's least-privilege style. |
| Linux service | systemd unit `ollama-gateway.service` with `After=ollama.service tailscaled.service`, `Wants=`, `Restart=on-failure`, `DynamicUser=yes` or a dedicated user | Standard |
| Tests | **pytest + pytest-asyncio + respx** (httpx mocking), plus a **fake Ollama** Starlette app for streaming and concurrency | |

### D9. Testing strategy

1. **Unit** (`respx` mocks):
   - allowlist parsing and matching (IPv4, IPv6, mapped, CIDR, trusted-proxy XFF)
   - route classification
   - model-name normalization
   - the state derivation function (pure function of slot, sticky hold, ps, cache age, and errors), including `available` with COLD on and off
   - config validation, including a WARN for a retryable `reject_status`
2. **Fake Ollama** (`tests/fake_ollama.py`): an in-process ASGI app with controllable behavior:
   - token delay, number of chunks
   - fail mid-stream
   - hang (never respond), including a hanging `/api/ps`
   - `/api/ps` returning a configurable loaded set
   - recording disconnects so cancellation can be verified
3. **Concurrency / rejection:**
   - N=10 concurrent `/api/chat` requests → exactly 1 returns 200 and 9 return **423** in **< 50 ms each**. Each rejection has `X-Gateway-State: BUSY`, `x-should-retry: false`, **no `Retry-After`**, and Ollama-shape `code: LOCAL_MODEL_BUSY`. The fake sees exactly 1 request.
   - The same test on `/v1/chat/completions` → OpenAI error shape.
   - **SDK retry check:** the real `openai` Python SDK against the gateway while BUSY raises after exactly 1 HTTP attempt (count the attempts). The real `ollama` Python client raises `ResponseError` with status 423.
   - `reject_status: 503` config → the code changes, `x-should-retry: false` is still present, and still no `Retry-After`.
4. **Status speed and safety:**
   - While the fake's `/api/ps` hangs, `/gateway/status` still responds in < 50 ms and turns `UNKNOWN` after `stale_after_s`.
   - While BUSY, status responds in < 50 ms (it never touches the lock).
   - Ollama down at startup → `UNKNOWN` within `poll_timeout_s`.
5. **Sticky hold:**
   - Client A finishes → client B gets 423 `busy_reason=held` → A's next request succeeds.
   - The hold expires → B succeeds.
   - A's request ends in a disconnect → no hold.
   - Status shows IDLE to A and BUSY to B.
6. **Streaming:**
   - Chunks reach the client incrementally. Check timestamps: the first chunk arrives before the fake finishes.
   - Bytes are identical for NDJSON and SSE (`data: ... [DONE]`).
   - `stream:false` works.
7. **Release/cancel:**
   - A client disconnect mid-stream → the fake sees the disconnect within 1s, the slot is released, and the state is IDLE.
   - An upstream error mid-stream → slot released.
   - A read timeout → 504 and slot released.
   - The watchdog fires.
8. **State:**
   - COLD → BUSY(loading) → IDLE
   - IDLE → COLD after the fake's `ps` empties
   - Ollama down → UNKNOWN
   - Swap detection sets `busy_reason=swapping`
9. **Security:**
   - Non-allowlisted IP → 403 before the upstream is called.
   - Admin routes blocked.
   - XFF is ignored when the peer is untrusted.
10. **Manual smoke checklist** (in the README): curl, Continue, Zoo (with auto-retry off), and Open WebUI against a real Ollama, on both Windows and Linux. Includes the supervisor fallback flow in §11.

### D10. Sticky hold for multi-turn agent tasks: approved (30s default)

> Approved by the user at the default `busy.sticky_hold_s = 30`. Nothing else depends on it (setting it to `0` turns it off):
> - `busy_reason: held` and the `sticky_hold` status field never appear. M4/M5 must treat them as optional.
> - M4 releases the slot without a hold. M5's state derivation ignores `sticky_owner`.
> - The MCP tool (H1) passes `busy_reason` through without interpreting it.
> - The supervisor treats a mid-task `LOCAL_MODEL_BUSY` the same way in both cases: it re-delegates the remaining scope to `cloud-worker` (§11). Without the hold this happens more often, but it is still correct.

**Problem.** A Zoo `qwen-worker` task is many LLM calls with tool runs in between. Under Option A, another client could take the slot in a gap between calls. The worker's next turn would then fail mid-task with BUSY. The harness can't move a half-done task to cloud, so this is worse than a clean fallback up front.

**Fix.** After a request completes **successfully**, the slot stays reserved for the same client IP for `busy.sticky_hold_s` (default **30 s**; `0` turns it off). Each new request from that IP during the hold takes the slot right away and resets the hold when it finishes. Other clients see `BUSY` / `busy_reason: held` and fall back to cloud. This needs no client changes, because the hold is keyed on the socket IP.

- If the owner's request ends in an error or disconnect, no hold is started.
- If the owner stops sending requests, the hold expires on its own. It can only block other clients for `sticky_hold_s` at most.
- Limitation: two agents on the **same** IP share the hold. That is acceptable, since one machine usually runs one supervisor. It is noted in Q11.
- Long tool runs (test suites taking longer than the hold) can still lose the slot between turns. Tune `sticky_hold_s` (Q10).

---

## 6. Config schema (`gateway.yaml`)

```yaml
server:
  host: tailscale            # "tailscale" | IP | "0.0.0.0"
  port: 11434
  also_bind_loopback: false  # also serve on 127.0.0.1:<loopback_port>
  loopback_port: 11435
  bind_retry_s: 120

upstream:
  base_url: http://127.0.0.1:11434
  connect_timeout_s: 5
  read_timeout_s: 600        # covers cold model load before first byte
  write_timeout_s: 30
  forward_auth: false

security:
  allowlist:                 # IPs or CIDRs; IPv4 & IPv6
    - 127.0.0.1/32
    - ::1/128
    # - 100.64.0.0/10        # entire tailnet (CGNAT range)
    # - fd7a:115c:a1e0::/48  # tailnet IPv6
    # - 100.101.102.103      # single peer
  admin_allowlist: []        # IPs allowed to pull/push/create/delete/copy
  trusted_proxies: []        # peers whose X-Forwarded-For is honored
  api_keys: []               # optional bearer tokens; empty = disabled
  unknown_routes: proxy      # proxy | deny

busy:                        # policy is always reject-immediately; there is no queue
  reject_status: 423         # 423 (default) | 409 | 503 ; WARN if retryable (409/429/5xx)
  send_should_retry_false: true   # x-should-retry: false header
  sticky_hold_s: 30          # reserve slot for last successful client IP; 0 = off
  inference_max_duration_s: 1800

models:
  swap_policy: allow         # allow | deny | allowlist_only
  allowed: []                # used when swap_policy=allowlist_only

status:
  poll_interval_s: 5         # background /api/ps poll
  poll_timeout_s: 1          # hard upstream timeout for the poll
  stale_after_s: 15          # older cache => UNKNOWN (status never polls on demand)
  cold_is_available: true    # false => COLD reported as available:false
  available_states: [IDLE, COLD]  # derived; COLD removed when cold_is_available=false

clients:                     # optional friendly names for status/logs
  100.101.102.103: laptop-a

logging:
  level: INFO
  format: text               # text | json
  file: null                 # e.g. ./logs/gateway.log (rotating)
  access_log: true
```

Env override convention: `OLLAMA_GW_<SECTION>__<KEY>`, for example `OLLAMA_GW_BUSY__REJECT_STATUS=503`. Lists are given as comma-separated values.

Removed from the previous draft: `busy.policy`, `busy.allow_client_override`, `busy.queue.*`, `busy.retry_after_s`, the `X-Gateway-Busy-Policy` header, and the long-poll `?wait=`.

---

## 7. File and module layout

```
ollama-gateway/
├── PLAN.md                      # this document
├── README.md                    # install, configure, run, client setup, supervisor integration, smoke tests
├── pyproject.toml               # deps: starlette, uvicorn, httpx, pydantic-settings, pyyaml, psutil
├── gateway.example.yaml
├── src/ollama_gateway/
│   ├── __init__.py              # __version__
│   ├── __main__.py              # python -m ollama_gateway
│   ├── cli.py                   # arg parsing, load config, resolve bind host, run servers
│   ├── config.py                # pydantic models, YAML + env loading, validation
│   ├── logging_setup.py         # formatters, access logger
│   ├── netutil.py               # tailscale IP discovery, client IP extraction, allowlist matcher
│   ├── middleware.py            # AllowlistMiddleware, optional APIKeyMiddleware, request-id
│   ├── routes.py                # route classification table, Starlette app factory
│   ├── slot.py                  # BusySlot: non-blocking try_acquire, holder info, sticky hold, watchdog
│   ├── status.py                # StatusTracker: background ps poller, cache, state derivation, swap detection
│   ├── proxy.py                 # httpx streaming forwarder, header filtering, release-on-finally
│   ├── models.py                # model name normalization, body model extraction
│   └── errors.py                # BUSY rejection builder (Ollama + OpenAI shapes, headers), 403/502/504
├── service/
│   ├── ollama-gateway.service   # systemd unit
│   ├── install-windows.md       # NSSM / Task Scheduler instructions
│   └── install-linux.md
├── mcp/                         # separate package: ollama-gateway-mcp (H1); no gateway deps
│   ├── pyproject.toml           # deps: mcp (official Python SDK), httpx
│   ├── README.md                # install + Zoo/Roo registration
│   ├── mcp.example.json         # registration snippet for mcp_settings.json / .roo/mcp.json
│   ├── src/ollama_gateway_mcp/
│   │   ├── __init__.py
│   │   ├── __main__.py          # python -m ollama_gateway_mcp (stdio)
│   │   └── server.py            # FastMCP app, local_model_status tool
│   └── tests/test_status_tool.py
└── tests/
    ├── conftest.py              # fixtures: config, fake ollama, gateway client
    ├── fake_ollama.py
    ├── test_config.py
    ├── test_allowlist.py
    ├── test_routes.py
    ├── test_status_state.py
    ├── test_status_latency.py
    ├── test_proxy_streaming.py
    ├── test_busy_reject.py      # shapes, headers, SDK retry counts
    ├── test_sticky_hold.py
    ├── test_release_cancel.py
    └── test_security.py
```

---

## 8. Request lifecycle (inference)

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Gateway
    participant S as BusySlot
    participant O as Ollama
    C->>G: POST api chat
    G->>G: allowlist check on socket peer
    G->>G: classify inference
    G->>S: try_acquire for client IP - never waits
    alt slot taken or held by another IP
        S-->>G: busy
        G-->>C: 423 X-Gateway-State BUSY code LOCAL_MODEL_BUSY no Retry-After
    else acquired
        S-->>G: granted
        G->>G: read body model, swap check
        G->>O: stream request with Host rewritten
        O-->>G: chunks
        G-->>C: chunks forwarded as received
        Note over G,O: finally - close upstream, release slot, start sticky hold if ok, schedule ps refresh
    end
```

---

## 9. Implementation milestones (ordered; each can be done on its own)

There are two tracks. Gateway milestones (M*) live in `ollama-gateway/`. Harness/mode milestones (H*) live in `ollama-gateway/mcp/` and `coding-env-setup/`. H1 needs only the `/gateway/status` JSON contract (D6), which it can test against a mock. A live end-to-end test needs M5. H2–H5 don't depend on any gateway milestone.

### 9a. Gateway milestones

1. **M1: Scaffold and config.** `pyproject.toml`, package skeleton, `config.py` (pydantic + YAML + env, including the `busy` and `status` sections above, with a retryable-status WARN), `gateway.example.yaml`, `logging_setup.py`, `cli.py` that loads the config and starts uvicorn with a placeholder app. Tests: `test_config.py`.
2. **M2: Transparent streaming proxy.** `proxy.py` catch-all forwarding with httpx streaming, header filtering and Host rewrite, 502/504 mapping, upstream close on disconnect. No slot yet. Tests: fake Ollama, `test_proxy_streaming.py` (NDJSON, SSE, non-stream, incremental delivery).
3. **M3: Network security.** `netutil.py` (allowlist, client IP, trusted proxies), `AllowlistMiddleware`, admin-route blocking, unknown-route policy, optional API keys. Tests: `test_allowlist.py`, `test_security.py`.
4. **M4: Route classification + BusySlot + BUSY rejection.** `routes.py` table. `slot.py` with a non-blocking `try_acquire` and a watchdog. Release in the streaming generator `finally`. `errors.py` rejection builder: configurable status (default 423), `X-Gateway-State`, `X-Gateway-Busy-Reason`, `X-Gateway-Retry-Hint-Ms`, `x-should-retry: false`, no `Retry-After`, Ollama and OpenAI body shapes chosen by path, and `LOCAL_MODEL_UNAVAILABLE` on upstream connect failure. Tests: `test_routes.py`, `test_busy_reject.py` (including real `openai` / `ollama` SDK attempt counts), `test_release_cancel.py`.
5. **M5: Status tracker (fast path).** `status.py` background `/api/ps` poller with `poll_timeout_s`, cache with staleness → UNKNOWN, state derivation (BUSY > UNKNOWN > COLD > IDLE), `available` with the COLD setting and `?cold=` override, non-blocking refresh on release, `/gateway/status` (cache-only, `X-Gateway-State` header) and `/gateway/health`. Tests: `test_status_state.py`, `test_status_latency.py` (hanging upstream, BUSY, p99 budget).
6. **M6: Sticky hold. Approved (30s default); no other milestone depends on it.** `busy.sticky_hold_s` in `slot.py`: start on successful release, owner IP bypass, `busy_reason=held`, owner-aware status view, expiry. Tests: `test_sticky_hold.py`.
7. **M7: Model awareness.** `models.py` normalization, body model extraction, swap detection (`busy_reason` loading/swapping), `swap_policy` enforcement via the `LOCAL_MODEL_SWAP_DENIED` rejection. Tests extend status and rejection.
8. **M8: Bind resolution.** `server.host: tailscale` discovery, bind retry, optional loopback second server sharing state, startup warnings for `0.0.0.0`.
9. **M9: Observability polish.** Structured access log with outcome (`rejected_busy`, etc.), `retry_hint_ms` rolling-duration estimate, counters in the status JSON (served, rejected_busy, swaps, sticky_hits).
10. **M10: Service + docs.** systemd unit, Windows NSSM/Task Scheduler guide, `ollama-gateway/README.md` (client config for Continue/Zoo/Open WebUI, **supervisor integration from §11**, Zoo auto-retry-off instruction, smoke checklist). Separate doc-only update to [`windows-ollama-setup.md`](../../llm-server-setup/windows-ollama-setup.md), [`llm-server.conf`](../../llm-server-setup/llm-server.conf), and the [setup README](../../llm-server-setup/llm-server-setup-README.md) covering: Ollama on 127.0.0.1, remove `tailscale serve --tcp=11434`, set `OLLAMA_NUM_PARALLEL=1` / `OLLAMA_MAX_LOADED_MODELS=1`, UFW rule for the gateway port.

Removed: the old M10 (reservation tokens). See D1 for why it was rejected. The race is handled in core M4 (atomic try-acquire) plus M6 (sticky hold, if approved).

### 9b. Harness/mode milestones (see §12)

1. **H1: MCP status tool.** Build the `ollama-gateway/mcp/` package (§12.3): FastMCP stdio server, the `local_model_status` tool, env config, a 2 s cap, and the rule that every error maps to `UNKNOWN`/`available:false`. Add `mcp.example.json` and a README covering registration. Tests use `respx`: IDLE, COLD with and without the override, BUSY, timeout, connection refused, non-200, bad JSON, missing fields, and a check that the tool never raises.
2. **H2: `cloud-worker` mode.** Add the `cloud-worker` entry (§12.2) to `.roomodes`, `code-supervisor-qwen-worker.roomodes.json` and `.export.yaml`, keeping them byte-identical as before. Give it the same groups as `qwen-worker` (§12.1 matrix). Exported files get no model or profile keys.
3. **H3: Supervisor and worker permission update.** Set `code-supervisor` groups to `["read","edit","command","mcp"]` and add `"mcp"` to `qwen-worker` (§12.1). Rewrite the supervisor `customInstructions`:
   - replace "Read-only" with the delegate-only rules (§12.1);
   - add Workflow step 2 (call `local_model_status`, apply the §11 decision table, re-delegate to cloud on `LOCAL_MODEL_*`);
   - add `cloud-worker` as a delegation target.

   Update `description`/`roleDefinition` so they no longer say "read-only". Update the same three files, and edit the orchestrator route only if its wording requires it.
4. **H4: `validate.sh` permission superset check.**
   - Look modes up by slug instead of index. Expect 3 modes, and require the `cloud-worker` slug.
   - Normalize `groups` to `{name: options}`, then fail unless supervisor groups ⊇ the groups of each worker (§12.4).
   - Fail if the supervisor's `edit` has a `fileRegex` that a worker doesn't have, or if the two regexes differ.
   - Fail unless the supervisor instructions contain the delegate-only marker and the workers' instructions contain "never use new_task".
   - Compare all three modes between the YAML and JSON exports.
   - Keep the script POSIX sh + python3 and read-only.
5. **H5: Profile binding, MCP registration and docs.**
   - Bind `cloud-worker` to the Coding profile in `zoo-code-settings.json` `modeApiConfigs`.
   - Register `ollama-gateway-status` in the Zoo MCP settings, with `alwaysAllow: ["local_model_status"]`.
   - Make sure auto-retry of failed API requests is off for the Simple profile.
   - Update the mode table and workflow diagram in `zoo-code-model-assignment.md` (add Cloud Worker; Supervisor is now "delegates; holds worker permissions").
   - Update the profile binding, artifact list and smoke-test steps in `zoo-modes-export/README.md`. Add one smoke step: stop Ollama, then confirm the supervisor routes to `cloud-worker`.

Gateway M10 docs reference H1/H5 for supervisor setup.

---

## 10. Open questions (recommended defaults already applied)

| # | Question | Default chosen |
|---|---|---|
| Q1 | Busy policy | **Resolved:** reject immediately, always. The queue is removed (D2). Reintroduce only as a separate opt-in feature if a non-routing use case needs it. |
| Q2 | Gateway port: take over 11434 on the TS IP (clients keep URLs) or use a new port | 11434 on the Tailscale IP |
| Q3 | Default allowlist breadth: whole tailnet `100.64.0.0/10` or named peers only | Loopback only in the example; the user adds peers explicitly |
| Q4 | Model swaps | `allow`, flagged in status/logs |
| Q5 | Admin routes (pull/create/delete) remotely | Blocked unless in `admin_allowlist` |
| Q6 | Should local loopback tools (local `ollama run`, local IDE) also go through the gateway to be counted in BUSY? | Optional `also_bind_loopback` on 11435. Direct local use stays untracked (documented limitation). |
| Q7 | Optional bearer API key on top of the IP allowlist | Off |
| Q8 | Starlette vs FastAPI | Starlette |
| Q9 | Linux script change: should `llm-server-setup.sh` install the gateway as a new phase? | Not in scope. Docs only in M10. |
| Q10 | `sticky_hold_s` value: long enough to cover tool runs between worker turns, short enough not to starve other clients | **Resolved:** 30 s (approved); tune after a real worker trace |
| Q11 | Sticky hold keyed by IP: is per-agent identity needed (for example an `X-Gateway-Client` header)? | IP only (harnesses can't set custom headers per call) |
| Q12 | How the `code-supervisor` performs the status call | **Resolved:** a tiny Python MCP tool `local_model_status` in `ollama-gateway/mcp/` (§12.3, H1). 2 s timeout; any error → UNKNOWN. |
| Q13 | Cloud fallback target mode | **Resolved:** a new `cloud-worker` mode pinned to the Coding profile (§12.2, H2). Built-in `code` remains an emergency fallback only. |
| Q16 | Supervisor edit capability: is the behavioural-only guard (instructions + validate marker) enough, or should it later be backed by an audit (a smoke test that checks the supervisor's own task makes no edits)? | Instructions + validate marker now; add the audit if any supervisor edit is seen. |
| Q17 | Should the status tool also go into a global MCP config (all workspaces), or only into the project-local `.roo/mcp.json`? | Global `mcp_settings.json`, because the supervisor mode may be installed globally. Ship `mcp.example.json` for both. |
| Q14 | `423` compatibility: does every client in use display a 423 body sensibly? | 423 default; switch `reject_status` per deployment if a client mishandles it. Verify in the M10 smoke tests. |
| Q15 | Should COLD count as unavailable by default? | No (`cold_is_available: true`). Latency-sensitive callers use `?cold=unavailable`. |

---

## 11. Supervisor integration

How the `code-supervisor` (see [`code-supervisor-qwen-worker.export.yaml`](../../coding-env-setup/zoo-modes-export/code-supervisor-qwen-worker.export.yaml) and [`zoo-code-model-assignment.md`](../../coding-env-setup/zoo-code-model-assignment.md)) uses the gateway. The supervisor delegates one chunk at a time with `new_task`. The routing decision is made **once per chunk, right before delegating it**.

### Status call (MCP tool)

The supervisor calls the MCP tool `local_model_status` on server `ollama-gateway-status` (§12.3). It doesn't use curl or the `command` group for this. The tool wraps:

```
GET $OLLAMA_GW_STATUS_URL[?cold=available|unavailable]   (2 s total timeout inside the tool)
```

Call `local_model_status()` by default. For latency-sensitive chunks, call `local_model_status(cold_is_available=false)`. Branch on `available`. The tool never raises: any timeout, connection error, non-200 response, or unparsable body comes back as `state: UNKNOWN, available: false`. If the MCP call itself fails (server not started, tool missing), the supervisor also treats the result as `UNKNOWN` and routes to cloud.

### Decision table

| `state` | `available` (default) | Route chunk to | Notes |
|---|---|---|---|
| `IDLE` | true | **local** (`qwen-worker`) | The model is loaded. Fastest path. |
| `COLD` | true (false with `cold_is_available=false`) | **local**, or `cloud-worker` if COLD is treated as unavailable | Expect a model-load delay (tens of seconds for a 256K context) before the first token. This is not BUSY. |
| `BUSY` | false | **cloud** (`cloud-worker`) | Includes `busy_reason: held` (another agent's sticky hold, only if M6 is approved). Never wait. |
| `UNKNOWN` | false | **cloud** (`cloud-worker`) | Ollama down, stale cache, the gateway is unreachable, the tool timed out, or the MCP call failed. |

### BUSY rejection on the send itself

The status check is advisory (D1), so the first inference call of the local worker can still lose the race.

- **Custom harness / script:** on `X-Gateway-State: BUSY`, or `code == LOCAL_MODEL_BUSY`, `LOCAL_MODEL_SWAP_DENIED`, or `LOCAL_MODEL_UNAVAILABLE` → resend the same chunk to cloud right away. Don't retry locally, and don't sleep. Any other error is a real failure.
- **Zoo `qwen-worker` subtask:** the error surfaces as a failed API request with the message `local model busy (LOCAL_MODEL_BUSY) ...`. Requirements:
  - Turn **off** Zoo's "auto-retry failed API requests" for the Simple (local) profile. Otherwise Zoo retries with a delay, which is hidden waiting the gateway can't prevent.
  - The worker ends the task, and the supervisor sees a failed or partial subtask whose report contains `LOCAL_MODEL_BUSY`. It re-delegates the **same brief** to `cloud-worker`. It must not retry locally.
  - If M6 is approved, the sticky hold (D10) protects the worker's later turns, so a mid-task BUSY should only happen when a tool gap exceeds `sticky_hold_s`. Without M6, mid-task BUSY can happen in any gap. Either way the supervisor handles it the same: re-delegate the **remaining** scope, including the worker's partial report, to `cloud-worker`.

### Sequence

```mermaid
sequenceDiagram
    participant SV as Code Supervisor
    participant MT as MCP status tool
    participant GW as Gateway
    participant LW as Qwen Worker - local
    participant CW as Cloud Worker
    participant OL as Ollama
    loop each chunk
        SV->>MT: local_model_status cold_is_available optional
        MT->>GW: GET gateway status - 2s timeout
        alt gateway answered
            GW-->>MT: state from cache in under 50 ms
            MT-->>SV: state available busy_reason loaded_model cache_age_ms
        else timeout or error
            MT-->>SV: UNKNOWN available false
        end
        alt available - IDLE or COLD
            SV->>LW: new_task brief
            LW->>GW: POST api chat
            alt slot acquired
                GW->>OL: forward stream
                Note over GW,OL: COLD means load delay before first token
                OL-->>LW: tokens via gateway
                Note over LW,GW: sticky hold between turns only if M6 approved
                LW-->>SV: completion report
            else lost race
                GW-->>LW: 423 LOCAL_MODEL_BUSY no Retry-After
                LW-->>SV: failed - LOCAL_MODEL_BUSY
                SV->>CW: same brief re-delegated
                CW-->>SV: completion report
            end
        else not available - BUSY or UNKNOWN
            SV->>CW: new_task brief
            CW-->>SV: completion report
        end
    end
```

### Follow-up changes (now milestones H1–H5)

- Status check and decision table in the `code-supervisor` `customInstructions`: H3.
- Status tool (Q12): H1, registered in H5.
- `cloud-worker` mode (Q13): H2, profile bound in H5.
- Auto-retry off for the Simple profile: H5.

---

## 12. Mode and permission changes

### 12.1 Supervisor permission superset

**Why.** Some harnesses run subagents with the permissions of the agent that called them, or with the intersection of the caller's and the callee's permissions. In those harnesses, a read-only supervisor would produce read-only workers that can't edit or run tests. Zoo/Roo `new_task` does **not** inherit: the child task runs with the `groups` of its own target mode, and the parent's groups don't matter. A supervisor that holds **the same permission set as its workers** works correctly under every model:

| Harness model | Child gets | Read-only supervisor | Matching supervisor (this plan) |
|---|---|---|---|
| Zoo/Roo `new_task` (no inheritance) | target mode's groups | works | works |
| Full inheritance | caller's set | **workers broken** | works |
| Intersection (caller ∩ callee) | the narrower of the two | **workers broken** | works |
| Caller passes an explicit subset | ≤ caller's set | **can't pass edit/command** | works |

A strict superset would also work, but it would give the workers in an inheriting harness *more* than they need. So the target is **equality**: the supervisor's set equals the union of the workers' sets, and the workers' sets are equal to each other. `validate.sh` enforces "supervisor ⊇ each worker" (H4) as the minimum.

**Permission matrix (target state after H2/H3):**

| Mode | read | edit | command | mcp | browser | `edit` fileRegex | Commands (allow/deny) | MCP tools used | Delegates (`new_task`) |
|---|---|---|---|---|---|---|---|---|---|
| `code-supervisor` | ✅ | ✅ | ✅ | ✅ | ❌ | none (unrestricted) | global Zoo lists, shared | `local_model_status` | ✅ to `qwen-worker` / `cloud-worker` |
| `qwen-worker` | ✅ | ✅ | ✅ | ✅ (new) | ❌ | none (unrestricted) | global Zoo lists, shared | none by instruction | ❌ by instruction |
| `cloud-worker` (new) | ✅ | ✅ | ✅ | ✅ | ❌ | none (unrestricted) | global Zoo lists, shared | none by instruction | ❌ by instruction |

Notes on the matrix:

- **browser.** None of the workers have it today, so the supervisor doesn't either. If a worker gains `browser` later, the supervisor must gain it in the same change; H4 enforces this.
- **fileRegex.** No mode currently restricts `edit`. If a restriction is ever added, it must be the same (or broader) on the supervisor. A supervisor restriction that a worker doesn't have fails H4, because an inheriting harness would pass that restriction down.
- **Commands.** In Zoo, `allowedCommands`/`deniedCommands` and the auto-approve flags (`alwaysAllowExecute`, `alwaysAllowWrite`, `alwaysAllowMcp`) are **global settings, not per-mode**. Their alignment across the three modes is therefore automatic. The plan doesn't change those lists. Harnesses with per-agent command lists must give the supervisor the union of the workers' lists.
- **MCP.** The `mcp` group gives access to every enabled MCP server. That's why `mcp` is added to `qwen-worker` too, so the sets match. The workers' instructions don't tell them to call the status tool, and the tool is read-only, so this access is harmless. Per-tool auto-approval is set through `alwaysAllow: ["local_model_status"]` in the server registration.

**Behavioural guard (not enforced).** The supervisor keeps its delegate-only role through `customInstructions`, starting with the marker line `Delegate-only: never edit files or run state-changing commands yourself; delegate via new_task.` Only read-only commands are allowed directly, such as `git status`, `git diff` and test listing. This is a behavioural rule and **Zoo doesn't enforce it**.

Risk assessment:

- **Risk.** The supervisor runs on the Coding profile with `alwaysAllowWrite`/`alwaysAllowExecute` = true in the current settings. A drifted supervisor could make edits without a human approving them. This is a real loss of a hard guarantee compared with `["read"]`.
- **Mitigations:**
  - The Coding-profile model follows instructions closely.
  - H4 checks that the marker is present.
  - The smoke test (H5) confirms that the supervisor's own task makes no edits.
  - Every edit stays in git and is reviewable.
  - Q16 tracks the option of adding an audit.
- **Accepted** because the other choice, a read-only supervisor, breaks delegation outright in inheriting harnesses.

### 12.2 `cloud-worker` mode

| Field | Value |
|---|---|
| slug | `cloud-worker` |
| name | `☁️ Cloud Worker` |
| description | `Implements and tests one scoped change on the cloud coding model; no delegation.` |
| roleDefinition | `You are Zoo in Cloud Worker mode. You implement and test exactly one scoped change described in your task brief. You are the fallback when the local model is busy or unavailable.` |
| whenToUse | `Executing a single well-scoped implementation brief delegated by code-supervisor when the local model is BUSY/UNKNOWN or a local attempt failed with LOCAL_MODEL_*. Not for planning or multi-part work.` |
| groups | `["read","edit","command","mcp"]`, the same as `qwen-worker` |
| Profile | **Coding** (`vscode-lm` / `copilot/claude-sonnet-5.5`, id `17gyzvwebd5`), bound in `modeApiConfigs` (H5). It must **never** be bound to Simple, because a local fallback that hits the same busy GPU would defeat the purpose. |

`customInstructions`: the `qwen-worker` rules word for word (scoped change only, never use `new_task` or switch modes, bound searches and logs, run the acceptance checks, checkpoint early, `attempt_completion` summary), plus:

- "If the brief includes a partial report from a previous local attempt, continue from it. Don't redo completed steps, and verify them instead."
- "Do not call `local_model_status` or route work. Routing is the supervisor's job."

Context budget: larger than the local worker's, but briefs stay one-change-sized so that results can be compared and token cost stays low.

### 12.3 MCP status tool `ollama-gateway-status`

| Aspect | Design |
|---|---|
| Location | `ollama-gateway/mcp/`, a separate package `ollama-gateway-mcp` (§7). It doesn't depend on the gateway package, so it installs on any client machine. |
| Language / SDK | Python ≥3.11, the official `mcp` SDK (`FastMCP`), `httpx`. Transport: **stdio**. |
| Entry point | `ollama-gateway-mcp` console script, or `python -m ollama_gateway_mcp` |
| Tool | `local_model_status(cold_is_available: bool \| None = None) -> dict`. Read-only, with an MCP `readOnlyHint` annotation. `None` uses the gateway default. `true`/`false` sends `?cold=available` / `?cold=unavailable`. |
| Returns | `{state, available, busy_reason, loaded_model, cache_age_ms, source, error}`. `state` is one of `IDLE\|COLD\|BUSY\|UNKNOWN`. `busy_reason` and `loaded_model` may be null. `cache_age_ms` comes from `upstream.cache_age_ms`. `source` is `gateway` or `fallback`. `error` is a short string when `source=fallback`. |
| Timeout | `OLLAMA_GW_STATUS_TIMEOUT_S`, default **2**, clamped to ≤2. It applies to the whole request (connect + read). |
| Error policy | **Never raises.** Timeout, connection error, non-200, invalid JSON, unknown `state`, or a missing `state`/`available` field all return `{state: UNKNOWN, available: false, source: fallback, error: ...}`. Values come from the response body; the tool doesn't recompute `available`. |
| Config (env) | `OLLAMA_GW_STATUS_URL` (required, e.g. `http://100.x.y.z:11434/gateway/status`). If it's unset, every call returns UNKNOWN with `error: "not configured"`. `OLLAMA_GW_API_KEY` is optional (sent as a Bearer token if the gateway's Q7 key is on). `OLLAMA_GW_STATUS_TIMEOUT_S` is optional. |
| Allowlist | The gateway sees the supervisor machine's tailnet IP. That IP must be in `security.allowlist`. It's normally the same machine as the worker, which with M6 also gives the hold owner's view (consistent with the worker's next call). |
| Registration | Global Zoo `mcp_settings.json` (recommended, Q17) or the project `.roo/mcp.json`. The snippet is shipped as `mcp.example.json`: `{"mcpServers":{"ollama-gateway-status":{"command":"ollama-gateway-mcp","args":[],"env":{"OLLAMA_GW_STATUS_URL":"http://<ts-ip>:11434/gateway/status"},"alwaysAllow":["local_model_status"],"disabled":false}}}`. On Windows, use the full path to the venv executable if it isn't on PATH. |

### 12.4 `validate.sh` superset check (H4 spec)

- Load the JSON export. Index modes by `slug`, and require `code-supervisor`, `qwen-worker` and `cloud-worker`.
- Normalize groups. A string `g` becomes `{g: {}}`. A tuple `[g, {fileRegex, ...}]` becomes `{g: {fileRegex}}`.
- For each worker W:
  - `names(sup) ⊇ names(W)`, otherwise FAIL `supervisor missing group X for W`.
  - For `edit`: if the supervisor has a `fileRegex`, W must have the identical one. Otherwise FAIL.
- WARN (not FAIL) if `names(qwen-worker) != names(cloud-worker)`. FAIL if the supervisor holds a group that neither worker has, so that equality stays the target and the set doesn't drift into a pure superset.
- Check the instruction markers. The supervisor must contain `Delegate-only`. Each worker must contain `never use new_task`.
- Compare `slug,name,description,roleDefinition,whenToUse,groups` between the YAML and JSON for all 3 modes, matched by slug. Expect a count of 3.
- Keep the existing checks: byte-identity, sensitive keys, route copy, and git-ignore.
