"""Model name normalization, request-body model extraction and swap policy (PLAN.md D4, M7).

The body is read once (capped) *after* the slot is acquired. :class:`BufferedBody`
keeps the exact bytes read and re-streams them upstream byte-for-byte, followed by
whatever part of an oversized body was not read, so passthrough semantics hold.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from starlette.requests import Request

from ollama_gateway.config import SwapPolicy

# Cap for buffering a body to look for ``model``. Bigger bodies (e.g. many base64
# images) are forwarded unparsed; see :func:`evaluate_swap` for how policies treat them.
MAX_BODY_BYTES = 32 * 1024 * 1024

_OLLAMA_STREAM_DEFAULT_TRUE = frozenset({"/api/generate", "/api/chat"})
_OPENAI_STREAM_DEFAULT_FALSE = frozenset({"/v1/chat/completions", "/v1/completions"})

REASON_INFERENCE = "inference"
REASON_LOADING = "loading"
REASON_SWAPPING = "swapping"


def normalize_model(name: str) -> str:
    """Add the implicit ``:latest`` tag when the last path segment has no tag."""
    n = name.strip()
    if not n:
        return n
    if ":" not in n.rsplit("/", 1)[-1]:
        n += ":latest"
    return n


@dataclass
class ModelInfo:
    model: str | None = None  # normalized; None if absent/malformed
    stream: bool | None = None


def extract_model(path: str, data: bytes) -> ModelInfo:
    """Extract (normalized model, stream flag) from a JSON inference body.

    Malformed JSON, non-object bodies or a missing/non-string ``model`` yield
    ``model=None``: Ollama itself answers those with an error and loads nothing.
    """
    stream: bool | None
    if path in _OLLAMA_STREAM_DEFAULT_TRUE:
        stream = True
    elif path in _OPENAI_STREAM_DEFAULT_FALSE:
        stream = False
    else:
        stream = None
    try:
        obj = json.loads(data)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return ModelInfo(None, stream)
    if not isinstance(obj, dict):
        return ModelInfo(None, stream)
    if stream is not None and isinstance(obj.get("stream"), bool):
        stream = obj["stream"]
    model = obj.get("model")
    if isinstance(model, str) and model.strip():
        return ModelInfo(normalize_model(model), stream)
    return ModelInfo(None, stream)


class BufferedBody:
    """Request body read up to a cap and replayable byte-identically."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.complete = True
        self._it: AsyncIterator[bytes] | None = None

    @classmethod
    async def read(cls, request: Request, cap: int | None = None) -> "BufferedBody":
        """Read up to ``cap`` bytes (default MAX_BODY_BYTES). May raise ``ClientDisconnect``."""
        self = cls()
        if cap is None:
            cap = MAX_BODY_BYTES
        it = request.stream().__aiter__()
        total = 0
        while True:
            try:
                chunk = await it.__anext__()
            except StopAsyncIteration:
                return self
            if chunk:
                self.chunks.append(chunk)
                total += len(chunk)
            if total > cap:
                self.complete = False
                self._it = it
                return self

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)

    async def stream(self) -> AsyncIterator[bytes]:
        for c in self.chunks:
            yield c
        if self._it is not None:
            async for c in self._it:
                yield c


@dataclass
class SwapDecision:
    allowed: bool
    reason: str = REASON_INFERENCE  # inference | loading | swapping (when allowed)
    previous_model: str | None = None
    detail: str = ""  # why it was denied


def evaluate_swap(
    policy: SwapPolicy,
    allowed_models: list[str],
    requested: str | None,
    loaded: list[str] | None,
    body_complete: bool = True,
) -> SwapDecision:
    """Decide whether a request may proceed and derive its busy sub-reason.

    ``loaded`` is the normalized list from the tracker cache, or None when the cache
    is unknown (stale/unreachable). Rules:

    * no model found (malformed / missing): forward; Ollama errors without loading.
    * oversized body (model unknown): forwarded under ``allow``, denied (fail closed)
      under ``deny`` / ``allowlist_only``.
    * ``allowlist_only``: model must be in ``allowed_models`` (normalized), always.
    * a swap is a different model while another is loaded; COLD (nothing loaded) is a
      *load*, never a swap, so ``deny`` lets it through. ``deny`` with an unknown cache
      fails open (cannot prove a swap).
    """
    if not body_complete:
        if policy is SwapPolicy.allow:
            return SwapDecision(True)
        return SwapDecision(False, detail="request body too large to inspect the model name")
    if requested is None:
        return SwapDecision(True)
    if policy is SwapPolicy.allowlist_only:
        allow = {normalize_model(m) for m in allowed_models}
        if requested not in allow:
            return SwapDecision(False, detail=f"model {requested!r} is not in models.allowed")
    if loaded is None:
        return SwapDecision(True)
    if requested in loaded:
        return SwapDecision(True)
    if not loaded:
        return SwapDecision(True, REASON_LOADING)
    if policy is SwapPolicy.deny:
        return SwapDecision(
            False,
            detail=f"swapping {loaded[0]!r} for {requested!r} is not allowed (models.swap_policy=deny)",
        )
    return SwapDecision(True, REASON_SWAPPING, previous_model=loaded[0])


def request_shape_hint(obj: Any) -> bool:  # pragma: no cover - tiny helper kept for clarity
    return isinstance(obj, dict)
