"""MachineRepository and ProductRepository against PostgreSQL."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from pressline.domain.errors import ConflictError, NotFoundError
from pressline.domain.models import Machine, Product, ProductFields
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


async def test_add_get_and_list_machines(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        press2 = await uow.machines.add(code="PRESS02", name="Press 2", station_count=24)
        press1 = await uow.machines.add(code="PRESS01", name="Press 1", station_count=36)
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.machines.get(press2.id) == press2
        assert await uow.machines.get_by_code("PRESS01") == press1
        assert await uow.machines.get_by_code("NOPE") is None
        assert await uow.machines.list() == [press1, press2]
    assert press1.last_revolution_id is None


async def test_duplicate_machine_code_conflicts(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine
) -> None:
    async with uow_factory() as uow:
        with pytest.raises(ConflictError):
            await uow.machines.add(code=machine.code, name="Again", station_count=36)


async def test_advance_last_revolution_never_moves_backwards(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine
) -> None:
    async with uow_factory() as uow:
        await uow.machines.advance_last_revolution(machine.id, 100)
        await uow.machines.advance_last_revolution(machine.id, 90)
        current = await uow.machines.get(machine.id)
        await uow.commit()
    assert current is not None
    assert current.last_revolution_id == 100


async def test_get_by_code_for_update_serialises_writers(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine
) -> None:
    async with uow_factory() as first:
        await first.machines.get_by_code(machine.code, for_update=True)

        async def second_writer() -> int | None:
            async with uow_factory() as second:
                locked = await second.machines.get_by_code(machine.code, for_update=True)
                assert locked is not None
                return locked.last_revolution_id

        waiting = asyncio.create_task(second_writer())
        await asyncio.sleep(0.2)
        assert not waiting.done(), "the second writer must wait for the row lock"
        await first.machines.advance_last_revolution(machine.id, 7)
        await first.commit()

    assert await asyncio.wait_for(waiting, timeout=5) == 7, "the waiter sees the committed value"


async def test_product_crud(
    uow_factory: SqlAlchemyUnitOfWorkFactory, product: Product, product_fields: ProductFields
) -> None:
    changed_fields = replace(product_fields, name="Paracetamol 500 mg (new punch set)")
    async with uow_factory() as uow:
        updated = await uow.products.update(product.id, changed_fields)
        await uow.commit()

    assert updated.name == changed_fields.name
    assert updated.created_at == product.created_at
    assert updated.updated_at >= product.updated_at
    async with uow_factory() as uow:
        assert await uow.products.get(product.id) == updated
        assert await uow.products.get_by_code(product_fields.code) == updated
        assert await uow.products.list() == [updated]
        assert await uow.products.get(product.id + 1) is None


async def test_product_conflicts_and_unknown_id(
    uow_factory: SqlAlchemyUnitOfWorkFactory, product: Product, product_fields: ProductFields
) -> None:
    other_fields = replace(product_fields, code="IBU400", name="Ibuprofen 400 mg")
    async with uow_factory() as uow:
        with pytest.raises(ConflictError):
            await uow.products.add(product_fields)
        other = await uow.products.add(other_fields)
        with pytest.raises(ConflictError):
            await uow.products.update(other.id, product_fields)
        with pytest.raises(NotFoundError):
            await uow.products.update(other.id + 100, other_fields)
