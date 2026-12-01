# Architecture

PressLine collects production data from a (simulated) rotary tablet press,
validates and stores it, runs statistical process control, raises alarms,
manages batches through a signed release and keeps a tamper-evident audit trail.
This document describes how the parts fit together. Decisions and their
trade-offs are recorded in [`docs/adr/`](adr/); domain terms are explained in
the [glossary](domain-glossary.md).

## 1. Hexagonal layering

PressLine follows ports and adapters ([ADR 0001](adr/0001-hexagonal-architecture-and-pure-domain.md)).
The dependency rule is simple: **source code dependencies point inwards only**.

```mermaid
flowchart TB
    subgraph entry["Entry points (processes)"]
        api["pressline.api / pressline.web<br/>FastAPI, Jinja2, WebSocket"]
        ingestmain["pressline.ingest<br/>ingest worker"]
        sim["pressline.simulator<br/>OPC UA server + control API"]
        ops["pressline.seed / pressline.reset"]
    end
    subgraph app["Application layer"]
        services["pressline.services, pressline.auth<br/>pressline.audit.service, ingest pipeline"]
    end
    subgraph core["Core (pure, no I/O)"]
        ports["pressline.ports<br/>Protocols: DataSourceAdapter, repositories,<br/>UnitOfWork, EventPublisher, Clock"]
        domain["pressline.domain<br/>models, batch, spc, alarms,<br/>station_analysis, validation"]
        chain["pressline.audit.chain<br/>canonical JSON, hashing, verify"]
    end
    subgraph adapters["Adapters (implement ports)"]
        persistence["pressline.persistence<br/>SQLAlchemy, Alembic, LISTEN/NOTIFY"]
        sources["pressline.adapters<br/>OPC UA, CSV, REST push"]
    end
    entry --> app
    entry --> adapters
    app --> core
    adapters --> ports
    ports --> domain
    chain --> domain
```

- **Domain** (`pressline.domain`): frozen dataclasses and pure functions. SPC
  (X-bar/S limits from `c4(n)`, Cp/Cpk/Pp/Ppk, Nelson rules 1, 2, 3, 5), alarm
  rules, per-station deviation, validation and the batch state machine with
  the four-eyes rule. Standard library only, `mypy --strict`.
- **Audit chain** (`pressline.audit.chain`): canonical JSON, SHA-256 chaining
  and verification, also pure.
- **Ports** (`pressline.ports`): `Protocol`s for every side effect. Services
  depend on these, never on SQLAlchemy or asyncua.
- **Adapters**: SQLAlchemy repositories and unit of work, the `pg_notify`
  publisher and `LISTEN` client, and the data source adapters. Data sources are
  discovered through the `pressline.adapters` entry point group (`opcua`, `csv`,
  `rest` in `pyproject.toml`): a new source is a new package, not a core change.
- **Entry points**: the web application, the ingest worker, the simulator and
  the seed/reset commands wire adapters to services through configuration.

The rule is enforced, not just documented: `tests/unit/test_architecture.py`
parses every module of `domain`, `ports` and `audit/chain.py` and fails if one
imports anything outside the standard library and its allowed inner layers.

### Package map

| Package / module | Layer | Contents |
|---|---|---|
| `domain/` | core | `models`, `spc`, `alarms`, `station_analysis`, `validation`, `batch` (state machine, four-eyes), `errors` |
| `audit/chain.py` | core | canonical JSON, hashing, page-wise verification |
| `ports/` | core | `repositories` (all repository Protocols, `UnitOfWork`, `EventPublisher`), `data_source`, `clock` |
| `services/` | application | one use-case service per aggregate plus read models (`dashboard`, `batch_views`, `spc_metrics`), wired by `build_services` ([ADR 0014](adr/0014-application-services-audit-in-the-business-transaction.md)) |
| `auth/` | application | argon2 `passwords`, login and re-authentication (`service`), electronic `signatures` |
| `audit/service.py` | application | append inside the caller's transaction, chain verification |
| `ingest/` | application + entry point | `pipeline` (validate, dedupe, gaps, batch, persist, evaluate, notify), `evaluation`, `live` (the NOTIFY payload schema), `runner` and `__main__` (worker) |
| `adapters/` | adapter | `opcua_source`, `csv_source`, `rest_push_source`, `wire` (Pydantic wire schema), `backoff`, `registry` (entry points) |
| `persistence/` | adapter | `tables`, `repositories/` (one module per aggregate), `uow`, `notify` (`pg_notify` + `PgListener`), `policies`, `migrations`, `maintenance` |
| `api/` | entry point | `create_app`, middleware, sessions/CSRF (`security`), `problems`, `ratelimit`, `websocket` hub, `demo` proxy, `routers/` ([ADR 0015](adr/0015-api-error-model-and-middleware.md)) |
| `web/` | entry point | HTML `views/`, Jinja2 `templates/`, `static/` (CSS, `live.js`, vendored htmx and Chart.js) |
| `simulator/` | separate process | pure `model` and `faults`, `opcua_server`, `runtime` loop, `control_api` |
| `migrate.py`, `seed.py`, `reset.py` | entry points | rollback-safe migration, idempotent demo seed, nightly reset loop |

## 2. Runtime components

```mermaid
flowchart LR
    browser["Browser<br/>HTMX, Chart.js, live.js"]
    pushclient["REST client<br/>X-API-Key"]
    subgraph host["Docker host"]
        subgraph net["Compose network"]
            simulator["simulator<br/>OPC UA :4840<br/>control API :8100"]
            ingest["ingest<br/>OPC UA adapter + pipeline"]
            web["web<br/>uvicorn :8000"]
            db[("db<br/>PostgreSQL 16 + TimescaleDB")]
            migrate["migrate (one-shot)<br/>pressline.migrate + seed"]
            reset["reset (production)<br/>nightly demo reset"]
        end
    end
    simulator -- "OPC UA subscription" --> ingest
    ingest -- "INSERT + pg_notify (one transaction)" --> db
    db -- "LISTEN pressline_live" --> web
    web -- "SQL" --> db
    web -- "demo fault proxy (allowlist)" --> simulator
    browser -- "HTTPS + WebSocket" --> web
    pushclient -- "POST /api/v1/ingest/revolutions" --> web
    migrate --> db
    reset --> db
    reset -- "clear faults" --> simulator
```

| Service | Command | Responsibility |
|---|---|---|
| `db` | `timescale/timescaledb:2.17.2-pg16` | Relational data, measurement hypertable, event channel |
| `migrate` | `python -m pressline.migrate && python -m pressline.seed` | Rollback-safe schema migration (skips a database revision unknown to the image), data lifecycle policies, idempotent seed; exits |
| `simulator` | `python -m pressline.simulator` | Simulated press: OPC UA server and HTTP control API (fault injection) |
| `ingest` | `python -m pressline.ingest` | Runs the configured long-running data sources and the ingest pipeline |
| `web` | `uvicorn pressline.api.app:create_app --factory` | REST API, server-rendered UI, WebSocket live feed, CSV and REST ingest |
| `reset` | `python -m pressline.reset` | Production only: nightly re-seed at 03:00 Europe/Berlin |

All Python services share one image (multi-stage `Dockerfile`, non-root user
`pressline`, uid 10001). Startup order is expressed with `depends_on`: `db`
healthy, then `migrate` completed successfully, then `simulator`, `ingest` and
`web`. In development (`docker-compose.yml`) the web port is published on 8000;
the E2E override additionally publishes the control API for the test suite. In
production (`docker-compose.prod.yml`) only `web` is published, on
`127.0.0.1:8000`, behind Cloudflare Tunnel
([ADR 0007](adr/0007-single-host-deployment-behind-cloudflare-tunnel.md)).

Configuration comes from `config/pressline.yaml`, overridden by environment
variables with the prefix `PRESSLINE_` and `__` as nesting delimiter (for example
`PRESSLINE_DATABASE__URL`, `PRESSLINE_ADAPTERS` as JSON). In production
the web app refuses to start with the development secret key
(`Settings.validate_for_production`), and the seed refuses to run without an
admin password. Each production container receives only the secret it reads:
`web` the session key, `migrate` and `reset` the admin password, `simulator` and
`ingest` neither.

## 3. Data flow

Three sources feed one pipeline:

- **OPC UA** (live): the ingest worker subscribes to the simulator's
  `RevolutionId` node, the commit marker that is written after all arrays of a
  revolution ([ADR 0004](adr/0004-opcua-commit-marker-and-security-mode.md)),
  and reads the sibling nodes on each change. It reconnects with exponential
  backoff and never lets a connection loss crash the process.
- **CSV upload** (historical): operators upload a file in the web UI; every row
  is validated, and a revolution is imported all-or-nothing.
- **REST push**: external systems post `RevolutionRecord` JSON with an API key;
  duplicates are acknowledged with `"duplicate": true`.

```mermaid
sequenceDiagram
    autonumber
    participant S as Simulator OPC UA server
    participant A as OPC UA adapter
    participant P as Ingest pipeline
    participant DB as PostgreSQL
    participant W as web LISTEN connection
    participant B as Browser
    S->>S: write arrays and Timestamp, then RevolutionId
    S-->>A: data change on RevolutionId
    A->>S: read sibling nodes
    A->>P: RevolutionRecord
    P->>DB: BEGIN and lock the machine row
    P->>P: validate station count, finiteness, physical bounds
    alt invalid record
        P->>DB: INSERT rejected_records with reason
    else valid record
        P->>DB: INSERT revolutions ON CONFLICT DO NOTHING
        alt duplicate revolution id
            P->>P: nothing else to do
        else new revolution
            P->>P: gap check against last_revolution_id
            P->>DB: bulk INSERT measurements, advance last_revolution_id
            P->>DB: read baseline, recent subgroups, open alarm keys
            P->>P: evaluate limit, SPC, station and gap rules, de-duplicate
            P->>DB: INSERT new alarms
            P->>DB: pg_notify pressline_live with a compact summary
        end
    end
    P->>DB: COMMIT
    DB-->>W: NOTIFY delivered on commit
    W-->>B: WebSocket message on /ws/live
```

Per revolution the pipeline, in one transaction:

1. **validates** the record (station count matches the machine, every value
   finite, forces >= 0, weight > 0, UTC timestamp); invalid records are stored
   in `rejected_records` with a reason, never silently dropped;
2. **deduplicates** on `(machine_id, revolution_id)`;
3. **detects gaps** against `machines.last_revolution_id`, raising `DATA_GAP`
   with the missing range unless the jump is a counter discontinuity
   ([ADR 0009](adr/0009-revolution-id-continuity.md));
4. **assigns** the machine's `RUNNING` batch, if any;
5. **persists** the revolution with its subgroup statistics and the per-tablet
   measurements ([ADR 0010](adr/0010-data-model-deviations.md));
6. **evaluates** the alarm rules with domain functions and stores new alarms
   after de-duplication ([ADR 0011](adr/0011-alarm-semantics.md));
7. **notifies** through `pg_notify`, delivered only if the transaction commits.

Revolutions of one machine are serialised by the row lock, so gap detection
always sees a stable last id.

### SPC

One revolution is one subgroup (n = station count, 36 by default). The first 25
subgroups of a batch form the baseline for the X-bar/S control limits; Nelson
rules are evaluated only after that. Capability uses the within-subgroup sigma
(`S-bar / c4`) for Cp/Cpk and the overall sample standard deviation for Pp/Ppk.
Charts and capability read the subgroup statistics stored on `revolutions`, so
they keep working after the raw measurements expired.

## 4. Event channel: LISTEN/NOTIFY

PostgreSQL `LISTEN/NOTIFY` is the only event channel
([ADR 0002](adr/0002-postgres-listen-notify-instead-of-a-broker.md)).

- The publisher (`persistence/notify.py`, `PgEventPublisher`) queues
  `pg_notify('pressline_live', json)` in the ingest transaction. Payloads are
  compact summaries and must stay below 8000 bytes (`encode_payload` enforces
  it).
- The web service owns one dedicated asyncpg connection (`PgListener`) that
  reconnects with backoff (0.5 s to 10 s), detects silently dead connections
  with a periodic `SELECT 1` and buffers payloads in a bounded queue.
- A single broadcaster fans payloads out to the WebSocket clients of
  `/ws/live?machine=...`, with a heartbeat every 15 s. `live.js` reconnects with
  backoff.

Delivery is at-most-once: notifications sent while the listener reconnects are
lost. That is acceptable for a live view, whose current state can always be
loaded from the REST API; the database, not the event stream, is the source of
truth.

## 5. Batch lifecycle

```mermaid
stateDiagram-v2
    [*] --> PLANNED: create by operator or admin
    PLANNED --> RUNNING: start by operator
    RUNNING --> COMPLETED: complete by operator
    COMPLETED --> RELEASED: QA signs RELEASED
    COMPLETED --> REJECTED: QA signs REJECTED
    RELEASED --> [*]
    REJECTED --> [*]
    note right of RUNNING
        At most one RUNNING batch per machine,
        enforced by a partial unique index.
        Live measurements are assigned to it.
    end note
    note right of COMPLETED
        Signing requires role qa, re-entered
        username and password and a reason of at
        least 10 characters. Release is blocked by
        open HIGH alarms and by the four-eyes rule:
        whoever started the batch cannot release it.
    end note
```

The transitions are pure functions in `domain/batch.py` that return a new
`Batch`; services persist the result, write the audit entry and, for decisions,
the signature linked to that audit entry.

## 6. Data model

All timestamps are `timestamptz` in UTC, surrogate keys are
`bigint GENERATED BY DEFAULT AS IDENTITY`, and enumerations are `varchar` with a
`CHECK` constraint. The schema is created by Alembic
(`migrations/versions/20261201_0001_initial_schema.py`).

```mermaid
erDiagram
    users {
        bigint id PK
        text username UK
        text full_name
        text password_hash
        varchar role "operator, qa, admin"
        bool is_active
        timestamptz created_at
    }
    api_keys {
        bigint id PK
        text name
        text key_prefix "indexed"
        text key_hash "argon2"
        bigint created_by FK
        timestamptz created_at
        timestamptz revoked_at "nullable"
    }
    machines {
        bigint id PK
        text code UK
        text name
        int station_count
        bigint last_revolution_id "nullable"
        timestamptz created_at
    }
    products {
        bigint id PK
        text code UK
        text name
        float8 target_weight_mg
        float8 weight_lsl_mg
        float8 weight_usl_mg
        float8 main_force_min_kn
        float8 main_force_max_kn
        float8 ejection_force_max_n
        timestamptz created_at
        timestamptz updated_at
    }
    batches {
        bigint id PK
        text batch_number UK
        bigint product_id FK
        bigint machine_id FK
        varchar state "PLANNED to RELEASED or REJECTED"
        int planned_quantity
        timestamptz started_at
        timestamptz completed_at
        timestamptz decided_at
        bigint created_by FK
        bigint started_by FK "four-eyes rule"
        timestamptz created_at
    }
    revolutions {
        bigint machine_id PK, FK
        bigint revolution_id PK
        timestamptz ts
        bigint batch_id FK "nullable"
        float8 turret_speed_rpm
        varchar source "opcua, csv, rest"
        int station_count
        float8 weight_mean_mg
        float8 weight_std_mg
        float8 main_force_mean_kn
    }
    measurements {
        timestamptz ts "hypertable partition key"
        bigint machine_id FK
        bigint batch_id FK "nullable"
        bigint revolution_id FK
        int station
        float8 pre_force_kn
        float8 main_force_kn
        float8 ejection_force_n
        float8 weight_mg
        varchar source
    }
    alarms {
        bigint id PK
        bigint batch_id FK "nullable"
        bigint machine_id FK
        varchar code
        varchar severity "LOW, MEDIUM, HIGH"
        int station "nullable"
        text message
        jsonb details
        timestamptz raised_at
        varchar state "OPEN, ACKNOWLEDGED"
        bigint acknowledged_by FK "nullable"
        timestamptz acknowledged_at "nullable"
        text ack_comment "nullable"
    }
    rejected_records {
        bigint id PK
        timestamptz received_at
        varchar source
        jsonb payload
        text reason
    }
    audit_log {
        bigint id PK
        timestamptz ts
        bigint actor_user_id FK "nullable"
        text actor_label
        text action
        text entity_type
        text entity_id
        jsonb payload
        char64 prev_hash
        char64 hash UK
    }
    signatures {
        bigint id PK
        bigint user_id FK
        bigint batch_id FK
        varchar meaning "REVIEWED, RELEASED, REJECTED"
        text reason
        timestamptz signed_at
        bigint audit_log_id FK, UK
    }

    users ||--o{ api_keys : "creates"
    users ||--o{ batches : "creates, starts"
    products ||--o{ batches : "is made in"
    machines ||--o{ batches : "runs"
    machines ||--o{ revolutions : "produces"
    batches |o--o{ revolutions : "contains"
    revolutions ||--|{ measurements : "has one per station"
    batches |o--o{ measurements : "contains"
    machines ||--o{ alarms : "raises"
    batches |o--o{ alarms : "has"
    users |o--o{ alarms : "acknowledges"
    users |o--o{ audit_log : "acts in"
    users ||--o{ signatures : "signs"
    batches ||--o{ signatures : "is signed by"
    audit_log ||--o| signatures : "records"
```

Notes:

- `measurements` is a TimescaleDB hypertable (1-day chunks) without a primary
  key constraint; uniqueness is the index `(machine_id, revolution_id, station,
  ts)` ([ADR 0003](adr/0003-timescaledb-hypertable-for-measurements.md)).
  Compression and retention policies are applied outside the migrations
  ([ADR 0012](adr/0012-data-policies-outside-migrations.md)).
- `batches` has a partial unique index on `machine_id WHERE state = 'RUNNING'`.
- `audit_log` rejects `UPDATE`, `DELETE` and `TRUNCATE` through triggers and is
  hash-chained ([ADR 0005](adr/0005-hash-chained-append-only-audit-log.md)).
- `alarms` has a `CHECK` that acknowledged alarms carry actor, time and
  comment; `products` checks that LSL < USL and min force < max force.

## 7. Security model

- **Network**: in production nothing listens on a public interface. Cloudflare
  Tunnel is the only ingress; `web` binds to `127.0.0.1:8000`; the OPC UA server
  and the control API exist only on the compose network. Deployments arrive over
  SSH through Cloudflare Access with a service token
  ([ADR 0008](adr/0008-cd-over-ssh-through-cloudflare-access.md)).
- **Authentication**: argon2 password hashes; a signed, `HttpOnly`,
  `SameSite=Lax` session cookie (`Secure` in production); re-authentication
  for electronic signatures; argon2-hashed API keys with a lookup prefix for
  REST ingest.
- **Authorisation**: roles `operator`, `qa`, `admin`, checked in FastAPI
  dependencies. The batch rules (who may start, complete, release) live in the
  domain, so the API cannot bypass them.
- **Browser hardening**: CSP `default-src 'self'` (all assets vendored, no CDN,
  no inline scripts beyond configuration JSON), `frame-ancestors 'none'`,
  `X-Content-Type-Options`, `Referrer-Policy`, CSRF token for every
  state-changing form or HTMX request.
- **Abuse limits**: per-IP token buckets for login, demo faults, CSV upload and
  signatures; upload size limit 10 MB; the demo fault proxy forwards only an
  allowlist ([ADR 0013](adr/0013-sessions-csrf-rate-limiting-and-demo-proxy.md)).
- **Errors**: RFC 9457 problem documents from one exception mapping; internals
  are never leaked; the WebSocket checks session and `Origin`
  ([ADR 0015](adr/0015-api-error-model-and-middleware.md)).
- **Data integrity**: parameterised SQL only; append-only, hash-chained audit
  log; every rejected record is kept with its reason.
- **Secrets and runtime**: containers run as a non-root user; secrets exist
  only in the host's `.env`; GitHub holds only deployment access credentials.

The design is inspired by GMP / 21 CFR Part 11 principles (attributable
records, electronic signatures with meaning, audit trail). It is a demonstration
system and has not been validated for regulated use.

## 8. Time handling

- Everything is stored as `timestamptz` in UTC. Every database session runs with
  `TimeZone = UTC` (`persistence/db.py`), so SQL date arithmetic matches.
- Domain code never reads the clock: time arrives through the `Clock` port
  (`SystemClock` in production, `FixedClock` in tests and seeding). Incoming
  revolutions must carry timezone-aware UTC timestamps; batch transitions reject
  naive datetimes.
- Audit timestamps are hashed as UTC ISO-8601 with microseconds, the precision
  PostgreSQL keeps, so verification after a round trip is exact.
- The UI renders Europe/Berlin (`web.display_timezone`) with UTC on hover. The
  nightly reset is scheduled at 03:00 Europe/Berlin with `zoneinfo`, so it
  follows daylight saving time.
- Logs are structured JSON with UTC ISO timestamps. The container `TZ` variable
  only affects third-party output such as PostgreSQL logs, never application
  logic.

## 9. Testing and delivery

Unit and property tests cover the pure core; integration tests run repositories,
migrations, the pipeline, the API and the OPC UA path against a real TimescaleDB
started by testcontainers; Playwright journeys run against the full compose
stack. CI (`.github/workflows/ci.yml`) runs all of them plus an image build and
workflow linting; on `main` it publishes the image to GHCR, deploys over SSH and
runs the smoke suite against production. Details are in
[`docs/testing-strategy.md`](testing-strategy.md) and
[`docs/deployment.md`](deployment.md).

## 10. Deliberately out of scope

- Real PLC or machine integration and any writing to the machine. PressLine is
  read-only towards the press; only the simulator has a control API.
- Regulatory validation (IQ/OQ/PQ) or any claim of compliance.
- Multi-tenancy, SSO, OAuth, LDAP.
- Horizontal scaling. The web service runs as one process (in-memory rate
  limits, one `LISTEN` connection); the deployment target is one Docker host.
- Kubernetes manifests and public cloud deployment.
- Backups of production data; the demo environment is reset nightly by design.
- A SPA frontend framework.
- Durable event streaming; live events are best effort, the database is the
  source of truth.
