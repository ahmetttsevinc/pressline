"""Live feed: ``/ws/live?machine=PRESS01`` pushes the ingest pipeline's NOTIFY summaries.

Data path: the pipeline commits ``pg_notify('pressline_live', summary)``; the
web process's single ``PgListener`` receives it and ``LiveHub.pump`` fans it
out to every connected client watching that machine. Messages are
``LiveRevolutionSummary`` objects (``pressline.ingest.live``) plus a
``{"type": "heartbeat", "ts": ...}`` every ``web.websocket_heartbeat_seconds``,
which also keeps idle connections open through Cloudflare.

Ingest is never slowed down by a browser: every client has a bounded queue,
and a client whose queue is full is disconnected (close code 1013, "try again
later"); ``live.js`` reconnects and reloads the current state over HTTP.

The handshake requires a logged-in session and an ``Origin`` matching the
request's host or ``public_url`` (browsers send cookies with cross-site
WebSocket handshakes, so the Origin check is what stops cross-site WebSocket
hijacking). Failures close the socket with 1008 (policy violation) before it
is accepted.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from starlette.datastructures import Headers

from pressline.api.security import session_user_id
from pressline.api.state import get_state
from pressline.domain.errors import AuthenticationError
from pressline.logging import get_logger

DEFAULT_CLIENT_QUEUE_SIZE: Final = 100
CLOSE_TRY_AGAIN_LATER: Final = 1013
_MACHINE_CODE: Final = re.compile(r"[A-Za-z0-9_.-]{1,32}")
_DEFAULT_PORTS: Final = {"http": 80, "https": 443, "ws": 80, "wss": 443}

_log = get_logger(__name__)
router = APIRouter()


@dataclass(eq=False, slots=True)
class LiveClient:
    """One connected WebSocket: the machine it watches and its bounded outbox."""

    machine_code: str
    queue: asyncio.Queue[Mapping[str, Any]]
    dropped: asyncio.Event = field(default_factory=asyncio.Event)
    """Set when the client fell too far behind and must be disconnected."""


class LiveHub:
    """Fans live payloads out to the subscribed clients of their machine."""

    def __init__(self, *, client_queue_size: int = DEFAULT_CLIENT_QUEUE_SIZE) -> None:
        self._queue_size = client_queue_size
        self._clients: set[LiveClient] = set()

    @property
    def client_count(self) -> int:
        """Number of subscribed clients."""
        return len(self._clients)

    def subscribe(self, machine_code: str) -> LiveClient:
        """Register a client for ``machine_code`` and return its handle."""
        client = LiveClient(machine_code, asyncio.Queue(maxsize=self._queue_size))
        self._clients.add(client)
        return client

    def unsubscribe(self, client: LiveClient) -> None:
        """Forget ``client`` (idempotent)."""
        self._clients.discard(client)

    def publish(self, payload: Mapping[str, Any]) -> None:
        """Queue ``payload`` for every client of its machine; drop clients that are full.

        Never blocks and never raises for a slow client.
        """
        machine_code = payload.get("machine_code")
        for client in list(self._clients):
            if client.machine_code != machine_code:
                continue
            try:
                client.queue.put_nowait(payload)
            except asyncio.QueueFull:
                _log.warning("live_client_dropped", machine_code=machine_code)
                self.unsubscribe(client)
                client.dropped.set()

    async def pump(self, payloads: AsyncIterator[Mapping[str, Any]]) -> None:
        """Publish every payload of ``payloads`` (the ``PgListener``) until it ends."""
        async for payload in payloads:
            self.publish(payload)


def origin_allowed(headers: Headers, *, scheme: str, public_url: str) -> bool:
    """Whether the handshake's ``Origin`` is this host (as requested) or ``public_url``."""
    origin = _origin_key(headers.get("origin", ""))
    if origin is None:
        return False
    host = headers.get("host", "")
    http_scheme = "https" if scheme in ("wss", "https") else "http"
    allowed = {_origin_key(f"{http_scheme}://{host}"), _origin_key(public_url)}
    return origin in allowed


def _origin_key(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname:
        return None
    scheme = parts.scheme.lower()
    return scheme, parts.hostname.lower(), port or _DEFAULT_PORTS.get(scheme, 0)


@router.websocket("/ws/live")
async def live_feed(websocket: WebSocket) -> None:
    """Stream live summaries of one machine to a logged-in browser."""
    state = get_state(websocket)
    machine_code = websocket.query_params.get("machine", state.settings.simulator.machine_code)
    if not _MACHINE_CODE.fullmatch(machine_code):
        await websocket.close(status.WS_1008_POLICY_VIOLATION, "invalid machine code")
        return
    if not origin_allowed(
        websocket.headers, scheme=websocket.url.scheme, public_url=state.settings.public_url
    ):
        await websocket.close(status.WS_1008_POLICY_VIOLATION, "origin not allowed")
        return
    user_id = session_user_id(websocket.session)
    try:
        if user_id is None:
            raise AuthenticationError("not logged in")
        await state.services.auth.get_active_user(user_id)
    except AuthenticationError:
        await websocket.close(status.WS_1008_POLICY_VIOLATION, "login required")
        return

    await websocket.accept()
    client = state.hub.subscribe(machine_code)
    heartbeat = state.settings.web.websocket_heartbeat_seconds
    try:
        await _serve(websocket, client, heartbeat, now=lambda: state.clock.now().isoformat())
    finally:
        state.hub.unsubscribe(client)


Timestamp = Callable[[], str]


async def _serve(
    websocket: WebSocket, client: LiveClient, heartbeat: float, *, now: Timestamp
) -> None:
    """Send until the client leaves, falls behind or the connection breaks."""
    sender = asyncio.create_task(_send_loop(websocket, client, heartbeat, now))
    receiver = asyncio.create_task(_drain_incoming(websocket))
    dropped = asyncio.create_task(client.dropped.wait())
    try:
        done, _ = await asyncio.wait(
            {sender, receiver, dropped}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        for task in (sender, receiver, dropped):
            task.cancel()
        for task in (sender, receiver, dropped):
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await task
    if dropped in done:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await websocket.close(CLOSE_TRY_AGAIN_LATER, "client too slow")


async def _send_loop(
    websocket: WebSocket, client: LiveClient, heartbeat: float, now: Timestamp
) -> None:
    while True:
        try:
            async with asyncio.timeout(heartbeat):
                payload = await client.queue.get()
        except TimeoutError:
            await websocket.send_json({"type": "heartbeat", "ts": now()})
            continue
        await websocket.send_json(payload)


async def _drain_incoming(websocket: WebSocket) -> None:
    """Read (and ignore) client messages; returns when the client disconnects."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
