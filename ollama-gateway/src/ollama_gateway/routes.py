"""Route classification table and Starlette app factory.

Requests are passed straight through to Ollama. ``classify`` is a static table
used for the unknown-route policy, admin blocking and the inference slot.
Security checks run in ``SecurityMiddleware``; the hook comments below mark where they apply.
"""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from enum import Enum

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ollama_gateway.config import Settings, UnknownRoutes
from starlette.requests import ClientDisconnect

from ollama_gateway.errors import busy_rejection, swap_denied
from ollama_gateway.models import BufferedBody, ModelInfo, evaluate_swap, extract_model
from ollama_gateway.proxy import UpstreamProxy
from ollama_gateway import __version__
from ollama_gateway.metrics import Metrics
from ollama_gateway.slot import BusySlot
from ollama_gateway.status import StatusTracker

logger = logging.getLogger("ollama_gateway.routes")

ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


class RouteClass(str, Enum):
    gateway = "gateway"
    inference = "inference"
    metadata = "metadata"
    admin = "admin"
    unknown = "unknown"


_INFERENCE = frozenset(
    {
        "/api/generate",
        "/api/chat",
        "/api/embed",
        "/api/embeddings",
        "/v1/chat/completions",
        "/v1/completions",
        "/v1/embeddings",
    }
)
_METADATA = frozenset({"/", "/api/tags", "/api/ps", "/api/show", "/api/version", "/v1/models"})
_ADMIN = frozenset({"/api/pull", "/api/push", "/api/create", "/api/copy", "/api/delete"})


def classify(method: str, path: str) -> RouteClass:
    """Classify a request per the PLAN.md endpoint table."""
    if path == "/gateway" or path.startswith("/gateway/"):
        return RouteClass.gateway
    if path in _INFERENCE:
        return RouteClass.inference
    if path in _METADATA or path.startswith("/v1/models/"):
        return RouteClass.metadata
    if path in _ADMIN or path.startswith("/api/blobs/"):
        return RouteClass.admin
    return RouteClass.unknown


def create_app(settings: Settings, proxy: UpstreamProxy | None = None) -> Starlette:
    """Build the app. ``proxy`` may be injected (tests); otherwise created at startup."""
    from ollama_gateway.access_log import AccessLogMiddleware  # lazy: imports classify
    from ollama_gateway.middleware import SecurityMiddleware  # lazy: middleware imports classify

    @asynccontextmanager
    async def lifespan(app: Starlette):
        app.state.proxy = proxy or UpstreamProxy(settings.upstream)
        app.state.metrics = Metrics()
        app.state.slot = BusySlot(
            settings.busy.inference_max_duration_s,
            settings.clients,
            settings.busy.sticky_hold_s,
            metrics=app.state.metrics,
        )
        app.state.status = StatusTracker(settings, app.state.proxy, app.state.slot)
        app.state.status.start()
        started = time.monotonic()
        app.state.started_mono = started
        try:
            yield
        finally:
            app.state.slot.close()  # cancel hold/watchdog timers
            await app.state.status.stop()
            await app.state.proxy.aclose()

    def gateway_response(request: Request) -> Response:
        path = request.url.path.rstrip("/")
        if path not in ("/gateway/status", "/gateway/health"):
            return JSONResponse({"error": "not found"}, status_code=404)
        if request.method not in ("GET", "HEAD"):
            return JSONResponse({"error": "method not allowed"}, status_code=405, headers={"Allow": "GET, HEAD"})
        if path == "/gateway/health":
            return JSONResponse(
                {
                    "status": "ok",
                    "version": __version__,
                    "uptime_s": round(time.monotonic() - request.app.state.started_mono, 1),
                },
                headers={"Cache-Control": "no-store"},
            )
        cold = request.query_params.get("cold", "").lower()
        override = True if cold == "available" else False if cold == "unavailable" else None
        ip = getattr(request.state, "client_ip", None) or (request.client.host if request.client else None)
        state, body = request.app.state.status.view(override, ip)
        hdrs = {"X-Gateway-State": state.value, "Cache-Control": "no-store"}
        if body["busy_reason"]:
            hdrs["X-Gateway-Busy-Reason"] = body["busy_reason"]
        return JSONResponse(body, headers=hdrs)

    async def handle(request: Request) -> Response:
        path = request.url.path
        cls = classify(request.method, path)
        request.state.proxied = cls is not RouteClass.gateway

        if cls is RouteClass.gateway:
            # Gateway paths are never proxied; status/health read in-memory state only.
            return gateway_response(request)

        if cls is RouteClass.unknown:
            if settings.security.unknown_routes is UnknownRoutes.deny:
                logger.warning("denied unknown route %s %s", request.method, path)
                request.state.outcome = "not_found"
                request.state.proxied = False
                return JSONResponse({"error": "not found"}, status_code=404)
            logger.warning("proxying unknown route %s %s", request.method, path)

        # Allowlist / API key / admin blocking are done by SecurityMiddleware (outermost);
        #     the client IP is available as ``request.state.client_ip``.
        if cls is RouteClass.inference:
            slot: BusySlot = request.app.state.slot
            ip = getattr(request.state, "client_ip", None) or (request.client.host if request.client else "")
            lease = slot.try_acquire(ip, path, request_id=getattr(request.state, "request_id", None))
            if lease is None:
                reason = slot.busy_reason(ip) or "inference"
                snap = slot.snapshot()
                request.state.outcome = "rejected_busy"
                request.state.busy_reason = reason
                return busy_rejection(
                    path,
                    status=settings.busy.reject_status,
                    reason=reason,
                    retry_hint_ms=snap["retry_hint_ms"] or 45000,
                    should_retry_false=settings.busy.send_should_retry_false,
                )
            try:
                has_body = request.method in ("POST", "PUT", "PATCH")
                body = None
                if has_body:
                    try:
                        body = await BufferedBody.read(request)
                    except ClientDisconnect:
                        lease.release("disconnect")
                        return Response(status_code=499)
                    info = extract_model(path, body.data) if body.complete else ModelInfo()
                    lease.model, lease.stream = info.model, info.stream
                    request.state.model = info.model
                    tracker: StatusTracker = request.app.state.status
                    loaded = tracker.loaded_names()
                    decision = evaluate_swap(
                        settings.models.swap_policy,
                        settings.models.allowed,
                        info.model,
                        loaded,
                        body.complete,
                    )
                    if not decision.allowed:
                        lease.release("rejected_swap")  # not "ok": no sticky hold
                        request.state.outcome = "rejected_swap"
                        request.state.busy_reason = lease.reason
                        return swap_denied(
                            path,
                            state=tracker.state(ip).value,
                            detail=decision.detail,
                            requested_model=info.model,
                            loaded_model=loaded[0] if loaded else None,
                            status=settings.busy.reject_status,
                            should_retry_false=settings.busy.send_should_retry_false,
                        )
                    lease.reason = decision.reason
                    lease.previous_model = decision.previous_model
                    if decision.reason == "swapping":
                        slot.metrics.swaps += 1
                        logger.info("swap %s -> %s from %s", decision.previous_model, info.model, ip)

                def finished(outcome: str) -> None:
                    request.state.outcome = outcome
                    lease.release(outcome)

                def first_byte() -> None:
                    lease.reason = "inference"  # load finished (PLAN.md D4)

                # proxy.forward calls on_finish exactly once on every path
                return await request.app.state.proxy.forward(
                    request,
                    on_finish=finished,
                    body=body.stream() if body is not None else None,
                    on_first_byte=first_byte,
                )
            except BaseException:
                lease.release("error")  # idempotent safety net
                raise
        def finished_plain(outcome: str) -> None:
            request.state.outcome = outcome

        return await request.app.state.proxy.forward(request, on_finish=finished_plain)

    app = Starlette(
        routes=[Route("/", handle, methods=ALL_METHODS), Route("/{path:path}", handle, methods=ALL_METHODS)],
        middleware=[
            Middleware(AccessLogMiddleware, settings=settings),  # outermost: logs everything
            Middleware(SecurityMiddleware, settings=settings),
        ],
        lifespan=lifespan,
    )
    app.state.settings = settings
    return app
