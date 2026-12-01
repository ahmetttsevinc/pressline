"""When the pipeline evaluates which alarm rule, with an in-memory measurement repository."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from pressline.config import SpcSettings
from pressline.domain.models import (
    AlarmCode,
    Product,
    RevolutionRecord,
    SourceKind,
    SubgroupStats,
    TabletMeasurement,
)
from pressline.ingest.evaluation import (
    Baseline,
    RevolutionEvaluator,
    baseline_from_subgroups,
    means_after_baseline,
)

T0 = datetime(2026, 3, 2, 8, tzinfo=UTC)
STATIONS = 4
BATCH = 7
MACHINE = 1
PRODUCT = Product(
    id=1,
    code="PARA500",
    name="Paracetamol",
    target_weight_mg=500.0,
    weight_lsl_mg=475.0,
    weight_usl_mg=525.0,
    main_force_min_kn=10.0,
    main_force_max_kn=30.0,
    ejection_force_max_n=600.0,
    created_at=T0,
    updated_at=T0,
)


def record(revolution_id: int, *, weights: Sequence[float] | None = None) -> RevolutionRecord:
    weights = weights or [499.0, 500.0, 501.0, 500.0]
    return RevolutionRecord(
        machine_code="PRESS01",
        revolution_id=revolution_id,
        ts=T0 + timedelta(seconds=2 * revolution_id),
        turret_speed_rpm=30.0,
        source=SourceKind.OPCUA,
        measurements=tuple(
            TabletMeasurement(station, 3.0, 20.0, 350.0, weight)
            for station, weight in enumerate(weights, start=1)
        ),
    )


def subgroup(revolution_id: int, mean: float, std: float = 1.0) -> SubgroupStats:
    return SubgroupStats(revolution_id, T0, STATIONS, mean, std)


class FakeMeasurements:
    """The read side of ``MeasurementRepository`` the evaluator uses, on lists."""

    def __init__(self) -> None:
        self.batch_subgroups: list[SubgroupStats] = []
        self.station_means: dict[int, float] = {}
        self.recent_revolutions = 0
        self.baseline_queries = 0

    def add(self, revolution_id: int, mean: float, std: float = 1.0) -> None:
        self.batch_subgroups.append(subgroup(revolution_id, mean, std))

    async def subgroups(
        self, batch_id: int, *, first: int | None = None, last: int | None = None
    ) -> Sequence[SubgroupStats]:
        ordered = sorted(self.batch_subgroups, key=lambda s: s.revolution_id)
        if first is not None:
            self.baseline_queries += 1
            return ordered[:first]
        return ordered[-last:] if last is not None else ordered

    async def count_recent_revolutions(
        self, *, machine_id: int, batch_id: int | None, limit: int
    ) -> int:
        return min(limit, self.recent_revolutions)

    async def station_force_means(
        self, *, machine_id: int, batch_id: int | None, last_revolutions: int | None
    ) -> Mapping[int, float]:
        return self.station_means


@pytest.fixture
def repo() -> FakeMeasurements:
    return FakeMeasurements()


def evaluator(baseline: int = 5, window: int = 3) -> RevolutionEvaluator:
    return RevolutionEvaluator(SpcSettings(baseline_subgroups=baseline, station_window=window))


def noisy_baseline(repo: FakeMeasurements, count: int) -> None:
    for revolution_id in range(1, count + 1):
        repo.add(revolution_id, 500.0 + (0.3 if revolution_id % 2 else -0.3))


async def test_limit_alarms_need_a_product(repo: FakeMeasurements) -> None:
    out_of_spec = record(1, weights=[540.0, 500.0, 500.0, 500.0])

    with_product = await evaluator().evaluate(
        repo, record=out_of_spec, machine_id=MACHINE, batch_id=BATCH, product=PRODUCT
    )
    without_batch = await evaluator().evaluate(
        repo, record=out_of_spec, machine_id=MACHINE, batch_id=None, product=None
    )

    assert [(c.code, c.station) for c in with_product.candidates] == [
        (AlarmCode.WEIGHT_OUT_OF_SPEC, 1)
    ]
    assert without_batch.candidates == ()


async def test_no_spc_rules_before_the_baseline_is_complete(repo: FakeMeasurements) -> None:
    for revolution_id in range(1, 5):
        repo.add(revolution_id, 500.0 + revolution_id)  # a strong trend: rule 3 territory

    evaluation = await evaluator(baseline=5).evaluate(
        repo, record=record(4), machine_id=MACHINE, batch_id=BATCH, product=None
    )

    assert evaluation.candidates == ()


async def test_the_revolution_completing_the_baseline_is_not_judged(
    repo: FakeMeasurements,
) -> None:
    noisy_baseline(repo, 4)
    repo.add(5, 520.0)  # far out, but part of the baseline

    evaluation = await evaluator(baseline=5).evaluate(
        repo, record=record(5), machine_id=MACHINE, batch_id=BATCH, product=None
    )

    assert evaluation.candidates == ()


async def test_mean_shift_after_baseline_fires_nelson_rule_1(repo: FakeMeasurements) -> None:
    noisy_baseline(repo, 5)
    repo.add(6, 510.0)

    evaluation = await evaluator(baseline=5).evaluate(
        repo, record=record(6), machine_id=MACHINE, batch_id=BATCH, product=None
    )

    assert AlarmCode.SPC_RULE_1 in {c.code for c in evaluation.candidates}


async def test_baseline_points_never_count_towards_a_run(repo: FakeMeasurements) -> None:
    # Baseline 499.0 then 4 x 500.5: center 500.2. Revolutions 2 to 10 are nine means in a
    # row above the center, but only 6 to 10 come after the baseline, so rule 2 stays quiet.
    repo.add(1, 499.0, std=3.0)
    for revolution_id in range(2, 11):
        repo.add(revolution_id, 500.5, std=3.0)

    evaluation = await evaluator(baseline=5).evaluate(
        repo, record=record(10), machine_id=MACHINE, batch_id=BATCH, product=None
    )
    repo.add(11, 500.5, std=3.0)
    repo.add(12, 500.5, std=3.0)
    repo.add(13, 500.5, std=3.0)
    repo.add(14, 500.5, std=3.0)
    ninth = await evaluator(baseline=5).evaluate(
        repo, record=record(14), machine_id=MACHINE, batch_id=BATCH, product=None
    )

    assert evaluation.candidates == ()
    assert [c.code for c in ninth.candidates] == [AlarmCode.SPC_RULE_2]


async def test_completed_baseline_is_cached_per_batch(repo: FakeMeasurements) -> None:
    noisy_baseline(repo, 5)
    shared = evaluator(baseline=5)

    for revolution_id in (6, 7, 8):
        repo.add(revolution_id, 500.0)
        await shared.evaluate(
            repo, record=record(revolution_id), machine_id=MACHINE, batch_id=BATCH, product=None
        )

    assert repo.baseline_queries == 1


async def test_incomplete_baseline_is_queried_again(repo: FakeMeasurements) -> None:
    shared = evaluator(baseline=5)

    for revolution_id in (1, 2):
        repo.add(revolution_id, 500.0)
        await shared.evaluate(
            repo, record=record(revolution_id), machine_id=MACHINE, batch_id=BATCH, product=None
        )

    assert repo.baseline_queries == 2


async def test_out_of_order_revolution_is_not_judged_by_spc(repo: FakeMeasurements) -> None:
    noisy_baseline(repo, 5)
    repo.add(9, 500.0)
    repo.add(7, 530.0)  # a late arrival, older than the newest point

    evaluation = await evaluator(baseline=5).evaluate(
        repo, record=record(7), machine_id=MACHINE, batch_id=BATCH, product=None
    )

    assert evaluation.candidates == ()


async def test_station_deviation_waits_for_a_full_window(repo: FakeMeasurements) -> None:
    repo.station_means = {1: 20.0, 2: 20.0, 3: 20.0, 4: 17.0}
    repo.recent_revolutions = 2

    early = await evaluator(window=3).evaluate(
        repo, record=record(2), machine_id=MACHINE, batch_id=None, product=None
    )
    repo.recent_revolutions = 3
    full = await evaluator(window=3).evaluate(
        repo, record=record(3), machine_id=MACHINE, batch_id=None, product=None
    )

    assert early.candidates == ()
    assert early.deviating_stations == ()
    assert [(c.code, c.station) for c in full.candidates] == [(AlarmCode.STATION_DEVIATION, 4)]
    assert full.deviating_stations == (4,)


def test_baseline_with_zero_variance_disables_spc_for_good() -> None:
    flat = [subgroup(i, 500.0, std=0.0) for i in range(1, 6)]

    baseline = baseline_from_subgroups(flat, required=5)

    assert baseline == Baseline(last_revolution_id=5, limits=None)


def test_baseline_needs_the_required_number_of_subgroups() -> None:
    assert baseline_from_subgroups([subgroup(1, 500.0)], required=2) is None


def test_means_after_baseline_drop_baseline_points() -> None:
    baseline = Baseline(last_revolution_id=5, limits=None)
    recent = [subgroup(i, float(i)) for i in range(3, 9)]

    assert means_after_baseline(recent, baseline) == [6.0, 7.0, 8.0]
