# Local models for the engineering team

Host a model once on a Windows machine and use it from authorized developer devices over Tailscale. The supported clients are **Zoo Code, Hermes, and GitHub Copilot Chat in VS Code**. Hosting and client configuration are separate: only the host needs Ollama, model storage and GPU capacity.

## 1. Set up the model host

Follow the [Windows Ollama + Tailscale guide](llm-server-setup/windows-ollama-setup.md) and its [PowerShell setup script](llm-server-setup/setup-windows-ollama.ps1). Install Ollama and Tailscale on the host, sign in to the team tailnet, and load an approved **local** model. Keep Ollama on loopback; have a tailnet administrator restrict access before enabling **Tailscale Serve**. No public listener or Funnel is needed.

1. Verify `/api/tags` and a short inference on the host.
2. Verify both from a **second authorized device**. A host-side response does not test the tailnet policy or the client route.
3. Use the verified host, port and model ID in the client. A native Ollama URL has no `/v1`; an OpenAI-compatible base URL ends in `/v1`. `localhost` on a developer laptop is the laptop, not the shared host.

[Optional headless / large-context setup](llm-server-setup/windows-ollama-headless-256k.md) · [Ubuntu host alternative](llm-server-setup/llm-server-setup-README.md) · [Working with models](ollama-usage/README.md)

## 2. Choose a client

| Client | Start here | Use it for |
|---|---|---|
| Zoo Code | [Mode and provider setup](coding-env-setup/zoo-code-model-assignment.md) | Orchestrator → read-only supervisor → scoped Qwen worker; direct Ask and Debug still work. |
| Hermes | [Specialists and developer setup](coding-env-setup/hermes-setup/README.md) | Six engineering roles, direct local tasks, or a separately tested read-only nested route. Project instructions do not activate production routing. |
| GitHub Copilot Chat | [Workspace instructions and model selection](coding-env-setup/copilot-chat-setup.md) | IDE chat with repository rules; select an approved local endpoint explicitly where supported. |

**Set up a Hermes worker:** after creating the named profile, run `python coding-env-setup/hermes-setup/configure_worker.py`. Choose an installed model on your local or private Ollama host and enable the Desktop monitor when prompted. [Profile setup](coding-env-setup/hermes-setup/developer-setup.md) · [Watch from the client or host](coding-env-setup/hermes-setup/worker-monitor.md).

## 3. Reuse the rules

This checkout already has the rules. For another project, preview `python coding-env-setup/project_rules.py --project <target-directory>`, then add `--apply` after reviewing the paths. [Windows/Bash entry points, conflict handling and rollback](coding-env-setup/ai-rules-setup.md). No extensions, plug-ins or global settings are installed by the rules script.

Use deterministic checks first, local inference for bounded tasks, and hosted review when it changes the outcome. [RTK](coding-env-setup/rtk-setup.md) and [CodeGraph](coding-env-setup/codegraph-setup.md) are optional; never compress away failures or approvals.
