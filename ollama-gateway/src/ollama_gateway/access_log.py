"""Access log + request id + counters (PLAN.md M9). Pure ASGI, outermost middleware.

* Generates the request id (``request.state.request_id``) and sends it as ``X-Request-Id``.
* Adds ``X-Gateway-State`` to proxied responses that do not already carry it.
* Emits exactly one access record per request, when the response has fully finished
  (streams are logged after the last chunk, or on disconnect/cancel), if
  ``logging.access_log`` is true.
* Always updates the in-memory counters (``app.state.metrics``).

Handlers communicate through ``request.state``: ``outcome``, ``busy_reason``, ``model``.
"""

from __future__ import annotations

import logging
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ollama_gateway.config import Settings
from ollama_gateway.routes import RouteClass, classify

access_logger = logging.getLogger("ollama_gateway.access")


def format_text(rec: dict) -> str:
    def v(x):
        return "-" if x is None else x

    name = f" ({rec['client_name']})" if rec.get("client_name") else ""
    return (
        f"{v(rec['client_ip'])}{name} {rec['method']} {rec['path']} class={rec['route_class']} "
        f"model={v(rec['model'])} status={rec['status']} outcome={rec['outcome']} "
        f"busy_reason={v(rec['busy_reason'])} duration_ms={rec['duration_ms']} "
        f"ttfb_ms={v(rec['ttfb_ms'])} bytes={rec['bytes']} id={rec['request_id']}"
    )


def derive_outcome(state: dict, status: int) -> str:
    """Gateway outcome: handler-supplied if set, else derived from the response status."""
    outcome = state.get("outcome")
    if outcome is None:
        return "ok" if status < 400 else "error"
    if outcome == "error" and status == 502:
        return "upstream_unavailable"  # connect failure (mid-stream errors keep status 200)
    if outcome == "timeout" and status == 200:
        return "timeout"
    return outcome


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.enabled = settings.logging.access_log
        self.clients = settings.clients

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.monotonic()
        state = scope.setdefault("state", {})
        request_id = uuid.uuid4().hex[:8]
        state["request_id"] = request_id
        method = scope.get("method", "GET")
        path = scope["path"]
        route_class = classify(method, path)
        sent = {"status": 0, "bytes": 0, "ttfb": None}

        def gateway_state() -> str | None:
            tracker = getattr(scope.get("app"), "state", None)
            tracker = getattr(tracker, "status", None)
            if tracker is None:
                return None
            try:
                return tracker.state(state.get("client_ip")).value
            except Exception:  # noqa: BLE001 - header is best effort
                return None

        async def wrapped_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                sent["status"] = message["status"]
                headers = list(message.get("headers", []))
                names = {k.lower() for k, _ in headers}
                headers.append((b"x-request-id", request_id.encode()))
                if (
                    b"x-gateway-state" not in names
                    and route_class is not RouteClass.gateway
                    and state.get("proxied")
                ):
                    gs = gateway_state()
                    if gs:
                        headers.append((b"x-gateway-state", gs.encode()))
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    sent["bytes"] += len(body)
                    if sent["ttfb"] is None:
                        sent["ttfb"] = time.monotonic()
            await send(message)

        try:
            await self.app(scope, receive, wrapped_send)
        finally:
            self._finish(scope, state, request_id, method, path, route_class, started, sent)

    def _finish(self, scope, state, request_id, method, path, route_class, started, sent) -> None:
        try:
            status = sent["status"]
            outcome = derive_outcome(state, status)
            if status == 0:
                status = 499 if outcome == "disconnect" else 500
            busy_reason = state.get("busy_reason")
            metrics = getattr(getattr(scope.get("app"), "state", None), "metrics", None)
            if metrics is not None:
                metrics.record_request(
                    outcome=outcome, route_class=route_class.value, busy_reason=busy_reason
                )
            if not self.enabled:
                return
            ip = state.get("client_ip")
            end = time.monotonic()
            rec = {
                "client_ip": ip,
                "client_name": self.clients.get(ip) if ip else None,
                "method": method,
                "path": path,
                "route_class": route_class.value,
                "model": state.get("model"),
                "status": status,
                "outcome": outcome,
                "busy_reason": busy_reason,
                "duration_ms": int((end - started) * 1000),
                "ttfb_ms": int((sent["ttfb"] - started) * 1000) if sent["ttfb"] else None,
                "bytes": sent["bytes"],
                "request_id": request_id,
            }
            access_logger.info(format_text(rec), extra={"access": rec})
        except Exception:  # noqa: BLE001 - logging must never break a request
            logging.getLogger("ollama_gateway.access").exception("access log failed")
