"""apply_data_policies: compression and retention follow DatabaseSettings idempotently."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline.config import DatabaseSettings
from pressline.persistence.policies import apply_data_policies

JOBS = text(
    "SELECT proc_name, job_id,"
    " coalesce(config ->> 'compress_after', config ->> 'drop_after') AS after"
    " FROM timescaledb_information.jobs WHERE hypertable_name = 'measurements'"
)


async def _jobs(engine: AsyncEngine) -> dict[str, tuple[int, str]]:
    async with engine.connect() as connection:
        rows = await connection.execute(JOBS)
        return {proc: (job_id, after) for proc, job_id, after in rows}


@pytest.fixture
async def no_policies(
    engine: AsyncEngine, database_settings: DatabaseSettings
) -> AsyncIterator[DatabaseSettings]:
    """Start and end without policies: the rest of the suite runs without retention."""
    await apply_data_policies(engine, database_settings)
    yield database_settings
    await apply_data_policies(engine, database_settings)


async def test_policies_are_added_once(engine: AsyncEngine, no_policies: DatabaseSettings) -> None:
    wanted = no_policies.model_copy(
        update={"measurements_compress_after_days": 1, "measurements_retention_days": 7}
    )
    await apply_data_policies(engine, wanted)
    first = await _jobs(engine)
    await apply_data_policies(engine, wanted)

    assert await _jobs(engine) == first, "a second run changes nothing"
    assert {proc: after for proc, (_, after) in first.items()} == {
        "policy_compression": "1 day",
        "policy_retention": "7 days",
    }
    async with engine.connect() as connection:
        compressed = await connection.scalar(
            text(
                "SELECT compression_enabled FROM timescaledb_information.hypertables"
                " WHERE hypertable_name = 'measurements'"
            )
        )
    assert compressed is True


async def test_policies_change_and_disappear_with_settings(
    engine: AsyncEngine, no_policies: DatabaseSettings
) -> None:
    await apply_data_policies(
        engine,
        no_policies.model_copy(
            update={"measurements_compress_after_days": 1, "measurements_retention_days": 7}
        ),
    )
    async with engine.begin() as connection:  # a connection joins the caller's transaction
        await apply_data_policies(
            connection,
            no_policies.model_copy(
                update={"measurements_compress_after_days": 2, "measurements_retention_days": None}
            ),
        )
    jobs = await _jobs(engine)
    assert {proc: after for proc, (_, after) in jobs.items()} == {"policy_compression": "2 days"}

    await apply_data_policies(engine, no_policies)
    assert await _jobs(engine) == {}
