"""Login and logout through the HTML forms, the demo account box and the login redirect."""

from __future__ import annotations

import httpx
from fastapi import FastAPI
from tests.integration.api.api_helpers import AppFactory, World
from tests.integration.services.service_helpers import PASSWORDS, actions
from tests.integration.web.web_helpers import browsing, csrf_from, has_testid, text_of, web_login

from pressline.audit.service import AuditAction
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


async def test_pages_redirect_anonymous_visitors_to_the_login(client: httpx.AsyncClient) -> None:
    for path in ("/", "/batches", "/products", "/audit", "/admin", "/batches/1"):
        response = await client.get(path)

        assert response.status_code == 303, path
        assert response.headers["location"].startswith("/login?next=")


async def test_login_page_in_demo_mode_lists_operator_and_qa_but_never_admin(
    client: httpx.AsyncClient, world: World
) -> None:
    html = (await client.get("/login")).text

    assert has_testid(html, "login-form")
    assert has_testid(html, "demo-accounts")
    assert has_testid(html, "demo-login-operator")
    assert has_testid(html, "demo-login-qa")
    assert "operator123!" in html
    assert "qa123456!" in html
    assert "admin" not in text_of(html, "demo-accounts").lower()
    assert "admin123" not in html
    assert 'value="admin"' not in html


async def test_login_page_without_demo_mode_has_no_demo_box(
    make_app: AppFactory, world: World
) -> None:
    async with browsing(make_app(demo_mode=False)) as client:
        html = (await client.get("/login")).text

    assert has_testid(html, "login-form")
    assert not has_testid(html, "demo-accounts")
    assert "operator123!" not in html
    assert not has_testid(html, "footer-demo-notice")


async def test_login_redirects_to_the_requested_page_and_greets(
    client: httpx.AsyncClient, world: World
) -> None:
    form = (await client.get("/login", params={"next": "/batches"})).text
    assert 'name="next" value="/batches"' in form

    response = await client.post(
        "/login",
        data={"username": "operator", "password": PASSWORDS["operator"], "next": "/batches"},
    )
    page = await client.get("/batches")

    assert response.status_code == 303
    assert response.headers["location"] == "/batches"
    assert "Logged in as Operator Person (operator)" in page.text
    assert text_of(page.text, "current-user") == "Operator Person"
    assert text_of(page.text, "current-role") == "operator"


async def test_login_never_redirects_to_another_site(
    client: httpx.AsyncClient, world: World
) -> None:
    response = await client.post(
        "/login",
        data={"username": "qa", "password": PASSWORDS["qa"], "next": "//evil.example/x"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"


async def test_wrong_credentials_show_a_message_and_start_no_session(
    client: httpx.AsyncClient, world: World, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    response = await client.post("/login", data={"username": "qa", "password": "wrong-password"})

    assert response.status_code == 401
    assert text_of(response.text, "login-error") == "Invalid username or password."
    assert 'value="qa"' in response.text
    assert (await client.get("/")).status_code == 303
    assert AuditAction.LOGIN_FAILURE in await actions(uow_factory)


async def test_too_many_login_attempts_show_a_friendly_message(
    client: httpx.AsyncClient, world: World
) -> None:
    for _ in range(10):
        await client.post("/login", data={"username": "qa", "password": "wrong-password"})

    response = await client.post("/login", data={"username": "qa", "password": PASSWORDS["qa"]})

    assert response.status_code == 429
    assert "Please wait" in text_of(response.text, "login-error")
    assert (await client.get("/")).status_code == 303


async def test_logged_in_visitor_skips_the_login_form(
    client: httpx.AsyncClient, world: World
) -> None:
    await web_login(client, "qa")

    response = await client.get("/login", params={"next": "/audit"})

    assert response.status_code == 303
    assert response.headers["location"] == "/audit"


async def test_logout_needs_the_csrf_token_and_ends_the_session(
    client: httpx.AsyncClient, world: World, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    token = await web_login(client, "operator")

    refused = await client.post("/logout")
    still_in = await client.get("/")
    response = await client.post("/logout", data={"csrf_token": token})
    after = await client.get("/")

    assert refused.status_code == 403
    assert has_testid(refused.text, "error-page")
    assert still_in.status_code == 200
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert after.status_code == 303
    assert AuditAction.LOGOUT in await actions(uow_factory)


async def test_login_form_carries_a_csrf_token(client: httpx.AsyncClient, app: FastAPI) -> None:
    html = (await client.get("/login")).text

    assert csrf_from(html)
