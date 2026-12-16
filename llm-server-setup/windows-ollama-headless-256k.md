# Windows Headless Ollama 256K Setup Guide

This guide covers setting up a dedicated headless Ollama server on Windows with 256K context support, running as the actual Ollama user before login. It integrates with existing Tailscale sharing and avoids competing GUI/server processes.

## Overview

- **Branch**: `windows-server`
- **Target**: Existing Windows development machine or dedicated Windows server
- **User**: Runs as actual Ollama user (not SYSTEM/admin)
- **Context**: 256K (262144) with optional 128K fallback
- **VRAM**: depends on model, quantization and context; check `ollama ps`

## Prerequisites

- Windows 10/11 or Windows Server
- NVIDIA GPU with sufficient VRAM (recommended: 12GB+)
- Ollama for Windows installed
- Tailscale installed and connected
- Administrator access for initial setup only

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  Windows Boot → Login Screen                                 │
│         ↓                                                    │
│  HKCU Run / Startup folders (reversible GUI entry)           │
│         ↓                                                    │
│  OllamaHeadlessServer.exe runs as Ollama user                │
│         ↓                                                    │
│  Ollama service starts before login                          │
│         ↓                                                    │
│  Ollama on 127.0.0.1:11434; ollama-gateway on Tailscale IP   │
└─────────────────────────────────────────────────────────────┘
```

## 1. Environment Variables

### System-wide (HKCU Run)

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

**Note**: `setx` writes to HKCU Run. Verify with:

```powershell
reg query HKCU /v OLLAMA_CONTEXT_LENGTH
reg query HKCU /v FLASH_ATTENTION
reg query HKCU /v KV_CACHE_TYPE
```

### Desktop App Slider (Version-Dependent)

Some Windows builds include a desktop slider for GPU memory allocation. Adjust based on:

- **VRAM**: 16GB recommended minimum for 256K contexts
- **RAM**: 32GB+ recommended
- **Model**: VRAM use depends on the model, quantization and context; check `ollama ps`

Slider settings vary by Windows build and Ollama version. Consult the Ollama release notes for your specific version.

## 2. Startup Configuration

### HKCU Run Registry Entry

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

### Startup Folder Entry (Alternative)

```powershell
# Add to startup folder (also reversible)
$startupPath = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup"
$exePath = '"C:\Users\<username>\.ollama\bin\OllamaHeadlessServer.exe"'
New-Item -ItemType Directory -Force $startupPath | Out-Null
Set-Content -Path "$startupPath\OllamaHeadlessServer.lnk" -Value $exePath
```

### Disable Competing GUI Entry

Check for existing Ollama GUI entries:

```powershell
# List all Ollama startup items
Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" `
                   -Name "*Ollama*" -ErrorAction SilentlyContinue
Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup" |
    Where-Object { $_.Name -like "*Ollama*" }
```

**Warning**: Only disable identified GUI entries. Do not remove unrelated tasks.

### Stop Competing Server

If a competing GUI/server is running:

```powershell
# Find Ollama processes
Get-Process -Name "ollama" -ErrorAction SilentlyContinue

# Stop all Ollama instances (disruption warning)
Stop-Process -Name "ollama" -Force
```

**Warning**: This stops all Ollama services. Models will unload and need re-download if not cached.

## 3. Running as Ollama User

### Before Login Startup

The server must run as the actual Ollama user (not SYSTEM) before login:

```powershell
# Path to Ollama executable (adjust for your installation)
$exePath = '"C:\Users\<username>\.ollama\bin\OllamaHeadlessServer.exe"'

# Full command with proper quoting
& $exePath --headless --port 11434
```

**Password Prompt**: The command does not accept password arguments. Use Windows login credentials for the Ollama user account.

### Least Privilege

- Run as the Ollama user account (not SYSTEM or admin)
- Avoid overwriting unrelated tasks
- Use least privilege principle

## 4. Model Management

### Query Available Models

```powershell
ollama list
```

### Warm Up Models

```powershell
# Load model into memory
ollama pull <MODEL_NAME>
ollama run <MODEL_NAME> "Hello"

# Verify loaded models
ollama ps
```

### Process Status

```powershell
# Show context and processor info
ollama ps CONTEXT
ollama ps PROCESSOR
ollama ps UNTIL
```

## 5. Verification

### API Health Check

```powershell
Invoke-RestMethod http://127.0.0.1:11434/api/tags
```

### Remote access via the gateway

Do **not** run `tailscale serve --tcp=11434` (it hides client IPs and blocks
the gateway's port). If it exists, remove it with
`tailscale serve --tcp=11434 off`. Also set `OLLAMA_HOST=127.0.0.1:11434`,
`OLLAMA_NUM_PARALLEL=1` and `OLLAMA_MAX_LOADED_MODELS=1`, then install the
[Ollama Gateway](../ollama-gateway/service/install-windows.md), which listens
on the Tailscale IP at 11434 (overview: [gateway README](../ollama-gateway/README.md)).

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

## 6. Client Configuration

### Base URL and Model

| Provider type | Base URL | Model |
|---------------|----------|-------|
| Ollama | `http://<WINDOWS_TAILSCALE_IP>:11434` (the gateway) | Installed model name |
| OpenAI-compatible | `http://<WINDOWS_TAILSCALE_IP>:11434/v1` (the gateway) | Installed model name |

### Client Num Context Override

Some clients allow overriding context length:

```json
{
  "model": "<MODEL_NAME>",
  "options": {
    "num_ctx": 262144
  },
  "messages": [...]
}
```

## 7. Security Considerations

- Limit Tailscale access to trusted devices
- HTTP traffic is protected by Tailscale encryption (not HTTPS)
- Do not expose port on public networks
- Placeholder API keys are not authentication

## 8. Troubleshooting

| Symptom | Check/Action |
|---------|--------------|
| Local API fails | Start Ollama; check listener at 127.0.0.1:11434 |
| Remote timeout | Check Tailscale status, firewall, incoming connections |
| HTTP 403 | Check browser-origin restrictions; Host header may be rejected |
| Model not found | Use exact name from `ollama list`; install if needed |
| Slow requests | Check `ollama ps`, GPU memory, concurrent workloads |

### Logs

- Ollama logs: `%LOCALAPPDATA%\Ollama`
- System events: Event Viewer → Windows Logs → Application

## 9. References

- [Ollama Windows](https://docs.ollama.com/windows)
- [Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility)
- [Tailscale Serve CLI](https://tailscale.com/docs/reference/tailscale-cli/serve)
