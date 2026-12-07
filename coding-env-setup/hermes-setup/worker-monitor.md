# Watch the local worker: client and host

**Hermes Desktop:** enable the coordinator rule in [worker setup](developer-setup.md#choose-the-worker-model-and-enable-its-monitor), start a fresh chat, and assign a local worker task. The coordinator opens or reuses a compact native window for direct and supervised jobs. The model name is in the banner, with live decode tok/s and device-wide NVIDIA GPU utilization above the scrolling task log. Both metrics include a short recent-history graph; missing samples are gaps, not zeros. Use **Keep on top** to keep it visible. Select **Show exchange** to pin the displayed task and show its brief/replies; switching it off clears the log and resumes your previous selection. Closing the window stops observation only. Say *“no monitor for this task”* to opt out. This is an instruction for a coordinator with Terminal tools, not a system-wide hook. Raw CLI calls and restricted children do not open Desktop panes.

**CLI, including a remote terminal:** use one of these commands from the checkout. The launcher uses a popup on an interactive graphical desktop and the current terminal over SSH, in CI or when redirected. Pass `--window` or `--terminal` to override. It returns the Hermes exit code, and closes its own watcher when the one-shot ends. Use `-` instead of a filename for piped input.

```console
python coding-env-setup/hermes-setup/run_local_task.py --query-file brief.txt
python coding-env-setup/hermes-setup/run_local_task.py --supervised --query-file brief.txt
```

The first command calls the local worker directly. The second sends the brief to the configured **hosted code supervisor** for local delegation. Neither grants new tools. For an existing interactive CLI chat, start `python watch_worker.py --since` in a second terminal before dispatch. In Desktop you can also expand **Subagents** above the input in the spawning conversation. No packages, new listeners or admin rights are required (Python 3.9+).

**Open the widget manually** from the repo root:

```console
python watch_worker.py --window
```

Tkinter/Tk is optional: if it or a desktop display is missing, the watcher falls back to terminal text. `--once` and `--list` always print text. The popup uses the local `nvidia-smi` utility if present. With multiple reporting GPUs it names the busiest device; this is whole-device utilization, not just Ollama’s share. If the driver is missing, the hardware is unsupported, or Ollama is remote, GPU shows `n/a` rather than the client’s utilization. Use `--host-only --window --model "EXACT_INSTALLED_TAG"` on the graphical model host for both live metrics.

## Where should I run the monitor?

| Topology | Run here | What you see |
|---|---|---|
| Hermes and Ollama on one workstation | `python watch_worker.py` | Task activity plus residency, VRAM and supported runner counters. |
| Hermes on a developer machine, Ollama on an approved private host | `python watch_worker.py` **on the Hermes client** | Local task steps and optional handoff text, plus residency and VRAM from the worker’s configured host. The remote native API does not provide live decode tok/s; `n/a` is expected. |
| Dedicated Ollama host, even without Hermes | `python watch_worker.py --host-only --model "EXACT_INSTALLED_TAG"` **on the host** | Only host-wide model/runner telemetry, never another machine’s Hermes database or prompts. Replace the placeholder with your actual tag. |

Run both views simultaneously if desired. To see the host view from your desk, use an **already authorized interactive SSH session** to the host, change to its checkout and run the host-only command there. This repo does not provision SSH or copy transcripts. Do not expose `/slots` or a runner port via Serve/Funnel.

## Reading the view

| Readout | What it tells you |
|---|---|
| **Hermes task / Step** | The delegation ID and latest observable phase: awaiting activity, using a named tool, worker responding, or an end status. If the supervisor prefixes the goal with `Step 2/4: …`, that number is shown. There's no inferred percentage. Direct profile sessions are labeled separately; “session closed” isn't an acceptance verdict. |
| **Ollama / Runner slot** | `loaded` means resident in memory, **not** generating. A compatible local llama.cpp runner distinguishes idle, prompt processing (prefill) and decoding. Decode **tok/s** is the change in generated tokens divided by monotonic elapsed time for the same slot and request. The first sample has no rate. Slot activity is **host-wide**: another client can be generating while your worker waits. |
| **Exchange** | The supervisor's goal and recent worker reply/handoff excerpts from that task, not reasoning or tool arguments. A direct worker call shows `Caller`, not `Supervisor`. `--exchange` is opt-in because briefs and replies can contain proprietary text or secrets. Omit it when sharing your screen. This is a compact handoff view, not a verbatim transcript. |
| **Last recorded event / quiet** | A quiet transcript and a moving decode counter usually mean buffered output. A flat **active** slot counter for the warning interval is a reason to investigate, not proof of failure. Idle slots, prompt ingestion, and unreachable telemetry are not displayed as zero decode speed. Nothing is restarted or cancelled. |

**Useful commands** (from the repo root):

```console
python watch_worker.py --once                        # snapshot, no prompt sent
python watch_worker.py --list                        # task IDs, newest first
python watch_worker.py --task TASK_ID --exchange     # pin one; don't switch to another run
python watch_worker.py --interval 3 --quiet-after 60
```

**Target selection:** the client reads `model.default` and `model.base_url` from `local-coding-worker` at startup; restart the watcher after a model switch. Explicit `--model` and `--ollama-base` together bypass profile discovery. Use the approved native origin without `/v1`. `/api/ps` reports residency and VRAM, not live token counters. Run the monitor **on the Ollama host** for live decode speed; read the exchange on the Hermes client. Do not expose the runner port through Tailscale Serve or a public listener. On Windows the monitor discovers a single loopback `llama-server.exe` child of the Ollama listener when just the selected model is loaded. On other local hosts, `--runner http://127.0.0.1:PORT` can select an already-known, matching llama.cpp runner that supports `GET /slots`. `--runner off` disables that probe. Missing, disabled, or ambiguous telemetry displays `n/a`; it never starts a benchmark to manufacture a rate.

**If the view is empty:** check the model tag and `--home` (the Hermes base directory containing `profiles/`, **not** the repo). It reads `cache/delegation/live/deleg_*/` under `default` and `code-supervisor`, plus the 20 most recent matching direct sessions from `profiles/local-coding-worker/state.db` read-only. The model must be identified in the delegation manifest; some releases only add it on completion. Cold starts, Hermes buffering, cache retention, a nonstandard cache location, or an older Hermes schema can limit what is visible. No raw session dumps are sent anywhere. For the full exchange in a normal Desktop run, use the child transcript in the owning chat.

`Ctrl+C` in a standalone watcher stops only observation. Interrupting the combined CLI launcher can also interrupt its job. Unpinned mode follows the newest matching local record and can switch between tasks; `--since` hides old jobs, but does not prove ownership. Use `--task` to pin concurrent jobs before revealing exchanges. To disable cross-project automatic launch, remove the marked `local-llm-setup:worker-monitor` block from the default `SOUL.md`; override or remove the monitor paragraph in `.hermes.md` if project rules also enable it.

[Hermes delegation](https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation) · [Ollama model residency](https://docs.ollama.com/api/ps) · [Ollama per-response usage](https://docs.ollama.com/api/usage)
