"""In-process fake Ollama (Starlette) plus a threaded uvicorn runner for real-socket tests."""

from __future__ import annotations

import asyncio
import socket
import threading
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route


class FakeOllama:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.chunks = 5
        self.delay = 0.2
        self.first_delay = 0.0  # sleep before the first byte (headers too)
        self.fail_after: int | None = None  # abort the connection after N chunks
        self.ps_models: list[str] = []  # loaded model names reported by /api/ps
        self.ps_hang = False
        self.ps_calls = 0  # /api/ps is not recorded in ``requests`` (status poller noise)
        self.disconnected = threading.Event()
        self.finished_at: float | None = None
        self.app = Starlette(
            routes=[
                Route("/", self.root, methods=["GET", "HEAD"]),
                Route("/api/tags", self.tags),
                Route("/api/ps", self.ps),
                Route("/api/show", self.echo, methods=["POST"]),
                Route("/api/chat", self.stream, methods=["POST"]),
                Route("/api/generate", self.stream, methods=["POST"]),
                Route("/api/embed", self.echo, methods=["POST"]),
                Route("/api/embeddings", self.echo, methods=["POST"]),
                Route("/v1/embeddings", self.echo, methods=["POST"]),
                Route("/v1/completions", self.sse, methods=["POST"]),
                Route("/v1/chat/completions", self.sse, methods=["POST"]),
                Route("/odd/route", self.tags),
            ]
        )

    async def _record(self, request: Request) -> bytes:
        body = await request.body()
        self.requests.append(
            {"method": request.method, "path": request.url.path, "headers": dict(request.headers), "body": body}
        )
        return body

    async def root(self, request: Request) -> Response:
        await self._record(request)
        return Response("Ollama is running", media_type="text/plain")

    async def tags(self, request: Request) -> Response:
        await self._record(request)
        return JSONResponse({"models": [{"name": "m:latest"}]}, headers={"X-Upstream": "yes"})

    async def ps(self, request: Request) -> Response:
        self.ps_calls += 1
        if self.ps_hang:
            await asyncio.sleep(30)
        return JSONResponse(
            {
                "models": [
                    {"name": n, "model": n, "size_vram": 1000, "expires_at": "2026-12-15T22:40:00Z"}
                    for n in self.ps_models
                ]
            }
        )

    async def echo(self, request: Request) -> Response:
        body = await self._record(request)
        return Response(body, status_code=201, media_type="application/json")

    async def _gen(self, fmt):
        self.finished_at = None
        self.disconnected.clear()
        try:
            for i in range(self.chunks):
                if self.fail_after is not None and i >= self.fail_after:
                    raise RuntimeError("fake upstream failure")
                yield fmt(i)
                await asyncio.sleep(self.delay)
            yield fmt(None)
            self.finished_at = time.monotonic()
        except asyncio.CancelledError:
            self.disconnected.set()
            raise

    async def stream(self, request: Request) -> Response:
        await self._record(request)
        if self.first_delay:
            await asyncio.sleep(self.first_delay)
        return StreamingResponse(
            self._gen(lambda i: b'{"done":true}\n' if i is None else b'{"response":"t%d"}\n' % i),
            media_type="application/x-ndjson",
        )

    async def sse(self, request: Request) -> Response:
        await self._record(request)
        return StreamingResponse(
            self._gen(lambda i: b"data: [DONE]\n\n" if i is None else b'data: {"i":%d}\n\n' % i),
            media_type="text/event-stream",
        )


class ServerThread:
    """Run an ASGI app on an ephemeral 127.0.0.1 port in a background thread."""

    def __init__(self, app) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning", http="h11", lifespan="on"))
        self.thread = threading.Thread(target=lambda: self.server.run([self.sock]), daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "ServerThread":
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.02)
        assert self.server.started, "server failed to start"
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.sock.close()
