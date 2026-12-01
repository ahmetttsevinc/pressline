"""``MeasurementRepository.count_recent_revolutions``, added for the station analysis window."""

from __future__ import annotations

import statistics
from collections.abc import Awaitable, Callable

from pressline.domain import spc
from pressline.domain.models import Batch, Machine, RevolutionRecord
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


async def store(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine_id: int,
    batch_id: int | None,
    records: list[RevolutionRecord],
) -> None:
    async with uow_factory() as uow:
        for record in records:
            weights = [m.weight_mg for m in record.measurements]
            await uow.measurements.add_revolution(
                machine_id=machine_id,
                batch_id=batch_id,
                record=record,
                weight_stats=spc.subgroup_stats(record.revolution_id, record.ts, weights),
                main_force_mean_kn=statistics.fmean(m.main_force_kn for m in record.measurements),
            )
        await uow.commit()


async def test_counts_the_window_per_batch_capped_at_the_limit(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    machine: Machine,
    make_batch: Callable[..., Awaitable[Batch]],
    make_record: Callable[..., RevolutionRecord],
) -> None:
    batch = await make_batch("B-1", start=False)
    await store(uow_factory, machine.id, None, [make_record(i) for i in range(1, 4)])
    await store(uow_factory, machine.id, batch.id, [make_record(i) for i in range(4, 16)])

    async with uow_factory() as uow:
        count = uow.measurements.count_recent_revolutions
        assert await count(machine_id=machine.id, batch_id=batch.id, limit=10) == 10
        assert await count(machine_id=machine.id, batch_id=batch.id, limit=50) == 12
        assert await count(machine_id=machine.id, batch_id=None, limit=10) == 3
        assert await count(machine_id=machine.id + 1, batch_id=None, limit=10) == 0
