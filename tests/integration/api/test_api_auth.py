"""Login, logout, sessions, CSRF and the login rate limit."""

from __future__ import annotations

import httpx
from tests.integration.api.api_helpers import (
    PROBLEM_JSON,
    SIMULATOR_URL,
    AppFactory,
    ManualMonotonic,
    World,
    csrf,
    login,
    serving,
)
from tests.integration.services.service_helpers import audit_entries

from pressline.api.security import SESSION_COOKIE
from pressline.api.state import AppState
from pressline.audit.service import AuditAction
from pressline.config import RateLimitSettings, WebSettings
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


def session_cookie_header(response: httpx.Response) -> str:
    return next(
        value
        for value in response.headers.get_list("set-cookie")
        if value.startswith(f"{SESSION_COOKIE}=")
    )


async def test_login_returns_user_and_csrf_token_and_sets_session_cookie(
    client: httpx.AsyncClient, world: World
) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"username": "operator", "password": "operator-pass-1"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["user"] == {
        "id": world.people.operator.id,
        "username": "operator",
        "full_name": "Operator Person",
        "role": "operator",
        "is_active": True,
        "created_at": body["user"]["created_at"],
    }
    assert len(body["csrf_token"]) >= 32
    cookie = session_cookie_header(response).lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" not in cookie
    assert "max-age=28800" in cookie


async def test_session_cookie_is_secure_when_configured(make_app: AppFactory) -> None:
    app = make_app(web=WebSettings(simulator_control_url=SIMULATOR_URL, session_cookie_secure=True))
    async with serving(app) as client:
        response = await client.post(
            "/api/v1/auth/login", json={"username": "qa", "password": "qa-pass-1"}
        )

    assert response.status_code == 200
    assert "; secure" in session_cookie_header(response).lower()
    assert response.headers["strict-transport-security"] == "max-age=31536000"


async def test_failed_login_is_a_problem_and_audited(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": "operator", "password": "wrong-password"},
        headers={"CF-Connecting-IP": "203.0.113.7"},
    )

    assert response.status_code == 401
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json() == {
        "type": "urn:pressline:problem:authentication-required",
        "title": "Unauthorized",
        "status": 401,
        "detail": "invalid username or password",
        "instance": "/api/v1/auth/login",
    }
    assert SESSION_COOKIE not in response.cookies
    entry = (await audit_entries(uow_factory))[-1]
    assert entry.action == AuditAction.LOGIN_FAILURE
    assert entry.payload["client_ip"] == "203.0.113.7"


async def test_login_validation_error_does_not_echo_the_password(
    client: httpx.AsyncClient, world: World
) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"username": "", "password": "secret-value-123"}
    )

    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["type"] == "urn:pressline:problem:request-validation"
    assert body["errors"][0]["loc"] == ["body", "username"]
    assert "secret-value-123" not in response.text


async def test_read_endpoints_need_a_session(client: httpx.AsyncClient, world: World) -> None:
    for path in ("/api/v1/machines", "/api/v1/batches", "/api/v1/products", "/api/v1/alarms"):
        response = await client.get(path)

        assert response.status_code == 401, path
        assert response.json()["type"] == "urn:pressline:problem:authentication-required"


async def test_logout_ends_the_session_and_is_audited(
    client: httpx.AsyncClient, uow_factory: SqlAlchemyUnitOfWorkFactory, world: World
) -> None:
    token = await login(client, "operator")

    response = await client.post("/api/v1/auth/logout", headers=csrf(token))

    assert response.status_code == 204
    assert "expires=thu, 01 jan 1970" in session_cookie_header(response).lower()
    assert (await client.get("/api/v1/machines")).status_code == 401
    assert (await audit_entries(uow_factory))[-1].action == AuditAction.LOGOUT


async def test_writes_without_csrf_token_are_rejected(
    client: httpx.AsyncClient, world: World
) -> None:
    await login(client, "operator")

    missing = await client.post("/api/v1/auth/logout")
    wrong = await client.post("/api/v1/auth/logout", headers=csrf("not-the-token"))

    for response in (missing, wrong):
        assert response.status_code == 403
        assert response.json()["type"] == "urn:pressline:problem:csrf-failed"
    assert (await client.get("/api/v1/machines")).status_code == 200


async def test_csrf_token_is_accepted_as_form_field(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await login(client, "operator")

    response = await client.post("/api/v1/auth/logout", data={"csrf_token": token})

    assert response.status_code == 204


async def test_login_rotates_the_session_and_its_csrf_token(
    client: httpx.AsyncClient, world: World
) -> None:
    first = await login(client, "operator")
    second = await login(client, "qa")

    assert first != second
    assert (await client.post("/api/v1/auth/logout", headers=csrf(first))).status_code == 403
    assert (await client.post("/api/v1/auth/logout", headers=csrf(second))).status_code == 204


async def test_deactivated_user_loses_access_immediately(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    await login(client, "operator")
    assert (await client.get("/api/v1/machines")).status_code == 200

    await app_state.services.users.deactivate(world.people.admin, world.people.operator.id)

    response = await client.get("/api/v1/machines")
    assert response.status_code == 401


async def test_login_is_rate_limited_per_client_ip(
    client: httpx.AsyncClient, rate_clock: ManualMonotonic, world: World
) -> None:
    attacker = {"CF-Connecting-IP": "203.0.113.5"}
    bad = {"username": "qa", "password": "guess-guess"}
    statuses = [
        (await client.post("/api/v1/auth/login", json=bad, headers=attacker)).status_code
        for _ in range(10)
    ]

    limited = await client.post("/api/v1/auth/login", json=bad, headers=attacker)
    other_client = await client.post(
        "/api/v1/auth/login", json=bad, headers={"CF-Connecting-IP": "203.0.113.6"}
    )

    assert statuses == [401] * 10
    assert limited.status_code == 429
    assert limited.headers["content-type"] == PROBLEM_JSON
    assert limited.headers["retry-after"] == "6"
    assert limited.json()["type"] == "urn:pressline:problem:rate-limited"
    assert other_client.status_code == 401
    rate_clock.advance(6)
    assert (await client.post("/api/v1/auth/login", json=bad, headers=attacker)).status_code == 401


async def test_rate_limits_can_be_disabled(make_app: AppFactory, world: World) -> None:
    app = make_app(
        web=WebSettings(
            simulator_control_url=SIMULATOR_URL, rate_limits=RateLimitSettings(enabled=False)
        )
    )
    bad = {"username": "qa", "password": "guess-guess"}
    async with serving(app) as client:
        statuses = {
            (await client.post("/api/v1/auth/login", json=bad)).status_code for _ in range(15)
        }

    assert statuses == {401}
