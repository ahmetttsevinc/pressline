"""OpcUaAdapter against the in-process simulator (real asyncua server and client)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
from tests.support.simulator import RunningSimulator, free_port, running_simulator, wait_for

from pressline.adapters.opcua_source import ConnectionState, OpcUaAdapter
from pressline.domain.models import RevolutionRecord, SourceKind
from pressline.simulator.model import RevolutionSample

# 30 rpm x 5 = one revolution per 400 ms: comfortably slower than the 100 ms
# sampling plus publishing interval, so the adapter sees every revolution.
SPEED_FACTOR = 5.0
TIMEOUT = 15.0


@dataclass
class Collector:
    """Consumes ``adapter.revolutions()`` in the background."""

    adapter: OpcUaAdapter
    records: list[RevolutionRecord] = field(default_factory=list)
    task: asyncio.Task[None] | None = None

    async def _consume(self) -> None:
        async for record in self.adapter.revolutions():
            self.records.append(record)

    async def start(self) -> None:
        await self.adapter.start()
        self.task = asyncio.create_task(self._consume())

    async def stop(self) -> None:
        await self.adapter.stop()
        if self.task is not None:
            # The iteration ends by itself after stop(); it must not raise.
            await asyncio.wait_for(self.task, TIMEOUT)

    @property
    def ids(self) -> list[int]:
        return [record.revolution_id for record in self.records]


def adapter_for(endpoint: str) -> OpcUaAdapter:
    return OpcUaAdapter(
        "press01-opcua",
        endpoint=endpoint,
        machine_code="PRESS01",
        node_root="Press01",
        reconnect_initial_s=0.05,
        reconnect_max_s=0.5,
    )


@pytest.fixture
async def sim() -> AsyncIterator[RunningSimulator]:
    async with running_simulator(speed_factor=SPEED_FACTOR) as running:
        yield running


@contextlib.asynccontextmanager
async def collecting(endpoint: str) -> AsyncIterator[Collector]:
    collector = Collector(adapter_for(endpoint))
    await collector.start()
    try:
        yield collector
    finally:
        await collector.stop()


async def test_opcua_adapter_receives_consecutive_revolutions_with_correct_values(
    sim: RunningSimulator,
) -> None:
    published: dict[int, RevolutionSample] = {}
    unsubscribe = sim.simulator.add_listener(lambda s: published.__setitem__(s.revolution_id, s))
    try:
        async with collecting(sim.opcua_endpoint) as collector:
            await wait_for(lambda: len(collector.records) >= 6, within=TIMEOUT)
    finally:
        unsubscribe()

    ids = collector.ids
    assert ids == list(range(ids[0], ids[0] + len(ids))), "consecutive, no repeats"
    for record in collector.records[1:]:  # the first may predate the listener
        expected = published[record.revolution_id].to_record("PRESS01", SourceKind.OPCUA)
        assert record == expected
    assert collector.records[0].ts.tzinfo is not None
    assert len(collector.records[0].measurements) == 36


async def test_opcua_adapter_reconnects_after_server_restart(sim: RunningSimulator) -> None:
    async with collecting(sim.opcua_endpoint) as collector:
        adapter = collector.adapter
        await wait_for(lambda: len(collector.records) >= 2, within=TIMEOUT)

        await sim.stop_opcua_server()
        await wait_for(lambda: adapter.state is not ConnectionState.CONNECTED, within=TIMEOUT)
        before_restart = sim.status().revolution_id
        assert before_restart is not None
        await sim.start_opcua_server()
        await wait_for(lambda: collector.ids[-1] > before_restart + 2, within=TIMEOUT)

        assert adapter.state is ConnectionState.CONNECTED
        assert collector.task is not None
        assert not collector.task.done(), "the iteration survived the connection loss"
    ids = collector.ids
    assert ids == sorted(set(ids)), "no revolution is delivered twice"


async def test_opcua_adapter_keeps_retrying_while_nothing_listens() -> None:
    endpoint = f"opc.tcp://127.0.0.1:{free_port()}/pressline/"
    async with collecting(endpoint) as collector:
        # Several rounds of connect, fail, back off; none of them may end the iteration.
        await wait_for(lambda: collector.adapter.failed_attempts >= 3, within=TIMEOUT)

        assert collector.task is not None
        assert not collector.task.done()
    assert collector.records == []
    assert collector.adapter.state is ConnectionState.STOPPED


async def test_opcua_adapter_reports_a_wrong_node_root_and_keeps_trying(
    sim: RunningSimulator,
) -> None:
    adapter = OpcUaAdapter(
        "wrong-root",
        endpoint=sim.opcua_endpoint,
        machine_code="PRESS01",
        node_root="Press99",
        reconnect_initial_s=0.05,
        reconnect_max_s=0.2,
    )
    collector = Collector(adapter)
    await collector.start()
    try:
        await wait_for(lambda: adapter.failed_attempts >= 2, within=TIMEOUT)
        assert adapter.state is not ConnectionState.CONNECTED
        assert collector.records == []
    finally:
        await collector.stop()
