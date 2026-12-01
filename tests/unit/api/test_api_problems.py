"""Exception to RFC 9457 problem mapping and the opaque cursors."""

from __future__ import annotations

import pytest
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError
from starlette.exceptions import HTTPException

from pressline.adapters.csv_source import CsvFormatError, CsvTooLargeError
from pressline.api.problems import ContentTooLargeError, Problem, problem_for
from pressline.api.schemas.common import decode_cursor, encode_cursor
from pressline.domain import errors


@pytest.mark.parametrize(
    ("exc", "status", "slug"),
    [
        (errors.ValidationError("bad"), 422, "validation-error"),
        (errors.InsufficientDataError("few"), 422, "insufficient-data"),
        (errors.AuthenticationError("who"), 401, "authentication-required"),
        (errors.PermissionDeniedError("no"), 403, "permission-denied"),
        (errors.NotFoundError("gone"), 404, "not-found"),
        (errors.ConflictError("dup"), 409, "conflict"),
        (errors.InvalidTransitionError("state"), 409, "invalid-transition"),
        (errors.ReleaseBlockedError("alarm"), 409, "release-blocked"),
        (errors.FourEyesViolationError("same"), 409, "four-eyes-violation"),
        (errors.DomainError("other"), 400, "domain-error"),
        (CsvFormatError("header"), 422, "invalid-csv"),
        (CsvTooLargeError("big"), 413, "content-too-large"),
        (ContentTooLargeError(10), 413, "content-too-large"),
    ],
)
def test_known_errors_map_to_status_and_type(exc: Exception, status: int, slug: str) -> None:
    problem = problem_for(exc)

    assert problem.status == status
    assert problem.type == f"urn:pressline:problem:{slug}"


def test_domain_message_becomes_the_detail() -> None:
    problem = problem_for(errors.NotFoundError("batch 7 does not exist"))

    assert problem.detail == "batch 7 does not exist"
    assert problem.title == "Not Found"


def test_http_exceptions_keep_status_detail_and_headers() -> None:
    problem = problem_for(HTTPException(405, headers={"Allow": "GET"}))

    assert problem.status == 405
    assert problem.type == "about:blank"
    assert problem.title == "Method Not Allowed"
    assert problem.detail == "Method Not Allowed"
    assert problem.headers == {"Allow": "GET"}


class Credentials(BaseModel):
    username: str
    password: int


def test_validation_errors_list_fields_without_echoing_input() -> None:
    with pytest.raises(PydanticValidationError) as invalid:
        Credentials.model_validate({"password": "s3cret-input"})

    problem = problem_for(invalid.value)

    assert problem.status == 422
    assert problem.errors is not None
    assert [error["loc"] for error in problem.errors] == [["username"], ["password"]]
    assert "s3cret-input" not in repr(problem.to_dict())
    assert problem.detail == "username: Field required (and 1 more)"


def test_request_validation_error_is_mapped_like_pydantic_errors() -> None:
    exc = RequestValidationError(
        [{"type": "missing", "loc": ("body", "name"), "msg": "Field required", "input": {}}]
    )

    problem = problem_for(exc)

    assert problem.errors == (
        {"loc": ["body", "name"], "msg": "Field required", "type": "missing"},
    )


def test_unexpected_errors_reveal_nothing() -> None:
    problem = problem_for(KeyError("secret_column"))

    assert problem.status == 500
    assert "secret_column" not in repr(problem.to_dict())
    assert problem.type == "urn:pressline:problem:internal-error"


def test_problem_body_has_rfc_9457_members_and_extensions() -> None:
    problem = Problem(
        status=503,
        title="Not ready",
        detail="db down",
        type="urn:x",
        extensions={"database": "unreachable"},
        headers={"Retry-After": "5"},
    ).with_instance("/readyz")

    assert problem.to_dict() == {
        "type": "urn:x",
        "title": "Not ready",
        "status": 503,
        "detail": "db down",
        "instance": "/readyz",
        "database": "unreachable",
    }


@pytest.mark.parametrize("position", [[7], ["2026-03-02T08:00:00+00:00", 12, 3]])
def test_cursor_round_trip(position: list[object]) -> None:
    cursor = encode_cursor(position)

    assert "=" not in cursor
    assert decode_cursor(cursor) == position


@pytest.mark.parametrize("cursor", ["***", "bm90IGpzb24", "eyJhIjoxfQ"])
def test_malformed_cursor_is_a_validation_error(cursor: str) -> None:
    with pytest.raises(errors.ValidationError):
        decode_cursor(cursor)
