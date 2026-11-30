# Zoo Modes Export

Portable, git-trackable exports of `code-supervisor` and `qwen-worker` modes plus the Orchestrator-only route.

## Artifact List

- `code-supervisor-qwen-worker.roomodes.json` — byte-identical copy of `.roomodes`.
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

If target has `.roomodes`: append the two objects into its `customModes` array, check for slug collisions, never overwrite other modes.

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

## Orchestrator-Only Route Install

Copy `orchestrator-route/10-route-implementation-to-code-supervisor.md` to `<target>/.roo/rules-orchestrator/`. Note that `.roo` is gitignored in this repo; target repo may need its own tracking decision.

Rollback: delete that file. Orchestrator returns to default `code` routing. Modes stay available. To remove modes too, delete the two entries from `.roomodes`.

## Global Alternative

Global mode routing can be configured elsewhere; this export is workspace-local. Compatibility not claimed for global installs.

## Profile Binding

Mode→API profile binding is stored in UI state, not `.roomodes`. No model ID or endpoint is set here.

- Suggest Claude Sonnet profile for `code-supervisor`.
- Suggest local Qwen3.5 profile for `qwen-worker`.

Profile binding is separate from this export; set in UI after reload. See `../zoo-code-model-assignment.md` for model assignment guidance. `../zoo-code-settings.json` is a separate settings export (current bindings for both modes) not required and not modified by this export.

## Quick Validation

```sh
sh coding-env-setup/zoo-modes-export/validate.sh
```

Plus smoke-test steps from `.roo/CODE-SUPERVISOR-ROUTING.md` (manual UI checks, not automated):

1. Reload VS Code window; confirm both modes appear in the mode picker.
2. Select `code-supervisor`; choose Claude Sonnet profile if available.
3. Select `qwen-worker`; choose local Qwen3.5 profile.
4. Orchestrator mode, ask: "Add a comment line to README.md via implementation task."
5. Expect: Orchestrator creates subtask in `code-supervisor` (not `code`).
6. Supervisor creates nested subtask in `qwen-worker`; supervisor makes no edits.
7. Confirm API provider/model per task header or request log — Sonnet for supervisor, Qwen3.5 for worker.

## Limits

- No live UI verification performed by this export.
- YAML import format unverified; use JSON fallback if import fails.
- Profile binding not portable via `.roomodes`; set in UI.
- Route file lives under `.roo/` which is gitignored here; target repo may need different handling.
