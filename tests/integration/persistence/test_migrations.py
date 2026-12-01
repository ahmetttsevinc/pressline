"""The Alembic migrations create exactly the schema the ORM mappings describe."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline.persistence.migrations import migrations_at_head, run_migrations
from pressline.persistence.tables import Base


async def test_database_is_at_head(engine: AsyncEngine, alembic_ini: Path) -> None:
    async with engine.connect() as connection:
        assert await migrations_at_head(connection, ini_path=alembic_ini)


async def test_schema_matches_orm_mappings(engine: AsyncEngine) -> None:
    def differences(connection: Connection) -> list[object]:
        return list(compare_metadata(MigrationContext.configure(connection), Base.metadata))

    async with engine.connect() as connection:
        assert await connection.run_sync(differences) == []


async def test_measurements_is_a_hypertable_with_daily_chunks(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        interval = await connection.scalar(
            text(
                "SELECT time_interval FROM timescaledb_information.dimensions"
                " WHERE hypertable_name = 'measurements' AND column_name = 'ts'"
            )
        )
    assert interval == timedelta(days=1)


async def test_audit_log_guard_triggers_exist(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        triggers = await connection.scalars(
            text(
                "SELECT tgname FROM pg_trigger"
                " WHERE tgrelid = 'audit_log'::regclass AND NOT tgisinternal ORDER BY tgname"
            )
        )
        assert list(triggers) == ["audit_log_no_truncate", "audit_log_no_update_or_delete"]


async def test_downgrade_to_base_and_upgrade_to_head(
    engine: AsyncEngine, alembic_ini: Path
) -> None:
    try:
        async with engine.begin() as connection:
            await run_migrations(connection, "base", downgrade=True, ini_path=alembic_ini)
            remaining = await connection.scalar(
                text(
                    "SELECT count(*) FROM information_schema.tables"
                    " WHERE table_schema = 'public' AND table_name <> 'alembic_version'"
                )
            )
            assert remaining == 0
            assert not await migrations_at_head(connection, ini_path=alembic_ini)
            await run_migrations(connection, "head", ini_path=alembic_ini)
            assert await migrations_at_head(connection, ini_path=alembic_ini)
    finally:
        # Pooled connections may hold statements prepared against the dropped tables.
        await engine.dispose()
