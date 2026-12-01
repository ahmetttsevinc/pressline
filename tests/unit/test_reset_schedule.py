"""Nightly reset scheduling (pure ``next_run``) and the simulator fault clearing call."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from pressline import reset as reset_module
from pressline.config import Settings
from pressline.ports.clock import FixedClock
from pressline.reset import clear_simulator_faults, next_run

BERLIN = ZoneInfo("Europe/Berlin")


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "expected_utc"),
    [
        # Winter (CET, UTC+1): 03:00 Berlin is 02:00 UTC.
        (utc(2026, 1, 10, 1, 0), utc(2026, 1, 10, 2, 0)),
        (utc(2026, 1, 10, 2, 0), utc(2026, 1, 11, 2, 0)),  # exactly at the run time: next day
        (utc(2026, 1, 10, 2, 0) + timedelta(seconds=1), utc(2026, 1, 11, 2, 0)),
        # Summer (CEST, UTC+2): 03:00 Berlin is 01:00 UTC.
        (utc(2026, 7, 1, 0, 59), utc(2026, 7, 1, 1, 0)),
        # Late evening UTC is already the next day in Berlin.
        (utc(2026, 7, 1, 23, 30), utc(2026, 7, 2, 1, 0)),
    ],
)
def test_next_run_at_three_in_berlin(now: datetime, expected_utc: datetime) -> None:
    due = next_run(now, 3, BERLIN)
    assert due == expected_utc
    assert due.tzinfo == UTC
    local = due.astimezone(BERLIN)
    assert (local.hour, local.minute) == (3, 0)


def test_spring_forward_night_runs_at_three_with_the_new_offset() -> None:
    # 2026-03-29: clocks jump from 02:00 CET to 03:00 CEST.
    due = next_run(utc(2026, 3, 28, 23, 0), 3, BERLIN)
    assert due == utc(2026, 3, 29, 1, 0)
    assert due.astimezone(BERLIN).utcoffset() == timedelta(hours=2)


def test_fall_back_night_runs_once_at_the_first_three_oclock() -> None:
    # 2026-10-25: clocks fall back from 03:00 CEST to 02:00 CET; 02:00-03:00 happens twice.
    first = next_run(utc(2026, 10, 24, 22, 0), 2, BERLIN)
    assert first == utc(2026, 10, 25, 0, 0)
    # After the first 02:00 has passed, the second 02:00 of that night is not a new run.
    assert next_run(first, 2, BERLIN) == utc(2026, 10, 26, 1, 0)


def test_hour_that_does_not_exist_runs_right_after_the_gap() -> None:
    # 02:30 does not exist on 2026-03-29 in Berlin; hour=2 resolves to 03:00 CEST.
    due = next_run(utc(2026, 3, 28, 22, 0), 2, BERLIN)
    assert due == utc(2026, 3, 29, 1, 0)
    assert due.astimezone(BERLIN).hour == 3


def test_next_run_is_always_strictly_in_the_future_and_within_a_day() -> None:
    start = utc(2026, 3, 27, 0, 0)
    for minutes in range(0, 5 * 24 * 60, 37):
        now = start + timedelta(minutes=minutes)
        due = next_run(now, 3, BERLIN)
        assert now < due <= now + timedelta(hours=25)


def test_next_run_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        next_run(datetime(2026, 1, 1), 3, BERLIN)
    with pytest.raises(ValueError, match="hour"):
        next_run(utc(2026, 1, 1), 24, BERLIN)


async def test_clear_simulator_faults_calls_the_control_api() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"removed": 2})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        removed = await clear_simulator_faults("http://simulator:8100/", client)

    assert removed == 2
    assert [(r.method, str(r.url)) for r in requests] == [
        ("DELETE", "http://simulator:8100/faults")
    ]


@pytest.mark.parametrize(
    "response",
    [httpx.Response(500), httpx.Response(200, text="not json"), httpx.Response(200, json=[1])],
)
async def test_clear_simulator_faults_failures_are_not_fatal(response: httpx.Response) -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
        assert await clear_simulator_faults("http://simulator:8100", client) is None


async def test_unreachable_simulator_is_not_fatal() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        assert await clear_simulator_faults("http://simulator:8100", client) is None


def _almost_due_clock() -> FixedClock:
    """A clock one microsecond before the 03:00 Berlin run, so the loop does not wait."""
    return FixedClock(utc(2026, 1, 10, 2, 0) - timedelta(microseconds=1))


async def test_run_forever_keeps_going_after_a_failed_reset_until_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = asyncio.Event()
    calls: list[int] = []

    async def flaky_reset(settings: Settings, client: httpx.AsyncClient) -> None:
        calls.append(len(calls))
        if len(calls) == 1:
            raise RuntimeError("database not reachable")
        stop.set()

    monkeypatch.setattr(reset_module, "reset_once", flaky_reset)
    await asyncio.wait_for(reset_module.run_forever(Settings(), stop, _almost_due_clock()), 5)

    assert calls == [0, 1]


async def test_run_forever_returns_at_once_when_stopped_before_due(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unexpected_reset(settings: Settings, client: httpx.AsyncClient) -> None:
        raise AssertionError("must not reset after stop")

    monkeypatch.setattr(reset_module, "reset_once", unexpected_reset)
    stop = asyncio.Event()
    stop.set()
    clock = FixedClock(utc(2026, 1, 10, 3, 0))  # the next run is almost a day away

    await asyncio.wait_for(reset_module.run_forever(Settings(), stop, clock), 5)
