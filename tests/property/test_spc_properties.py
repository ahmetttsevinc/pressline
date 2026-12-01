"""Property tests of the SPC statistics (PRD 14.2).

Weights are generated with a resolution of 0.01 mg, like a real balance, so
"zero variance" only happens when values are actually identical rather than
differing in the 15th significant digit.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

from hypothesis import assume, given
from hypothesis import strategies as st

from pressline.domain import spc
from pressline.domain.models import SubgroupStats
from pressline.domain.spc import Capability

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)

weights = st.integers(min_value=40_000, max_value=60_000).map(lambda centi_mg: centi_mg / 100)


@st.composite
def subgroup_values(draw: st.DrawFn) -> list[list[float]]:
    """Between 2 and 10 subgroups of equal size n (2..12) with at least some variation."""
    n = draw(st.integers(min_value=2, max_value=12))
    count = draw(st.integers(min_value=2, max_value=10))
    groups = draw(
        st.lists(st.lists(weights, min_size=n, max_size=n), min_size=count, max_size=count)
    )
    assume(any(len(set(group)) > 1 for group in groups))
    return groups


spec_limits = st.tuples(
    st.floats(min_value=300, max_value=500), st.floats(min_value=1, max_value=300)
).map(lambda lsl_width: (lsl_width[0], lsl_width[0] + lsl_width[1]))


def analyse(groups: list[list[float]], lsl: float, usl: float) -> Capability:
    subgroups = [spc.subgroup_stats(i, T0, values) for i, values in enumerate(groups)]
    limits = spc.control_limits(subgroups)
    summary = spc.summarize([value for group in groups for value in group])
    return spc.process_capability(limits, summary, lsl=lsl, usl=usl)


def close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


@given(groups=subgroup_values(), limits=spec_limits)
def test_cpk_never_exceeds_cp(groups: list[list[float]], limits: tuple[float, float]) -> None:
    cap = analyse(groups, *limits)
    assert cap.cpk <= cap.cp or close(cap.cpk, cap.cp)
    assert cap.ppk <= cap.pp or close(cap.ppk, cap.pp)


@given(
    groups=subgroup_values(),
    limits=spec_limits,
    shift=st.integers(min_value=-5_000, max_value=5_000).map(lambda c: c / 100),
)
def test_cp_is_invariant_under_shifting_the_data(
    groups: list[list[float]], limits: tuple[float, float], shift: float
) -> None:
    shifted = [[value + shift for value in group] for group in groups]
    original, moved = analyse(groups, *limits), analyse(shifted, *limits)
    assert close(original.cp, moved.cp)
    assert close(original.pp, moved.pp)


@given(groups=subgroup_values(), limits=spec_limits)
def test_cpk_is_maximal_when_the_mean_is_centered(
    groups: list[list[float]], limits: tuple[float, float]
) -> None:
    lsl, usl = limits
    subgroups = [spc.subgroup_stats(i, T0, values) for i, values in enumerate(groups)]
    sigma_within = spc.control_limits(subgroups).sigma_within
    summary = spc.summarize([value for group in groups for value in group])

    def cpk_at(mean: float) -> float:
        return spc.capability(
            mean=mean,
            sigma_within=sigma_within,
            sigma_overall=summary.std,
            lsl=lsl,
            usl=usl,
        ).cpk

    centered = cpk_at((lsl + usl) / 2)
    assert cpk_at(summary.mean) <= centered or close(cpk_at(summary.mean), centered)


@given(
    groups=subgroup_values(),
    limits=spec_limits,
    factor=st.floats(min_value=0.01, max_value=100),
)
def test_scaling_data_and_spec_limits_keeps_cp_and_cpk(
    groups: list[list[float]], limits: tuple[float, float], factor: float
) -> None:
    lsl, usl = limits
    scaled = [[value * factor for value in group] for group in groups]
    original = analyse(groups, lsl, usl)
    rescaled = analyse(scaled, lsl * factor, usl * factor)
    assert close(original.cp, rescaled.cp)
    assert close(original.cpk, rescaled.cpk)


@given(groups=subgroup_values())
def test_control_limits_enclose_the_center_line(groups: list[list[float]]) -> None:
    limits = spc.control_limits(
        [spc.subgroup_stats(i, T0, values) for i, values in enumerate(groups)]
    )
    assert limits.s_bar > 0
    assert limits.lcl_x < limits.center < limits.ucl_x
    assert 0 <= limits.lcl_s < limits.s_bar < limits.ucl_s


@given(n=st.integers(min_value=2, max_value=5_000))
def test_c4_is_strictly_increasing_and_between_zero_and_one(n: int) -> None:
    assert 0 < spc.c4(n) < spc.c4(n + 1) < 1


@given(
    means=st.lists(weights, min_size=1, max_size=spc.RULES_HISTORY),
    s_bar=st.integers(min_value=1, max_value=1_000).map(lambda c: c / 100),
)
def test_nelson_rules_are_symmetric_around_the_center_line(
    means: list[float], s_bar: float
) -> None:
    subgroup = SubgroupStats(revolution_id=0, ts=T0, n=36, mean=500.0, std=s_bar)
    limits = spc.control_limits([subgroup, subgroup])
    mirrored = [2 * limits.center - m for m in means]

    assert spc.nelson_rule_1(means, limits) == spc.nelson_rule_1(mirrored, limits)
    assert spc.nelson_rule_2(means, limits) == spc.nelson_rule_2(mirrored, limits)
    assert spc.nelson_rule_3(means) == spc.nelson_rule_3(mirrored)
    assert spc.nelson_rule_5(means, limits) == spc.nelson_rule_5(mirrored, limits)
