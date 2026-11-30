# Zoo Code Model Assignment Guide

Model-profile assignments per Zoo Code mode, balancing quality, context limits and token cost. The live session is the source of truth; the settings export may lag it.

## Exported Settings

The current Zoo Code export is [`zoo-code-settings.json`](zoo-code-settings.json). Import via Zoo Code settings → "Import Settings". Review it first: it contains a private Ollama base URL (`ollamaBaseUrl`) that is specific to one network.

[`roo-code-settings.json`](roo-code-settings.json) is a **legacy** export from before the rename and is stale (older models, no supervisor/worker bindings). It is kept for history only.

## Current Profiles (from `zoo-code-settings.json`)

| Profile | Provider | Model |
|---------|----------|-------|
| Thinking | `vscode-lm` | `copilot/gpt-6.2-astra` |
| Coding | `vscode-lm` | `copilot/claude-sonnet-5.5` |
| Simple | `ollama` | `qwen3.5:latest` (local, 262k context) |

## Current Mode Assignments

| Mode | Profile | Rationale |
|------|---------|-----------|
| **🏗️ Architect** | Thinking | Planning and design. |
| **🪃 Orchestrator** | Thinking | Task decomposition and delegation. |
| **💻 Code** | Coding | Unchanged built-in mode; fallback if the supervisor route is removed. |
| **🪲 Debug** | Coding | Precise reasoning and tool use. |
| **❓ Ask** | Simple | Read-heavy explanation work. |
| **🧭 Code Supervisor** | Coding | Plans, delegates and verifies; makes no edits. |
| **🛠️ Qwen Worker** | Simple | Implements one scoped change per task in a fresh context. |
| **📍 Local** | Simple | Small, low-context jobs. |

Bindings live in Zoo Code UI state, not in `.roomodes`.

## Supervisor / Worker Workflow

Goal: keep long implementation jobs inside the local model's context window.

```mermaid
graph TD
    O[Orchestrator] -->|implementation task| S[Code Supervisor]
    S -->|one testable change per brief| W[Qwen Worker]
    W -->|files, test results, blockers| S
    S -->|final integration check| O
```

- **Orchestrator** routes normal implementation work to `code-supervisor` via a project-local rule. Explicit mode choices, Architect, Ask, Debug and built-in Code are not affected.
- **Code Supervisor** keeps the plan and a short decision log. It delegates sequentially, one independently testable change per brief (dependencies, paths, scope, acceptance checks), then runs a final integration check.
- **Qwen Worker** implements and tests one change, does not delegate, bounds searches and logs, and returns a short summary. It checkpoints early if scope or context grows.

## Mode Definitions and Portability

- Project modes: [`.roomodes`](../.roomodes) plus the Orchestrator rule in `.roo/rules-orchestrator/`. Reload the VS Code window after changes.
- Portable copies, merge steps, smoke test and validation: [`zoo-modes-export/README.md`](zoo-modes-export/README.md).
- Global availability: add the two mode entries to Zoo Code's global custom modes. This makes them selectable everywhere but does not enable routing; keep the routing rule project-local.

`.roomodes` and `.roo/` are names the extension still reads, so they keep their legacy spelling.

## Rollback

Delete `.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md`. Orchestrator then delegates to built-in Code again. The two modes can stay.

## Notes

- Delegation doesn't enlarge the model's context; it gives each task a fresh, focused one. Judge it by peak context per task and rework against a single-thread run.
- Caveman + RTK setup reduces output tokens, amplifying savings on expensive models.
- Verify live routing with the smoke test in the export README; the exported configuration alone doesn't prove it.
