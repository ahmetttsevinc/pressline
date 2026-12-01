"""Append-only storage of the hash-chained audit trail.

This module stores and returns entries faithfully; hashing and verification
live in ``pressline.audit.chain``. Faithful means: the ``payload`` comes back
equal to what was stored and ``ts`` comes back as the same UTC instant with
microsecond precision, so recomputing a hash from a stored row reproduces it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from sqlalchemy import Select, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.models import AuditEntry
from pressline.persistence.tables import DbAuditEntry

AUDIT_CHAIN_LOCK_KEY = 0x50524C4155444954
"""``pg_advisory_xact_lock`` key that serialises audit appends (ASCII ``PRLAUDIT``)."""


def _entry(row: DbAuditEntry) -> AuditEntry:
    return AuditEntry(
        id=row.id,
        ts=row.ts,
        actor_user_id=row.actor_user_id,
        actor_label=row.actor_label,
        action=row.action,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        payload=row.payload,
        prev_hash=row.prev_hash,
        hash=row.hash,
    )


class SqlAlchemyAuditRepository:
    """``AuditRepository`` on the ``audit_log`` table.

    Appending is ``lock_chain`` -> ``last`` -> ``next_id`` -> ``add`` in one
    transaction. The advisory lock is held until commit or rollback, so two
    writers can never both see the same chain head and fork the chain.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _select(self, statement: Select[DbAuditEntry]) -> list[AuditEntry]:
        # populate_existing: always return what the database holds right now,
        # never an object cached earlier in this session.
        rows = await self._session.scalars(statement.execution_options(populate_existing=True))
        return [_entry(row) for row in rows]

    async def lock_chain(self) -> None:
        await self._session.execute(select(func.pg_advisory_xact_lock(AUDIT_CHAIN_LOCK_KEY)))

    async def last(self) -> AuditEntry | None:
        newest = await self._select(select(DbAuditEntry).order_by(DbAuditEntry.id.desc()).limit(1))
        return newest[0] if newest else None

    async def next_id(self) -> int:
        """Draw the next value of the identity sequence.

        Ids are unique and increasing but may have gaps (a rolled back append
        consumes its id). That is harmless: the chain links entries through
        ``prev_hash``, not through consecutive ids.
        """
        next_value = await self._session.scalar(
            text("SELECT nextval(pg_get_serial_sequence('audit_log', 'id'))")
        )
        return int(next_value)

    async def add(self, entry: AuditEntry) -> None:
        """Insert the entry with its explicit id.

        ``ts`` must be UTC (offset zero), not merely timezone-aware: the hash
        covers its ISO representation, and the database returns UTC, so any
        other offset would make the stored entry fail verification.
        """
        if entry.ts.utcoffset() != timedelta(0):
            raise ValueError(f"audit timestamps must be UTC, got {entry.ts!r}")
        await self._session.execute(
            insert(DbAuditEntry).values(
                id=entry.id,
                ts=entry.ts,
                actor_user_id=entry.actor_user_id,
                actor_label=entry.actor_label,
                action=entry.action,
                entity_type=entry.entity_type,
                entity_id=entry.entity_id,
                payload=entry.payload,
                prev_hash=entry.prev_hash,
                hash=entry.hash,
            )
        )

    async def list(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        before_id: int | None = None,
        limit: int = 100,
    ) -> Sequence[AuditEntry]:
        statement = select(DbAuditEntry).order_by(DbAuditEntry.id.desc()).limit(limit)
        if entity_type is not None:
            statement = statement.where(DbAuditEntry.entity_type == entity_type)
        if entity_id is not None:
            statement = statement.where(DbAuditEntry.entity_id == entity_id)
        if before_id is not None:
            statement = statement.where(DbAuditEntry.id < before_id)
        return await self._select(statement)

    async def list_ascending(self, *, after_id: int = 0, limit: int = 1000) -> Sequence[AuditEntry]:
        return await self._select(
            select(DbAuditEntry)
            .where(DbAuditEntry.id > after_id)
            .order_by(DbAuditEntry.id)
            .limit(limit)
        )
