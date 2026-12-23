# Zoo Modes Export

Portable, git-trackable exports of `code-supervisor`, `qwen-worker` and `cloud-worker` modes plus the Orchestrator-only route. Gateway and MCP tool these modes rely on: [`ollama-gateway/README.md`](../../ollama-gateway/README.md), [`ollama-gateway/mcp/README.md`](../../ollama-gateway/mcp/README.md).

## Modes and Permissions

- `code-supervisor`: plans, checks `local_model_status`, delegates via `new_task`. Routes to `qwen-worker` when IDLE, `cloud-worker` when BUSY/UNKNOWN or on a `423` / `LOCAL_MODEL_*` rejection.
- `qwen-worker`: local implementation worker (Local profile, `qwen3.8-27B:163k` through the gateway).
- `cloud-worker`: fallback worker on the Simple profile (cloud, `copilot/claude-haiku-5.5`). Never bind it to the Local profile.

All three have groups `read, edit, command, mcp`.

**Permission-equality rationale.** Zoo does not let a subtask inherit its parent's permissions: each mode has only its own groups. Other harnesses do inherit, so a supervisor with fewer permissions than its workers could be narrowed, or a worker widened, depending on the harness. Giving the supervisor the same groups as the workers makes delegation behave the same everywhere. `validate.sh` checks that the supervisor's groups cover each worker's groups and that the supervisor has no group that neither worker has. It does not compare the two workers with each other.

**Delegate-only risk.** Because the supervisor can edit and run commands, "delegate-only" is a behavioural rule (instructions plus a marker that `validate.sh` checks), not a technical block. If the smoke test or a review shows the supervisor editing, tighten the instructions or add an audit.

## Artifact List

- `code-supervisor-qwen-worker.roomodes.json` — byte-identical copy of `.roomodes` (the source `.roomodes` is git-ignored, so `validate.sh` skips that check on a fresh clone).
- `code-supervisor-qwen-worker.export.yaml` — YAML export with `customModes:` list; import format unverified (see limits).
- `orchestrator-route/10-route-implementation-to-code-supervisor.md` — route rule copy.
- `validate.sh` — POSIX sh validation script (read-only).
- `README.md` — this file.

## Same-Workspace Discovery vs Cross-Workspace Import

### Same-Workspace (current repo)

- `.roomodes` in workspace root + `.roo/rules-orchestrator/` auto-loaded in that workspace.
- Reload VS Code window to pick up changes.

### Cross-Workspace Import

- Copy/merge into target workspace's `.roomodes` or import YAML via mode import UI.
- YAML import format unverified; if import fails, use JSON merge fallback (see below).

## Manual `.roomodes` Merge Fallback Steps

If target has no `.roomodes`: copy the file.

If target has `.roomodes`: append the three objects into its `customModes` array, check for slug collisions, never overwrite other modes.

### Python3 Merge Snippet (jq-free)

```python
import json
import shutil

target = "path/to/target/.roomodes"
source = "coding-env-setup/zoo-modes-export/code-supervisor-qwen-worker.roomodes.json"

with open(source) as f:
    export_data = json.load(f)

with open(target) as f:
    target_data = json.load(f)

existing_slugs = {m["slug"] for m in target_data.get("customModes", [])}
new_modes = [m for m in export_data["customModes"] if m["slug"] not in existing_slugs]

if new_modes:
    shutil.copy2(target, target + ".backup")
    target_data["customModes"].extend(new_modes)
    with open(target, "w") as f:
        json.dump(target_data, f, indent=2)
else:
    print("All slugs already present; no changes made.")
```

Run this in the target workspace directory. Do not execute here.

## Orchestrator Route Install

The Orchestrator only routes implementation work to `code-supervisor` if it has the routing rule. Without it, Orchestrator delegates to built-in `code`. The rule text is in `orchestrator-route/10-route-implementation-to-code-supervisor.md`. Install it one of two ways:

- **Global (recommended; applies in every project):** paste the "Implementation routing" paragraph into the global Orchestrator's custom instructions (Zoo → Modes → Orchestrator → Custom Instructions), or add it to the `orchestrator` entry's `customInstructions` in Zoo's global `custom_modes.yaml` (`%APPDATA%\Code\User\globalStorage\<zoo extension id>\settings\`). Back the file up first and reload the VS Code window afterwards.
- **One project only:** copy the file to `<project>/.roo/rules-orchestrator/`. It then applies only in that project, so Orchestrator in any other project still delegates to `code`. `.roo` is gitignored in this repo.

Rollback: remove the paragraph (global) or delete the rule file (project). Orchestrator returns to default `code` routing. Modes stay available. To remove modes too, delete the three entries from `.roomodes` or the global custom modes.

## Global Install of the Modes

The three modes can also be added to Zoo's global custom modes so they are selectable in every project. The routing rule is separate: install it globally as above for routing to work everywhere.

## Profile Binding

Mode→API profile binding is stored in UI state, not `.roomodes`. No model ID or endpoint is set here.

- `code-supervisor` → Coding profile (Claude Sonnet).
- `qwen-worker` → Local profile (`qwen3.8-27B:163k` via the gateway).
- `cloud-worker` → Simple profile (cloud Haiku; never the Local profile).

Profile binding is separate from this export; set in UI after reload. See `../zoo-code-model-assignment.md` for model assignment guidance. `../zoo-code-settings.json` holds the bindings (`modeApiConfigs`, including `cloud-worker`); import it via Zoo settings, then set the Local profile's `ollamaBaseUrl` to the gateway address. Turn off auto-retry for the Local profile by hand.

## Quick Validation

```sh
sh coding-env-setup/zoo-modes-export/validate.sh
```

`validate.sh` needs `sh` and `python3`. PyYAML is optional: without it, the YAML check prints `SKIP` and only verifies that the three slugs appear in the YAML. On Windows run it in WSL (`wsl sh coding-env-setup/zoo-modes-export/validate.sh`); install PyYAML there for the full YAML check (`pip install pyyaml` or `apt install python3-yaml`). The script must keep LF line endings (see `.gitattributes`).

## Smoke Test (gateway routing)

Prerequisite: `ollama-gateway-status` registered in MCP settings, auto-retry off for the Local profile, Zoo restarted.

1. Gateway up and IDLE: run the supervisor on a small task; confirm it calls `local_model_status` and delegates to `qwen-worker`.
2. Make the model busy (or stop Ollama so status is UNKNOWN); run again and confirm the work goes to `cloud-worker`.
3. Force a `423` / `LOCAL_MODEL_*` rejection on a `qwen-worker` call (start a long local request just after the status check) and confirm the supervisor re-delegates to `cloud-worker`.
4. Confirm the supervisor's own task made no edits.

Plus manual UI checks (not automated):

1. Reload VS Code window; confirm the three modes appear in the mode picker.
2. Select `code-supervisor`; confirm it uses the Coding profile (Claude Sonnet).
3. Select `qwen-worker`; confirm it uses the Local profile (`qwen3.8-27B:163k`).
4. Orchestrator mode, ask: "Add a comment line to README.md via implementation task."
5. Expect: Orchestrator creates subtask in `code-supervisor` (not `code`).
6. Supervisor creates nested subtask in `qwen-worker` (or `cloud-worker` when the gateway says BUSY/UNKNOWN); supervisor makes no edits.
7. Confirm API provider/model per task header or request log: Sonnet for supervisor, Qwen for `qwen-worker`, Haiku for `cloud-worker`.

## Limits

- No live UI verification performed by this export.
- YAML import format unverified; use JSON fallback if import fails.
- Profile binding not portable via `.roomodes`; set in UI.
- Route file lives under `.roo/` which is gitignored here; target repo may need different handling.
