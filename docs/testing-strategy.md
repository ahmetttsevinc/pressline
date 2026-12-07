# Testing strategy

PressLine is tested in five layers. Each layer has one job, runs where it is
cheapest, and stays out of the jobs of the others. The guiding rule is: **test
logic where it is pure, test integration against the real thing, and keep the
browser for journeys only.**

| Layer | Tooling | Scope | Size | Runs in | Command |
|---|---|---|---|---|---|
| Unit | pytest | domain, audit chain, simulator model, adapters, services with fakes, API helpers | ~540 tests | < 10 s | `make test-unit` |
| Property | Hypothesis | SPC and audit chain invariants, CSV round trip | 11 properties | < 10 s | `make test-unit` |
| Integration | pytest + testcontainers (TimescaleDB) | migrations, repositories, pipeline, services, API, web views, OPC UA path | ~430 tests | ~5 min | `make test-integration` |
| E2E | pytest-playwright vs compose stack | six critical user journeys | 6 tests | ~40 s (+ stack build) | `make e2e` |
| Smoke | httpx + Playwright | read-mostly health checks, safe for production | 8 tests | < 10 s | `make smoke BASE_URL=...` |

`make check` runs lint, type check, unit, property and integration tests with
the coverage gates. Integration tests need Docker; E2E and smoke tests need a
running stack and are skipped with a clear message when no `--base-url` is
given, so a plain `uv run pytest` never hangs.

## Unit tests: the pure core

The domain (`pressline.domain`) and the audit chain (`pressline.audit.chain`)
contain the rules that matter most (SPC limits, capability indices, Nelson
rules, alarm de-duplication, the batch state machine with the four-eyes rule,
hashing) and have no I/O. They are tested directly, fast and exhaustively:
coverage of both packages is 100 % line and branch, and the gate is 90 %.

The statistics are checked against published reference values, not against
themselves: `c4(n)` against the standard table (n = 2, 5, 10, 25), and the
derived A3, B3, B4 constants for n = 5 and n = 25.

Unit tests deliberately **do not** test SQL, HTTP or OPC UA behaviour through
mocks. A mocked repository proves only that the code calls the mock; those
paths are covered by integration tests instead. Fakes are used where they are
cheap and honest (in-memory unit of work for service rules, a fake adapter
distribution for the entry point registry).

## Property tests: invariants instead of examples

Hypothesis generates thousands of inputs per property. The invariants
(`tests/property/`):

- `Cpk <= Cp` for any data and valid spec limits.
- `Cp` is invariant under shifting all data; `Cpk` is maximal when the mean is
  centred between the limits.
- Scaling data and spec limits by `a > 0` leaves `Cp` and `Cpk` unchanged.
- `LCL_x < center < UCL_x` whenever the subgroups vary.
- `c4(n)` is strictly increasing and lies in (0, 1).
- Nelson rules give the same answer for data mirrored around the centre line.
- A generated audit chain verifies; it still verifies after a JSON round trip
  of the payloads (as PostgreSQL `jsonb` does); **any** single-field mutation
  of any entry is detected at that entry or the next one.
- Random valid `RevolutionRecord`s survive serialisation to CSV and parsing back.

These are the properties a reviewer would otherwise have to trust; example
tests can only show that the formulas work for the numbers someone thought of.

## Determinism

- Domain code never reads the clock; time comes through the `Clock` port, and
  tests use `FixedClock`.
- The simulator model owns its `random.Random(seed)`. Same seed and same fault
  schedule produce byte-identical output
  (`test_simulator_is_deterministic_for_same_seed`); tuning tests assert, over
  several seeds, that normal operation raises no false `STATION_DEVIATION` and
  that each fault triggers its alarm within the expected number of revolutions.
- The E2E stack runs the simulator with a fixed seed at 5x speed.

## Integration tests: the real database

Repositories, migrations, the ingest pipeline, services, the HTTP API and the
HTML views run against **real PostgreSQL 16 with TimescaleDB**, started once per
session by testcontainers (`tests/integration/conftest.py`). Each test starts
from an empty, migrated schema (`truncate_all`). There is no SQLite stand-in:
the code relies on hypertables, partial unique indexes, `ON CONFLICT`, advisory
locks, triggers, `jsonb` and `LISTEN/NOTIFY`, none of which a substitute would
exercise honestly.

What this layer proves, among others:

- Migrations upgrade, downgrade and match the ORM metadata exactly (Alembic
  `compare_metadata`), and rollback safety: an unknown (newer) database revision
  is skipped by `pressline.migrate` and accepted by `/readyz`.
- The append-only trigger rejects `UPDATE`, `DELETE` and `TRUNCATE` on
  `audit_log`; a row altered behind the trigger's back is found by the verify
  endpoint; 20 concurrent appends produce one valid chain.
- The pipeline is idempotent, records gaps, stores rejected records with a
  reason, raises and de-duplicates alarms, and publishes a NOTIFY summary that
  reaches a `PgListener` only after commit. A throughput test pushes 500
  revolutions x 36 stations and asserts the p95 transaction time stays below
  100 ms (measured: about 16 ms on a workstation).
- The OPC UA adapter reads consecutive revolutions from an in-process simulator
  (`tests/support/simulator.py`) and reconnects after the server is stopped and
  restarted on the same port.
- The API is driven through the ASGI app with its real lifespan (httpx
  `ASGITransport`): every endpoint, role denials, CSRF rejection, problem+json
  shape, keyset pagination, rate limiting with `Retry-After`, security headers,
  session cookie flags, the demo proxy against a fake simulator, and the
  WebSocket path from `pg_notify` to a connected client.
- The HTML views render for the right roles, redirect or refuse for the wrong
  ones, and no template contains external URLs, inline scripts, inline styles
  or inline event handlers (the CSP would block them).

## E2E tests: journeys in a real browser

`tests/e2e/` runs Chromium against the full compose stack
(`docker-compose.yml` + `docker-compose.e2e.yml`). The journeys follow PRD 14.4:

1. The operator sees live data that changes between two observations.
2. A `punch_wear` fault injected on station 7 through the simulator control API
   produces a `STATION_DEVIATION` alarm for station 7 on the dashboard within
   20 seconds; the operator acknowledges it with a comment; the audit trail
   contains the `ALARM_ACKNOWLEDGED` entry for that alarm.
3. Batch lifecycle: create, start, wait for the SPC baseline, complete; the
   operator cannot sign; QA with a wrong password gets an error and no
   signature is created; QA signs the release and the batch shows RELEASED with
   the signer.
4. Four-eyes: the operator sees no sign form and a hand-crafted signature POST
   with a valid session and CSRF token is refused with 403. (Starting needs role
   operator and signing role QA, so the UI never offers both to one account;
   the domain rule itself is tested in the unit and service layers.)
5. QA verifies the audit chain and sees "Chain intact: N entries verified".
6. A CSV file with one invalid row is imported and the report names the line.

Rules the suite follows:

- **No sleeps.** Only Playwright auto-waiting and `expect(...)` with explicit
  timeouts. Server-rendered pages that need fresh data are reloaded inside a
  bounded loop whose wait is itself a Playwright wait.
- **Page objects** (`tests/e2e/pages/`) hide every selector. All selectors are
  `data-testid` attributes, so markup and styling can change freely.
- **Independence.** Each test logs in with fresh browser contexts, creates its
  own batches with unique numbers, generates its own CSV with fresh revolution
  ids, clears simulator faults in a fixture finalizer, and leaves PRESS01 with
  a running batch. The suite passes in reverse order on an already used stack.
- **Console guard.** Any browser console error or uncaught page error fails the
  test, which also catches Content Security Policy violations.
- **Traces on failure.** `make e2e` and CI record Playwright traces for failed
  tests (`--tracing retain-on-failure`) and keep the compose logs.

## Smoke tests: safe against production

`tests/smoke/` runs after every deployment and every six hours against
`https://pressline.asevinc.com`. It injects no faults and writes nothing except
the login audit entries of the demo accounts: health, readiness and version
(matching the deployed git SHA when `EXPECTED_GIT_SHA` is set), security
headers, a 401 problem for anonymous API calls, at least two live dashboard
updates within 15 s, Cp/Cpk tiles and a signature on the seeded RELEASED batch,
and an intact audit chain.

## Coverage gates

`make test` runs unit, property and integration tests in one coverage run and
enforces two gates: at least 80 % overall (`--cov-fail-under=80`) and at least
90 % for `pressline.domain` and `pressline.audit`. CI runs the same target, so
the gate in CI is the gate on a workstation. At the time of writing the totals are
about 96 % overall and 100 % for the domain and audit chain.

## Static checks

- `ruff` (lint and format) and `mypy`, strict for `domain`, `audit` and `ports`.
- `tests/unit/test_architecture.py` parses the core with `ast` and fails if the
  domain, the audit chain or the ports import anything outside the standard
  library and their allowed inner layers: the hexagonal dependency rule is a
  test, not a convention.
- CI additionally runs `actionlint` and `shellcheck` on the workflows and the
  deploy script.

## PRD-named tests

| Test | Location |
|---|---|
| `test_nelson_rule_2_triggers_on_nine_points_above_center` | `tests/unit/domain/test_spc.py` |
| `test_nelson_rule_3_ignores_five_increasing_points` | `tests/unit/domain/test_spc.py` |
| `test_station_deviation_detects_punch_wear_after_window` | `tests/unit/domain/test_alarm_rules.py` |
| `test_alarm_not_reraised_while_open` | `tests/unit/domain/test_alarm_rules.py` |
| `test_batch_cannot_be_released_with_open_high_alarm` | `tests/unit/domain/test_batch_lifecycle.py` |
| `test_four_eyes_same_user_cannot_start_and_release` | `tests/unit/domain/test_batch_lifecycle.py` |
| `test_only_one_running_batch_per_machine` | `tests/integration/persistence/test_batches.py` |
| `test_audit_log_update_is_rejected_by_trigger` | `tests/integration/persistence/test_audit_and_signatures.py` |
| `test_tampered_audit_row_detected_by_verify_endpoint` | `tests/integration/api/test_api_alarms_audit.py` |
| `test_concurrent_audit_appends_produce_single_chain` | `tests/integration/services/test_service_audit.py` |
| `test_duplicate_revolution_is_idempotent` | `tests/integration/persistence/test_measurements.py` (repository) and `tests/integration/ingest/test_ingest_pipeline.py` (pipeline) |
| `test_data_gap_creates_alarm_with_missing_range` | `tests/integration/ingest/test_ingest_pipeline.py` |
| `test_opcua_adapter_reconnects_after_server_restart` | `tests/integration/ingest/test_opcua_adapter.py` |
| `test_csv_import_rejects_revolution_atomically` | `tests/unit/adapters/test_csv_adapter.py` |
| `test_signature_requires_reauthentication` | `tests/integration/services/test_service_signatures.py` |
| `test_api_key_ingest_rejected_without_key` | `tests/integration/api/test_api_ingest.py` |
| `test_simulator_is_deterministic_for_same_seed` | `tests/unit/simulator/test_simulator_model.py` |

## Known gaps

- The OPC UA adapter is tested against the project's own simulator, not against
  a third-party OPC UA server or a real PLC.
- `PgListener` reconnection is tested by terminating its backend, not by a long
  network partition.
- The proxy-header path behind `cloudflared` is unit-tested; it is exercised
  for real only by the production smoke suite.
- The k6 load script (`loadtest/k6/api_read.js`) is optional and not part of CI.
- Browser coverage is Chromium only.
