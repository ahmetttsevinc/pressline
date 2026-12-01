"""The live dashboard and the fragments ``live.js`` refreshes through HTMX.

The first render comes from ``services.dashboard.view``; afterwards the page
is kept current by the WebSocket feed (charts, rpm, last update) and by the
two fragments below (KPI tiles with machine/batch status, open alarm list).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import Response

from pressline.api.deps import AppStateDep, CurrentUser
from pressline.domain.models import Role, User
from pressline.services.dashboard import DashboardView
from pressline.web.presenters import by_severity, dashboard_config, to_json
from pressline.web.rendering import render
from pressline.web.views.demo import PRESETS

router = APIRouter()

LIVE_CHART_POINTS: Final = 120
"""Mean weight points kept by the live line chart (initial render and ``live.js``)."""
FRESH_DATA: Final = timedelta(seconds=30)
"""Newest revolution younger than this: the machine counts as producing."""
ACKNOWLEDGING_ROLES: Final = frozenset({Role.OPERATOR, Role.QA})


def can_acknowledge(user: User) -> bool:
    """Whether the acknowledge action is offered (the route checks the same roles)."""
    return user.role in ACKNOWLEDGING_ROLES


def _producing(view: DashboardView, state: AppStateDep) -> bool:
    if not view.mean_weight_series:
        return False
    return state.clock.now() - view.mean_weight_series[-1].ts < FRESH_DATA


async def _view(state: AppStateDep, *, series_points: int) -> DashboardView:
    machine = state.settings.simulator.machine_code
    return await state.services.dashboard.view(machine, series_points=series_points)


@router.get("/")
async def dashboard(request: Request, user: CurrentUser, state: AppStateDep) -> Response:
    """The live dashboard of the configured machine."""
    view = await _view(state, series_points=LIVE_CHART_POINTS)
    settings = state.settings
    config = dashboard_config(
        view,
        max_points=LIVE_CHART_POINTS,
        threshold_pct=settings.spc.station_threshold_pct,
        display_timezone=settings.web.display_timezone,
    )
    return render(
        request,
        "dashboard.html",
        user=user,
        view=view,
        producing=_producing(view, state),
        alarms=by_severity(view.open_alarms),
        can_ack=can_acknowledge(user),
        live_config=to_json(config),
        last_ts=view.mean_weight_series[-1].ts if view.mean_weight_series else None,
        demo_mode=settings.demo_mode,
        threshold_pct=settings.spc.station_threshold_pct,
        station_window=settings.spc.station_window,
        default_rpm=settings.simulator.rpm,
        demo_presets=PRESETS,
    )


@router.get("/partials/kpis")
async def kpi_fragment(request: Request, user: CurrentUser, state: AppStateDep) -> Response:
    """Machine/batch status and KPI tiles (refreshed by ``live.js``)."""
    view = await _view(state, series_points=1)
    return render(
        request,
        "partials/_dashboard_status.html",
        user=user,
        view=view,
        producing=_producing(view, state),
    )


@router.get("/partials/alarms")
async def alarm_fragment(request: Request, user: CurrentUser, state: AppStateDep) -> Response:
    """The open alarm list of the machine (refreshed on new alarms and after acknowledging)."""
    view = await _view(state, series_points=1)
    return render(
        request,
        "partials/_open_alarms.html",
        user=user,
        view=view,
        alarms=by_severity(view.open_alarms),
        can_ack=can_acknowledge(user),
    )
