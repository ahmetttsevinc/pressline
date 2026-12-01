"""Fault definitions of the simulated press.

A fault is a small, immutable, validated value object. The press model applies
the active faults to every revolution it produces (see ``simulator.model``).
Parameter bounds are module constants so that the control API validates
against exactly the same limits as the model.

Stations are numbered ``1..N`` everywhere outside the model internals.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, ClassVar

MAX_PUNCH_WEAR_RATE_KN = 5.0
MAX_FILL_DRIFT_RATE_MG = 10.0
MAX_STICKING_RATE_N = 100.0
MAX_NOISE_BURST_REVS = 1000
MIN_NOISE_FACTOR = 1.0
MAX_NOISE_FACTOR = 10.0
MAX_DATA_GAP_REVS = 100


class FaultType(StrEnum):
    """The fault kinds the simulator can inject."""

    PUNCH_WEAR = "punch_wear"
    FILL_DRIFT = "fill_drift"
    STICKING = "sticking"
    NOISE_BURST = "noise_burst"
    DATA_GAP = "data_gap"


class FaultValidationError(ValueError):
    """A fault parameter is outside its allowed range."""


def _require_in_range(name: str, value: float, low: float, high: float, *, open_low: bool) -> None:
    """Raise ``FaultValidationError`` unless ``value`` lies within the bounds.

    The comparison is written so that NaN is always rejected.
    """
    above_low = value > low if open_low else value >= low
    if not (math.isfinite(value) and above_low and value <= high):
        low_bracket = "(" if open_low else "["
        raise FaultValidationError(f"{name} must be in {low_bracket}{low}, {high}], got {value}")


def _require_int(name: str, value: int, low: int, high: float) -> None:
    """Raise ``FaultValidationError`` unless ``value`` is an int within ``[low, high]``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise FaultValidationError(f"{name} must be an integer, got {value!r}")
    _require_in_range(name, value, low, high, open_low=False)


@dataclass(frozen=True, slots=True)
class PunchWear:
    """A worn punch: main force of ``station`` drops by ``rate_kn_per_rev`` per revolution."""

    kind: ClassVar[FaultType] = FaultType.PUNCH_WEAR
    station: int
    rate_kn_per_rev: float = 0.2

    def __post_init__(self) -> None:
        _require_int("station", self.station, 1, math.inf)
        _require_in_range(
            "rate_kn_per_rev", self.rate_kn_per_rev, 0.0, MAX_PUNCH_WEAR_RATE_KN, open_low=True
        )


@dataclass(frozen=True, slots=True)
class FillDrift:
    """Fill depth drifts: weight of every station changes by ``rate_mg_per_rev`` per revolution.

    Main force follows the weight through the linear force model. Negative rates
    drift downward; zero is rejected because it would be a no-op fault.
    """

    kind: ClassVar[FaultType] = FaultType.FILL_DRIFT
    rate_mg_per_rev: float = 1.0

    def __post_init__(self) -> None:
        bound = MAX_FILL_DRIFT_RATE_MG
        _require_in_range("rate_mg_per_rev", self.rate_mg_per_rev, -bound, bound, open_low=False)
        if self.rate_mg_per_rev == 0.0:
            raise FaultValidationError("rate_mg_per_rev must not be zero")


@dataclass(frozen=True, slots=True)
class Sticking:
    """Product sticks in the die: ejection force of ``station`` rises progressively."""

    kind: ClassVar[FaultType] = FaultType.STICKING
    station: int
    rate_n_per_rev: float = 10.0

    def __post_init__(self) -> None:
        _require_int("station", self.station, 1, math.inf)
        _require_in_range(
            "rate_n_per_rev", self.rate_n_per_rev, 0.0, MAX_STICKING_RATE_N, open_low=True
        )


@dataclass(frozen=True, slots=True)
class NoiseBurst:
    """All measurement noise sigmas are multiplied by ``factor`` for ``duration_revs``.

    The fault removes itself after ``duration_revs`` revolutions.
    """

    kind: ClassVar[FaultType] = FaultType.NOISE_BURST
    duration_revs: int = 20
    factor: float = 4.0

    def __post_init__(self) -> None:
        _require_int("duration_revs", self.duration_revs, 1, MAX_NOISE_BURST_REVS)
        _require_in_range("factor", self.factor, MIN_NOISE_FACTOR, MAX_NOISE_FACTOR, open_low=False)


@dataclass(frozen=True, slots=True)
class DataGap:
    """The next ``revs`` revolutions are produced but not published.

    The revolution counter keeps incrementing, so consumers see a gap in the
    revolution ids. The fault removes itself after ``revs`` revolutions.
    """

    kind: ClassVar[FaultType] = FaultType.DATA_GAP
    revs: int = 5

    def __post_init__(self) -> None:
        _require_int("revs", self.revs, 1, MAX_DATA_GAP_REVS)


FaultSpec = PunchWear | FillDrift | Sticking | NoiseBurst | DataGap
"""Union of all fault definitions."""


def fault_duration(spec: FaultSpec) -> int | None:
    """Return how many revolutions ``spec`` lasts, or ``None`` if it lasts until removed."""
    if isinstance(spec, NoiseBurst):
        return spec.duration_revs
    if isinstance(spec, DataGap):
        return spec.revs
    return None


def fault_params(spec: FaultSpec) -> dict[str, Any]:
    """Return the parameters of ``spec`` as a plain dict (for APIs and logs)."""
    return asdict(spec)


@dataclass(frozen=True, slots=True)
class ActiveFault:
    """A fault currently applied by the model.

    ``revolutions_applied`` counts the revolutions the fault has affected so far;
    progressive faults scale their effect with it.
    """

    fault_id: int
    spec: FaultSpec
    revolutions_applied: int = 0

    @property
    def kind(self) -> FaultType:
        """The fault type."""
        return self.spec.kind

    @property
    def expired(self) -> bool:
        """True once a fault with a finite duration has run its course."""
        duration = fault_duration(self.spec)
        return duration is not None and self.revolutions_applied >= duration
