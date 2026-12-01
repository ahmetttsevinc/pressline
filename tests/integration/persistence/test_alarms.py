"""AlarmRepository and RejectedRecordRepository against PostgreSQL."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from pressline.domain.errors import ConflictError, NotFoundError
from pressline.domain.models import (
    AlarmCandidate,
    AlarmCode,
    AlarmState,
    Batch,
    Machine,
    Severity,
    SourceKind,
    User,
)
from pressline.persistence.tables import DbRejectedRecord
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

RAISED = datetime(2026, 3, 2, 8, 0, 0, 123456, tzinfo=UTC)

WEIGHT = AlarmCandidate(
    code=AlarmCode.WEIGHT_OUT_OF_SPEC,
    severity=Severity.HIGH,
    message="Tablet weight 530.2 mg above USL 525 mg",
    station=7,
    details={"weight_mg": 530.2, "usl_mg": 525.0, "stations": [7]},
)
GAP = AlarmCandidate(
    code=AlarmCode.DATA_GAP,
    severity=Severity.LOW,
    message="Revolutions 11-14 missing",
    details={"missing_from": 11, "missing_to": 14},
)


async def test_add_and_get_alarm_round_trips(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine, batch: Batch
) -> None:
    async with uow_factory() as uow:
        alarm = await uow.alarms.add(
            machine_id=machine.id, batch_id=batch.id, candidate=WEIGHT, raised_at=RAISED
        )
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.alarms.get(alarm.id) == alarm
        assert await uow.alarms.get(alarm.id, for_update=True) == alarm
        assert await uow.alarms.get(alarm.id + 1) is None
    assert alarm.state is AlarmState.OPEN
    assert (alarm.code, alarm.severity, alarm.station) == (
        AlarmCode.WEIGHT_OUT_OF_SPEC,
        Severity.HIGH,
        7,
    )
    assert alarm.details == WEIGHT.details
    assert alarm.raised_at == RAISED
    assert alarm.acknowledged_by is None


async def test_open_keys_and_open_high_count(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine, batch: Batch
) -> None:
    async with uow_factory() as uow:
        await uow.alarms.add(
            machine_id=machine.id, batch_id=batch.id, candidate=WEIGHT, raised_at=RAISED
        )
        await uow.alarms.add(machine_id=machine.id, batch_id=None, candidate=GAP, raised_at=RAISED)
        await uow.commit()

        assert await uow.alarms.open_keys(machine_id=machine.id, batch_id=batch.id) == {
            (AlarmCode.WEIGHT_OUT_OF_SPEC, 7)
        }
        assert await uow.alarms.open_keys(machine_id=machine.id, batch_id=None) == {
            (AlarmCode.DATA_GAP, None)
        }
        assert await uow.alarms.count_open_high(batch.id) == 1


async def test_acknowledge_closes_alarm_once(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine, batch: Batch, user: User
) -> None:
    acknowledged_at = RAISED + timedelta(minutes=5)
    async with uow_factory() as uow:
        alarm = await uow.alarms.add(
            machine_id=machine.id, batch_id=batch.id, candidate=WEIGHT, raised_at=RAISED
        )
        acknowledged = await uow.alarms.acknowledge(
            alarm.id, user_id=user.id, at=acknowledged_at, comment="Punch 7 replaced"
        )
        with pytest.raises(ConflictError, match="already acknowledged"):
            await uow.alarms.acknowledge(
                alarm.id, user_id=user.id, at=acknowledged_at, comment="again"
            )
        with pytest.raises(NotFoundError):
            await uow.alarms.acknowledge(
                alarm.id + 1, user_id=user.id, at=acknowledged_at, comment="x"
            )
        await uow.commit()

        assert acknowledged.state is AlarmState.ACKNOWLEDGED
        assert acknowledged.acknowledged_by == user.id
        assert acknowledged.acknowledged_at == acknowledged_at
        assert acknowledged.ack_comment == "Punch 7 replaced"
        assert await uow.alarms.get(alarm.id) == acknowledged
        assert await uow.alarms.open_keys(machine_id=machine.id, batch_id=batch.id) == set()
        assert await uow.alarms.count_open_high(batch.id) == 0


async def test_list_filters_newest_first(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine, batch: Batch, user: User
) -> None:
    async with uow_factory() as uow:
        older = await uow.alarms.add(
            machine_id=machine.id, batch_id=batch.id, candidate=WEIGHT, raised_at=RAISED
        )
        newer = await uow.alarms.add(
            machine_id=machine.id,
            batch_id=None,
            candidate=GAP,
            raised_at=RAISED + timedelta(seconds=1),
        )
        await uow.alarms.acknowledge(older.id, user_id=user.id, at=RAISED, comment="ok")
        await uow.commit()

        assert [a.id for a in await uow.alarms.list()] == [newer.id, older.id]
        assert [a.id for a in await uow.alarms.list(limit=1)] == [newer.id]
        assert [a.id for a in await uow.alarms.list(state=AlarmState.OPEN)] == [newer.id]
        assert [a.id for a in await uow.alarms.list(batch_id=batch.id)] == [older.id]
        assert await uow.alarms.list(machine_id=machine.id + 1) == []


async def test_rejected_records_store_unrepresentable_values(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    payload = {
        "revolution_id": 12,
        "ts": datetime(2026, 3, 2, tzinfo=UTC),
        "weights": [500.1, math.nan, math.inf],
        "source": SourceKind.CSV,
    }
    async with uow_factory() as uow:
        first = await uow.rejected.add(
            source=SourceKind.CSV, payload=payload, reason="non-finite weight", received_at=RAISED
        )
        second = await uow.rejected.add(
            source=SourceKind.REST, payload={}, reason="empty", received_at=RAISED
        )
        await uow.commit()
        assert second > first
        assert await uow.rejected.count() == 2
        stored = await uow.session.scalar(
            select(DbRejectedRecord.payload).where(DbRejectedRecord.id == first)
        )
    assert stored == {
        "revolution_id": 12,
        "ts": "2026-03-02T00:00:00+00:00",
        "weights": [500.1, "nan", "inf"],
        "source": "csv",
    }
