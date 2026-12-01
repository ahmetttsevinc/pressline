"""Turning read models into what the templates and chart scripts display.

Pure functions only: thresholds and classes for capability tiles and the
heatmap, the JSON configuration blocks read by ``live.js`` and ``charts.js``,
and the alarm-severity ordering. Colours are never computed here; templates
map the returned grade or step to a fixed set of CSS classes.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final

from pressline.domain.models import Alarm, Product, Severity, SubgroupStats
from pressline.domain.spc import Capability, ControlLimits
from pressline.services.dashboard import DashboardView
from pressline.services.spc_metrics import BaselineStatus

CAPABLE_INDEX: Final = 1.33
MARGINAL_INDEX: Final = 1.0
HEATMAP_COLUMNS: Final = 12
HEATMAP_STEPS_PCT: Final = (1.0, 2.5, 5.0)
"""Bounds of the heatmap classes: |deviation| below 1 % is neutral, beyond 5 % saturated."""


class Grade(StrEnum):
    """Capability grade; the template shows the label next to the coloured value."""

    CAPABLE = "capable"
    MARGINAL = "marginal"
    NOT_CAPABLE = "not-capable"
    UNKNOWN = "unknown"


GRADE_LABELS: Final = {
    Grade.CAPABLE: "Capable (>= 1.33)",
    Grade.MARGINAL: "Marginal (1.00 to 1.33)",
    Grade.NOT_CAPABLE: "Not capable (< 1.00)",
    Grade.UNKNOWN: "Not available yet",
}


def grade(index: float | None) -> Grade:
    """Grade a Cp/Cpk/Pp/Ppk value: >= 1.33 capable, >= 1.0 marginal, else not capable."""
    if index is None:
        return Grade.UNKNOWN
    if index >= CAPABLE_INDEX:
        return Grade.CAPABLE
    if index >= MARGINAL_INDEX:
        return Grade.MARGINAL
    return Grade.NOT_CAPABLE


@dataclass(frozen=True, slots=True)
class CapabilityTile:
    """One capability index with its grade."""

    key: str
    label: str
    description: str
    value: float | None
    grade: Grade

    @property
    def grade_label(self) -> str:
        """Text that carries the grade without relying on colour."""
        return GRADE_LABELS[self.grade]


def capability_tiles(capability: Capability | None) -> tuple[CapabilityTile, ...]:
    """The four tiles Cp, Cpk, Pp, Ppk (values ``None`` while not computable)."""
    rows = (
        ("cp", "Cp", "potential, within-subgroup sigma"),
        ("cpk", "Cpk", "actual, within-subgroup sigma"),
        ("pp", "Pp", "potential, overall sigma"),
        ("ppk", "Ppk", "actual, overall sigma"),
    )
    tiles = []
    for key, label, description in rows:
        value = getattr(capability, key) if capability is not None else None
        tiles.append(CapabilityTile(key, label, description, value, grade(value)))
    return tuple(tiles)


@dataclass(frozen=True, slots=True)
class HeatCell:
    """A station's mean main force and its deviation from the turret mean."""

    station: int
    mean_kn: float
    deviation_pct: float
    css_class: str


def heat_step(deviation_pct: float) -> str:
    """CSS class of a deviation: ``heat-0`` neutral, ``heat-m1..3`` below, ``heat-p1..3`` above."""
    magnitude = abs(deviation_pct)
    step = sum(1 for bound in HEATMAP_STEPS_PCT if magnitude >= bound)
    if step == 0:
        return "heat-0"
    return f"heat-{'p' if deviation_pct > 0 else 'm'}{step}"


def heatmap_rows(
    station_means: Mapping[int, float], columns: int = HEATMAP_COLUMNS
) -> tuple[float | None, tuple[tuple[HeatCell, ...], ...]]:
    """Turret mean and the stations in rows of ``columns`` cells (empty without data)."""
    if not station_means:
        return None, ()
    turret_mean = statistics.fmean(station_means.values())
    cells = []
    for station, mean in sorted(station_means.items()):
        deviation = (mean - turret_mean) / turret_mean * 100.0 if turret_mean else 0.0
        cells.append(HeatCell(station, mean, deviation, heat_step(deviation)))
    rows = tuple(tuple(cells[i : i + columns]) for i in range(0, len(cells), columns))
    return turret_mean, rows


_SEVERITY_ORDER: Final = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}


def by_severity(alarms: Iterable[Alarm]) -> list[Alarm]:
    """Most severe first, newest first within a severity."""
    newest_first = sorted(alarms, key=lambda alarm: alarm.raised_at, reverse=True)
    return sorted(newest_first, key=lambda alarm: _SEVERITY_ORDER[alarm.severity])


def to_json(data: Mapping[str, Any]) -> str:
    """JSON for a ``<script type="application/json">`` block (``</`` cannot end it)."""
    return json.dumps(data, separators=(",", ":")).replace("</", "<\\/")


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _product_limits(product: Product | None) -> dict[str, float] | None:
    if product is None:
        return None
    return {
        "target": product.target_weight_mg,
        "lsl": product.weight_lsl_mg,
        "usl": product.weight_usl_mg,
    }


def dashboard_config(
    view: DashboardView, *, max_points: int, threshold_pct: float, display_timezone: str
) -> dict[str, Any]:
    """Configuration of ``live.js``: machine, batch, spec limits and the initial chart data."""
    station_count = view.machine.station_count
    forces = [view.last_revolution_forces.get(s) for s in range(1, station_count + 1)]
    return {
        "machine": view.machine.code,
        "batchId": view.batch.id if view.batch else None,
        "stationCount": station_count,
        "maxPoints": max_points,
        "thresholdPct": threshold_pct,
        "timezone": display_timezone,
        "spec": _product_limits(view.product),
        "weights": [
            {"rev": s.revolution_id, "ts": _iso(s.ts), "mean": round(s.mean, 3)}
            for s in view.mean_weight_series
        ],
        "forces": forces if any(force is not None for force in forces) else [],
        "kpiUrl": "/partials/kpis",
        "alarmsUrl": "/partials/alarms",
    }


def spc_chart_config(
    subgroups: Sequence[SubgroupStats],
    limits: ControlLimits | None,
    product: Product,
    baseline: BaselineStatus,
    *,
    display_timezone: str,
) -> dict[str, Any]:
    """Configuration of the X-bar and S charts on the batch detail page."""
    return {
        "timezone": display_timezone,
        "revolutions": [s.revolution_id for s in subgroups],
        "times": [_iso(s.ts) for s in subgroups],
        "means": [round(s.mean, 3) for s in subgroups],
        "stds": [round(s.std, 4) for s in subgroups],
        "baselineSubgroups": baseline.required,
        "spec": _product_limits(product),
        "limits": (
            {
                "center": limits.center,
                "uclX": limits.ucl_x,
                "lclX": limits.lcl_x,
                "sBar": limits.s_bar,
                "uclS": limits.ucl_s,
                "lclS": limits.lcl_s,
            }
            if limits is not None
            else None
        ),
    }
