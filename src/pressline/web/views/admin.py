"""Administration (admin only): user accounts and ingest API keys.

A new API key's plaintext exists only in the response to its creation: it
is rendered once (HTMX fragment, or the admin page for a plain post) and is
never stored in the session or a redirect.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response

from pressline.api.deps import ServicesDep, require_roles
from pressline.domain.errors import ConflictError, NotFoundError, ValidationError
from pressline.domain.models import Role, User
from pressline.services.api_keys import CreatedApiKey
from pressline.web.forms import FORM, FormErrors
from pressline.web.rendering import (
    FlashLevel,
    flash,
    is_htmx,
    render,
    see_other,
    sentence,
)

router = APIRouter(prefix="/admin")

Admin = Annotated[User, Depends(require_roles(Role.ADMIN))]


async def _page_context(admin: User, services: ServicesDep) -> dict[str, Any]:
    return {
        "users": await services.users.list(admin),
        "api_keys": await services.api_keys.list(admin),
        "roles": list(Role),
        "user_form": {"username": "", "full_name": "", "role": Role.OPERATOR.value},
        "user_errors": {},
        "key_form": {"name": ""},
        "key_errors": {},
        "created_key": None,
    }


@router.get("")
async def admin_page(request: Request, admin: Admin, services: ServicesDep) -> Response:
    """Users and API keys."""
    return render(request, "admin.html", user=admin, **await _page_context(admin, services))


@router.post("/users")
async def create_user(
    *,
    request: Request,
    admin: Admin,
    services: ServicesDep,
    username: Annotated[str, Form(max_length=200)] = "",
    full_name: Annotated[str, Form(max_length=200)] = "",
    password: Annotated[str, Form(max_length=300)] = "",
    role: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    """Create an account; errors are shown in the form (the password is never echoed)."""
    errors = FormErrors()
    chosen = next((option for option in Role if option.value == role), None)
    if chosen is None:
        errors.add("role", "Choose a role.")
    else:
        try:
            created = await services.users.create(
                admin, username=username, full_name=full_name, password=password, role=chosen
            )
        except (ValidationError, ConflictError) as exc:
            errors.add(FORM, sentence(str(exc)))
        else:
            flash(request, f"User {created.username} ({created.role.value}) created.")
            return see_other("/admin")
    context = await _page_context(admin, services)
    context |= {
        "user_form": {"username": username, "full_name": full_name, "role": role},
        "user_errors": errors.messages,
    }
    return render(
        request,
        "admin.html",
        user=admin,
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
        **context,
    )


@router.post("/users/{user_id}/deactivate")
async def deactivate_user(
    request: Request, user_id: int, admin: Admin, services: ServicesDep
) -> Response:
    """Deactivate an account (never one's own); its sessions end at once."""
    try:
        target = await services.users.deactivate(admin, user_id)
    except (ConflictError, NotFoundError) as exc:
        flash(request, sentence(str(exc)), FlashLevel.ERROR)
    else:
        flash(request, f"User {target.username} deactivated.")
    return see_other("/admin")


@router.post("/api-keys")
async def create_api_key(
    request: Request,
    admin: Admin,
    services: ServicesDep,
    name: Annotated[str, Form(max_length=200)] = "",
) -> Response:
    """Create an ingest key and show its plaintext exactly once."""
    errors = FormErrors()
    created: CreatedApiKey | None = None
    try:
        created = await services.api_keys.create(admin, name)
    except ValidationError as exc:
        errors.add(FORM, sentence(str(exc)))
    context = await _page_context(admin, services)
    context |= {
        "created_key": created,
        "key_form": {"name": "" if created else name},
        "key_errors": errors.messages,
    }
    if is_htmx(request):
        return render(request, "partials/_api_keys.html", user=admin, **context)
    status = HTTPStatus.CREATED if created else HTTPStatus.UNPROCESSABLE_ENTITY
    return render(request, "admin.html", user=admin, status_code=status, **context)


@router.post("/api-keys/{key_id}/revoke")
async def revoke_api_key(
    request: Request, key_id: int, admin: Admin, services: ServicesDep
) -> Response:
    """Revoke a key; it stays listed as revoked."""
    try:
        revoked = await services.api_keys.revoke(admin, key_id)
    except (ConflictError, NotFoundError) as exc:
        flash(request, sentence(str(exc)), FlashLevel.ERROR)
    else:
        flash(request, f"API key {revoked.name} revoked.")
    return see_other("/admin")
