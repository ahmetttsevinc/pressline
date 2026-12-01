"""Unit tests of fault validation and of each fault's effect on the model."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from statistics import fmean, pstdev

import pytest

from pressline.simulator.faults import (
    DataGap,
    FaultSpec,
    FaultType,
    FaultValidationError,
    FillDrift,
    NoiseBurst,
    PunchWear,
    Sticking,
    fault_params,
)
from pressline.simulator.model import PressModel, RevolutionSample

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def pair(
    *faults: FaultSpec, seed: int = 11, revolutions: int = 20
) -> tuple[list[RevolutionSample], list[RevolutionSample]]:
    """Run two models with the same seed, the second one with ``faults`` active."""
    clean = PressModel(seed=seed)
    faulty = PressModel(seed=seed)
    for fault in faults:
        faulty.add_fault(fault)
    return (
        [clean.next_revolution(k, T0) for k in range(revolutions)],
        [faulty.next_revolution(k, T0) for k in range(revolutions)],
    )


def test_defaults_and_params() -> None:
    assert fault_params(PunchWear(station=7)) == {"station": 7, "rate_kn_per_rev": 0.2}
    assert fault_params(FillDrift()) == {"rate_mg_per_rev": 1.0}
    assert fault_params(Sticking(station=12)) == {"station": 12, "rate_n_per_rev": 10.0}
    assert fault_params(NoiseBurst()) == {"duration_revs": 20, "factor": 4.0}
    assert fault_params(DataGap()) == {"revs": 5}
    assert PunchWear(station=7).kind is FaultType.PUNCH_WEAR


@pytest.mark.parametrize(
    "build",
    [
        lambda: PunchWear(station=0),
        lambda: PunchWear(station=1, rate_kn_per_rev=0.0),
        lambda: PunchWear(station=1, rate_kn_per_rev=5.1),
        lambda: PunchWear(station=1, rate_kn_per_rev=float("nan")),
        lambda: FillDrift(rate_mg_per_rev=0.0),
        lambda: FillDrift(rate_mg_per_rev=10.5),
        lambda: FillDrift(rate_mg_per_rev=float("inf")),
        lambda: Sticking(station=-1),
        lambda: Sticking(station=1, rate_n_per_rev=-1.0),
        lambda: NoiseBurst(duration_revs=0),
        lambda: NoiseBurst(factor=0.5),
        lambda: DataGap(revs=0),
        lambda: DataGap(revs=101),
    ],
)
def test_invalid_parameters_are_rejected(build: Callable[[], FaultSpec]) -> None:
    with pytest.raises(FaultValidationError):
        build()


def test_non_integer_station_is_rejected() -> None:
    with pytest.raises(FaultValidationError, match="integer"):
        PunchWear(station=True)
    with pytest.raises(FaultValidationError, match="integer"):
        Sticking(station=1.5)  # type: ignore[arg-type]


def test_station_beyond_turret_is_rejected_by_the_model() -> None:
    model = PressModel(seed=1, stations=36)
    with pytest.raises(FaultValidationError, match="station"):
        model.add_fault(PunchWear(station=37))
    with pytest.raises(FaultValidationError, match="station"):
        model.add_fault(Sticking(station=37))
    assert model.add_fault(Sticking(station=36)).spec == Sticking(station=36)


def test_punch_wear_lowers_force_of_one_station_progressively() -> None:
    clean, worn = pair(PunchWear(station=7, rate_kn_per_rev=0.5))

    station_delta = [
        c.main_force_kn[6] - w.main_force_kn[6] for c, w in zip(clean, worn, strict=True)
    ]
    assert station_delta[0] == pytest.approx(0.5, abs=0.002)
    assert station_delta[-1] == pytest.approx(10.0, abs=0.002)
    for c, w in zip(clean, worn, strict=True):
        assert c.main_force_kn[:6] == w.main_force_kn[:6]
        assert c.main_force_kn[7:] == w.main_force_kn[7:]
        assert c.weight_mg == w.weight_mg


def test_fill_drift_moves_weight_of_all_stations_and_force_follows() -> None:
    clean, drifted = pair(FillDrift(rate_mg_per_rev=-2.0))

    last_clean, last_drifted = clean[-1], drifted[-1]
    weight_delta = fmean(last_drifted.weight_mg) - fmean(last_clean.weight_mg)
    force_delta = fmean(last_drifted.main_force_kn) - fmean(last_clean.main_force_kn)
    assert weight_delta == pytest.approx(-40.0, abs=0.01)
    assert force_delta == pytest.approx(-4.0, abs=0.01)


def test_sticking_raises_ejection_force_of_one_station() -> None:
    clean, stuck = pair(Sticking(station=12, rate_n_per_rev=20.0))

    assert stuck[-1].ejection_force_n[11] - clean[-1].ejection_force_n[11] == pytest.approx(
        400.0, abs=0.2
    )
    assert stuck[-1].ejection_force_n[:11] == clean[-1].ejection_force_n[:11]


def test_noise_burst_widens_spread_and_expires() -> None:
    model = PressModel(seed=5)
    quiet = [model.next_revolution(k, T0) for k in range(10)]
    model.add_fault(NoiseBurst(duration_revs=10))
    noisy = [model.next_revolution(k, T0) for k in range(10)]
    after = [model.next_revolution(k, T0) for k in range(10)]

    def spread(samples: list[RevolutionSample]) -> float:
        return fmean(pstdev(s.weight_mg) for s in samples)

    assert spread(noisy) > 2.5 * spread(quiet)
    assert spread(after) < 1.5 * spread(quiet)
    assert model.active_faults == ()


def test_data_gap_marks_the_next_revolutions_unpublished_then_expires() -> None:
    model = PressModel(seed=5)
    model.add_fault(DataGap(revs=3))

    published = [model.next_revolution(k, T0).publish for k in range(5)]

    assert published == [False, False, False, True, True]
    assert model.active_faults == ()


def test_progress_is_reported_and_removal_restores_normal_values() -> None:
    clean = PressModel(seed=9)
    faulty = PressModel(seed=9)
    fault = faulty.add_fault(PunchWear(station=1))
    for k in range(5):
        clean.next_revolution(k, T0)
        faulty.next_revolution(k, T0)
    assert faulty.active_faults[0].revolutions_applied == 5

    faulty.remove_fault(fault.fault_id)

    assert faulty.next_revolution(5, T0) == clean.next_revolution(5, T0)
