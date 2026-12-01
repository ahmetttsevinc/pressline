# ADR 0011: Alarm semantics

- Status: Accepted
- Date: 2026-12-01

## Context

Section 9.2 of the PRD lists the alarm codes and their triggers, but leaves open
how often an alarm fires, what happens when many stations violate a limit at
once, and at which point in a series a Nelson rule "fires". The simulator's
`FAULT` state is mentioned but not defined.

## Decision

All rules are pure functions in `domain/alarms.py`, `domain/spc.py` and
`domain/station_analysis.py`, evaluated by the ingest pipeline once per stored
revolution.

1. **Tablet limit alarms aggregate.** For each limit rule (`WEIGHT_OUT_OF_SPEC`,
   `FORCE_LIMIT`, `EJECTION_HIGH`) violations on up to three stations raise one
   alarm per station. More than three affected stations raise a single
   turret-wide alarm (`station` empty) whose details list the stations and the
   value range. Many stations at once point to a turret-wide cause (fill drift,
   wrong recipe), and one alarm says that more clearly than 36.
2. **Nelson rules are evaluated at the newest point only.** Each rule answers
   "does it fire at the most recent subgroup mean?" given the recent means in
   chronological order. Rules apply to the subgroup mean weight, with
   sigma = sigma of a subgroup mean (`S-bar / c4 / sqrt(n)`), and only once the
   batch has its baseline (first 25 subgroups by default).
   - Rule 1: newest mean outside the X-bar control limits.
   - Rule 2: the last 9 means strictly on one side of the center line; a mean
     exactly on the center line breaks the run.
   - Rule 3: the last 6 means strictly increasing or strictly decreasing (five
     steps); a repeated value breaks the trend.
   - Rule 5: 2 of the last 3 means beyond 2 sigma on the same side, where the
     newest mean must itself be one of them, so the same pattern is not
     reported again one revolution later.
3. **De-duplication key `(code, station)` per machine and batch.** A candidate
   is dropped while an alarm with the same code and station (empty for
   turret-wide alarms) is still `OPEN` for the same batch; duplicates within one
   evaluation are dropped too. After acknowledgement the condition can raise a
   new alarm.
4. **Station deviation** compares each station's mean main force over the last
   10 revolutions with the unweighted mean of all station means and fires above
   5 %. Nothing fires before a full window exists.
5. **Data gaps** report the missing range; see ADR 0009 for discontinuities.
6. **Simulator `FAULT` state.** A revolution with an ejection force of 1000 N or
   more trips the simulated press into `FAULT` (an interlock, well above the
   600 N product limit of `PARA-500`); it then produces no revolutions. Removing
   a fault, clearing all faults or starting the machine resets the trip; if the
   cause is still active it trips again on the next revolution. With default
   parameters only `sticking` gets there, after about 65 revolutions, long after
   `EJECTION_HIGH` has fired.

## Consequences

- An operator sees one alarm per problem rather than one per revolution, and a
  turret-wide problem is not buried under per-station noise.
- Point-wise rule evaluation is stateless and easy to test; the de-duplication
  against open alarms provides the memory.
- A condition that persists after acknowledgement raises a fresh alarm; that is
  intended, as acknowledgement means "seen", not "fixed".

## Alternatives considered

- **One alarm per violating tablet**: floods the list (36 alarms per revolution
  under fill drift).
- **Evaluating Nelson rules over whole windows and reporting every matching
  point**: re-reports the same pattern on consecutive revolutions.
- **Time-based alarm suppression**: hides recurrences that operators should see.
