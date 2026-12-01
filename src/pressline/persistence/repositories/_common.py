"""Helpers shared by the repository implementations."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, SQLColumnExpression
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.errors import ConflictError, NotFoundError

UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"


def require_utc(value: datetime) -> datetime:
    """Return ``value`` in UTC; reject naive datetimes instead of guessing their zone."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"timezone-aware datetime required, got naive {value!r}")
    return value.astimezone(UTC)


def optional_utc(value: datetime | None) -> datetime | None:
    """``require_utc`` for optional values."""
    return None if value is None else require_utc(value)


def same_batch(
    column: SQLColumnExpression[int | None], batch_id: int | None
) -> ColumnElement[bool]:
    """``column`` equals ``batch_id``, where ``None`` means "no batch".

    Deliberately not ``IS NOT DISTINCT FROM``: PostgreSQL cannot use an index for it.
    """
    return column.is_(None) if batch_id is None else column == batch_id


def _sqlstate_and_constraint(exc: IntegrityError) -> tuple[str | None, str]:
    sqlstate = getattr(exc.orig, "sqlstate", None)
    driver_error = exc.orig.__cause__ if exc.orig is not None else None
    constraint = getattr(driver_error, "constraint_name", None) or "unknown"
    return sqlstate, constraint


@asynccontextmanager
async def integrity_errors_as_domain(
    session: AsyncSession, conflicts: Mapping[str, str], default_conflict: str
) -> AsyncIterator[None]:
    """Run the block in a savepoint and translate integrity errors into domain errors.

    Unique violations become ``ConflictError`` (``conflicts`` maps constraint
    names to messages), foreign key violations become ``NotFoundError``. The
    savepoint keeps the surrounding unit of work usable after the error, so a
    caller can report the problem and carry on with the same transaction.
    """
    try:
        async with session.begin_nested():
            yield
    except IntegrityError as exc:
        sqlstate, constraint = _sqlstate_and_constraint(exc)
        if sqlstate == UNIQUE_VIOLATION:
            raise ConflictError(conflicts.get(constraint, default_conflict)) from exc
        if sqlstate == FOREIGN_KEY_VIOLATION:
            raise NotFoundError(f"referenced row does not exist ({constraint})") from exc
        raise
