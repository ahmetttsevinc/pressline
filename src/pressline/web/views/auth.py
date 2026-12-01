"""Login and logout pages."""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import Response

from pressline.api.deps import CurrentUser, OptionalUser, ServicesDep, SettingsDep
from pressline.api.ratelimit import RateLimit
from pressline.api.security import client_ip, end_session, start_session
from pressline.domain.errors import AuthenticationError
from pressline.web.limits import RateLimitNotice, soft_rate_limit
from pressline.web.rendering import FlashLevel, flash, render, safe_next, see_other

router = APIRouter()

MAX_CREDENTIAL_LENGTH: Final = 256
INVALID_LOGIN: Final = "Invalid username or password."


def _login_page(
    request: Request,
    *,
    next_url: str,
    demo_mode: bool,
    error: str | None = None,
    username: str = "",
    status_code: int = HTTPStatus.OK,
) -> Response:
    return render(
        request,
        "login.html",
        user=None,
        status_code=status_code,
        next_url=next_url,
        demo_mode=demo_mode,
        error=error,
        username=username,
    )


@router.get("/login")
async def login_form(
    *,
    request: Request,
    user: OptionalUser,
    settings: SettingsDep,
    next_url: Annotated[str | None, Query(alias="next", max_length=500)] = None,
) -> Response:
    """The login form; logged-in visitors go straight on."""
    if user is not None:
        return see_other(safe_next(next_url))
    return _login_page(request, next_url=safe_next(next_url), demo_mode=settings.demo_mode)


@router.post("/login")
async def login(
    *,
    request: Request,
    services: ServicesDep,
    settings: SettingsDep,
    limited: Annotated[RateLimitNotice, Depends(soft_rate_limit(RateLimit.LOGIN))],
    username: Annotated[str, Form(max_length=MAX_CREDENTIAL_LENGTH)] = "",
    password: Annotated[str, Form(max_length=MAX_CREDENTIAL_LENGTH)] = "",
    next_url: Annotated[str, Form(alias="next", max_length=500)] = "/",
) -> Response:
    """Check the credentials (audited by the service) and start a fresh session."""
    target = safe_next(next_url)
    if limited is not None:
        return _login_page(
            request,
            next_url=target,
            demo_mode=settings.demo_mode,
            error=limited,
            username=username,
            status_code=HTTPStatus.TOO_MANY_REQUESTS,
        )
    try:
        user = await services.auth.login(username.strip(), password, client_ip(request))
    except AuthenticationError:
        return _login_page(
            request,
            next_url=target,
            demo_mode=settings.demo_mode,
            error=INVALID_LOGIN,
            username=username,
            status_code=HTTPStatus.UNAUTHORIZED,
        )
    start_session(request, user)
    flash(request, f"Logged in as {user.full_name} ({user.role.value}).", FlashLevel.INFO)
    return see_other(target)


@router.post("/logout")
async def logout(request: Request, user: CurrentUser, services: ServicesDep) -> Response:
    """End the session (audited); needs the CSRF token like every other post."""
    await services.auth.logout(user, client_ip(request))
    end_session(request)
    flash(request, "You have been logged out.", FlashLevel.INFO)
    return see_other("/login")
