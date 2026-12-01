"""Base model, pagination envelope and opaque cursors."""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from pydantic import BaseModel, ConfigDict

from pressline.domain.errors import ValidationError


class ApiModel(BaseModel):
    """Base of every API model: immutable, buildable from domain dataclasses."""

    model_config = ConfigDict(from_attributes=True, frozen=True)


class InputModel(BaseModel):
    """Base of request bodies: unknown fields are an error, not silently ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Page[T](ApiModel):
    """A page of a keyset-paginated list. Pass ``next_cursor`` back as ``cursor``."""

    items: list[T]
    next_cursor: str | None


def encode_cursor(position: list[Any]) -> str:
    """Encode a keyset position as an opaque, URL-safe cursor."""
    raw = json.dumps(position, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> list[Any]:
    """Decode a cursor made by ``encode_cursor`` or raise ``ValidationError``."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        position = json.loads(raw)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError("cursor is malformed; pass back a next_cursor unchanged") from exc
    if not isinstance(position, list):
        raise ValidationError("cursor is malformed; pass back a next_cursor unchanged")
    return position
