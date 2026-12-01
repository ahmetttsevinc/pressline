"""Live dashboard: first render, HTMX fragments and the alarm acknowledgement dialog."""

from __future__ import annotations

import json
import re

import httpx
from tests.integration.api.api_helpers import World
from tests.integration.services.service_helpers import add_revolutions, raise_alarm
from tests.integration.web.web_helpers import HTMX, has_testid, running_batch, text_of, web_login

from pressline.api.state import AppState
from pressline.domain.models import AlarmCode, AlarmState, Severity
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


def live_config(html: str) -> dict[str, object]:
    match = re.search(r'<script type="application/json" id="live-config">(.*?)</script>', html)
    assert match, "the dashboard has no live configuration block"
    config: dict[str, object] = json.loads(match.group(1))
    return config


async def test_dashboard_renders_batch_kpis_charts_and_open_alarms(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await running_batch(app_state.services, world)
    await add_revolutions(uow_factory, world.machine, batch, 8)
    await raise_alarm(
        uow_factory, world.machine, batch, code=AlarmCode.STATION_DEVIATION, station=7
    )
    await web_login(client, "operator")

    html = (await client.get("/")).text
    config = live_config(html)

    assert text_of(html, "current-batch-link") == "B-100"
    assert text_of(html, "kpi-tablets") == "288"
    assert text_of(html, "kpi-open-alarms") == "1"
    assert text_of(html, "kpi-cpk") != ""
    assert has_testid(html, "force-chart")
    assert has_testid(html, "weight-chart")
    assert 'data-alarm-code="STATION_DEVIATION"' in html
    assert 'data-station="7"' in html
    assert has_testid(html, "alarm-ack-button")
    assert config["machine"] == "PRESS01"
    assert config["batchId"] == batch.id
    assert config["spec"] == {"target": 500.0, "lsl": 475.0, "usl": 525.0}
    assert len(config["weights"]) == 8  # type: ignore[arg-type]
    assert len(config["forces"]) == 36  # type: ignore[arg-type]
    assert '<script src="/static/js/live.js' in html


async def test_dashboard_without_running_batch_says_so(
    client: httpx.AsyncClient, world: World
) -> None:
    await web_login(client, "qa")

    html = (await client.get("/")).text

    assert has_testid(html, "current-batch-none")
    assert has_testid(html, "open-alarms-empty")
    assert live_config(html)["batchId"] is None


async def test_demo_panel_and_welcome_banner_only_in_demo_mode(
    client: httpx.AsyncClient, world: World
) -> None:
    await web_login(client, "operator")

    html = (await client.get("/")).text

    assert has_testid(html, "demo-panel")
    assert has_testid(html, "demo-fault-punch-wear")
    assert has_testid(html, "demo-clear-faults")
    assert has_testid(html, "demo-speed-slider")
    assert has_testid(html, "welcome-banner")


async def test_kpi_and_alarm_fragments_are_partial_html(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await running_batch(app_state.services, world)
    await raise_alarm(uow_factory, world.machine, batch, severity=Severity.HIGH)
    await web_login(client, "qa")

    kpis = await client.get("/partials/kpis", headers=HTMX)
    alarms = await client.get("/partials/alarms", headers=HTMX)

    assert kpis.status_code == alarms.status_code == 200
    assert "<html" not in kpis.text
    assert 'id="dashboard-kpis"' in kpis.text
    assert text_of(kpis.text, "kpi-open-alarms") == "1"
    assert 'id="open-alarms"' in alarms.text
    assert text_of(alarms.text, "alarm-code") == "WEIGHT_OUT_OF_SPEC"


async def test_acknowledge_dialog_and_successful_acknowledgement(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    alarm_id = await raise_alarm(uow_factory, world.machine, None)
    token = await web_login(client, "operator")

    dialog = await client.get(f"/alarms/{alarm_id}/acknowledge?next=/", headers=HTMX)
    response = await client.post(
        f"/alarms/{alarm_id}/acknowledge",
        data={"csrf_token": token, "comment": "Punch replaced", "next": "/"},
        headers=HTMX,
    )
    alarms = await client.get("/partials/alarms", headers=HTMX)

    assert has_testid(dialog.text, "ack-dialog")
    assert has_testid(dialog.text, "ack-comment")
    assert "<html" not in dialog.text
    assert response.status_code == 200
    assert response.headers["HX-Trigger"] == "alarms-changed"
    assert 'hx-swap-oob="innerHTML"' in response.text
    assert "Alarm WEIGHT_OUT_OF_SPEC acknowledged." in response.text
    assert has_testid(alarms.text, "open-alarms-empty")
    alarm = await app_state.services.alarms.get(alarm_id)
    assert alarm.state is AlarmState.ACKNOWLEDGED
    assert alarm.ack_comment == "Punch replaced"


async def test_acknowledgement_needs_a_comment_and_keeps_the_dialog(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    alarm_id = await raise_alarm(uow_factory, world.machine, None)
    token = await web_login(client, "qa")

    response = await client.post(
        f"/alarms/{alarm_id}/acknowledge",
        data={"csrf_token": token, "comment": "ok"},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert has_testid(response.text, "ack-dialog")
    assert "at least 3 characters" in text_of(response.text, "ack-error")
    assert 'value="ok"' not in response.text  # textarea content, not an attribute
    assert ">ok</textarea>" in response.text


async def test_acknowledgement_without_htmx_redirects_with_a_notice(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    alarm_id = await raise_alarm(uow_factory, world.machine, None)
    token = await web_login(client, "operator")

    page = await client.get(f"/alarms/{alarm_id}/acknowledge")
    response = await client.post(
        f"/alarms/{alarm_id}/acknowledge",
        data={"csrf_token": token, "comment": "Checked the die", "next": "/batches"},
    )
    after = await client.get("/batches")

    assert has_testid(page.text, "ack-page")
    assert response.status_code == 303
    assert response.headers["location"] == "/batches"
    assert "Alarm WEIGHT_OUT_OF_SPEC acknowledged." in after.text


async def test_acknowledgement_is_refused_without_csrf_token_and_for_admins(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    alarm_id = await raise_alarm(uow_factory, world.machine, None)
    await web_login(client, "operator")
    without_token = await client.post(
        f"/alarms/{alarm_id}/acknowledge", data={"comment": "no token here"}
    )
    admin_token = await web_login(client, "admin")
    by_admin = await client.post(
        f"/alarms/{alarm_id}/acknowledge",
        data={"csrf_token": admin_token, "comment": "admin tries"},
    )
    admin_page = (await client.get("/")).text

    assert without_token.status_code == 403
    assert by_admin.status_code == 403
    assert not has_testid(admin_page, "alarm-ack-button")
