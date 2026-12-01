"""The ingest runner: per-adapter supervision, error isolation and graceful stop."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from tests.support.simulator import wait_for

from pressline.adapters.backoff import ExponentialBackoff
from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement
from pressline.ingest.runner import IngestRunner

TIMEOUT = 5.0


def record(revolution_id: int, machine_code: str = "PRESS01") -> RevolutionRecord:
    return RevolutionRecord(
        machine_code=machine_code,
        revolution_id=revolution_id,
        ts=datetime(2026, 1, 1, tzinfo=UTC),
        turret_speed_rpm=30.0,
        source=SourceKind.OPCUA,
        measurements=(TabletMeasurement(1, 3.0, 20.0, 350.0, 500.0),),
    )


class ScriptedAdapter:
    """Fails on its first ``fail_first`` starts, else yields its records and waits for ``stop``."""

    def __init__(self, name: str, records: list[RevolutionRecord], *, fail_first: int = 0) -> None:
        self.name = name
        self._records = records
        self._fail_first = fail_first
        self.starts = 0
        self.stops = 0
        self._stopped = asyncio.Event()

    async def start(self) -> None:
        self.starts += 1
        self._stopped.clear()

    async def revolutions(self) -> AsyncIterator[RevolutionRecord]:
        if self.starts <= self._fail_first:
            raise ConnectionError("adapter broke")
        for item in self._records:
            yield item
        await self._stopped.wait()

    async def stop(self) -> None:
        self.stops += 1
        self._stopped.set()


class FiniteAdapter(ScriptedAdapter):
    async def revolutions(self) -> AsyncIterator[RevolutionRecord]:
        for item in self._records:
            yield item


class RecordingPipeline:
    """Fake pipeline: records what it saw, raises for revolution ids in ``poison``."""

    def __init__(self, poison: frozenset[int] = frozenset()) -> None:
        self.seen: list[tuple[str, int]] = []
        self._poison = poison

    async def process(self, item: RevolutionRecord, **_: Any) -> None:
        self.seen.append((item.machine_code, item.revolution_id))
        if item.revolution_id in self._poison:
            raise RuntimeError("database hiccup")


def fast_backoff() -> ExponentialBackoff:
    return ExponentialBackoff(initial=0.001, maximum=0.01)


async def run_until(runner: IngestRunner, predicate: Any) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(runner.run(stop))
    try:
        await wait_for(predicate, within=TIMEOUT, interval=0.001)
    finally:
        stop.set()
        await asyncio.wait_for(task, TIMEOUT)


async def test_a_failing_record_does_not_stop_the_adapter_loop() -> None:
    adapter = ScriptedAdapter("press", [record(1), record(2), record(3)])
    pipeline = RecordingPipeline(poison=frozenset({2}))
    runner = IngestRunner([adapter], pipeline, restart_backoff=fast_backoff)

    await run_until(runner, lambda: len(pipeline.seen) == 3)

    assert pipeline.seen == [("PRESS01", 1), ("PRESS01", 2), ("PRESS01", 3)]
    assert adapter.starts == 1


async def test_adapters_run_side_by_side() -> None:
    first = ScriptedAdapter("press1", [record(1, "PRESS01")])
    second = ScriptedAdapter("press2", [record(1, "PRESS02")])
    pipeline = RecordingPipeline()
    runner = IngestRunner([first, second], pipeline)

    await run_until(runner, lambda: len(pipeline.seen) == 2)

    assert sorted(pipeline.seen) == [("PRESS01", 1), ("PRESS02", 1)]


async def test_failing_adapter_is_restarted_after_backoff() -> None:
    adapter = ScriptedAdapter("press", [record(7)], fail_first=2)
    pipeline = RecordingPipeline()
    runner = IngestRunner([adapter], pipeline, restart_backoff=fast_backoff)

    await run_until(runner, lambda: pipeline.seen == [("PRESS01", 7)])

    assert adapter.starts == 3
    assert adapter.stops >= 2, "a failed adapter is stopped before it is started again"


async def test_finite_adapter_finishes_and_the_others_keep_running() -> None:
    finite = FiniteAdapter("upload", [record(1, "PRESS02")])
    live = ScriptedAdapter("press", [record(5)])
    pipeline = RecordingPipeline()
    runner = IngestRunner([finite, live], pipeline)

    await run_until(runner, lambda: len(pipeline.seen) == 2)

    assert finite.starts == 1


async def test_stop_event_stops_every_adapter() -> None:
    adapter = ScriptedAdapter("press", [])
    runner = IngestRunner([adapter], RecordingPipeline())

    await run_until(runner, lambda: adapter.starts == 1)

    assert adapter.stops == 1
