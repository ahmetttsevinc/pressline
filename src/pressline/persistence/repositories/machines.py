"""Machines (tablet presses)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.models import Machine
from pressline.persistence.repositories._common import integrity_errors_as_domain
from pressline.persistence.tables import DbMachine


def _machine(row: DbMachine) -> Machine:
    return Machine(
        id=row.id,
        code=row.code,
        name=row.name,
        station_count=row.station_count,
        last_revolution_id=row.last_revolution_id,
        created_at=row.created_at,
    )


class SqlAlchemyMachineRepository:
    """``MachineRepository`` on the ``machines`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, machine_id: int) -> Machine | None:
        row = await self._session.get(DbMachine, machine_id)
        return None if row is None else _machine(row)

    async def get_by_code(self, code: str, *, for_update: bool = False) -> Machine | None:
        statement = select(DbMachine).where(DbMachine.code == code)
        if for_update:
            # populate_existing: the lock may have waited for another writer,
            # so the row has to be re-read rather than served from the session.
            statement = statement.with_for_update().execution_options(populate_existing=True)
        row = await self._session.scalar(statement)
        return None if row is None else _machine(row)

    async def list(self) -> Sequence[Machine]:
        rows = await self._session.scalars(select(DbMachine).order_by(DbMachine.code))
        return [_machine(row) for row in rows]

    async def add(self, *, code: str, name: str, station_count: int) -> Machine:
        statement = (
            insert(DbMachine)
            .values(code=code, name=name, station_count=station_count)
            .returning(DbMachine)
        )
        async with integrity_errors_as_domain(
            self._session, {}, f"machine code {code!r} is already taken"
        ):
            row = (await self._session.scalars(statement)).one()
        return _machine(row)

    async def advance_last_revolution(self, machine_id: int, revolution_id: int) -> None:
        # GREATEST ignores NULL, so the first revolution simply sets the value.
        await self._session.execute(
            update(DbMachine)
            .where(DbMachine.id == machine_id)
            .values(last_revolution_id=func.greatest(DbMachine.last_revolution_id, revolution_id))
            .execution_options(synchronize_session="fetch")
        )
