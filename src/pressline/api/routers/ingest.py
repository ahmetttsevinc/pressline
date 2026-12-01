"""``/api/v1/ingest``: REST push with an API key, CSV upload with a session."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, File, Form, UploadFile
from fastapi.security import APIKeyHeader

from pressline.adapters.rest_push_source import RestPushAdapter
from pressline.adapters.wire import RevolutionPayload
from pressline.api.deps import PipelineDep, ServicesDep, SettingsDep, require_roles
from pressline.api.imports import import_csv, read_upload
from pressline.api.ratelimit import RateLimit, rate_limit
from pressline.api.schemas.ingest import (
    CsvImportOut,
    CsvReportOut,
    IngestResponse,
    IngestResultOut,
    IngestSummaryOut,
)
from pressline.domain.errors import AuthenticationError
from pressline.domain.models import ApiKey, Role, User
from pressline.ingest.pipeline import IngestStatus

router = APIRouter(prefix="/ingest", tags=["ingest"])

_api_key_header = APIKeyHeader(
    name="X-API-Key", auto_error=False, description="Ingest API key created by an admin"
)


async def api_key(
    services: ServicesDep, supplied: Annotated[str | None, Depends(_api_key_header)]
) -> ApiKey:
    """Authenticate the request by its ``X-API-Key`` header (401 without a valid key)."""
    if not supplied:
        raise AuthenticationError("this endpoint needs an API key in the X-API-Key header")
    return await services.api_keys.authenticate(supplied)


@router.post("/revolutions")
async def push_revolutions(
    payload: Annotated[RevolutionPayload, Body()],
    _key: Annotated[ApiKey, Depends(api_key)],
    pipeline: PipelineDep,
) -> IngestResponse:
    """Ingest one revolution or a list of up to 100 (``RevolutionRecord`` JSON).

    Idempotent on ``(machine_code, revolution_id)``: a duplicate is reported
    with ``"duplicate": true`` and HTTP 200. Revolutions failing validation
    are stored as rejected records and reported per item; they do not fail
    the request.
    """
    adapter = RestPushAdapter(payload=payload)
    results = [await pipeline.process(record) async for record in adapter.revolutions()]
    return IngestResponse(
        summary=IngestSummaryOut.of(results),
        results=[IngestResultOut.of(result) for result in results],
    )


@router.post("/csv", dependencies=[Depends(rate_limit(RateLimit.CSV_UPLOAD))])
async def upload_csv(
    *,
    file: Annotated[UploadFile, File(description="CSV in the documented revolution format")],
    batch_id: Annotated[int, Form(description="batch the revolutions are imported into")],
    user: Annotated[User, Depends(require_roles(Role.OPERATOR, Role.ADMIN))],
    services: ServicesDep,
    pipeline: PipelineDep,
    settings: SettingsDep,
) -> CsvImportOut:
    """Import historical revolutions into a batch (operator or admin, at most 10 MB).

    Revolutions are all-or-nothing; the report names every rejected line.
    """
    max_bytes = settings.web.max_upload_bytes
    outcome = await import_csv(
        services,
        pipeline,
        user,
        batch_id=batch_id,
        file_name=file.filename,
        content=await read_upload(file, max_bytes),
        max_bytes=max_bytes,
    )
    rejected = [result for result in outcome.results if result.status is IngestStatus.REJECTED]
    return CsvImportOut(
        batch_id=outcome.batch_id,
        file_name=outcome.file_name,
        sha256=outcome.sha256,
        size_bytes=outcome.size_bytes,
        report=CsvReportOut.of(outcome.report),
        pipeline=IngestSummaryOut.of(outcome.results),
        pipeline_rejections=[IngestResultOut.of(result) for result in rejected],
    )
