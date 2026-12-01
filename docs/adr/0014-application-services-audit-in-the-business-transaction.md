# ADR 0014: Application services, with the audit entry in the business transaction

- Status: Accepted
- Date: 2026-12-01

## Context

Every state-changing action must leave an audit entry (PRD 11.2), and the audit
trail is a hash chain in which each entry references the hash of the previous
one (ADR 0005). If the business change and its audit entry were written in
separate transactions, a crash between the two would leave either an
unaudited change or an entry for a change that never happened. Several writers
(web requests, the ingest worker, the seed) append concurrently.

## Decision

1. **One application service per aggregate** (`pressline/services/`:
   users, API keys, products, batches, alarms, CSV imports, plus read models for
   the dashboard and batch detail). A service method is one use case: it
   validates input, enforces the role and domain rules (`pressline/domain`),
   persists, and audits, in **one** `UnitOfWork`. FastAPI routers and HTML views
   only parse input, call the service and render the result.
2. **The audit entry joins the caller's transaction.** `AuditService.append`
   takes the caller's unit of work, takes the chain lock
   (`pg_advisory_xact_lock`), reads the chain head, reserves the next id and
   inserts the entry. The entry commits or rolls back together with the change.
   The advisory lock is taken last, after the business rows are locked, so all
   writers acquire locks in the same order.
3. **Authentication failures are audited, not hidden.** A failed login writes
   `LOGIN_FAILURE` with the attempted username; a failed signature
   re-authentication writes `SIGNATURE_FAILED` and nothing else (no signature,
   no state change). Other refused signatures (wrong state, open HIGH alarm,
   four-eyes) raise a domain error without an audit entry, because nothing was
   attempted on behalf of a verified person.
4. **Login enumeration resistance.** Unknown usernames are verified against a
   dummy argon2 hash so that timing does not reveal which accounts exist, and
   every failure returns the same message. The specific reason is written only
   to the audit payload.
5. **System actors.** Master data created by the seed is attributed to the actor
   label `system:seed` rather than to the admin account, because no person did
   it; the nightly reset writes `SYSTEM_RESET` as the first entry of the new
   chain.

## Consequences

- An audit entry exists if and only if its change was committed; the 20-way
  concurrent append test (`test_concurrent_audit_appends_produce_single_chain`)
  shows appends never fork the chain.
- Appends are serialised. At the volumes of a single press (a handful of user
  actions per minute; measurements are not audited) this costs nothing
  measurable.
- Audit timestamps follow the service clock. The seed moves a `FixedClock` along
  a historical batch timeline, so the chain's timestamps are not monotonic;
  verification relies on ids and hashes, not on time.

## Alternatives considered

- **Database triggers writing the audit log**: they see rows, not intent (who
  signed, what the reason was), and hashing in PL/pgSQL would duplicate the
  canonical JSON logic of `audit/chain.py`.
- **An outbox and an asynchronous audit writer**: decouples latency but adds a
  window in which a committed change has no audit entry yet.
