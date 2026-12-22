"""Shared error-body builders (Ollama + OpenAI shapes).

M2 provides the upstream-unavailable (502) and upstream-timeout (504) responses and
the generic JSON error helper. M3 adds the security rejections (403 / 401). The BUSY
rejection builder (423) is added in M4 and should reuse :func:`error_response`.
"""

from __future__ import annotations

from typing import Any

from starlette.responses import JSONResponse

CODE_UNAVAILABLE = "LOCAL_MODEL_UNAVAILABLE"
CODE_TIMEOUT = "LOCAL_MODEL_TIMEOUT"
CODE_FORBIDDEN = "forbidden"
CODE_UNAUTHORIZED = "unauthorized"


def is_openai_path(path: str) -> bool:
    """OpenAI-compatible routes (``/v1/*``) use the OpenAI error envelope."""
    return path == "/v1" or path.startswith("/v1/")


def error_body(
    path: str,
    *,
    message: str,
    code: str,
    err_type: str,
    state: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the error body in the shape matching ``path`` (PLAN.md D2)."""
    extra = extra or {}
    if is_openai_path(path):
        return {
            "error": {"message": message, "type": err_type, "code": code, "param": None},
            "gateway": {"state": state, **extra},
        }
    return {"error": message, "code": code, "state": state, **extra}


def error_response(
    path: str,
    *,
    status: int,
    message: str,
    code: str,
    err_type: str,
    state: str = "UNKNOWN",
    extra: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    should_retry_false: bool = True,
) -> JSONResponse:
    hdrs = {
        "X-Gateway-State": state,
        "Cache-Control": "no-store",
    }
    if should_retry_false:
        hdrs["x-should-retry"] = "false"
    if headers:
        hdrs.update(headers)
    body = error_body(path, message=message, code=code, err_type=err_type, state=state, extra=extra)
    return JSONResponse(body, status_code=status, headers=hdrs)


def _security_response(
    path: str,
    *,
    status: int,
    message: str,
    code: str,
    err_type: str,
    client_ip: str | None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Security rejection. Not a model-state signal, so no ``X-Gateway-State`` header.

    Ollama paths: ``{"error": <message>, "client_ip": <ip>}`` (PLAN.md D7 for 403).
    OpenAI paths: OpenAI envelope with ``gateway.client_ip``.
    """
    hdrs = {"x-should-retry": "false", "Cache-Control": "no-store"}
    if headers:
        hdrs.update(headers)
    if is_openai_path(path):
        body: dict[str, Any] = {
            "error": {"message": message, "type": err_type, "code": code, "param": None},
            "gateway": {"client_ip": client_ip},
        }
    else:
        body = {"error": message, "client_ip": client_ip}
    return JSONResponse(body, status_code=status, headers=hdrs)


def forbidden(path: str, client_ip: str | None) -> JSONResponse:
    """403 for a non-allowlisted client or a non-admin client on an admin route."""
    return _security_response(
        path,
        status=403,
        message="forbidden",
        code=CODE_FORBIDDEN,
        err_type="forbidden",
        client_ip=client_ip,
    )


def unauthorized(path: str, client_ip: str | None) -> JSONResponse:
    """401 for a missing/invalid API key (only when ``security.api_keys`` is set)."""
    return _security_response(
        path,
        status=401,
        message="unauthorized",
        code=CODE_UNAUTHORIZED,
        err_type="invalid_request_error",
        client_ip=client_ip,
        headers={"WWW-Authenticate": "Bearer"},
    )


CODE_BUSY = "LOCAL_MODEL_BUSY"


def busy_rejection(
    path: str,
    *,
    status: int = 423,
    reason: str = "inference",
    retry_hint_ms: int = 45000,
    should_retry_false: bool = True,
) -> JSONResponse:
    """BUSY rejection (PLAN.md D2). Never carries ``Retry-After``."""
    msg = f"local model busy ({CODE_BUSY}): route this request to a cloud model; do not retry"
    return error_response(
        path,
        status=status,
        message=msg,
        code=CODE_BUSY,
        err_type="local_model_busy",
        state="BUSY",
        extra={"busy_reason": reason, "retry_hint_ms": retry_hint_ms},
        headers={
            "X-Gateway-Busy-Reason": reason,
            "X-Gateway-Retry-Hint-Ms": str(retry_hint_ms),
        },
        should_retry_false=should_retry_false,
    )


CODE_SWAP_DENIED = "LOCAL_MODEL_SWAP_DENIED"


def swap_denied(
    path: str,
    *,
    state: str,
    detail: str,
    requested_model: str | None,
    loaded_model: str | None,
    status: int = 423,
    should_retry_false: bool = True,
) -> JSONResponse:
    """Model-swap denial (PLAN.md D2/D4): same mechanism as BUSY, a "go to cloud" signal.

    ``X-Gateway-State`` carries the *current* state, not BUSY.
    """
    msg = f"local model swap denied ({CODE_SWAP_DENIED}): {detail}; route this request to a cloud model; do not retry"
    return error_response(
        path,
        status=status,
        message=msg,
        code=CODE_SWAP_DENIED,
        err_type="local_model_swap_denied",
        state=state,
        extra={"requested_model": requested_model, "loaded_model": loaded_model},
        should_retry_false=should_retry_false,
    )


def upstream_unavailable(path: str, detail: str = "") -> JSONResponse:
    """502: Ollama could not be reached."""
    msg = f"local model unavailable ({CODE_UNAVAILABLE}): route this request to a cloud model; do not retry"
    if detail:
        msg += f" [{detail}]"
    return error_response(
        path,
        status=502,
        message=msg,
        code=CODE_UNAVAILABLE,
        err_type="local_model_unavailable",
    )


def upstream_timeout(path: str) -> JSONResponse:
    """504: Ollama accepted the connection but did not answer within the read timeout."""
    msg = f"local model timed out ({CODE_TIMEOUT}): route this request to a cloud model; do not retry"
    return error_response(
        path,
        status=504,
        message=msg,
        code=CODE_TIMEOUT,
        err_type="local_model_timeout",
    )
