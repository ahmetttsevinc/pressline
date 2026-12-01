"""Statistical process control: subgroup statistics, X-bar/S control limits,
process capability and the Nelson rules used for alarms.

One subgroup is one turret revolution, so ``n`` equals the station count of the
machine. Because ``n`` is typically above 10, the X-bar/S chart is used (not
X-bar/R). All constants are computed from ``c4(n)`` instead of a lookup table,
so any station count works.

Every function here is pure. Nelson rule functions take the chronological
sequence of subgroup means (oldest first) and answer one question: does the
rule fire *at the most recent point*? The ingest pipeline calls them once per
new revolution with the last few means.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

from pressline.domain.errors import InsufficientDataError, ValidationError
from pressline.domain.models import SubgroupStats, ValueSummary

RULE_2_RUN_LENGTH = 9
"""Nelson rule 2: this many consecutive means on the same side of the center line."""

RULE_3_RUN_LENGTH = 6
"""Nelson rule 3: this many consecutive means steadily increasing or decreasing."""

RULE_5_WINDOW = 3
"""Nelson rule 5: window size; 2 of these 3 means beyond 2 sigma on the same side."""

RULES_HISTORY = max(RULE_2_RUN_LENGTH, RULE_3_RUN_LENGTH, RULE_5_WINDOW)
"""How many of the most recent means a caller must pass so that every rule can fire."""


@dataclass(frozen=True, slots=True)
class ControlLimits:
    """Center line and limits of an X-bar/S chart, computed from a baseline.

    ``sigma_within`` estimates the standard deviation of individual values
    (``S-bar / c4``); ``sigma_mean`` is the standard deviation of a subgroup
    mean (``sigma_within / sqrt(n)``), which is the "sigma" the Nelson rules
    refer to. ``ucl_x - center == 3 * sigma_mean`` by construction.
    """

    n: int
    subgroup_count: int
    center: float
    s_bar: float
    c4: float
    ucl_x: float
    lcl_x: float
    ucl_s: float
    lcl_s: float
    sigma_within: float
    sigma_mean: float


@dataclass(frozen=True, slots=True)
class Capability:
    """Process capability (within sigma) and performance (overall sigma) indices."""

    cp: float
    cpk: float
    pp: float
    ppk: float


def c4(n: int) -> float:
    """Return the bias correction constant ``c4`` for subgroup size ``n``.

    ``c4(n) = sqrt(2 / (n - 1)) * Gamma(n / 2) / Gamma((n - 1) / 2)``, evaluated
    with ``lgamma`` so large ``n`` does not overflow. ``E[s] = c4 * sigma`` for
    normally distributed data.
    """
    if n < 2:
        raise InsufficientDataError(f"c4 needs a subgroup size of at least 2, got {n}")
    log_ratio = math.lgamma(n / 2) - math.lgamma((n - 1) / 2)
    return math.sqrt(2 / (n - 1)) * math.exp(log_ratio)


def subgroup_stats(revolution_id: int, ts: datetime, values: Sequence[float]) -> SubgroupStats:
    """Return mean and sample standard deviation of one subgroup (one revolution)."""
    if len(values) < 2:
        raise InsufficientDataError(
            f"a subgroup needs at least 2 values, revolution {revolution_id} has {len(values)}"
        )
    return SubgroupStats(
        revolution_id=revolution_id,
        ts=ts,
        n=len(values),
        mean=statistics.fmean(values),
        std=statistics.stdev(values),
    )


def summarize(values: Sequence[float]) -> ValueSummary:
    """Return count, mean and sample standard deviation of individual values."""
    if len(values) < 2:
        raise InsufficientDataError(f"a summary needs at least 2 values, got {len(values)}")
    return ValueSummary(
        count=len(values), mean=statistics.fmean(values), std=statistics.stdev(values)
    )


def control_limits(subgroups: Sequence[SubgroupStats]) -> ControlLimits:
    """Compute X-bar/S control limits from baseline subgroups.

    Raises ``InsufficientDataError`` for fewer than two subgroups or when the
    data has no (numerically usable) variance, and ``ValidationError`` when the
    subgroups do not all have the same size.
    """
    if len(subgroups) < 2:
        raise InsufficientDataError(
            f"control limits need at least 2 subgroups, got {len(subgroups)}"
        )
    sizes = {subgroup.n for subgroup in subgroups}
    if len(sizes) != 1:
        raise ValidationError(f"subgroups must share one size n, got sizes {sorted(sizes)}")
    n = sizes.pop()
    c4_n = c4(n)
    center = statistics.fmean(subgroup.mean for subgroup in subgroups)
    s_bar = statistics.fmean(subgroup.std for subgroup in subgroups)

    sigma_within = s_bar / c4_n
    sigma_mean = sigma_within / math.sqrt(n)
    a3 = 3 / (c4_n * math.sqrt(n))
    b_spread = 3 * math.sqrt(1 - c4_n**2) / c4_n
    limits = ControlLimits(
        n=n,
        subgroup_count=len(subgroups),
        center=center,
        s_bar=s_bar,
        c4=c4_n,
        ucl_x=center + a3 * s_bar,
        lcl_x=center - a3 * s_bar,
        ucl_s=(1 + b_spread) * s_bar,
        lcl_s=max(0.0, 1 - b_spread) * s_bar,
        sigma_within=sigma_within,
        sigma_mean=sigma_mean,
    )
    # Also rejects a spread so small that it vanishes in float rounding of the center.
    if not limits.lcl_x < center < limits.ucl_x:
        raise InsufficientDataError("baseline subgroups have zero variance")
    return limits


def capability(
    *, mean: float, sigma_within: float, sigma_overall: float, lsl: float, usl: float
) -> Capability:
    """Compute Cp/Cpk (from within sigma) and Pp/Ppk (from overall sigma)."""
    if not lsl < usl:
        raise ValidationError(f"lower spec limit {lsl} must be below upper spec limit {usl}")
    if sigma_within <= 0 or sigma_overall <= 0:
        raise InsufficientDataError("capability needs a positive within and overall sigma")
    spec_width = usl - lsl
    nearest_limit_distance = min(usl - mean, mean - lsl)
    return Capability(
        cp=spec_width / (6 * sigma_within),
        cpk=nearest_limit_distance / (3 * sigma_within),
        pp=spec_width / (6 * sigma_overall),
        ppk=nearest_limit_distance / (3 * sigma_overall),
    )


def process_capability(
    limits: ControlLimits, summary: ValueSummary, *, lsl: float, usl: float
) -> Capability:
    """Batch capability: within sigma from the chart, mean and overall sigma from all values.

    Convenience wrapper around ``capability`` for the usual case.
    """
    return capability(
        mean=summary.mean,
        sigma_within=limits.sigma_within,
        sigma_overall=summary.std,
        lsl=lsl,
        usl=usl,
    )


def nelson_rule_1(means: Sequence[float], limits: ControlLimits) -> bool:
    """Rule 1: the most recent mean lies beyond 3 sigma (outside the X-bar control limits)."""
    if not means:
        return False
    latest = means[-1]
    return latest > limits.ucl_x or latest < limits.lcl_x


def nelson_rule_2(means: Sequence[float], limits: ControlLimits) -> bool:
    """Rule 2: the last 9 means all lie strictly on the same side of the center line.

    A mean exactly on the center line belongs to neither side and breaks the run.
    """
    if len(means) < RULE_2_RUN_LENGTH:
        return False
    run = means[-RULE_2_RUN_LENGTH:]
    return all(m > limits.center for m in run) or all(m < limits.center for m in run)


def nelson_rule_3(means: Sequence[float]) -> bool:
    """Rule 3: the last 6 means are strictly increasing or strictly decreasing.

    Six points means five consecutive steps in the same direction; a repeated
    value is not a step and breaks the trend.
    """
    if len(means) < RULE_3_RUN_LENGTH:
        return False
    run = means[-RULE_3_RUN_LENGTH:]
    steps = [later - earlier for earlier, later in pairwise(run)]
    return all(step > 0 for step in steps) or all(step < 0 for step in steps)


def nelson_rule_5(means: Sequence[float], limits: ControlLimits) -> bool:
    """Rule 5: 2 of the last 3 means lie beyond 2 sigma on the same side.

    The rule fires at the point that completes the pattern, so the most recent
    mean must itself be one of the (at least) two points beyond 2 sigma. This
    avoids reporting the same pattern again one revolution later.
    """
    if len(means) < 2:
        return False
    window = means[-RULE_5_WINDOW:]
    upper = limits.center + 2 * limits.sigma_mean
    lower = limits.center - 2 * limits.sigma_mean
    latest = window[-1]
    if latest > upper:
        return sum(m > upper for m in window) >= 2
    if latest < lower:
        return sum(m < lower for m in window) >= 2
    return False
