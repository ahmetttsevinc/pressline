# ADR 0009: Revolution id continuity across source restarts

- Status: Accepted
- Date: 2026-12-01

## Context

Revolutions are deduplicated on `(machine_id, revolution_id)` (primary key of
`revolutions`, `ON CONFLICT DO NOTHING`), and a jump of the id raises a
`DATA_GAP` alarm. Both rules assume that ids only ever increase.

A simulator that counts from 1 after every restart breaks that assumption: after
a container restart or a deployment, every new revolution would collide with an
id already stored and be **silently dropped as a duplicate** until the counter
passed the old maximum. Real machines show the same behaviour when a PLC counter
is reset. The PRD does not cover this case.

## Decision

1. **The simulator derives its first revolution id from the wall clock**:
   `int(unix_time * 100)` (`simulator/runtime.py`, `initial_revolution_id`).
   The id therefore grows by 100 per second of wall time, while the simulator
   produces at most 100 rpm x speed factor 5 = about 8.3 revolutions per second.
   Whatever happened before a restart, the new first id is larger than every id
   issued earlier. A fixed `simulator.start_revolution_id` can be configured
   for tests.
2. **The ingest pipeline treats a large jump as a counter discontinuity, not as
   lost data.** If more than `ingest.max_gap_revolutions` (default 1000) ids
   are missing, `domain.alarms.data_gap_alarm` returns no alarm; smaller gaps
   raise `DATA_GAP` with the missing range. Duplicates and older ids never raise
   a gap alarm.

## Consequences

- Restarts and redeployments never cause silent data loss through false
  duplicates, and they do not flood the alarm list with gaps of millions of ids.
- Ids are large (about 1.8 x 10^11 in 2026). They fit easily in `bigint`, in
  OPC UA `UInt64` and in a JavaScript number (below 2^53).
- A genuine outage longer than 1000 revolutions (33 minutes at 30 rpm) is not
  reported as a `DATA_GAP`. This trade-off is deliberate and configurable; the
  gap is still visible in the data.
- A real data source with a resetting counter would additionally need an epoch
  or session component in its key; the wall-clock start is specific to the
  simulator.

## Alternatives considered

- **Persist the last id in the simulator** (volume or database): couples the
  simulator to storage and still fails when that state is lost.
- **Read `machines.last_revolution_id` at simulator start**: the simulator would
  depend on the PressLine database, which a real machine never does.
- **Add a source session id to the dedupe key**: correct for real machines, but
  a schema and protocol change for a problem the simulator can avoid.
- **Raise `DATA_GAP` for every jump**: every restart would produce an alarm with
  a meaningless range.
