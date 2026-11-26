# Share Ollama from a Windows Development Machine

Use an existing Windows Ollama installation locally and share its API with
selected devices on your Tailscale network (tailnet). This is a manual setup;
it does not install software, change Windows power settings, or run the Ubuntu
server script.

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

## 2. Share the local port over Tailscale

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
|---------|-------|
| Local API fails | Start Ollama; inspect the listener and local API in step 1. Check Ollama logs under `%LOCALAPPDATA%\Ollama`. |
| Remote timeout or connection refused | Check Tailscale status on both devices, Serve status, intended port, tailnet policy, Windows firewall, and whether incoming Tailscale connections are enabled. Verify the host is awake. |
| HTTP 403 | Check browser-origin restrictions or Ollama's host-header protection. TCP forwarding preserves the client's HTTP Host header, which Ollama may reject even when local requests work. See the diagnostic below. |
| Model not found | Use the exact name reported by `ollama list` on the Windows host; install the model there if needed. |
| Slow or queued requests | Check `ollama ps`, available GPU memory, other workloads, and model size. |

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

References: [Ollama Windows](https://docs.ollama.com/windows),
[Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility),
and [Tailscale Serve CLI](https://tailscale.com/docs/reference/tailscale-cli/serve).
