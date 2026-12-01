"""Alarms that need a history (station deviation, Nelson rules) and the live NOTIFY summary."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from pressline.domain.models import (
    AlarmCode,
    Batch,
    RevolutionRecord,
    Severity,
    SourceKind,
)
from pressline.ingest.pipeline import IngestPipeline, IngestStatus
from pressline.persistence.db import asyncpg_dsn
from pressline.persistence.notify import PgListener
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.repositories import LIVE_CHANNEL
from pressline.simulator.faults import PunchWear
from pressline.simulator.model import PressModel

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
TIMEOUT = 10.0

PipelineBuilder = Callable[..., IngestPipeline]
RecordBuilder = Callable[..., RevolutionRecord]


def simulated(model: PressModel, revolution_id: int) -> RevolutionRecord:
    sample = model.next_revolution(revolution_id, T0 + timedelta(seconds=2 * revolution_id))
    return sample.to_record("PRESS01", SourceKind.OPCUA)


async def test_station_deviation_is_raised_for_a_worn_punch(
    pipeline: IngestPipeline, uow_factory: SqlAlchemyUnitOfWorkFactory, running_batch: Batch
) -> None:
    model = PressModel(seed=11, stations=36)
    healthy = [await pipeline.process(simulated(model, rid)) for rid in range(1, 16)]
    model.add_fault(PunchWear(station=7, rate_kn_per_rev=0.2))
    worn = [await pipeline.process(simulated(model, rid)) for rid in range(16, 46)]

    assert all(r.status is IngestStatus.ACCEPTED for r in healthy + worn)
    assert all(r.alarm_codes == () for r in healthy), "a healthy press raises nothing"
    raised_at = [i for i, r in enumerate(worn) if AlarmCode.STATION_DEVIATION in r.alarm_codes]
    assert len(raised_at) == 1, "raised once, then de-duplicated while open"
    async with uow_factory() as uow:
        alarms = await uow.alarms.list(batch_id=running_batch.id)
    deviation = [a for a in alarms if a.code is AlarmCode.STATION_DEVIATION]
    assert [(a.station, a.severity) for a in deviation] == [(7, Severity.MEDIUM)]
    assert deviation[0].details["deviation_pct"] < -5.0
    assert deviation[0].details["window"] == 10


async def test_nelson_rule_fires_after_the_baseline_when_the_mean_shifts(
    make_pipeline: PipelineBuilder,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    running_batch: Batch,
) -> None:
    pipeline = make_pipeline(baseline_subgroups=10)
    model = PressModel(seed=5, stations=36)
    baseline = [await pipeline.process(simulated(model, rid)) for rid in range(1, 11)]
    in_control = simulated(model, 11)
    shifted_source = simulated(model, 12)
    # +8 mg on every tablet: still inside the 475..525 mg spec, far beyond 3 sigma of the mean.
    shifted = replace(
        shifted_source,
        measurements=tuple(
            replace(m, weight_mg=m.weight_mg + 8.0) for m in shifted_source.measurements
        ),
    )

    quiet = await pipeline.process(in_control)
    result = await pipeline.process(shifted)

    assert all(r.alarm_codes == () for r in baseline)
    assert AlarmCode.SPC_RULE_1 not in quiet.alarm_codes
    assert AlarmCode.SPC_RULE_1 in result.alarm_codes
    assert AlarmCode.WEIGHT_OUT_OF_SPEC not in result.alarm_codes
    async with uow_factory() as uow:
        [rule_1] = [
            a
            for a in await uow.alarms.list(batch_id=running_batch.id)
            if a.code is AlarmCode.SPC_RULE_1
        ]
    assert rule_1.severity is Severity.HIGH
    assert rule_1.details["revolution_id"] == 12
    assert rule_1.details["latest_mean"] > rule_1.details["ucl_x"]


@pytest.fixture
async def live_payloads(database_url: str) -> AsyncIterator[AsyncIterator[dict[str, object]]]:
    listener = PgListener(asyncpg_dsn(database_url), LIVE_CHANNEL, reconnect_initial_delay=0.05)
    await listener.start()
    await asyncio.wait_for(listener.wait_connected(), TIMEOUT)
    yield listener.payloads()
    await listener.stop()


async def test_live_summary_is_notified_after_commit(
    pipeline: IngestPipeline,
    running_batch: Batch,
    make_record: RecordBuilder,
    live_payloads: AsyncIterator[dict[str, object]],
) -> None:
    await pipeline.process(make_record(100))
    record = make_record(103, weight=lambda station: 540.0 if station == 2 else 500.0)

    result = await pipeline.process(record)
    first = await asyncio.wait_for(anext(live_payloads), TIMEOUT)
    second = await asyncio.wait_for(anext(live_payloads), TIMEOUT)

    assert first["revolution_id"] == 100
    assert second["type"] == "revolution"
    assert second["machine_code"] == "PRESS01"
    assert second["revolution_id"] == 103
    assert second["ts"] == record.ts.isoformat()
    assert second["batch_id"] == running_batch.id
    assert second["rpm"] == 30.0
    assert second["main_force_kn"] == [round(m.main_force_kn, 2) for m in record.measurements]
    assert second["mean_weight_mg"] == 501.11
    assert second["deviating_stations"] == []
    alarms = second["alarms"]
    assert isinstance(alarms, list)
    assert {(a["code"], a["id"]) for a in alarms} == set(
        zip(result.alarm_codes, result.alarm_ids, strict=True)
    )
    assert second["alarms_total"] == 2  # the gap 101..102 and the heavy tablet at station 2


async def test_duplicates_and_rejections_notify_nothing(
    pipeline: IngestPipeline,
    running_batch: Batch,
    make_record: RecordBuilder,
    live_payloads: AsyncIterator[dict[str, object]],
) -> None:
    await pipeline.process(make_record(1))
    await pipeline.process(make_record(1))
    await pipeline.process(make_record(2, stations=3))
    await pipeline.process(make_record(3))

    received = [await asyncio.wait_for(anext(live_payloads), TIMEOUT) for _ in range(2)]

    assert [p["revolution_id"] for p in received] == [1, 3]
