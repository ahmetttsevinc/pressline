"""OPC UA data source: subscribes to a press and yields every published revolution.

The press publishes the newest revolution under ``<node_root>/LastRevolution``
and writes ``RevolutionId`` last (the "commit marker"). The adapter therefore
subscribes to ``RevolutionId`` only and, on every change, reads the id together
with all sibling nodes in one batched Read request. The id from that read, not
the one from the notification, is authoritative: values and id come from the
same server snapshot.

Connection handling: the adapter owns one background task that connects,
subscribes and reads until the connection is lost, then reconnects with
exponential backoff (``adapters.backoff``). Every state change is logged. A
lost connection never surfaces in ``revolutions()``; the iterator simply
resumes once the server is back. Records travel through a bounded queue; if the
consumer falls behind, the reader waits (backpressure) and revolutions
overwritten on the server meanwhile show up as a ``DATA_GAP`` in the pipeline.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final

from asyncua import ua
from asyncua.client.client import Client
from asyncua.common.node import Node
from asyncua.ua.uaerrors import UaError

from pressline.adapters.backoff import DEFAULT_INITIAL_S, DEFAULT_MAXIMUM_S, ExponentialBackoff
from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement
from pressline.logging import get_logger

DEFAULT_NAMESPACE_URI: Final = "urn:pressline:simulator"
DEFAULT_SAMPLING_INTERVAL_MS: Final = 100.0
SNAPSHOT_NODES: Final = (
    "LastRevolution.RevolutionId",
    "LastRevolution.Timestamp",
    "TurretSpeedRpm",
    "LastRevolution.PreForceKn",
    "LastRevolution.MainForceKn",
    "LastRevolution.EjectionForceN",
    "LastRevolution.WeightMg",
)
"""Nodes read per revolution, relative to the node root, in snapshot order."""

_log = get_logger(__name__)


class ConnectionState(StrEnum):
    """Connection state of an ``OpcUaAdapter``; every transition is logged."""

    STOPPED = "stopped"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"


class SnapshotError(ValueError):
    """A read snapshot cannot be turned into a revolution (wrong types or array lengths)."""


@dataclass(frozen=True, slots=True)
class RevolutionSnapshot:
    """The values of one batched read of the ``LastRevolution`` nodes."""

    revolution_id: int
    ts: datetime
    turret_speed_rpm: float
    pre_force_kn: Sequence[float]
    main_force_kn: Sequence[float]
    ejection_force_n: Sequence[float]
    weight_mg: Sequence[float]

    @classmethod
    def from_values(cls, values: Sequence[Any]) -> RevolutionSnapshot:
        """Build from values in ``SNAPSHOT_NODES`` order; ``SnapshotError`` if malformed."""
        if len(values) != len(SNAPSHOT_NODES):
            raise SnapshotError(f"expected {len(SNAPSHOT_NODES)} values, got {len(values)}")
        revolution_id, ts, rpm, *arrays = values
        if not isinstance(revolution_id, int) or not isinstance(ts, datetime):
            raise SnapshotError(f"bad RevolutionId {revolution_id!r} or Timestamp {ts!r}")
        if not isinstance(rpm, int | float) or any(not isinstance(a, list) for a in arrays):
            raise SnapshotError("TurretSpeedRpm must be a number and the force/weight arrays lists")
        return cls(revolution_id, ts, float(rpm), *arrays)

    def to_record(self, machine_code: str) -> RevolutionRecord:
        """Convert to a ``RevolutionRecord``: stations ``1..N``, timestamp in UTC.

        A naive timestamp (asyncua decodes OPC UA DateTime without tzinfo) is UTC.
        """
        arrays = (self.pre_force_kn, self.main_force_kn, self.ejection_force_n, self.weight_mg)
        lengths = {len(array) for array in arrays}
        if len(lengths) != 1:
            raise SnapshotError(f"force and weight arrays differ in length: {sorted(lengths)}")
        ts = self.ts.replace(tzinfo=UTC) if self.ts.tzinfo is None else self.ts.astimezone(UTC)
        measurements = tuple(
            TabletMeasurement(
                station=index + 1,
                pre_force_kn=float(pre),
                main_force_kn=float(main),
                ejection_force_n=float(ejection),
                weight_mg=float(weight),
            )
            for index, (pre, main, ejection, weight) in enumerate(zip(*arrays, strict=True))
        )
        return RevolutionRecord(
            machine_code=machine_code,
            revolution_id=self.revolution_id,
            ts=ts,
            turret_speed_rpm=self.turret_speed_rpm,
            source=SourceKind.OPCUA,
            measurements=measurements,
        )


def is_new_revolution(revolution_id: int, last_emitted: int | None) -> bool:
    """Whether a read revolution id should be emitted.

    ``0`` means the server has not published a revolution yet. The same id as
    the previous one is a repeated read (late notification, or a restarted
    server republishing its last revolution) and is skipped.
    """
    return revolution_id not in (0, last_emitted)


def _unreadable(results: Sequence[ua.DataValue]) -> list[str]:
    """Relative paths of the ``SNAPSHOT_NODES`` whose read returned a bad status."""
    return [
        path
        for path, result in zip(SNAPSHOT_NODES, results, strict=True)
        if result.StatusCode is not None and not result.StatusCode.is_good()
    ]


class _SessionSignals:
    """Events of one connection, set by asyncua callbacks and awaited by the read loop.

    Serves as the subscription handler (``datachange_notification``,
    ``status_change_notification``) and provides the client's
    ``connection_lost_callback``.
    """

    def __init__(self) -> None:
        self.wakeup = asyncio.Event()
        self.changed = False
        self.lost_reason: str | None = None

    def datachange_notification(self, node: Node, val: Any, data: Any) -> None:
        self.changed = True
        self.wakeup.set()

    def status_change_notification(self, status: Any) -> None:
        self.lost_reason = f"subscription status changed: {status}"
        self.wakeup.set()

    async def on_connection_lost(self, exc: Exception) -> None:
        self.lost_reason = f"connection lost: {exc!r}"
        self.wakeup.set()


class OpcUaAdapter:
    """``DataSourceAdapter`` for a press exposing the PressLine OPC UA address space.

    Options (from ``AdapterConfig.options``): ``endpoint``, ``machine_code``,
    ``node_root`` (browse name of the press object, also the string node id
    prefix), plus tuning knobs with production defaults.
    """

    def __init__(
        self,
        name: str,
        *,
        endpoint: str,
        machine_code: str,
        node_root: str = "Press01",
        namespace_uri: str = DEFAULT_NAMESPACE_URI,
        sampling_interval_ms: float = DEFAULT_SAMPLING_INTERVAL_MS,
        queue_size: int = 100,
        request_timeout_s: float = 4.0,
        reconnect_initial_s: float = DEFAULT_INITIAL_S,
        reconnect_max_s: float = DEFAULT_MAXIMUM_S,
    ) -> None:
        if not endpoint.startswith("opc.tcp://"):
            raise ValueError(f"endpoint must be an opc.tcp:// URL, got {endpoint!r}")
        if not machine_code or not node_root:
            raise ValueError("machine_code and node_root must not be empty")
        if queue_size < 1 or not math.isfinite(sampling_interval_ms) or sampling_interval_ms <= 0:
            raise ValueError("queue_size must be >= 1 and sampling_interval_ms positive")
        self.name = name
        self.endpoint = endpoint
        self.machine_code = machine_code
        self._node_root = node_root
        self._namespace_uri = namespace_uri
        self._sampling_interval_ms = sampling_interval_ms
        self._request_timeout_s = request_timeout_s
        self._backoff = ExponentialBackoff(initial=reconnect_initial_s, maximum=reconnect_max_s)
        self._queue: asyncio.Queue[RevolutionRecord | None] = asyncio.Queue(maxsize=queue_size)
        self._task: asyncio.Task[None] | None = None
        self._state = ConnectionState.STOPPED
        self._last_emitted: int | None = None

    @property
    def state(self) -> ConnectionState:
        """Current connection state."""
        return self._state

    @property
    def failed_attempts(self) -> int:
        """Connection attempts that failed since the last successful connection."""
        return self._backoff.attempt

    async def start(self) -> None:
        """Start the background connection task. Returns at once; connecting happens there."""
        if self._task is not None:
            raise RuntimeError(f"OPC UA adapter {self.name!r} is already started")
        # A fresh queue: a previous stop() left its end-of-stream marker in the old one.
        self._queue = asyncio.Queue(maxsize=self._queue.maxsize)
        self._task = asyncio.create_task(self._supervise(), name=f"opcua-adapter:{self.name}")

    async def revolutions(self) -> AsyncIterator[RevolutionRecord]:
        """Yield revolutions as they are published, until ``stop()``."""
        while (record := await self._queue.get()) is not None:
            yield record

    async def stop(self) -> None:
        """Disconnect and end the ``revolutions()`` iteration. Safe to call more than once."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._set_state(ConnectionState.STOPPED)
        if self._queue.full():
            dropped = self._queue.get_nowait()
            _log.warning(
                "opcua_record_dropped_on_stop",
                adapter=self.name,
                revolution_id=None if dropped is None else dropped.revolution_id,
            )
        self._queue.put_nowait(None)

    def _set_state(self, state: ConnectionState, **details: Any) -> None:
        if state is self._state:
            return
        previous, self._state = self._state, state
        level = _log.warning if state is ConnectionState.DISCONNECTED else _log.info
        level(
            "opcua_connection_state",
            adapter=self.name,
            endpoint=self.endpoint,
            state=state.value,
            previous=previous.value,
            **details,
        )

    async def _supervise(self) -> None:
        """Connect, read until the connection is lost, back off, repeat (until cancelled)."""
        while True:
            self._set_state(ConnectionState.CONNECTING)
            try:
                reason = await self._run_session()
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
            delay = self._backoff.next_delay()
            self._set_state(ConnectionState.DISCONNECTED, reason=reason, retry_in_s=round(delay, 3))
            await asyncio.sleep(delay)

    async def _run_session(self) -> str:
        """One connection: subscribe and read snapshots. Returns why it ended."""
        signals = _SessionSignals()
        client = Client(self.endpoint, timeout=self._request_timeout_s)
        client.connection_lost_callback = signals.on_connection_lost
        # A failed connect() closes its own socket; only an established session needs teardown.
        await client.connect()
        try:
            nodes = await self._resolve_nodes(client)
            subscription = await client.create_subscription(self._sampling_interval_ms, signals)
            await subscription.subscribe_data_change(
                nodes[0], sampling_interval=ua.Double(self._sampling_interval_ms)
            )
            self._backoff.reset()
            self._set_state(ConnectionState.CONNECTED)
            while signals.lost_reason is None:
                await signals.wakeup.wait()
                signals.wakeup.clear()
                if signals.changed and signals.lost_reason is None:
                    signals.changed = False
                    await self._read_and_emit(client, nodes)
            return signals.lost_reason
        finally:
            await self._disconnect(client)

    async def _resolve_nodes(self, client: Client) -> list[Node]:
        """Map ``SNAPSHOT_NODES`` to string node ids and check that all of them exist."""
        namespace_index = await client.get_namespace_index(self._namespace_uri)
        nodes = [
            client.get_node(
                ua.NodeId(ua.String(f"{self._node_root}.{path}"), ua.Int16(namespace_index))
            )
            for path in SNAPSHOT_NODES
        ]
        results = await client.read_attributes(nodes)
        if unreadable := _unreadable(results):
            raise LookupError(f"nodes not readable under {self._node_root!r}: {unreadable}")
        return nodes

    async def _read_and_emit(self, client: Client, nodes: list[Node]) -> None:
        results = await client.read_attributes(nodes)
        if unreadable := _unreadable(results):
            raise LookupError(f"reading {unreadable} failed")
        values = [None if result.Value is None else result.Value.Value for result in results]
        try:
            snapshot = RevolutionSnapshot.from_values(values)
            if not is_new_revolution(snapshot.revolution_id, self._last_emitted):
                return
            record = snapshot.to_record(self.machine_code)
        except SnapshotError as exc:
            _log.error("opcua_snapshot_malformed", adapter=self.name, error=str(exc))
            return
        self._last_emitted = record.revolution_id
        await self._queue.put(record)

    async def _disconnect(self, client: Client) -> None:
        """Close the session if possible; a dead connection is simply dropped."""
        try:
            async with asyncio.timeout(self._request_timeout_s):
                await client.disconnect()
        except (TimeoutError, OSError, UaError) as exc:
            _log.debug("opcua_disconnect_incomplete", adapter=self.name, error=repr(exc))
            client.disconnect_socket()
