# Local LLM Setup

This repository is a practical toolkit for two related jobs:

1. Building a local LLM server that runs Ollama, Open WebUI, Tailscale access, and basic security hardening.
2. Setting up a local coding environment with token-saving rules, RTK, and Caveman-style output compression.

The goal is simple: keep your AI workflow fast, private where possible, and cheaper to use by reducing unnecessary token usage.

## What's Inside

- [llm-server-setup/](llm-server-setup/) - Ubuntu Server setup and a Windows Ollama sharing guide.
- [ollama-usage/](ollama-usage/) - Model-picking and `ollama` usage guidance after the server is up.
- [ollama-gateway/](ollama-gateway/README.md) - Fail-fast gateway in front of Ollama: IP allowlist, one request at a time, instant 423 when busy, and a status endpoint for local-vs-cloud routing.
- [ollama-gateway/mcp/](ollama-gateway/mcp/README.md) - MCP plugin exposing the gateway status as the `local_model_status` tool, so a supervisor agent can pick local or cloud.
- [coding-env-setup/](coding-env-setup/) - Local coding-environment scripts, RTK setup, Caveman setup, shared AI rules, and Zoo Code model/mode setup.

## Where do I start?

| If you are... | Start here | Then |
|---|---|---|
| Setting up a Linux LLM host | [llm-server-setup/llm-server-setup-README.md](llm-server-setup/llm-server-setup-README.md) | [ollama-usage/README.md](ollama-usage/README.md) |
| Setting up a Windows LLM host | [llm-server-setup/windows-ollama-setup.md](llm-server-setup/windows-ollama-setup.md) | [ollama-usage/README.md](ollama-usage/README.md) |
| Operating the gateway | [ollama-gateway/README.md](ollama-gateway/README.md) | [Linux service](ollama-gateway/service/install-linux.md) / [Windows service](ollama-gateway/service/install-windows.md) |
| A Zoo Code user | [coding-env-setup/zoo-code-model-assignment.md](coding-env-setup/zoo-code-model-assignment.md) | [zoo-modes-export/README.md](coding-env-setup/zoo-modes-export/README.md) |
| A Hermes user | [coding-env-setup/hermes-setup/developer-setup.md](coding-env-setup/hermes-setup/developer-setup.md) | [hermes-setup/README.md](coding-env-setup/hermes-setup/README.md) |
| Choosing or testing models | [ollama-usage/README.md](ollama-usage/README.md) | - |
| Contributing or running tests | [Contributing and tests](#contributing-and-tests) | - |

## Ollama Gateway and MCP plugin

A single-GPU Ollama host can only serve one request well. If a second agent has to wait, it stalls silently. The two pieces here turn that into a fast routing decision:

- **[Ollama Gateway](ollama-gateway/README.md)** sits on the Tailscale IP in front of Ollama (which moves to `127.0.0.1`). It enforces an IP allowlist, runs one inference at a time, and rejects any other with an immediate HTTP 423 `LOCAL_MODEL_BUSY` instead of queueing. `/gateway/status` reports `IDLE`, `COLD`, `BUSY` or `UNKNOWN`.
- **[MCP plugin](ollama-gateway/mcp/README.md)** wraps that status in a read-only `local_model_status` tool. The Zoo `code-supervisor` calls it before each delegation: available -> local `qwen-worker`, otherwise -> `cloud-worker`.

Start with the [gateway quick start](ollama-gateway/README.md#quick-start), then the [MCP quick start](ollama-gateway/mcp/README.md#quick-start), then the mode/profile wiring in [zoo-code-model-assignment.md](coding-env-setup/zoo-code-model-assignment.md).

## Using with Hermes

The MCP server is registered in two Hermes profiles, `default` and `code-supervisor`, and never in the workers. `default` passes the tool down to delegated children (`inherit_mcp_toolsets true`); `code-supervisor` stops it (`false`). See [roles and routing](coding-env-setup/hermes-setup/README.md) and [setup commands](coding-env-setup/hermes-setup/developer-setup.md), and the [MCP plugin notes](ollama-gateway/mcp/README.md#using-with-hermes).

```bash
hermes -p default mcp add ollama-gateway-status --env OLLAMA_GW_STATUS_URL=http://<gateway-ip>:11434/gateway/status OLLAMA_GW_STATUS_TIMEOUT_S=2 -- <repo>/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe
hermes -p code-supervisor mcp add ollama-gateway-status --env OLLAMA_GW_STATUS_URL=http://<gateway-ip>:11434/gateway/status OLLAMA_GW_STATUS_TIMEOUT_S=2 -- <repo>/ollama-gateway/mcp/.venv/Scripts/ollama-gateway-mcp.exe
hermes -p default config set delegation.inherit_mcp_toolsets true
hermes -p code-supervisor config set delegation.inherit_mcp_toolsets false
```

`<gateway-ip>` and `<repo>` are placeholders. On Linux or macOS the executable path is `.venv/bin/ollama-gateway-mcp`.

## Main Use Cases

### Local LLM server setup

Use the server scripts if you want a machine that can run Ollama locally, expose it safely over Tailscale, and optionally provide a browser UI through Open WebUI.

For an existing Windows development machine, use the
[Windows Ollama sharing guide](llm-server-setup/windows-ollama-setup.md) instead.
It keeps Ollama available locally while sharing it with selected tailnet devices.

Start here:

- [llm-server-setup/llm-server-setup-README.md](llm-server-setup/llm-server-setup-README.md)
- [llm-server-setup/llm-server-setup.sh](llm-server-setup/llm-server-setup.sh)
- [llm-server-setup/llm-server.conf](llm-server-setup/llm-server.conf)

Typical flow:

1. Copy the `llm-server-setup/` folder to the target Ubuntu Server 24.04 LTS machine.
2. Edit [llm-server-setup/llm-server.conf](llm-server-setup/llm-server.conf).
3. Run `sudo ./llm-server-setup.sh --all`.
4. Reboot when prompted after NVIDIA driver installation, then rerun the script.

### Local coding environment setup

Use the coding environment scripts to make AI-assisted coding more efficient in your projects.

Start here:

- [coding-env-setup/setup-coding-env.sh](coding-env-setup/setup-coding-env.sh)
- [coding-env-setup/setup-ai-rules.sh](coding-env-setup/setup-ai-rules.sh)
- [coding-env-setup/ai-rules-setup.md](coding-env-setup/ai-rules-setup.md)
- [coding-env-setup/rtk-setup.md](coding-env-setup/rtk-setup.md)
- [coding-env-setup/caveman-setup.md](coding-env-setup/caveman-setup.md)
- [coding-env-setup/zoo-code-model-assignment.md](coding-env-setup/zoo-code-model-assignment.md)

What it does:

- checks for and can install CodeGraph, RTK, Continue, and Caveman-related setup
- applies shared AI rules to agent config files in the current project
- encourages shorter command output and shorter assistant responses

Run it from the project you want to configure, not from this repo, because it writes files into the current working directory.

## Token Optimization

This repo is built around lowering token usage in both directions:

- **RTK** compresses shell output before it reaches the model.
- **Caveman** compresses assistant responses into shorter, denser output.
- **AI rules** keep these behaviors consistent across supported agents.

That combination is meant to make local or cloud-assisted coding sessions cheaper and less noisy.

## Ollama Model Usage

After the server is up, use [ollama-usage/README.md](ollama-usage/README.md) for model selection and testing commands.

Common commands:

```bash
ollama list
ollama pull <model-name>
ollama run <model-name>
```

## Suggested Starting Point

If you want the full stack:

1. Set up the server with [llm-server-setup/](llm-server-setup/).
2. Pull and test models using [ollama-usage/](ollama-usage/).
3. Put the [gateway](ollama-gateway/README.md) in front of Ollama and register the [MCP plugin](ollama-gateway/mcp/README.md).
4. Apply token-saving rules and Zoo mode setup with [coding-env-setup/](coding-env-setup/).

If you only want the coding workflow improvements, start with `coding-env-setup/`.

## Contributing and tests

Run these from the repo root unless noted.

- **Root tests (stdlib unittest):**

  ```bash
  python -m unittest discover -s tests -q
  ```

- **Gateway tests** (`ollama-gateway/`). The `dev` extra in [`ollama-gateway/pyproject.toml`](ollama-gateway/pyproject.toml) pulls in pytest, pytest-asyncio, respx and openai:

  ```powershell
  cd ollama-gateway
  python -m pip install -e .[dev]
  pytest
  ```

- **MCP plugin tests** (`ollama-gateway/mcp/`). The MCP package has no `dev` extra; its test dependencies are in the `test` extra of [`ollama-gateway/mcp/pyproject.toml`](ollama-gateway/mcp/pyproject.toml):

  ```powershell
  cd ollama-gateway/mcp
  python -m pip install -e .[test]
  pytest
  ```

- **Zoo mode export check** (read-only; needs bash or WSL, plus `python3`):

  ```bash
  sh coding-env-setup/zoo-modes-export/validate.sh
  ```

- **Git hooks and gateway-IP filter** (one-time per clone; see [Gateway IP Privacy](#gateway-ip-privacy)):
  - [`scripts/setup-git-hooks.sh`](scripts/setup-git-hooks.sh) (POSIX sh) or [`scripts/setup-git-hooks.ps1`](scripts/setup-git-hooks.ps1) (PowerShell) writes `.gateway-ip.local`, configures the `gatewayip` filter and sets `core.hooksPath .githooks`.
  - [`.githooks/`](.githooks/) holds the `pre-commit` hook, which blocks staged additions containing the raw gateway IP and then chains any hook in `.git/hooks/`.
  - [`scripts/git-filters/`](scripts/git-filters/) holds the `gateway-ip-clean` and `gateway-ip-smudge` filters that swap the IP with `<gateway-ip>`.

## Gateway IP Privacy

The private Tailscale gateway IP is never stored in tracked files. The repo holds the placeholder `<gateway-ip>`; the working copy keeps the real IP so Zoo Code imports keep working.

**How it works:** the `gatewayip` clean filter scrubs the IP on `git add`, and the smudge filter restores it on checkout. The pre-commit hook blocks any commit whose staged additions contain the raw IP (or, without `.gateway-ip.local`, any Tailscale `100.64.0.0/10` address).

**One-time setup per clone:**

```bash
sh scripts/setup-git-hooks.sh <your-tailscale-ip>
# or on Windows:
powershell -File scripts/setup-git-hooks.ps1 <your-tailscale-ip>
```

This writes `.gateway-ip.local`, sets `filter.gatewayip.*` and `core.hooksPath .githooks`. It is idempotent.

**Fresh clones:** without `.gateway-ip.local` the filters pass content through, so they see `<gateway-ip>` and you must replace it manually (or run setup and re-checkout the files).

**Refreshing after copying a new Zoo Code export:** just `git add` the file; the filter scrubs it. If the hook blocks, run `git add --renormalize <file>`.

**Caveat:** the IP still exists in earlier commit history (not rewritten).
