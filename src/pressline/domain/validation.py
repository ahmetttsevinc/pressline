"""Validation of incoming revolutions and of product definitions.

Each function raises ``ValidationError`` with a precise, human-readable reason
on the first problem it finds. The ingest pipeline stores that reason together
with the rejected record, so it has to make sense to someone reading the
``rejected_records`` table later.
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timedelta

from pressline.domain.errors import ValidationError
from pressline.domain.models import ProductFields, RevolutionRecord, TabletMeasurement


def validate_revolution(record: RevolutionRecord, station_count: int) -> None:
    """Check a revolution against the machine's station count and physical sanity bounds.

    Stations are numbered ``1..station_count`` and each must appear exactly
    once. All values must be finite, forces non-negative, weights positive,
    the turret speed positive and the timestamp timezone-aware UTC.
    """
    if station_count < 1:
        raise ValidationError(f"machine station count must be at least 1, got {station_count}")
    if record.revolution_id < 0:
        raise ValidationError(f"revolution_id must not be negative, got {record.revolution_id}")
    _require_utc(record.ts)
    if not math.isfinite(record.turret_speed_rpm) or record.turret_speed_rpm <= 0:
        raise ValidationError(
            f"turret_speed_rpm must be a positive finite number, got {record.turret_speed_rpm}"
        )
    _validate_stations(record, station_count)
    for measurement in record.measurements:
        _validate_measurement(measurement)


def _require_utc(ts: datetime) -> None:
    offset = ts.utcoffset()
    if offset is None:
        raise ValidationError(f"timestamp {ts.isoformat()} has no timezone; UTC is required")
    if offset != timedelta(0):
        raise ValidationError(f"timestamp {ts.isoformat()} is not UTC")


def _validate_stations(record: RevolutionRecord, station_count: int) -> None:
    if len(record.measurements) != station_count:
        raise ValidationError(
            f"expected {station_count} station measurements, got {len(record.measurements)}"
        )
    counts = Counter(m.station for m in record.measurements)
    duplicates = sorted(station for station, count in counts.items() if count > 1)
    if duplicates:
        raise ValidationError(f"duplicate station numbers: {duplicates}")
    out_of_range = sorted(station for station in counts if not 1 <= station <= station_count)
    if out_of_range:
        raise ValidationError(f"station numbers out of range 1..{station_count}: {out_of_range}")


def _validate_measurement(m: TabletMeasurement) -> None:
    values = {
        "pre_force_kn": m.pre_force_kn,
        "main_force_kn": m.main_force_kn,
        "ejection_force_n": m.ejection_force_n,
        "weight_mg": m.weight_mg,
    }
    for name, value in values.items():
        if not math.isfinite(value):
            raise ValidationError(f"station {m.station}: {name} is not a finite number ({value})")
        if name == "weight_mg":
            if value <= 0:
                raise ValidationError(f"station {m.station}: weight_mg must be > 0, got {value}")
        elif value < 0:
            raise ValidationError(f"station {m.station}: {name} must be >= 0, got {value}")


def validate_product_fields(fields: ProductFields) -> None:
    """Check that a product definition is complete and internally consistent.

    Code and name must not be blank, every number must be finite and positive,
    ``LSL < target < USL`` and the minimum main force must be below the maximum.
    """
    if not fields.code.strip():
        raise ValidationError("product code must not be empty")
    if not fields.name.strip():
        raise ValidationError("product name must not be empty")
    numbers = {
        "target_weight_mg": fields.target_weight_mg,
        "weight_lsl_mg": fields.weight_lsl_mg,
        "weight_usl_mg": fields.weight_usl_mg,
        "main_force_min_kn": fields.main_force_min_kn,
        "main_force_max_kn": fields.main_force_max_kn,
        "ejection_force_max_n": fields.ejection_force_max_n,
    }
    for name, value in numbers.items():
        if not math.isfinite(value) or value <= 0:
            raise ValidationError(f"{name} must be a positive finite number, got {value}")
    if not fields.weight_lsl_mg < fields.target_weight_mg < fields.weight_usl_mg:
        raise ValidationError(
            "weight limits must satisfy LSL < target < USL, got "
            f"{fields.weight_lsl_mg} / {fields.target_weight_mg} / {fields.weight_usl_mg}"
        )
    if not fields.main_force_min_kn < fields.main_force_max_kn:
        raise ValidationError(
            f"main_force_min_kn ({fields.main_force_min_kn}) must be below "
            f"main_force_max_kn ({fields.main_force_max_kn})"
        )
