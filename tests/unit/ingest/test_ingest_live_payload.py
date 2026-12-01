"""The NOTIFY summary: content, and that it stays far below PostgreSQL's 8000 byte limit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from pressline.domain.models import (
    Alarm,
    AlarmCode,
    AlarmState,
    RevolutionRecord,
    Severity,
    SourceKind,
    SubgroupStats,
    TabletMeasurement,
)
from pressline.ingest.live import MAX_LIVE_ALARMS, MAX_MESSAGE_BYTES, build_live_summary
from pressline.persistence.notify import MAX_PAYLOAD_BYTES, encode_payload

T0 = datetime(2026, 3, 2, 8, tzinfo=UTC)
SIZE_BUDGET = 5000
"""Stay well clear of the hard limit (MAX_PAYLOAD_BYTES), so extending the schema is safe."""


def record(stations: int, *, force: float = 20.123456) -> RevolutionRecord:
    return RevolutionRecord(
        machine_code="PRESS01",
        revolution_id=178_000_000_123,
        ts=T0,
        turret_speed_rpm=99.999,
        source=SourceKind.OPCUA,
        measurements=tuple(
            TabletMeasurement(station, 3.0, force + station, 350.0, 500.0)
            # Reversed on purpose: the summary orders by station.
            for station in range(stations, 0, -1)
        ),
    )


def alarm(alarm_id: int, severity: Severity, message: str = "short") -> Alarm:
    return Alarm(
        id=alarm_id,
        batch_id=3,
        machine_id=1,
        code=AlarmCode.STATION_DEVIATION,
        severity=severity,
        station=alarm_id,
        message=message,
        details={},
        raised_at=T0,
        state=AlarmState.OPEN,
        acknowledged_by=None,
        acknowledged_at=None,
        ack_comment=None,
    )


STATS = SubgroupStats(1, T0, 36, 500.123456, 2.345678)


def test_summary_fields() -> None:
    summary = build_live_summary(
        record(3),
        batch_id=3,
        weight_stats=STATS,
        deviating_stations=[3, 1],
        alarms=[alarm(11, Severity.MEDIUM)],
    )

    assert summary == {
        "type": "revolution",
        "machine_code": "PRESS01",
        "revolution_id": 178_000_000_123,
        "ts": "2026-03-02T08:00:00+00:00",
        "batch_id": 3,
        "rpm": 100.0,
        "main_force_kn": [21.12, 22.12, 23.12],
        "mean_weight_mg": 500.12,
        "weight_std_mg": 2.346,
        "deviating_stations": [1, 3],
        "alarms": [
            {
                "id": 11,
                "code": "STATION_DEVIATION",
                "severity": "MEDIUM",
                "station": 11,
                "message": "short",
            }
        ],
        "alarms_total": 1,
    }


def test_timestamp_is_rendered_in_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    shifted = record(2)
    shifted = RevolutionRecord(
        shifted.machine_code,
        shifted.revolution_id,
        T0.astimezone(plus_two),
        shifted.turret_speed_rpm,
        shifted.source,
        shifted.measurements,
    )

    summary = build_live_summary(
        shifted, batch_id=None, weight_stats=STATS, deviating_stations=[], alarms=[]
    )

    assert summary["ts"] == "2026-03-02T08:00:00+00:00"


def test_alarms_are_capped_most_severe_first_and_messages_shortened() -> None:
    many = [alarm(i, Severity.MEDIUM) for i in range(20)] + [
        alarm(99, Severity.HIGH, message="x" * 1000)
    ]

    summary = build_live_summary(
        record(36), batch_id=1, weight_stats=STATS, deviating_stations=[], alarms=many
    )

    assert len(summary["alarms"]) == MAX_LIVE_ALARMS
    assert summary["alarms_total"] == 21
    assert summary["alarms"][0]["id"] == 99
    assert len(summary["alarms"][0]["message"].encode()) == MAX_MESSAGE_BYTES
    assert summary["alarms"][0]["message"].endswith("...")


@pytest.mark.parametrize("stations", [36, 60, 100])
def test_worst_case_payload_stays_far_below_the_notify_limit(stations: int) -> None:
    worst_alarms = [alarm(10**12 + i, Severity.HIGH, message="€" * 1000) for i in range(50)]

    summary = build_live_summary(
        record(stations, force=99_999.999999),
        batch_id=10**12,
        weight_stats=SubgroupStats(1, T0, stations, 99_999.123456, 99_999.123456),
        deviating_stations=list(range(1, stations + 1)),
        alarms=worst_alarms,
    )
    size = len(encode_payload(summary).encode("utf-8"))

    assert SIZE_BUDGET < MAX_PAYLOAD_BYTES
    assert size < SIZE_BUDGET, f"{stations} stations: {size} bytes"
