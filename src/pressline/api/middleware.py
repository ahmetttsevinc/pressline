"""Pure ASGI middleware: request context and access log, security headers, body size limit.

Order in the stack (outermost first), as installed by ``install_middleware``:

1. ``SecurityHeadersMiddleware``: adds the headers to every response,
   including the ones produced by the middleware below it.
2. ``RequestContextMiddleware``: request id, structlog context, access log,
   and the last line of defence that turns an unexpected exception into a 500
   problem (so the response still carries the request id and the headers).
3. ``BodySizeLimitMiddleware``: rejects oversized request bodies with 413.
4. ``SessionMiddleware`` (``security.add_session_middleware``).

They are pure ASGI classes rather than ``BaseHTTPMiddleware`` so they neither
buffer responses nor interfere with WebSockets and streaming.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Final

import structlog
from fastapi import FastAPI
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pressline.api.problems import ContentTooLargeError, problem_for, render_problem
from pressline.api.security import add_session_middleware, client_ip_from_scope
from pressline.config import Settings
from pressline.logging import get_logger

REQUEST_ID_HEADER: Final = "X-Request-ID"
_REQUEST_ID_PATTERN: Final = re.compile(r"[A-Za-z0-9._-]{1,128}")
_PROBE_PATHS: Final = frozenset({"/healthz", "/readyz"})
"""Polled every few seconds by Docker and the deploy script: logged at debug level only."""

CONTENT_SECURITY_POLICY: Final = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "img-src 'self' data:",
        # CSP Level 3: 'self' also covers ws:/wss: to the page's own host.
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
"""No inline scripts, no third-party origins (all assets are vendored)."""

DEFAULT_MAX_BODY_BYTES: Final = 2 * 1024 * 1024
"""Limit for every non-multipart body; 100 revolutions of 100 stations fit easily."""
MULTIPART_OVERHEAD_BYTES: Final = 64 * 1024
"""Allowance for multipart boundaries and form fields on top of the file size limit."""

_log = get_logger("pressline.access")


def install_middleware(app: FastAPI, settings: Settings) -> None:
    """Install the stack described in the module docstring (``add_middleware`` prepends)."""
    add_session_middleware(app, settings)
    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=DEFAULT_MAX_BODY_BYTES,
        max_multipart_bytes=settings.web.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
    )
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.web.session_cookie_secure)


def _request_id(scope: Scope) -> str:
    supplied = Headers(scope=scope).get(REQUEST_ID_HEADER, "")
    return supplied if _REQUEST_ID_PATTERN.fullmatch(supplied) else uuid.uuid4().hex


class RequestContextMiddleware:
    """Request id (accepted from ``X-Request-ID`` if well-formed), log context, access log.

    The id is bound to the structlog context for every log line of the
    request, stored in ``request.state.request_id`` and echoed in the
    response header.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        request_id = _request_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id
        with structlog.contextvars.bound_contextvars(request_id=request_id):
            if scope["type"] == "websocket":
                await self.app(scope, receive, send)
                return
            await self._handle_http(scope, receive, send, request_id)

    async def _handle_http(
        self, scope: Scope, receive: Receive, send: Send, request_id: str
    ) -> None:
        started = time.perf_counter()
        status: int | None = None

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            _log.exception("unhandled_exception", path=scope["path"])
            if status is not None:
                raise  # the response has started; nothing sensible can be sent any more
            request = Request(scope, receive)
            problem = problem_for(exc).with_instance(request.url.path)
            response = await render_problem(request, problem)
            await response(scope, receive, send_with_id)
        finally:
            log = _log.debug if scope["path"] in _PROBE_PATHS else _log.info
            log(
                "http_request",
                method=scope["method"],
                path=scope["path"],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                client=client_ip_from_scope(scope),
            )


class SecurityHeadersMiddleware:
    """Adds CSP and the other browser hardening headers to every HTTP response.

    ``Cache-Control: no-store`` is set unless the response chose its own
    caching or the path is a static asset: pages and API responses may
    contain data of the logged-in user and must not be kept by the browser or
    an intermediate cache.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        hsts: bool = False,
        cacheable_prefixes: tuple[str, ...] = ("/static/",),
    ) -> None:
        self.app = app
        self._cacheable_prefixes = cacheable_prefixes
        self._headers = {
            "Content-Security-Policy": CONTENT_SECURITY_POLICY,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin",
            "Cross-Origin-Opener-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
        }
        if hsts:
            self._headers["Strict-Transport-Security"] = "max-age=31536000"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cacheable = scope["path"].startswith(self._cacheable_prefixes)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self._headers.items():
                    headers.setdefault(name, value)
                if not cacheable:
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        await self.app(scope, receive, send_with_headers)


class BodySizeLimitMiddleware:
    """Rejects request bodies above a limit with a 413 problem, while they are read.

    Multipart bodies (file uploads) get ``max_multipart_bytes``, every other
    body ``max_bytes``. A declared ``Content-Length`` above the limit is
    rejected before the application runs; otherwise the bytes are counted as
    the application reads them and ``ContentTooLargeError`` is raised the
    moment the limit is crossed, so an oversized upload is never buffered
    completely. (FastAPI's own ``max_body_size`` answers in plain text from
    outside this stack, hence a middleware of our own.)
    """

    def __init__(self, app: ASGIApp, *, max_bytes: int, max_multipart_bytes: int) -> None:
        self.app = app
        self._max_bytes = max_bytes
        self._max_multipart_bytes = max_multipart_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        is_multipart = headers.get("content-type", "").lower().startswith("multipart/form-data")
        limit = self._max_multipart_bytes if is_multipart else self._max_bytes
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            request = Request(scope, receive)
            problem = problem_for(ContentTooLargeError(limit)).with_instance(request.url.path)
            await (await render_problem(request, problem))(scope, receive, send)
            return
        received = 0

        async def receive_limited() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise ContentTooLargeError(limit)
            return message

        await self.app(scope, receive_limited, send)
