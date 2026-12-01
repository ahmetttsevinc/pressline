# ADR 0003: TimescaleDB hypertable for measurements

- Status: Accepted
- Date: 2026-12-01

## Context

Every station produces one tablet per revolution. With the default 36 stations
at 30 rpm that is 18 measurement rows per second, about 1.6 million per day; at
100 rpm about 5.2 million per day. Queries are almost always "one batch, a time
range" or "the last N revolutions". Old raw data is of little value in a demo,
but it must not slow down current queries, and disk space on the host is
limited (30 GB).

## Decision

Store per-tablet values in a TimescaleDB hypertable `measurements`, partitioned
on `ts` in chunks of one day, inside the same PostgreSQL 16 instance as all
other tables.

- Created in the initial Alembic migration with
  `create_hypertable(..., by_range('ts', INTERVAL '1 day'), create_default_indexes => false)`.
- Uniqueness is the index `(machine_id, revolution_id, station, ts)`. TimescaleDB
  requires the partitioning column in every unique index, so the table has no
  separate primary key constraint.
- `(batch_id, ts)` serves batch queries.
- Compression (segment by `machine_id, batch_id`, order by
  `ts DESC, revolution_id, station`) after 1 day and retention (drop chunks)
  after 7 days are configurable per environment and applied outside the
  migration (ADR 0012).
- Deduplication and gap detection do not use this table: they use the regular
  table `revolutions` (one row per revolution, primary key
  `(machine_id, revolution_id)`), which also stores the SPC subgroup statistics
  (ADR 0010).

## Consequences

- Time-range queries touch only the relevant chunks; dropping old data is a
  cheap chunk drop instead of a large `DELETE` with vacuum pressure.
- Compression keeps a week of raw data small on a homelab disk.
- One database engine for relational data, time series and events (ADR 0002).
- The image is pinned (`timescale/timescaledb:2.17.2-pg16`) because TimescaleDB
  extension upgrades need an explicit `ALTER EXTENSION` step.
- Some SQL is TimescaleDB-specific (hypertable creation, policies); tests run
  against the same image through testcontainers, so this is exercised in CI.

## Alternatives considered

- **Plain PostgreSQL with native declarative partitioning**: workable, but
  partition creation, compression and retention would have to be built by hand.
- **A dedicated time-series database (InfluxDB, QuestDB)**: a second datastore,
  no foreign keys to batches, and the transactional NOTIFY (ADR 0002) would be
  lost.
- **One row per revolution with array columns**: compact, but per-station
  queries and per-tablet limit checks become awkward and the CSV format (one row
  per tablet) would no longer map one to one.
