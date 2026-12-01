"""The default physics and fault parameters produce the alarms the demo promises, and no others.

Thresholds mirror the seeded PARA-500 product (weight 475..525 mg, main force
10..30 kN, ejection max 600 N) and the STATION_DEVIATION rule (10-revolution
window, 5 % threshold). The checks are computed here on purpose rather than with
the domain rule functions, so the simulator tests stay independent of them.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from statistics import fmean

import pytest

from pressline.simulator.faults import FillDrift, PunchWear, Sticking
from pressline.simulator.model import PressModel, RevolutionSample

T0 = datetime(2026, 1, 1, tzinfo=UTC)
WINDOW = 10
THRESHOLD_PCT = 5.0
SEEDS = (*range(7), 42)  # 42 is the configured default seed


def station_deviation_pct(window: list[RevolutionSample]) -> list[float]:
    """Deviation of each station's mean main force from the turret mean, in percent."""
    turret = fmean(f for s in window for f in s.main_force_kn)
    stations = window[0].station_count
    return [
        (fmean(s.main_force_kn[i] for s in window) - turret) / turret * 100.0
        for i in range(stations)
    ]


@pytest.mark.parametrize("seed", SEEDS)
def test_no_station_deviation_without_faults(seed: int) -> None:
    model = PressModel(seed=seed)
    history = [model.next_revolution(k, T0) for k in range(500)]

    worst = max(
        abs(dev)
        for end in range(WINDOW, len(history) + 1)
        for dev in station_deviation_pct(history[end - WINDOW : end])
    )

    assert worst < 4.5


@pytest.mark.parametrize("seed", SEEDS)
def test_punch_wear_triggers_station_deviation_after_7_to_15_revolutions(seed: int) -> None:
    for station in range(1, 37):
        model = PressModel(seed=seed)
        history = [model.next_revolution(k, T0) for k in range(WINDOW)]
        model.add_fault(PunchWear(station=station))

        for revs_since_fault in range(1, 31):
            history.append(model.next_revolution(WINDOW + revs_since_fault, T0))
            if station_deviation_pct(history[-WINDOW:])[station - 1] < -THRESHOLD_PCT:
                break

        assert 7 <= revs_since_fault <= 15, f"station {station}"


def first_revolution(
    model: PressModel, breach: Callable[[RevolutionSample], bool], limit: int = 120
) -> int:
    """Return the 1-based revolution at which ``breach(sample)`` first holds."""
    for k in range(1, limit + 1):
        if breach(model.next_revolution(k, T0)):
            return k
    raise AssertionError(f"no breach within {limit} revolutions")


@pytest.mark.parametrize("seed", SEEDS)
def test_fill_drift_breaches_weight_limit_within_a_minute_at_30_rpm(seed: int) -> None:
    model = PressModel(seed=seed)
    model.add_fault(FillDrift())

    revs = first_revolution(model, lambda s: max(s.weight_mg) > 525.0 or max(s.main_force_kn) > 30)

    assert 10 <= revs <= 30


@pytest.mark.parametrize("seed", SEEDS)
def test_sticking_exceeds_600_newton_after_20_to_30_revolutions(seed: int) -> None:
    model = PressModel(seed=seed)
    model.add_fault(Sticking(station=12))

    revs = first_revolution(model, lambda s: s.ejection_force_n[11] > 600.0)

    assert 20 <= revs <= 30
