"""Revolutions and per-tablet measurements."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy import Select, and_, func, insert, select, true, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.models import (
    MeasurementRow,
    RevolutionRecord,
    SubgroupStats,
    ValueSummary,
)
from pressline.persistence.repositories._common import (
    optional_utc,
    require_utc,
    same_batch,
)
from pressline.persistence.tables import DbMeasurement, DbRevolution


class SqlAlchemyMeasurementRepository:
    """``MeasurementRepository`` on ``revolutions`` and the ``measurements`` hypertable."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_revolution(
        self,
        *,
        machine_id: int,
        batch_id: int | None,
        record: RevolutionRecord,
        weight_stats: SubgroupStats,
        main_force_mean_kn: float,
    ) -> bool:
        """Insert the revolution row, then its measurements in one multi-row INSERT.

        The revolution row is the dedupe key: ``ON CONFLICT DO NOTHING`` returns
        no row for a duplicate, in which case nothing else is written.
        ``weight_stats`` is stored as the SPC subgroup of this revolution; its
        ``std`` must be the sample standard deviation of the tablet weights.
        """
        ts = require_utc(record.ts)
        claimed = await self._session.scalar(
            pg_insert(DbRevolution)
            .values(
                machine_id=machine_id,
                revolution_id=record.revolution_id,
                ts=ts,
                batch_id=batch_id,
                turret_speed_rpm=record.turret_speed_rpm,
                source=record.source,
                station_count=weight_stats.n,
                weight_mean_mg=weight_stats.mean,
                weight_std_mg=weight_stats.std,
                main_force_mean_kn=main_force_mean_kn,
            )
            .on_conflict_do_nothing(index_elements=["machine_id", "revolution_id"])
            .returning(DbRevolution.revolution_id)
        )
        if claimed is None:
            return False
        rows = [
            {
                "ts": ts,
                "machine_id": machine_id,
                "batch_id": batch_id,
                "revolution_id": record.revolution_id,
                "station": tablet.station,
                "pre_force_kn": tablet.pre_force_kn,
                "main_force_kn": tablet.main_force_kn,
                "ejection_force_n": tablet.ejection_force_n,
                "weight_mg": tablet.weight_mg,
                "source": record.source,
            }
            for tablet in record.measurements
        ]
        if rows:
            await self._session.execute(insert(DbMeasurement).values(rows))
        return True

    async def subgroups(
        self, batch_id: int, *, first: int | None = None, last: int | None = None
    ) -> Sequence[SubgroupStats]:
        """Return the stored subgroup statistics ordered by revolution id."""
        if first is not None and last is not None:
            raise ValueError("pass at most one of 'first' and 'last'")
        rev = DbRevolution
        statement = select(
            rev.revolution_id, rev.ts, rev.station_count, rev.weight_mean_mg, rev.weight_std_mg
        ).where(rev.batch_id == batch_id)
        if last is not None:
            statement = statement.order_by(rev.revolution_id.desc()).limit(last)
        else:
            statement = statement.order_by(rev.revolution_id).limit(first)
        result = await self._session.execute(statement)
        subgroups = [
            SubgroupStats(revolution_id=rid, ts=ts, n=n, mean=mean, std=std)
            for rid, ts, n, mean, std in result
        ]
        if last is not None:
            subgroups.reverse()
        return subgroups

    async def count_revolutions(self, batch_id: int) -> int:
        count = await self._session.scalar(
            select(func.count()).select_from(DbRevolution).where(DbRevolution.batch_id == batch_id)
        )
        return count or 0

    async def count_recent_revolutions(
        self, *, machine_id: int, batch_id: int | None, limit: int
    ) -> int:
        rev = DbRevolution
        recent = (
            select(rev.revolution_id)
            .where(rev.machine_id == machine_id, same_batch(rev.batch_id, batch_id))
            .order_by(rev.revolution_id.desc())
            .limit(limit)
            .subquery()
        )
        count = await self._session.scalar(select(func.count()).select_from(recent))
        return count or 0

    async def weight_summary(self, batch_id: int) -> ValueSummary | None:
        """Pool the stored subgroup statistics into count / mean / sample std.

        This is exact (not an approximation): with subgroup sizes ``n_i``, means
        ``m_i`` and sample deviations ``s_i``, the total sum of squares is
        ``sum((n_i - 1) s_i^2 + n_i (m_i - mean)^2)``. Reading subgroups instead of
        raw tablets keeps the query cheap and correct after measurement chunks
        were dropped by the retention policy. A single tablet has ``std = 0``.
        """
        rev = DbRevolution
        totals = (
            select(
                func.sum(rev.station_count).label("n"),
                (
                    func.sum(rev.station_count * rev.weight_mean_mg) / func.sum(rev.station_count)
                ).label("mean"),
            )
            .where(rev.batch_id == batch_id)
            .cte("totals")
        )
        deviation = rev.weight_mean_mg - totals.c.mean
        sum_of_squares = func.sum(
            (rev.station_count - 1) * rev.weight_std_mg * rev.weight_std_mg
            + rev.station_count * deviation * deviation
        )
        statement = (
            select(totals.c.n, totals.c.mean, sum_of_squares)
            .select_from(rev)
            .join(totals, true())
            .where(rev.batch_id == batch_id)
            .group_by(totals.c.n, totals.c.mean)
        )
        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            return None
        count, mean, squares = int(row[0]), float(row[1]), float(row[2])
        std = math.sqrt(max(squares, 0.0) / (count - 1)) if count > 1 else 0.0
        return ValueSummary(count=count, mean=mean, std=std)

    async def station_force_means(
        self, *, machine_id: int, batch_id: int | None, last_revolutions: int | None
    ) -> Mapping[int, float]:
        meas = DbMeasurement
        mean_force = func.avg(meas.main_force_kn)
        statement: Select[int, float]
        if last_revolutions is None:
            statement = select(meas.station, mean_force).where(
                meas.machine_id == machine_id, same_batch(meas.batch_id, batch_id)
            )
        else:
            rev = DbRevolution
            recent = (
                select(rev.revolution_id, rev.ts)
                .where(rev.machine_id == machine_id, same_batch(rev.batch_id, batch_id))
                .order_by(rev.revolution_id.desc())
                .limit(last_revolutions)
                .cte("recent_revolutions")
            )
            statement = (
                select(meas.station, mean_force)
                .join(
                    recent,
                    and_(meas.revolution_id == recent.c.revolution_id, meas.ts == recent.c.ts),
                )
                .where(meas.machine_id == machine_id)
            )
        result = await self._session.execute(statement.group_by(meas.station))
        return {station: float(mean) for station, mean in result}

    async def list_measurements(
        self,
        batch_id: int,
        *,
        ts_from: datetime | None = None,
        ts_to: datetime | None = None,
        station: int | None = None,
        after: tuple[datetime, int, int] | None = None,
        limit: int = 500,
    ) -> Sequence[MeasurementRow]:
        """Return a page of measurements; ``ts_from`` is inclusive, ``ts_to`` exclusive."""
        meas = DbMeasurement
        statement = select(meas).where(meas.batch_id == batch_id)
        if (start := optional_utc(ts_from)) is not None:
            statement = statement.where(meas.ts >= start)
        if (end := optional_utc(ts_to)) is not None:
            statement = statement.where(meas.ts < end)
        if station is not None:
            statement = statement.where(meas.station == station)
        if after is not None:
            after_ts, after_revolution, after_station = after
            statement = statement.where(
                tuple_(meas.ts, meas.revolution_id, meas.station)
                > tuple_(require_utc(after_ts), after_revolution, after_station)
            )
        statement = statement.order_by(meas.ts, meas.revolution_id, meas.station).limit(limit)
        rows = await self._session.scalars(statement)
        return [
            MeasurementRow(
                ts=row.ts,
                machine_id=row.machine_id,
                batch_id=row.batch_id,
                revolution_id=row.revolution_id,
                station=row.station,
                pre_force_kn=row.pre_force_kn,
                main_force_kn=row.main_force_kn,
                ejection_force_n=row.ejection_force_n,
                weight_mg=row.weight_mg,
                source=row.source,
            )
            for row in rows
        ]
