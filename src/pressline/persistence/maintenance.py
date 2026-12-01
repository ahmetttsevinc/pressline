"""Destructive maintenance helpers: test cleanup and ``seed --reset``.

Never call these from request handlers or the ingest path.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from pressline.logging import get_logger
from pressline.persistence.tables import Base

AUDIT_TRUNCATE_TRIGGER = "audit_log_no_truncate"

_log = get_logger(__name__)


async def truncate_all(conn: AsyncConnection) -> None:
    """Empty every application table and restart its identity sequences.

    ``audit_log`` refuses ``TRUNCATE`` through a statement trigger. This
    function lifts exactly that trigger for exactly this statement: disable,
    truncate, re-enable, all in the caller's transaction. ``ALTER TABLE`` takes
    an exclusive lock, so no other session can observe the table unguarded,
    and a failure rolls the trigger state back with everything else. Needs the
    table owner's privileges. ``alembic_version`` and policies are untouched.

    Run it inside a transaction the caller commits, e.g.
    ``async with engine.begin() as conn: await truncate_all(conn)``.
    """
    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    _log.warning("truncating_all_tables", tables=tables)
    await conn.execute(text(f"ALTER TABLE audit_log DISABLE TRIGGER {AUDIT_TRUNCATE_TRIGGER}"))
    await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY"))
    await conn.execute(text(f"ALTER TABLE audit_log ENABLE TRIGGER {AUDIT_TRUNCATE_TRIGGER}"))
