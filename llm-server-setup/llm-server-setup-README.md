# Ollama server setup on Ubuntu

Use this installer on a **fresh Ubuntu Server 24.04 LTS machine with an NVIDIA GPU**. It sets up a headless inference server; clients connect to Ollama's API. For a Windows host, start with the [Windows Ollama setup guide](windows-ollama-setup.md) instead.

## Quick start

You need internet access, sudo, and either SSH or a local console. Review the [configuration](llm-server.conf) first: full setup upgrades packages, may change the hostname and disable services, and can enable a firewall. Use a trusted network during setup; the default Ollama listener accepts connections before the security phase runs.

```bash
# On your workstation, from the repository root:
scp -r llm-server-setup/ user@server:~/
ssh user@server

# On the Ubuntu server:
cd ~/llm-server-setup
nano llm-server.conf
bash llm-server-setup.sh --help
sudo bash llm-server-setup.sh --all
```

If a new NVIDIA driver is installed, reboot when prompted. After signing in again, change back to `~/llm-server-setup` and repeat `sudo bash llm-server-setup.sh --all`. Completed phases are skipped.

## Phases and settings

| Order | `--phase` | What it does |
|---|---|---|
| 1 | `system` | Upgrades the OS, installs tools, and applies hostname, service and lid-close settings. |
| 2 | `nvidia` | Installs an NVIDIA driver if needed; optionally installs CUDA with a new driver. |
| 3 | `ollama` | Requires a working `nvidia-smi`. Installs Ollama if missing and configures its systemd listener. Does not pull a model. |
| 4 | `tailscale` | Optionally installs Tailscale and prompts to authenticate if needed. |
| 5 | `security` | Optionally configures UFW, fail2ban and SSH key-only authentication. |

Edit the supplied `llm-server.conf`, or pass `--config /path/to/your.conf`. The script **sources this file as root**: use a trusted file only.

| Setting | Default | Meaning |
|---|---|---|
| `HOSTNAME` | `llm-server` | Machine hostname. |
| `OLLAMA_HOST` / `OLLAMA_PORT` | `0.0.0.0` / `11434` | Bind address and TCP port. Use `127.0.0.1` for local-only access. |
| `INSTALL_TAILSCALE` | `yes` | Install/connect Tailscale for private remote access. |
| `CONFIGURE_UFW` / `INSTALL_FAIL2BAN` | `yes` / `yes` | Apply firewall defaults and SSH brute-force protection. |
| `SSH_KEY_ONLY` | `no` | Disable password SSH only after verifying key-based login. |
| `NVIDIA_DRIVER` / `INSTALL_CUDA_TOOLKIT` | `auto` / `no` | Let Ubuntu pick a driver; CUDA toolkit is optional. |

```bash
# Pick phases explicitly (in the order you want them run).
sudo bash llm-server-setup.sh --phase system --phase nvidia
sudo bash llm-server-setup.sh --phase ollama

# Read recorded progress without running setup.
bash llm-server-setup.sh --status
```

Progress is recorded by phase name in `/var/tmp/llm-server-setup-progress`; unrecognized entries are ignored. `sudo bash llm-server-setup.sh --reset` clears **only that tracker**. It does not undo configuration or uninstall software. You can then use `--phase` to rerun only what you intend to change.

## Network access

Ollama's local API has no built-in authentication. The UFW phase allows SSH and, when Tailscale is installed, adds an allow rule for **only the configured Ollama TCP port on `tailscale0`**. Without Tailscale it adds no incoming API rule. If LAN access is intentional, add a separate UFW rule scoped to the trusted client's address. Do not publish this port on the internet.

Existing firewall rules are not removed. Review `sudo ufw status verbose`, especially after upgrading an existing server. Also limit access to the intended peers with Tailscale grants or ACLs; a peer that can reach the API can manage models as well as run inference.

## Verify and troubleshoot

```bash
nvidia-smi                                # NVIDIA driver and GPU visible
systemctl is-active ollama                # Expected: active
curl -fsS http://127.0.0.1:11434/api/tags # JSON; an empty models list is OK
ss -ltn | grep ':11434'                   # Verify listener address/port
tailscale status                          # If using Tailscale
tailscale ip -4                           # Address for authorized tailnet clients
sudo ufw status verbose                   # Inspect actual firewall rules
```

On an authorized tailnet device, repeat the `/api/tags` request with the server's Tailscale IP instead of `127.0.0.1`. Adjust the examples for a non-default port. If the local check works but the remote check fails, check the bind address, both devices' Tailscale connections, tailnet policy and host firewall before changing settings.

For driver installation failures, inspect Ubuntu's driver/Secure Boot diagnostics before changing firmware settings. If Ollama cannot see the GPU, verify `nvidia-smi` after reboot and inspect `journalctl -u ollama`. The setup log is `/var/log/llm-server-setup.log`; Tailscale logs are in `journalctl -u tailscaled`.

Next: [check installed models and test inference](../ollama-usage/README.md).
