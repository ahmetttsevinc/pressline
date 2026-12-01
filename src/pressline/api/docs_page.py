"""``/docs``: a server-rendered API reference generated from the OpenAPI schema.

FastAPI's Swagger UI and ReDoc pages load their JavaScript and CSS from a
CDN, which the project rules forbid at runtime and the Content Security
Policy would block anyway. Instead, ``/docs`` lists every operation (method,
path, summary, description) as plain HTML without any script, and links to
the machine-readable schema at ``/api/v1/openapi.json``, which can be loaded
into any OpenAPI tool.
"""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

_METHODS: Final = ("get", "post", "put", "patch", "delete")

router = APIRouter(include_in_schema=False)


@router.get("/docs")
async def api_reference(request: Request) -> HTMLResponse:
    """Render the operation list of the application's OpenAPI schema."""
    schema = request.app.openapi()
    openapi_url = request.app.openapi_url or ""
    return HTMLResponse(render_reference(schema, openapi_url))


def render_reference(schema: Mapping[str, Any], openapi_url: str) -> str:
    """HTML for ``schema``: one section per tag, one entry per operation."""
    info = schema.get("info", {})
    sections: dict[str, list[str]] = {}
    for path, operations in schema.get("paths", {}).items():
        for method in _METHODS:
            operation = operations.get(method)
            if operation is None:
                continue
            tag = (operation.get("tags") or ["other"])[0]
            sections.setdefault(tag, []).append(_operation_html(method, path, operation))
    body = "".join(
        f"<section><h2>{escape(tag)}</h2>{''.join(items)}</section>"
        for tag, items in sections.items()
    )
    title = escape(f"{info.get('title', 'API')} {info.get('version', '')}".strip())
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{title}</title></head><body><main>"
        f"<h1>{title}</h1><p>{escape(info.get('description', ''))}</p>"
        f"<p>OpenAPI schema: <a href='{escape(openapi_url)}'>{escape(openapi_url)}</a></p>"
        f"{body}</main></body></html>"
    )


def _operation_html(method: str, path: str, operation: Mapping[str, Any]) -> str:
    summary = escape(operation.get("summary", ""))
    description = escape(operation.get("description", ""))
    return (
        f"<article><h3><code>{method.upper()} {escape(path)}</code></h3>"
        f"<p><strong>{summary}</strong></p><pre>{description}</pre></article>"
    )
