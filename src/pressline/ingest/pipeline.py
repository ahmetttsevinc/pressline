"""The ingest pipeline: every revolution from every source goes through here.

Per ``RevolutionRecord``, in one database transaction (PRD section 8):

1. **Validate** against the machine (locked ``FOR UPDATE``, which serialises
   ingest per machine) with ``domain.validation``.
2. **Deduplicate**: ``add_revolution`` inserts nothing for a known
   ``(machine, revolution_id)``; the result is ``duplicate``, not an error.
3. **Gap detection** for live sources (OPC UA, REST): skipped revolution ids
   raise a ``DATA_GAP`` alarm with the missing range. Historical CSV imports
   arrive in any order and are not checked.
4. **Assign batch**: the explicitly requested batch (CSV import into a chosen
   batch), else the machine's RUNNING batch, else none.
5. **Persist** the revolution with its SPC subgroup statistics and advance
   ``machines.last_revolution_id``.
6. **Evaluate** the alarm rules (``ingest.evaluation``), drop candidates whose
   alarm is still open, persist the rest.
7. **Notify** listeners with a compact summary (``ingest.live``); PostgreSQL
   delivers it on commit.

Bad data never raises: an unknown machine or a record failing validation is
stored in ``rejected_records`` with the reason (in its own transaction) and
reported as ``rejected``. Infrastructure errors (database down) do propagate;
the caller decides whether to retry.
"""

from __future__ import annotations

import dataclasses
import statistics
import time
from dataclasses import dataclass
from enum import StrEnum

import structlog

from pressline.config import IngestSettings, SpcSettings
from pressline.domain import alarms, spc
from pressline.domain.errors import DomainError
from pressline.domain.models import (
    Alarm,
    AlarmCandidate,
    AlarmCode,
    Batch,
    Machine,
    RevolutionRecord,
    SourceKind,
)
from pressline.domain.validation import validate_revolution
from pressline.ingest.evaluation import RevolutionEvaluator
from pressline.ingest.live import build_live_summary
from pressline.logging import get_logger
from pressline.ports.clock import Clock
from pressline.ports.repositories import LIVE_CHANNEL, UnitOfWork, UnitOfWorkFactory

_log = get_logger(__name__)

LIVE_SOURCES = frozenset({SourceKind.OPCUA, SourceKind.REST})
"""Sources delivering revolutions as they happen; only these are checked for gaps."""


class IngestStatus(StrEnum):
    """What happened to a record."""

    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Outcome of ``IngestPipeline.process`` for one record.

    ``reason`` is set for ``rejected`` (and stored with the rejected record,
    whose id is ``rejected_record_id``). ``alarm_ids`` / ``alarm_codes`` list
    the alarms newly raised by an accepted record, in the same order.
    """

    status: IngestStatus
    machine_code: str
    revolution_id: int
    batch_id: int | None = None
    reason: str | None = None
    rejected_record_id: int | None = None
    alarm_ids: tuple[int, ...] = ()
    alarm_codes: tuple[AlarmCode, ...] = ()


@dataclass(frozen=True, slots=True)
class _Rejection:
    reason: str


class IngestPipeline:
    """Validates, stores and evaluates revolutions (see the module docstring).

    One instance is shared by all adapters of a process; it keeps the SPC
    baseline cache. ``process`` may be called concurrently: the machine row lock
    serialises revolutions of the same machine.
    """

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        spc_settings: SpcSettings,
        ingest_settings: IngestSettings,
        clock: Clock,
    ) -> None:
        self._uow_factory = uow_factory
        self._ingest_settings = ingest_settings
        self._clock = clock
        self._evaluator = RevolutionEvaluator(spc_settings)

    async def process(
        self, record: RevolutionRecord, *, batch_id: int | None = None
    ) -> IngestResult:
        """Ingest one revolution; ``batch_id`` overrides the assignment to the running batch."""
        with structlog.contextvars.bound_contextvars(
            revolution_id=record.revolution_id, machine_code=record.machine_code
        ):
            started = time.perf_counter()
            async with self._uow_factory() as uow:
                outcome = await self._ingest(uow, record, batch_id)
            if isinstance(outcome, _Rejection):
                outcome = await self._reject(record, outcome.reason)
            self._log_result(outcome, time.perf_counter() - started)
            return outcome

    async def _ingest(
        self, uow: UnitOfWork, record: RevolutionRecord, requested_batch_id: int | None
    ) -> IngestResult | _Rejection:
        machine = await uow.machines.get_by_code(record.machine_code, for_update=True)
        if machine is None:
            return _Rejection(f"unknown machine {record.machine_code!r}")
        try:
            validate_revolution(record, machine.station_count)
            weight_stats = spc.subgroup_stats(
                record.revolution_id, record.ts, [m.weight_mg for m in record.measurements]
            )
        except DomainError as exc:
            return _Rejection(str(exc))
        batch = await self._assign_batch(uow, machine, requested_batch_id)
        if isinstance(batch, _Rejection):
            return batch
        batch_id = None if batch is None else batch.id

        added = await uow.measurements.add_revolution(
            machine_id=machine.id,
            batch_id=batch_id,
            record=record,
            weight_stats=weight_stats,
            main_force_mean_kn=statistics.fmean(m.main_force_kn for m in record.measurements),
        )
        if not added:
            return IngestResult(
                IngestStatus.DUPLICATE, record.machine_code, record.revolution_id, batch_id
            )
        await uow.machines.advance_last_revolution(machine.id, record.revolution_id)

        product = None if batch is None else await uow.products.get(batch.product_id)
        evaluation = await self._evaluator.evaluate(
            uow.measurements,
            record=record,
            machine_id=machine.id,
            batch_id=batch_id,
            product=product,
        )
        gap = self._gap_candidate(machine, record)
        candidates = [gap, *evaluation.candidates] if gap else list(evaluation.candidates)
        raised = await self._raise_alarms(uow, machine.id, batch_id, candidates)

        summary = build_live_summary(
            record,
            batch_id=batch_id,
            weight_stats=weight_stats,
            deviating_stations=evaluation.deviating_stations,
            alarms=raised,
        )
        await uow.events.publish(LIVE_CHANNEL, summary)
        await uow.commit()
        return IngestResult(
            IngestStatus.ACCEPTED,
            record.machine_code,
            record.revolution_id,
            batch_id,
            alarm_ids=tuple(alarm.id for alarm in raised),
            alarm_codes=tuple(alarm.code for alarm in raised),
        )

    @staticmethod
    async def _assign_batch(
        uow: UnitOfWork, machine: Machine, requested_batch_id: int | None
    ) -> Batch | _Rejection | None:
        if requested_batch_id is None:
            return await uow.batches.get_running_for_machine(machine.id)
        batch = await uow.batches.get(requested_batch_id)
        if batch is None:
            return _Rejection(f"batch {requested_batch_id} does not exist")
        if batch.machine_id != machine.id:
            return _Rejection(
                f"batch {batch.batch_number} belongs to another machine than {machine.code}"
            )
        return batch

    def _gap_candidate(self, machine: Machine, record: RevolutionRecord) -> AlarmCandidate | None:
        if record.source not in LIVE_SOURCES:
            return None
        return alarms.data_gap_alarm(
            machine.last_revolution_id,
            record.revolution_id,
            max_gap=self._ingest_settings.max_gap_revolutions,
        )

    async def _raise_alarms(
        self,
        uow: UnitOfWork,
        machine_id: int,
        batch_id: int | None,
        candidates: list[AlarmCandidate],
    ) -> list[Alarm]:
        if not candidates:
            return []
        open_keys = await uow.alarms.open_keys(machine_id=machine_id, batch_id=batch_id)
        new = alarms.deduplicate(candidates, open_keys)
        for suppressed in (c for c in candidates if c not in new):
            # An open DATA_GAP absorbs later gaps; keep their ranges in the log.
            log = _log.warning if suppressed.code is AlarmCode.DATA_GAP else _log.debug
            log("alarm_suppressed_while_open", code=suppressed.code, message=suppressed.message)
        raised_at = self._clock.now()
        return [
            await uow.alarms.add(
                machine_id=machine_id, batch_id=batch_id, candidate=candidate, raised_at=raised_at
            )
            for candidate in new
        ]

    async def _reject(self, record: RevolutionRecord, reason: str) -> IngestResult:
        async with self._uow_factory() as uow:
            rejected_id = await uow.rejected.add(
                source=record.source,
                payload=dataclasses.asdict(record),
                reason=reason,
                received_at=self._clock.now(),
            )
            await uow.commit()
        return IngestResult(
            IngestStatus.REJECTED,
            record.machine_code,
            record.revolution_id,
            reason=reason,
            rejected_record_id=rejected_id,
        )

    @staticmethod
    def _log_result(result: IngestResult, duration_s: float) -> None:
        fields = {
            "status": result.status.value,
            "batch_id": result.batch_id,
            "duration_ms": round(duration_s * 1000, 2),
        }
        if result.status is IngestStatus.REJECTED:
            _log.warning("revolution_rejected", reason=result.reason, **fields)
        elif result.alarm_codes:
            _log.info("revolution_ingested", alarms=list(result.alarm_codes), **fields)
        else:
            _log.debug("revolution_ingested", **fields)
