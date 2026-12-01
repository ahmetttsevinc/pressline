"""Small helpers shared by the use case modules."""

from __future__ import annotations

from pressline.domain.errors import NotFoundError, ValidationError


def found[T](value: T | None, what: str) -> T:
    """Return ``value`` or raise ``NotFoundError("<what> does not exist")``."""
    if value is None:
        raise NotFoundError(f"{what} does not exist")
    return value


def clean_text(value: str, field: str, *, min_length: int = 1, max_length: int = 200) -> str:
    """Strip ``value`` and check its length; raise ``ValidationError`` naming ``field``."""
    stripped = value.strip()
    if len(stripped) < min_length:
        if min_length == 1:
            raise ValidationError(f"{field} must not be empty")
        raise ValidationError(f"{field} must be at least {min_length} characters long")
    if len(stripped) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters long")
    return stripped
