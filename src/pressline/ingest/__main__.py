"""``python -m pressline.ingest``: the ingest service.

Loads the settings, builds every enabled adapter from ``settings.adapters``
through the entry point registry and feeds their revolutions into the
``IngestPipeline`` until SIGTERM or SIGINT. Exit codes: 0 after a graceful
shutdown, 2 for an unusable configuration (unknown adapter type, bad
options, no enabled adapter).
"""

from __future__ import annotations

import asyncio
import signal
import sys

from pressline.adapters.registry import AdapterRegistryError, build_enabled_adapters
from pressline.config import Settings, get_settings
from pressline.ingest.pipeline import IngestPipeline
from pressline.ingest.runner import IngestRunner
from pressline.logging import configure_logging, get_logger
from pressline.persistence.db import create_engine, create_session_factory
from pressline.persistence.uow import create_uow_factory
from pressline.ports.clock import SystemClock
from pressline.ports.data_source import DataSourceAdapter

EXIT_CONFIG_ERROR = 2

_log = get_logger("pressline.ingest")


async def serve(settings: Settings, adapters: list[DataSourceAdapter]) -> None:
    """Run the adapters until SIGTERM/SIGINT, then shut down gracefully."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    engine = create_engine(settings.database, application_name="pressline-ingest")
    try:
        pipeline = IngestPipeline(
            create_uow_factory(create_session_factory(engine)),
            settings.spc,
            settings.ingest,
            SystemClock(),
        )
        await IngestRunner(adapters, pipeline).run(stop)
    finally:
        await engine.dispose()


def main() -> int:
    """Entry point; returns the process exit code."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    try:
        adapters = build_enabled_adapters(settings.adapters)
    except AdapterRegistryError as exc:
        _log.error("ingest_configuration_invalid", error=str(exc))
        return EXIT_CONFIG_ERROR
    if not adapters:
        _log.error("ingest_configuration_invalid", error="no enabled adapter configured")
        return EXIT_CONFIG_ERROR
    asyncio.run(serve(settings, adapters))
    return 0


if __name__ == "__main__":
    sys.exit(main())
