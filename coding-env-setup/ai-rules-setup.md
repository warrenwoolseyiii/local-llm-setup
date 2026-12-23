# Project rules: Zoo Code, Hermes and GitHub Copilot Chat

This checkout is already configured. Open its root as the workspace. These are instructions, not access controls, model bindings, credentials, or permission to write.

| Client | Files loaded | Check in a fresh session |
|---|---|---|
| Zoo Code | `.roo/rules/10-engineering.md` for all modes; `.roo/rules-orchestrator/` for the Orchestrator; `.roomodes` defines the code-supervisor and two worker modes | Reload the window, confirm the three modes appear, and check the child task's mode and provider. See [model assignment](zoo-code-model-assignment.md). |
| Hermes | `.hermes.md` from the project tree; the profile's `SOUL.md` remains separate | Start Hermes in this repository. Ask when to use raw Git output. Project rules do not change delegation depth or enable a terminal. See [roles and routing](hermes-setup/README.md). |
| GitHub Copilot Chat (VS Code) | `.github/copilot-instructions.md` | Open **Chat: Open Customizations → Instructions** or check the response's references where available. See [Copilot setup](copilot-chat-setup.md). |

For Hermes model selection, first look up the profile in the [model manifest](hermes-setup/model-manifest.json), then follow the [models and providers](hermes-setup/developer-setup.md#5-models-and-providers) section. This is separate from project-rule installation.

## Using with Hermes

The MCP server registers only into the `code-supervisor` profile; see [roles and routing](hermes-setup/README.md) and [setup commands](hermes-setup/developer-setup.md).

```bash
hermes -p code-supervisor mcp add ollama-gateway-status --env OLLAMA_GW_STATUS_URL=http://<gateway-ip>:11434/gateway/status OLLAMA_GW_STATUS_TIMEOUT_S=2 -- <repo>/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe
hermes -p code-supervisor config set delegation.inherit_mcp_toolsets false
```

`<gateway-ip>` and `<repo>` are placeholders.

## Apply to another repository

Requires Python 3.8+ on PATH. Pass the **existing target project root**, not your home. The installer previews by default. `--apply` copies only these five project files. It does not install extensions, edit user settings, change model bindings, or enable approvals. Run either form from this toolkit's root:

```powershell
.\coding-env-setup\setup-coding-env.ps1 --project 'C:\work\firmware'
.\coding-env-setup\setup-coding-env.ps1 --project 'C:\work\firmware' --apply
```

```bash
bash coding-env-setup/setup-coding-env.sh --project ../firmware
bash coding-env-setup/setup-coding-env.sh --project ../firmware --apply
```

`setup-ai-rules` is an alternative entry point for the same operation. If PowerShell execution is restricted, follow your organization's policy or invoke `python coding-env-setup/project_rules.py` with the same arguments. No execution-policy change is required.

- **Conflicts:** a differing destination, a linked project/ancestor, or a fallback policy that would be shadowed (for example `AGENTS.md` or `.roorules`) stops the install. Use the actual, non-linked project path; manually merge relevant policy. An ordinary write failure rolls back new files from that invocation; avoid concurrent edits during installation. Review and merge your own instructions or modes in version control; there is no force-overwrite option. For Zoo, merge only missing `customModes` by slug. Do not copy a global settings export or another team's model endpoint.
- **Rollback:** run `python coding-env-setup/project_rules.py --project <target> --remove`. Its `.local-llm-rules.json` receipt identifies files it created; modified or pre-existing files are kept. Empty directories are harmless. For a manually merged or committed setup, revert the corresponding change in version control. The original toolkit files are not an installation to clean up.
- **Migrating an old project:** review its old generated editor rules and symlinks, including dangling links, before removing them. This installer never cleans other clients' directories, personal rules or global profiles.

## Tool policy

Use narrow file searches and deterministic checks first, then an explicitly selected local model for small tasks. Use [RTK](rtk-setup.md) for noisy shell output, not exact diffs or structured data. [CodeGraph](codegraph-setup.md) is optional for large call graphs. [Concise handoffs](caveman-setup.md) do not require a plugin. Do not hide uncertainty or approval requests to save tokens.
