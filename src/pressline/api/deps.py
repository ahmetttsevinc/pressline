"""FastAPI dependencies shared by the JSON API and the HTML UI.

Identity and authorisation:

- ``optional_user``: the logged-in ``User`` or ``None`` (re-loaded from the
  database on every request; a deactivated account counts as logged out).
- ``current_user`` / ``CurrentUser``: the logged-in user, else 401. For
  state-changing methods it also enforces the CSRF token
  (``security.verify_csrf``), so every session-authenticated write is covered.
- ``require_roles(*roles)``: like ``current_user`` plus a role check (403).
  The services check roles again; the dependency rejects early and documents
  the rule at the route.

Collaborators: ``ServicesDep``, ``PipelineDep``, ``SettingsDep``,
``AppStateDep``. Demo routes depend on ``require_demo_mode`` (404 otherwise).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from pressline.api.security import end_session, session_user_id, verify_csrf
from pressline.api.state import AppState, get_state
from pressline.auth.service import require_role
from pressline.config import Settings
from pressline.domain.errors import AuthenticationError
from pressline.domain.models import Role, User
from pressline.ingest.pipeline import IngestPipeline
from pressline.services import Services

# Dependencies are ``async def`` throughout: FastAPI would run plain ``def``
# dependencies in a thread pool, which buys nothing for attribute lookups.


async def app_state(request: Request) -> AppState:
    """The application's ``AppState``."""
    return get_state(request)


AppStateDep = Annotated[AppState, Depends(app_state)]


async def get_services(state: AppStateDep) -> Services:
    """The application services."""
    return state.services


async def get_pipeline(state: AppStateDep) -> IngestPipeline:
    """The ingest pipeline shared by CSV upload and REST push."""
    return state.pipeline


async def get_app_settings(state: AppStateDep) -> Settings:
    """The settings the application was created with."""
    return state.settings


ServicesDep = Annotated[Services, Depends(get_services)]
PipelineDep = Annotated[IngestPipeline, Depends(get_pipeline)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]

LOGIN_REQUIRED = "log in first: this resource needs an authenticated session"


async def optional_user(request: Request, services: ServicesDep) -> User | None:
    """Return the session's user, or ``None`` if nobody (or a deactivated user) is logged in."""
    user_id = session_user_id(request.session)
    if user_id is None:
        return None
    try:
        return await services.auth.get_active_user(user_id)
    except AuthenticationError:
        end_session(request)
        return None


OptionalUser = Annotated[User | None, Depends(optional_user)]


async def current_user(request: Request, user: OptionalUser) -> User:
    """Return the logged-in user (401 otherwise); unsafe methods also need the CSRF token."""
    if user is None:
        raise AuthenticationError(LOGIN_REQUIRED)
    await verify_csrf(request)
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def require_roles(*roles: Role) -> Callable[[User], Awaitable[User]]:
    """Return a dependency yielding the logged-in user if they have one of ``roles`` (403)."""

    async def user_with_role(user: CurrentUser) -> User:
        require_role(user, *roles)
        return user

    user_with_role.__name__ = f"require_{'_or_'.join(role.value for role in roles)}"
    return user_with_role


async def require_demo_mode(settings: SettingsDep) -> None:
    """Hide demo-only routes (404) unless ``demo_mode`` is on."""
    if not settings.demo_mode:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "demo mode is disabled")
