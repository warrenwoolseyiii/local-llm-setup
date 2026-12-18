# Zoo Code Model Assignment Guide

Model-profile assignments per Zoo Code mode, balancing quality, context limits and token cost. The live session is the source of truth; the settings export may lag it.

## Exported Settings

The current Zoo Code export is [`zoo-code-settings.json`](zoo-code-settings.json). Import via Zoo Code settings → "Import Settings". The `ollamaBaseUrl` of the Local profile is blank in the repo copy; after importing, set it to the gateway address (`http://<gateway-tailscale-ip>:11434`, never the raw Ollama address).

The old pre-rename `roo-code-settings.json` export no longer exists in this repo; use only `zoo-code-settings.json`.

## Current Profiles (from `zoo-code-settings.json`)

| Profile | Provider | Model | Id |
|---------|----------|-------|----|
| Thinking | `vscode-lm` | `copilot/claude-opus-5.5` | `6cz1650scft` |
| Coding | `vscode-lm` | `copilot/claude-sonnet-5.5` | `17gyzvwebd5` |
| Simple | `vscode-lm` | `copilot/claude-haiku-5.5` (cloud, reasoning effort medium) | `ltx4ng1ttbb` |
| Local | `ollama` | `qwen3.8-27B:163k` (via the gateway; `consecutiveMistakeLimit` 1, `toolRepetitionSoftLimit` 0) | `qhmual8uqq` |

## Current Mode Assignments

| Mode | Profile | Rationale |
|------|---------|-----------|
| **🏗️ Architect** | Thinking | Planning and design. |
| **🪃 Orchestrator** | Thinking | Task decomposition and delegation. |
| **💻 Code** | Coding | Unchanged built-in mode; fallback if the supervisor route is removed. |
| **🪲 Debug** | Coding | Precise reasoning and tool use. |
| **❓ Ask** | Simple | Read-heavy explanation work (cloud Haiku). |
| **🧭 Code Supervisor** | Coding | Plans, delegates and verifies; delegate-only by instruction, but holds the same permissions as the workers. |
| **🛠️ Qwen Worker** | Local | Implements one scoped change per task in a fresh context, on the local model through the gateway. |
| **☁️ Cloud Worker** | Simple | Fallback worker when the local model is busy or unreachable. **Never bind to Local**: a local fallback would hit the same busy GPU. |

Bindings live in Zoo Code UI state (`modeApiConfigs` in [`zoo-code-settings.json`](zoo-code-settings.json)), not in `.roomodes`. In the export, `code-supervisor` maps to the Coding profile (`17gyzvwebd5`), `qwen-worker` to Local (`qhmual8uqq`) and `cloud-worker` to Simple (`ltx4ng1ttbb`).

> **Stale entry:** `modeApiConfigs.local` still points at `3y0h30yabla`, a profile id that no longer exists in the export (it dates from before the profile rename). It is harmless, but you can remove it from the Zoo UI. No custom mode named `local` is defined in this repo.

### Auto-retry (manual step)

Turn **off** "auto-retry failed API requests" for the **Local** profile (the one that talks to the gateway). The export has no key for it (it is a UI/global setting), so set it by hand. Otherwise a failed or rejected (`423`) local request is retried against the busy model instead of surfacing to the supervisor, which then can't fall back to `cloud-worker`. The Local profile already sets `consecutiveMistakeLimit: 1`, which helps but does not replace turning auto-retry off.

## Supervisor / Worker Workflow

Goal: keep long implementation jobs inside the local model's context window.

```mermaid
graph TD
    O[Orchestrator] -->|implementation task| S[Code Supervisor]
    S -->|local_model_status| G[Gateway status]
    S -->|IDLE: one testable change per brief| W[Qwen Worker]
    S -->|BUSY / UNKNOWN / 423 fallback| C[Cloud Worker]
    W -->|files, test results, blockers| S
    C -->|files, test results, blockers| S
    S -->|final integration check| O
```

- **Orchestrator** routes normal implementation work to `code-supervisor` via a routing rule in the global Orchestrator's custom instructions (so it applies in every project). Explicit mode choices, Architect, Ask, Debug and built-in Code are not affected.
- **Code Supervisor** keeps the plan and a short decision log. It delegates sequentially, one independently testable change per brief (dependencies, paths, scope, acceptance checks), then runs a final integration check.
- **Qwen Worker** implements and tests one change, does not delegate, bounds searches and logs, and returns a short summary. It checkpoints early if scope or context grows.
- **Cloud Worker** has the same contract as Qwen Worker but runs on the Simple (cloud Haiku) profile.

### Routing

Before each delegation the supervisor calls the `local_model_status` MCP tool: IDLE (or COLD, which the gateway reports as available by default) → `qwen-worker`; BUSY or UNKNOWN (gateway/Ollama down) → `cloud-worker`. If a `qwen-worker` call is rejected with `423` / `LOCAL_MODEL_*`, the supervisor re-delegates the same brief to `cloud-worker`. Gateway behaviour: [`ollama-gateway/README.md`](../ollama-gateway/README.md) (original design notes: [`PLAN.md`](../ollama-gateway/PLAN.md), partly stale).

### MCP tool registration (manual)

Register `ollama-gateway-status` in the global Zoo `mcp_settings.json` (recommended) or project `.roo/mcp.json`. Use [`ollama-gateway/mcp/mcp.example.json`](../ollama-gateway/mcp/mcp.example.json), replace `<you>` and set `OLLAMA_GW_STATUS_URL` to `http://<tailscale-ip>:11434/gateway/status`. Keep `alwaysAllow: ["local_model_status"]`. The supervisor machine's tailnet IP must be in the gateway `security.allowlist`. Details: [`ollama-gateway/mcp/README.md`](../ollama-gateway/mcp/README.md).

## Mode Definitions and Portability

- Global (recommended): add the three mode entries to Zoo Code's global custom modes, and paste the routing paragraph from [`zoo-modes-export/orchestrator-route/10-route-implementation-to-code-supervisor.md`](zoo-modes-export/orchestrator-route/10-route-implementation-to-code-supervisor.md) into the global Orchestrator's custom instructions. Without the routing paragraph the modes are selectable but Orchestrator keeps delegating implementation to built-in `code`.
- Project-only alternative: `.roomodes` plus the rule file in `<project>/.roo/rules-orchestrator/` (both git-ignored here, so local to each checkout). It applies only in that project. Reload the VS Code window after changes.
- Portable copies, merge steps, smoke test and validation: [`zoo-modes-export/README.md`](zoo-modes-export/README.md).

`.roomodes` and `.roo/` are names the extension still reads, so they keep their legacy spelling.

## Rollback

Remove the "Implementation routing" paragraph from the global Orchestrator's custom instructions (and delete any project rule file `.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md`). Orchestrator then delegates to built-in Code again. The three modes can stay.

## Notes

- Delegation doesn't enlarge the model's context; it gives each task a fresh, focused one. Judge it by peak context per task and rework against a single-thread run.
- Caveman + RTK setup reduces output tokens, amplifying savings on expensive models.
- Verify live routing with the smoke test in the export README; the exported configuration alone doesn't prove it.
