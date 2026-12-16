"""Security middleware (M3): client IP, allowlist, admin-route blocking, optional API key.

Pure ASGI so it runs before any body is read. Order of checks for every HTTP request
(including ``/gateway/*``):

1. client IP allowlist           -> 403
2. API key (if configured)       -> 401
3. admin route + not in admin_allowlist -> 403

The resolved client IP is stored as ``scope["state"]["client_ip"]`` (a ``str``), i.e.
``request.state.client_ip``; use :func:`get_client_ip`.
"""

from __future__ import annotations

import hmac
import logging

from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from ollama_gateway.config import Settings
from ollama_gateway.errors import forbidden, unauthorized
from ollama_gateway.netutil import ip_in_networks, parse_networks, resolve_client_ip
from ollama_gateway.routes import RouteClass, classify

logger = logging.getLogger("ollama_gateway.security")


def get_client_ip(conn: HTTPConnection) -> str | None:
    """Client IP resolved by :class:`SecurityMiddleware` (None if unresolvable)."""
    return conn.scope.get("state", {}).get("client_ip")


def _extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


class SecurityMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        sec = settings.security
        self.allowlist = parse_networks(sec.allowlist)
        self.admin_allowlist = parse_networks(sec.admin_allowlist)
        self.trusted_proxies = parse_networks(sec.trusted_proxies)
        self.api_keys = [k.encode() for k in sec.api_keys if k]

    def _key_ok(self, token: str | None) -> bool:
        if token is None:
            return False
        tb = token.encode()
        ok = False
        for key in self.api_keys:  # no early exit: constant-ish time across keys
            ok |= hmac.compare_digest(tb, key)
        return ok

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        client = scope.get("client")
        peer = client[0] if client else None
        ip = resolve_client_ip(peer, headers, self.trusted_proxies)
        ip_str = str(ip) if ip is not None else None
        scope.setdefault("state", {})["client_ip"] = ip_str

        method = scope.get("method", "GET")
        path = scope["path"]

        denial = None
        if not ip_in_networks(ip, self.allowlist):
            logger.warning("denied %s %s from %s: not in allowlist (peer=%s)", method, path, ip_str, peer)
            denial = forbidden(path, ip_str)
            scope["state"]["outcome"] = "forbidden"
        elif self.api_keys and not self._key_ok(_extract_bearer(headers.get("authorization"))):
            logger.warning("denied %s %s from %s: missing or invalid API key", method, path, ip_str)
            denial = unauthorized(path, ip_str)
            scope["state"]["outcome"] = "unauthorized"
        elif classify(method, path) is RouteClass.admin and not ip_in_networks(ip, self.admin_allowlist):
            logger.warning("denied %s %s from %s: admin route, not in admin_allowlist", method, path, ip_str)
            denial = forbidden(path, ip_str)
            scope["state"]["outcome"] = "forbidden"

        if denial is None:
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await denial(scope, receive, send)
