"""Unit tests of revolution and product validation."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from pressline.domain.errors import ValidationError
from pressline.domain.models import ProductFields, RevolutionRecord
from pressline.domain.validation import validate_product_fields, validate_revolution

RecordFactory = Callable[..., RevolutionRecord]


def with_measurement(record: RevolutionRecord, index: int, **changes: float) -> RevolutionRecord:
    measurements = list(record.measurements)
    measurements[index] = replace(measurements[index], **changes)
    return replace(record, measurements=tuple(measurements))


class TestValidateRevolution:
    def test_valid_record_passes(self, make_record: RecordFactory) -> None:
        validate_revolution(make_record(), station_count=36)

    def test_utc_equivalent_zone_is_accepted(self, make_record: RecordFactory) -> None:
        record = make_record()
        winter_london = record.ts.replace(tzinfo=ZoneInfo("Europe/London"))
        validate_revolution(replace(record, ts=winter_london), station_count=36)

    def test_station_count_mismatch(self, make_record: RecordFactory) -> None:
        with pytest.raises(ValidationError, match="expected 36 station measurements, got 35"):
            validate_revolution(make_record(stations=35), station_count=36)

    def test_duplicate_station(self, make_record: RecordFactory) -> None:
        record = with_measurement(make_record(stations=4), 3, station=2)
        with pytest.raises(ValidationError, match=r"duplicate station numbers: \[2\]"):
            validate_revolution(record, station_count=4)

    @pytest.mark.parametrize("station", [0, 5, -1])
    def test_station_out_of_range(self, make_record: RecordFactory, station: int) -> None:
        record = with_measurement(make_record(stations=4), 3, station=station)
        with pytest.raises(ValidationError, match=r"out of range 1\.\.4"):
            validate_revolution(record, station_count=4)

    @pytest.mark.parametrize(
        "field", ["pre_force_kn", "main_force_kn", "ejection_force_n", "weight_mg"]
    )
    @pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
    def test_non_finite_values(self, make_record: RecordFactory, field: str, value: float) -> None:
        record = with_measurement(make_record(), 6, **{field: value})
        with pytest.raises(ValidationError, match=f"station 7: {field} is not a finite number"):
            validate_revolution(record, station_count=36)

    @pytest.mark.parametrize("field", ["pre_force_kn", "main_force_kn", "ejection_force_n"])
    def test_negative_forces(self, make_record: RecordFactory, field: str) -> None:
        record = with_measurement(make_record(), 0, **{field: -0.1})
        with pytest.raises(ValidationError, match=f"{field} must be >= 0"):
            validate_revolution(record, station_count=36)

    def test_zero_force_is_physically_possible(self, make_record: RecordFactory) -> None:
        record = with_measurement(make_record(), 0, pre_force_kn=0.0, ejection_force_n=0.0)
        validate_revolution(record, station_count=36)

    @pytest.mark.parametrize("weight", [0.0, -5.0])
    def test_weight_must_be_positive(self, make_record: RecordFactory, weight: float) -> None:
        record = with_measurement(make_record(), 0, weight_mg=weight)
        with pytest.raises(ValidationError, match="weight_mg must be > 0"):
            validate_revolution(record, station_count=36)

    def test_naive_timestamp(self, make_record: RecordFactory) -> None:
        record = make_record()
        with pytest.raises(ValidationError, match="no timezone"):
            validate_revolution(replace(record, ts=record.ts.replace(tzinfo=None)), 36)

    def test_non_utc_timestamp(self, make_record: RecordFactory) -> None:
        berlin = timezone(timedelta(hours=1))
        record = make_record()
        with pytest.raises(ValidationError, match="is not UTC"):
            validate_revolution(replace(record, ts=record.ts.astimezone(berlin)), 36)

    @pytest.mark.parametrize("rpm", [0.0, -10.0, math.nan, math.inf])
    def test_turret_speed(self, make_record: RecordFactory, rpm: float) -> None:
        with pytest.raises(ValidationError, match="turret_speed_rpm"):
            validate_revolution(replace(make_record(), turret_speed_rpm=rpm), 36)

    def test_negative_revolution_id(self, make_record: RecordFactory) -> None:
        with pytest.raises(ValidationError, match="revolution_id"):
            validate_revolution(make_record(revolution_id=-1), 36)

    def test_invalid_machine_station_count(self, make_record: RecordFactory) -> None:
        with pytest.raises(ValidationError, match="station count must be at least 1"):
            validate_revolution(make_record(stations=0), 0)

    def test_station_order_does_not_matter(self, make_record: RecordFactory) -> None:
        record = make_record(stations=3)
        validate_revolution(
            replace(record, measurements=tuple(reversed(record.measurements))), station_count=3
        )


VALID_PRODUCT = ProductFields(
    code="PARA-500",
    name="Paracetamol 500 mg",
    target_weight_mg=500.0,
    weight_lsl_mg=475.0,
    weight_usl_mg=525.0,
    main_force_min_kn=10.0,
    main_force_max_kn=30.0,
    ejection_force_max_n=600.0,
)


class TestValidateProductFields:
    def test_valid_product_passes(self) -> None:
        validate_product_fields(VALID_PRODUCT)

    @pytest.mark.parametrize(
        ("changes", "reason"),
        [
            ({"code": "  "}, "product code must not be empty"),
            ({"name": ""}, "product name must not be empty"),
            ({"target_weight_mg": 0.0}, "target_weight_mg must be a positive"),
            ({"weight_lsl_mg": -1.0}, "weight_lsl_mg must be a positive"),
            ({"weight_usl_mg": math.nan}, "weight_usl_mg must be a positive"),
            ({"main_force_min_kn": 0.0}, "main_force_min_kn must be a positive"),
            ({"main_force_max_kn": math.inf}, "main_force_max_kn must be a positive"),
            ({"ejection_force_max_n": -600.0}, "ejection_force_max_n must be a positive"),
            ({"weight_lsl_mg": 500.0}, "LSL < target < USL"),
            ({"weight_usl_mg": 499.0}, "LSL < target < USL"),
            ({"target_weight_mg": 530.0}, "LSL < target < USL"),
            ({"main_force_min_kn": 30.0}, "must be below main_force_max_kn"),
        ],
    )
    def test_rejects(self, changes: dict[str, object], reason: str) -> None:
        with pytest.raises(ValidationError, match=re.escape(reason)):
            validate_product_fields(replace(VALID_PRODUCT, **changes))
