# Choose Zoo Code's models by mode

The project ships [two custom modes](../.roomodes), [general workspace rules](../.roo/rules/10-engineering.md), and an [Orchestrator-only handoff](../.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md). Zoo reads these `.roo`/`.roomodes` names; the repository does not distribute global settings, credentials or automatic approvals.

## Bind the profiles on your machine

1. Open this workspace in [Zoo Code](https://marketplace.visualstudio.com/items?itemName=ZooCodeOrganization.zoo-code), reload the window, and verify **Code Supervisor** and **Qwen Worker** appear in the mode picker.
2. Create or select your profiles under Zoo's API/provider settings. For Planning and Review use VS Code LM/Copilot models your account actually lists. For **Local**, choose **Ollama**, enter `http://127.0.0.1:11434` on the host or `http://<host-tailnet-ip>:11434` on an authorized developer machine. Use the exact ID returned by `/api/tags`. Do not add `/v1` for the native Ollama provider. [Set up the host and test from your device first](../llm-server-setup/windows-ollama-setup.md).
3. Switch into each mode and select its corresponding API profile. Re-open the mode to verify the binding. Private endpoints and model availability belong in local client settings, not this repo.

| Modes | Suggested profile | Reference model, if available |
|---|---|---|
| Architect, Orchestrator | Planning | `gpt-6.2-astra` |
| Code Supervisor, Debug, built-in Code | Review | `claude-sonnet-5.5` |
| Qwen Worker | Local coding worker | `hf.co/unsloth/Qwen3.8-27B-GGUF:UD-IQ4_XS` (same recommended model as Hermes; select and verify it separately in Zoo) |
| Ask for bounded questions | Local | `qwen3.5:latest` or another approved lightweight model |

**Implementation:** Orchestrator → `code-supervisor` → `qwen-worker`. The supervisor is read-only in Zoo; it delegates one independently testable change, waits, reviews evidence, and delegates a fresh final integration check. The local worker has read/edit/command groups, not permission to change scope. Architecture, explanation, debugging and explicit mode requests bypass this route. Explicitly select a local chat for a small job instead of incurring two cloud handoffs.

**Smoke test:** give Orchestrator a text-only implementation-planning exercise, requesting exactly one worker subtask and no edits. Check task headers/provider records for the two hops, the returned result, and the supervisor's review. A mode name alone does not prove which provider answered. [Portable modes and rollback](zoo-modes-export/README.md).
