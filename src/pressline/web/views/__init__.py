"""Page routes of the HTML UI, one module per area.

Handlers stay thin: they parse the form, call the application services
directly (never the JSON API over HTTP) and pick a template. Authorisation
lives in the dependencies (``CurrentUser``, ``require_roles``) and again in
the services; templates only hide what would be refused anyway.
"""

from __future__ import annotations

from fastapi import APIRouter

from pressline.web.views import (
    admin,
    alarms,
    audit,
    auth,
    batch_detail,
    batch_records,
    batches,
    dashboard,
    demo,
    products,
)


def html_router() -> APIRouter:
    """Every page and fragment route of the UI."""
    router = APIRouter(include_in_schema=False)
    for module in (
        auth,
        dashboard,
        alarms,
        demo,
        batches,
        batch_detail,
        batch_records,
        products,
        audit,
        admin,
    ):
        router.include_router(module.router)
    return router
