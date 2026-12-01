"""Alembic helpers usable from application code (``/readyz``, tests, seed)."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncConnection

DEFAULT_ALEMBIC_INI = Path("alembic.ini")
"""Relative to the working directory: the repository root locally, ``/app`` in the image."""


def alembic_config(ini_path: Path = DEFAULT_ALEMBIC_INI) -> Config:
    """Load the Alembic configuration (``script_location`` is relative to the ini file)."""
    return Config(str(ini_path))


async def migrations_at_head(conn: AsyncConnection, ini_path: Path = DEFAULT_ALEMBIC_INI) -> bool:
    """Return whether the database revision equals the head of the migration scripts."""
    expected = set(ScriptDirectory.from_config(alembic_config(ini_path)).get_heads())

    def current_heads(sync_conn: Connection) -> set[str]:
        return set(MigrationContext.configure(sync_conn).get_current_heads())

    return await conn.run_sync(current_heads) == expected


async def run_migrations(
    conn: AsyncConnection,
    revision: str = "head",
    *,
    downgrade: bool = False,
    ini_path: Path = DEFAULT_ALEMBIC_INI,
) -> None:
    """Upgrade (or downgrade) on an existing connection, inside its transaction.

    ``migrations/env.py`` uses the connection handed over in
    ``config.attributes["connection"]`` instead of opening its own, which lets
    tests migrate on the event loop and engine they already use.
    """

    def migrate(sync_conn: Connection) -> None:
        config = alembic_config(ini_path)
        config.attributes["connection"] = sync_conn
        if downgrade:
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)

    await conn.run_sync(migrate)
