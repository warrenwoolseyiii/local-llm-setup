# Ollama liveness spike

Standalone repo-only prototype. **Not installed, not active, and not an
admission guard.** It does not dispatch a worker, inspect `/slots`, fall back
to the cloud, or change any Hermes profile, plugin, or setting.

## Run deliberately

Requires Python 3.11+ and `httpx`. From the repository root:

```text
python -B spikes/001-ollama-liveness/probe.py --help
python -B spikes/001-ollama-liveness/probe.py
python -B spikes/001-ollama-liveness/probe.py --model "YOUR_EXACT_MODEL" --base-url http://localhost:11434/v1
```

The default command lazily calls `worker_profile.read_worker_model()` in
`coding-env-setup/hermes-setup/worker_profile.py`. That helper reads only the
named `local-coding-worker` model configuration via the official Hermes CLI.
The configured provider must be `custom`. Give both overrides or neither; both
skip the config lookup. Supply only a trusted local Ollama HTTP origin (`localhost`
with normal OS resolution, or a loopback IP), optionally ending in `/v1`. No
credentials, proxies, or redirects are used. The two commands without `--help`
can run real inference; use the fixture command below for offline verification.

## What the status means

- `GET /api/ps` gets up to 5 seconds and a bounded response. The exact model is
  compared against `name` and `model`. If residency cannot be determined, no
  generation is attempted. `loaded` describes that snapshot only.
- One `POST /api/generate` sends `Reply with hello.` with `stream: false`,
  `think: false`, and `num_predict: 4`. The deadline covers the request and
  body read: 30 seconds if the target appeared loaded, 60 if it did not. The
  response body limit is 64 KiB for each endpoint. No retry or model substitution.
- Exit **0**, `RESPONSIVE`: HTTP 200, JSON object, `done: true`, and a string
  `response` before the deadline, with no `error` field. The `model` field is
  optional; if present, it must be a nonblank string matching the requested
  model. For this comparison only, an untagged name and the same name with
  `:latest` are equivalent. The text need not say hello.
- Exit **2**, `TIMEOUT` (`slow_or_unavailable`): the generation deadline ran
  out. It is not proof of a busy server. A cold load can take more than 60
  seconds; a loaded model can still hit the 30-second limit.
- Exit **3**, `UNKNOWN`: invalid arguments or config, failed residency query,
  or an HTTP, read, or payload failure. Unsupported generation settings are
  not retried. The JSON reports only status, the residency snapshot, the
  applied generation budget, generation elapsed seconds (excluding `/api/ps`),
  and a fixed reason where applicable. Unavailable fields are `null`.

This is not a load, idle, queue, or capacity guarantee. A short prompt can
succeed while another request is active on a parallel slot or another client
starts work before dispatch (false positive). Cold loading, contention, or a slow
server can make a usable model miss the deadline (false negative). The single
short prompt **is inference**: it can load or warm the model, use a slot and
compute, and affect another client. On expiry the probe cancels its own request
and closes its response/client; whether Ollama stopped the work is unknown.
It does not unload the model or establish that the queue is empty.

If integrated later, one pass would apply only to that moment: it cannot clear
an entire batch, reserve parallel capacity, or guarantee a continuation will
work. A timeout is not permission to start duplicate work; a supervisor could
consider takeover only within existing authorization and only if no worker
child started. This prototype takes no such action.

## Offline verification

```text
python -B -m unittest discover -s tests -p test_ollama_liveness_spike.py -v
```

Fixtures use an in-process `httpx.MockTransport` and controlled clocks.

## Verdict: VALIDATED FOR THE TRIAL

On the local Windows host, the configured worker model returned `RESPONSIVE`
from a cold state in **10.071282 s** with the 60-second budget, then from a
loaded state in **0.260983 s** with the 30-second budget. With the user’s
separate request already running, a third probe returned `RESPONSIVE` in
**10.741197 s**; the user reported their request finished while that probe was
running. That is consistent with waiting, but it does not prove queueing or rule
out parallel processing. With a longer user request still running, a fourth
probe returned `TIMEOUT / slow_or_unavailable` in **30.005272 s**, as intended.
The user confirmed their request was still running after the timeout.

Each probe was an ordinary four-token-maximum request; no worker was dispatched
and no client was stopped. These observations validate the proposed heuristic
for this limited trial, not slot exclusivity or a reservation. Server-side
cancellation of a timed-out probe and automatic supervisor takeover remain
untested. The prototype is not installed or connected to routing.

