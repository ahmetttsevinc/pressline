"""Alarm rules: pure functions that turn data into ``AlarmCandidate`` values.

The ingest pipeline calls these once per revolution, de-duplicates the result
against the alarms that are still open (``deduplicate``) and persists the rest.
Messages are shown verbatim in the UI; ``details`` is stored as JSON, so it
only ever contains JSON-native values (str, int, float, bool, lists, dicts).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pressline.domain import spc
from pressline.domain.models import (
    AlarmCandidate,
    AlarmCode,
    Product,
    RevolutionRecord,
    Severity,
    TabletMeasurement,
)
from pressline.domain.spc import ControlLimits
from pressline.domain.station_analysis import DEFAULT_THRESHOLD_PCT, station_deviations

SEVERITY: Mapping[AlarmCode, Severity] = {
    AlarmCode.WEIGHT_OUT_OF_SPEC: Severity.HIGH,
    AlarmCode.FORCE_LIMIT: Severity.HIGH,
    AlarmCode.EJECTION_HIGH: Severity.MEDIUM,
    AlarmCode.SPC_RULE_1: Severity.HIGH,
    AlarmCode.SPC_RULE_2: Severity.MEDIUM,
    AlarmCode.SPC_RULE_3: Severity.MEDIUM,
    AlarmCode.SPC_RULE_5: Severity.MEDIUM,
    AlarmCode.STATION_DEVIATION: Severity.MEDIUM,
    AlarmCode.DATA_GAP: Severity.LOW,
}
"""Severity of every alarm code (PRD section 9.2)."""

MAX_STATION_ALARMS = 3
"""Up to this many affected stations, a limit violation raises one alarm per station.

Beyond that the problem is turret-wide (fill drift, wrong recipe) and a
single aggregate alarm with ``station=None`` is more useful than a flood.
"""

DEFAULT_STATION_WINDOW = 10
"""Revolutions the station deviation rule averages over."""

DEFAULT_MAX_GAP = 1000
"""Largest number of missing revolutions still reported as a data gap.

A bigger jump of the revolution counter is treated as a counter discontinuity
(for example a restarted data source), not as lost data.
"""

AlarmKey = tuple[AlarmCode, int | None]
"""De-duplication key of an alarm: its code and station (``None`` if turret-wide)."""


@dataclass(frozen=True, slots=True)
class _LimitRule:
    """A per-tablet limit check. Every rule has an upper limit; ``low=None`` means none below."""

    code: AlarmCode
    title: str
    unit: str
    value: Callable[[TabletMeasurement], float]
    low: float | None
    high: float

    def violated_by(self, value: float) -> bool:
        return value > self.high or (self.low is not None and value < self.low)

    def limits_text(self) -> str:
        if self.low is None:
            return f"limit {self.high:g} {self.unit}"
        return f"limits {self.low:g} to {self.high:g} {self.unit}"


def _limit_rules(product: Product) -> tuple[_LimitRule, ...]:
    return (
        _LimitRule(
            code=AlarmCode.WEIGHT_OUT_OF_SPEC,
            title="Tablet weight out of spec",
            unit="mg",
            value=lambda m: m.weight_mg,
            low=product.weight_lsl_mg,
            high=product.weight_usl_mg,
        ),
        _LimitRule(
            code=AlarmCode.FORCE_LIMIT,
            title="Main compression force outside limits",
            unit="kN",
            value=lambda m: m.main_force_kn,
            low=product.main_force_min_kn,
            high=product.main_force_max_kn,
        ),
        _LimitRule(
            code=AlarmCode.EJECTION_HIGH,
            title="Ejection force too high",
            unit="N",
            value=lambda m: m.ejection_force_n,
            low=None,
            high=product.ejection_force_max_n,
        ),
    )


def tablet_limit_alarms(record: RevolutionRecord, product: Product) -> list[AlarmCandidate]:
    """Check every tablet of a revolution against the product's weight and force limits.

    For each rule: violations on at most ``MAX_STATION_ALARMS`` stations give
    one candidate per station; more give a single turret-wide candidate that
    lists the affected stations in ``details``.
    """
    candidates: list[AlarmCandidate] = []
    for rule in _limit_rules(product):
        violations = {
            m.station: rule.value(m) for m in record.measurements if rule.violated_by(rule.value(m))
        }
        if not violations:
            continue
        if len(violations) <= MAX_STATION_ALARMS:
            candidates.extend(
                _station_limit_alarm(rule, record.revolution_id, station, value)
                for station, value in sorted(violations.items())
            )
        else:
            candidates.append(_turret_limit_alarm(rule, record.revolution_id, violations))
    return candidates


def _limit_details(rule: _LimitRule, revolution_id: int) -> dict[str, Any]:
    return {"revolution_id": revolution_id, "unit": rule.unit, "low": rule.low, "high": rule.high}


def _station_limit_alarm(
    rule: _LimitRule, revolution_id: int, station: int, value: float
) -> AlarmCandidate:
    return AlarmCandidate(
        code=rule.code,
        severity=SEVERITY[rule.code],
        station=station,
        message=(
            f"{rule.title} at station {station}: {value:.1f} {rule.unit} "
            f"({rule.limits_text()}), revolution {revolution_id}"
        ),
        details={**_limit_details(rule, revolution_id), "value": value},
    )


def _turret_limit_alarm(
    rule: _LimitRule, revolution_id: int, violations: Mapping[int, float]
) -> AlarmCandidate:
    stations = sorted(violations)
    lowest, highest = min(violations.values()), max(violations.values())
    return AlarmCandidate(
        code=rule.code,
        severity=SEVERITY[rule.code],
        station=None,
        message=(
            f"{rule.title} at {len(stations)} stations: {lowest:.1f} to {highest:.1f} "
            f"{rule.unit} ({rule.limits_text()}), revolution {revolution_id}"
        ),
        details={
            **_limit_details(rule, revolution_id),
            "stations": stations,
            "min_value": lowest,
            "max_value": highest,
        },
    )


_SPC_DESCRIPTIONS: Mapping[AlarmCode, str] = {
    AlarmCode.SPC_RULE_1: "Nelson rule 1: subgroup mean weight beyond the 3 sigma control limits",
    AlarmCode.SPC_RULE_2: "Nelson rule 2: 9 consecutive subgroup mean weights on one side of the "
    "center line",
    AlarmCode.SPC_RULE_3: "Nelson rule 3: 6 consecutive subgroup mean weights steadily increasing "
    "or decreasing",
    AlarmCode.SPC_RULE_5: "Nelson rule 5: 2 of 3 subgroup mean weights beyond 2 sigma on the "
    "same side",
}


def spc_alarms(
    recent_means: Sequence[float], limits: ControlLimits, *, revolution_id: int
) -> list[AlarmCandidate]:
    """Evaluate Nelson rules 1, 2, 3 and 5 at the newest subgroup mean.

    ``recent_means`` is chronological (oldest first) and should hold at least
    ``spc.RULES_HISTORY`` means so every rule can see its full window. Only
    call this once a baseline (and therefore ``limits``) exists.
    """
    fired = {
        AlarmCode.SPC_RULE_1: spc.nelson_rule_1(recent_means, limits),
        AlarmCode.SPC_RULE_2: spc.nelson_rule_2(recent_means, limits),
        AlarmCode.SPC_RULE_3: spc.nelson_rule_3(recent_means),
        AlarmCode.SPC_RULE_5: spc.nelson_rule_5(recent_means, limits),
    }
    return [
        AlarmCandidate(
            code=code,
            severity=SEVERITY[code],
            message=f"{_SPC_DESCRIPTIONS[code]} (revolution {revolution_id}, "
            f"mean {recent_means[-1]:.2f} mg)",
            details={
                "revolution_id": revolution_id,
                "latest_mean": recent_means[-1],
                "center": limits.center,
                "ucl_x": limits.ucl_x,
                "lcl_x": limits.lcl_x,
                "sigma_mean": limits.sigma_mean,
            },
        )
        for code, is_fired in fired.items()
        if is_fired
    ]


def station_deviation_alarms(
    station_means: Mapping[int, float],
    *,
    revolution_count: int,
    window: int = DEFAULT_STATION_WINDOW,
    threshold_pct: float = DEFAULT_THRESHOLD_PCT,
) -> list[AlarmCandidate]:
    """Raise one candidate per station whose mean main force deviates from the turret mean.

    ``station_means`` are the means over the last ``window`` revolutions;
    ``revolution_count`` is how many revolutions were available. Until a full
    window exists the means are too noisy to judge, so nothing is raised.
    """
    if revolution_count < window:
        return []
    return [
        AlarmCandidate(
            code=AlarmCode.STATION_DEVIATION,
            severity=SEVERITY[AlarmCode.STATION_DEVIATION],
            station=deviation.station,
            message=(
                f"Station {deviation.station} main force deviates {deviation.deviation_pct:+.1f} % "
                f"from the turret mean ({deviation.station_mean:.2f} kN vs "
                f"{deviation.turret_mean:.2f} kN over the last {window} revolutions)"
            ),
            details={
                "station_mean_kn": deviation.station_mean,
                "turret_mean_kn": deviation.turret_mean,
                "deviation_pct": deviation.deviation_pct,
                "threshold_pct": threshold_pct,
                "window": window,
            },
        )
        for deviation in station_deviations(station_means, threshold_pct)
    ]


def data_gap_alarm(
    last_seen: int | None, revolution_id: int, *, max_gap: int = DEFAULT_MAX_GAP
) -> AlarmCandidate | None:
    """Return a ``DATA_GAP`` candidate if revolution ids were skipped before ``revolution_id``.

    No alarm when there is no previous revolution, when the id is consecutive,
    a duplicate or older (out of order), or when more than ``max_gap`` ids are
    missing (counter discontinuity, e.g. a restarted source).
    """
    if last_seen is None or revolution_id <= last_seen + 1:
        return None
    first_missing, last_missing = last_seen + 1, revolution_id - 1
    missing_count = last_missing - first_missing + 1
    if missing_count > max_gap:
        return None
    if missing_count == 1:
        missing_text = f"revolution {first_missing} is missing"
    else:
        missing_text = f"revolutions {first_missing} to {last_missing} are missing"
    return AlarmCandidate(
        code=AlarmCode.DATA_GAP,
        severity=SEVERITY[AlarmCode.DATA_GAP],
        message=f"Data gap: {missing_text} ({missing_count} in total)",
        details={
            "first_missing": first_missing,
            "last_missing": last_missing,
            "missing_count": missing_count,
        },
    )


def deduplicate(
    candidates: Iterable[AlarmCandidate], open_keys: set[AlarmKey]
) -> list[AlarmCandidate]:
    """Drop candidates for which an alarm with the same code and station is still open.

    ``open_keys`` holds ``(code, station)`` of the OPEN alarms of the same
    machine and batch. Candidates repeating a key within ``candidates`` are
    dropped as well, so one evaluation never raises the same alarm twice.
    The input order is preserved.
    """
    seen = set(open_keys)
    kept: list[AlarmCandidate] = []
    for candidate in candidates:
        key = (candidate.code, candidate.station)
        if key not in seen:
            seen.add(key)
            kept.append(candidate)
    return kept
