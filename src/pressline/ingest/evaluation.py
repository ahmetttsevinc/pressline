"""Alarm rule evaluation for one revolution: gathers the data the pure rules need.

The rules themselves live in ``domain.alarms``; this module decides *when*
each rule applies and fetches its inputs through the ``MeasurementRepository``:

* tablet limits: only when the revolution belongs to a batch (the limits come
  from the batch's product);
* Nelson rules: only once the batch has its full SPC baseline (the first
  ``baseline_subgroups`` revolutions), and only for points after it. The
  baseline never changes once complete, so its control limits are computed
  once per batch and cached;
* station deviation: as soon as a full window of revolutions exists.

De-duplication against open alarms and persistence are the pipeline's job.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pressline.config import SpcSettings
from pressline.domain import alarms, spc
from pressline.domain.errors import DomainError
from pressline.domain.models import AlarmCandidate, Product, RevolutionRecord, SubgroupStats
from pressline.domain.spc import ControlLimits
from pressline.logging import get_logger
from pressline.ports.repositories import MeasurementRepository

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Baseline:
    """The completed SPC baseline of a batch.

    ``limits`` is ``None`` when the baseline has no usable variance (for
    example constant test data); the Nelson rules are then skipped for good.
    """

    last_revolution_id: int
    limits: ControlLimits | None


@dataclass(frozen=True, slots=True)
class Evaluation:
    """Alarm candidates for one revolution, plus the stations currently deviating."""

    candidates: tuple[AlarmCandidate, ...]
    deviating_stations: tuple[int, ...]


def baseline_from_subgroups(subgroups: Sequence[SubgroupStats], required: int) -> Baseline | None:
    """Return the baseline if ``subgroups`` (the oldest of a batch) complete it, else ``None``."""
    if len(subgroups) < required:
        return None
    try:
        limits: ControlLimits | None = spc.control_limits(subgroups)
    except DomainError as exc:
        _log.warning("spc_baseline_unusable", reason=str(exc))
        limits = None
    return Baseline(last_revolution_id=subgroups[-1].revolution_id, limits=limits)


def means_after_baseline(recent: Sequence[SubgroupStats], baseline: Baseline) -> list[float]:
    """Means of the ``recent`` subgroups that come after the baseline, oldest first."""
    return [s.mean for s in recent if s.revolution_id > baseline.last_revolution_id]


class RevolutionEvaluator:
    """Evaluates the alarm rules for revolutions; holds the per-batch baseline cache.

    One instance lives as long as the pipeline. The cache only ever holds
    completed baselines, which are immutable, so it never needs invalidation.
    """

    def __init__(self, settings: SpcSettings) -> None:
        self._settings = settings
        self._baselines: dict[int, Baseline] = {}

    async def evaluate(
        self,
        measurements: MeasurementRepository,
        *,
        record: RevolutionRecord,
        machine_id: int,
        batch_id: int | None,
        product: Product | None,
    ) -> Evaluation:
        """Evaluate every applicable rule; the revolution itself is already stored."""
        candidates: list[AlarmCandidate] = []
        if product is not None:
            candidates.extend(alarms.tablet_limit_alarms(record, product))
        if batch_id is not None:
            candidates.extend(await self._spc_candidates(measurements, batch_id, record))
        station_candidates = await self._station_candidates(measurements, machine_id, batch_id)
        candidates.extend(station_candidates)
        deviating = tuple(c.station for c in station_candidates if c.station is not None)
        return Evaluation(candidates=tuple(candidates), deviating_stations=deviating)

    async def baseline(self, measurements: MeasurementRepository, batch_id: int) -> Baseline | None:
        """Return the batch's completed baseline (cached), or ``None`` while it is incomplete."""
        cached = self._baselines.get(batch_id)
        if cached is not None:
            return cached
        required = self._settings.baseline_subgroups
        baseline = baseline_from_subgroups(
            await measurements.subgroups(batch_id, first=required), required
        )
        if baseline is not None:
            self._baselines[batch_id] = baseline
        return baseline

    async def _spc_candidates(
        self, measurements: MeasurementRepository, batch_id: int, record: RevolutionRecord
    ) -> list[AlarmCandidate]:
        baseline = await self.baseline(measurements, batch_id)
        if baseline is None or baseline.limits is None:
            return []
        if record.revolution_id <= baseline.last_revolution_id:
            return []
        recent = await measurements.subgroups(batch_id, last=spc.RULES_HISTORY)
        # A late (out of order) revolution is stored but not judged: the rules
        # look at the newest point of the series, which this revolution is not.
        if not recent or recent[-1].revolution_id != record.revolution_id:
            return []
        means = means_after_baseline(recent, baseline)
        return alarms.spc_alarms(means, baseline.limits, revolution_id=record.revolution_id)

    async def _station_candidates(
        self, measurements: MeasurementRepository, machine_id: int, batch_id: int | None
    ) -> list[AlarmCandidate]:
        window = self._settings.station_window
        count = await measurements.count_recent_revolutions(
            machine_id=machine_id, batch_id=batch_id, limit=window
        )
        if count < window:
            return []
        means = await measurements.station_force_means(
            machine_id=machine_id, batch_id=batch_id, last_revolutions=window
        )
        return alarms.station_deviation_alarms(
            means,
            revolution_count=count,
            window=window,
            threshold_pct=self._settings.station_threshold_pct,
        )
