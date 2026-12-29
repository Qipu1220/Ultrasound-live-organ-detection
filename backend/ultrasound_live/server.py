"""HTTP and WebSocket API, the login, and the built React page."""

import asyncio
import hmac
import logging
import secrets
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, IPvAnyAddress
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import is_loopback
from .service import Service

log = logging.getLogger(__name__)

PAGE = Path(__file__).resolve().parents[2] / "frontend" / "dist"
COOKIE = "liveview_session"
MAX_BODY = 4096
SEND_TIMEOUT = 5
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; frame-ancestors 'none'",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


class Guard:
    """Rejects requests made by other websites, and adds the security headers.

    Without a password only loopback Host names are accepted, which stops other websites from
    reaching the page through DNS rebinding.
    """

    def __init__(self, app: ASGIApp, loopback_only: bool) -> None:
        self.app, self.loopback_only = app, loopback_only

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(SECURITY_HEADERS)
            await send(message)

        if status := self._reject(scope):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})  # Sent as HTTP 403.
            return await Response(status_code=status)(scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)

    def _reject(self, scope: Scope) -> int:
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if self.loopback_only and not is_loopback(urlsplit(f"//{host}").hostname or ""):
            return 403
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return 0
        origin = headers.get("origin")
        same_host = origin is None or urlsplit(origin).netloc.lower() == host.lower()
        if not same_host or headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
            return 403
        if scope["type"] == "http":
            length = headers.get("content-length", "0")
            if "transfer-encoding" in headers or not length.isdecimal() or int(length) > MAX_BODY:
                return 413
        return 0


class ConnectBody(BaseModel):
    ip: IPvAnyAddress
    port: int = Field(ge=1, le=65535)


class ModelBody(BaseModel):
    model: Literal["organs", "gallbladder_lld", "gallbladder_supine"]


class LoginBody(BaseModel):
    password: str


def create_app(service: Service, password: str = "", page: Path = PAGE) -> FastAPI:
    session = secrets.token_urlsafe(32)
    login_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        service.start()
        yield
        await service.close()

    app = FastAPI(title="Ultrasound Live", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard, loopback_only=not password)

    def authorized(cookies: dict[str, str]) -> bool:
        return not password or hmac.compare_digest(cookies.get(COOKIE, "").encode(), session.encode())

    def require_login(request: Request) -> None:
        if not authorized(request.cookies):
            raise HTTPException(401, "sign in first")

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        fields = ", ".join(sorted({str(item["loc"][-1]) for item in error.errors()}))
        return JSONResponse({"detail": f"invalid request: {fields}"}, 400)

    @app.get("/healthz")
    async def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/api/session")
    async def get_session(request: Request) -> dict[str, bool]:
        return {"authenticated": authorized(request.cookies)}

    @app.post("/api/login", status_code=204)
    async def login(body: LoginBody, response: Response) -> None:
        if not password or not hmac.compare_digest(body.password.encode(), password.encode()):
            # One failed attempt per second across all clients.
            async with login_lock:
                await asyncio.sleep(1)
            raise HTTPException(401, "wrong password")
        response.set_cookie(COOKIE, session, httponly=True, samesite="strict")

    @app.post("/api/connect", status_code=204, dependencies=[Depends(require_login)])
    async def connect(body: ConnectBody) -> None:
        await service.connect(str(body.ip), body.port)

    @app.post("/api/disconnect", status_code=204, dependencies=[Depends(require_login)])
    async def disconnect() -> None:
        await service.disconnect()

    @app.post("/api/model", status_code=204, dependencies=[Depends(require_login)])
    async def select_model(body: ModelBody) -> None:
        service.select_model(body.model)

    @app.websocket("/ws")
    async def stream(socket: WebSocket) -> None:
        """Frames as binary messages, state and detections as JSON."""
        if not authorized(socket.cookies):
            return await socket.close(1008)
        await socket.accept()
        box = service.hub.subscribe()
        box.put("state", service.state_message())
        if service.hub.latest:
            box.put("frame", service.hub.latest)

        async def write() -> None:
            while True:
                kind, item = await box.get()
                with anyio.fail_after(SEND_TIMEOUT):
                    if kind == "frame":
                        await socket.send_bytes(item.binary())
                    else:
                        await socket.send_text(item)

        async def read() -> None:
            while True:  # Viewers send nothing; this notices when they leave.
                await socket.receive_text()

        async def until_closed(run: Callable[[], Awaitable[None]]) -> None:
            try:
                await run()
            except (WebSocketDisconnect, TimeoutError, RuntimeError) as error:  # RuntimeError: already closed.
                log.debug("viewer closed: %r", error)
            group.cancel_scope.cancel()

        try:
            async with anyio.create_task_group() as group:
                group.start_soon(until_closed, write)
                group.start_soon(until_closed, read)
        finally:
            service.hub.unsubscribe(box)

    if (page / "index.html").exists():
        app.mount("/", StaticFiles(directory=page, html=True))
    else:

        @app.get("/")
        async def missing() -> PlainTextResponse:
            return PlainTextResponse("The page is not built. Run: make setup", 503)

    return app
