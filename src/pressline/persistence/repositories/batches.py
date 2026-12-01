"""Production batches."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.errors import NotFoundError
from pressline.domain.models import Batch, BatchState
from pressline.persistence.repositories._common import (
    integrity_errors_as_domain,
    optional_utc,
    require_utc,
)
from pressline.persistence.tables import DbBatch

ONE_RUNNING_BATCH_INDEX = "uq_batches_one_running_per_machine"


def _batch(row: DbBatch) -> Batch:
    return Batch(
        id=row.id,
        batch_number=row.batch_number,
        product_id=row.product_id,
        machine_id=row.machine_id,
        state=row.state,
        planned_quantity=row.planned_quantity,
        started_at=row.started_at,
        completed_at=row.completed_at,
        decided_at=row.decided_at,
        created_by=row.created_by,
        started_by=row.started_by,
        created_at=row.created_at,
    )


class SqlAlchemyBatchRepository:
    """``BatchRepository`` on the ``batches`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, batch_id: int, *, for_update: bool = False) -> Batch | None:
        statement = select(DbBatch).where(DbBatch.id == batch_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        row = await self._session.scalar(statement)
        return None if row is None else _batch(row)

    async def get_by_number(self, batch_number: str) -> Batch | None:
        row = await self._session.scalar(
            select(DbBatch).where(DbBatch.batch_number == batch_number)
        )
        return None if row is None else _batch(row)

    async def list(
        self,
        *,
        state: BatchState | None = None,
        machine_id: int | None = None,
        limit: int = 200,
    ) -> Sequence[Batch]:
        statement = select(DbBatch).order_by(DbBatch.created_at.desc(), DbBatch.id.desc())
        if state is not None:
            statement = statement.where(DbBatch.state == state)
        if machine_id is not None:
            statement = statement.where(DbBatch.machine_id == machine_id)
        rows = await self._session.scalars(statement.limit(limit))
        return [_batch(row) for row in rows]

    async def get_running_for_machine(self, machine_id: int) -> Batch | None:
        row = await self._session.scalar(
            select(DbBatch).where(
                DbBatch.machine_id == machine_id, DbBatch.state == BatchState.RUNNING
            )
        )
        return None if row is None else _batch(row)

    async def add(
        self,
        *,
        batch_number: str,
        product_id: int,
        machine_id: int,
        planned_quantity: int,
        created_by: int,
        created_at: datetime | None = None,
    ) -> Batch:
        values: dict[str, object] = {
            "batch_number": batch_number,
            "product_id": product_id,
            "machine_id": machine_id,
            "state": BatchState.PLANNED,
            "planned_quantity": planned_quantity,
            "created_by": created_by,
        }
        if created_at is not None:
            values["created_at"] = require_utc(created_at)
        statement = insert(DbBatch).values(values).returning(DbBatch)
        async with integrity_errors_as_domain(
            self._session, {}, f"batch number {batch_number!r} already exists"
        ):
            row = (await self._session.scalars(statement)).one()
        return _batch(row)

    async def save(self, batch: Batch) -> Batch:
        statement = (
            update(DbBatch)
            .where(DbBatch.id == batch.id)
            .values(
                state=batch.state,
                started_at=optional_utc(batch.started_at),
                completed_at=optional_utc(batch.completed_at),
                decided_at=optional_utc(batch.decided_at),
                started_by=batch.started_by,
            )
            .returning(DbBatch)
            .execution_options(populate_existing=True)
        )
        conflicts = {
            ONE_RUNNING_BATCH_INDEX: f"machine {batch.machine_id} already has a RUNNING batch"
        }
        async with integrity_errors_as_domain(
            self._session, conflicts, f"batch {batch.id} conflicts with existing data"
        ):
            row = await self._session.scalar(statement)
        if row is None:
            raise NotFoundError(f"batch {batch.id} does not exist")
        return _batch(row)
