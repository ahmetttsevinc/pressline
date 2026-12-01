"""Builders for domain test data: a PARA-500 product and nominal revolutions."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

import pytest

from pressline.domain.models import (
    Product,
    RevolutionRecord,
    SourceKind,
    TabletMeasurement,
)

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
STATIONS = 36


@pytest.fixture
def product() -> Product:
    """The seeded PARA-500 recipe: 475-525 mg, 10-30 kN main force, ejection max 600 N."""
    return Product(
        id=1,
        code="PARA-500",
        name="Paracetamol 500 mg",
        target_weight_mg=500.0,
        weight_lsl_mg=475.0,
        weight_usl_mg=525.0,
        main_force_min_kn=10.0,
        main_force_max_kn=30.0,
        ejection_force_max_n=600.0,
        created_at=T0,
        updated_at=T0,
    )


@pytest.fixture
def make_record() -> Callable[..., RevolutionRecord]:
    """Return a builder of nominal 36-station revolutions with per-station overrides."""

    def build(
        *,
        revolution_id: int = 1,
        stations: int = STATIONS,
        weight: Mapping[int, float] | None = None,
        main_force: Mapping[int, float] | None = None,
        ejection: Mapping[int, float] | None = None,
    ) -> RevolutionRecord:
        weight, main_force, ejection = weight or {}, main_force or {}, ejection or {}
        return RevolutionRecord(
            machine_code="PRESS01",
            revolution_id=revolution_id,
            ts=T0,
            turret_speed_rpm=60.0,
            source=SourceKind.OPCUA,
            measurements=tuple(
                TabletMeasurement(
                    station=s,
                    pre_force_kn=3.0,
                    main_force_kn=main_force.get(s, 20.0),
                    ejection_force_n=ejection.get(s, 300.0),
                    weight_mg=weight.get(s, 500.0),
                )
                for s in range(1, stations + 1)
            ),
        )

    return build
