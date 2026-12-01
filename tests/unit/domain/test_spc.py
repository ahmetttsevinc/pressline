"""Unit tests of SPC statistics and Nelson rules against hand-checked values."""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from pressline.domain import spc
from pressline.domain.errors import InsufficientDataError, ValidationError
from pressline.domain.models import SubgroupStats, ValueSummary
from pressline.domain.spc import ControlLimits

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


def subgroup(mean: float, std: float, n: int = 5, revolution_id: int = 1) -> SubgroupStats:
    return SubgroupStats(revolution_id=revolution_id, ts=T0, n=n, mean=mean, std=std)


def limits_around(center: float = 500.0, sigma_mean: float = 1.0) -> ControlLimits:
    """Chart with center 500 and sigma of the mean 1: 2 sigma = 498/502, 3 sigma = 497/503."""
    return ControlLimits(
        n=36,
        subgroup_count=25,
        center=center,
        s_bar=sigma_mean * 6 * spc.c4(36),
        c4=spc.c4(36),
        ucl_x=center + 3 * sigma_mean,
        lcl_x=center - 3 * sigma_mean,
        ucl_s=1.0,
        lcl_s=0.0,
        sigma_within=sigma_mean * 6,
        sigma_mean=sigma_mean,
    )


class TestC4:
    @pytest.mark.parametrize(
        ("n", "table_value"), [(2, 0.7979), (5, 0.9400), (10, 0.9727), (25, 0.9896)]
    )
    def test_matches_published_table(self, n: int, table_value: float) -> None:
        assert spc.c4(n) == pytest.approx(table_value, abs=5e-5)

    def test_large_n_does_not_overflow_and_tends_to_one(self) -> None:
        assert spc.c4(10_000) == pytest.approx(1.0, abs=1e-4)

    @pytest.mark.parametrize("n", [1, 0, -3])
    def test_rejects_subgroups_smaller_than_two(self, n: int) -> None:
        with pytest.raises(InsufficientDataError):
            spc.c4(n)


class TestSubgroupStatsAndSummary:
    def test_subgroup_stats_use_sample_standard_deviation(self) -> None:
        stats = spc.subgroup_stats(42, T0, [1.0, 2.0, 3.0, 4.0])
        assert stats == SubgroupStats(
            revolution_id=42, ts=T0, n=4, mean=2.5, std=pytest.approx(math.sqrt(5 / 3))
        )

    def test_subgroup_needs_two_values(self) -> None:
        with pytest.raises(InsufficientDataError, match="revolution 7"):
            spc.subgroup_stats(7, T0, [500.0])

    def test_summarize(self) -> None:
        assert spc.summarize([2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]) == ValueSummary(
            count=8, mean=5.0, std=pytest.approx(2.138089935)
        )

    def test_summarize_needs_two_values(self) -> None:
        with pytest.raises(InsufficientDataError):
            spc.summarize([])


class TestControlLimits:
    def test_n5_matches_table_constants(self) -> None:
        # Table constants for n = 5: A3 = 1.427, B3 = 0, B4 = 2.089.
        limits = spc.control_limits([subgroup(10, 1), subgroup(12, 2), subgroup(11, 3)])
        assert limits.n == 5
        assert limits.subgroup_count == 3
        assert limits.center == pytest.approx(11.0)
        assert limits.s_bar == pytest.approx(2.0)
        assert limits.ucl_x == pytest.approx(11 + 1.427 * 2, abs=1e-3)
        assert limits.lcl_x == pytest.approx(11 - 1.427 * 2, abs=1e-3)
        assert limits.ucl_s == pytest.approx(2.089 * 2, abs=1e-3)
        assert limits.lcl_s == 0.0

    def test_n25_has_positive_lower_s_limit(self) -> None:
        # Table constants for n = 25: A3 = 0.606, B3 = 0.565, B4 = 1.435.
        limits = spc.control_limits([subgroup(500, 4, n=25), subgroup(502, 6, n=25)])
        assert limits.ucl_x == pytest.approx(501 + 0.606 * 5, abs=1e-2)
        assert limits.lcl_s == pytest.approx(0.565 * 5, abs=1e-2)
        assert limits.ucl_s == pytest.approx(1.435 * 5, abs=1e-2)

    def test_sigma_estimates_are_consistent(self) -> None:
        limits = spc.control_limits([subgroup(500, 4, n=36), subgroup(500, 6, n=36)])
        assert limits.sigma_within == pytest.approx(5 / spc.c4(36))
        assert limits.sigma_mean == pytest.approx(limits.sigma_within / 6)
        assert limits.ucl_x - limits.center == pytest.approx(3 * limits.sigma_mean)

    def test_needs_two_subgroups(self) -> None:
        with pytest.raises(InsufficientDataError, match="at least 2 subgroups"):
            spc.control_limits([subgroup(500, 1)])

    def test_rejects_zero_variance(self) -> None:
        with pytest.raises(InsufficientDataError, match="zero variance"):
            spc.control_limits([subgroup(500, 0), subgroup(500, 0)])

    def test_rejects_mixed_subgroup_sizes(self) -> None:
        with pytest.raises(ValidationError, match=r"\[5, 6\]"):
            spc.control_limits([subgroup(500, 1, n=5), subgroup(500, 1, n=6)])


class TestCapability:
    def test_centered_process(self) -> None:
        cap = spc.capability(mean=500, sigma_within=5, sigma_overall=10, lsl=470, usl=530)
        assert cap.cp == pytest.approx(2.0)
        assert cap.cpk == pytest.approx(2.0)
        assert cap.pp == pytest.approx(1.0)
        assert cap.ppk == pytest.approx(1.0)

    def test_off_center_process_lowers_cpk_only(self) -> None:
        cap = spc.capability(mean=515, sigma_within=5, sigma_overall=5, lsl=470, usl=530)
        assert cap.cp == pytest.approx(2.0)
        assert cap.cpk == pytest.approx(1.0)

    def test_mean_outside_spec_gives_negative_cpk(self) -> None:
        cap = spc.capability(mean=540, sigma_within=5, sigma_overall=5, lsl=470, usl=530)
        assert cap.cpk < 0

    @pytest.mark.parametrize(("lsl", "usl"), [(530, 470), (500, 500)])
    def test_rejects_inverted_spec_limits(self, lsl: float, usl: float) -> None:
        with pytest.raises(ValidationError):
            spc.capability(mean=500, sigma_within=5, sigma_overall=5, lsl=lsl, usl=usl)

    @pytest.mark.parametrize(("within", "overall"), [(0, 5), (5, 0)])
    def test_rejects_zero_sigma(self, within: float, overall: float) -> None:
        with pytest.raises(InsufficientDataError):
            spc.capability(mean=500, sigma_within=within, sigma_overall=overall, lsl=470, usl=530)

    def test_process_capability_combines_chart_and_summary(self) -> None:
        limits = spc.control_limits([subgroup(500, 4, n=36), subgroup(500, 6, n=36)])
        summary = ValueSummary(count=72, mean=505.0, std=6.0)
        cap = spc.process_capability(limits, summary, lsl=475, usl=525)
        assert cap == spc.capability(
            mean=505.0,
            sigma_within=limits.sigma_within,
            sigma_overall=6.0,
            lsl=475,
            usl=525,
        )


class TestNelsonRule1:
    def test_fires_above_upper_limit(self) -> None:
        assert spc.nelson_rule_1([500.0, 503.1], limits_around())

    def test_fires_below_lower_limit(self) -> None:
        assert spc.nelson_rule_1([496.9], limits_around())

    def test_point_on_the_limit_is_not_beyond(self) -> None:
        assert not spc.nelson_rule_1([503.0], limits_around())

    def test_only_the_most_recent_point_counts(self) -> None:
        assert not spc.nelson_rule_1([510.0, 500.0], limits_around())

    def test_empty_history(self) -> None:
        assert not spc.nelson_rule_1([], limits_around())


class TestNelsonRule2:
    def test_nelson_rule_2_triggers_on_nine_points_above_center(self) -> None:
        means = [499.0] + [500.5] * 9
        assert spc.nelson_rule_2(means, limits_around())

    def test_triggers_on_nine_points_below_center(self) -> None:
        assert spc.nelson_rule_2([499.5] * 9, limits_around())

    def test_eight_points_are_not_enough(self) -> None:
        assert not spc.nelson_rule_2([499.0] + [500.5] * 8, limits_around())

    def test_point_on_center_line_breaks_the_run(self) -> None:
        means = [500.5] * 4 + [500.0] + [500.5] * 4
        assert not spc.nelson_rule_2(means, limits_around())

    def test_alternating_sides_do_not_fire(self) -> None:
        assert not spc.nelson_rule_2([500.5, 499.5] * 5, limits_around())


class TestNelsonRule3:
    def test_nelson_rule_3_ignores_five_increasing_points(self) -> None:
        assert not spc.nelson_rule_3([499.0, 499.5, 500.0, 500.5, 501.0])

    def test_triggers_on_six_increasing_points(self) -> None:
        assert spc.nelson_rule_3([499.0, 499.5, 500.0, 500.5, 501.0, 501.5])

    def test_triggers_on_six_decreasing_points(self) -> None:
        assert spc.nelson_rule_3([510.0, 501.5, 501.0, 500.5, 500.0, 499.5, 499.0])

    def test_equal_neighbours_break_the_trend(self) -> None:
        assert not spc.nelson_rule_3([499.0, 499.5, 500.0, 500.0, 500.5, 501.0])

    def test_trend_must_reach_the_most_recent_point(self) -> None:
        assert not spc.nelson_rule_3([499.0, 499.5, 500.0, 500.5, 501.0, 501.5, 500.0])


class TestNelsonRule5:
    # With limits_around(): 2 sigma band is 498..502.

    @pytest.mark.parametrize(
        "means",
        [
            [502.5, 500.0, 502.5],
            [500.0, 502.5, 502.1],
            [502.5, 502.5],
            [497.5, 500.0, 497.9],
            [497.5, 496.0],
        ],
    )
    def test_fires_when_latest_completes_two_of_three(self, means: list[float]) -> None:
        assert spc.nelson_rule_5(means, limits_around())

    @pytest.mark.parametrize(
        "means",
        [
            [502.5],
            [500.0, 500.0, 502.5],
            [502.5, 500.0, 500.0, 502.5],
            [502.5, 497.5],
            [497.5, 502.5, 502.0],
            [502.5, 502.5, 500.0],
        ],
    )
    def test_does_not_fire(self, means: list[float]) -> None:
        assert not spc.nelson_rule_5(means, limits_around())


def test_rules_history_covers_every_rule() -> None:
    assert spc.RULES_HISTORY == 9
