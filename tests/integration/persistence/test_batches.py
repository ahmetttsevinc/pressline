"""BatchRepository against PostgreSQL, including the one-RUNNING-batch constraint."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from pressline.domain.errors import ConflictError, NotFoundError
from pressline.domain.models import Batch, BatchState, Machine, Product, User
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

STARTED = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


async def _add_batch(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    number: str,
    *,
    user: User,
    machine: Machine,
    product: Product,
) -> Batch:
    async with uow_factory() as uow:
        created = await uow.batches.add(
            batch_number=number,
            product_id=product.id,
            machine_id=machine.id,
            planned_quantity=1000,
            created_by=user.id,
        )
        await uow.commit()
    return created


def _running(batch: Batch, by: User) -> Batch:
    return replace(batch, state=BatchState.RUNNING, started_at=STARTED, started_by=by.id)


async def test_add_creates_planned_batch(
    uow_factory: SqlAlchemyUnitOfWorkFactory, batch: Batch, user: User
) -> None:
    assert batch.state is BatchState.PLANNED
    assert batch.created_by == user.id
    assert batch.started_by is None
    async with uow_factory() as uow:
        assert await uow.batches.get(batch.id) == batch
        assert await uow.batches.get(batch.id, for_update=True) == batch
        assert await uow.batches.get_by_number(batch.batch_number) == batch
        assert await uow.batches.get(batch.id + 1) is None


async def test_duplicate_batch_number_conflicts(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    batch: Batch,
    user: User,
    machine: Machine,
    product: Product,
) -> None:
    with pytest.raises(ConflictError, match="already exists"):
        await _add_batch(
            uow_factory, batch.batch_number, user=user, machine=machine, product=product
        )


async def test_unknown_product_is_not_found(
    uow_factory: SqlAlchemyUnitOfWorkFactory, user: User, machine: Machine
) -> None:
    async with uow_factory() as uow:
        with pytest.raises(NotFoundError, match="fk_batches_product_id_products"):
            await uow.batches.add(
                batch_number="B-X",
                product_id=999,
                machine_id=machine.id,
                planned_quantity=1,
                created_by=user.id,
            )


async def test_save_persists_state_timestamps_and_starter(
    uow_factory: SqlAlchemyUnitOfWorkFactory, batch: Batch, user: User
) -> None:
    async with uow_factory() as uow:
        saved = await uow.batches.save(_running(batch, user))
        await uow.commit()

    assert saved == _running(batch, user)
    async with uow_factory() as uow:
        assert await uow.batches.get_running_for_machine(batch.machine_id) == saved
        assert await uow.batches.get_running_for_machine(batch.machine_id + 1) is None


async def test_save_unknown_batch_raises(
    uow_factory: SqlAlchemyUnitOfWorkFactory, batch: Batch
) -> None:
    async with uow_factory() as uow:
        with pytest.raises(NotFoundError):
            await uow.batches.save(replace(batch, id=batch.id + 100))


async def test_only_one_running_batch_per_machine(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    batch: Batch,
    user: User,
    machine: Machine,
    product: Product,
) -> None:
    second = await _add_batch(uow_factory, "B-0002", user=user, machine=machine, product=product)
    async with uow_factory() as uow:
        await uow.batches.save(_running(batch, user))
        await uow.commit()

    async with uow_factory() as uow:
        with pytest.raises(ConflictError, match="already has a RUNNING batch"):
            await uow.batches.save(_running(second, user))
        # The savepoint keeps the unit of work usable after the conflict.
        assert await uow.batches.get_running_for_machine(machine.id) == _running(batch, user)

    # Completing the first batch frees the machine for the second one.
    async with uow_factory() as uow:
        await uow.batches.save(replace(_running(batch, user), state=BatchState.COMPLETED))
        await uow.batches.save(_running(second, user))
        await uow.commit()
        running = await uow.batches.get_running_for_machine(machine.id)
    assert running is not None
    assert running.id == second.id


async def test_list_filters_and_orders_newest_first(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    batch: Batch,
    user: User,
    machine: Machine,
    product: Product,
) -> None:
    second = await _add_batch(uow_factory, "B-0002", user=user, machine=machine, product=product)
    async with uow_factory() as uow:
        await uow.batches.save(_running(second, user))
        await uow.commit()

        assert [b.id for b in await uow.batches.list()] == [second.id, batch.id]
        assert [b.id for b in await uow.batches.list(limit=1)] == [second.id]
        assert [b.id for b in await uow.batches.list(state=BatchState.PLANNED)] == [batch.id]
        assert [b.id for b in await uow.batches.list(machine_id=machine.id)] == [
            second.id,
            batch.id,
        ]
        assert await uow.batches.list(machine_id=machine.id + 1) == []
