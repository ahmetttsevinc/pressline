"""``batch_statistics`` and ``AuditService`` against small in-memory fakes."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import cast

import pytest

from pressline.audit import chain
from pressline.audit.service import AuditService
from pressline.domain.models import AuditEntry, Product, SubgroupStats, ValueSummary
from pressline.ports.clock import FixedClock
from pressline.ports.repositories import UnitOfWork, UnitOfWorkFactory
from pressline.services.spc_metrics import BatchStatistics, batch_statistics

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
PRODUCT = Product(
    id=1,
    code="PARA-500",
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


class FakeMeasurements:
    def __init__(self, subgroups: Sequence[SubgroupStats], summary: ValueSummary | None) -> None:
        self._subgroups = list(subgroups)
        self._summary = summary

    async def count_revolutions(self, batch_id: int) -> int:
        return len(self._subgroups)

    async def subgroups(
        self, batch_id: int, *, first: int | None = None, last: int | None = None
    ) -> Sequence[SubgroupStats]:
        return self._subgroups[:first] if first is not None else self._subgroups

    async def weight_summary(self, batch_id: int) -> ValueSummary | None:
        return self._summary


class FakeAudit:
    """``AuditRepository`` subset on a list; no locking needed in a single task."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []
        self.locks = 0

    async def lock_chain(self) -> None:
        self.locks += 1

    async def last(self) -> AuditEntry | None:
        return self.entries[-1] if self.entries else None

    async def next_id(self) -> int:
        return len(self.entries) + 1

    async def add(self, entry: AuditEntry) -> None:
        self.entries.append(entry)

    async def list_ascending(self, *, after_id: int = 0, limit: int = 1000) -> list[AuditEntry]:
        return [e for e in self.entries if e.id > after_id][:limit]


class FakeUow:
    def __init__(self, *, measurements: FakeMeasurements | None = None) -> None:
        self.measurements = measurements
        self.audit = FakeAudit()

    async def __aenter__(self) -> FakeUow:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def _subgroups(count: int, *, std: float = 2.0) -> list[SubgroupStats]:
    return [
        SubgroupStats(
            revolution_id=i, ts=T0 + timedelta(seconds=i), n=36, mean=500.0 + (i % 3) * 0.1, std=std
        )
        for i in range(1, count + 1)
    ]


async def _stats(
    subgroups: list[SubgroupStats], summary: ValueSummary | None, baseline: int = 5
) -> BatchStatistics:
    uow = cast(UnitOfWork, FakeUow(measurements=FakeMeasurements(subgroups, summary)))
    return await batch_statistics(uow, 1, PRODUCT, baseline_subgroups=baseline)


async def test_no_limits_or_capability_before_the_baseline_is_complete() -> None:
    stats = await _stats(_subgroups(4), ValueSummary(count=144, mean=500.0, std=2.0))
    assert stats.baseline.available == 4
    assert not stats.baseline.complete
    assert stats.limits is None
    assert stats.capability is None
    assert stats.weight_summary is not None


async def test_limits_and_capability_once_the_baseline_is_complete() -> None:
    stats = await _stats(_subgroups(8), ValueSummary(count=288, mean=500.0, std=2.1))
    assert stats.baseline.complete
    assert stats.baseline.available == 5
    assert stats.limits is not None
    assert stats.limits.subgroup_count == 5
    assert stats.capability is not None
    assert stats.capability.cp == pytest.approx(50 / (6 * stats.limits.sigma_within))


@pytest.mark.parametrize(
    ("subgroups", "summary"),
    [
        (_subgroups(6, std=0.0), ValueSummary(count=216, mean=500.0, std=0.0)),
        (_subgroups(6), ValueSummary(count=216, mean=500.0, std=0.0)),
        (_subgroups(6), None),
    ],
    ids=["no-spread", "no-overall-spread", "no-summary"],
)
async def test_statistics_that_cannot_be_computed_are_none(
    subgroups: list[SubgroupStats], summary: ValueSummary | None
) -> None:
    stats = await _stats(subgroups, summary)
    assert stats.capability is None


async def test_mixed_subgroup_sizes_do_not_raise() -> None:
    mixed = [*_subgroups(4), SubgroupStats(revolution_id=9, ts=T0, n=35, mean=500.0, std=2.0)]
    stats = await _stats(mixed, ValueSummary(count=179, mean=500.0, std=2.0))
    assert stats.limits is None


async def test_audit_append_links_entries_and_verify_pages_through_them() -> None:
    uow = FakeUow()
    audit = AuditService(FixedClock(T0), verify_page_size=2)
    for index in range(5):
        await audit.append(
            cast(UnitOfWork, uow),
            actor=None,
            action="TEST",
            entity_type="thing",
            entity_id=index,
            payload={"index": index},
        )

    assert uow.audit.locks == 5
    assert uow.audit.entries[0].prev_hash == chain.GENESIS_HASH
    assert all(later.prev_hash == earlier.hash for earlier, later in pairwise(uow.audit.entries))
    result = await audit.verify(cast(UnitOfWorkFactory, lambda: uow))
    assert result.ok
    assert result.checked == 5


def test_audit_service_rejects_empty_pages() -> None:
    with pytest.raises(ValueError, match="page"):
        AuditService(FixedClock(T0), verify_page_size=0)
