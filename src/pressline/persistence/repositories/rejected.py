"""Records that failed validation."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from typing import Any

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.models import SourceKind
from pressline.persistence.repositories._common import require_utc
from pressline.persistence.tables import DbRejectedRecord


def json_safe(value: Any) -> Any:
    """Make an arbitrary (possibly invalid) input storable as ``jsonb``.

    A record is often rejected precisely because it holds values JSON cannot
    represent (NaN, infinity) or that only Python knows (datetimes, enums,
    decimals). Those are converted to strings so storing the evidence can never fail.
    """
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [json_safe(item) for item in value]
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)


class SqlAlchemyRejectedRecordRepository:
    """``RejectedRecordRepository`` on the ``rejected_records`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        *,
        source: SourceKind,
        payload: Mapping[str, Any],
        reason: str,
        received_at: datetime,
    ) -> int:
        statement = (
            insert(DbRejectedRecord)
            .values(
                source=source,
                payload=json_safe(payload),
                reason=reason,
                received_at=require_utc(received_at),
            )
            .returning(DbRejectedRecord.id)
        )
        return (await self._session.scalars(statement)).one()

    async def count(self) -> int:
        count = await self._session.scalar(select(func.count()).select_from(DbRejectedRecord))
        return count or 0
