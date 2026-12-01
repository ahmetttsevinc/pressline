"""Throughput requirement (PRD section 8): 100 rpm x 36 stations with p95 below 100 ms.

500 simulated revolutions go through the full pipeline into a RUNNING batch,
so every transaction does the real work: batch lookup, bulk insert, SPC
baseline and Nelson rules, station analysis, alarm de-duplication and NOTIFY.
At 100 rpm a revolution arrives every 600 ms; the budget per transaction is 100 ms.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from pressline.domain.models import Batch, SourceKind
from pressline.ingest.pipeline import IngestPipeline, IngestStatus
from pressline.simulator.model import PressModel

REVOLUTIONS = 500
STATIONS = 36
P95_BUDGET_S = 0.100
T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


async def test_pipeline_sustains_500_revolutions_with_p95_below_100_ms(
    pipeline: IngestPipeline,
    running_batch: Batch,
    row_counts: Callable[[], Awaitable[tuple[int, int]]],
) -> None:
    model = PressModel(seed=3, stations=STATIONS, rpm=100.0)
    records = [
        model.next_revolution(rid, T0 + timedelta(seconds=0.6 * rid)).to_record(
            "PRESS01", SourceKind.OPCUA
        )
        for rid in range(1, REVOLUTIONS + 1)
    ]

    durations: list[float] = []
    statuses = set()
    for record in records:
        started = time.perf_counter()
        result = await pipeline.process(record)
        durations.append(time.perf_counter() - started)
        statuses.add(result.status)

    p95 = statistics.quantiles(durations, n=20)[-1]
    print(
        f"\n{REVOLUTIONS} revolutions x {STATIONS} stations: "
        f"median {statistics.median(durations) * 1000:.1f} ms, p95 {p95 * 1000:.1f} ms, "
        f"max {max(durations) * 1000:.1f} ms, total {sum(durations):.1f} s"
    )
    assert statuses == {IngestStatus.ACCEPTED}
    assert await row_counts() == (REVOLUTIONS, REVOLUTIONS * STATIONS)
    assert p95 < P95_BUDGET_S, f"p95 transaction time {p95 * 1000:.1f} ms"
