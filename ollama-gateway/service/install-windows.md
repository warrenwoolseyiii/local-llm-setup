# Install the gateway on Windows

Two options: **NSSM** (a real service with restart and log rotation) or **Task Scheduler** (no extra software). Both run the gateway as a non-admin user. Helper scripts: [`install-nssm.ps1`](install-nssm.ps1), [`install-task.ps1`](install-task.ps1), [`uninstall-windows.ps1`](uninstall-windows.ps1). See also [`../README.md`](../README.md).

> **"running scripts is disabled on this system"?** The default PowerShell execution policy blocks local `.ps1` files. Run the script for this one process only, without changing the system policy, e.g.:
> ```powershell
> powershell -NoProfile -ExecutionPolicy Bypass -File .\service\install-task.ps1 -User "$env:COMPUTERNAME\<your-user>"
> ```
> (or `Set-ExecutionPolicy -Scope Process Bypass` in the current window first). The same applies to `install-nssm.ps1` and `uninstall-windows.ps1`.

## 0. Prerequisites (manual, once)

1. Ollama bound to loopback and limited to one model/request (user environment variables, then restart Ollama):
   ```powershell
   setx OLLAMA_HOST "127.0.0.1:11434"
   setx OLLAMA_NUM_PARALLEL "1"
   setx OLLAMA_MAX_LOADED_MODELS "1"
   ```
   Quit and restart Ollama (tray icon, Quit) so it picks these up.
2. Remove the Tailscale TCP forwarder. It hides client IPs (every connection reaches the gateway from `127.0.0.1`), so the allowlist would be useless, and it would also occupy port 11434:
   ```powershell
   tailscale serve status
   tailscale serve --tcp=11434 off
   ```
   Do not run `tailscale serve reset` unless you want to remove all Serve config.
3. Confirm Ollama is on loopback only:
   ```powershell
   Get-NetTCPConnection -State Listen -LocalPort 11434 | Select LocalAddress, LocalPort
   ```
4. Install the gateway (Python 3.11+):
   ```powershell
   cd <repo>\ollama-gateway
   py -3.11 -m venv .venv
   .venv\Scripts\pip install -e .
   Copy-Item gateway.example.yaml gateway.yaml   # edit security.allowlist
   .venv\Scripts\ollama-gateway --config gateway.yaml   # foreground test; Ctrl+C to stop
   ```
5. Allow inbound TCP 11434 from the tailnet only (Administrator):
   ```powershell
   New-NetFirewallRule -DisplayName "ollama-gateway (tailnet)" -Direction Inbound -Protocol TCP -LocalPort 11434 -RemoteAddress 100.64.0.0/10 -Action Allow
   ```

## Option A: NSSM

Install NSSM (`winget install NSSM.NSSM`), then from an Administrator PowerShell:

```powershell
.\service\install-nssm.ps1 -ServiceUser "$env:COMPUTERNAME\<your-user>"   # prompts for that user's password
```

The script creates service `ollama-gateway` (Automatic - Delayed Start, restart on exit after 5 s, stdout/stderr rotated under `<repo>\ollama-gateway\logs`). Running as your normal user keeps privileges minimal.

> **WARNING: `install-nssm.ps1` exposes the service password.** It passes the account password to `nssm set ... ObjectName` as a command-line argument, so it can appear in process listings and command-history tools while the command runs. Use a low-privilege dedicated account with a password you can rotate, or prefer **Option B (Task Scheduler)**. Do not run this script on a host where other users can inspect processes.

## Option B: Task Scheduler

From an Administrator PowerShell (needed only to register the task):

```powershell
.\service\install-task.ps1 -User "$env:COMPUTERNAME\<your-user>"
```

Registers task `ollama-gateway`: trigger **At startup** (delayed 30 s), restart every 1 minute up to 999 times on failure, no execution time limit, limited run level. The task runs as `-User` ("run whether user is logged on or not"); the script prompts for that account's password via `Get-Credential`.

## Startup ordering with Tailscale

Windows services cannot reliably depend on Tailscale having an address. The gateway handles this itself: with `server.host: tailscale` it retries the bind (1 s doubling to 10 s) for `server.bind_retry_s` (default 120 s). If Tailscale is still not ready, it exits non-zero and NSSM / Task Scheduler restart it. For slow boots raise `bind_retry_s`. The gateway never falls back to `0.0.0.0`.

If the log shows "address already in use" (exit code 3), Ollama or a Serve forwarder is still on port 11434: redo step 0.1-0.3.

## Uninstall

```powershell
.\service\uninstall-windows.ps1
```
