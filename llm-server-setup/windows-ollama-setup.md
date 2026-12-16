# Share Ollama from a Windows Development Machine

Use an existing Windows Ollama installation locally and share its API with
selected devices on your Tailscale network (tailnet). This is a manual setup;
it does not install software, change Windows power settings, or run the Ubuntu
server script.

> **Recommended: use the [Ollama Gateway](../ollama-gateway/README.md).** It
> sits on the Tailscale IP, enforces an IP allowlist, and rejects a second
> concurrent request immediately instead of queueing. It requires Ollama on
> `127.0.0.1` only and **no** `tailscale serve --tcp=11434` forwarder. See
> [Gateway migration](#gateway-migration-recommended) below. Steps 2 and 3
> describe the older direct-forwarder setup and are kept for reference only.

## Prerequisites

- Ollama for Windows is installed and running.
- Tailscale is installed and connected on the Windows machine and each client.
- At least one local model is installed on the Windows machine.
- Your tailnet policy permits the intended clients to reach this machine on
  TCP port 11434. Review the policy before enabling sharing: some tailnets
  allow broader access than intended.

## 1. Check the local setup

On the Windows machine, open PowerShell:

```powershell
ollama list
Invoke-RestMethod http://127.0.0.1:11434/api/tags
Get-NetTCPConnection -State Listen -LocalPort 11434 |
    Select-Object LocalAddress, LocalPort, OwningProcess
tailscale status
tailscale ip -4
tailscale serve status
```

Confirm the API responds, note an installed model's exact name and the Tailscale
IPv4 address, and check the existing Serve configuration. If needed, start
Ollama from the Start menu and retry. The examples below use `11434`; if your
Ollama installation uses another port, adjust the local target accordingly.

This guide assumes Ollama listens on `127.0.0.1:11434`, its default. If the
listener is `0.0.0.0` or another non-loopback address, Ollama may already be
reachable outside the tailnet depending on firewall rules. Serve does not
change that exposure. Review your existing `OLLAMA_HOST` and firewall settings
before proceeding; do not overwrite an existing configuration blindly.

## 2. Share the local port over Tailscale (legacy; skip when using the gateway)

Check `tailscale serve status` first. If port 11434 already has a Serve or
Funnel configuration, inspect it and choose a different external port rather
than overwriting another service. For example, replace `--tcp=11434` with
`--tcp=11435` below and use port 11435 in client URLs.

From an Administrator PowerShell:

```powershell
tailscale serve --bg --tcp=11434 tcp://localhost:11434
tailscale serve status
```

Follow any Tailscale setup or authorization prompts. Confirm status shows a TCP
forwarder for port 11434 targeting `localhost:11434`. Serve shares within the
tailnet; do **not** use Tailscale Funnel, which can publish services to the
internet.

`--bg` keeps the Serve configuration across terminal exits and device restarts.
It does not start Ollama: the app must be running and Tailscale connected.
Existing local tools can continue using `http://localhost:11434`.

## 3. Test from another device

Replace `<WINDOWS_TAILSCALE_IP>` with the IPv4 address from step 1. From another
connected tailnet device, check the model list:

```bash
curl http://<WINDOWS_TAILSCALE_IP>:11434/api/tags
```

Then test inference using a model name from `ollama list`:

```bash
curl http://<WINDOWS_TAILSCALE_IP>:11434/api/chat \
  -H "Content-Type: application/json" \
  -d '{"model":"<MODEL_NAME>","messages":[{"role":"user","content":"Say hello."}],"stream":false}'
```

In Windows PowerShell, use `Invoke-RestMethod` instead:

```powershell
$baseUrl = 'http://<WINDOWS_TAILSCALE_IP>:11434'
$body = @{
    model = '<MODEL_NAME>'
    messages = @(@{ role = 'user'; content = 'Say hello.' })
    stream = $false
} | ConvertTo-Json -Depth 5
Invoke-RestMethod "$baseUrl/api/tags"
Invoke-RestMethod "$baseUrl/api/chat" -Method Post -ContentType 'application/json' -Body $body
```

Both requests should succeed, and the chat response should contain an answer.
On the Windows host, verify `Invoke-RestMethod http://127.0.0.1:11434/api/tags`
still works as well. Choose a locally hosted model if inference must remain
local; Ollama can also serve requests to cloud models.

## 4. Configure a development harness

Use the address and exact model name from the checks above:

| Provider type | Base URL | Model |
|---------------|----------|-------|
| Ollama | `http://<WINDOWS_TAILSCALE_IP>:11434` | Installed Ollama model name |
| OpenAI-compatible | `http://<WINDOWS_TAILSCALE_IP>:11434/v1` | Installed Ollama model name |

Use the field format expected by your harness; some append `/v1` themselves.
If an OpenAI-compatible client requires an API key, use `ollama` as a
placeholder. The local Ollama API ignores it: it does **not** secure access.
Ollama implements a subset of the OpenAI API; model capabilities, including
tool calling, also vary. Test your actual harness workflow after basic chat.

For a Continue example, see [Continue setup](../coding-env-setup/continue-setup.md).

## Gateway migration (recommended)

Run these yourself, in order. Details: [gateway README](../ollama-gateway/README.md), [Windows service guide](../ollama-gateway/service/install-windows.md).

1. **Keep Ollama on loopback and limit concurrency** (then quit and restart Ollama):
   ```powershell
   setx OLLAMA_HOST "127.0.0.1:11434"
   setx OLLAMA_NUM_PARALLEL "1"
   setx OLLAMA_MAX_LOADED_MODELS "1"
   ```
2. **Remove the Tailscale TCP forwarder.** It hides client IPs (every
   connection reaches the gateway from `127.0.0.1`, so the allowlist cannot
   work) and occupies port 11434:
   ```powershell
   tailscale serve status
   tailscale serve --tcp=11434 off
   ```
   Do not use `tailscale serve reset` unless you want to remove all Serve config.
3. **Verify** `Get-NetTCPConnection -State Listen -LocalPort 11434` shows only `127.0.0.1`.
4. **Install and start the gateway** (venv, `gateway.yaml` with your peers in
   `security.allowlist`, firewall rule, NSSM or Task Scheduler): follow the
   [Windows service guide](../ollama-gateway/service/install-windows.md).
5. **Test** from another device: `curl http://<WINDOWS_TAILSCALE_IP>:11434/gateway/status`.

Clients keep the same URL (`http://<WINDOWS_TAILSCALE_IP>:11434`). A busy
model now returns HTTP 423 `LOCAL_MODEL_BUSY` immediately. Turn off Zoo's
"auto-retry failed API requests" for the local profile. Local `ollama run`
bypasses the gateway; see the gateway README for the loopback-listener workaround.
The Host-header 403 in the troubleshooting section does not occur through the gateway.

## 5. Headless 256K Context Setup

For dedicated headless operation with 256K context support:

### Environment Variables (HKCU Run)

Open elevated Command Prompt or PowerShell:

```powershell
# Set OLLAMA_CONTEXT_LENGTH for 256K context
setx OLLAMA_CONTEXT_LENGTH "262144"

# Optional: 128K fallback if model doesn't support 256K
# setx OLLAMA_CONTEXT_LENGTH "131072"

# Enable flash attention for faster inference
setx FLASH_ATTENTION "1"

# Use q8_0 KV cache type (better memory efficiency)
setx KV_CACHE_TYPE "q8_0"

# Optional: Keep models alive longer (30m vs 5m default)
# setx OLLAMA_KEEP_ALIVE "30m"

# Or keep forever (-1)
# setx OLLAMA_KEEP_ALIVE "-1"
```

**Verify HKCU Run entries**:

```powershell
reg query HKCU /v OLLAMA_CONTEXT_LENGTH
reg query HKCU /v FLASH_ATTENTION
reg query HKCU /v KV_CACHE_TYPE
```

### Desktop App Slider (Version-Dependent)

Some Windows builds include a desktop slider for GPU memory allocation. Adjust based on:

- **VRAM**: 16GB recommended minimum for 256K contexts
- **RAM**: 32GB+ recommended
- **Model**: qwen3.5:latest ~11GB VRAM usage (illustrative, not guaranteed)

Slider settings vary by Windows build and Ollama version. Consult the Ollama release notes for your specific version.

### Client num_ctx Override

Some clients allow overriding context length in request options:

```json
{
  "model": "qwen3.5:latest",
  "options": {
    "num_ctx": 262144
  },
  "messages": [...]
}
```

### Startup Configuration

#### HKCU Run Registry Entry

```powershell
# Create reversible GUI entry in HKCU Run
New-Item -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
         -Name "OllamaHeadlessServer" -Force | Out-Null

Set-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
                 -Name "OllamaHeadlessServer" `
                 -Value '"C:\Users\<username>\.ollama\bin\OllamaHeadlessServer.exe"'
```

**Reversible**: Delete the registry key or rename it to disable:

```powershell
# Disable by renaming (preserves config)
Rename-Item -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run\OllamaHeadlessServer" `
            -NewName "OllamaHeadlessServer.disabled"
```

#### Startup Folder Entry (Alternative)

```powershell
# Add to startup folder (also reversible)
$startupPath = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup"
$exePath = '"C:\Users\<username>\.ollama\bin\OllamaHeadlessServer.exe"'
New-Item -ItemType Directory -Force $startupPath | Out-Null
Set-Content -Path "$startupPath\OllamaHeadlessServer.lnk" -Value $exePath
```

#### Disable Competing GUI Entry

Check for existing Ollama GUI entries:

```powershell
# List all Ollama startup items
Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
                   -Name "*Ollama*" -ErrorAction SilentlyContinue
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" |
    Where-Object { $_.Name -like "*Ollama*" }
```

**Warning**: Only disable identified GUI entries. Do not remove unrelated tasks.

#### Stop Competing Server

If a competing GUI/server is running:

```powershell
# Find Ollama processes
Get-Process -Name "ollama" -ErrorAction SilentlyContinue

# Stop all Ollama instances (disruption warning)
Stop-Process -Name "ollama" -Force
```

**Warning**: This stops all Ollama services. Models will unload and need re-download if not cached.

#### Running as Ollama User Before Login

The server must run as the actual Ollama user (not SYSTEM/admin) before login:

```powershell
# Path to Ollama executable (adjust for your installation)
$exePath = '"C:\Users\<username>\.ollama\bin\OllamaHeadlessServer.exe"'

# Full command with proper quoting
& $exePath --headless --port 11434
```

**Password Prompt**: The command does not accept password arguments. Use Windows login credentials for the Ollama user account.

#### Least Privilege

- Run as the Ollama user account (not SYSTEM or admin)
- Avoid overwriting unrelated tasks
- Use least privilege principle

### Model Management

#### Query Available Models

```powershell
ollama list
```

#### Warm Up Models

```powershell
# Load model into memory
ollama pull qwen3.5:latest
ollama run qwen3.5:latest "Hello"

# Verify loaded models
ollama ps
```

#### Process Status

```powershell
# Show context and processor info
ollama ps CONTEXT
ollama ps PROCESSOR
ollama ps UNTIL
```

### Modelfile Alias (Safe Dedicated Model)

Create a dedicated Modelfile for 256K context models:

```dockerfile
FROM qwen3.5:latest
PARAM num_ctx 262144
PARAM flash_attn true
PARAM kv_cache_type q8_0
```

Save as `Modelfile.qwen3.5-256k` and use `ollama create qwen3.5-256k -f Modelfile.qwen3.5-256k`.

### Reboot Verification

After reboot, verify:

```powershell
# Check HKCU Run entries
reg query HKCU /v OLLAMA_CONTEXT_LENGTH

# Verify server is running
Get-Process -Name "ollama" -ErrorAction SilentlyContinue

# Test API
Invoke-RestMethod http://127.0.0.1:11434/api/tags
```

### Brief Rollback

If issues occur, disable startup and stop server:

```powershell
# Disable HKCU Run entry
Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
                     -Name "OllamaHeadlessServer" -Force

# Stop Ollama processes
Stop-Process -Name "ollama" -Force

# Remove startup folder entry (if exists)
Remove-Item "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\OllamaHeadlessServer.lnk" -ErrorAction SilentlyContinue
```

## Security and workstation use

- Limit access with [Tailscale grants or ACLs](https://tailscale.com/docs/features/access-control)
  to the devices that need TCP port 11434. Anyone allowed to reach the API can
  submit inference requests and access model-management endpoints. A
  placeholder API key is not authentication.
- HTTP traffic between tailnet devices is protected by Tailscale's encrypted
  connection; this URL is not independently HTTPS. Do not expose the port on a
  public network or set `OLLAMA_ORIGINS=*` as a general workaround.
- Sleep, shutdown, disconnection, or Ollama exiting makes the endpoint
  unavailable. Verify behavior after reboot and sign-in; keep your normal
  workstation power and startup settings unless you choose otherwise.
- Remote inference shares CPU, RAM, GPU, and VRAM with local development.
  `ollama ps` shows loaded models and their CPU/GPU placement. Large models,
  long contexts, and concurrent requests can affect responsiveness.

## Troubleshooting

| Symptom | Check |
|---------|--------------|
| Local API fails | Start Ollama; inspect the listener and local API in step 1. Check Ollama logs under `%LOCALAPPDATA%\Ollama`. |
| Remote timeout or connection refused | Check Tailscale status on both devices, Serve status, intended port, tailnet policy, Windows firewall, and whether incoming Tailscale connections are enabled. Verify the host is awake. |
| HTTP 403 | Check browser-origin restrictions or Ollama's host-header protection. TCP forwarding preserves the client's HTTP Host header, which Ollama may reject even when local requests work. See the diagnostic below. |
| Model not found | Use the exact name reported by `ollama list` on the Windows host; install the model there if needed. |
| Slow or queued requests | Check `ollama ps`, available GPU memory, other workloads, and model size. |

### Headless 256K Context Setup (Troubleshooting)

For dedicated headless operation with 256K context support:

- **Environment variables** (HKCU Run):
  ```powershell
  setx OLLAMA_CONTEXT_LENGTH "262144"
  setx FLASH_ATTENTION "1"
  setx KV_CACHE_TYPE "q8_0"
  setx OLLAMA_KEEP_ALIVE "30m"
  ```

- **Startup**: Use HKCU Run or Startup folder with `OllamaHeadlessServer.exe` running as the Ollama user before login. See [headless guide](windows-ollama-headless-256k.md) for details.

- **Model tuning**: Configure per-model context limits in Modelfile aliases (e.g., `qwen3.5-256k`).

- **VRAM/RAM**: qwen3.5:latest ~11GB VRAM on 16GB VRAM/32GB RAM (illustrative). Adjust desktop slider or client `num_ctx` override as needed.

- **Reboot verification**: Check HKCU Run entries, verify server process, test API endpoint.

- **Rollback**: Disable startup entry and stop Ollama processes if issues occur.

To diagnose a possible Host-header rejection, run these from the remote device,
replacing the IP in both URLs:

```bash
curl -i http://<WINDOWS_TAILSCALE_IP>:11434/api/tags
curl -i -H "Host: localhost:11434" http://<WINDOWS_TAILSCALE_IP>:11434/api/tags
```

In PowerShell, use `curl.exe` for these commands. If the first request returns
403 and the second succeeds, the forwarder reaches Ollama but the original Host
header is rejected. The header override is a diagnostic, not a harness
configuration. A compatible HTTP reverse proxy that rewrites the Host header
to `localhost:11434` may be needed; this guide does not configure one. Do not
disable origin or network protections as a blanket fix.

## Stop sharing

To remove only this TCP forwarder, run on the Windows host:

```powershell
tailscale serve --tcp=11434 off
tailscale serve status
```

Use the external port chosen in step 2. This does not stop Ollama or remove
models. Do not use `tailscale serve reset` unless you intend to remove **all**
Serve configuration on the device.

## References

- [Ollama Windows](https://docs.ollama.com/windows)
- [Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility)
- [Tailscale Serve CLI](https://tailscale.com/docs/reference/tailscale-cli/serve)
- [Windows Headless 256K Guide](windows-ollama-headless-256k.md)
