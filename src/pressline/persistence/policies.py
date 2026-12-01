"""TimescaleDB data lifecycle policies for the ``measurements`` hypertable.

Policies are deployment configuration, not schema: they differ between
environments (tests run without retention), so the migration does not create
them. ``apply_data_policies`` brings the database in line with
``DatabaseSettings`` and is safe to run on every start (the seed step does).

Only raw measurements are subject to retention. ``revolutions`` keeps the SPC
subgroup statistics, so charts and capability of old batches keep working.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pressline.config import DatabaseSettings
from pressline.logging import get_logger

HYPERTABLE = "measurements"

# segmentby: queries filter by machine and batch, so one segment holds the
# tablets of one batch. orderby: must cover the remaining columns of the unique
# index (revolution_id, station, ts) and matches the read order.
_ENABLE_COMPRESSION = text(
    "ALTER TABLE measurements SET ("
    " timescaledb.compress,"
    " timescaledb.compress_segmentby = 'machine_id, batch_id',"
    " timescaledb.compress_orderby = 'ts DESC, revolution_id, station')"
)
_COMPRESSION_ENABLED = text(
    "SELECT compression_enabled FROM timescaledb_information.hypertables"
    " WHERE hypertable_schema = current_schema() AND hypertable_name = :name"
)
_POLICY_INTERVAL = text(
    "SELECT coalesce(config ->> 'compress_after', config ->> 'drop_after')::interval"
    " FROM timescaledb_information.jobs"
    " WHERE proc_name = :proc AND hypertable_schema = current_schema()"
    " AND hypertable_name = :name"
)
_ADD_COMPRESSION = text(
    "SELECT add_compression_policy(:name, compress_after => make_interval(days => :days))"
)
_REMOVE_COMPRESSION = text("SELECT remove_compression_policy(:name, if_exists => true)")
_ADD_RETENTION = text(
    "SELECT add_retention_policy(:name, drop_after => make_interval(days => :days))"
)
_REMOVE_RETENTION = text("SELECT remove_retention_policy(:name, if_exists => true)")

_log = get_logger(__name__)


async def apply_data_policies(
    target: AsyncConnection | AsyncEngine, settings: DatabaseSettings
) -> None:
    """Enable compression and add, change or remove the measurement policies.

    ``None`` for ``measurements_compress_after_days`` or
    ``measurements_retention_days`` removes that policy. Idempotent: a policy
    that already has the requested interval is left untouched. Compression
    settings, once enabled, stay enabled; disabling them is impossible while
    compressed chunks exist, and without a policy no new chunks get compressed.

    Given an engine, the changes run in their own transaction; given a
    connection, they join the caller's transaction.
    """
    if isinstance(target, AsyncEngine):
        async with target.begin() as connection:
            await _apply(connection, settings)
    else:
        await _apply(target, settings)


async def _apply(connection: AsyncConnection, settings: DatabaseSettings) -> None:
    compress_after = settings.measurements_compress_after_days
    if compress_after is not None:
        await _enable_compression(connection)
    await _set_policy(
        connection,
        "policy_compression",
        compress_after,
        add=_ADD_COMPRESSION,
        remove=_REMOVE_COMPRESSION,
    )
    await _set_policy(
        connection,
        "policy_retention",
        settings.measurements_retention_days,
        add=_ADD_RETENTION,
        remove=_REMOVE_RETENTION,
    )


async def _enable_compression(connection: AsyncConnection) -> None:
    if await connection.scalar(_COMPRESSION_ENABLED, {"name": HYPERTABLE}):
        return
    await connection.execute(_ENABLE_COMPRESSION)
    _log.info("compression_enabled", hypertable=HYPERTABLE)


async def _set_policy(
    connection: AsyncConnection,
    proc_name: str,
    days: int | None,
    *,
    add: TextClause,
    remove: TextClause,
) -> None:
    current: timedelta | None = await connection.scalar(
        _POLICY_INTERVAL, {"proc": proc_name, "name": HYPERTABLE}
    )
    wanted = None if days is None else timedelta(days=days)
    if current == wanted:
        return
    if current is not None:
        await connection.execute(remove, {"name": HYPERTABLE})
    if days is not None:
        await connection.execute(add, {"name": HYPERTABLE, "days": days})
    previous_days = None if current is None else current.days
    _log.info("data_policy_changed", policy=proc_name, previous_days=previous_days, days=days)
