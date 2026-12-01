"""Runs long-lived data source adapters and feeds their records into the pipeline.

Each adapter gets one supervised task:

* a record that fails in the pipeline (for example the database is briefly
  unreachable) is logged with its traceback and the loop carries on with the
  next record;
* an adapter whose ``revolutions()`` iterator itself fails is stopped and
  started again after an exponential backoff;
* an adapter whose iterator ends (a finite source) simply finishes.

``run`` returns when the stop event is set; it then stops every adapter.
``restart_backoff`` creates the backoff policy of each adapter's restarts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

from pressline.adapters.backoff import ExponentialBackoff
from pressline.ingest.pipeline import IngestPipeline
from pressline.logging import get_logger
from pressline.ports.data_source import DataSourceAdapter

_log = get_logger(__name__)


class IngestRunner:
    """Supervises one consumer task per adapter (see the module docstring)."""

    def __init__(
        self,
        adapters: Sequence[DataSourceAdapter],
        pipeline: IngestPipeline,
        *,
        restart_backoff: Callable[[], ExponentialBackoff] = ExponentialBackoff,
    ) -> None:
        self._adapters = list(adapters)
        self._pipeline = pipeline
        self._restart_backoff = restart_backoff

    async def run(self, stop: asyncio.Event) -> None:
        """Consume every adapter until ``stop`` is set, then stop the adapters."""
        tasks = [
            asyncio.create_task(self._supervise(adapter), name=f"ingest:{adapter.name}")
            for adapter in self._adapters
        ]
        _log.info("ingest_started", adapters=[adapter.name for adapter in self._adapters])
        try:
            await stop.wait()
        finally:
            _log.info("ingest_stopping")
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for adapter in self._adapters:
                await self._stop_adapter(adapter)
            _log.info("ingest_stopped")

    async def _supervise(self, adapter: DataSourceAdapter) -> None:
        backoff = self._restart_backoff()
        while True:
            try:
                await adapter.start()
                await self._consume(adapter, backoff)
            except Exception:
                delay = backoff.next_delay()
                _log.exception("adapter_failed", adapter=adapter.name, restart_in_s=round(delay, 3))
                await self._stop_adapter(adapter)
                await asyncio.sleep(delay)
            else:
                _log.info("adapter_finished", adapter=adapter.name)
                return

    async def _consume(self, adapter: DataSourceAdapter, backoff: ExponentialBackoff) -> None:
        async for record in adapter.revolutions():
            backoff.reset()  # the adapter delivers again: a later failure starts a new series
            try:
                await self._pipeline.process(record)
            except Exception:
                _log.exception(
                    "revolution_processing_failed",
                    adapter=adapter.name,
                    machine_code=record.machine_code,
                    revolution_id=record.revolution_id,
                )

    @staticmethod
    async def _stop_adapter(adapter: DataSourceAdapter) -> None:
        try:
            await adapter.stop()
        except Exception:
            _log.exception("adapter_stop_failed", adapter=adapter.name)
