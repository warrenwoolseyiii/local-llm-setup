# LLM Server Setup Script

Automated setup script for converting any computer into a headless LLM inference server running Ubuntu Server 24.04 LTS.

For an existing Windows development machine, see the
[Windows Ollama sharing guide](windows-ollama-setup.md) instead.

## Prerequisites

- Fresh install of **Ubuntu Server 24.04 LTS**
- NVIDIA GPU
- Internet connection
- SSH access (or physical keyboard/monitor)

## Quick Start

```bash
# 1. Copy the scripts to your server
scp -r llm-server-setup/ user@server:~/

# 2. SSH into the server
ssh user@server

# 3. Edit the config file
nano ~/llm-server-setup/llm-server.conf

# 4. Run the full setup
sudo ~/llm-server-setup/llm-server-setup.sh --all
```

> **Note:** The NVIDIA driver phase will prompt for a reboot. After rebooting, re-run
> `sudo ./llm-server-setup.sh --all` — it will skip completed phases automatically.

## Files

| File | Description |
|------|-------------|
| `llm-server-setup.sh` | Main setup script (run with `sudo` on the server) |
| `llm-server.conf` | Configuration file — edit before running |
| `llm-server-setup-README.md` | This file |

## Configuration

Edit `llm-server.conf` before running. Key settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `HOSTNAME` | `llm-server` | Machine hostname (used by Tailscale MagicDNS) |
| `OLLAMA_HOST` | `0.0.0.0` | Interface Ollama listens on |
| `INSTALL_OPEN_WEBUI` | `yes` | Deploy Open WebUI (ChatGPT-like web interface) |
| `INSTALL_TAILSCALE` | `yes` | Install Tailscale VPN for remote access |
| `NVIDIA_DRIVER` | `auto` | `auto` or a specific version like `560` |
| `SSH_KEY_ONLY` | `no` | Disable password SSH (set up keys first!) |

## Usage

### Run everything
```bash
sudo ./llm-server-setup.sh --all
```

### Run specific phases
```bash
# Just system setup and NVIDIA drivers
sudo ./llm-server-setup.sh --phase system --phase nvidia

# Just Ollama (after drivers are installed and rebooted)
sudo ./llm-server-setup.sh --phase ollama

# Just security hardening
sudo ./llm-server-setup.sh --phase security
```

### Check progress
```bash
sudo ./llm-server-setup.sh --status
```

### Reset progress (re-run everything)
```bash
sudo ./llm-server-setup.sh --reset
sudo ./llm-server-setup.sh --all
```

### Use a custom config file
```bash
sudo ./llm-server-setup.sh --all --config /path/to/my-config.conf
```

## Phases

The script runs in 7 phases, executed in order:

| # | Phase | What It Does |
|---|-------|--------------|
| 1 | `system` | Updates OS, installs packages, sets hostname, configures lid close, disables bloat services |
| 2 | `nvidia` | Installs NVIDIA GPU drivers (prompts for reboot) |
| 3 | `ollama` | Installs Ollama and configures network listening |
| 4 | `docker` | Installs Docker Engine |
| 5 | `webui` | Deploys Open WebUI container |
| 6 | `tailscale` | Installs and authenticates Tailscale VPN |
| 7 | `security` | Configures UFW firewall, fail2ban, SSH hardening |

Each phase is **idempotent** — it checks if it has already been completed and skips if so. Progress is tracked in `/var/tmp/llm-server-setup-progress`.

## Gateway migration (recommended)

The script still sets `OLLAMA_HOST=0.0.0.0` by default. To put the
[Ollama Gateway](../ollama-gateway/README.md) in front of Ollama (IP allowlist,
fail-fast 423 when busy), do this manually on the server:

1. Set `OLLAMA_HOST="127.0.0.1"` in `llm-server.conf` **before** re-running the
   `ollama` phase (otherwise it rewrites the override back to `0.0.0.0`), or edit
   `/etc/systemd/system/ollama.service.d/override.conf` directly:
   ```ini
   [Service]
   Environment="OLLAMA_HOST=127.0.0.1:11434"
   Environment="OLLAMA_NUM_PARALLEL=1"
   Environment="OLLAMA_MAX_LOADED_MODELS=1"
   ```
   then `sudo systemctl daemon-reload && sudo systemctl restart ollama`.
2. Check `ss -tlnp | grep 11434` shows only `127.0.0.1:11434`.
3. Install and start the gateway: [Linux service guide](../ollama-gateway/service/install-linux.md).
   The existing UFW rule `allow in on tailscale0` already covers port 11434.
4. Open WebUI (`--network=host`) keeps working against `127.0.0.1:11434`, but
   it then bypasses the gateway (not tracked as BUSY).

The installer script itself is not changed by this migration.

## After Setup

### Verify everything works
```bash
# GPU status
nvidia-smi

# Ollama status
ollama list

# Test API
curl http://localhost:11434/api/tags

# Tailscale status
tailscale status

# Open WebUI
# Visit http://localhost:3000 in a browser
```

## Logs & Troubleshooting

| Item | Location |
|------|----------|
| Setup log | `/var/log/llm-server-setup.log` |
| Progress tracker | `/var/tmp/llm-server-setup-progress` |
| Ollama logs | `journalctl -u ollama` |
| Open WebUI logs | `docker logs open-webui` |
| Tailscale logs | `journalctl -u tailscaled` |

### Common Issues

**NVIDIA driver fails to install:**
- Ensure Secure Boot is disabled in BIOS
- Try a specific driver version: `NVIDIA_DRIVER="560"` in config

**Ollama can't access GPU after reboot:**
- Check `nvidia-smi` works first
- Restart Ollama: `sudo systemctl restart ollama`

**Can't connect remotely:**
- Verify Tailscale is connected: `tailscale status`
- Check UFW isn't blocking: `sudo ufw status`
- Verify Ollama is listening: `ss -tlnp | grep 11434`

**Open WebUI can't reach Ollama:**
- The container uses `--network=host` so Ollama should be reachable at `127.0.0.1:11434`
- Verify the `OLLAMA_BASE_URL` env var is set: `docker inspect open-webui | grep OLLAMA`
- Check Ollama is running: `curl http://localhost:11434/api/tags`

## Windows Headless Setup Notes

For Windows machines, see [Windows Ollama sharing guide](windows-ollama-setup.md) and the dedicated [headless 256K guide](windows-ollama-headless-256k.md). Key considerations:

- **Boot/admin procedure**: HKCU Run registry entry or Startup folder for `OllamaHeadlessServer.exe` running as Ollama user before login
- **Environment variables**: `setx OLLAMA_CONTEXT_LENGTH "262144"`, `FLASH_ATTENTION=1`, `KV_CACHE_TYPE=q8_0`, optional `KEEP_ALIVE 30m`
- **Model tuning**: Per-model context limits in Modelfile aliases (e.g., `qwen3.5-256k`)
- **VRAM/RAM**: qwen3.5:latest ~11GB VRAM on 16GB VRAM/32GB RAM (illustrative)
- **Desktop slider**: Version-dependent GPU memory allocation slider
- **Client overrides**: `num_ctx` parameter in client requests
- **Startup conflict**: Check HKCU Run and Startup folder; disable only identified GUI entries reversibly
- **Rollback**: Rename registry key or remove startup entry to disable
