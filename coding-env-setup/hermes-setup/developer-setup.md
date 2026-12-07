# Developer setup: Hermes profile delegation

Use these steps to reproduce the **read-only** setup, not to enable unattended coding. Commands below use Bash (Git Bash on Windows). Start in `coding-env-setup/hermes-setup` with the existing default profile active. The [profile list](README.md) gives the six names and their model assignments.

## 1. Check what is already installed

```bash
hermes --version
hermes profile list
hermes -p default config get model.provider
hermes -p default config get model.default
hermes -p default plugins show advanced-delegation
# Only if advanced-delegation is installed and enabled in default:
hermes -p default delegation config --show
# On a shared-host client, ask the owner for the base URL; localhost is this client.
# Set OLLAMA_BASE to that origin (without /v1); the default below is for a local host.
OLLAMA_BASE=${OLLAMA_BASE:-http://localhost:11434}
OLLAMA_BASE=${OLLAMA_BASE%/}
curl --fail --silent --show-error "$OLLAMA_BASE/v1/models"
```

Keep existing profiles, credentials, and routes. Use the approved host where the local weights are installed. The picker in step 2 asks which exact installed tag to use; there is no recommended or silently selected model. If the catalog is empty, check the host before considering a download. Confirm both Copilot model IDs in your account as well. A model listing is not an inference test.

On a fresh install, `plugins show` may report `Plugin 'advanced-delegation' not found` and `hermes delegation` may be an unknown command: the plugin supplies the command. `hermes plugins search advanced-delegation` checks the catalog without installing it. If the owner approves, run `hermes -p default plugins install advanced-delegation --enable`, then repeat `plugins show` and `delegation config --show` in `default`. Keep the existing backend, routes and spawn depth; the fixture supplies the first hop temporarily. If a required model or plugin is missing, stop for owner approval; don't substitute a model, download a plugin without approval, or print an auth file. Selecting Copilot on a new profile can trigger Hermes's automatic plugin migration; check policy **before** selecting it.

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

Bind only the **named** profiles. For each of the five Copilot profiles, use `hermes -p NAME model` and select the verified Copilot model from the table. Use the existing login; don't copy `.env` or `auth.json`. On the tested account Astra used the Responses API and Sonnet used Chat Completions.

**Check sign-in from the named profile:** `hermes -p default auth status copilot` can say `logged in` while `hermes -p code-supervisor auth status copilot` says `logged out`. `--no-credentials` does not copy the default profile’s `.env`. A Copilot token supplied only there is not a shared login. In an interactive terminal, run `hermes -p default auth add copilot` and complete the GitHub device sign-in yourself. Recheck each named Copilot profile and run a one-turn prompt there. If a profile still cannot sign in through the shared login, use `hermes -p NAME auth add copilot` for that profile. Do not copy tokens or auth files, or use a successful prompt from `default` as evidence that a specialist works.

### Choose the worker model and enable its monitor

From this directory, with `local-coding-worker` already created and restricted:

```bash
python configure_worker.py
```

The wizard asks for the **native Ollama origin**, lists the locally backed models installed there, then asks **which model Hermes should use**. Enter a menu number or the exact tag, including any namespace and quantization suffix. Even a one-model catalog requires a choice. Confirm to set and read back only the worker’s provider, `/v1` endpoint, tag and API mode. It never pulls a model or runs inference. Re-run to switch; use `--preview` to try the picker without writing anything. Declining or an invalid choice leaves the worker unchanged.

A separate prompt offers to append the [auto-monitor rule](monitor-rule.md) to the **default coordinator’s** `SOUL.md`. Accept for cross-project Desktop monitoring, then start a fresh chat. The rule contains this checkout’s absolute path: keep the checkout available. An identical block is reused; a moved checkout or edited block needs a manual merge. To inspect/render it without writing: `python configure_worker.py --print-monitor-rule`. To undo, remove only the marked `local-llm-setup:worker-monitor` block; for a single task simply ask for no monitor. Existing named profiles are not reseeded. Merge the monitor guidance from [roles.json](roles.json) into existing supervisor/worker personas if needed; do not replace their instructions or grant shell tools.

From the repo root, `bash coding-env-setup/setup-coding-env.sh --hermes-worker` or `.\coding-env-setup\setup-coding-env.ps1 --hermes-worker` enters the same wizard. Without that switch the entry points remain project-rule-only. Requires Python 3.9+ and the installed `hermes` CLI for apply.

**Developer machine using a shared host?** Verify the model list and inference from that device using the [Windows host/client guide](../../llm-server-setup/windows-ollama-setup.md). Use the tested origin and Serve port in `OLLAMA_BASE` for the **worker profile only**. Do not change the default Copilot endpoint. The bundled fixture below intentionally verifies loopback only; use a direct worker smoke test for remote connectivity. Workspace rules are separate: see [project setup](../ai-rules-setup.md).

## 3. Configure the coordinator, not the worker

Check `hermes -p code-supervisor plugins show advanced-delegation`. If it is absent but already present in `default`, obtain approval to copy **only** the trusted `plugins/advanced-delegation/` directory into the new supervisor's `plugins/` directory. Alternatively, with installation approval, run `hermes -p code-supervisor plugins install advanced-delegation --enable` to install the catalog-pinned copy directly; verify its version with `plugins show`. Do not copy the whole profile or overwrite another plugin. If a Windows plugin enable fails specifically while renaming `.publish-*` to `config.yaml` (`WinError 5`), check that profile’s `plugins show` output. If still disabled, retry the same enable once; stop on a persistent error rather than changing file permissions. `hermes -p NAME config path` identifies each profile home. Then:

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

In Desktop, the initiating coordinator opens the [worker monitor](worker-monitor.md) automatically for local tasks when the rule and Terminal tools are available. For a CLI one-shot use the monitored launcher below; the monitor itself never submits a prompt.

Start a fresh session after config changes. Run the direct worker check on either topology. Run the last two commands **only** on the fixture’s supported Hermes version and loopback topology. A shared-host setup can use a direct worker check plus a separate text-only handoff from the supervisor; neither proves two-level nesting.

```bash
printf '%s\n' 'No tools. Reply WORKER_READY.' | python run_local_task.py --query-file -
python read_only.py
python read_only.py --run 'Return a five-line brief for reviewing a documentation change. No edits.'
```

Use the Python interpreter from the Hermes installation (`python -c 'import hermes_cli'` should succeed). [read_only.py](read_only.py) targets Hermes `v0.23.5`, the named Copilot models and your selected worker tag, `https://api.business.githubcopilot.com`, and `http://localhost:11434/v1`. It refuses an existing managed-policy directory. On Hermes `v0.23.6`, the old `tools.delegate_tool_routes` import is absent even in the Hermes interpreter; a `ModuleNotFoundError` there is a fixture compatibility failure, not a failed inference. If your version, account endpoint, or worker endpoint differs, or an administrator manages your installation, **do not disable the checks**; use an approved fixture for that environment.

Without `--run`, expect both routes to resolve and **no inference**. With `--run`, look for two `subagent.complete` events: the worker’s `parent_id` must match Sonnet's `subagent_id`. A marker reply or a successful preflight alone does not prove nesting. If the worker model is listed but times out, check `ollama ps` and retry after competing work finishes; don't restart a shared server just for this test.

**Before enabling edits:** A worker inherits its parent's tool restrictions. Manual shell approvals do not gate ordinary file writes. Test a workspace boundary and a denied out-of-scope write in a disposable workspace before giving either agent file or shell tools. Keep messages, billing, purchases, and design releases behind explicit human approval. Nothing in this guide enables them.

**Undo:** The fixture discards its temporary policy automatically. To keep the profiles but stop delegation, use `hermes -p code-supervisor plugins disable advanced-delegation`. To remove a profile created here, use `hermes profile delete NAME` after preserving any work you need. Do not delete `default` or its plugins.

Hermes reference: [Profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles) · [Delegation](https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation).
