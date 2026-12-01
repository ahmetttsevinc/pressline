# ADR 0012: Retention and compression policies outside Alembic revisions

- Status: Accepted
- Date: 2026-12-01

## Context

The PRD asks for a TimescaleDB retention policy (drop measurement chunks older
than `measurements_retention_days`, default 7) and a compression policy (after
1 day), "both configurable; tests run without retention". Alembic revisions are
immutable history: a revision applies exactly once and should produce the same
schema everywhere. Policies, however, differ per environment (production keeps
7 days, E2E and integration tests keep everything) and may be tuned later
without a schema change.

## Decision

The migrations create the hypertable but no policies. A separate, idempotent step
`pressline.persistence.policies.apply_data_policies` brings the database in
line with `DatabaseSettings`:

- enables compression on `measurements` (segment by `machine_id, batch_id`,
  order by `ts DESC, revolution_id, station`) when a compression interval is
  configured,
- adds, changes or removes the compression and retention jobs so that their
  intervals match the settings (`None` removes a policy),
- leaves a policy untouched if it already has the requested interval, and logs
  every change.

It runs at migrate/seed time, i.e. on every start of the stack. The E2E override
sets both settings to `null`.

## Consequences

- Changing retention is a configuration change and a restart, not a migration.
- Tests and production share one schema history while differing in data
  lifecycle.
- Compression, once enabled, stays enabled (TimescaleDB cannot disable it while
  compressed chunks exist); removing the policy only stops new compression.
- Only raw measurements are subject to retention. Subgroup statistics on
  `revolutions` (ADR 0010) keep charts of old batches working.

## Alternatives considered

- **Policies inside an Alembic revision**: one fixed interval for every
  environment, and every tuning becomes a new revision.
- **Alembic revision reading settings at migration time**: makes the schema
  history depend on the environment that happened to run it.
- **Manual SQL in the runbook**: easy to forget, invisible in code review.
