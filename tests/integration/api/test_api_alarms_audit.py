"""Alarms (list, acknowledge) and the audit trail (browse, verify, tamper detection)."""

from __future__ import annotations

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.api.api_helpers import World, csrf, login
from tests.integration.services.service_helpers import audit_entries, raise_alarm

from pressline.audit.service import AuditAction
from pressline.domain.models import AlarmCode, Severity
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


async def test_alarms_are_listed_and_filtered(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    first = await raise_alarm(uow_factory, world.machine, None, code=AlarmCode.DATA_GAP)
    second = await raise_alarm(uow_factory, world.machine, None, severity=Severity.LOW)
    await login(client, "qa")

    everything = (await client.get("/api/v1/alarms")).json()
    open_on_machine = (
        await client.get("/api/v1/alarms", params={"state": "OPEN", "machine_id": world.machine.id})
    ).json()
    acknowledged = (await client.get("/api/v1/alarms", params={"state": "ACKNOWLEDGED"})).json()

    assert {alarm["id"] for alarm in everything} == {first, second}
    assert len(open_on_machine) == 2
    assert acknowledged == []
    assert (await client.get("/api/v1/alarms", params={"state": "BOGUS"})).status_code == 422


async def test_operator_acknowledges_an_alarm_with_a_comment(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    alarm_id = await raise_alarm(uow_factory, world.machine, None)
    token = await login(client, "operator")

    response = await client.post(
        f"/api/v1/alarms/{alarm_id}/acknowledge",
        json={"comment": "Punch replaced"},
        headers=csrf(token),
    )
    again = await client.post(
        f"/api/v1/alarms/{alarm_id}/acknowledge",
        json={"comment": "Punch replaced"},
        headers=csrf(token),
    )

    assert response.status_code == 200
    assert response.json()["state"] == "ACKNOWLEDGED"
    assert response.json()["acknowledged_by"] == world.people.operator.id
    assert again.status_code == 409
    assert (await audit_entries(uow_factory))[-1].action == AuditAction.ALARM_ACKNOWLEDGED


async def test_acknowledgement_needs_role_and_comment(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    alarm_id = await raise_alarm(uow_factory, world.machine, None)
    url = f"/api/v1/alarms/{alarm_id}/acknowledge"
    admin_token = await login(client, "admin")
    by_admin = await client.post(url, json={"comment": "fine"}, headers=csrf(admin_token))
    qa_token = await login(client, "qa")
    too_short = await client.post(url, json={"comment": "ok"}, headers=csrf(qa_token))
    missing = await client.post(
        "/api/v1/alarms/999999/acknowledge", json={"comment": "fine"}, headers=csrf(qa_token)
    )

    assert by_admin.status_code == 403
    assert too_short.status_code == 422
    assert too_short.json()["type"] == "urn:pressline:problem:validation-error"
    assert missing.status_code == 404


async def test_audit_trail_is_paged_and_filtered(client: httpx.AsyncClient, world: World) -> None:
    for _ in range(3):
        await login(client, "operator")
    await login(client, "qa")

    first = (await client.get("/api/v1/audit", params={"limit": 3})).json()
    second = (
        await client.get("/api/v1/audit", params={"limit": 3, "cursor": first["next_cursor"]})
    ).json()
    operator_only = (
        await client.get(
            "/api/v1/audit",
            params={"entity_type": "user", "entity_id": str(world.people.operator.id)},
        )
    ).json()

    assert [entry["action"] for entry in first["items"]] == ["LOGIN_SUCCESS"] * 3
    ids = [entry["id"] for entry in first["items"] + second["items"]]
    assert ids == sorted(ids, reverse=True)
    assert len(ids) == 4
    assert second["next_cursor"] is None
    assert len(operator_only["items"]) == 3
    assert (await client.get("/api/v1/audit", params={"cursor": "%%%"})).status_code == 422


async def test_audit_trail_is_for_qa_and_admin_only(
    client: httpx.AsyncClient, world: World
) -> None:
    await login(client, "operator")

    assert (await client.get("/api/v1/audit")).status_code == 403
    assert (await client.get("/api/v1/audit/verify")).status_code == 403


async def test_verify_reports_an_intact_chain(client: httpx.AsyncClient, world: World) -> None:
    await login(client, "admin")

    result = (await client.get("/api/v1/audit/verify")).json()

    assert result == {"ok": True, "checked": 1, "first_broken_id": None, "reason": None}


async def test_tampered_audit_row_detected_by_verify_endpoint(
    client: httpx.AsyncClient,
    clean_db: AsyncEngine,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    for username in ("operator", "qa", "admin"):
        await login(client, username)
    victim = (await audit_entries(uow_factory))[1]
    async with clean_db.begin() as connection:  # a malicious DBA bypasses the trigger
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        await connection.execute(
            text("UPDATE audit_log SET actor_label = 'nobody' WHERE id = :id"), {"id": victim.id}
        )

    result = (await client.get("/api/v1/audit/verify")).json()

    assert result["ok"] is False
    assert result["first_broken_id"] == victim.id
    assert result["checked"] == 2
    assert result["reason"]
