"""Users, login and ingest API keys."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from pressline.api.schemas.common import ApiModel, InputModel
from pressline.domain.models import Role, User
from pressline.services.api_keys import CreatedApiKey


class UserOut(ApiModel):
    """A user account (never with its password hash)."""

    id: int
    username: str
    full_name: str
    role: Role
    is_active: bool
    created_at: datetime


class UserRef(ApiModel):
    """A short reference to a person, e.g. who started a batch."""

    id: int
    username: str
    full_name: str

    @classmethod
    def of(cls, user: User | None) -> UserRef | None:
        """The reference, or ``None`` for no user."""
        return None if user is None else cls.model_validate(user)


class LoginIn(InputModel):
    """Credentials. Lengths are bounded so a request cannot make the server hash megabytes."""

    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=256)


class LoginOut(ApiModel):
    """The logged-in user and the CSRF token to send with every state-changing request."""

    user: UserOut
    csrf_token: str


class UserCreateIn(InputModel):
    """A new account (admin). Username and password rules are enforced by the service."""

    username: str = Field(max_length=200)
    full_name: str = Field(max_length=200)
    password: str = Field(max_length=256)
    role: Role


class ApiKeyOut(ApiModel):
    """Metadata of an ingest API key; the secret is never returned again."""

    id: int
    name: str
    key_prefix: str
    created_by: int
    created_at: datetime
    revoked_at: datetime | None


class ApiKeyCreateIn(InputModel):
    """A name telling which gateway or system uses the key."""

    name: str = Field(max_length=200)


class ApiKeyCreatedOut(ApiModel):
    """A new key with its plaintext, shown exactly once."""

    api_key: ApiKeyOut
    key: str

    @classmethod
    def of(cls, created: CreatedApiKey) -> ApiKeyCreatedOut:
        """Build from the service result."""
        return cls(api_key=ApiKeyOut.model_validate(created.api_key), key=created.plaintext)
