"""Batch statistics shared by the batch SPC view and the dashboard.

Statistics of a young batch are legitimately incomplete: control limits only
exist once the baseline (the first ``baseline_subgroups`` subgroups) is
complete, and capability needs both limits and spread. Instead of raising,
everything that cannot be computed yet is ``None``, so read models never fail
because a batch is new, empty or (pathologically) has no variance.
"""

from __future__ import annotations

from dataclasses import dataclass

from pressline.domain import spc
from pressline.domain.errors import InsufficientDataError, ValidationError
from pressline.domain.models import Product, ValueSummary
from pressline.domain.spc import Capability, ControlLimits
from pressline.ports.repositories import UnitOfWork


@dataclass(frozen=True, slots=True)
class BaselineStatus:
    """Progress of the SPC baseline: ``available`` of ``required`` subgroups exist."""

    required: int
    available: int

    @property
    def complete(self) -> bool:
        """Whether control limits can be computed (the baseline is full)."""
        return self.available >= self.required


@dataclass(frozen=True, slots=True)
class BatchStatistics:
    """Control limits, weight summary and capability of a batch, each ``None`` if unknown."""

    baseline: BaselineStatus
    limits: ControlLimits | None
    weight_summary: ValueSummary | None
    capability: Capability | None


async def batch_statistics(
    uow: UnitOfWork, batch_id: int, product: Product, *, baseline_subgroups: int
) -> BatchStatistics:
    """Compute the SPC statistics of a batch from its stored subgroups."""
    revolution_count = await uow.measurements.count_revolutions(batch_id)
    baseline = BaselineStatus(
        required=baseline_subgroups, available=min(revolution_count, baseline_subgroups)
    )
    limits: ControlLimits | None = None
    if baseline.complete:
        baseline_data = await uow.measurements.subgroups(batch_id, first=baseline_subgroups)
        try:
            limits = spc.control_limits(baseline_data)
        except (InsufficientDataError, ValidationError):
            limits = None
    summary = await uow.measurements.weight_summary(batch_id) if revolution_count else None
    capability: Capability | None = None
    if limits is not None and summary is not None:
        try:
            capability = spc.process_capability(
                limits, summary, lsl=product.weight_lsl_mg, usl=product.weight_usl_mg
            )
        except (InsufficientDataError, ValidationError):
            capability = None
    return BatchStatistics(
        baseline=baseline, limits=limits, weight_summary=summary, capability=capability
    )
