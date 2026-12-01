# Headless Ollama on Windows: sign-in, boot, and large context

Use this after [checking the Windows host and restricting its tailnet route](windows-ollama-setup.md). Nothing in the sharing script creates a startup entry or changes Ollama settings. **Headless means no desktop app is required; it does not mean the server runs before sign-in.** Choose one server owner, one startup method, and one model store.

## 1. Prove the server in a foreground session

Work as the ordinary Windows account that owns the installed models. The Windows install is normally per user; a different account may have another model directory. Use the same `OLLAMA_MODELS` directory if you already configured one.[2] Record current startup choices and any existing **User** environment values before changing them.

1. In a separate PowerShell, inspect `Get-NetTCPConnection -LocalPort 11434 -State Listen`. Identify the owning processes with `Get-Process -Id <OwningProcess>`. An existing Tailscale forward may also have sockets on the tailnet IPs. Do not stop `tailscaled` or unrelated processes.
2. Schedule a quiet time: quitting the Ollama tray app or stopping the specific server interrupts active inference; it does **not** delete downloaded models. Quit the tray app normally. If moving to a task, use Task Manager → **Startup apps** to disable only the recognized Ollama GUI login item and note its previous state.[4]
3. In a fresh host PowerShell, set process-only values and launch the actual server:

   ```powershell
   $exe = (Get-Command ollama.exe -CommandType Application -ErrorAction Stop).Source
   $env:OLLAMA_HOST = '127.0.0.1:11434'
   $env:OLLAMA_CONTEXT_LENGTH = '32768'  # starting experiment; choose less if needed
   $env:OLLAMA_NUM_PARALLEL = '1'
   # Optional, if supported by your model/backend; compare quality and memory:
   $env:OLLAMA_FLASH_ATTENTION = '1'
   $env:OLLAMA_KV_CACHE_TYPE = 'q8_0'
   # Optional: retain the loaded model for ten minutes after a request
   $env:OLLAMA_KEEP_ALIVE = '10m'
   & $exe serve
   ```

   Leave this window open. The supported command is `ollama serve`; no special headless executable or service install is needed.[2] Flash attention and quantized KV cache are **server settings**, not Modelfile directives. They may reduce cache memory but do not guarantee that any model fits.[4]

4. In a **second** PowerShell, explicitly target this server:

   ```powershell
   $env:OLLAMA_HOST = '127.0.0.1:11434'
   $local = 'http://127.0.0.1:11434'
   (Invoke-RestMethod "$local/api/tags").models | Select-Object name, remote_host, remote_model
   ollama list
   $model = Read-Host 'Exact installed locally backed chat model tag'
   ollama show $model
   ```

   Check the model's supported context length before increasing it. The app's context-length slider, if present, is not a GPU-memory allocation control.[3] Do not substitute cloud tags when testing privacy, performance, or capacity.

## 2. Test the allocation you can actually use

In the second shell, request an explicit context with the native API and check `ollama ps` **while the model is loaded**. This request performs real inference; the setup script never runs it.[3][4]

```powershell
$ctx = 32768     # try 131072 (128K), then 262144 (256K) only if supported
$body = @{model=$model; prompt='Reply with one word.'; stream=$false; options=@{num_ctx=$ctx}} |
    ConvertTo-Json -Depth 5
(Invoke-RestMethod "$local/api/generate" -Method Post -ContentType 'application/json' -Body $body).response
ollama ps
```

Read **CONTEXT**, **PROCESSOR** (GPU/CPU split) and **UNTIL** in the output, not just the requested value. A short prompt tests loading, not quality or throughput at a full window: follow up with a representative coding task. Larger contexts and concurrent requests increase memory demand.[3][4] If allocation fails, Windows pages heavily, or latency is unacceptable, lower `num_ctx` and the server default; try 128K, 32K or less, a smaller local model, and one request at a time. No particular VRAM size guarantees 256K. Restart the foreground server to try new server environment values.

**Optional model-specific default.** To keep other models at their normal default (including for clients using `/v1`), save the following as a new `Modelfile` in a scratch directory. Replace the tag with a model you have already verified. Only `num_ctx` belongs here.[6]

```dockerfile
FROM <exact-installed-base-model-tag>
PARAMETER num_ctx 262144
```

Choose a new, unused alias, then `ollama create local-coder-256k -f .\Modelfile`. Select `local-coder-256k` in the client and verify its actual context again. Creating the alias is optional and changes the local model catalog; do not overwrite an existing alias. To revert, select the base tag again; remove **only** an alias you created with `ollama rm local-coder-256k`.

## 3. Choose one startup method

| Need | Use | When it runs |
|---|---|---|
| Only during a development session | Foreground `ollama serve` | Until Ctrl+C or session ends |
| Ordinary workstation | Built-in desktop login item **or** a Task Scheduler **At log on** task running `ollama.exe serve` | After the model owner signs in |
| Dedicated unattended host | Task Scheduler **At startup** task, under the model-owning account | Can start before interactive sign-in, if permitted and tested |

`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` is a list of **command-line values** executed at user logon, not a place for environment variables or pre-login services.[8] The Startup folder also requires sign-in. Do not add a second login item alongside the GUI or boot task.

**Persist settings only after the foreground test.** `$env:...` above expires with its shell. In **Edit environment variables for your account**, set the tested `OLLAMA_HOST`, `OLLAMA_CONTEXT_LENGTH` and only the other `OLLAMA_*` settings you chose. User environment values live under `HKCU\Environment`; `setx` without `/M` sets a user value for future processes, not the current shell or a Run entry. Relaunch Ollama under that user and verify with the API and `ollama ps`.[4]

**If you choose a scheduled task:** stop the foreground test with Ctrl+C. In Task Scheduler → **Create Task**, choose a new unique name (for example `Local-Ollama-Host`); never replace an existing task. Record the name and prior GUI startup state.

- **General:** use the Windows account that owns the model files, not SYSTEM; leave **Run with highest privileges** unchecked. For a boot task select **Run whether user is logged on or not** and use the local Windows prompt if credentials are required. The account may need batch-logon rights; involve the Windows administrator rather than storing credentials in a script.[13][14]
- **Trigger:** **At startup** for a boot task, or **At log on** for that specific user for a sign-in task. **Action:** *Start a program* → browse to the absolute `ollama.exe` path returned by `Get-Command` above; **Add arguments:** `serve`. Don't put `serve` in the path field.
- **Settings/Conditions:** choose **Do not start a new instance**. Review any maximum runtime, AC-power or idle conditions against your uptime requirements. Leave host sleep, firmware and firewall settings alone. Run the new task once and confirm it stays running and serves the same local models.
- **Tailnet before sign-in is a separate choice.** On Windows, Tailscale provides *Run unattended* to stay connected with no interactive login.[12] Enable it only with the host owner's approval; recording the old setting makes rollback possible. A persistent Serve rule alone does not ensure the peer is online.

At the next **planned** reboot, test `/api/tags` from the authorized developer machine **before** anyone signs in if you chose boot operation, then retest after sign-in. For a logon task, expect availability only **after** the owner signs in. After a load, verify `ollama ps` on the host, loopback-only Ollama listening, and no competing GUI server. If boot fails but manual launch works, inspect task history/last result, account and model directory permissions, inherited environment, and the task's conditions. The desktop server's logs are in `%LOCALAPPDATA%\Ollama`; foreground `ollama serve` also writes diagnostics to its console.[2]

## Roll back without disturbing other workloads

1. To withdraw remote access, use the [port-specific rollback](windows-ollama-setup.md#troubleshooting-and-rollback); leave other Tailscale rules untouched.
2. Disable and end only the named task you created (or Ctrl+C the foreground server). Restore the prior values of just the User environment variables you changed; delete a variable **only if it was previously absent**. Don't delete the Run key, model store, or unrelated tasks.
3. Restore the original GUI Startup apps setting, and restore Tailscale unattended mode only if **you changed it** and it isn't needed elsewhere. Relaunch the intended server; confirm the local model list and an ordinary request work again.

## Sources

[2] https://docs.ollama.com/windows

[3] https://docs.ollama.com/context-length

[4] https://docs.ollama.com/faq

[6] https://docs.ollama.com/modelfile

[8] https://learn.microsoft.com/en-us/windows/win32/setupapi/run-and-runonce-registry-keys

[12] https://tailscale.com/docs/how-to/run-unattended

[13] https://learn.microsoft.com/en-us/windows/win32/taskschd/boot-trigger-example--scripting-

[14] https://learn.microsoft.com/en-us/windows/win32/taskschd/security-contexts-for-running-tasks
