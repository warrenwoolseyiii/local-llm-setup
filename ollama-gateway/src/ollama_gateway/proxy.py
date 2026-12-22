"""Streaming reverse proxy to Ollama (httpx).

Request and response bodies are streamed without buffering. Response bytes are
forwarded with ``aiter_raw`` so NDJSON / SSE framing and content-encoding are
untouched.

``forward(..., on_finish=cb)`` calls ``cb(outcome)`` exactly once from a ``finally``
after the upstream stream is closed. Outcomes: ``ok``, ``disconnect``, ``timeout``,
``error``. M4 hooks the slot release here.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Callable
from urllib.parse import urlsplit

import anyio
import httpx
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response, StreamingResponse

from ollama_gateway.config import UpstreamConfig
from ollama_gateway.errors import upstream_timeout, upstream_unavailable

logger = logging.getLogger("ollama_gateway.proxy")

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

FinishCallback = Callable[[str], None]


def _extra_hop_headers(headers: list[tuple[str, str]]) -> set[str]:
    extra: set[str] = set()
    for k, v in headers:
        if k.lower() == "connection":
            extra.update(t.strip().lower() for t in v.split(",") if t.strip())
    return extra


def filter_request_headers(
    headers: list[tuple[str, str]], upstream_host: str, forward_auth: bool
) -> list[tuple[str, str]]:
    """Strip hop-by-hop headers, rewrite Host, drop Authorization unless forward_auth."""
    drop = HOP_BY_HOP | _extra_hop_headers(headers) | {"host"}
    if not forward_auth:
        drop = drop | {"authorization"}
    out = [(k, v) for k, v in headers if k.lower() not in drop]
    out.append(("host", upstream_host))
    return out


def filter_response_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    drop = HOP_BY_HOP | _extra_hop_headers(headers)
    return [(k, v) for k, v in headers if k.lower() not in drop]


class UpstreamProxy:
    def __init__(self, cfg: UpstreamConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.base_url = cfg.base_url
        self.upstream_host = urlsplit(cfg.base_url).netloc
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=cfg.connect_timeout_s,
                read=cfg.read_timeout_s,
                write=cfg.write_timeout_s,
                pool=cfg.connect_timeout_s,
            ),
            follow_redirects=False,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    def _build_request(self, request: Request, body: AsyncIterator[bytes] | None = None) -> httpx.Request:
        raw_path = request.scope.get("raw_path") or request.url.path.encode()
        url = self.base_url + raw_path.decode("latin-1")
        if request.url.query:
            url += "?" + request.url.query
        headers = filter_request_headers(
            [(k.decode("latin-1"), v.decode("latin-1")) for k, v in request.scope["headers"]],
            self.upstream_host,
            self.cfg.forward_auth,
        )
        names = {k.lower() for k, _ in headers}
        has_body = "content-length" in names or "transfer-encoding" in {
            k.decode("latin-1").lower() for k, _ in request.scope["headers"]
        }
        content = (body if body is not None else request.stream()) if has_body else None
        return self.client.build_request(request.method, url, headers=headers, content=content)

    async def forward(
        self,
        request: Request,
        on_finish: FinishCallback | None = None,
        body: AsyncIterator[bytes] | None = None,
        on_first_byte: Callable[[], None] | None = None,
    ) -> Response:
        """Forward ``request`` upstream and stream the answer back.

        ``on_finish`` is called exactly once, whether the request fails before
        streaming starts or the stream ends (normally, by error, or by disconnect).
        """
        path = request.url.path
        started = time.monotonic()
        done = False

        def finish(outcome: str) -> None:
            nonlocal done
            if done:
                return
            done = True
            logger.debug(
                "%s %s -> %s (%.0f ms)", request.method, path, outcome, (time.monotonic() - started) * 1000
            )
            if on_finish is not None:
                on_finish(outcome)

        try:
            upstream = await self.client.send(self._build_request(request, body), stream=True)
            if on_first_byte is not None:  # response headers arrived: the model is loaded
                try:
                    on_first_byte()
                except Exception:
                    logger.exception("on_first_byte failed")
        except ClientDisconnect:
            finish("disconnect")
            return Response(status_code=499)
        except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as exc:
            logger.warning("upstream timeout on %s %s: %r", request.method, path, exc)
            finish("timeout")
            return upstream_timeout(path)
        except httpx.HTTPError as exc:
            logger.warning("upstream unreachable on %s %s: %r", request.method, path, exc)
            finish("error")
            return upstream_unavailable(path, type(exc).__name__)
        except BaseException:
            finish("disconnect")
            raise

        async def body() -> AsyncIterator[bytes]:
            outcome = "ok"
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            except httpx.TimeoutException as exc:
                outcome = "timeout"
                logger.warning("upstream read timeout mid-stream on %s: %r", path, exc)
                raise
            except httpx.HTTPError as exc:
                outcome = "error"
                logger.warning("upstream error mid-stream on %s: %r", path, exc)
                raise
            except BaseException:
                # Cancelled by Starlette on client disconnect (or generator closed).
                outcome = "disconnect"
                raise
            finally:
                # Closing the httpx stream drops the TCP connection, so Ollama stops
                # generating. Shield: on disconnect this runs inside a cancelled scope.
                try:
                    with anyio.CancelScope(shield=True):
                        await upstream.aclose()
                finally:
                    finish(outcome)

        response = StreamingResponse(body(), status_code=upstream.status_code)
        response.raw_headers = [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in filter_response_headers(list(upstream.headers.multi_items()))
        ]
        return response
