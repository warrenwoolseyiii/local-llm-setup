# Ollama Usage Guide

Guide for pulling models, selecting models by VRAM, and using Ollama after server setup.

> **Prerequisite:** Complete the server setup in [`llm-server-setup/`](../llm-server-setup/llm-server-setup-README.md) first.
>
> **Shared host?** If the [Ollama Gateway](../ollama-gateway/README.md) is installed, remote clients use it on the Tailscale IP (`http://<tailscale-ip>:11434`), and a busy model answers HTTP 423 `LOCAL_MODEL_BUSY`. Ollama itself then listens only on `127.0.0.1:11434`. Local `ollama run` and `localhost:11434` calls on the host bypass the gateway (see its [troubleshooting](../ollama-gateway/README.md#troubleshooting) for the loopback-listener workaround). Agents can check availability with the [MCP status tool](../ollama-gateway/mcp/README.md).

## Pulling Models

```bash
# Pull a model
ollama pull <model-name>

# List installed models
ollama list

# Remove a model
ollama rm <model-name>

# Chat with a model in terminal
ollama run <model-name>
```

## Model Selection by VRAM

VRAM is the primary constraint for model selection. Use `nvidia-smi` to check available VRAM.

> **Data source:** This file gives no source for the tables below. Git records the file's last change as 2026-12-16 (`git log -1 --format=%cs -- ollama-usage/README.md`). The VRAM and quality figures are approximate, community or vendor sourced, and not measured on this host. Verify with `ollama list` and `nvidia-smi` before relying on them.

### 6 GB VRAM

| Model | Parameters | Quantization | VRAM Usage | Notes |
|-------|-----------|--------------|------------|-------|
| `llama3.1:8b` | 8B | Q4_K_M | ~5.0 GB | Good general chat |
| `mistral:7b` | 7B | Q4_K_M | ~4.5 GB | Balanced chat |
| `deepseek-coder:6.7b` | 6.7B | Q4_K_M | ~4.5 GB | Good for code |
| `qwen2.5:7b` | 7B | Q4_K_M | ~4.5 GB | Balanced chat |
| `phi3:mini` | 3.8B | Q4_K_M | ~2.5 GB | Small but capable |

### 8 GB VRAM

| Model | Parameters | Quantization | VRAM Usage | Notes |
|-------|-----------|--------------|------------|-------|
| `llama3.1:8b` | 8B | Q5_K_M | ~5.8 GB | Very good general chat |
| `mistral-nemo:12b` | 12B | Q4_K_M | ~7.5 GB | Very good chat |
| `codellama:13b` | 13B | Q4_K_M | ~7.8 GB | Good for code |
| `deepseek-coder:6.7b` | 6.7B | Q5_K_M | ~5.0 GB | Good for code |

### 12+ GB VRAM

| Model | Parameters | Quantization | VRAM Usage | Notes |
|-------|-----------|--------------|------------|-------|
| `llama3.1:8b` | 8B | Q8_0 | ~8.5 GB | Excellent quality |
| `qwen2.5:14b` | 14B | Q4_K_M | ~9.0 GB | Very good chat |
| `deepseek-coder-v2:16b` | 16B | Q4_K_M | ~10 GB | Excellent for code |
| `mistral-nemo:12b` | 12B | Q6_K | ~10 GB | Excellent chat |

### Quantization Guide

- **Q4_K_M** — Best balance of quality vs size (sweet spot)
- **Q5_K_M** — Noticeable quality improvement, ~20% more VRAM
- **Q8_0** — Near-original quality, if VRAM allows
- **Q3_K_M / Q2_K** — Quality tradeoff; use only to fit a larger model

## Testing Inference

```bash
# Verify GPU is accessible
nvidia-smi

# Test a model via CLI
ollama run llama3.1:8b "Hello, what can you do?"

# Test via API (on the host this talks to Ollama directly; from a tailnet
# client use http://<tailscale-ip>:11434, which is the gateway if installed)
curl http://localhost:11434/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"llama3.1:8b","messages":[{"role":"user","content":"Hello!"}]}'
```
