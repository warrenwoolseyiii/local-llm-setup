# Share a Windows Ollama host with other developer machines

Keep Ollama on **`127.0.0.1:11434`**. Local tools use that address as before. Authorized developers use `http://<host-tailnet-IP>:<chosen-port>`; Tailscale Serve forwards raw TCP to loopback. A client needs Tailscale and an HTTP client or coding tool, not another Ollama server or a copy of the model. Serve is for the tailnet; **do not use Funnel**, which publishes to the internet.[1]

## 1. Prepare the host

1. Sign in as the Windows user who will own the models. Install [Ollama for Windows](https://ollama.com/download/windows) if missing, launch it from Start, and open a **new PowerShell** so `ollama.exe` is on PATH. The normal Windows app starts the API in the background; don't start a second server.[2][10]
2. Install [Tailscale for Windows](https://tailscale.com/download/windows) on the host if needed. Install Tailscale on each developer machine and sign in to the intended tailnet. No auth keys belong in this repo.[9]
3. In host PowerShell, check the loopback API and choose an **installed, locally backed chat model**. `/api/tags` can include entries with `remote_model` or `remote_host`; those aren't local weights.[7]

   ```powershell
   $local = 'http://127.0.0.1:11434'
   (Invoke-RestMethod "$local/api/tags").models |
       Select-Object name, size, remote_model, remote_host
   ```

   If none is installed, choose a local model that fits the host's memory and disk. **Optional download**, on the host only: set `$env:OLLAMA_HOST = '127.0.0.1:11434'` in this PowerShell, then run `ollama pull MODEL` with the exact chosen tag in place of `MODEL`. Use `ollama list` for the installed tag. No model is downloaded or run by the setup script. For a strict local-only server, Ollama also supports `OLLAMA_NO_CLOUD=1` in the server's environment; restart the server to apply it.[4]

4. From the repository root, run the **read-only default** with Windows PowerShell 5.1 or later:

   ```powershell
   $setup = '.\llm-server-setup\setup-windows-ollama.ps1'
   & $setup
   ```

   This checks executable availability, Tailscale connection, Serve/Funnel state, Windows listeners/owners, and local model metadata. It previews external TCP `11434`; it does **not** allocate that port. It installs nothing, changes no settings and does not print tailnet addresses or names. A failed check exits with an error. If local script execution is restricted, review the script and follow your organization's signing policy; no machine-wide policy change is required.

## 2. Choose who can connect, and on which port

Ollama's local API has no built-in access control: someone who can connect can send prompts **and use model-management endpoints**. A dummy API key is not protection.[7][11] Before publishing, ask the tailnet admin to check the **effective** policy, including existing grants, ACLs, default allow-all rules, and any existing forward to this same API. A narrow grant does not cancel a broader allow.[5]

Example **single entry in the existing `grants` array**, not a replacement policy. Here `100.64.0.10` is an example developer device, `100.64.0.20` an example Windows host, and `11435` the chosen **external** port. Replace all three; repeat only for approved devices, or use your admin's existing restricted tags/groups.[5]

```json
{"src":["100.64.0.10"],"dst":["100.64.0.20"],"ip":["tcp:11435"]}
```

The host owner can obtain the real IPv4 address with `tailscale ip -4` and share it privately with approved developers. Do not post raw Tailscale status or policy in tickets. Do not open a router or LAN firewall port, bind Ollama to all interfaces, or enable public forwarding.

## 3. Preview, then apply one private forward

Choose `11434` if it is appropriate, or another unused external port. Changing the external port does **not** move the local Ollama listener. Example, still in host PowerShell:

```powershell
$port = 11435
& $setup -Check -ExternalPort $port
```

`already Matching` means the exact private raw TCP route exists: reuse it if its port and grants are appropriate. `Would add` means nothing changed. If the selected port forwards a different private service, leave it alone and preview a different port. The script recognizes only empty config or simple background TCP forwards to loopback. It refuses Web/HTTPS, Foreground, Services, Funnel flags, unknown handlers, mismatched snapshots and unrecognized listeners. On refusal inspect `tailscale serve status` and `tailscale funnel status` **privately** with the owner. Do not reset the config or bypass the guard.

**Only after policy review**, with no other administrator or automation editing Serve/Funnel, opt in:

```powershell
& $setup -Apply -ExternalPort $port
```

The only write is `tailscale serve --bg --tcp=<chosen-port> tcp://127.0.0.1:11434`; the script rereads configuration immediately before and after the write. Those reads and the CLI invocation are not one atomic transaction: serialize administration. A matching route is a no-op. On an error after a write, inspect the current state before retrying. Use an authorized Windows operator if permissions are insufficient. Background Serve survives a restart but **does not start Ollama**.[1] For unattended use or large contexts, see the [headless guide](windows-ollama-headless-256k.md).

## 4. Prove the developer path

First test **on the host** with `$base = 'http://127.0.0.1:11434'`. Then run the same block from an **authorized client PowerShell**, setting `$base = 'http://<host-tailnet-IP>:11435'` with the actual address and selected port. Use the same exact local model tag in both tests. The chat request intentionally loads the model and consumes host resources.

```powershell
(Invoke-RestMethod "$base/api/tags").models | Select-Object -ExpandProperty name
$model = Read-Host 'Exact installed local chat model tag'
$body = @{model=$model; messages=@(@{role='user'; content='Reply with the word ready.'}); stream=$false} |
    ConvertTo-Json -Depth 5
(Invoke-RestMethod "$base/api/chat" -Method Post -ContentType 'application/json' -Body $body).message.content
```

On macOS/Linux, `curl -fsS http://<host-tailnet-IP>:11435/api/tags` checks connectivity (replace the host/port first). For inference:

```bash
base='http://<host-tailnet-IP>:11435'
curl -fsS "$base/api/chat" -H 'Content-Type: application/json' \
  -d '{"model":"<exact-local-tag>","messages":[{"role":"user","content":"Say hello."}],"stream":false}'
```

Expect the same model list and an answer on both ends. Test from a **non-authorized** tailnet device too: it must **not** be able to fetch `/api/tags` (or have the admin verify an equivalent negative policy test). If it can, stop sharing and correct the effective grants.

| On the developer machine | Base URL | Model |
|---|---|---|
| Native Ollama client | `http://<host-tailnet-IP>:<chosen-port>` | Exact local tag |
| OpenAI-compatible client | `http://<host-tailnet-IP>:<chosen-port>/v1` | Same tag |

Use `/v1` only once. If an SDK requires a key, use a **placeholder** such as `ollama`, not a real provider key. Ollama implements a subset of the OpenAI API; test your harness's actual chat and tool calls.[11] HTTP here rides inside Tailscale's encrypted connection, not a separate HTTPS endpoint.

## Troubleshooting and rollback

| Symptom | Next check |
|---|---|
| Host check fails or reports another listener | Inspect `Get-NetTCPConnection -State Listen -LocalPort 11434` and its `OwningProcess`. One Ollama server should own loopback; `tailscaled` may own sockets on the host's actual tailnet IPs. A LAN or wildcard Ollama bind is not private. Review `OLLAMA_HOST`, fix the server's launch environment, and restart deliberately. |
| No local model | Verify the correct Windows account/model directory, local API address and exact tag; avoid cloud tags. See `%LOCALAPPDATA%\Ollama\server.log` for the desktop server.[2] |
| Host works, client times out | Check host awake, both peers connected, selected port, effective grants, and whether incoming Tailscale connections are blocked. On a Windows client: `Test-NetConnection <host-tailnet-IP> -Port 11435`. Don't disable the firewall. |
| TCP works but HTTP returns 403 | Test from the client with `curl.exe -i -H "Host: localhost:11434" "$base/api/tags"` versus the same request without `-H` (use `curl` on Unix). TCP preserves the Host header. If only the override works, use the tailnet IPv4 instead of DNS, or plan a private reverse proxy that rewrites Host; don't widen `OLLAMA_HOST` or browser origins.[4] |

To stop **only this route**, confirm you own it (an identical pre-existing rule may serve someone else). Preview first; nothing below stops local Ollama or deletes models.

```powershell
& $setup -Remove -ExternalPort $port          # read-only
& $setup -Apply -Remove -ExternalPort $port   # exact private match only: serve --tcp=<port> off
```

Confirm the selected remote URL no longer works and `http://127.0.0.1:11434/api/tags` still does. The admin can remove just the grant added for this route after checking dependencies. Never reset all Serve/Funnel state as a rollback.

## Sources

[1] https://tailscale.com/docs/reference/tailscale-cli/serve

[2] https://docs.ollama.com/windows

[4] https://docs.ollama.com/faq

[5] https://tailscale.com/docs/features/access-control/grants

[7] https://docs.ollama.com/api/tags

[9] https://tailscale.com/download/windows

[10] https://ollama.com/download/windows

[11] https://docs.ollama.com/api/openai-compatibility
