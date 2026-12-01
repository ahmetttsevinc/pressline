"""Batches list, the "New batch" form and the start / complete actions."""

from __future__ import annotations

import httpx
from tests.integration.api.api_helpers import World
from tests.integration.web.web_helpers import HTMX, has_testid, planned_batch, text_of, web_login

from pressline.api.state import AppState
from pressline.domain.models import BatchState


def batch_form(token: str, world: World, **changes: str) -> dict[str, str]:
    return {
        "csrf_token": token,
        "batch_number": "B-2001",
        "product_id": str(world.product.id),
        "machine_id": str(world.machine.id),
        "planned_quantity": "50000",
        **changes,
    }


async def test_operator_plans_a_batch_with_the_form(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "operator")

    response = await client.post("/batches", data=batch_form(token, world))
    page = await client.get(response.headers["location"])

    batch = (await app_state.services.batches.list())[0]
    assert response.status_code == 303
    assert response.headers["location"] == f"/batches/{batch.id}"
    assert batch.batch_number == "B-2001"
    assert text_of(page.text, "batch-title") == "B-2001"
    assert 'data-state="PLANNED"' in page.text
    assert "Batch B-2001 planned." in page.text
    assert has_testid(page.text, "batch-start-button")


async def test_htmx_batch_form_redirects_with_hx_redirect(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "admin")

    response = await client.post("/batches", data=batch_form(token, world), headers=HTMX)

    batch = (await app_state.services.batches.list())[0]
    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == f"/batches/{batch.id}"


async def test_batch_form_shows_errors_inline_and_keeps_the_input(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "operator")
    await planned_batch(app_state.services, world, "B-2001")

    not_a_number = await client.post(
        "/batches", data=batch_form(token, world, planned_quantity="lots"), headers=HTMX
    )
    duplicate = await client.post("/batches", data=batch_form(token, world), headers=HTMX)
    full_page = await client.post("/batches", data=batch_form(token, world, batch_number="x"))

    assert not_a_number.status_code == 200
    assert "<html" not in not_a_number.text
    assert text_of(not_a_number.text, "error-planned-quantity") == (
        "Planned quantity must be a whole number."
    )
    assert 'value="lots"' in not_a_number.text
    assert "already" in text_of(duplicate.text, "new-batch-error").lower()
    assert full_page.status_code == 422
    assert (
        "batch number must be 3 to 40 characters"
        in text_of(full_page.text, "new-batch-error").lower()
    )
    assert has_testid(full_page.text, "batch-table")
    assert len(await app_state.services.batches.list()) == 1


async def test_batch_form_needs_csrf_token_and_planning_role(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "qa")
    by_qa = await client.post("/batches", data=batch_form(token, world))
    qa_page = (await client.get("/batches")).text
    await web_login(client, "operator")
    without_token = await client.post("/batches", data=batch_form("", world))

    assert by_qa.status_code == 403
    assert not has_testid(qa_page, "new-batch-form")
    assert without_token.status_code == 403
    assert await app_state.services.batches.list() == []


async def test_operator_starts_and_completes_a_batch(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await planned_batch(app_state.services, world)
    token = await web_login(client, "operator")

    started = await client.post(f"/batches/{batch.id}/start", data={"csrf_token": token})
    running_page = (await client.get(f"/batches/{batch.id}")).text
    completed = await client.post(f"/batches/{batch.id}/complete", data={"csrf_token": token})
    completed_page = (await client.get(f"/batches/{batch.id}")).text

    assert started.status_code == completed.status_code == 303
    assert "Batch B-100 is now RUNNING." in running_page
    assert has_testid(running_page, "batch-complete-button")
    assert "Batch B-100 is now COMPLETED." in completed_page
    assert 'data-state="COMPLETED"' in completed_page
    assert (await app_state.services.batches.get(batch.id)).state is BatchState.COMPLETED


async def test_invalid_transition_is_reported_on_the_page(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await planned_batch(app_state.services, world)
    token = await web_login(client, "operator")

    response = await client.post(f"/batches/{batch.id}/complete", data={"csrf_token": token})
    page = (await client.get(f"/batches/{batch.id}")).text

    assert response.status_code == 303
    assert "Could not complete the batch" in page
    assert 'data-level="error"' in page


async def test_only_operators_start_batches(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    batch = await planned_batch(app_state.services, world)
    token = await web_login(client, "qa")

    response = await client.post(f"/batches/{batch.id}/start", data={"csrf_token": token})
    page = (await client.get(f"/batches/{batch.id}")).text

    assert response.status_code == 403
    assert not has_testid(page, "batch-start-button")


async def test_batch_list_filters_by_state(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    await planned_batch(app_state.services, world, "B-PLANNED")
    running = await planned_batch(app_state.services, world, "B-RUNNING")
    await app_state.services.batches.start(world.people.operator, running.id)
    await web_login(client, "qa")

    everything = (await client.get("/batches")).text
    only_running = (await client.get("/batches", params={"state": "RUNNING"})).text
    bogus = await client.get("/batches", params={"state": "BOGUS"})

    assert 'data-batch-number="B-PLANNED"' in everything
    assert 'data-batch-number="B-RUNNING"' in everything
    assert 'data-batch-number="B-PLANNED"' not in only_running
    assert 'data-batch-number="B-RUNNING"' in only_running
    assert bogus.status_code == 200
