"""Batch lifecycle, electronic signatures, SPC view and measurement pages."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import text
from tests.integration.api.api_helpers import World, csrf, login
from tests.integration.services.service_helpers import (
    PASSWORDS,
    add_revolutions,
    audit_entries,
    raise_alarm,
)

from pressline.api.state import AppState
from pressline.audit.service import AuditAction
from pressline.domain.models import Severity
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

SIGN_REASON = "All in-process controls within limits."


async def create_batch(
    client: httpx.AsyncClient, token: str, world: World, number: str = "B-1001"
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/batches",
        json={
            "batch_number": number,
            "product_id": world.product.id,
            "machine_id": world.machine.id,
            "planned_quantity": 50_000,
        },
        headers=csrf(token),
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def completed_batch(client: httpx.AsyncClient, world: World) -> int:
    """Create, start and complete a batch as operator; leaves the client logged out."""
    token = await login(client, "operator")
    batch_id = int((await create_batch(client, token, world))["id"])
    for step in ("start", "complete"):
        response = await client.post(f"/api/v1/batches/{batch_id}/{step}", headers=csrf(token))
        assert response.status_code == 200, response.text
    await client.post("/api/v1/auth/logout", headers=csrf(token))
    return batch_id


def signature(password: str | None = None, meaning: str = "RELEASED") -> dict[str, str]:
    """A signature body for user ``qa`` (with the right password unless one is given)."""
    return {
        "username": "qa",
        "password": password or PASSWORDS["qa"],
        "meaning": meaning,
        "reason": SIGN_REASON,
    }


async def test_operator_plans_starts_and_completes_a_batch(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "operator")

    created = await create_batch(client, token, world)
    started = await client.post(f"/api/v1/batches/{created['id']}/start", headers=csrf(token))
    completed = await client.post(f"/api/v1/batches/{created['id']}/complete", headers=csrf(token))
    listed = await client.get("/api/v1/batches", params={"state": "COMPLETED"})

    assert created["state"] == "PLANNED"
    assert started.json()["state"] == "RUNNING"
    assert started.json()["started_by"] == world.people.operator.id
    assert started.json()["started_at"].endswith("Z")
    assert completed.json()["state"] == "COMPLETED"
    assert [batch["id"] for batch in listed.json()] == [created["id"]]


async def test_batch_detail_includes_people_product_and_machine(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "operator")
    created = await create_batch(client, token, world)

    detail = (await client.get(f"/api/v1/batches/{created['id']}")).json()

    assert detail["batch"]["batch_number"] == "B-1001"
    assert detail["product"]["code"] == "PARA-500"
    assert detail["machine"]["code"] == "PRESS01"
    assert detail["created_by"] == {
        "id": world.people.operator.id,
        "username": "operator",
        "full_name": "Operator Person",
    }
    assert detail["started_by"] is None
    assert detail["signatures"] == []
    assert detail["open_high_alarm_count"] == 0


async def test_batch_roles_are_enforced(client: httpx.AsyncClient, world: World) -> None:
    operator_token = await login(client, "operator")
    batch = await create_batch(client, operator_token, world)
    qa_token = await login(client, "qa")

    create = await client.post(
        "/api/v1/batches",
        json={
            "batch_number": "B-QA",
            "product_id": world.product.id,
            "machine_id": world.machine.id,
            "planned_quantity": 1,
        },
        headers=csrf(qa_token),
    )
    start = await client.post(f"/api/v1/batches/{batch['id']}/start", headers=csrf(qa_token))

    assert create.status_code == 403
    assert start.status_code == 403
    assert start.json()["type"] == "urn:pressline:problem:permission-denied"


async def test_invalid_transitions_and_unknown_batches_are_problems(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "operator")
    batch = await create_batch(client, token, world)

    complete_planned = await client.post(
        f"/api/v1/batches/{batch['id']}/complete", headers=csrf(token)
    )
    missing = await client.get("/api/v1/batches/424242")
    duplicate = await client.post(
        "/api/v1/batches",
        json={
            "batch_number": "B-1001",
            "product_id": world.product.id,
            "machine_id": world.machine.id,
            "planned_quantity": 10,
        },
        headers=csrf(token),
    )

    assert complete_planned.status_code == 409
    assert complete_planned.json()["type"] == "urn:pressline:problem:invalid-transition"
    assert missing.status_code == 404
    assert duplicate.status_code == 409


async def test_batch_write_without_csrf_token_changes_nothing(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "operator")
    batch = await create_batch(client, token, world)

    response = await client.post(f"/api/v1/batches/{batch['id']}/start")

    assert response.status_code == 403
    assert (await client.get(f"/api/v1/batches/{batch['id']}")).json()["batch"][
        "state"
    ] == "PLANNED"


async def test_qa_releases_a_completed_batch_with_signature(
    client: httpx.AsyncClient, world: World
) -> None:
    batch_id = await completed_batch(client, world)
    token = await login(client, "qa")

    response = await client.post(
        f"/api/v1/batches/{batch_id}/signatures", json=signature(), headers=csrf(token)
    )
    detail = (await client.get(f"/api/v1/batches/{batch_id}")).json()

    assert response.status_code == 201
    signed = response.json()
    assert signed["meaning"] == "RELEASED"
    assert signed["signer"]["full_name"] == "Qa Person"
    assert detail["batch"]["state"] == "RELEASED"
    assert [s["id"] for s in detail["signatures"]] == [signed["id"]]
    assert detail["signatures"][0]["signer"]["username"] == "qa"


async def test_signature_with_wrong_password_creates_no_signature(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    batch_id = await completed_batch(client, world)
    token = await login(client, "qa")

    response = await client.post(
        f"/api/v1/batches/{batch_id}/signatures",
        json=signature(password="not-my-password"),
        headers=csrf(token),
    )
    detail = (await client.get(f"/api/v1/batches/{batch_id}")).json()

    assert response.status_code == 401
    assert response.json()["detail"] == "invalid username or password"
    assert detail["signatures"] == []
    assert detail["batch"]["state"] == "COMPLETED"
    assert (await audit_entries(uow_factory))[-1].action == AuditAction.SIGNATURE_FAILED


async def test_signing_with_another_users_credentials_is_rejected(
    client: httpx.AsyncClient, world: World
) -> None:
    batch_id = await completed_batch(client, world)
    token = await login(client, "qa")

    response = await client.post(
        f"/api/v1/batches/{batch_id}/signatures",
        json={**signature(), "username": "qa2", "password": "qa2-pass-1"},
        headers=csrf(token),
    )

    assert response.status_code == 401


async def test_batch_cannot_be_released_with_open_high_alarm_via_api(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    batch_id = await completed_batch(client, world)
    batch = await app_state.services.batches.get(batch_id)
    await raise_alarm(uow_factory, world.machine, batch, severity=Severity.HIGH)
    token = await login(client, "qa")

    release = await client.post(
        f"/api/v1/batches/{batch_id}/signatures", json=signature(), headers=csrf(token)
    )
    reject = await client.post(
        f"/api/v1/batches/{batch_id}/signatures",
        json=signature(meaning="REJECTED"),
        headers=csrf(token),
    )

    assert release.status_code == 409
    assert release.json()["type"] == "urn:pressline:problem:release-blocked"
    assert reject.status_code == 201
    assert reject.json()["meaning"] == "REJECTED"


async def test_four_eyes_rule_blocks_the_starter_from_releasing(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    batch_id = await completed_batch(client, world)
    async with uow_factory() as uow:  # the operator who started the batch moves to QA
        await uow.session.execute(
            text("UPDATE users SET role = 'qa' WHERE id = :id"), {"id": world.people.operator.id}
        )
        await uow.commit()
    token = await login(client, "operator")

    response = await client.post(
        f"/api/v1/batches/{batch_id}/signatures",
        json={**signature(), "username": "operator", "password": "operator-pass-1"},
        headers=csrf(token),
    )

    assert response.status_code == 409
    assert response.json()["type"] == "urn:pressline:problem:four-eyes-violation"


async def test_only_qa_signs_and_only_released_or_rejected(
    client: httpx.AsyncClient, world: World
) -> None:
    batch_id = await completed_batch(client, world)
    operator_token = await login(client, "operator")
    by_operator = await client.post(
        f"/api/v1/batches/{batch_id}/signatures",
        json={**signature(), "username": "operator", "password": "operator-pass-1"},
        headers=csrf(operator_token),
    )
    qa_token = await login(client, "qa")
    reviewed = await client.post(
        f"/api/v1/batches/{batch_id}/signatures",
        json=signature(meaning="REVIEWED"),
        headers=csrf(qa_token),
    )

    assert by_operator.status_code == 403
    assert reviewed.status_code == 422


async def test_signatures_are_rate_limited(client: httpx.AsyncClient, world: World) -> None:
    batch_id = await completed_batch(client, world)
    token = await login(client, "qa")
    url = f"/api/v1/batches/{batch_id}/signatures"
    wrong = signature(password="wrong-wrong")

    statuses = [
        (await client.post(url, json=wrong, headers=csrf(token))).status_code for _ in range(11)
    ]

    assert statuses == [401] * 10 + [429]


async def test_spc_view_has_limits_capability_and_station_means(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    token = await login(client, "operator")
    batch_id = (await create_batch(client, token, world))["id"]
    batch = await app_state.services.batches.get(batch_id)
    await add_revolutions(uow_factory, world.machine, batch, 8)

    spc = (await client.get(f"/api/v1/batches/{batch_id}/spc")).json()

    assert spc["baseline"] == {"required": 5, "available": 5, "complete": True}
    assert spc["limits"]["lcl_x"] < spc["limits"]["center"] < spc["limits"]["ucl_x"]
    assert set(spc["capability"]) == {"cp", "cpk", "pp", "ppk"}
    assert len(spc["subgroups"]) == 8
    assert spc["station_force_means"]["1"] == 20.01
    assert spc["revolution_count"] == 8
    assert spc["tablet_count"] == 8 * 36


async def test_measurements_are_paged_with_an_opaque_cursor(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    token = await login(client, "operator")
    batch_id = (await create_batch(client, token, world))["id"]
    await add_revolutions(
        uow_factory, world.machine, await app_state.services.batches.get(batch_id), 3
    )
    url = f"/api/v1/batches/{batch_id}/measurements"

    rows: list[dict[str, Any]] = []
    cursors: list[str | None] = []
    params: dict[str, Any] = {"limit": 50}
    while True:
        page = (await client.get(url, params=params)).json()
        rows.extend(page["items"])
        cursors.append(page["next_cursor"])
        if page["next_cursor"] is None:
            break
        params = {"limit": 50, "cursor": page["next_cursor"]}

    assert len(rows) == 3 * 36
    assert len(cursors) == 3
    keys = [(row["ts"], row["revolution_id"], row["station"]) for row in rows]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)


async def test_measurements_filter_by_station_and_time_window(
    client: httpx.AsyncClient,
    app_state: AppState,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    token = await login(client, "operator")
    batch_id = (await create_batch(client, token, world))["id"]
    await add_revolutions(
        uow_factory, world.machine, await app_state.services.batches.get(batch_id), 3
    )
    url = f"/api/v1/batches/{batch_id}/measurements"

    station = (await client.get(url, params={"station": 7})).json()
    window = (
        await client.get(url, params={"from": "2026-03-02T08:00:04Z", "to": "2026-03-02T08:00:06Z"})
    ).json()

    assert [row["station"] for row in station["items"]] == [7, 7, 7]
    assert {row["revolution_id"] for row in window["items"]} == {2}
    assert window["next_cursor"] is None


async def test_measurement_query_problems(client: httpx.AsyncClient, world: World) -> None:
    token = await login(client, "operator")
    batch_id = (await create_batch(client, token, world))["id"]
    url = f"/api/v1/batches/{batch_id}/measurements"

    bad_cursor = await client.get(url, params={"cursor": "not-a-cursor"})
    naive = await client.get(url, params={"from": "2026-03-02T08:00:00"})
    reversed_window = await client.get(
        url, params={"from": "2026-03-02T09:00:00Z", "to": "2026-03-02T08:00:00Z"}
    )
    too_many = await client.get(url, params={"limit": 5000})
    unknown_batch = await client.get("/api/v1/batches/999999/measurements")

    for response in (bad_cursor, naive, reversed_window, too_many):
        assert response.status_code == 422, response.text
    assert unknown_batch.status_code == 404
