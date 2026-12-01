"""HTTP routers of the JSON API (``/api/v1``) and the public operational endpoints."""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter

from pressline.api.routers import (
    admin,
    alarms,
    audit,
    auth,
    batches,
    demo,
    health,
    ingest,
    machines,
    products,
)

API_PREFIX: Final = "/api/v1"


def api_router() -> APIRouter:
    """All ``/api/v1`` routes."""
    router = APIRouter(prefix=API_PREFIX)
    for module in (auth, machines, products, batches, alarms, audit, ingest, admin, demo):
        router.include_router(module.router)
    return router


def root_router() -> APIRouter:
    """``/healthz``, ``/readyz`` and ``/version`` (public, outside the API prefix)."""
    return health.router
