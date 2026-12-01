"""REST push: wire schema validation and conversion to domain records."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from pressline.adapters.rest_push_source import RestPushAdapter
from pressline.adapters.wire import (
    MAX_REVOLUTIONS_PER_REQUEST,
    RevolutionIn,
    parse_revolution_payload,
)
from pressline.domain.models import SourceKind, TabletMeasurement


def payload(revolution_id: int = 1001, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "machine_code": "PRESS01",
        "revolution_id": revolution_id,
        "ts": "2026-01-15T09:00:00+01:00",
        "turret_speed_rpm": 30.0,
        "measurements": [
            {
                "station": station,
                "pre_force_kn": 3.0,
                "main_force_kn": 20.0,
                "ejection_force_n": 350.0,
                "weight_mg": 500.0 + station,
            }
            for station in (1, 2)
        ],
    }
    body.update(overrides)
    return body


async def records_of(adapter: RestPushAdapter) -> list[Any]:
    await adapter.start()
    records = [record async for record in adapter.revolutions()]
    await adapter.stop()
    return records


async def test_single_object_becomes_one_rest_record_in_utc() -> None:
    [record] = await records_of(RestPushAdapter("rest", payload=payload()))

    assert record.source is SourceKind.REST
    assert record.machine_code == "PRESS01"
    assert record.revolution_id == 1001
    assert record.ts == datetime(2026, 1, 15, 8, tzinfo=UTC)
    assert record.ts.tzinfo is UTC
    assert record.measurements == (
        TabletMeasurement(1, 3.0, 20.0, 350.0, 501.0),
        TabletMeasurement(2, 3.0, 20.0, 350.0, 502.0),
    )


async def test_list_keeps_payload_order() -> None:
    adapter = RestPushAdapter(payload=[payload(3), payload(1), payload(2)])

    assert adapter.count == 3
    assert [r.revolution_id for r in await records_of(adapter)] == [3, 1, 2]


def test_already_validated_models_are_accepted() -> None:
    model = RevolutionIn.model_validate(payload())

    assert parse_revolution_payload([model, model]) == [model, model]


def test_at_most_100_revolutions_per_request() -> None:
    parse_revolution_payload([payload(i) for i in range(MAX_REVOLUTIONS_PER_REQUEST)])

    with pytest.raises(ValidationError, match="at most 100 items"):
        RestPushAdapter(payload=[payload(i) for i in range(MAX_REVOLUTIONS_PER_REQUEST + 1)])
    with pytest.raises(ValidationError, match="at least 1 item"):
        RestPushAdapter(payload=[])


@pytest.mark.parametrize(
    ("overrides", "location"),
    [
        ({"ts": "2026-01-15T08:00:00"}, "ts"),
        ({"machine_code": ""}, "machine_code"),
        ({"revolution_id": -1}, "revolution_id"),
        ({"revolution_id": 1.5}, "revolution_id"),
        ({"turret_speed_rpm": float("inf")}, "turret_speed_rpm"),
        ({"measurements": []}, "measurements"),
        ({"measurements": [{"station": 1}]}, "measurements.0.pre_force_kn"),
        ({"colour": "red"}, "colour"),
    ],
)
def test_invalid_payloads_are_rejected_with_the_field(
    overrides: dict[str, Any], location: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        RestPushAdapter(payload=payload(**overrides))

    locations = {".".join(str(p) for p in error["loc"]) for error in caught.value.errors()}
    assert any(loc.endswith(location) for loc in locations), locations


@pytest.mark.parametrize(
    ("field", "value"),
    [("weight_mg", 0.0), ("main_force_kn", -0.1), ("ejection_force_n", float("nan"))],
)
def test_physically_impossible_tablet_values_are_rejected(field: str, value: float) -> None:
    body = payload()
    body["measurements"][0][field] = value

    with pytest.raises(ValidationError, match=field):
        RestPushAdapter(payload=body)


def test_non_json_shapes_are_rejected() -> None:
    with pytest.raises(ValidationError):
        RestPushAdapter(payload="not a revolution")
