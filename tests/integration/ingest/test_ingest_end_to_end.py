"""Vertical slice: simulator -> OPC UA -> OpcUaAdapter -> IngestRunner -> pipeline -> database."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable

from tests.support.simulator import running_simulator

from pressline.adapters.opcua_source import OpcUaAdapter
from pressline.domain.models import Batch, SourceKind
from pressline.ingest.pipeline import IngestPipeline
from pressline.ingest.runner import IngestRunner
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

TIMEOUT = 20.0
REVOLUTIONS = 5
POLL_INTERVAL = 0.05


@contextlib.asynccontextmanager
async def running_ingest(runner: IngestRunner) -> AsyncIterator[None]:
    stop = asyncio.Event()
    task = asyncio.create_task(runner.run(stop))
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(task, TIMEOUT)


async def eventually(check: Callable[[], Awaitable[bool]], *, within: float) -> None:
    """Await ``check`` every 50 ms until it returns true; ``TimeoutError`` after ``within`` s."""
    for _ in range(int(within / POLL_INTERVAL)):
        if await check():
            return
        await asyncio.sleep(POLL_INTERVAL)
    raise TimeoutError(f"condition not met within {within} s")


async def test_simulated_revolutions_end_up_in_the_running_batch(
    pipeline: IngestPipeline, uow_factory: SqlAlchemyUnitOfWorkFactory, running_batch: Batch
) -> None:
    async def enough_stored() -> bool:
        async with uow_factory() as uow:
            return await uow.measurements.count_revolutions(running_batch.id) >= REVOLUTIONS

    async with running_simulator(speed_factor=5.0) as sim:
        adapter = OpcUaAdapter("press01-opcua", endpoint=sim.opcua_endpoint, machine_code="PRESS01")
        async with running_ingest(IngestRunner([adapter], pipeline)):
            await eventually(enough_stored, within=TIMEOUT)

    async with uow_factory() as uow:
        rows = await uow.measurements.list_measurements(running_batch.id, limit=10_000)
        subgroups = await uow.measurements.subgroups(running_batch.id)
        rejected = await uow.rejected.count()
    assert rejected == 0
    assert len(subgroups) >= REVOLUTIONS
    assert len(rows) == 36 * len(subgroups)
    assert {row.source for row in rows} == {SourceKind.OPCUA}
    revolution_ids = [s.revolution_id for s in subgroups]
    assert revolution_ids == list(range(revolution_ids[0], revolution_ids[0] + len(subgroups)))
