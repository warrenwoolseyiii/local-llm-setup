# Developer setup: Hermes profile delegation

Use these steps to reproduce the **read-only** setup, not to enable unattended coding. Commands below use Bash (Git Bash on Windows). Start in `coding-env-setup/hermes-setup` with the existing default profile active. The [profile list](README.md) gives the six names and their model assignments.

## 1. Check what is already installed

```bash
hermes --version
hermes profile list
hermes -p default config get model.provider
hermes -p default config get model.default
hermes -p default plugins show advanced-delegation
hermes -p default delegation config --show
ollama list
curl --fail --silent --show-error http://localhost:11434/v1/models
```

Keep existing profiles, credentials, and routes. Use the actual Ollama endpoint on your machine, and confirm the exact model IDs in your Copilot account. A model listing is not an inference test. If a model or plugin is missing, stop for owner approval; don't substitute a model, download a plugin, or print an auth file. Selecting Copilot on a new profile can trigger Hermes's automatic plugin migration; check policy **before** selecting it.

For orchestration across repositories, **merge** the following into the existing default profile’s `SOUL.md` (beside the path from `hermes -p default config path`). Do not replace its identity or change approvals:

> Prioritize orchestration. Own design, scope, dependencies, and acceptance checks; delegate bounded execution to the lowest-cost capable worker. Use Sonnet for supervised dependent steps. Tell each subagent to stop and return on completion or blockage with the deliverable, checks, evidence, untested items and blockers. Verify results before closing. If the route is unavailable, use an authorized restricted named-profile session or report the blocker; never silently substitute a cloud model.

## 2. Create and seed the specialists

Repeat the block for each **new** profile, setting `p` to a name from [roles.json](roles.json). The `description` is what the coordinator should see; `soul` is the specialist's `SOUL.md`. This example leaves API keys and aliases alone. Run in a subshell so failure stops that profile's setup.

```bash
(
  set -e
  p=code-supervisor  # change for the next new profile
  desc=$(python -c 'import json,sys; print(json.load(open("roles.json", encoding="utf-8"))[sys.argv[1]]["description"])' "$p")
  hermes profile create "$p" --no-alias --no-skills --no-credentials --description "$desc"
  # Only reached after a successful create. Never overwrite an existing profile's SOUL.md.
  cfg=$(hermes -p "$p" config path)
  python -c 'import json,sys; from pathlib import Path; c=Path(sys.argv[2].strip()); assert c.is_file() and c.parent.name==sys.argv[1]; (c.parent/"SOUL.md").write_text(json.load(open("roles.json",encoding="utf-8"))[sys.argv[1]]["soul"],encoding="utf-8")' "$p" "$cfg"
  hermes -p "$p" config set approvals.mode manual
  tools='["web"]'
  deny=(file terminal code_execution browser computer_use coding skills cronjob kanban messaging connectors catalog memory project desktop_ui)
  if [ "$p" = code-supervisor ]; then
    tools='["web","delegation"]'
  else
    deny+=(delegation)
    hermes -p "$p" config set delegation.orchestrator_enabled false
  fi
  hermes -p "$p" config set platform_toolsets.cli "$tools"
  hermes -p "$p" config set agent.disabled_toolsets "$(python -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${deny[@]}")"
)
```

Bind only the **named** profiles. For each of the five Copilot profiles, use `hermes -p NAME model` and select the verified Copilot model from the table. Use the existing login; don't copy `.env` or `auth.json`. On the tested account Astra used the Responses API and Sonnet used Chat Completions. For Ollama the following settings reproduced the local worker:

```bash
hermes -p local-coding-worker config set model.provider custom
hermes -p local-coding-worker config set model.base_url http://localhost:11434/v1
hermes -p local-coding-worker config set model.default 'hf.co/unsloth/Qwen3.8-27B-GGUF:UD-IQ4_XS'
hermes -p local-coding-worker config set model.api_mode chat_completions
```

**Developer machine using a shared host?** Verify the model list and inference from that device using the [Windows host/client guide](../../llm-server-setup/windows-ollama-setup.md). In the **worker profile only**, replace the loopback `model.base_url` above with the tested `http://<host-tailnet-ip>:11434/v1` (or your chosen Serve port). Do not change the default Copilot endpoint. The bundled fixture below intentionally verifies loopback only; use a direct worker smoke test for remote connectivity. Workspace rules are separate: see [project setup](../ai-rules-setup.md).

## 3. Configure the coordinator, not the worker

Check `hermes -p code-supervisor plugins show advanced-delegation`. If it is absent but already present in `default`, obtain approval to copy **only** the trusted `plugins/advanced-delegation/` directory into the new supervisor's `plugins/` directory. Do not copy the whole profile or overwrite another plugin. `hermes -p NAME config path` identifies each profile home. Then:

```bash
hermes -p code-supervisor plugins enable advanced-delegation
hermes -p code-supervisor delegation config
hermes -p code-supervisor config set delegation.orchestrator_enabled true
hermes -p code-supervisor config set delegation.max_spawn_depth 2
hermes -p code-supervisor config set delegation.max_concurrent_children 1
hermes -p code-supervisor delegation config --show
```

In the picker choose **Profile routes**, add `local-coding-worker` with its description, and make it the default for untagged **subtasks**. Do not select Model routes: that chooses a model, not the worker's persona. Leave `default` unchanged. The two-level test supplies its first hop temporarily; a profile-route default alone does not decide which user requests should be delegated.

## 4. Verify before using it

Start a fresh session after config changes. First verify direct inference, then routing:

```bash
hermes -p local-coding-worker chat --oneshot -Q --max-turns 1 -q 'No tools. Reply WORKER_READY.'
python read_only.py
python read_only.py --run 'Return a five-line brief for reviewing a documentation change. No edits.'
```

Use the Python interpreter from the Hermes installation (`python -c 'import hermes_cli'` should succeed). [read_only.py](read_only.py) targets Hermes `v0.23.5`, the model IDs in this guide, `https://api.business.githubcopilot.com`, and `http://localhost:11434/v1`. It refuses an existing managed-policy directory. If your account uses another endpoint or an administrator manages your installation, **do not disable the checks**; use an approved fixture for that environment.

Without `--run`, expect both routes to resolve and **no inference**. With `--run`, look for two `subagent.complete` events: Qwen's `parent_id` must match Sonnet's `subagent_id`. A marker reply or a successful preflight alone does not prove nesting. If Qwen is listed but times out, check `ollama ps` and retry after competing work finishes; don't restart a shared server just for this test.

**Before enabling edits:** A worker inherits its parent's tool restrictions. Manual shell approvals do not gate ordinary file writes. Test a workspace boundary and a denied out-of-scope write in a disposable workspace before giving either agent file or shell tools. Keep messages, billing, purchases, and design releases behind explicit human approval. Nothing in this guide enables them.

**Undo:** The fixture discards its temporary policy automatically. To keep the profiles but stop delegation, use `hermes -p code-supervisor plugins disable advanced-delegation`. To remove a profile created here, use `hermes profile delete NAME` after preserving any work you need. Do not delete `default` or its plugins.

Hermes reference: [Profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles) · [Delegation](https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation).
