"""Exponential backoff with jitter for reconnect loops.

The delay before reconnect attempt ``k`` (counted from 0) is
``min(maximum, initial * factor**k)``, spread by up to ``+/- jitter`` (a
fraction) so that many clients losing the same server do not reconnect in
lock step. The jittered delay never exceeds ``maximum``.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field

DEFAULT_INITIAL_S = 0.5
DEFAULT_MAXIMUM_S = 10.0


def backoff_delay(
    attempt: int,
    *,
    initial: float = DEFAULT_INITIAL_S,
    maximum: float = DEFAULT_MAXIMUM_S,
    factor: float = 2.0,
    jitter: float = 0.2,
    unit_random: float = 0.5,
) -> float:
    """Return the delay in seconds before reconnect attempt ``attempt`` (0-based).

    ``unit_random`` is a number in ``[0, 1)``; 0.5 means "no jitter", 0 the
    shortest and values near 1 the longest delay of the jitter band.
    """
    if attempt < 0:
        raise ValueError(f"attempt must be >= 0, got {attempt}")
    if not 0 < initial <= maximum:
        raise ValueError(f"need 0 < initial <= maximum, got {initial} and {maximum}")
    if factor < 1:
        raise ValueError(f"factor must be >= 1, got {factor}")
    if not 0 <= jitter < 1:
        raise ValueError(f"jitter must be in [0, 1), got {jitter}")
    # Exponent capped so that huge attempt counts cannot overflow the float.
    base = min(maximum, initial * factor ** min(attempt, 64))
    spread = 1 + jitter * (2 * unit_random - 1)
    return min(maximum, base * spread)


@dataclass
class ExponentialBackoff:
    """Stateful ``backoff_delay``: ``next_delay`` after each failure, ``reset`` on success."""

    initial: float = DEFAULT_INITIAL_S
    maximum: float = DEFAULT_MAXIMUM_S
    factor: float = 2.0
    jitter: float = 0.2
    unit_random: Callable[[], float] = field(default=random.random, repr=False)
    attempt: int = 0

    def __post_init__(self) -> None:
        # Validate the parameters once, up front, instead of at the first failure.
        backoff_delay(
            0, initial=self.initial, maximum=self.maximum, factor=self.factor, jitter=self.jitter
        )

    def next_delay(self) -> float:
        """Return the delay before the next attempt and advance the attempt counter."""
        delay = backoff_delay(
            self.attempt,
            initial=self.initial,
            maximum=self.maximum,
            factor=self.factor,
            jitter=self.jitter,
            unit_random=self.unit_random(),
        )
        self.attempt += 1
        return delay

    def reset(self) -> None:
        """Start over with the initial delay (call after a successful connection)."""
        self.attempt = 0
