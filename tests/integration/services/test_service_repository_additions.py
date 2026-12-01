"""Repository methods added for the services: ``AlarmRepository.count_open`` and
``BatchRepository.add(created_at=...)``."""

from __future__ import annotations

from datetime import timedelta, timezone

from tests.integration.services.service_helpers import T0, People, raise_alarm

from pressline.domain.models import Batch, Machine, Product
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_count_open_filters_by_machine_and_batch(
    services: Services,
    people: People,
    machine: Machine,
    running_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    async with uow_factory() as uow:
        other = await uow.machines.add(code="PRESS02", name="Press 2", station_count=8)
        await uow.commit()
    on_batch = await raise_alarm(uow_factory, machine, running_batch)
    await raise_alarm(uow_factory, machine, None)
    await raise_alarm(uow_factory, other, None)
    await services.alarms.acknowledge(people.operator, on_batch, "Handled.")

    async with uow_factory() as uow:
        assert await uow.alarms.count_open() == 2
        assert await uow.alarms.count_open(machine_id=machine.id) == 1
        assert await uow.alarms.count_open(machine_id=other.id) == 1
        assert await uow.alarms.count_open(batch_id=running_batch.id) == 0
        assert await uow.alarms.count_open(machine_id=machine.id, batch_id=running_batch.id) == 0


async def test_batch_created_at_can_be_given_or_defaults_to_now(
    people: People,
    machine: Machine,
    product: Product,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    berlin = timezone(timedelta(hours=1))
    async with uow_factory() as uow:
        given = await uow.batches.add(
            batch_number="B-GIVEN",
            product_id=product.id,
            machine_id=machine.id,
            planned_quantity=1,
            created_by=people.operator.id,
            created_at=T0.astimezone(berlin),
        )
        defaulted = await uow.batches.add(
            batch_number="B-DEFAULT",
            product_id=product.id,
            machine_id=machine.id,
            planned_quantity=1,
            created_by=people.operator.id,
        )
        await uow.commit()

    assert given.created_at == T0
    assert given.created_at.utcoffset() == timedelta(0)
    assert defaulted.created_at > T0
