"""``/api/v1/auth``: log in and out with the session cookie."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status

from pressline.api.deps import CurrentUser, ServicesDep
from pressline.api.ratelimit import RateLimit, rate_limit
from pressline.api.schemas.people import LoginIn, LoginOut, UserOut
from pressline.api.security import client_ip, end_session, start_session

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", dependencies=[Depends(rate_limit(RateLimit.LOGIN))])
async def login(body: LoginIn, request: Request, services: ServicesDep) -> LoginOut:
    """Check the credentials, start a fresh session and return its CSRF token.

    Exempt from CSRF (there is no session yet); every attempt is audited.
    """
    user = await services.auth.login(body.username, body.password, client_ip(request))
    token = start_session(request, user)
    return LoginOut(user=UserOut.model_validate(user), csrf_token=token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(user: CurrentUser, request: Request, services: ServicesDep) -> Response:
    """End the session (audited). Needs the CSRF token like every other write."""
    await services.auth.logout(user, client_ip(request))
    end_session(request)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
