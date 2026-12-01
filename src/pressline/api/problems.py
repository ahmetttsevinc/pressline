"""RFC 9457 problem details for every error the web application returns.

``problem_for(exc)`` is the single mapping from an exception to a
``Problem``; the JSON API renders it as ``application/problem+json`` and the
HTML UI can render the same ``Problem`` as a page (``set_problem_renderer``).

Mapping:

==================================  ======  ==========================
Exception                           Status  ``type`` suffix
==================================  ======  ==========================
``ValidationError``                 422     ``validation-error``
``InsufficientDataError``           422     ``insufficient-data``
``AuthenticationError``             401     ``authentication-required``
``PermissionDeniedError``           403     ``permission-denied``
``NotFoundError``                   404     ``not-found``
``ConflictError``                   409     ``conflict``
``InvalidTransitionError``          409     ``invalid-transition``
``ReleaseBlockedError``             409     ``release-blocked``
``FourEyesViolationError``          409     ``four-eyes-violation``
request / pydantic validation       422     ``request-validation``
CSV file unusable                   422     ``invalid-csv``
CSV / request body too large        413     ``content-too-large``
``ApiError`` subclasses             own     own (429, 502, 503, ...)
``HTTPException``                   own     ``about:blank``
anything else                       500     ``internal-error``
==================================  ======  ==========================

Domain error messages are written for the person who caused them and are
passed through as ``detail``. Anything unexpected becomes a 500 whose body
says nothing about the cause; the cause is logged with the request id.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException

from pressline.adapters.csv_source import CsvFormatError, CsvImportError, CsvTooLargeError
from pressline.domain.errors import (
    AuthenticationError,
    ConflictError,
    DomainError,
    FourEyesViolationError,
    InsufficientDataError,
    InvalidTransitionError,
    NotFoundError,
    PermissionDeniedError,
    ReleaseBlockedError,
    ValidationError,
)
from pressline.logging import get_logger

PROBLEM_MEDIA_TYPE: Final = "application/problem+json"
PROBLEM_TYPE_PREFIX: Final = "urn:pressline:problem:"
API_PATH_PREFIX: Final = "/api/"

_log = get_logger(__name__)


def problem_type(slug: str) -> str:
    """Return the ``type`` URI of a PressLine problem, e.g. ``urn:pressline:problem:not-found``."""
    return f"{PROBLEM_TYPE_PREFIX}{slug}"


@dataclass(frozen=True, slots=True)
class Problem:
    """An RFC 9457 problem. ``errors`` lists field errors of a validation problem.

    ``extensions`` are additional members of the JSON object; ``headers`` are
    HTTP headers of the response (``Retry-After``), not part of the body.
    """

    status: int
    title: str
    detail: str
    type: str = "about:blank"
    instance: str | None = None
    errors: tuple[Mapping[str, Any], ...] | None = None
    extensions: Mapping[str, Any] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)

    def with_instance(self, instance: str) -> Problem:
        """Return a copy naming the request path the problem occurred on."""
        return replace(self, instance=instance)

    def to_dict(self) -> dict[str, Any]:
        """The JSON body."""
        body: dict[str, Any] = {
            **self.extensions,
            "type": self.type,
            "title": self.title,
            "status": int(self.status),
            "detail": self.detail,
        }
        if self.instance is not None:
            body["instance"] = self.instance
        if self.errors is not None:
            body["errors"] = [dict(error) for error in self.errors]
        return body


class ApiError(Exception):
    """Base of errors raised by the web layer itself; subclasses fix status, title and type."""

    status: int = HTTPStatus.BAD_REQUEST
    title: str = "Bad Request"
    slug: str = "bad-request"

    def __init__(
        self,
        detail: str,
        *,
        headers: Mapping[str, str] | None = None,
        errors: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.headers = dict(headers or {})
        self.errors = tuple(errors) if errors is not None else None

    def to_problem(self) -> Problem:
        """The problem this error stands for."""
        return Problem(
            status=self.status,
            title=self.title,
            detail=self.detail,
            type=problem_type(self.slug),
            errors=self.errors,
            headers=self.headers,
        )


class ContentTooLargeError(HTTPException):
    """A request body or uploaded file exceeds its size limit (413).

    An ``HTTPException`` on purpose: FastAPI re-raises those unchanged while
    it reads a request body, whereas any other exception would become a 400.
    """

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            f"the request body exceeds the limit of {limit_bytes} bytes",
        )


_DOMAIN_PROBLEMS: Final[tuple[tuple[type[DomainError], HTTPStatus, str], ...]] = (
    (ValidationError, HTTPStatus.UNPROCESSABLE_ENTITY, "validation-error"),
    (InsufficientDataError, HTTPStatus.UNPROCESSABLE_ENTITY, "insufficient-data"),
    (AuthenticationError, HTTPStatus.UNAUTHORIZED, "authentication-required"),
    (PermissionDeniedError, HTTPStatus.FORBIDDEN, "permission-denied"),
    (NotFoundError, HTTPStatus.NOT_FOUND, "not-found"),
    (ConflictError, HTTPStatus.CONFLICT, "conflict"),
    (InvalidTransitionError, HTTPStatus.CONFLICT, "invalid-transition"),
    (ReleaseBlockedError, HTTPStatus.CONFLICT, "release-blocked"),
    (FourEyesViolationError, HTTPStatus.CONFLICT, "four-eyes-violation"),
)

INTERNAL_ERROR_DETAIL: Final = "An unexpected error occurred. It has been logged."


def problem_for(exc: BaseException) -> Problem:
    """Map any exception to the problem the client gets to see (see module docstring)."""
    if isinstance(exc, DomainError):
        return _domain_problem(exc)
    if isinstance(exc, ApiError):
        return exc.to_problem()
    if isinstance(exc, RequestValidationError | PydanticValidationError):
        return _validation_problem(exc.errors())
    if isinstance(exc, CsvImportError):
        return _csv_problem(exc)
    if isinstance(exc, HTTPException):
        return _http_problem(exc)
    return Problem(
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        title="Internal Server Error",
        detail=INTERNAL_ERROR_DETAIL,
        type=problem_type("internal-error"),
    )


def _domain_problem(exc: DomainError) -> Problem:
    for error_type, status, slug in _DOMAIN_PROBLEMS:
        if isinstance(exc, error_type):
            return Problem(
                status=status, title=status.phrase, detail=str(exc), type=problem_type(slug)
            )
    return Problem(
        status=HTTPStatus.BAD_REQUEST,
        title="Bad Request",
        detail=str(exc),
        type=problem_type("domain-error"),
    )


def _validation_problem(errors: Sequence[Any]) -> Problem:
    # The rejected input is deliberately not echoed: it may be a password.
    field_errors = tuple(
        {
            "loc": [str(part) for part in error.get("loc", ())],
            "msg": str(error.get("msg", "")),
            "type": str(error.get("type", "")),
        }
        for error in errors
    )
    first = field_errors[0] if field_errors else None
    detail = f"{'.'.join(first['loc'])}: {first['msg']}" if first else "the request is invalid"
    if len(field_errors) > 1:
        detail += f" (and {len(field_errors) - 1} more)"
    return Problem(
        status=HTTPStatus.UNPROCESSABLE_ENTITY,
        title="Request validation failed",
        detail=detail,
        type=problem_type("request-validation"),
        errors=field_errors,
    )


def _csv_problem(exc: CsvImportError) -> Problem:
    if isinstance(exc, CsvTooLargeError):
        status, slug = HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "content-too-large"
    elif isinstance(exc, CsvFormatError):
        status, slug = HTTPStatus.UNPROCESSABLE_ENTITY, "invalid-csv"
    else:
        status, slug = HTTPStatus.BAD_REQUEST, "invalid-csv"
    return Problem(status=status, title=status.phrase, detail=str(exc), type=problem_type(slug))


def _http_problem(exc: HTTPException) -> Problem:
    status = HTTPStatus(exc.status_code)
    detail = exc.detail if isinstance(exc.detail, str) and exc.detail else status.phrase
    is_too_large = status is HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    return Problem(
        status=status,
        title=status.phrase,
        detail=detail,
        type=problem_type("content-too-large") if is_too_large else "about:blank",
        headers=dict(exc.headers or {}),
    )


def problem_response(problem: Problem) -> JSONResponse:
    """Render ``problem`` as ``application/problem+json``."""
    return JSONResponse(
        problem.to_dict(),
        status_code=int(problem.status),
        headers=dict(problem.headers),
        media_type=PROBLEM_MEDIA_TYPE,
    )


ProblemRenderer = Callable[[Request, Problem], Awaitable[Response | None]]
"""Renders a problem for a non-API request (an HTML page); ``None`` falls back to JSON."""

_RENDERER_ATTRIBUTE: Final = "problem_renderer"


def set_problem_renderer(app: FastAPI, renderer: ProblemRenderer) -> None:
    """Install the renderer used for problems of requests outside ``/api/``.

    The HTML UI registers one so that a failed page request shows an error
    page (or redirects to the login page on 401) instead of JSON.
    """
    setattr(app.state, _RENDERER_ATTRIBUTE, renderer)


async def render_problem(request: Request, problem: Problem) -> Response:
    """Render ``problem`` for ``request``: HTML renderer for pages, problem+json otherwise."""
    renderer: ProblemRenderer | None = getattr(request.app.state, _RENDERER_ATTRIBUTE, None)
    if renderer is not None and not request.url.path.startswith(API_PATH_PREFIX):
        response = await renderer(request, problem)
        if response is not None:
            return response
    return problem_response(problem)


async def handle_exception(request: Request, exc: Exception) -> Response:
    """Exception handler: map, log server errors, render."""
    problem = problem_for(exc).with_instance(request.url.path)
    if problem.status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        _log.error("request_failed", status=problem.status, detail=problem.detail)
    return await render_problem(request, problem)


HANDLED_EXCEPTIONS: Final = (
    DomainError,
    ApiError,
    RequestValidationError,
    PydanticValidationError,
    CsvImportError,
    HTTPException,
)


def install_problem_handlers(app: FastAPI) -> None:
    """Register ``handle_exception`` for every exception family with a known mapping.

    Unexpected exceptions are turned into a 500 problem by
    ``middleware.RequestContextMiddleware``, which also logs the traceback.
    """
    for exc_type in HANDLED_EXCEPTIONS:
        app.add_exception_handler(exc_type, handle_exception)
