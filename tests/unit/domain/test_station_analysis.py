"""Unit tests of the per-station main force comparison."""

from __future__ import annotations

import math

import pytest

from pressline.domain.errors import ValidationError
from pressline.domain.station_analysis import StationDeviation, station_deviations


def test_uniform_turret_has_no_deviation() -> None:
    assert station_deviations(dict.fromkeys(range(1, 37), 20.0)) == []


def test_reports_signed_deviation_of_each_offending_station_in_station_order() -> None:
    means = dict.fromkeys(range(1, 11), 20.0) | {9: 23.0, 4: 17.0}
    assert station_deviations(means) == [
        StationDeviation(station=4, station_mean=17.0, turret_mean=20.0, deviation_pct=-15.0),
        StationDeviation(station=9, station_mean=23.0, turret_mean=20.0, deviation_pct=15.0),
    ]


def test_deviation_exactly_at_threshold_is_not_reported() -> None:
    means = {1: 105.0, 2: 95.0, 3: 100.0}
    assert station_deviations(means, threshold_pct=5.0) == []
    assert [d.station for d in station_deviations(means, threshold_pct=4.9)] == [1, 2]


def test_empty_input() -> None:
    assert station_deviations({}) == []


def test_turret_without_force_has_no_relative_deviation() -> None:
    assert station_deviations({1: 0.0, 2: 0.0}) == []


@pytest.mark.parametrize("threshold", [0.0, -1.0, math.nan, math.inf])
def test_rejects_invalid_threshold(threshold: float) -> None:
    with pytest.raises(ValidationError, match="threshold_pct"):
        station_deviations({1: 20.0}, threshold_pct=threshold)
