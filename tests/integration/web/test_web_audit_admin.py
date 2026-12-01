"""Audit trail page and chain verification, products and admin forms."""

from __future__ import annotations

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.api.api_helpers import World
from tests.integration.services.service_helpers import PASSWORDS, audit_entries
from tests.integration.web.web_helpers import HTMX, has_testid, text_of, web_login

from pressline.api.state import AppState
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

PRODUCT = {
    "code": "MET-850",
    "name": "Metformin 850 mg",
    "target_weight_mg": "900",
    "weight_lsl_mg": "870",
    "weight_usl_mg": "930",
    "main_force_min_kn": "12",
    "main_force_max_kn": "32",
    "ejection_force_max_n": "650",
}


async def test_audit_trail_lists_filters_and_pages(
    client: httpx.AsyncClient, world: World, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    for _ in range(3):
        await web_login(client, "operator")
    await web_login(client, "qa")
    newest = (await audit_entries(uow_factory))[-1]

    page = (await client.get("/audit")).text
    operator_id = str(world.people.operator.id)
    filtered = (
        await client.get("/audit", params={"entity_type": "user", "entity_id": operator_id})
    ).text
    older = (await client.get("/audit", params={"before": newest.id})).text

    assert page.count('data-testid="audit-row"') == 4
    assert f'data-entry-id="{newest.id}"' in page
    assert text_of(page, "audit-hash") == newest.hash[:12]
    assert has_testid(page, "audit-payload")
    assert filtered.count('data-testid="audit-row"') == 3
    assert f'data-entity-id="{world.people.qa.id}"' not in filtered
    assert f'data-entry-id="{newest.id}"' not in older
    assert older.count('data-testid="audit-row"') == 3


async def test_audit_pagination_offers_older_entries(
    client: httpx.AsyncClient,
    app_state: AppState,
    world: World,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    for _ in range(50):  # through the service: the login form is rate limited
        await app_state.services.auth.login("operator", PASSWORDS["operator"], "127.0.0.1")
    await web_login(client, "admin")
    entries = await audit_entries(uow_factory)

    page = (await client.get("/audit")).text

    assert page.count('data-testid="audit-row"') == 50
    assert f'href="/audit?before={entries[-50].id}"' in page


async def test_verify_banner_reports_an_intact_chain(
    client: httpx.AsyncClient, world: World
) -> None:
    await web_login(client, "operator")
    await web_login(client, "qa")

    fragment = await client.get("/audit/verify", headers=HTMX)
    page = await client.get("/audit/verify")

    assert 'data-ok="true"' in fragment.text
    assert text_of(fragment.text, "verify-banner-text") == "Chain intact: 2 entries verified"
    assert "<html" not in fragment.text
    assert text_of(page.text, "verify-banner-text") == "Chain intact: 2 entries verified"
    assert has_testid(page.text, "audit-table")


async def test_verify_banner_reports_a_tampered_entry(
    client: httpx.AsyncClient,
    clean_db: AsyncEngine,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    world: World,
) -> None:
    for username in ("operator", "admin", "qa"):
        await web_login(client, username)
    victim = (await audit_entries(uow_factory))[1]
    async with clean_db.begin() as connection:  # a malicious DBA bypasses the trigger
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        await connection.execute(
            text("UPDATE audit_log SET actor_label = 'nobody' WHERE id = :id"), {"id": victim.id}
        )

    fragment = (await client.get("/audit/verify", headers=HTMX)).text

    assert 'data-ok="false"' in fragment
    assert text_of(fragment, "verify-banner-text") == f"Chain broken at entry #{victim.id}"
    assert text_of(fragment, "verify-banner-reason")


async def test_admin_creates_and_edits_a_product(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "admin")

    created = await client.post("/products", data={"csrf_token": token, **PRODUCT})
    product = next(p for p in await app_state.services.products.list() if p.code == "MET-850")
    edit_form = (await client.get(f"/products/{product.id}/edit")).text
    saved = await client.post(
        f"/products/{product.id}",
        data={"csrf_token": token, **PRODUCT, "name": "Metformin 850 mg film-coated"},
    )
    listing = (await client.get("/products")).text

    assert created.status_code == saved.status_code == 303
    assert 'value="Metformin 850 mg"' in edit_form
    assert "Metformin 850 mg film-coated" in listing
    assert "Product MET-850 saved." in listing


async def test_product_form_shows_validation_errors(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "admin")

    not_a_number = await client.post(
        "/products", data={"csrf_token": token, **PRODUCT, "weight_usl_mg": "abc"}
    )
    inverted = await client.post(
        "/products", data={"csrf_token": token, **PRODUCT, "weight_lsl_mg": "950"}
    )

    assert not_a_number.status_code == 422
    assert text_of(not_a_number.text, "error-weight-usl-mg") == "Weight USL must be a number."
    assert 'value="abc"' in not_a_number.text
    assert inverted.status_code == 422
    assert text_of(inverted.text, "product-form-error")
    assert [p.code for p in await app_state.services.products.list()] == ["PARA-500"]


async def test_only_admins_edit_products(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "operator")

    page = (await client.get("/products")).text
    create = await client.post("/products", data={"csrf_token": token, **PRODUCT})
    edit = await client.get(f"/products/{world.product.id}/edit")

    assert has_testid(page, "product-table")
    assert not has_testid(page, "new-product-form")
    assert not has_testid(page, "product-edit-link")
    assert create.status_code == edit.status_code == 403


async def test_admin_creates_and_deactivates_a_user(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "admin")

    created = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "username": "op2",
            "full_name": "Second Operator",
            "password": "long-enough-1",
            "role": "operator",
        },
    )
    user = next(
        u for u in await app_state.services.users.list(world.people.admin) if u.username == "op2"
    )
    deactivated = await client.post(
        f"/admin/users/{user.id}/deactivate", data={"csrf_token": token}
    )
    page = (await client.get("/admin")).text

    assert created.status_code == deactivated.status_code == 303
    assert 'data-username="op2"' in page
    assert "User op2 deactivated." in page
    users = await app_state.services.users.list(world.people.admin)
    assert not next(u for u in users if u.username == "op2").is_active


async def test_user_form_errors_never_echo_the_password(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await web_login(client, "admin")

    response = await client.post(
        "/admin/users",
        data={
            "csrf_token": token,
            "username": "op3",
            "full_name": "Short Password",
            "password": "short",
            "role": "operator",
        },
    )

    assert response.status_code == 422
    assert "at least 8 characters" in text_of(response.text, "user-form-error")
    assert 'value="short"' not in response.text
    assert 'value="op3"' in response.text


async def test_api_key_plaintext_is_shown_once_and_key_can_be_revoked(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    token = await web_login(client, "admin")

    created = await client.post(
        "/admin/api-keys", data={"csrf_token": token, "name": "line-2"}, headers=HTMX
    )
    plaintext = text_of(created.text, "api-key-plaintext")
    later = (await client.get("/admin")).text
    key = (await app_state.services.api_keys.list(world.people.admin))[0]
    authenticated = await app_state.services.api_keys.authenticate(plaintext)
    revoked = await client.post(f"/admin/api-keys/{key.id}/revoke", data={"csrf_token": token})
    after = (await client.get("/admin")).text

    assert plaintext.startswith("plk_")
    assert authenticated.id == key.id
    assert plaintext not in later
    assert revoked.status_code == 303
    assert "API key line-2 revoked." in after
    assert text_of(after, "api-key-status") == "REVOKED"


async def test_admin_area_is_refused_to_qa(client: httpx.AsyncClient, world: World) -> None:
    token = await web_login(client, "qa")

    response = await client.post("/admin/api-keys", data={"csrf_token": token, "name": "x"})

    assert response.status_code == 403
