# Domain glossary

PressLine models the production data of a rotary tablet press. This page gives
just enough of the domain to read the code and the UI. All numbers are
illustrative simulation defaults, configurable, and are **not** specifications
of any real machine.

## The machine in one paragraph

A rotary tablet press has a rotating **turret** with N **stations** (PressLine
simulates 36). Each station has an upper punch, a lower punch and a die. During
one revolution every station produces one tablet: powder is filled into the die,
**pre-compressed**, **main-compressed** and the finished tablet is ejected. One
revolution therefore yields one tablet per station, and PressLine treats it as
one statistical subgroup.

At constant punch gap, main compression force rises roughly linearly with the
fill weight. That is why force, which is measured for every tablet in-process, is
used as a proxy for tablet weight, which in reality is only sampled.

| Measured value | Unit | Per | Typical simulated range |
|---|---|---|---|
| `pre_force_kn` | kN | tablet | 1 to 5 |
| `main_force_kn` | kN | tablet | 5 to 40 |
| `ejection_force_n` | N | tablet | 100 to 800 |
| `weight_mg` | mg | tablet | target 500, tolerance +/- 5 % |
| `turret_speed_rpm` | rpm | machine | 10 to 100 |
| `state` | - | machine | `STOPPED`, `RUNNING`, `FAULT` |

## Terms

### Machine

- **Turret**: The rotating table of the press that carries the dies and guides the punches.
  One full turn is one *revolution*; its speed is the turret speed in rpm.

- **Station**: One punch/die set on the turret, numbered 1..N. Every station makes one tablet
  per revolution, so per-station analysis can single out one faulty tool.

- **Punch**: The steel tool that compresses the powder in the die, one upper and one lower
  punch per station. A worn punch produces lower force at the same fill, which
  is what the simulator's `punch_wear` fault models.

- **Die**: The cavity in the turret into which powder is filled and in which the tablet
  is formed. Its diameter and the punch positions define the tablet's shape.

- **Fill depth**: How far the lower punch is lowered while the die is filled; it determines how
  much powder, and therefore what tablet weight, ends up in the die. A drifting
  fill depth shows up as drifting weight and force on all stations
  (`fill_drift` fault).

- **Pre-compression**: A first, lighter compression that removes air and pre-forms the tablet before
  main compression. Recorded as `pre_force_kn`.

- **Main compression**: The compression step that gives the tablet its final thickness and hardness.
  Its force (`main_force_kn`) correlates with fill weight and is the key
  in-process signal.

- **Ejection force**: The force needed to push the finished tablet out of the die. A rising ejection
  force on one station indicates sticking material or a damaged die
  (`sticking` fault, `EJECTION_HIGH` alarm).

### Production

- **Batch**: A defined quantity of one product made on one machine, with the lifecycle
  `PLANNED -> RUNNING -> COMPLETED -> RELEASED | REJECTED`. Measurements are
  assigned to the machine's running batch; at most one batch per machine runs.

- **Recipe / product**: The product definition a batch is made to: target weight, weight
  specification limits, main force limits and maximum ejection force (for
  example `PARA-500`: 500 mg, 475 to 525 mg, 10 to 30 kN, at most 600 N).

- **Specification limits (LSL / USL)**: The lower and upper limits a product characteristic must meet, set by the
  product definition. A tablet outside them is out of specification
  (`WEIGHT_OUT_OF_SPEC`), whatever the process statistics say.

### Statistical process control

- **SPC (statistical process control)**: Monitoring a process with statistics so that unusual variation is detected
  before it produces out-of-specification product. PressLine uses one
  revolution as a subgroup and, because n > 10, an X-bar/S chart for the
  tablet weight.

- **Control limits (LCL / UCL)**: The limits of natural process variation, computed from the process itself
  (the first 25 subgroups of a batch): `UCL/LCL = X-bar-bar +/- A3 * S-bar` for
  the mean chart, `B4 * S-bar` and `B3 * S-bar` for the S chart, with constants
  derived from `c4(n)`. They are not specification limits: a process can be in
  control and still out of specification, or the other way round.

- **Cp**: Potential capability: `(USL - LSL) / (6 * sigma_within)`, where
  `sigma_within = S-bar / c4` is estimated from the variation inside subgroups.
  It ignores where the process is centred.

- **Cpk**: Actual capability: `min(USL - mean, mean - LSL) / (3 * sigma_within)`, using
  the same within-subgroup sigma. It drops when the mean moves towards a limit;
  `Cpk <= Cp` always. 1.33 or more is commonly regarded as capable (green in the
  UI), below 1.0 as not capable (red).

- **Pp**: Process performance: like Cp, but with the overall sample standard deviation
  of all individual values, which also contains the variation between subgroups
  (drift, shifts).

- **Ppk**: Like Cpk, but with the overall sigma. A Ppk well below Cpk means the process
  moves between subgroups even though each revolution on its own is tight.

- **Nelson rules**: Pattern tests on a control chart that signal non-random behaviour. PressLine
  evaluates four of them on the subgroup mean weight, at the newest point, with
  sigma being the standard deviation of a subgroup mean:
  rule 1, one mean beyond 3 sigma (outside the control limits);
  rule 2, nine consecutive means strictly on the same side of the center line;
  rule 3, six consecutive means strictly increasing or strictly decreasing;
  rule 5, two of three consecutive means beyond 2 sigma on the same side
  (alarm codes `SPC_RULE_1`, `_2`, `_3`, `_5`).

### Data integrity

- **Audit trail**: A chronological, attributable record of every state-changing action: who did
  what, when, to which object, with before/after values where relevant.
  PressLine's audit log is append-only in the database and hash-chained, so
  later modification is detectable (ADR 0005).

- **Electronic signature**: A signature executed in the system that binds a person, a moment and a meaning
  (here `RELEASED` or `REJECTED`, with a reason) to a record. PressLine requires
  re-entering username and password at the moment of signing, links the
  signature to its audit entry and enforces that the person who started a batch
  cannot release it (four-eyes principle).

- **ALCOA+**: A widely used set of data integrity principles: data should be Attributable,
  Legible, Contemporaneous, Original and Accurate, plus Complete, Consistent,
  Enduring and Available. PressLine illustrates several of them, for example
  completeness through `DATA_GAP` alarms and rejected-record storage, and
  attributability through the audit trail. Its design is inspired by
  GMP / 21 CFR Part 11 principles; it is not a validated system.

## Alarm codes

| Code | Trigger | Severity |
|---|---|---|
| `WEIGHT_OUT_OF_SPEC` | a tablet weight outside the product LSL/USL | HIGH |
| `FORCE_LIMIT` | main force outside the product force limits | HIGH |
| `EJECTION_HIGH` | ejection force above the product limit | MEDIUM |
| `SPC_RULE_1` | Nelson rule 1 | HIGH |
| `SPC_RULE_2` | Nelson rule 2 | MEDIUM |
| `SPC_RULE_3` | Nelson rule 3 | MEDIUM |
| `SPC_RULE_5` | Nelson rule 5 | MEDIUM |
| `STATION_DEVIATION` | a station's mean main force over the last 10 revolutions deviates more than 5 % from the turret mean | MEDIUM |
| `DATA_GAP` | missing revolution ids | LOW |

Details on aggregation and de-duplication are in ADR 0011.
