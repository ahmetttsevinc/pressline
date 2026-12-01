"""Public operational endpoints at the root: ``/healthz``, ``/readyz``, ``/version``."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from pressline.api.deps import AppStateDep, SettingsDep
from pressline.api.problems import Problem, problem_response, problem_type
from pressline.api.schemas.ops import HealthOut, ReadyOut, VersionOut
from pressline.logging import get_logger
from pressline.persistence.migrations import MigrationStatus, migration_status

READINESS_TIMEOUT_SECONDS: Final = 2.0

_log = get_logger(__name__)
router = APIRouter(tags=["operations"])


@router.get("/healthz")
async def healthz() -> HealthOut:
    """Liveness: the process is up and serving requests."""
    return HealthOut()


@router.get(
    "/readyz",
    response_model=ReadyOut,
    responses={HTTPStatus.SERVICE_UNAVAILABLE: {"description": "not ready (problem+json)"}},
)
async def readyz(request: Request, state: AppStateDep) -> Response:
    """Readiness: the database answers and its schema is compatible with this image.

    Compatible means at this image's migration head, or at a revision this
    image does not know (written by a newer image this one was rolled back
    from; expand/contract migrations keep that schema usable for one release).
    """
    try:
        async with asyncio.timeout(READINESS_TIMEOUT_SECONDS), state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            status = await migration_status(conn, state.alembic_ini)
    except (SQLAlchemyError, OSError, TimeoutError) as exc:
        _log.warning("readiness_database_unreachable", error=str(exc))
        return _not_ready(request, "the database is not reachable", database="unreachable")
    if not status.compatible:
        return _not_ready(
            request, "the database schema is behind this image; run migrations", migrations=status
        )
    return JSONResponse(ReadyOut(migrations=status).model_dump(mode="json"))


def _not_ready(
    request: Request,
    detail: str,
    *,
    database: str = "ok",
    migrations: MigrationStatus | None = None,
) -> JSONResponse:
    problem = Problem(
        status=HTTPStatus.SERVICE_UNAVAILABLE,
        title="Not ready",
        detail=detail,
        type=problem_type("not-ready"),
        instance=request.url.path,
        extensions={
            "database": database,
            "migrations": migrations.value if migrations is not None else None,
        },
    )
    return problem_response(problem)  # always JSON: probes are not browsers


@router.get("/version")
async def version(settings: SettingsDep) -> VersionOut:
    """Version, git commit and build time baked into the image."""
    return VersionOut(
        version=settings.version, git_sha=settings.git_sha, built_at=settings.built_at
    )
