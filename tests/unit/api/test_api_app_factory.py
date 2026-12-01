"""The application factory: production guard, web UI hook, docs page."""

from __future__ import annotations

import importlib
import importlib.util
import types

import pytest
from fastapi import FastAPI

from pressline.api.app import create_app, include_web
from pressline.api.docs_page import render_reference
from pressline.config import Settings


def test_production_refuses_the_development_secret() -> None:
    with pytest.raises(ValueError, match="PRESSLINE_SECRET_KEY"):
        create_app(Settings(env="prod", admin_password="x" * 20))


def test_web_ui_registers_itself_when_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: list[FastAPI] = []
    web_routes = types.SimpleNamespace(register=registered.append)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(importlib, "import_module", lambda name: web_routes)
    app = FastAPI()

    include_web(app)

    assert registered == [app]


def test_without_web_ui_only_the_api_is_served(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)

    app = create_app(Settings())

    assert app.url_path_for("healthz") == "/healthz"
    assert app.url_path_for("live_feed") == "/ws/live"
    assert app.url_path_for("api_reference") == "/docs"
    assert "/" not in app.openapi()["paths"]


def test_docs_page_escapes_schema_text() -> None:
    html = render_reference(
        {
            "info": {"title": "T", "version": "1"},
            "paths": {"/x": {"get": {"summary": "<script>alert(1)</script>", "tags": ["a"]}}},
        },
        "/openapi.json",
    )

    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "GET /x" in html
