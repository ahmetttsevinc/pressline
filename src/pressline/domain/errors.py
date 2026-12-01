"""Domain errors.

The API layer maps these to RFC 9457 problem responses; nothing in here knows
about HTTP.
"""

from __future__ import annotations


class DomainError(Exception):
    """Base class of every error raised by domain rules."""


class ValidationError(DomainError):
    """Input violates a domain invariant (bad value, bad shape)."""


class InsufficientDataError(DomainError):
    """A statistic cannot be computed from the data given (too few subgroups, zero variance)."""


class InvalidTransitionError(DomainError):
    """A batch state transition that the state machine does not allow."""


class ReleaseBlockedError(DomainError):
    """A batch cannot be released, for example because HIGH alarms are still open."""


class FourEyesViolationError(DomainError):
    """The same person tried to both start and release a batch."""


class PermissionDeniedError(DomainError):
    """The acting user's role does not allow the action."""


class AuthenticationError(DomainError):
    """Credentials are wrong or the account is inactive."""


class NotFoundError(DomainError):
    """A referenced entity does not exist."""


class ConflictError(DomainError):
    """The action conflicts with existing state (duplicate code, second running batch, ...)."""
