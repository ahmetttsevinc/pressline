"""Machines and products."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import httpx
from tests.integration.api.api_helpers import PROBLEM_JSON, World, csrf, login
from tests.integration.services.service_helpers import PARA_500, audit_entries

from pressline.audit.service import AuditAction
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


def product_body(**changes: Any) -> dict[str, Any]:
    return {**asdict(PARA_500), "code": "IBU-400", "name": "Ibuprofen 400 mg", **changes}


async def test_machines_are_listed_and_found_by_code(
    client: httpx.AsyncClient, world: World
) -> None:
    await login(client, "qa")

    listed = await client.get("/api/v1/machines")
    one = await client.get("/api/v1/machines/PRESS01")
    missing = await client.get("/api/v1/machines/NOPE")

    assert [machine["code"] for machine in listed.json()] == ["PRESS01"]
    assert one.json()["station_count"] == 36
    assert one.json()["id"] == world.machine.id
    assert missing.status_code == 404
    assert missing.headers["content-type"] == PROBLEM_JSON
    assert missing.json()["detail"] == "machine NOPE does not exist"


async def test_products_are_readable_by_anyone_logged_in(
    client: httpx.AsyncClient, world: World
) -> None:
    await login(client, "operator")

    listed = await client.get("/api/v1/products")
    one = await client.get(f"/api/v1/products/{world.product.id}")

    assert [product["code"] for product in listed.json()] == ["PARA-500"]
    assert one.json()["weight_usl_mg"] == 525.0
    assert (await client.get("/api/v1/products/999999")).status_code == 404


async def test_admin_creates_and_updates_a_product_with_audited_diff(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    token = await login(client, "admin")

    created = await client.post("/api/v1/products", json=product_body(), headers=csrf(token))
    product_id = created.json()["id"]
    updated = await client.put(
        f"/api/v1/products/{product_id}",
        json=product_body(weight_usl_mg=530.0),
        headers=csrf(token),
    )

    assert created.status_code == 201
    assert created.json()["code"] == "IBU-400"
    assert updated.status_code == 200
    assert updated.json()["weight_usl_mg"] == 530.0
    entry = (await audit_entries(uow_factory))[-1]
    assert entry.action == AuditAction.PRODUCT_UPDATED
    assert entry.payload["changes"] == {"weight_usl_mg": {"before": 525.0, "after": 530.0}}


async def test_only_admin_may_write_products(client: httpx.AsyncClient, world: World) -> None:
    token = await login(client, "operator")

    created = await client.post("/api/v1/products", json=product_body(), headers=csrf(token))
    updated = await client.put(
        f"/api/v1/products/{world.product.id}", json=product_body(), headers=csrf(token)
    )

    for response in (created, updated):
        assert response.status_code == 403
        assert response.json()["type"] == "urn:pressline:problem:permission-denied"


async def test_product_rules_and_conflicts_are_problems(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "admin")

    inconsistent = await client.post(
        "/api/v1/products", json=product_body(weight_lsl_mg=600.0), headers=csrf(token)
    )
    duplicate = await client.post(
        "/api/v1/products", json=product_body(code="PARA-500"), headers=csrf(token)
    )
    unknown_field = await client.post(
        "/api/v1/products", json=product_body(colour="red"), headers=csrf(token)
    )

    assert inconsistent.status_code == 422
    assert inconsistent.json()["type"] == "urn:pressline:problem:validation-error"
    assert duplicate.status_code == 409
    assert duplicate.json()["type"] == "urn:pressline:problem:conflict"
    assert unknown_field.status_code == 422
    assert unknown_field.json()["errors"][0]["loc"] == ["body", "colour"]
