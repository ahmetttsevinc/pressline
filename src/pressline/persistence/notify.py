"""PostgreSQL ``LISTEN`` / ``NOTIFY``: the only event channel of PressLine.

``PgEventPublisher`` queues a notification inside the unit of work's
transaction, so PostgreSQL delivers it on commit and drops it on rollback.
``PgListener`` keeps one dedicated asyncpg connection ``LISTEN``ing on a
channel and hands decoded payloads to a consumer (the web service's WebSocket
broadcaster).

Delivery is at-most-once: notifications sent while the listener is
reconnecting are lost. That is acceptable for a live view, which clients
complete from the REST API after (re)connecting.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Final

import asyncpg  # type: ignore[import-untyped]  # asyncpg ships without type hints
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.logging import get_logger

MAX_PAYLOAD_BYTES: Final = 8000
"""PostgreSQL's limit for a NOTIFY payload (default build). Payloads must stay below it."""

_log = get_logger(__name__)


class NotifyPayloadTooLargeError(ValueError):
    """A NOTIFY payload would exceed PostgreSQL's size limit."""


def encode_payload(payload: Mapping[str, Any]) -> str:
    """Encode ``payload`` as compact JSON and enforce the NOTIFY size limit."""
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    size = len(data.encode("utf-8"))
    if size >= MAX_PAYLOAD_BYTES:
        raise NotifyPayloadTooLargeError(
            f"NOTIFY payload is {size} bytes, it must stay below {MAX_PAYLOAD_BYTES}; "
            "send a compact summary instead of raw rows"
        )
    return data


class PgEventPublisher:
    """``EventPublisher`` that calls ``pg_notify`` in the session's transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def publish(self, channel: str, payload: Mapping[str, Any]) -> None:
        """Queue ``payload`` for ``channel``; PostgreSQL delivers it on commit."""
        await self._session.execute(select(func.pg_notify(channel, encode_payload(payload))))


_STOP: Final = object()
_CONNECTION_ERRORS: Final = (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, TimeoutError)


class PgListener:
    """A reconnecting ``LISTEN`` client on a dedicated asyncpg connection.

    Usage::

        listener = PgListener(dsn, LIVE_CHANNEL)
        await listener.start()
        async for payload in listener.payloads():   # ends after stop()
            ...
        await listener.stop()

    It is meant for a single consumer (the web service's broadcaster, which fans
    out to WebSockets): each payload is yielded once. Payloads are buffered in a
    bounded queue; a consumer that falls behind loses the oldest payloads
    (logged) and never blocks the connection. A stopped listener cannot be
    restarted; create a new one.

    ``dsn`` is a plain asyncpg DSN (``postgresql://``); see ``db.asyncpg_dsn``.
    """

    def __init__(
        self,
        dsn: str,
        channel: str,
        *,
        queue_size: int = 1000,
        reconnect_initial_delay: float = 0.5,
        reconnect_max_delay: float = 10.0,
        health_check_interval: float = 15.0,
        application_name: str = "pressline-listener",
    ) -> None:
        self._dsn = dsn
        self._channel = channel
        self._queue: asyncio.Queue[object] = asyncio.Queue(maxsize=queue_size)
        self._initial_delay = reconnect_initial_delay
        self._max_delay = reconnect_max_delay
        self._health_check_interval = health_check_interval
        self._application_name = application_name
        self._connected = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    @property
    def is_connected(self) -> bool:
        """Whether the listener currently holds a connection that is ``LISTEN``ing."""
        return self._connected.is_set()

    async def wait_connected(self) -> None:
        """Wait until the listener is ``LISTEN``ing; wrap in ``asyncio.timeout`` to bound it."""
        await self._connected.wait()

    async def start(self) -> None:
        """Start the background connection loop. Returns immediately."""
        if self._task is not None or self._stopped:
            raise RuntimeError("a listener can only be started once")
        self._task = asyncio.create_task(self._run(), name=f"pg-listener:{self._channel}")

    async def stop(self) -> None:
        """Close the connection and end the ``payloads()`` iteration."""
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._offer(_STOP)

    async def payloads(self) -> AsyncIterator[dict[str, Any]]:
        """Yield decoded payloads until ``stop()`` is called."""
        while True:
            item = await self._queue.get()
            if item is _STOP:
                return
            if isinstance(item, dict):
                yield item

    async def _run(self) -> None:
        delay = self._initial_delay
        while True:
            try:
                connection = await asyncpg.connect(
                    self._dsn, server_settings={"application_name": self._application_name}
                )
            except _CONNECTION_ERRORS as exc:
                _log.warning("listener_connect_failed", channel=self._channel, error=str(exc))
            else:
                delay = self._initial_delay
                try:
                    await self._listen_until_lost(connection)
                except _CONNECTION_ERRORS as exc:
                    _log.warning("listener_failed", channel=self._channel, error=str(exc))
                finally:
                    self._connected.clear()
                    await self._close(connection)
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._max_delay)

    async def _listen_until_lost(self, connection: asyncpg.Connection) -> None:
        lost = asyncio.Event()
        connection.add_termination_listener(lambda _conn: lost.set())
        await connection.add_listener(self._channel, self._on_notification)
        self._connected.set()
        _log.info("listener_connected", channel=self._channel)
        while not lost.is_set():
            try:
                async with asyncio.timeout(self._health_check_interval):
                    await lost.wait()
            except TimeoutError:
                # No termination callback is fired for a silently dead peer
                # (network partition); a cheap query detects it.
                if not await self._is_alive(connection):
                    break
        _log.warning("listener_connection_lost", channel=self._channel)

    async def _is_alive(self, connection: asyncpg.Connection) -> bool:
        try:
            async with asyncio.timeout(self._health_check_interval):
                await connection.fetchval("SELECT 1")
        except _CONNECTION_ERRORS:
            return False
        return True

    @staticmethod
    async def _close(connection: asyncpg.Connection) -> None:
        if connection.is_closed():
            return
        try:
            async with asyncio.timeout(2.0):
                await connection.close()
        except _CONNECTION_ERRORS:
            connection.terminate()

    def _on_notification(
        self, _connection: object, _pid: int, _channel: str, payload: object
    ) -> None:
        try:
            decoded = json.loads(str(payload))
        except json.JSONDecodeError:
            _log.warning("listener_payload_not_json", channel=self._channel)
            return
        if not isinstance(decoded, dict):
            _log.warning("listener_payload_not_object", channel=self._channel)
            return
        self._offer(decoded)

    def _offer(self, item: object) -> None:
        if self._queue.full():
            self._queue.get_nowait()
            _log.warning("listener_queue_overflow", channel=self._channel)
        self._queue.put_nowait(item)
