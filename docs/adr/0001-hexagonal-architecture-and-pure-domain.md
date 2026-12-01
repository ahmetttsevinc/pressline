# ADR 0001: Hexagonal architecture and pure domain

- Status: Accepted
- Date: 2026-12-01

## Context

PressLine combines several technologies that change at different speeds: an
OPC UA client, CSV and REST ingest, PostgreSQL/TimescaleDB, a FastAPI web
application and a press simulator. The valuable part is the logic in the middle:
statistical process control, alarm rules, the batch lifecycle with its four-eyes
rule and the audit hash chain. That logic must be easy to test exhaustively
(including property-based tests) and easy to read for a reviewer who does not
want to wade through framework code.

## Decision

Use a hexagonal (ports and adapters) structure with one dependency rule:
**dependencies point inwards**.

- `pressline.domain` is the core: frozen dataclasses (`models.py`), the batch
  state machine (`batch.py`), SPC (`spc.py`), alarm rules (`alarms.py`),
  per-station analysis and validation. It imports only the standard library.
  Statistics are written in plain Python (`math`, `statistics`); numpy is not
  used.
- `pressline.audit.chain` (hash chain and verification) is pure as well and may
  import only the domain.
- `pressline.ports` declares `Protocol`s for everything with side effects:
  `DataSourceAdapter`, the repositories, `UnitOfWork`, `EventPublisher` and
  `Clock`. Ports may import the domain, nothing else.
- Everything else is an adapter or an entry point: SQLAlchemy persistence,
  the data source adapters (discovered through the `pressline.adapters` entry
  point group), the ingest process, the API and UI, the simulator.
- Time is injected through the `Clock` port, so no domain function reads the
  system clock.

The rule is enforced by `tests/unit/test_architecture.py`, which parses every
module of `domain`, `ports` and `audit/chain.py` with `ast` and fails if it
imports anything other than the standard library or an allowed inner layer
(relative imports are rejected too). `mypy --strict` applies to the same
packages.

## Consequences

- The core is tested in milliseconds without a database, network or event loop
  (`tests/unit/domain`, `tests/property`). Integration tests cover the adapters
  against real infrastructure instead of mocking frameworks.
- Adapters translate at the edges: ORM rows to domain dataclasses, OPC UA nodes
  and CSV rows to `RevolutionRecord`. This is some extra code, written once per
  boundary.
- A new data source is a new package registering an entry point; the core does
  not change.
- A violation of the layering shows up as a failing unit test, not as a review
  comment months later.

## Alternatives considered

- **Framework-centric layering** (FastAPI handlers calling ORM models directly):
  less code at first, but SPC and alarm logic would depend on the session and be
  testable only against a database.
- **Django**: batteries included, but its ORM-centric model works against a pure
  domain and it brings no advantage for OPC UA or TimescaleDB.
- **numpy in `spc.py`**: allowed by the PRD, but subgroups are small (n = 36)
  and pure Python keeps the core dependency-free and easy to read.
