"""The live summary published on ``LIVE_CHANNEL`` for every accepted revolution.

PostgreSQL limits a NOTIFY payload to 8000 bytes, so listeners (the web
service's WebSocket feed, ``live.js``) get a compact summary instead of raw
rows. Schema, version 1 (a JSON object)::

    type                "revolution" (lets the channel carry other events later)
    machine_code        str
    revolution_id       int
    ts                  str, ISO 8601 UTC ("2026-03-02T08:00:00+00:00")
    batch_id            int | null
    rpm                 float, turret speed
    main_force_kn       list[float], one per station ordered by station
                        (index 0 is station 1), rounded to 2 decimals
    mean_weight_mg      float, subgroup mean of the tablet weights, 2 decimals
    weight_std_mg       float, sample standard deviation of the weights, 3 decimals
    deviating_stations  list[int], stations whose mean main force currently
                        deviates beyond the STATION_DEVIATION threshold
                        (empty until a full analysis window exists)
    alarms              list[LiveAlarm], alarms newly raised by this revolution,
                        most severe first, at most MAX_LIVE_ALARMS of them
    alarms_total        int, number of newly raised alarms (may exceed len(alarms))

``LiveAlarm``: ``id`` (int), ``code`` (AlarmCode), ``severity`` (Severity),
``station`` (int | null), ``message`` (str, at most MAX_MESSAGE_BYTES in UTF-8).

With 100 stations and the caps above a payload stays below 5 kB even with
implausibly large numbers (see the unit test).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC
from typing import Final, Literal, TypedDict

from pressline.domain.models import Alarm, RevolutionRecord, Severity, SubgroupStats

MAX_LIVE_ALARMS: Final = 10
MAX_MESSAGE_BYTES: Final = 160


class LiveAlarm(TypedDict):
    """A newly raised alarm as shown in the live alarm list."""

    id: int
    code: str
    severity: str
    station: int | None
    message: str


class LiveRevolutionSummary(TypedDict):
    """NOTIFY payload for one accepted revolution (see the module docstring)."""

    type: Literal["revolution"]
    machine_code: str
    revolution_id: int
    ts: str
    batch_id: int | None
    rpm: float
    main_force_kn: list[float]
    mean_weight_mg: float
    weight_std_mg: float
    deviating_stations: list[int]
    alarms: list[LiveAlarm]
    alarms_total: int


_SEVERITY_RANK: Final = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}


def _most_severe_first(alarm: Alarm) -> int:
    return _SEVERITY_RANK[alarm.severity]


def _shorten(text: str) -> str:
    """Cut ``text`` to at most ``MAX_MESSAGE_BYTES`` UTF-8 bytes, marking the cut with "..."."""
    data = text.encode("utf-8")
    if len(data) <= MAX_MESSAGE_BYTES:
        return text
    return data[: MAX_MESSAGE_BYTES - 3].decode("utf-8", errors="ignore") + "..."


def build_live_summary(
    record: RevolutionRecord,
    *,
    batch_id: int | None,
    weight_stats: SubgroupStats,
    deviating_stations: Sequence[int],
    alarms: Sequence[Alarm],
) -> LiveRevolutionSummary:
    """Build the compact NOTIFY payload for an accepted revolution."""
    forces = [
        round(m.main_force_kn, 2) for m in sorted(record.measurements, key=lambda m: m.station)
    ]
    return LiveRevolutionSummary(
        type="revolution",
        machine_code=record.machine_code,
        revolution_id=record.revolution_id,
        ts=record.ts.astimezone(UTC).isoformat(),
        batch_id=batch_id,
        rpm=round(record.turret_speed_rpm, 2),
        main_force_kn=forces,
        mean_weight_mg=round(weight_stats.mean, 2),
        weight_std_mg=round(weight_stats.std, 3),
        deviating_stations=sorted(deviating_stations),
        alarms=[
            LiveAlarm(
                id=alarm.id,
                code=alarm.code.value,
                severity=alarm.severity.value,
                station=alarm.station,
                message=_shorten(alarm.message),
            )
            for alarm in sorted(alarms, key=_most_severe_first)[:MAX_LIVE_ALARMS]
        ],
        alarms_total=len(alarms),
    )
