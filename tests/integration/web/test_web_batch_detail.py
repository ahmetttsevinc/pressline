"""Batch detail page: SPC charts or baseline, capability tiles, heatmap, signatures, CSV import."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.api.api_helpers import World
from tests.integration.services.service_helpers import (
    PASSWORDS,
    actions,
    add_revolutions,
    raise_alarm,
)
from tests.integration.web.web_helpers import (
    HTMX,
    completed_batch,
    has_testid,
    running_batch,
    text_of,
    web_login,
)

import pressline.web
from pressline.api.state import AppState
from pressline.audit.service import AuditAction
from pressline.domain.models import BatchState
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

SAMPLES = Path(pressline.web.__file__).parent / "static" / "samples"
REASON = "All in-process controls within limits."


def sign_form(
    token: str, password: str = PASSWORDS["qa"], meaning: str = "RELEASED"
) -> dict[str, str]:
    return {
        "csrf_token": token,
        "username": "qa",
        "password": password,
        "meaning": meaning,
        "reason": REASON,
    }


async def test_young_batch_shows_the_baseline_progress(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await running_batch(app_state.services, world)
    await add_revolutions(uow_factory, world.machine, batch, 3)
    await web_login(client, "qa")

    html = (await client.get(f"/batches/{batch.id}")).text

    assert text_of(html, "baseline-progress") == "3 of 5"
    assert not has_testid(html, "xbar-chart")
    assert 'data-grade="unknown"' in html
    assert text_of(html, "cap-grade-cpk") == "Not available yet"


async def test_batch_with_baseline_shows_charts_capability_and_heatmap(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await running_batch(app_state.services, world)
    await add_revolutions(uow_factory, world.machine, batch, 12)
    await web_login(client, "operator")

    html = (await client.get(f"/batches/{batch.id}")).text

    assert has_testid(html, "xbar-chart")
    assert has_testid(html, "s-chart")
    assert '<script type="application/json" id="spc-config">' in html
    for key in ("cp", "cpk", "pp", "ppk"):
        assert has_testid(html, f"cap-tile-{key}")
        assert text_of(html, f"cap-value-{key}") != "n/a"
    assert html.count('data-testid="heatmap-cell"') == 36
    assert 'data-station="36"' in html
    assert text_of(html, "batch-revolutions") == "12"


async def test_capability_grades_follow_the_thresholds(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await running_batch(app_state.services, world)
    # Spread of +-24 mg around 500 mg against limits 475..525: Pp clearly below 1.0.
    await add_revolutions(
        uow_factory,
        world.machine,
        batch,
        12,
        weight=lambda index, station: 500.0 + ((station * 7 + index * 5) % 49 - 24),
    )
    await web_login(client, "qa")

    html = (await client.get(f"/batches/{batch.id}")).text

    assert 'data-testid="cap-tile-pp" data-grade="not-capable"' in html
    assert text_of(html, "cap-grade-pp") == "Not capable (< 1.00)"


async def test_operator_sees_no_sign_form_and_cannot_post_one(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await completed_batch(app_state.services, world)
    token = await web_login(client, "operator")

    page = (await client.get(f"/batches/{batch.id}")).text
    response = await client.post(f"/batches/{batch.id}/sign", data=sign_form(token))

    assert not has_testid(page, "sign-form")
    assert has_testid(page, "sign-unavailable")
    assert response.status_code == 403
    assert (await app_state.services.batches.get(batch.id)).state is BatchState.COMPLETED


async def test_wrong_password_shows_an_error_and_signs_nothing(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await completed_batch(app_state.services, world)
    token = await web_login(client, "qa")

    response = await client.post(
        f"/batches/{batch.id}/sign", data=sign_form(token, password="not-my-password"), headers=HTMX
    )

    assert response.status_code == 200
    assert "<html" not in response.text
    assert "Nothing was signed" in text_of(response.text, "sign-error")
    assert REASON in response.text
    assert "not-my-password" not in response.text
    assert (await app_state.services.batch_views.detail(batch.id)).signatures == ()
    assert AuditAction.SIGNATURE_FAILED in await actions(uow_factory)


async def test_qa_releases_with_signature_shown_in_berlin_time(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await completed_batch(app_state.services, world)
    token = await web_login(client, "qa")

    response = await client.post(f"/batches/{batch.id}/sign", data=sign_form(token), headers=HTMX)
    page = (await client.get(f"/batches/{batch.id}")).text

    assert response.headers["HX-Redirect"] == f"/batches/{batch.id}"
    assert 'data-state="RELEASED"' in page
    assert text_of(page, "signature-signer") == "Qa Person"
    assert text_of(page, "signature-meaning") == "RELEASED"
    assert text_of(page, "signature-reason") == REASON
    assert '<time datetime="2026-03-02T08:00:00Z" title="2026-03-02 08:00:00 UTC">' in page
    assert "UTC 2026-03-02 08:00:00" in page
    assert "Batch RELEASED with your electronic signature." in page
    assert has_testid(page, "sign-decided")


async def test_open_high_alarm_blocks_release_inline(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await completed_batch(app_state.services, world)
    await raise_alarm(uow_factory, world.machine, batch)
    token = await web_login(client, "qa")

    page = (await client.get(f"/batches/{batch.id}")).text
    response = await client.post(f"/batches/{batch.id}/sign", data=sign_form(token), headers=HTMX)
    plain = await client.post(f"/batches/{batch.id}/sign", data=sign_form(token))

    assert has_testid(page, "open-high-warning")
    assert "open HIGH alarm" in text_of(response.text, "sign-error")
    assert plain.status_code == 409
    assert has_testid(plain.text, "batch-title")
    assert (await app_state.services.batches.get(batch.id)).state is BatchState.COMPLETED


async def test_four_eyes_rule_is_shown_inline(
    client: httpx.AsyncClient, app_state: AppState, clean_db: AsyncEngine, world: World
) -> None:
    batch = await completed_batch(app_state.services, world)
    # QA cannot start batches, so pretend the signer started this one (four-eyes case).
    async with clean_db.begin() as connection:
        await connection.execute(
            text("UPDATE batches SET started_by = :qa WHERE id = :id"),
            {"qa": world.people.qa.id, "id": batch.id},
        )
    token = await web_login(client, "qa")

    response = await client.post(f"/batches/{batch.id}/sign", data=sign_form(token), headers=HTMX)

    assert "second person has to release it" in text_of(response.text, "sign-error")


async def test_csv_import_reports_the_rejected_line(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await running_batch(app_state.services, world)
    token = await web_login(client, "operator")
    content = (SAMPLES / "revolutions_with_error.csv").read_bytes()

    response = await client.post(
        f"/batches/{batch.id}/import",
        data={"csrf_token": token},
        files={"file": ("revolutions_with_error.csv", content, "text/csv")},
        headers=HTMX,
    )

    assert response.status_code == 200
    assert has_testid(response.text, "csv-report")
    assert int(text_of(response.text, "csv-rows-rejected")) > 0
    assert int(text_of(response.text, "csv-rows-ok")) > 0
    line = text_of(response.text, "csv-error-line")
    assert line.isdigit()
    assert f'data-line="{line}"' in response.text
    assert text_of(response.text, "csv-error-reason")
    assert int(text_of(response.text, "csv-revolutions-accepted")) > 0


async def test_csv_import_errors_and_roles(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await running_batch(app_state.services, world)
    token = await web_login(client, "operator")
    garbage = await client.post(
        f"/batches/{batch.id}/import",
        data={"csrf_token": token},
        files={"file": ("x.csv", b"not,a,revolution\n1,2,3\n", "text/csv")},
        headers=HTMX,
    )
    missing = await client.post(
        f"/batches/{batch.id}/import", data={"csrf_token": token}, headers=HTMX
    )
    qa_token = await web_login(client, "qa")
    by_qa = await client.post(
        f"/batches/{batch.id}/import",
        data={"csrf_token": qa_token},
        files={"file": ("x.csv", b"a\n", "text/csv")},
    )

    assert "was not imported" in text_of(garbage.text, "csv-error")
    assert text_of(missing.text, "csv-error") == "Choose a CSV file first."
    assert by_qa.status_code == 403


async def test_batch_alarm_history_shows_who_acknowledged(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch = await running_batch(app_state.services, world)
    alarm_id = await raise_alarm(uow_factory, world.machine, batch)
    await app_state.services.alarms.acknowledge(world.people.operator, alarm_id, "Die cleaned")
    await web_login(client, "qa")

    fragment = (await client.get(f"/batches/{batch.id}/partials/alarms", headers=HTMX)).text

    assert re.search(r'data-testid="alarm-ack-info">.*?Operator Person', fragment, re.DOTALL)
    assert text_of(fragment, "alarm-ack-comment") == "Die cleaned"
