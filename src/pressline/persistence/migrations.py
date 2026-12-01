"""Alembic helpers usable from application code (``/readyz``, ``pressline.migrate``, tests)."""

from __future__ import annotations

from enum import StrEnum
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


class MigrationStatus(StrEnum):
    """Where the database schema stands relative to this image's migration scripts."""

    AT_HEAD = "at_head"
    """The database revision is the head of the scripts."""
    BEHIND = "behind"
    """Not migrated yet, or at an older revision this image knows: run the migrations."""
    UNKNOWN_REVISION = "unknown_revision"
    """The database is at a revision this image has no script for.

    It can only have been written by a newer image, i.e. this image is a
    rollback. Migrations are expand/contract and stay compatible for one
    release, so this image can serve the newer schema but must not touch it.
    """

    @property
    def compatible(self) -> bool:
        """Whether this image may serve requests against the database."""
        return self is not MigrationStatus.BEHIND


async def migration_status(
    conn: AsyncConnection, ini_path: Path = DEFAULT_ALEMBIC_INI
) -> MigrationStatus:
    """Compare the database revision(s) with the migration scripts of this image."""
    script = ScriptDirectory.from_config(alembic_config(ini_path))
    expected = set(script.get_heads())

    def current_heads(sync_conn: Connection) -> set[str]:
        return set(MigrationContext.configure(sync_conn).get_current_heads())

    current = await conn.run_sync(current_heads)
    if current == expected:
        return MigrationStatus.AT_HEAD
    known = {revision.revision for revision in script.walk_revisions()}
    if current - known:
        return MigrationStatus.UNKNOWN_REVISION
    return MigrationStatus.BEHIND


async def migrations_at_head(conn: AsyncConnection, ini_path: Path = DEFAULT_ALEMBIC_INI) -> bool:
    """Return whether the database revision equals the head of the migration scripts."""
    return await migration_status(conn, ini_path) is MigrationStatus.AT_HEAD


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
