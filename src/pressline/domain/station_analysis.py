"""Per-station analysis of main compression force.

A worn punch or a sticking station shows up as one station whose mean main
force drifts away from the rest of the turret while the turret as a whole is
fine. Comparing each station with the turret mean over a short window of
revolutions catches that long before tablets leave the specification.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping
from dataclasses import dataclass

from pressline.domain.errors import ValidationError

DEFAULT_THRESHOLD_PCT = 5.0
"""A station deviating from the turret mean by more than this (in %) is flagged."""


@dataclass(frozen=True, slots=True)
class StationDeviation:
    """A station whose mean main force deviates from the turret mean beyond the threshold.

    ``deviation_pct`` is signed: negative means the station presses with less
    force than the turret average (typical for punch wear).
    """

    station: int
    station_mean: float
    turret_mean: float
    deviation_pct: float


def station_deviations(
    station_means: Mapping[int, float], threshold_pct: float = DEFAULT_THRESHOLD_PCT
) -> list[StationDeviation]:
    """Return the stations whose mean deviates from the turret mean by more than ``threshold_pct``.

    ``station_means`` maps station number to that station's mean main force
    over the analysis window. The turret mean is the unweighted mean of the
    station means. The result is ordered by station number. When the turret
    mean is zero (machine not compressing) no relative deviation exists and
    the result is empty.
    """
    if not math.isfinite(threshold_pct) or threshold_pct <= 0:
        raise ValidationError(f"threshold_pct must be a positive number, got {threshold_pct}")
    if not station_means:
        return []
    turret_mean = statistics.fmean(station_means.values())
    if turret_mean == 0:
        return []
    deviations = []
    for station in sorted(station_means):
        station_mean = station_means[station]
        deviation_pct = (station_mean - turret_mean) / turret_mean * 100
        if abs(deviation_pct) > threshold_pct:
            deviations.append(
                StationDeviation(
                    station=station,
                    station_mean=station_mean,
                    turret_mean=turret_mean,
                    deviation_pct=deviation_pct,
                )
            )
    return deviations
