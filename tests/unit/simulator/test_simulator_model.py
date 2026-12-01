"""Unit tests of the pure press model: shape, physics, determinism, validation."""

from __future__ import annotations

import hashlib
import struct
from datetime import UTC, datetime, timedelta
from statistics import correlation, fmean

import pytest

from pressline.config import SimulatedProduct
from pressline.domain.models import SourceKind
from pressline.simulator.faults import (
    DataGap,
    FaultSpec,
    FillDrift,
    NoiseBurst,
    PunchWear,
    Sticking,
)
from pressline.simulator.model import PressModel, RevolutionSample, UnknownFaultError

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def run(model: PressModel, revolutions: int, first_id: int = 1) -> list[RevolutionSample]:
    """Produce ``revolutions`` consecutive samples, one second apart."""
    return [
        model.next_revolution(first_id + k, T0 + timedelta(seconds=k)) for k in range(revolutions)
    ]


def digest(samples: list[RevolutionSample]) -> str:
    """SHA-256 over the exact binary representation of every value of every sample."""
    h = hashlib.sha256()
    for s in samples:
        h.update(struct.pack("<q?d", s.revolution_id, s.publish, s.rpm))
        h.update(s.ts.isoformat().encode())
        for values in (s.pre_force_kn, s.main_force_kn, s.ejection_force_n, s.weight_mg):
            h.update(struct.pack(f"<{len(values)}d", *values))
    return h.hexdigest()


def scheduled_run(seed: int) -> list[RevolutionSample]:
    """60 revolutions with faults added and removed at fixed revolutions."""
    model = PressModel(seed=seed)
    schedule: dict[int, FaultSpec] = {
        5: PunchWear(station=7),
        10: FillDrift(rate_mg_per_rev=-0.5),
        15: Sticking(station=12),
        20: NoiseBurst(duration_revs=5),
        30: DataGap(revs=3),
    }
    samples = []
    for k in range(60):
        if k in schedule:
            model.add_fault(schedule[k])
        if k == 40:
            model.remove_fault(1)
        samples.append(model.next_revolution(k, T0 + timedelta(seconds=k)))
    return samples


def test_simulator_is_deterministic_for_same_seed() -> None:
    first = digest(scheduled_run(seed=42))
    second = digest(scheduled_run(seed=42))
    other_seed = digest(scheduled_run(seed=43))

    assert first == second
    assert first != other_seed


def test_sample_has_one_value_per_station_and_echoes_inputs() -> None:
    model = PressModel(seed=1, stations=24, rpm=45.0)

    sample = model.next_revolution(77, T0)

    assert sample.revolution_id == 77
    assert sample.ts == T0
    assert sample.rpm == 45.0
    assert sample.publish is True
    assert sample.station_count == 24
    for values in (sample.pre_force_kn, sample.main_force_kn, sample.ejection_force_n):
        assert len(values) == 24
    assert len(sample.weight_mg) == 24


def test_default_values_lie_in_the_documented_ranges() -> None:
    samples = run(PressModel(seed=7), 200)

    weights = [w for s in samples for w in s.weight_mg]
    main = [f for s in samples for f in s.main_force_kn]
    pre = [f for s in samples for f in s.pre_force_kn]
    ejection = [f for s in samples for f in s.ejection_force_n]
    assert min(weights) > 475.0
    assert max(weights) < 525.0
    assert min(main) > 10.0
    assert max(main) < 30.0
    assert min(pre) > 1.0
    assert max(pre) < 5.0
    assert max(ejection) < 600.0
    assert fmean(weights) == pytest.approx(500.0, abs=0.5)
    assert fmean(main) == pytest.approx(20.0, abs=0.1)


def test_main_force_follows_weight() -> None:
    samples = run(PressModel(seed=3), 100)
    weights = [w for s in samples for w in s.weight_mg]
    forces = [f for s in samples for f in s.main_force_kn]

    assert correlation(weights, forces) > 0.5


def test_product_parameters_are_used() -> None:
    product = SimulatedProduct(target_weight_mg=400.0, w0_mg=200.0, ejection_force_n=250.0)
    samples = run(PressModel(seed=3, product=product), 50)

    assert fmean(w for s in samples for w in s.weight_mg) == pytest.approx(400.0, abs=0.5)
    assert fmean(f for s in samples for f in s.main_force_kn) == pytest.approx(20.0, abs=0.1)
    assert fmean(e for s in samples for e in s.ejection_force_n) == pytest.approx(250.0, abs=2.0)


def test_rpm_change_is_reported_from_the_next_revolution() -> None:
    model = PressModel(seed=1)
    model.set_rpm(60.0)

    assert model.next_revolution(1, T0).rpm == 60.0


@pytest.mark.parametrize("rpm", [9.99, 100.01, float("nan")])
def test_rpm_outside_10_to_100_is_rejected(rpm: float) -> None:
    with pytest.raises(ValueError, match="rpm"):
        PressModel(seed=1, rpm=rpm)
    with pytest.raises(ValueError, match="rpm"):
        PressModel(seed=1).set_rpm(rpm)


@pytest.mark.parametrize("stations", [0, 101])
def test_invalid_station_count_is_rejected(stations: int) -> None:
    with pytest.raises(ValueError, match="stations"):
        PressModel(seed=1, stations=stations)


def test_fault_ids_are_sequential_and_faults_listed_oldest_first() -> None:
    model = PressModel(seed=1)

    first = model.add_fault(PunchWear(station=1))
    second = model.add_fault(FillDrift())

    assert (first.fault_id, second.fault_id) == (1, 2)
    assert [f.fault_id for f in model.active_faults] == [1, 2]


def test_remove_and_clear_faults() -> None:
    model = PressModel(seed=1)
    model.add_fault(PunchWear(station=1))
    second = model.add_fault(FillDrift())

    assert model.remove_fault(1).fault_id == 1
    with pytest.raises(UnknownFaultError):
        model.remove_fault(1)
    assert model.active_faults == (second,)
    assert model.clear_faults() == 1
    assert not model.active_faults


def test_to_record_converts_to_domain_revolution_record() -> None:
    sample = PressModel(seed=1, stations=3).next_revolution(5, T0)

    record = sample.to_record("PRESS01")

    assert record.machine_code == "PRESS01"
    assert record.revolution_id == 5
    assert record.source is SourceKind.OPCUA
    assert [m.station for m in record.measurements] == [1, 2, 3]
    assert record.measurements[2].weight_mg == sample.weight_mg[2]
    assert record.measurements[0].main_force_kn == sample.main_force_kn[0]
