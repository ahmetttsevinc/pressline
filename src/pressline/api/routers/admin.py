"""``/api/v1/admin``: users and ingest API keys (admin only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status

from pressline.api.deps import ServicesDep, require_roles
from pressline.api.schemas.people import (
    ApiKeyCreatedOut,
    ApiKeyCreateIn,
    ApiKeyOut,
    UserCreateIn,
    UserOut,
)
from pressline.domain.models import Role, User

router = APIRouter(prefix="/admin", tags=["admin"])
Admin = Annotated[User, Depends(require_roles(Role.ADMIN))]


@router.get("/api-keys")
async def list_api_keys(admin: Admin, services: ServicesDep) -> list[ApiKeyOut]:
    """All keys, newest first, including revoked ones."""
    return [ApiKeyOut.model_validate(key) for key in await services.api_keys.list(admin)]


@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
async def create_api_key(
    body: ApiKeyCreateIn, admin: Admin, services: ServicesDep
) -> ApiKeyCreatedOut:
    """Create a key. The plaintext ``key`` is in this response only; store it now."""
    return ApiKeyCreatedOut.of(await services.api_keys.create(admin, body.name))


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(key_id: int, admin: Admin, services: ServicesDep) -> ApiKeyOut:
    """Revoke a key; it stays listed with ``revoked_at`` set."""
    return ApiKeyOut.model_validate(await services.api_keys.revoke(admin, key_id))


@router.get("/users")
async def list_users(admin: Admin, services: ServicesDep) -> list[UserOut]:
    """All accounts ordered by username."""
    return [UserOut.model_validate(user) for user in await services.users.list(admin)]


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def create_user(body: UserCreateIn, admin: Admin, services: ServicesDep) -> UserOut:
    """Create an account."""
    user = await services.users.create(
        admin,
        username=body.username,
        full_name=body.full_name,
        password=body.password,
        role=body.role,
    )
    return UserOut.model_validate(user)


@router.post("/users/{user_id}/deactivate")
async def deactivate_user(user_id: int, admin: Admin, services: ServicesDep) -> UserOut:
    """Deactivate an account (never one's own); its sessions stop working at once."""
    return UserOut.model_validate(await services.users.deactivate(admin, user_id))
