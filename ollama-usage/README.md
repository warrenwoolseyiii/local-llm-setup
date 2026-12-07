# Ollama Usage Guide

Guide for pulling models, selecting models by VRAM, and using Ollama after server setup.

Start with the guide for the machine that runs Ollama: [Windows host](../llm-server-setup/windows-ollama-setup.md) or [Ubuntu server](../llm-server-setup/llm-server-setup-README.md). Run the checks below on that host unless noted otherwise.

## Check installed models first

```bash
ollama list
ollama ps
```

`ollama list` shows installed models; `ollama ps` shows those currently loaded. Copy an exact locally installed name and tag. Only use `ollama pull MODEL` if you intend to download a missing model; none is required just to check the API.

## Choose a model for this host

There is no required model family, parameter count or quantization. Choose a **locally backed chat model** that fits the workload. On the host, compare available VRAM (`nvidia-smi` on NVIDIA), model size (`ollama list`), context length and expected concurrency. Leave headroom for the context cache. A model that spills to system RAM may run successfully but decode much more slowly.

Use a representative task: verify the answer and tool use you need, not just tokens/sec. Record the exact tag and endpoint; a different quantization or tag is a different choice. The [Hermes setup wizard](../coding-env-setup/hermes-setup/developer-setup.md#choose-the-worker-model-and-enable-its-monitor) offers the installed tags and prompts the operator rather than choosing one for the team.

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
