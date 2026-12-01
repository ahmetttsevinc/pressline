"""Every page for the roles allowed to open it, refusals for the others, layout and errors."""

from __future__ import annotations

import httpx
import pytest
from tests.integration.api.api_helpers import AppFactory, World
from tests.integration.web.web_helpers import HTMX, browsing, has_testid, text_of, web_login

PAGES_FOR_EVERYONE = ("/", "/batches", "/products")
ROLE_PAGES = {
    "operator": {"/audit": 403, "/admin": 403},
    "qa": {"/audit": 200, "/admin": 403},
    "admin": {"/audit": 200, "/admin": 200},
}


@pytest.mark.parametrize("username", ["operator", "qa", "admin"])
async def test_pages_open_for_the_roles_that_may_see_them(
    client: httpx.AsyncClient, world: World, username: str
) -> None:
    await web_login(client, username)

    for path in PAGES_FOR_EVERYONE:
        response = await client.get(path)
        assert response.status_code == 200, (path, response.text[:500])
        assert response.headers["content-type"].startswith("text/html")
    for path, status in ROLE_PAGES[username].items():
        response = await client.get(path)
        assert response.status_code == status, path
        if status == 403:
            assert has_testid(response.text, "error-page")
            assert text_of(response.text, "error-title") == "Not permitted"


@pytest.mark.parametrize(
    ("username", "visible", "hidden"),
    [
        ("operator", ["nav-dashboard", "nav-batches", "nav-products"], ["nav-audit", "nav-admin"]),
        ("qa", ["nav-audit"], ["nav-admin"]),
        ("admin", ["nav-audit", "nav-admin"], []),
    ],
)
async def test_navigation_shows_only_what_the_role_may_open(
    client: httpx.AsyncClient, world: World, username: str, visible: list[str], hidden: list[str]
) -> None:
    await web_login(client, username)

    html = (await client.get("/products")).text

    assert all(has_testid(html, name) for name in visible)
    assert not any(has_testid(html, name) for name in hidden)


async def test_footer_shows_version_commit_link_and_demo_notice(
    make_app: AppFactory, world: World
) -> None:
    app = make_app(git_repo_url="https://github.com/example/pressline", git_sha="abc1234def5678")
    async with browsing(app) as client:
        html = (await client.get("/login")).text

    assert text_of(html, "footer-version") == "PressLine 1.2.3"
    assert 'href="https://github.com/example/pressline/commit/abc1234def5678"' in html
    assert text_of(html, "footer-commit") == "commit abc1234"
    assert text_of(html, "footer-demo-notice") == (
        "Demo environment. Data resets daily at 03:00 Europe/Berlin."
    )


async def test_footer_without_repository_url_shows_the_sha_without_link(
    client: httpx.AsyncClient,
) -> None:
    html = (await client.get("/login")).text

    assert text_of(html, "footer-commit") == "commit abc1234"
    assert "/commit/" not in html


async def test_unknown_batch_shows_the_error_page(client: httpx.AsyncClient, world: World) -> None:
    await web_login(client, "qa")

    response = await client.get("/batches/999999")

    assert response.status_code == 404
    assert text_of(response.text, "error-title") == "Not found"
    assert "Batch 999999 does not exist." in text_of(response.text, "error-detail")
    assert has_testid(response.text, "current-user")


async def test_htmx_errors_become_a_notice_fragment(
    client: httpx.AsyncClient, world: World
) -> None:
    await web_login(client, "operator")

    response = await client.get("/audit/verify", headers=HTMX)

    assert response.status_code == 403
    assert response.headers["HX-Retarget"] == "#notices"
    assert has_testid(response.text, "problem-notice")
    assert "<html" not in response.text


async def test_htmx_request_without_session_is_sent_to_the_login(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/partials/kpis", headers=HTMX)

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/login"


async def test_pages_use_the_display_time_zone_with_utc_on_hover(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await web_login(client, "operator")
    await client.post(
        "/batches",
        data={
            "csrf_token": token,
            "batch_number": "TZ-1",
            "product_id": str(world.product.id),
            "machine_id": str(world.machine.id),
            "planned_quantity": "1000",
        },
    )

    html = (await client.get("/batches")).text

    # The batch is created at the test clock's T0 = 2026-03-02 08:00 UTC = 09:00 CET.
    assert '<time datetime="2026-03-02T08:00:00Z" title="2026-03-02 08:00:00 UTC">' in html
    assert '2026-03-02 09:00 <span class="tz">CET</span>' in html


async def test_body_sends_the_csrf_token_with_every_htmx_request(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await web_login(client, "operator")

    html = (await client.get("/")).text

    assert f'hx-headers=\'{{"X-CSRF-Token": "{token}"}}\'' in html
    assert '"includeIndicatorStyles":false' in html


async def test_html_routes_stay_out_of_the_openapi_schema(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/api/v1/openapi.json")).json()["paths"]

    assert "/" not in paths
    assert "/batches/{batch_id}" not in paths
    assert "/login" not in paths


async def test_clients_that_do_not_want_html_keep_problem_json(
    client: httpx.AsyncClient, world: World
) -> None:
    anonymous = await client.get("/batches", headers={"Accept": "application/json"})
    await web_login(client, "operator")
    forbidden = await client.get("/audit", headers={"Accept": "*/*"})

    assert anonymous.status_code == 401
    assert anonymous.headers["content-type"] == "application/problem+json"
    assert forbidden.status_code == 403
    assert forbidden.json()["type"] == "urn:pressline:problem:permission-denied"
