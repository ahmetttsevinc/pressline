"""SqlAlchemyUnitOfWork transaction semantics."""

from __future__ import annotations

import pytest

from pressline.domain.models import Machine
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.repositories import UnitOfWorkFactory


async def test_factory_satisfies_the_port(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    factory: UnitOfWorkFactory = uow_factory  # mypy checks conformance in persistence.uow
    async with factory() as uow:
        assert await uow.machines.list() == []


async def test_leaving_without_commit_rolls_back(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        await uow.machines.add(code="PRESS09", name="Press 9", station_count=12)

    async with uow_factory() as uow:
        assert await uow.machines.get_by_code("PRESS09") is None


async def test_exception_rolls_back(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async def failing_unit() -> None:
        async with uow_factory() as uow:
            await uow.machines.add(code="PRESS09", name="Press 9", station_count=12)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await failing_unit()

    async with uow_factory() as uow:
        assert await uow.machines.list() == []


async def test_explicit_rollback_then_continue(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        await uow.machines.add(code="DISCARDED", name="Discarded", station_count=12)
        await uow.rollback()
        kept = await uow.machines.add(code="KEPT", name="Kept", station_count=12)
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.machines.list() == [kept]


async def test_changes_are_invisible_to_other_units_until_commit(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine
) -> None:
    async with uow_factory() as writer:
        await writer.machines.advance_last_revolution(machine.id, 5)
        async with uow_factory() as reader:
            before = await reader.machines.get_by_code(machine.code)
        await writer.commit()

    async with uow_factory() as reader:
        after = await reader.machines.get_by_code(machine.code)

    assert before is not None
    assert before.last_revolution_id is None
    assert after is not None
    assert after.last_revolution_id == 5


async def test_repositories_need_an_active_unit(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    uow = uow_factory()
    with pytest.raises(RuntimeError, match="not active"):
        _ = uow.session
    async with uow:
        with pytest.raises(RuntimeError, match="already active"):
            await uow.__aenter__()
