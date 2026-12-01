"""``python -m pressline.migrate``: upgrade, no-op at head, skip a newer (unknown) revision."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline.config import DatabaseSettings, Settings
from pressline.migrate import MigrateOutcome, migrate
from pressline.persistence.db import create_engine
from pressline.persistence.migrations import MigrationStatus, migration_status

SCRATCH_DATABASE = "pressline_migrate_test"


@pytest.fixture
async def scratch_settings(
    engine: AsyncEngine, database_settings: DatabaseSettings
) -> AsyncIterator[Settings]:
    """Settings pointing at a new, empty database that is dropped afterwards."""
    admin = engine.execution_options(isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DATABASE}"))
        await connection.execute(text(f"CREATE DATABASE {SCRATCH_DATABASE}"))
    url = make_url(database_settings.url).set(database=SCRATCH_DATABASE)
    yield Settings(
        database=database_settings.model_copy(
            update={"url": url.render_as_string(hide_password=False)}
        )
    )
    async with admin.connect() as connection:
        await connection.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DATABASE} WITH (FORCE)"))


async def status_of(settings: Settings, alembic_ini: Path) -> MigrationStatus:
    engine = create_engine(settings.database)
    try:
        async with engine.connect() as connection:
            return await migration_status(connection, alembic_ini)
    finally:
        await engine.dispose()


async def set_revision(settings: Settings, revision: str) -> None:
    engine = create_engine(settings.database)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE alembic_version SET version_num = :r"), {"r": revision}
            )
    finally:
        await engine.dispose()


async def test_migrate_upgrades_an_empty_database_and_is_idempotent(
    scratch_settings: Settings, alembic_ini: Path
) -> None:
    assert await status_of(scratch_settings, alembic_ini) is MigrationStatus.BEHIND

    first = await migrate(scratch_settings, ini_path=alembic_ini)
    second = await migrate(scratch_settings, ini_path=alembic_ini)

    assert first is MigrateOutcome.UPGRADED
    assert second is MigrateOutcome.ALREADY_AT_HEAD
    assert await status_of(scratch_settings, alembic_ini) is MigrationStatus.AT_HEAD


async def test_migrate_leaves_a_newer_schema_alone(
    scratch_settings: Settings, alembic_ini: Path
) -> None:
    await migrate(scratch_settings, ini_path=alembic_ini)
    await set_revision(scratch_settings, "f00dfeedbeef")

    outcome = await migrate(scratch_settings, ini_path=alembic_ini)

    assert outcome is MigrateOutcome.SKIPPED_UNKNOWN_REVISION
    assert await status_of(scratch_settings, alembic_ini) is MigrationStatus.UNKNOWN_REVISION
    assert MigrationStatus.UNKNOWN_REVISION.compatible
    assert not MigrationStatus.BEHIND.compatible
