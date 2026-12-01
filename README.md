# PressLine

PressLine is a modular data platform for rotary tablet presses. It reads
production data from a (simulated) press over OPC UA, from CSV files and from a
REST API, validates and stores it in PostgreSQL/TimescaleDB, runs statistical
process control, raises alarms, manages production batches, and keeps a
tamper-evident audit trail with electronic signatures for batch release. The
design is inspired by GMP / 21 CFR Part 11 principles; the system has not been
validated for regulated use.

![Live dashboard with a punch wear fault on station 7](docs/img/dashboard.png)

Live demo: <https://pressline.asevinc.com> (demo accounts are shown on the login page).

## What it demonstrates

| Responsibility of the role | Where to look |
|---|---|
| Modular platform, reusable components | Hexagonal core ([`domain/`](src/pressline/domain), [`ports/`](src/pressline/ports)); data sources are plug-ins discovered through entry points ([`adapters/registry.py`](src/pressline/adapters/registry.py)) |
| Backend services and interfaces | Use-case services ([`services/`](src/pressline/services)), REST API with OpenAPI and RFC 9457 errors ([`api/`](src/pressline/api)), WebSocket live feed |
| Integrating data sources and systems | OPC UA client with reconnect ([`opcua_source.py`](src/pressline/adapters/opcua_source.py)), CSV import, REST push with API keys, an OPC UA server simulating the press ([`simulator/`](src/pressline/simulator)) |
| Architecture, data models, standards | [Architecture](docs/architecture.md), 15 [ADRs](docs/adr), TimescaleDB schema with Alembic migrations ([`migrations/`](migrations)) |
| Automated tests and CI/CD | About 1,000 tests in five layers ([testing strategy](docs/testing-strategy.md)), GitHub Actions with build, deploy and production smoke tests ([`ci.yml`](.github/workflows/ci.yml)) |
| Technical documentation | This README, [glossary](docs/domain-glossary.md), [deployment runbook](docs/deployment.md) |

## Features

- **Ingest** from OPC UA (live), CSV upload (historical) and REST push, through
  one pipeline: validation, idempotent de-duplication, gap detection, batch
  assignment, persistence, alarm evaluation and a live notification, all in one
  database transaction. Invalid records are kept with their reason, never dropped.
- **Statistical process control**: X-bar/S charts with limits from an exact
  `c4(n)`, Cp/Cpk/Pp/Ppk, Nelson rules 1, 2, 3 and 5, and per-station deviation
  of the main compression force (a worn punch shows up here first).
- **Alarms** with de-duplication while open, and acknowledgement with a
  mandatory comment.
- **Batches**: PLANNED, RUNNING, COMPLETED, then RELEASED or REJECTED by QA with
  an electronic signature (re-entered username and password, meaning, reason).
  Release is blocked by open HIGH alarms; the person who started a batch cannot
  release it (four-eyes).
- **Audit trail**: every state-changing action is recorded in a SHA-256 hash
  chain that the database keeps append-only; a "Verify chain" button finds any
  row altered behind the application's back.
- **Live dashboard**: server-rendered pages (Jinja2, HTMX) with Chart.js charts
  fed by PostgreSQL `LISTEN/NOTIFY` over a WebSocket. No CDN, strict CSP.
- **Demo mode**: one-click demo logins and a control panel that injects faults
  into the simulated press.

| Batch detail with control charts and capability | Audit trail with chain verification |
|---|---|
| ![Batch detail](docs/img/batch-detail.png) | ![Audit trail](docs/img/audit-trail.png) |

## Quick start

Requirements: Docker with Compose v2. Then:

```bash
docker compose up --build
```

After about 20 seconds the dashboard at <http://localhost:8000> shows live data.

| Username | Password | Role | Can do |
|---|---|---|---|
| `operator` | `operator123!` | operator | create, start, complete batches; acknowledge alarms; import CSV |
| `qa` | `qa123456!` | qa | sign batch decisions; acknowledge alarms; audit trail |
| `qa2` | `qa223456!` | qa | a second QA account |
| `admin` | `admin123!` | admin | products, users, API keys, audit trail |

> **These are demo credentials** created by the seed for local use. In
> production (`PRESSLINE_ENV=prod`) the admin password comes from
> `PRESSLINE_ADMIN_PASSWORD`; the public demo shows only `operator` and `qa`.

Other URLs: API documentation at <http://localhost:8000/docs> (generated from
`/api/v1/openapi.json`), health at `/healthz`, readiness at `/readyz`, build
information at `/version`. `make down` stops the stack and deletes its data.

### A five-minute tour

1. Log in as **operator**. The dashboard shows the running batch, live force per
   station and mean tablet weight.
2. Open the **Demo control panel** and click "Simulate punch wear (station 7)".
   Within about half a minute (7 to 15 revolutions at 30 rpm) station 7 turns
   red and a `STATION_DEVIATION` alarm appears. Acknowledge it with a comment.
3. Open **Batches**, complete the running batch, plan and start a new one. After
   25 revolutions (the SPC baseline) the batch page shows X-bar and S charts,
   capability tiles and a per-station heatmap. Complete it.
4. Log out, log in as **qa**, open the completed batch and sign the release.
   Try a wrong password first: nothing is signed.
5. Open **Audit trail** and click "Verify chain": "Chain intact".
6. In a terminal, play a malicious database administrator: `make tamper-demo`
   rewrites a signature entry directly in PostgreSQL, bypassing the append-only
   trigger. Verify the chain again in the UI: "Chain broken at entry #N".
   `make tamper-restore` undoes it.

## Fault injection with curl

The simulator's control API is a test fixture and is not published by the
default compose file. The E2E override publishes it on port 8100 and runs the
simulator five times faster:

```bash
docker compose -f docker-compose.yml -f docker-compose.e2e.yml up --build -d --wait

curl -s localhost:8100/state                                   # rpm, state, active faults
curl -s -X POST localhost:8100/faults -H 'Content-Type: application/json' \
     -d '{"type": "punch_wear", "params": {"station": 7}}'     # -> {"fault_id": 1}
curl -s -X POST localhost:8100/faults -H 'Content-Type: application/json' \
     -d '{"type": "sticking", "params": {"station": 12, "rate_n_per_rev": 20}}'
curl -s -X PUT localhost:8100/machine/speed -H 'Content-Type: application/json' -d '{"rpm": 60}'
curl -s -X DELETE localhost:8100/faults/1
curl -s -X DELETE localhost:8100/faults                        # clear all
```

| Fault | Parameters (defaults) | Expected alarm |
|---|---|---|
| `punch_wear` | `station`, `rate_kn_per_rev` (0.2) | `STATION_DEVIATION` after about 7 to 15 revolutions |
| `fill_drift` | `rate_mg_per_rev` (1.0) | Nelson rules (once the batch baseline exists), then `WEIGHT_OUT_OF_SPEC` / `FORCE_LIMIT` after about 20 revolutions |
| `sticking` | `station`, `rate_n_per_rev` (10) | `EJECTION_HIGH` after 20 to 30 revolutions; machine `FAULT` at 1000 N |
| `noise_burst` | `duration_revs` (20), `factor` (4) | Possibly `SPC_RULE_1`; clearly visible on the S chart |
| `data_gap` | `revs` (5) | `DATA_GAP` with the missing revolution range |

## Other data sources

**REST push.** An admin creates an API key under *Admin* (the key is shown once).
Clients post one revolution or a list of up to 100; duplicates are reported, not
rejected:

```bash
curl -s -X POST localhost:8000/api/v1/ingest/revolutions \
     -H "X-API-Key: $PRESSLINE_API_KEY" -H 'Content-Type: application/json' \
     -d @revolution.json
# {"summary": {"accepted": 1, "duplicates": 0, "rejected": 0}, "results": [...]}
```

```json
{
  "machine_code": "PRESS01",
  "revolution_id": 42,
  "ts": "2026-12-01T08:00:00Z",
  "turret_speed_rpm": 30.0,
  "measurements": [
    {"station": 1, "pre_force_kn": 3.0, "main_force_kn": 20.0, "ejection_force_n": 340.0, "weight_mg": 500.0}
  ]
}
```

`measurements` must contain one entry per station (36 for `PRESS01`).

**CSV import.** On a batch page, operators can import historical data (max
10 MB). One row per tablet:

```text
machine_code,revolution_id,ts,turret_speed_rpm,station,pre_force_kn,main_force_kn,ejection_force_n,weight_mg
PRESS01,1001,2026-01-15T08:00:00+00:00,30.0,1,2.86,19.02,339.0,495.94
```

A revolution is imported all-or-nothing; the report lists every rejected line
with its reason. Samples: [`/static/samples/revolutions.csv`](src/pressline/web/static/samples/revolutions.csv)
and [one with an error](src/pressline/web/static/samples/revolutions_with_error.csv).

**A new kind of source** is a separate package, without changes to PressLine.
Implement the [`DataSourceAdapter`](src/pressline/ports/data_source.py) protocol
(`name`, `start()`, `revolutions()` yielding `RevolutionRecord`s, `stop()`),
register it as an entry point and name it in the configuration:

```toml
# pyproject.toml of your package
[project.entry-points."pressline.adapters"]
modbus = "pressline_modbus:ModbusAdapter"
```

```yaml
# config/pressline.yaml; the class is called as ModbusAdapter(name, **options)
adapters:
  - type: modbus
    name: press02-modbus
    options: {host: 10.0.0.12, machine_code: PRESS02}
```

The ingest worker starts every enabled adapter and feeds its revolutions into
the same pipeline.

## Running the tests

```bash
make install        # uv sync + pre-commit hooks (needs uv and Python 3.12)
make check          # ruff, format check, mypy, unit + property + integration tests, coverage gates
make e2e            # builds the stack with the E2E override, runs Playwright, tears it down
make smoke BASE_URL=http://localhost:8000   # read-only checks, also safe against production
```

Integration tests start TimescaleDB with testcontainers and therefore need
Docker. Coverage gates: 80 % overall, 90 % for `domain` and `audit` (currently
about 96 % and 100 %). The optional k6 script
[`loadtest/k6/api_read.js`](loadtest/k6/api_read.js) measures the two heaviest
read endpoints; it is not part of CI. Details: [testing strategy](docs/testing-strategy.md).

## Configuration

Defaults live in [`config/pressline.yaml`](config/pressline.yaml). Every value can
be overridden by an environment variable with the prefix `PRESSLINE_` and `__`
as the nesting delimiter:

```bash
PRESSLINE_SIMULATOR__RPM=60
PRESSLINE_SPC__STATION_THRESHOLD_PCT=3
PRESSLINE_DATABASE__MEASUREMENTS_RETENTION_DAYS=14
PRESSLINE_DEMO_MODE=false
```

See [`.env.example`](.env.example) for local overrides and
[`.env.prod.example`](.env.prod.example) for production.

## Project structure

```text
src/pressline/
  domain/        pure models and rules: SPC, alarms, batch state machine, validation
  ports/         Protocols for repositories, data sources, clock
  audit/         hash chain (pure) and audit service
  services/      use cases, one per aggregate, plus read models
  auth/          passwords, login, electronic signatures
  adapters/      OPC UA, CSV and REST data sources; entry point registry
  ingest/        ingest pipeline and worker
  persistence/   SQLAlchemy tables and repositories, LISTEN/NOTIFY, data policies
  api/           FastAPI app, middleware, REST routers, WebSocket
  web/           HTML views, templates, static assets (vendored htmx, Chart.js)
  simulator/     simulated press: model, faults, OPC UA server, control API
  migrate.py, seed.py, reset.py
migrations/      Alembic
tests/           unit, property, integration, e2e, smoke
deploy/          remote deploy script, cloudflared reference config
docs/            architecture, testing strategy, glossary, deployment, ADRs
```

## Documentation

- [Architecture](docs/architecture.md): layers, runtime components, data flow,
  diagrams, data model, security, time handling.
- [Testing strategy](docs/testing-strategy.md) and [domain glossary](docs/domain-glossary.md).
- [Deployment runbook](docs/deployment.md): homelab VM, Cloudflare Tunnel, CI/CD, rollback.

| ADR | Decision |
|---|---|
| [0001](docs/adr/0001-hexagonal-architecture-and-pure-domain.md) | Hexagonal architecture with a pure, I/O-free domain |
| [0002](docs/adr/0002-postgres-listen-notify-instead-of-a-broker.md) | PostgreSQL `LISTEN/NOTIFY` instead of a message broker |
| [0003](docs/adr/0003-timescaledb-hypertable-for-measurements.md) | TimescaleDB hypertable for measurements |
| [0004](docs/adr/0004-opcua-commit-marker-and-security-mode.md) | OPC UA "commit marker" pattern; security mode for demo and production |
| [0005](docs/adr/0005-hash-chained-append-only-audit-log.md) | Hash-chained, append-only audit log |
| [0006](docs/adr/0006-server-rendered-ui-with-htmx.md) | Server-rendered UI with HTMX instead of a SPA |
| [0007](docs/adr/0007-single-host-deployment-behind-cloudflare-tunnel.md) | Single Docker host behind Cloudflare Tunnel |
| [0008](docs/adr/0008-cd-over-ssh-through-cloudflare-access.md) | CD over SSH through Cloudflare Access; expand/contract migrations |
| [0009](docs/adr/0009-revolution-id-continuity.md) | Revolution ids that keep increasing across simulator restarts |
| [0010](docs/adr/0010-data-model-deviations.md) | Data model deviations from the original spec (stored subgroup statistics, ...) |
| [0011](docs/adr/0011-alarm-semantics.md) | Alarm semantics: aggregation, Nelson rule evaluation, de-duplication |
| [0012](docs/adr/0012-data-policies-outside-migrations.md) | Retention and compression policies outside Alembic |
| [0013](docs/adr/0013-sessions-csrf-rate-limiting-and-demo-proxy.md) | Sessions, CSRF, rate limiting and the demo fault proxy |
| [0014](docs/adr/0014-application-services-audit-in-the-business-transaction.md) | Application services; audit entry in the business transaction |
| [0015](docs/adr/0015-api-error-model-and-middleware.md) | API error model (RFC 9457) and middleware |

## Tech stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async) with asyncpg, Alembic,
PostgreSQL 16 with TimescaleDB, asyncua, Jinja2, HTMX, Chart.js, structlog,
argon2-cffi. Tooling: uv, ruff, mypy, pytest, Hypothesis, testcontainers,
Playwright, GitHub Actions, Docker Compose, Cloudflare Tunnel.

## Limitations

- The press is simulated. PressLine has never talked to a real PLC; it is
  read-only towards the machine by design.
- Inspired by GMP / 21 CFR Part 11 principles; not validated (no IQ/OQ/PQ) and
  not suitable for regulated production use.
- One instance: rate limits are kept in memory and the web service runs as a
  single process.
- Sessions live in signed cookies, so logout cannot revoke a copied cookie
  before it expires (8 hours).
- The public demo is reset every night at 03:00 Europe/Berlin; there are no backups.
- OPC UA runs without security in the demo (production would use
  `Basic256Sha256` with certificates, see ADR 0004).

## License

[MIT](LICENSE)
