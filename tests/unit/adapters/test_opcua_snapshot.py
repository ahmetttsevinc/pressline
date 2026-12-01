"""OPC UA adapter pieces that need no server: snapshot conversion, id filtering, options."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from pressline.adapters.opcua_source import (
    SNAPSHOT_NODES,
    ConnectionState,
    OpcUaAdapter,
    RevolutionSnapshot,
    SnapshotError,
    is_new_revolution,
)
from pressline.domain.models import SourceKind, TabletMeasurement

NAIVE_UTC = datetime(2026, 1, 15, 8, 0, 0, 123000)


def values(**overrides: Any) -> list[Any]:
    snapshot: dict[str, Any] = {
        "LastRevolution.RevolutionId": 1001,
        "LastRevolution.Timestamp": NAIVE_UTC,
        "TurretSpeedRpm": 30.0,
        "LastRevolution.PreForceKn": [3.0, 3.1, 3.2],
        "LastRevolution.MainForceKn": [20.0, 20.1, 20.2],
        "LastRevolution.EjectionForceN": [350.0, 351.0, 352.0],
        "LastRevolution.WeightMg": [500.0, 501.0, 502.0],
    }
    snapshot.update(overrides)
    return [snapshot[path] for path in SNAPSHOT_NODES]


def test_snapshot_becomes_a_record_with_stations_numbered_from_one() -> None:
    record = RevolutionSnapshot.from_values(values()).to_record("PRESS01")

    assert record.machine_code == "PRESS01"
    assert record.revolution_id == 1001
    assert record.source is SourceKind.OPCUA
    assert record.turret_speed_rpm == 30.0
    assert record.measurements == (
        TabletMeasurement(1, 3.0, 20.0, 350.0, 500.0),
        TabletMeasurement(2, 3.1, 20.1, 351.0, 501.0),
        TabletMeasurement(3, 3.2, 20.2, 352.0, 502.0),
    )


def test_naive_opcua_timestamp_is_interpreted_as_utc() -> None:
    record = RevolutionSnapshot.from_values(values()).to_record("PRESS01")

    assert record.ts == NAIVE_UTC.replace(tzinfo=UTC)
    assert record.ts.tzinfo is UTC


def test_aware_timestamp_is_converted_to_utc() -> None:
    berlin_winter = timezone(timedelta(hours=1))
    ts = datetime(2026, 1, 15, 9, tzinfo=berlin_winter)

    record = RevolutionSnapshot.from_values(values(**{"LastRevolution.Timestamp": ts})).to_record(
        "PRESS01"
    )

    assert record.ts == datetime(2026, 1, 15, 8, tzinfo=UTC)
    assert record.ts.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "overrides",
    [
        {"LastRevolution.RevolutionId": None},
        {"LastRevolution.Timestamp": "yesterday"},
        {"TurretSpeedRpm": None},
        {"LastRevolution.WeightMg": None},
    ],
)
def test_malformed_snapshot_values_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(SnapshotError):
        RevolutionSnapshot.from_values(values(**overrides))


def test_arrays_of_different_length_are_refused() -> None:
    snapshot = RevolutionSnapshot.from_values(values(**{"LastRevolution.WeightMg": [500.0]}))

    with pytest.raises(SnapshotError, match=r"differ in length: \[1, 3\]"):
        snapshot.to_record("PRESS01")


def test_wrong_number_of_values_is_refused() -> None:
    with pytest.raises(SnapshotError, match="expected 7 values"):
        RevolutionSnapshot.from_values([1001])


@pytest.mark.parametrize(
    ("revolution_id", "last_emitted", "expected"),
    [
        (0, None, False),  # server has not published a revolution yet
        (1001, None, True),
        (1001, 1001, False),  # same id twice in a row: late notification or restarted server
        (1002, 1001, True),
        (900, 1001, True),  # counter restarted lower: forwarded, the pipeline decides
    ],
)
def test_revolution_id_filter(revolution_id: int, last_emitted: int | None, expected: bool) -> None:
    assert is_new_revolution(revolution_id, last_emitted) is expected


@pytest.mark.parametrize(
    "options",
    [
        {"endpoint": "http://press:4840", "machine_code": "PRESS01"},
        {"endpoint": "opc.tcp://press:4840", "machine_code": ""},
        {"endpoint": "opc.tcp://press:4840", "machine_code": "PRESS01", "queue_size": 0},
        {"endpoint": "opc.tcp://press:4840", "machine_code": "PRESS01", "reconnect_initial_s": 0},
    ],
)
def test_invalid_options_are_rejected(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"must|need"):
        OpcUaAdapter("press", **options)


async def test_stop_without_start_ends_the_iteration() -> None:
    adapter = OpcUaAdapter("press", endpoint="opc.tcp://press:4840", machine_code="PRESS01")

    await adapter.stop()
    records = [record async for record in adapter.revolutions()]

    assert records == []
    assert adapter.state is ConnectionState.STOPPED
