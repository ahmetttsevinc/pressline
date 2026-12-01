"""MeasurementRepository: idempotent ingest, SPC subgroups and measurement reads."""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from pressline.domain.models import Batch, Machine, MeasurementRow
from pressline.persistence.tables import DbMeasurement, DbRevolution
from pressline.persistence.uow import SqlAlchemyUnitOfWork, SqlAlchemyUnitOfWorkFactory

Builder = Callable[..., Any]
"""The ``make_revolution`` fixture (``build_revolution`` in conftest)."""


async def _ingest(
    uow: SqlAlchemyUnitOfWork,
    make_revolution: Builder,
    machine: Machine,
    batch_id: int | None,
    revolution_ids: range,
    **kwargs: object,
) -> None:
    for revolution_id in revolution_ids:
        revolution = make_revolution(revolution_id, **kwargs)
        assert await uow.measurements.add_revolution(
            machine_id=machine.id,
            batch_id=batch_id,
            record=revolution.record,
            weight_stats=revolution.weight_stats,
            main_force_mean_kn=revolution.main_force_mean_kn,
        )


async def _row_counts(uow: SqlAlchemyUnitOfWork) -> tuple[int, int]:
    revolutions = await uow.session.scalar(select(func.count()).select_from(DbRevolution))
    measurements = await uow.session.scalar(select(func.count()).select_from(DbMeasurement))
    return revolutions or 0, measurements or 0


async def test_duplicate_revolution_is_idempotent(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    revolution = make_revolution(1)
    arguments = {
        "machine_id": machine.id,
        "batch_id": batch.id,
        "record": revolution.record,
        "weight_stats": revolution.weight_stats,
        "main_force_mean_kn": revolution.main_force_mean_kn,
    }
    async with uow_factory() as uow:
        assert await uow.measurements.add_revolution(**arguments) is True
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.measurements.add_revolution(**arguments) is False
        await uow.commit()
        assert await _row_counts(uow) == (1, 36)


async def test_add_revolution_stores_subgroup_and_every_tablet(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    revolution = make_revolution(7)
    async with uow_factory() as uow:
        await _ingest(uow, make_revolution, machine, batch.id, range(7, 8))
        await uow.commit()
        [subgroup] = await uow.measurements.subgroups(batch.id)
        rows = await uow.measurements.list_measurements(batch.id)

    assert subgroup == revolution.weight_stats
    record = revolution.record
    assert rows == [
        MeasurementRow(
            ts=record.ts,
            machine_id=machine.id,
            batch_id=batch.id,
            revolution_id=7,
            station=tablet.station,
            pre_force_kn=tablet.pre_force_kn,
            main_force_kn=tablet.main_force_kn,
            ejection_force_n=tablet.ejection_force_n,
            weight_mg=tablet.weight_mg,
            source=record.source,
        )
        for tablet in record.measurements
    ]


async def test_subgroups_first_and_last(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    async with uow_factory() as uow:
        await _ingest(uow, make_revolution, machine, batch.id, range(1, 11))
        await _ingest(uow, make_revolution, machine, None, range(11, 13))
        await uow.commit()

        assert [s.revolution_id for s in await uow.measurements.subgroups(batch.id)] == list(
            range(1, 11)
        )
        first = await uow.measurements.subgroups(batch.id, first=3)
        last = await uow.measurements.subgroups(batch.id, last=3)
        assert await uow.measurements.count_revolutions(batch.id) == 10
        assert await uow.measurements.count_revolutions(batch.id + 1) == 0
        with pytest.raises(ValueError, match="at most one"):
            await uow.measurements.subgroups(batch.id, first=1, last=1)

    assert [s.revolution_id for s in first] == [1, 2, 3]
    assert [s.revolution_id for s in last] == [8, 9, 10], "newest n, still chronological"


async def test_weight_summary_equals_statistics_of_all_tablets(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    # Different means and spreads per revolution exercise both pooling terms.
    def weight_for(revolution_id: int) -> Callable[[int], float]:
        return lambda station: 490.0 + revolution_id + (station % 7) * revolution_id * 0.1

    all_weights: list[float] = []
    async with uow_factory() as uow:
        for revolution_id in range(1, 6):
            weight = weight_for(revolution_id)
            await _ingest(
                uow,
                make_revolution,
                machine,
                batch.id,
                range(revolution_id, revolution_id + 1),
                weight=weight,
            )
            all_weights.extend(weight(station) for station in range(1, 37))
        await uow.commit()
        summary = await uow.measurements.weight_summary(batch.id)
        assert await uow.measurements.weight_summary(batch.id + 1) is None

    assert summary is not None
    assert summary.count == len(all_weights)
    assert math.isclose(summary.mean, statistics.fmean(all_weights), rel_tol=1e-12)
    assert math.isclose(summary.std, statistics.stdev(all_weights), rel_tol=1e-9)


async def test_station_force_means_over_window_and_batch(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    async with uow_factory() as uow:
        # Revolutions 1-5: every station at 20 kN; 6-10: station 7 drifts to 25 kN.
        await _ingest(
            uow, make_revolution, machine, batch.id, range(1, 6), main_force=lambda s: 20.0
        )
        await _ingest(
            uow,
            make_revolution,
            machine,
            batch.id,
            range(6, 11),
            main_force=lambda s: 25.0 if s == 7 else 20.0,
        )
        await _ingest(uow, make_revolution, machine, None, range(11, 13), main_force=lambda s: 1.0)
        await uow.commit()

        window = await uow.measurements.station_force_means(
            machine_id=machine.id, batch_id=batch.id, last_revolutions=5
        )
        whole_batch = await uow.measurements.station_force_means(
            machine_id=machine.id, batch_id=batch.id, last_revolutions=None
        )
        unbatched = await uow.measurements.station_force_means(
            machine_id=machine.id, batch_id=None, last_revolutions=1
        )

    assert set(window) == set(range(1, 37))
    assert window[7] == pytest.approx(25.0)
    assert window[8] == pytest.approx(20.0)
    assert whole_batch[7] == pytest.approx(22.5)
    assert unbatched == {station: pytest.approx(1.0) for station in range(1, 37)}


async def test_list_measurements_filters_and_keyset_pages(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    async with uow_factory() as uow:
        await _ingest(uow, make_revolution, machine, batch.id, range(1, 4))
        await uow.commit()
        everything = await uow.measurements.list_measurements(batch.id, limit=1000)

        pages: list[MeasurementRow] = []
        cursor = None
        while page := await uow.measurements.list_measurements(batch.id, after=cursor, limit=50):
            pages.extend(page)
            cursor = (page[-1].ts, page[-1].revolution_id, page[-1].station)

        station_5 = await uow.measurements.list_measurements(batch.id, station=5)
        second_ts = everything[36].ts
        only_second = await uow.measurements.list_measurements(
            batch.id, ts_from=second_ts, ts_to=second_ts + timedelta(microseconds=1)
        )

    assert len(everything) == 108
    keys = [(row.ts, row.revolution_id, row.station) for row in everything]
    assert keys == sorted(keys)
    assert pages == everything
    assert [(row.revolution_id, row.station) for row in station_5] == [(1, 5), (2, 5), (3, 5)]
    assert {row.revolution_id for row in only_second} == {2}
    assert all(row.ts.utcoffset() == timedelta(0) for row in everything)


async def test_one_revolution_is_stored_well_under_100_ms(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    make_revolution: Builder,
) -> None:
    durations = []
    for revolution_id in range(1, 51):
        started = time.perf_counter()
        async with uow_factory() as uow:
            await _ingest(
                uow, make_revolution, machine, batch.id, range(revolution_id, revolution_id + 1)
            )
            await uow.machines.advance_last_revolution(machine.id, revolution_id)
            await uow.commit()
        durations.append(time.perf_counter() - started)

    p95 = statistics.quantiles(durations, n=20)[-1]
    assert p95 < 0.1, f"p95 of one revolution transaction is {p95 * 1000:.1f} ms"
