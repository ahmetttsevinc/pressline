"""Admin endpoints: ingest API keys and user accounts."""

from __future__ import annotations

import httpx
from tests.integration.api.api_helpers import World, csrf, login
from tests.integration.services.service_helpers import T0


async def test_admin_creates_lists_and_revokes_api_keys(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "admin")

    created = await client.post(
        "/api/v1/admin/api-keys", json={"name": "line gateway"}, headers=csrf(token)
    )
    key_id = created.json()["api_key"]["id"]
    listed = await client.get("/api/v1/admin/api-keys")
    revoked = await client.delete(f"/api/v1/admin/api-keys/{key_id}", headers=csrf(token))
    again = await client.delete(f"/api/v1/admin/api-keys/{key_id}", headers=csrf(token))

    assert created.status_code == 201
    plaintext = created.json()["key"]
    assert plaintext.startswith("plk_")
    assert plaintext not in listed.text
    assert [key["name"] for key in listed.json()] == ["line gateway"]
    assert revoked.json()["revoked_at"] == T0.isoformat().replace("+00:00", "Z")
    assert again.status_code == 409


async def test_revoked_api_key_no_longer_authenticates_ingest(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "admin")
    created = (
        await client.post("/api/v1/admin/api-keys", json={"name": "gw"}, headers=csrf(token))
    ).json()
    await client.delete(f"/api/v1/admin/api-keys/{created['api_key']['id']}", headers=csrf(token))

    response = await client.post(
        "/api/v1/ingest/revolutions", json=[], headers={"X-API-Key": created["key"]}
    )

    assert response.status_code == 401


async def test_admin_manages_users(client: httpx.AsyncClient, world: World) -> None:
    token = await login(client, "admin")

    created = await client.post(
        "/api/v1/admin/users",
        json={
            "username": "Olga",
            "full_name": "Olga Operator",
            "password": "olga-password-1",
            "role": "operator",
        },
        headers=csrf(token),
    )
    user_id = created.json()["id"]
    deactivated = await client.post(
        f"/api/v1/admin/users/{user_id}/deactivate", headers=csrf(token)
    )
    listed = await client.get("/api/v1/admin/users")
    self_deactivation = await client.post(
        f"/api/v1/admin/users/{world.people.admin.id}/deactivate", headers=csrf(token)
    )

    assert created.status_code == 201
    assert created.json()["username"] == "olga"
    assert "password" not in created.text
    assert deactivated.json()["is_active"] is False
    assert [user["username"] for user in listed.json()] == [
        "admin",
        "olga",
        "operator",
        "qa",
        "qa2",
    ]
    assert self_deactivation.status_code == 409


async def test_user_rules_are_validation_problems(client: httpx.AsyncClient, world: World) -> None:
    token = await login(client, "admin")

    short_password = await client.post(
        "/api/v1/admin/users",
        json={"username": "bob", "full_name": "Bob", "password": "short", "role": "qa"},
        headers=csrf(token),
    )
    unknown_role = await client.post(
        "/api/v1/admin/users",
        json={"username": "bob", "full_name": "Bob", "password": "long-enough", "role": "boss"},
        headers=csrf(token),
    )

    assert short_password.status_code == 422
    assert short_password.json()["type"] == "urn:pressline:problem:validation-error"
    assert unknown_role.status_code == 422
    assert unknown_role.json()["errors"][0]["loc"] == ["body", "role"]


async def test_admin_endpoints_are_for_admins_only(client: httpx.AsyncClient, world: World) -> None:
    token = await login(client, "qa")

    responses = [
        await client.get("/api/v1/admin/api-keys"),
        await client.post("/api/v1/admin/api-keys", json={"name": "x"}, headers=csrf(token)),
        await client.get("/api/v1/admin/users"),
        await client.post(
            f"/api/v1/admin/users/{world.people.operator.id}/deactivate", headers=csrf(token)
        ),
    ]

    assert [response.status_code for response in responses] == [403] * 4
