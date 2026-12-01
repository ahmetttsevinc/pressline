"""IngestPipeline against TimescaleDB: persistence, dedupe, gaps, rejections and alarms."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta, timezone

import pytest
from sqlalchemy import select

from pressline.domain.models import (
    AlarmCode,
    AlarmState,
    Batch,
    Machine,
    RevolutionRecord,
    Severity,
    SourceKind,
    TabletMeasurement,
)
from pressline.ingest.pipeline import IngestPipeline, IngestStatus
from pressline.persistence.tables import DbRejectedRecord
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock

STATIONS = 36
PLUS_ONE_HOUR = timezone(timedelta(hours=1))

RecordBuilder = Callable[..., RevolutionRecord]
BatchBuilder = Callable[..., Awaitable[Batch]]
RowCounter = Callable[[], Awaitable[tuple[int, int]]]


async def test_accepted_revolution_is_persisted_in_the_running_batch(
    pipeline: IngestPipeline,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    running_batch: Batch,
    make_record: RecordBuilder,
    row_counts: RowCounter,
) -> None:
    record = make_record(1001)

    result = await pipeline.process(record)

    assert result.status is IngestStatus.ACCEPTED
    assert result.batch_id == running_batch.id
    assert result.alarm_ids == ()
    assert await row_counts() == (1, STATIONS)
    async with uow_factory() as uow:
        [subgroup] = await uow.measurements.subgroups(running_batch.id)
        rows = await uow.measurements.list_measurements(running_batch.id)
        stored_machine = await uow.machines.get(running_batch.machine_id)
    weights = [m.weight_mg for m in record.measurements]
    assert subgroup.revolution_id == 1001
    assert subgroup.n == STATIONS
    assert subgroup.mean == sum(weights) / STATIONS
    assert [(r.station, r.weight_mg, r.source) for r in rows] == [
        (m.station, m.weight_mg, SourceKind.OPCUA) for m in record.measurements
    ]
    assert stored_machine is not None
    assert stored_machine.last_revolution_id == 1001


async def test_without_running_batch_the_revolution_has_no_batch(
    pipeline: IngestPipeline, machine: Machine, make_record: RecordBuilder, row_counts: RowCounter
) -> None:
    result = await pipeline.process(make_record(1))

    assert result.status is IngestStatus.ACCEPTED
    assert result.batch_id is None
    assert await row_counts() == (1, STATIONS)


async def test_explicit_batch_wins_over_the_running_batch(
    pipeline: IngestPipeline,
    running_batch: Batch,
    make_batch: BatchBuilder,
    make_record: RecordBuilder,
) -> None:
    planned = await make_batch("B-HIST", start=False)

    result = await pipeline.process(make_record(5, source=SourceKind.CSV), batch_id=planned.id)

    assert result.status is IngestStatus.ACCEPTED
    assert result.batch_id == planned.id != running_batch.id


async def test_explicit_batch_must_exist_and_belong_to_the_machine(
    pipeline: IngestPipeline,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    make_batch: BatchBuilder,
    make_record: RecordBuilder,
    row_counts: RowCounter,
) -> None:
    async with uow_factory() as uow:
        other_machine = await uow.machines.add(code="PRESS02", name="Press 2", station_count=36)
        await uow.commit()
    foreign = await make_batch("B-OTHER", start=False, on_machine=other_machine)

    missing = await pipeline.process(make_record(1), batch_id=999_999)
    wrong_machine = await pipeline.process(make_record(2), batch_id=foreign.id)

    assert missing.status is IngestStatus.REJECTED
    assert missing.reason == "batch 999999 does not exist"
    assert wrong_machine.status is IngestStatus.REJECTED
    assert wrong_machine.reason == "batch B-OTHER belongs to another machine than PRESS01"
    assert await row_counts() == (0, 0)


async def test_duplicate_revolution_is_idempotent(
    pipeline: IngestPipeline,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    running_batch: Batch,
    make_record: RecordBuilder,
    row_counts: RowCounter,
) -> None:
    out_of_spec = make_record(1001, weight=lambda station: 540.0 if station == 3 else 500.0)

    first = await pipeline.process(out_of_spec)
    second = await pipeline.process(out_of_spec)
    # Same id with different values: still the same revolution, still a duplicate.
    third = await pipeline.process(make_record(1001, source=SourceKind.REST))

    assert first.status is IngestStatus.ACCEPTED
    assert first.alarm_codes == (AlarmCode.WEIGHT_OUT_OF_SPEC,)
    assert second.status is IngestStatus.DUPLICATE
    assert second.alarm_ids == ()
    assert third.status is IngestStatus.DUPLICATE
    assert await row_counts() == (1, STATIONS)
    async with uow_factory() as uow:
        assert len(await uow.alarms.list(machine_id=running_batch.machine_id)) == 1


async def test_data_gap_creates_alarm_with_missing_range(
    pipeline: IngestPipeline,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    running_batch: Batch,
    make_record: RecordBuilder,
) -> None:
    await pipeline.process(make_record(100))
    await pipeline.process(make_record(101))

    result = await pipeline.process(make_record(106))

    assert result.status is IngestStatus.ACCEPTED
    assert result.alarm_codes == (AlarmCode.DATA_GAP,)
    async with uow_factory() as uow:
        [alarm] = await uow.alarms.list(batch_id=running_batch.id)
    assert alarm.id == result.alarm_ids[0]
    assert alarm.code is AlarmCode.DATA_GAP
    assert alarm.severity is Severity.LOW
    assert alarm.station is None
    assert alarm.details == {"first_missing": 102, "last_missing": 105, "missing_count": 4}
    assert "revolutions 102 to 105 are missing" in alarm.message


async def test_late_revolution_fills_nothing_and_raises_nothing(
    pipeline: IngestPipeline, running_batch: Batch, make_record: RecordBuilder
) -> None:
    await pipeline.process(make_record(100))
    await pipeline.process(make_record(101))

    late = await pipeline.process(make_record(99))

    assert late.status is IngestStatus.ACCEPTED
    assert late.alarm_codes == ()


async def test_csv_imports_skip_gap_detection(
    pipeline: IngestPipeline, running_batch: Batch, make_record: RecordBuilder
) -> None:
    results = [
        await pipeline.process(make_record(revolution_id, source=SourceKind.CSV))
        for revolution_id in (10, 20, 30)
    ]

    assert [r.alarm_codes for r in results] == [(), (), ()]


@pytest.mark.usefixtures("machine")
async def test_invalid_records_are_stored_as_rejected_with_reason(
    pipeline: IngestPipeline,
    clock: FixedClock,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    make_record: RecordBuilder,
    row_counts: RowCounter,
) -> None:
    good = make_record(1)
    negative_weight = replace(
        good,
        revolution_id=2,
        measurements=(TabletMeasurement(1, 3.0, 20.0, 350.0, -1.0), *good.measurements[1:]),
    )
    cases = {
        "unknown machine 'PRESS99'": make_record(3, machine_code="PRESS99"),
        "expected 36 station measurements, got 35": make_record(4, stations=35),
        "station 1: weight_mg must be > 0, got -1.0": negative_weight,
        "timestamp 2026-03-02T09:00:10+01:00 is not UTC": replace(
            make_record(5), ts=make_record(5).ts.astimezone(PLUS_ONE_HOUR)
        ),
    }

    results = [await pipeline.process(record) for record in cases.values()]

    assert [(r.status, r.reason) for r in results] == [
        (IngestStatus.REJECTED, reason) for reason in cases
    ]
    assert await row_counts() == (0, 0), "nothing of a rejected record is persisted"
    async with uow_factory() as uow:
        query = select(
            DbRejectedRecord.id,
            DbRejectedRecord.reason,
            DbRejectedRecord.source,
            DbRejectedRecord.payload,
            DbRejectedRecord.received_at,
        ).order_by(DbRejectedRecord.id)
        stored = (await uow.session.execute(query)).all()
    assert [row.reason for row in stored] == list(cases)
    assert [row.id for row in stored] == [r.rejected_record_id for r in results]
    assert {row.source for row in stored} == {SourceKind.OPCUA}
    assert stored[0].payload["machine_code"] == "PRESS99"
    assert stored[0].payload["measurements"][0]["station"] == 1
    assert stored[0].received_at == clock.now()


async def test_out_of_spec_alarm_is_raised_once_while_open(
    pipeline: IngestPipeline,
    clock: FixedClock,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    running_batch: Batch,
    make_record: RecordBuilder,
) -> None:
    def heavy_station_5(station: int) -> float:
        return 535.0 if station == 5 else 500.0

    first = await pipeline.process(make_record(1, weight=heavy_station_5))
    repeated = await pipeline.process(make_record(2, weight=heavy_station_5))
    async with uow_factory() as uow:
        await uow.alarms.acknowledge(
            first.alarm_ids[0], user_id=running_batch.created_by, at=clock.now(), comment="checked"
        )
        await uow.commit()
    after_ack = await pipeline.process(make_record(3, weight=heavy_station_5))

    assert first.alarm_codes == (AlarmCode.WEIGHT_OUT_OF_SPEC,)
    assert repeated.alarm_codes == (), "not re-raised while the first one is open"
    assert after_ack.alarm_codes == (AlarmCode.WEIGHT_OUT_OF_SPEC,)
    async with uow_factory() as uow:
        alarms = await uow.alarms.list(batch_id=running_batch.id)
    assert [(a.code, a.station, a.state) for a in alarms] == [
        (AlarmCode.WEIGHT_OUT_OF_SPEC, 5, AlarmState.OPEN),
        (AlarmCode.WEIGHT_OUT_OF_SPEC, 5, AlarmState.ACKNOWLEDGED),
    ]
    assert alarms[0].severity is Severity.HIGH


async def test_limit_alarms_need_a_batch_with_a_product(
    pipeline: IngestPipeline, machine: Machine, make_record: RecordBuilder
) -> None:
    result = await pipeline.process(make_record(1, weight=lambda station: 600.0))

    assert result.status is IngestStatus.ACCEPTED
    assert result.alarm_codes == ()
