"""Batch records: the electronic signature (QA) and the CSV import (operator, admin).

Both are HTMX forms on the batch detail page with a full page fallback:

- Signing: errors (wrong password, open HIGH alarms, four-eyes, wrong state,
  rate limit) re-render the signature card with the message and the entered
  values except the password; nothing is signed. Success redirects to the
  page (``HX-Redirect`` or 303), which then shows the decision and signature.
- CSV import: the response is the import report (rows ok / rejected, every
  rejected line with its reason) or the reason the file was refused.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response

from pressline.adapters.csv_source import CsvImportError
from pressline.api.deps import PipelineDep, ServicesDep, SettingsDep, require_roles
from pressline.api.imports import CsvImportOutcome, import_csv, read_upload
from pressline.api.problems import ContentTooLargeError
from pressline.api.ratelimit import RateLimit
from pressline.domain.errors import AuthenticationError, DomainError
from pressline.domain.models import Role, SignatureMeaning, User
from pressline.ingest.pipeline import IngestStatus
from pressline.web.limits import RateLimitNotice, soft_rate_limit
from pressline.web.rendering import FlashLevel, flash, is_htmx, render, see_other, sentence
from pressline.web.views.batch_detail import detail_context

router = APIRouter()

QualityAssurance = Annotated[User, Depends(require_roles(Role.QA))]
Importer = Annotated[User, Depends(require_roles(Role.OPERATOR, Role.ADMIN))]
DECISIONS: Final = {m.value: m for m in (SignatureMeaning.RELEASED, SignatureMeaning.REJECTED)}
WRONG_COMPONENTS: Final = (
    "Signature refused: username or password is not correct for your account. Nothing was signed."
)


async def _detail_with(
    request: Request,
    services: ServicesDep,
    settings: SettingsDep,
    batch_id: int,
    user: User,
    *,
    fragment: str,
    status_code: int,
    **overrides: Any,
) -> Response:
    """The fragment for HTMX (status 200, so it is swapped in), else the whole page."""
    context = await detail_context(services, settings, batch_id, user) | overrides
    if is_htmx(request):
        return render(request, fragment, user=user, **context)
    return render(request, "batch_detail.html", user=user, status_code=status_code, **context)


@router.post("/batches/{batch_id}/sign")
async def sign_batch(
    *,
    request: Request,
    batch_id: int,
    user: QualityAssurance,
    services: ServicesDep,
    settings: SettingsDep,
    limited: Annotated[RateLimitNotice, Depends(soft_rate_limit(RateLimit.SIGNATURES))],
    username: Annotated[str, Form(max_length=200)] = "",
    password: Annotated[str, Form(max_length=256)] = "",
    meaning: Annotated[str, Form(max_length=20)] = "",
    reason: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    """Release or reject a COMPLETED batch with an electronic signature (QA)."""
    decision = DECISIONS.get(meaning)
    error: str | None = limited
    status: int = HTTPStatus.TOO_MANY_REQUESTS
    if error is None and decision is None:
        error, status = "Choose RELEASED or REJECTED.", HTTPStatus.UNPROCESSABLE_ENTITY
    if error is None and decision is not None:
        try:
            signature = await services.signatures.sign_batch(
                session_user=user,
                username=username.strip(),
                password=password,
                batch_id=batch_id,
                meaning=decision,
                reason=reason,
            )
        except AuthenticationError:
            error, status = WRONG_COMPONENTS, HTTPStatus.UNAUTHORIZED
        except DomainError as exc:
            error, status = f"Not signed: {sentence(str(exc))}", HTTPStatus.CONFLICT
        else:
            flash(
                request,
                f"Batch {signature.meaning.value} with your electronic signature.",
                FlashLevel.SUCCESS,
            )
            url = f"/batches/{batch_id}"
            if is_htmx(request):
                return Response(status_code=HTTPStatus.OK, headers={"HX-Redirect": url})
            return see_other(url)
    return await _detail_with(
        request,
        services,
        settings,
        batch_id,
        user,
        fragment="partials/_sign_form.html",
        status_code=status,
        sign_form={"username": username, "meaning": meaning, "reason": reason},
        sign_error=error,
    )


@router.post("/batches/{batch_id}/import")
async def import_batch_csv(
    *,
    request: Request,
    batch_id: int,
    user: Importer,
    services: ServicesDep,
    pipeline: PipelineDep,
    settings: SettingsDep,
    limited: Annotated[RateLimitNotice, Depends(soft_rate_limit(RateLimit.CSV_UPLOAD))],
    file: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """Import a CSV file of revolutions into the batch and show the report."""
    outcome: CsvImportOutcome | None = None
    error: str | None = limited
    status: int = HTTPStatus.TOO_MANY_REQUESTS
    if error is None and (file is None or not file.filename):
        error, status = "Choose a CSV file first.", HTTPStatus.UNPROCESSABLE_ENTITY
    if error is None and file is not None:
        max_bytes = settings.web.max_upload_bytes
        try:
            outcome = await import_csv(
                services,
                pipeline,
                user,
                batch_id=batch_id,
                file_name=file.filename,
                content=await read_upload(file, max_bytes),
                max_bytes=max_bytes,
            )
        except ContentTooLargeError:
            error = f"The file is larger than {max_bytes // (1024 * 1024)} MB."
            status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        except CsvImportError as exc:
            error, status = f"The file was not imported: {exc}", HTTPStatus.UNPROCESSABLE_ENTITY
        except DomainError as exc:
            error, status = f"The file was not imported: {sentence(str(exc))}", HTTPStatus.CONFLICT
    return await _detail_with(
        request,
        services,
        settings,
        batch_id,
        user,
        fragment="partials/_csv_report.html",
        status_code=HTTPStatus.OK if error is None else status,
        csv_outcome=outcome,
        csv_error=error,
        csv_rejected_by_pipeline=(
            [r for r in outcome.results if r.status is IngestStatus.REJECTED] if outcome else []
        ),
        csv_counts=(
            {
                "accepted": outcome.count(IngestStatus.ACCEPTED),
                "duplicate": outcome.count(IngestStatus.DUPLICATE),
            }
            if outcome
            else {}
        ),
    )
