# Hermes engineering profiles

Hermes mirrors the working Zoo Code design: an orchestrator routes implementation work to a code-supervisor, which checks the local model and delegates to a local or cloud worker. The shared design lives in [Zoo Code modes](../zoo-modes-export/README.md), [model assignment](../zoo-code-model-assignment.md) and the [Ollama gateway MCP](../../ollama-gateway/mcp/README.md). See [developer setup](developer-setup.md) for setup commands.

## Profiles

| profile | role | model (provider) | toolsets | notes |
|---|---|---|---|---|
| `default` | orchestrator | `claude-opus-5.5` (copilot) | — | Routes work to specialists; MCP `ollama-gateway-status` registered only to pass it down (must not call it); `delegation.inherit_mcp_toolsets true` |
| `architect` | planning & design | `claude-opus-5.5` (copilot) | file | Returns a design brief; does not implement |
| `ask` | explanations | `claude-haiku-5.5` (copilot) | file | Read-heavy; no file edits (soft rule, see limitations) |
| `debug` | diagnosis | `claude-sonnet-5.5` (copilot) | file, terminal | Read-only commands; identifies root causes |
| `code-supervisor` | delegation | `claude-sonnet-5.5` (copilot) | file, terminal, delegation | MCP tool `local_model_status`; `delegation.inherit_mcp_toolsets false` |
| `qwen-worker` | local implementation | `qwen3.8-27B:163k` (custom) | file, terminal | Endpoint `http://<gateway-ip>:11434/v1`; `api_max_retries 1`, `auto_recovery_cycles 0` |
| `cloud-worker` | cloud fallback | `claude-haiku-5.5` (copilot) | file, terminal | Same retry settings; fallback only |

## Routing flow

The orchestrator (`default`) routes implementation work to `code-supervisor`, and design, explanation or diagnosis to `architect`, `ask` or `debug`. It honours a profile the user names explicitly.

Before each change, `code-supervisor` calls `local_model_status`. If `available: true`, the change goes to `qwen-worker`. If the state is BUSY, UNKNOWN, or the tool call itself fails, it goes to `cloud-worker`.

If `qwen-worker` fails with `LOCAL_MODEL_*` or HTTP 423, the supervisor re-sends the same brief plus the partial report to `cloud-worker`.

The supervisor is delegate-only by instruction. Its toolsets are a superset of the workers' (`file`, `terminal`), plus `delegation`, which the workers do not have.

```mermaid
graph TD
    D[default orchestrator<br/>MCP passed down, not called] -->|implementation, MCP inherited| S[code-supervisor]
    D --> A[architect]
    D --> Q[ask]
    D --> G[debug]
    S -->|local_model_status| M[ollama-gateway-status MCP]
    S -->|available| W[qwen-worker]
    S -->|BUSY / UNKNOWN / tool error| C[cloud-worker]
    W -->|LOCAL_MODEL_* / 423| C
```

## Known limitations

- **`ask` write block:** Hermes v1.0.4 has no per-tool deny. `approvals.deny` only matches shell command globs. The `file` toolset gives read and write together. `ask` therefore relies on the "do not edit files" rule in its SOUL.md. This is a decision the user accepted.
- **423 `LOCAL_MODEL_*` behaviour:** confirmed with a stub that returns the gateway's 423 body. `qwen-worker` makes one request, Hermes reports `HTTP 423 ... LOCAL_MODEL_BUSY` to the supervisor, and the supervisor re-delegates to `cloud-worker`. A real mid-stream gateway 423 was not exercised.
- **MCP inheritance:** the supervisor gets `local_model_status` from `default`, so `default` must declare the server with `inherit_mcp_toolsets true`. The supervisor sets it `false`, so the workers never get the tool. `default`'s ban on calling it is a SOUL.md rule only.
- **MCP round trip:** MCP tools are deferred, so there is one extra `tool_describe` round trip.
- **Hermes pin:** v1.0.X (any 1.0.x patch release) (the revision is in [`verify_hermes_version.py`](verify_hermes_version.py)).

## Files

| file | purpose |
|---|---|
| [`roles.json`](roles.json) | Role prompts (SOUL.md content) and toolset assignments for each profile |
| [`model-manifest.json`](model-manifest.json) | Profile-to-model bindings and per-profile settings; read by `profile_models.py` |
| [`intake-routes.json`](intake-routes.json) | Named routes the orchestrator offers at intake |
| [`intake-rule.md`](intake-rule.md) | Routing rule: implementation to supervisor; specialists for design, ask, debug |
| [`profile_models.py`](profile_models.py) | Prints or checks the manifest bindings against live Hermes config |
| [`verify_hermes_version.py`](verify_hermes_version.py) | Verifies the installed Hermes version and source revision |
| [`developer-setup.md`](developer-setup.md) | Step-by-step setup and verification commands |
