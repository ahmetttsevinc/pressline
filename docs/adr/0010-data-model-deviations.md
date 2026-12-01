# ADR 0010: Data model deviations from the PRD

- Status: Accepted
- Date: 2026-12-01

## Context

Section 10 of the PRD sketches the schema. Implementing the features exposed a
few gaps: control charts over long batches, raw data retention, the four-eyes
rule, lookup of hashed API keys and the cost of changing enumerations.

## Decision

1. **Subgroup statistics on `revolutions`.** Besides the PRD columns, each
   revolution row stores `station_count`, `weight_mean_mg`, `weight_std_mg`
   (sample standard deviation, n - 1) and `main_force_mean_kn`, computed once at
   ingest. Control limits, X-bar/S charts and Cp/Cpk read one row per subgroup
   (indexed by `(batch_id, revolution_id)`) instead of aggregating 36 raw
   measurements per point, and they keep working after the 7-day retention has
   dropped the raw measurements of an old batch.
2. **`batches.started_by`** (nullable, references `users`). The four-eyes rule
   ("whoever started the batch cannot release it") needs to know who started
   it; `created_by` is a different person in general.
3. **`api_keys.key_prefix`** (indexed). Keys are stored as argon2 hashes, which
   are salted and therefore not searchable. The first characters of the key are
   stored in clear text, so a request is checked against the few hashes with the
   same prefix instead of all of them.
4. **Enumerations as `varchar` plus `CHECK` constraint** instead of native
   PostgreSQL enum types (role, batch state, alarm code, severity, alarm state,
   signature meaning, source). Adding a value is a constraint change in a normal
   migration rather than `ALTER TYPE`, which has transaction restrictions and
   cannot drop values. The migration spells out the allowed values instead of
   importing them from the domain, so revision 0001 always creates the same
   schema.
5. **Additional integrity constraints**: `measurements (machine_id,
   revolution_id)` references `revolutions`; `alarms` has a `CHECK` that an
   acknowledged alarm has actor, time and comment; `audit_log.hash` and
   `prev_hash` must be 64 lowercase hex characters.
6. **Repositories as a package** (`persistence/repositories/`, one module per
   aggregate) instead of a single `repositories.py`, keeping every module well
   below the 400-line guideline.

## Consequences

- Chart and capability queries are cheap and independent of raw data retention.
  The price is redundancy: subgroup statistics could be recomputed from the
  measurements while those still exist. They are written in the same
  transaction, so they cannot diverge.
- API key verification costs one argon2 check per matching prefix, not one per
  stored key.
- Enum typos in SQL are caught by the `CHECK`, but the database does not expose
  the allowed values as a type.

## Alternatives considered

- **A TimescaleDB continuous aggregate for subgroup statistics**: elegant, but
  refreshed asynchronously (charts would lag) and subject to the same retention
  questions.
- **Native PostgreSQL enums**: stricter typing, harder evolution.
- **Deterministic (unsalted) key hashes such as HMAC-SHA256 for API keys**:
  allows direct lookup and is a valid design for high-entropy keys; argon2 plus
  prefix keeps one password-hashing primitive across the code base.
