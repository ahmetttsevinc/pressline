"""Entry point of the HTML UI: ``register(app)`` is called by ``api.app.include_web``.

It mounts the static files, installs the page routes (excluded from the
OpenAPI schema; they are not part of the JSON API) and the HTML problem
renderer for every path outside ``/api/``.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from pressline.api.problems import set_problem_renderer
from pressline.web.errors import render_problem_page
from pressline.web.rendering import STATIC_DIR
from pressline.web.views import html_router


def register(app: FastAPI) -> None:
    """Install the UI on ``app``."""
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(html_router())
    set_problem_renderer(app, render_problem_page)
