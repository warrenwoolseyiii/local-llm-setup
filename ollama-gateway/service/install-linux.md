# Install the gateway on Linux (systemd)

Assumes Ubuntu with Ollama (`ollama.service`) and Tailscale (`tailscaled.service`) installed. See also [`../README.md`](../README.md).

## 1. Rebind Ollama to loopback and set concurrency limits

Use [`llm-server-setup.sh`](../../llm-server-setup/llm-server-setup.sh), which writes `/etc/systemd/system/ollama.service.d/override.conf` (`OLLAMA_HOST`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, all defaulting to loopback and one slot) and restarts Ollama. Its `ollama` phase keeps the override intact unless `llm-server.conf` sets `OLLAMA_HOST="0.0.0.0"`. Then verify:

```bash
ss -tlnp | grep 11434     # must show 127.0.0.1:11434 only, not 0.0.0.0 / *
```

## 2. Install the gateway

```bash
sudo useradd --system --home /opt/ollama-gateway --shell /usr/sbin/nologin ollama-gateway
sudo mkdir -p /opt/ollama-gateway /etc/ollama-gateway
sudo cp -r <repo>/ollama-gateway/{pyproject.toml,src,gateway.example.yaml} /opt/ollama-gateway/
sudo python3 -m venv /opt/ollama-gateway/.venv
sudo /opt/ollama-gateway/.venv/bin/pip install /opt/ollama-gateway
sudo cp /opt/ollama-gateway/gateway.example.yaml /etc/ollama-gateway/gateway.yaml
sudoedit /etc/ollama-gateway/gateway.yaml     # add tailnet peers to security.allowlist
sudo chown -R root:ollama-gateway /etc/ollama-gateway && sudo chmod 640 /etc/ollama-gateway/gateway.yaml
```

Use a non-editable install (as above) so the service user needs no access to the repo checkout.

## 3. Firewall

If UFW already has `ufw allow in on tailscale0` (the repo script adds it), nothing more is needed. Otherwise:

```bash
sudo ufw allow in on tailscale0 to any port 11434 proto tcp
```

## 4. Install and start the unit

```bash
sudo cp <repo>/ollama-gateway/service/ollama-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ollama-gateway
systemctl status ollama-gateway
journalctl -u ollama-gateway -f
curl -s http://$(tailscale ip -4):11434/gateway/status   # from an allowlisted client
```

## Startup ordering

The unit orders itself after `tailscaled.service` and `ollama.service`, but tailscaled being *started* does not mean the `100.x` address is assigned yet. The gateway resolves `server.host: tailscale` itself and retries the bind with backoff (1 s doubling to 10 s) for `server.bind_retry_s` (default 120 s). If it still fails it exits non-zero (code 3 for bind errors) and `Restart=on-failure` tries again after 5 s. It never falls back to `0.0.0.0`.

Exit code 3 with "address already in use" means Ollama is still bound to the Tailscale IP: redo step 1.

## Uninstall

```bash
sudo systemctl disable --now ollama-gateway
sudo rm /etc/systemd/system/ollama-gateway.service && sudo systemctl daemon-reload
```
