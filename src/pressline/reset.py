"""Nightly demo reset: ``python -m pressline.reset`` (the ``reset`` service, PRD 18.3).

A small loop instead of a cron daemon: sleep until the next
``settings.reset.hour``:00 in ``settings.reset.timezone``, then

1. clear all simulator faults (``DELETE {simulator_control_url}/faults``);
   failures are logged and do not stop the reset,
2. run ``seed --reset``: every table is emptied, the new audit chain starts
   with ``SYSTEM_RESET`` and a fresh RUNNING batch is created,
3. log one ``nightly_reset_finished`` line.

SIGTERM / SIGINT end the loop between resets (``docker compose stop``).
"""

from __future__ import annotations

import asyncio
import signal
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx

from pressline import seed
from pressline.config import Settings, get_settings
from pressline.logging import configure_logging, get_logger
from pressline.ports.clock import Clock, SystemClock

SIMULATOR_TIMEOUT_SECONDS = 5.0

_log = get_logger(__name__)


def next_run(now: datetime, hour: int, tz: ZoneInfo) -> datetime:
    """Return the next instant strictly after ``now`` at which ``tz`` shows ``hour``:00, in UTC.

    DST: on the day the clocks jump forward over ``hour`` (e.g. 02:00 in
    Europe/Berlin in March) the run happens at the first valid instant after
    the gap (03:00); on the day they fall back, at the first of the two
    occurrences of ``hour``:00. Everything is compared and returned in UTC:
    Python compares datetimes sharing a ``tzinfo`` by wall time only, and
    never considers an ambiguous wall time equal to an instant in another zone.
    """
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not 0 <= hour <= 23:
        raise ValueError(f"hour must be in 0..23, got {hour}")
    local_day = now.astimezone(tz).date()
    for day_offset in (0, 1, 2):
        wall_time = datetime.combine(local_day + timedelta(days=day_offset), time(hour), tzinfo=tz)
        # The UTC round trip resolves a non-existent wall time to a real instant.
        candidate = wall_time.astimezone(UTC)
        if candidate > now.astimezone(UTC):
            return candidate
    raise AssertionError("a matching hour exists within two days")


async def clear_simulator_faults(control_url: str, client: httpx.AsyncClient) -> int | None:
    """Ask the simulator to remove all faults; return how many it removed, ``None`` on failure."""
    url = f"{control_url.rstrip('/')}/faults"
    try:
        response = await client.delete(url, timeout=SIMULATOR_TIMEOUT_SECONDS)
        response.raise_for_status()
        removed = response.json().get("removed")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        _log.warning("simulator_faults_not_cleared", url=url, error=str(exc))
        return None
    return int(removed) if isinstance(removed, int) else None


async def reset_once(settings: Settings, client: httpx.AsyncClient) -> None:
    """Clear simulator faults, then re-seed the database from scratch."""
    removed_faults = await clear_simulator_faults(settings.web.simulator_control_url, client)
    report = await seed.run(settings, reset=True)
    _log.info(
        "nightly_reset_finished",
        removed_faults=removed_faults,
        batches=report.batches,
        users=report.users,
    )


async def run_forever(settings: Settings, stop: asyncio.Event, clock: Clock | None = None) -> None:
    """Reset at the configured hour every day until ``stop`` is set.

    A failed reset is logged and retried at the next scheduled time; the
    loop itself only ends through ``stop``.
    """
    clock = clock or SystemClock()
    tz = ZoneInfo(settings.reset.timezone)
    async with httpx.AsyncClient() as client:
        while not stop.is_set():
            due = next_run(clock.now(), settings.reset.hour, tz)
            delay = max(0.0, (due - clock.now()).total_seconds())
            _log.info("nightly_reset_scheduled", due=due.isoformat(), in_seconds=round(delay))
            if await _stopped_within(stop, delay):
                break
            try:
                await reset_once(settings, client)
            except Exception:
                _log.exception("nightly_reset_failed")
    _log.info("nightly_reset_stopped")


async def _stopped_within(stop: asyncio.Event, seconds: float) -> bool:
    """Wait up to ``seconds`` for ``stop``; return whether it was set."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        return False
    return True


async def _main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run_forever(settings, stop)


def main() -> None:
    """Command line entry point."""
    asyncio.run(_main())


if __name__ == "__main__":
    main()
