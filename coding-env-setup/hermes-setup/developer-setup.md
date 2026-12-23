# Hermes developer setup

Step-by-step setup for the Hermes engineering profiles. See [README.md](README.md) for the role table and routing flow, [Zoo Code modes](../zoo-modes-export/README.md) for the shared design, [model assignment](../zoo-code-model-assignment.md) for the model-to-profile mapping, and the [Ollama gateway MCP](../../ollama-gateway/mcp/README.md) for the status server.

Hermes docs: [Profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles) · [Delegation](https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation)

Unless a step says otherwise, run commands in **Bash** (Git Bash on Windows) from `coding-env-setup/hermes-setup`. Exceptions: the unit tests in §10 run from the repo root, and `<repo>` in §7 is the repo root.

## 1. Prerequisites

- Hermes **v1.0.X (any 1.0.x patch release)** installed and on `PATH`.
- The Ollama gateway running at `http://<gateway-ip>:11434`.
- The MCP venv built: `cd ../../ollama-gateway/mcp && python -m venv .venv && .venv/Scripts/python -m pip install -e .` (see [ollama-gateway/mcp/README.md](../../ollama-gateway/mcp/README.md)).
- The `advanced-delegation` plugin installed and enabled in the relevant profiles. Verify with:
  ```bash
  hermes -p default plugins show advanced-delegation
  ```
- The client's tailnet IP added to the gateway `security.allowlist`.

## 2. Version check

```bash
python verify_hermes_version.py
```

This checks for **v1.0.X (any 1.0.x patch release)**; the reference install is v1.0.8. If the CLI reports a revision prefix, it must match the `REFERENCE_REVISION` constant in the script. A version-only success (no revision reported) means the revision is unverified.

## 3. Create the profiles

`default` already exists and is not created. Skip any profile that already exists (check with `hermes profile list`).

```bash
for p in architect ask debug code-supervisor qwen-worker cloud-worker; do
  if hermes profile list | grep -q "^$p "; then
    echo "skip $p (exists)"
    continue
  fi
  desc=$(python -c "import json; print(json.load(open('roles.json',encoding='utf8'))['$p']['description'])")
  hermes profile create "$p" --description "$desc" --no-alias --no-skills --no-credentials
done
```

## 4. Write each SOUL.md

Locate each profile's home directory and write the `soul` field from `roles.json` into `SOUL.md` there.

```bash
for p in architect ask debug code-supervisor qwen-worker cloud-worker; do
  home=$(hermes -p "$p" config path | xargs dirname)
  python -c "
import json, pathlib
data = json.load(open('roles.json', encoding='utf8'))
pathlib.Path('$home', 'SOUL.md').write_text(data['$p']['soul'], encoding='utf8')
print('wrote $home/SOUL.md')
"
done
```

For `default`, merge the content of [intake-rule.md](intake-rule.md) into its `SOUL.md`. Never overwrite an existing identity block without approval.

## 5. Models and providers

Read [model-manifest.json](model-manifest.json) for exact values. Print the mapping with:

```bash
python profile_models.py <profile>
```

### Claude profiles (default, architect, ask, debug, code-supervisor, cloud-worker)

```bash
hermes -p NAME config set model.provider copilot
hermes -p NAME config set model.default claude-opus-5.5    # default, architect
hermes -p NAME config set model.default claude-sonnet-5.5  # debug, code-supervisor
hermes -p NAME config set model.default claude-haiku-5.5   # ask, cloud-worker
```

### qwen-worker (local model via gateway)

```bash
hermes -p qwen-worker config set model.provider custom
hermes -p qwen-worker config set model.default qwen3.8-27B:163k
hermes -p qwen-worker config set model.base_url http://<gateway-ip>:11434/v1
```

> **Copilot auth:** In the reference setup the Claude profiles shared the default profile's Copilot login. If a profile reports logged out, run `hermes -p NAME auth add copilot`.

## 6. Toolsets

Enable or disable toolsets per profile with `hermes -p NAME tools enable|disable <toolset> --platform cli`.

| profile | toolsets |
|---|---|
| `architect` | file |
| `ask` | file |
| `debug` | file, terminal |
| `code-supervisor` | file, terminal, delegation |
| `qwen-worker` | file, terminal |
| `cloud-worker` | file, terminal |

Workers do **not** get `delegation`.

```bash
hermes -p architect tools enable file --platform cli
hermes -p ask tools enable file --platform cli
hermes -p debug tools enable file --platform cli
hermes -p debug tools enable terminal --platform cli
hermes -p code-supervisor tools enable file --platform cli
hermes -p code-supervisor tools enable terminal --platform cli
hermes -p code-supervisor tools enable delegation --platform cli
hermes -p qwen-worker tools enable file --platform cli
hermes -p qwen-worker tools enable terminal --platform cli
hermes -p cloud-worker tools enable file --platform cli
hermes -p cloud-worker tools enable terminal --platform cli
```

Workers must end with ONLY `file` and `terminal` enabled, and never `delegation`. Disable any extra toolset:

```bash
hermes -p qwen-worker tools disable delegation --platform cli
hermes -p cloud-worker tools disable delegation --platform cli
```

Verify (expected: `file` and `terminal` enabled; `delegation` disabled and nothing else enabled):

```bash
hermes -p qwen-worker tools list --platform cli
hermes -p cloud-worker tools list --platform cli
```

## 7. MCP (default and code-supervisor; never the workers)

A delegated child gets MCP tools only from its parent, so register the `ollama-gateway-status` MCP server in `default` (so it can pass the tool down) and in `code-supervisor`. Never register it in `qwen-worker` or `cloud-worker`:

```bash
for p in default code-supervisor; do
  hermes -p $p mcp add ollama-gateway-status \
    --env OLLAMA_GW_STATUS_URL=http://<gateway-ip>:11434/gateway/status \
    --env OLLAMA_GW_STATUS_TIMEOUT_S=2 \
    -- <repo>/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe
done
```

On Linux or macOS the path is `<repo>/ollama-gateway/mcp/.venv/bin/ollama-gateway-mcp`.

No `trust` key is needed; a server without one is fully trusted.

If the gateway sets `security.api_keys`, add `--env OLLAMA_GW_API_KEY=<key>`.

Inheritance: `default` passes MCP down (`true`); `code-supervisor` stops it (`false`), so the workers never get the tool:

```bash
hermes -p default config set delegation.inherit_mcp_toolsets true
hermes -p code-supervisor config set delegation.inherit_mcp_toolsets false
```

`default`'s SOUL.md (from [intake-rule.md](intake-rule.md)) forbids it from calling `local_model_status` itself; routing is the supervisor's job.

## 8. Worker retry settings

Both `qwen-worker` and `cloud-worker` use:

```bash
hermes -p qwen-worker config set agent.api_max_retries 1
hermes -p qwen-worker config set agent.auto_recovery_cycles 0
hermes -p cloud-worker config set agent.api_max_retries 1
hermes -p cloud-worker config set agent.auto_recovery_cycles 0
```

## 9. Delegation routes

### default (orchestrator intake routes)

Set `delegation.backends.profile_routes` from [intake-routes.json](intake-routes.json):

```bash
routes=$(python -c 'import json; print(json.dumps(json.load(open("intake-routes.json",encoding="utf8"))),end="")')
hermes -p default config set delegation.backends.profile_routes "$routes"
hermes -p default config set delegation.orchestrator_enabled true
hermes -p default config set delegation.backend profile_routes
hermes -p default config set delegation.inherit_mcp_toolsets true
```

### code-supervisor (worker routes)

Configure the supervisor's routes to `qwen-worker` (default child) and `cloud-worker`:

```bash
hermes -p code-supervisor delegation config
# choose "Profile routes" when prompted
hermes -p code-supervisor delegation config --show
```

The route structure is defined in [intake-routes.json](intake-routes.json).

## 10. Verification

```bash
# Model and settings check (exit 0; slow, roughly two minutes; varies by hardware)
python profile_models.py --check

# MCP server connects and lists local_model_status
hermes -p code-supervisor mcp test ollama-gateway-status

# MCP server visible to code-supervisor
hermes -p code-supervisor tools list --platform cli

# MCP server NOT visible to workers
hermes -p qwen-worker tools list --platform cli
hermes -p cloud-worker tools list --platform cli

# Unit tests (run from the repo root)
python -m unittest discover -s tests -q
```

## 11. Smoke test (step 7, live)

Run after all profiles are configured and the gateway is reachable:

1. **Gateway IDLE** → `default` routes to `code-supervisor` → `qwen-worker`.
2. **Gateway BUSY or Ollama stopped** → `code-supervisor` routes to `cloud-worker`.
3. **Forced 423 mid-task** → re-delegates to `cloud-worker` with the partial report.

> Step 7 results are archived in [archive/plan-history.md](archive/plan-history.md) (historical, not instructions).

## 12. Known limitations

- **`ask` write block:** Hermes v1.0.4 has no per-tool deny. `approvals.deny` only matches shell command globs. The `file` toolset gives read and write together and cannot be split. `ask` therefore relies on its SOUL.md "do not edit files" rule.
- **423 behaviour (confirmed with a stub endpoint returning the gateway's 423 body):** `qwen-worker` fails after one request (no retry), Hermes returns `status: failed` with `HTTP 423: ... LOCAL_MODEL_BUSY` to the supervisor, and the supervisor re-delegates to `cloud-worker`. Hermes labels it `failure_reason: format_error`. A real mid-stream gateway 423 was not exercised.
- **MCP inheritance:** `default` must declare the MCP server with `inherit_mcp_toolsets true` for the supervisor to get the tool when delegated. `default` also holds `caveman-native`; in the step 7 fix run it was not passed to the supervisor or the workers, but this was observed, not configured. `default` is told by SOUL.md not to call `local_model_status` (a soft rule).
- **MCP round trip:** MCP tools are deferred, which costs one extra `tool_describe` round trip.

## 13. Restore from backup

Old profiles were copied to `C:/Users/<user>/hermes-profile-backup-20261223/` (outside the repo; may hold credentials).

To restore a profile, copy its subfolder back to its home:

- `default` → `<hermes-home>/` (on this machine `%LOCALAPPDATA%/hermes`)
- others → `<hermes-home>/profiles/<name>/`

Stop that profile's gateway first.

Config backups `config.yaml.bak-step5d` sit next to the edited files for `default` and `code-supervisor`.

### Undo without deleting

```bash
hermes -p code-supervisor plugins disable advanced-delegation
hermes profile delete NAME   # never delete default
```

## 14. Trust key and 423 (busy) behaviour

Referenced from [ollama-gateway/mcp/README.md](../../ollama-gateway/mcp/README.md#using-with-hermes).

- **Trust key:** the `ollama-gateway-status` server has no `trust` key in this setup, so Hermes treats it as fully trusted. Do not add `alwaysAllow` or a trust key to Hermes registrations. The gateway API key, if set, goes in `--env OLLAMA_GW_API_KEY=<key>` (see §7).
- **423 (busy):** when the local model is busy, the gateway returns HTTP 423 with `LOCAL_MODEL_BUSY`. `qwen-worker` makes one request and fails (no retry, per §8). Hermes returns `status: failed` to the supervisor, which re-delegates the same brief plus the partial report to `cloud-worker`.
- The 423 path is confirmed with a stub only; a real mid-stream gateway 423 has not been exercised (see §12).
