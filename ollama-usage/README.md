# Ollama Usage Guide

Guide for pulling models, selecting models by VRAM, and using Ollama after server setup.

Start with the guide for the machine that runs Ollama: [Windows host](../llm-server-setup/windows-ollama-setup.md) or [Ubuntu server](../llm-server-setup/llm-server-setup-README.md). Run the checks below on that host unless noted otherwise.

## Check installed models first

```bash
ollama list
ollama ps
```

`ollama list` shows installed models; `ollama ps` shows those currently loaded. Copy an exact locally installed name and tag. Only use `ollama pull MODEL` if you intend to download a missing model; none is required just to check the API.

## Model Selection by VRAM

Use `nvidia-smi` to check available VRAM. The estimates below are starting points, not guarantees: tags and quantization vary, and longer contexts and concurrent requests need additional memory.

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
# Model discovery is read-only and does not start inference.
curl -fsS http://127.0.0.1:11434/api/tags
```

For an inference test, run `ollama run MODEL "Reply with hello."`, replacing `MODEL` with the exact installed name. An unknown name can trigger a model download. If testing from a different machine, use the authorized tailnet endpoint from the host guide; `127.0.0.1` always refers to the machine making the request. Do not expose the unauthenticated API to the public internet.

To test the OpenAI-compatible API from Bash, replace `MODEL` in the JSON with that same installed name. The response should contain the assistant's reply under `choices`.

```bash
curl -fsS http://127.0.0.1:11434/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"MODEL","messages":[{"role":"user","content":"Say hello."}]}'
```

## Coding clients

- [Zoo Code](../coding-env-setup/zoo-code-model-assignment.md): use the native Ollama provider with the server's base URL (for example `http://127.0.0.1:11434`) and an installed model name.
- [Hermes](../coding-env-setup/hermes-setup/README.md): the local worker uses Ollama; an OpenAI-compatible provider uses the same base URL with `/v1` appended.
- **GitHub Copilot Chat:** use the model selected in your editor. Starting an Ollama server does not switch Copilot Chat to a local model.
