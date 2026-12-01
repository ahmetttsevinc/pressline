"""Reconnect backoff policy: 0.5 s doubling up to 10 s, with bounded jitter."""

from __future__ import annotations

import itertools

import pytest

from pressline.adapters.backoff import ExponentialBackoff, backoff_delay


def test_delay_doubles_from_half_a_second_and_caps_at_ten() -> None:
    delays = [backoff_delay(attempt, jitter=0.0) for attempt in range(8)]

    assert delays == [0.5, 1.0, 2.0, 4.0, 8.0, 10.0, 10.0, 10.0]


@pytest.mark.parametrize(("unit_random", "expected"), [(0.0, 0.8), (0.5, 1.0), (1.0, 1.2)])
def test_jitter_spreads_the_delay_symmetrically(unit_random: float, expected: float) -> None:
    assert backoff_delay(1, jitter=0.2, unit_random=unit_random) == pytest.approx(expected)


def test_jitter_never_exceeds_the_maximum() -> None:
    assert backoff_delay(10, jitter=0.2, unit_random=0.99) == 10.0
    assert backoff_delay(10, jitter=0.2, unit_random=0.0) == pytest.approx(8.0)


def test_huge_attempt_numbers_do_not_overflow() -> None:
    assert backoff_delay(10_000, jitter=0.0) == 10.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"attempt": -1},
        {"attempt": 0, "initial": 0.0},
        {"attempt": 0, "initial": 20.0, "maximum": 10.0},
        {"attempt": 0, "factor": 0.5},
        {"attempt": 0, "jitter": 1.0},
    ],
)
def test_invalid_parameters_are_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError, match=r"must|need"):
        backoff_delay(**kwargs)  # type: ignore[arg-type]


def test_stateful_backoff_advances_and_resets() -> None:
    backoff = ExponentialBackoff(jitter=0.0)

    first = [backoff.next_delay() for _ in range(3)]
    backoff.reset()

    assert first == [0.5, 1.0, 2.0]
    assert backoff.next_delay() == 0.5


def test_stateful_backoff_draws_jitter_from_the_injected_source() -> None:
    draws = itertools.cycle([0.0, 1.0])
    backoff = ExponentialBackoff(
        initial=1.0, maximum=100.0, jitter=0.5, unit_random=lambda: next(draws)
    )

    assert [backoff.next_delay() for _ in range(2)] == [pytest.approx(0.5), pytest.approx(3.0)]


def test_stateful_backoff_validates_up_front() -> None:
    with pytest.raises(ValueError, match="initial"):
        ExponentialBackoff(initial=0.0)
