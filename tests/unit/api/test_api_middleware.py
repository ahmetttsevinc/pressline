"""The middleware stack on a minimal application (no database needed)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

from pressline.api.middleware import (
    DEFAULT_MAX_BODY_BYTES,
    MULTIPART_OVERHEAD_BYTES,
    install_middleware,
)
from pressline.api.problems import install_problem_handlers
from pressline.config import Settings, WebSettings

MAX_UPLOAD = 1000


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI()
    install_problem_handlers(app)
    install_middleware(app, Settings(web=WebSettings(max_upload_bytes=MAX_UPLOAD)))

    @app.post("/echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"size": len(await request.body())}

    @app.get("/static/app.css")
    async def stylesheet() -> PlainTextResponse:
        return PlainTextResponse("body {}")

    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def chunks(total: int, size: int = 64 * 1024) -> AsyncIterator[bytes]:
    sent = 0
    while sent < total:
        yield b"x" * min(size, total - sent)
        sent += size


async def test_small_bodies_pass(client: httpx.AsyncClient) -> None:
    response = await client.post("/echo", content=b"hello")

    assert response.json() == {"size": 5}


async def test_streamed_body_is_cut_off_at_the_limit(client: httpx.AsyncClient) -> None:
    response = await client.post("/echo", content=chunks(DEFAULT_MAX_BODY_BYTES + 1))

    assert response.status_code == 413
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["x-request-id"]


@pytest.mark.parametrize(
    ("content_type", "limit"),
    [
        ("application/json", DEFAULT_MAX_BODY_BYTES),
        ("multipart/form-data; boundary=x", MAX_UPLOAD + MULTIPART_OVERHEAD_BYTES),
    ],
)
async def test_declared_oversize_is_rejected_before_reading(
    client: httpx.AsyncClient, content_type: str, limit: int
) -> None:
    response = await client.post(
        "/echo", content=b"x" * (limit + 1), headers={"content-type": content_type}
    )
    within = await client.post(
        "/echo", content=b"x" * limit, headers={"content-type": content_type}
    )

    assert response.status_code == 413
    assert response.json()["detail"] == f"the request body exceeds the limit of {limit} bytes"
    assert response.headers["content-security-policy"]
    assert within.json() == {"size": limit}


async def test_static_assets_may_be_cached(client: httpx.AsyncClient) -> None:
    asset = await client.get("/static/app.css")
    api = await client.post("/echo", content=b"")

    assert "cache-control" not in asset.headers
    assert api.headers["cache-control"] == "no-store"
    assert asset.headers["x-content-type-options"] == "nosniff"
