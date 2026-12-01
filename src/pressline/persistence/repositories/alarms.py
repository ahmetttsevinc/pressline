"""Alarms."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.errors import ConflictError, NotFoundError
from pressline.domain.models import Alarm, AlarmCandidate, AlarmCode, AlarmState, Severity
from pressline.persistence.repositories._common import require_utc, same_batch
from pressline.persistence.tables import DbAlarm


def _alarm(row: DbAlarm) -> Alarm:
    return Alarm(
        id=row.id,
        batch_id=row.batch_id,
        machine_id=row.machine_id,
        code=row.code,
        severity=row.severity,
        station=row.station,
        message=row.message,
        details=row.details,
        raised_at=row.raised_at,
        state=row.state,
        acknowledged_by=row.acknowledged_by,
        acknowledged_at=row.acknowledged_at,
        ack_comment=row.ack_comment,
    )


class SqlAlchemyAlarmRepository:
    """``AlarmRepository`` on the ``alarms`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        *,
        machine_id: int,
        batch_id: int | None,
        candidate: AlarmCandidate,
        raised_at: datetime,
    ) -> Alarm:
        statement = (
            insert(DbAlarm)
            .values(
                machine_id=machine_id,
                batch_id=batch_id,
                code=candidate.code,
                severity=candidate.severity,
                station=candidate.station,
                message=candidate.message,
                details=dict(candidate.details),
                raised_at=require_utc(raised_at),
                state=AlarmState.OPEN,
            )
            .returning(DbAlarm)
        )
        row = (await self._session.scalars(statement)).one()
        return _alarm(row)

    async def get(self, alarm_id: int, *, for_update: bool = False) -> Alarm | None:
        statement = select(DbAlarm).where(DbAlarm.id == alarm_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        row = await self._session.scalar(statement)
        return None if row is None else _alarm(row)

    async def list(
        self,
        *,
        state: AlarmState | None = None,
        batch_id: int | None = None,
        machine_id: int | None = None,
        limit: int = 200,
    ) -> Sequence[Alarm]:
        statement = select(DbAlarm).order_by(DbAlarm.raised_at.desc(), DbAlarm.id.desc())
        if state is not None:
            statement = statement.where(DbAlarm.state == state)
        if batch_id is not None:
            statement = statement.where(DbAlarm.batch_id == batch_id)
        if machine_id is not None:
            statement = statement.where(DbAlarm.machine_id == machine_id)
        rows = await self._session.scalars(statement.limit(limit))
        return [_alarm(row) for row in rows]

    async def open_keys(
        self, *, machine_id: int, batch_id: int | None
    ) -> set[tuple[AlarmCode, int | None]]:
        result = await self._session.execute(
            select(DbAlarm.code, DbAlarm.station).where(
                DbAlarm.machine_id == machine_id,
                DbAlarm.state == AlarmState.OPEN,
                same_batch(DbAlarm.batch_id, batch_id),
            )
        )
        return {(code, station) for code, station in result}

    async def count_open(
        self, *, machine_id: int | None = None, batch_id: int | None = None
    ) -> int:
        statement = (
            select(func.count()).select_from(DbAlarm).where(DbAlarm.state == AlarmState.OPEN)
        )
        if machine_id is not None:
            statement = statement.where(DbAlarm.machine_id == machine_id)
        if batch_id is not None:
            statement = statement.where(DbAlarm.batch_id == batch_id)
        return await self._session.scalar(statement) or 0

    async def count_open_high(self, batch_id: int) -> int:
        count = await self._session.scalar(
            select(func.count())
            .select_from(DbAlarm)
            .where(
                DbAlarm.batch_id == batch_id,
                DbAlarm.state == AlarmState.OPEN,
                DbAlarm.severity == Severity.HIGH,
            )
        )
        return count or 0

    async def acknowledge(
        self, alarm_id: int, *, user_id: int, at: datetime, comment: str
    ) -> Alarm:
        """Acknowledge an OPEN alarm.

        The ``state = 'OPEN'`` condition in the UPDATE makes concurrent
        acknowledgements safe: only one of them matches the row.
        """
        statement = (
            update(DbAlarm)
            .where(DbAlarm.id == alarm_id, DbAlarm.state == AlarmState.OPEN)
            .values(
                state=AlarmState.ACKNOWLEDGED,
                acknowledged_by=user_id,
                acknowledged_at=require_utc(at),
                ack_comment=comment,
            )
            .returning(DbAlarm)
            .execution_options(populate_existing=True)
        )
        row = await self._session.scalar(statement)
        if row is not None:
            return _alarm(row)
        if await self._session.get(DbAlarm, alarm_id) is None:
            raise NotFoundError(f"alarm {alarm_id} does not exist")
        raise ConflictError(f"alarm {alarm_id} is already acknowledged")
