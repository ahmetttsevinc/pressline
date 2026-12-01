"""Schema migrations that are safe to run by any image: ``python -m pressline.migrate``.

Plain ``alembic upgrade head`` fails when the database is at a revision the
image does not know, which is exactly the situation after rolling back to the
previous image: the newer image already migrated the schema. Because
migrations follow expand/contract and stay compatible for one release (see
``docs/deployment.md``), the older image can run against that schema; it only
must not try to migrate it. So this entry point:

- upgrades to head when the database is behind (or empty),
- does nothing when it is already at head,
- logs a warning and exits successfully when the database is at an unknown
  (newer) revision.

The check and the upgrade run in one transaction under an advisory lock, so
two migrators started at the same time cannot both upgrade.
"""

from __future__ import annotations

import asyncio
from enum import StrEnum
from pathlib import Path
from typing import Final

from sqlalchemy import text

from pressline.config import Settings, get_settings
from pressline.logging import configure_logging, get_logger
from pressline.persistence.db import create_engine
from pressline.persistence.migrations import (
    DEFAULT_ALEMBIC_INI,
    MigrationStatus,
    migration_status,
    run_migrations,
)

MIGRATION_LOCK_KEY: Final = 0x50_4C_4D_49  # "PLMI"; distinct from the audit chain lock

_log = get_logger(__name__)


class MigrateOutcome(StrEnum):
    """What ``migrate`` did."""

    UPGRADED = "upgraded"
    ALREADY_AT_HEAD = "already_at_head"
    SKIPPED_UNKNOWN_REVISION = "skipped_unknown_revision"


async def migrate(settings: Settings, *, ini_path: Path = DEFAULT_ALEMBIC_INI) -> MigrateOutcome:
    """Bring the configured database to this image's head unless it is newer (see module doc)."""
    engine = create_engine(settings.database, application_name="pressline-migrate")
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY}
            )
            status = await migration_status(connection, ini_path)
            if status is MigrationStatus.UNKNOWN_REVISION:
                _log.warning(
                    "migrations_skipped_unknown_revision",
                    detail="the database was migrated by a newer image; "
                    "expand/contract keeps it compatible, leaving the schema unchanged",
                )
                return MigrateOutcome.SKIPPED_UNKNOWN_REVISION
            if status is MigrationStatus.AT_HEAD:
                _log.info("migrations_already_at_head")
                return MigrateOutcome.ALREADY_AT_HEAD
            await run_migrations(connection, "head", ini_path=ini_path)
        _log.info("migrations_upgraded_to_head")
        return MigrateOutcome.UPGRADED
    finally:
        await engine.dispose()


def main() -> None:
    """Command line entry point."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    asyncio.run(migrate(settings))


if __name__ == "__main__":
    main()
