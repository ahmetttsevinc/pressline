"""Electronic signatures."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.models import Signature, SignatureMeaning
from pressline.persistence.repositories._common import integrity_errors_as_domain, require_utc
from pressline.persistence.tables import DbSignature


def _signature(row: DbSignature) -> Signature:
    return Signature(
        id=row.id,
        user_id=row.user_id,
        batch_id=row.batch_id,
        meaning=row.meaning,
        reason=row.reason,
        signed_at=row.signed_at,
        audit_log_id=row.audit_log_id,
    )


class SqlAlchemySignatureRepository:
    """``SignatureRepository`` on the ``signatures`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        *,
        user_id: int,
        batch_id: int,
        meaning: SignatureMeaning,
        reason: str,
        signed_at: datetime,
        audit_log_id: int,
    ) -> Signature:
        statement = (
            insert(DbSignature)
            .values(
                user_id=user_id,
                batch_id=batch_id,
                meaning=meaning,
                reason=reason,
                signed_at=require_utc(signed_at),
                audit_log_id=audit_log_id,
            )
            .returning(DbSignature)
        )
        async with integrity_errors_as_domain(
            self._session, {}, f"audit entry {audit_log_id} is already linked to a signature"
        ):
            row = (await self._session.scalars(statement)).one()
        return _signature(row)

    async def list_for_batch(self, batch_id: int) -> Sequence[Signature]:
        rows = await self._session.scalars(
            select(DbSignature)
            .where(DbSignature.batch_id == batch_id)
            .order_by(DbSignature.signed_at, DbSignature.id)
        )
        return [_signature(row) for row in rows]
