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
cd ~/llm-server-setup && sudo ./llm-server-setup.sh --all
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
| `OLLAMA_HOST` | `127.0.0.1` | Interface Ollama listens on. Loopback so the [gateway](../ollama-gateway/README.md) can front it. `0.0.0.0` exposes Ollama directly, bypassing the gateway allowlist and busy handling |
| `OLLAMA_NUM_PARALLEL` | `1` | Written to the Ollama systemd override; required by the gateway |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | Written to the Ollama systemd override; required by the gateway |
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

## Gateway

The `ollama` phase writes `/etc/systemd/system/ollama.service.d/override.conf`
(overwritten each run, no duplicate lines):

```ini
[Service]
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
```

The script does **not** install the [Ollama Gateway](../ollama-gateway/README.md)
(IP allowlist, fail-fast 423 when busy); follow the
[Linux service guide](../ollama-gateway/service/install-linux.md).

- **Firewall:** the script no longer opens the Ollama port. `ufw allow in on tailscale0`
  already covers the gateway on the Tailscale IP. Without Tailscale only the WebUI port is opened.
- Open WebUI (`--network=host`) talks to `127.0.0.1:11434`, so it bypasses the gateway (not tracked as BUSY).
- To re-apply an already-completed `ollama` phase after editing the conf, remove the
  `ollama` line from `/var/tmp/llm-server-setup-progress` and run `--phase ollama`.

### Linux test checklist

1. `sudo ./llm-server-setup.sh --phase ollama` (or `--all`).
2. `systemctl cat ollama` shows the override above.
3. `ss -ltnp | grep 11434` shows `127.0.0.1:11434` only.
4. Install the gateway per [`install-linux.md`](../ollama-gateway/service/install-linux.md).
5. `curl http://<tailscale-ip>:11434/gateway/status` from an allowlisted client.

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
- With the gateway installed, a 403 means your IP is not in its `security.allowlist`; see the [gateway troubleshooting](../ollama-gateway/README.md#troubleshooting)
- Verify Tailscale is connected: `tailscale status`
- Check UFW isn't blocking: `sudo ufw status`
- Verify Ollama is listening: `ss -tlnp | grep 11434`

**Open WebUI can't reach Ollama:**
- The container uses `--network=host` so Ollama should be reachable at `127.0.0.1:11434`
- Verify the `OLLAMA_BASE_URL` env var is set: `docker inspect open-webui | grep OLLAMA`
- Check Ollama is running: `curl http://localhost:11434/api/tags`

## Windows Headless Setup Notes

For Windows machines, see the [Windows Ollama guide](windows-ollama-setup.md), which includes the headless 256K section. Key considerations:

- **Startup**: Ollama for Windows runs in the signed-in user session; any pre-login launcher is external to this repo (see the guide's section 5)
- **Environment variables**: `setx` writes to `HKCU\Environment`, not HKCU Run. Set `OLLAMA_CONTEXT_LENGTH "262144"`, `OLLAMA_FLASH_ATTENTION "1"`, `OLLAMA_KV_CACHE_TYPE "q8_0"`, and optionally `OLLAMA_KEEP_ALIVE "30m"`
- **Model tuning**: Per-model context limits in Modelfile aliases (e.g., `model-256k`)
- **VRAM/RAM**: see the VRAM tiers in [ollama-usage](../ollama-usage/README.md#model-selection-by-vram); check `ollama ps`
- **Remote access**: Ollama stays on `127.0.0.1:11434`; the [gateway](../ollama-gateway/README.md) serves the tailnet
- **Desktop slider**: Version-dependent GPU memory allocation slider
- **Client overrides**: `num_ctx` parameter in client requests
- **Startup conflict**: Check the HKCU Run key and Startup folder; disable only identified Ollama entries reversibly
- **Rollback**: Rename the Run value or remove the startup shortcut to disable
