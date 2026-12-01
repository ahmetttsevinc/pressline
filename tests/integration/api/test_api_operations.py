"""Health, readiness, version, docs, security headers and the generic error handling."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.api.api_helpers import PROBLEM_JSON, AppFactory, World, serving

from pressline.config import DatabaseSettings
from pressline.persistence.migrations import alembic_config

UNKNOWN_REVISION = "f00dfeedbeef"


@asynccontextmanager
async def database_revision(
    engine: AsyncEngine, alembic_ini: Path, revision: str | None
) -> AsyncIterator[None]:
    """Pretend the database is at ``revision`` (``None``: not migrated) and restore head after."""
    head = ScriptDirectory.from_config(alembic_config(alembic_ini)).get_current_head()
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM alembic_version"))
        if revision is not None:
            await connection.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:r)"), {"r": revision}
            )
    try:
        yield
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM alembic_version"))
            await connection.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:r)"), {"r": head}
            )


async def test_healthz_and_version_are_public(client: httpx.AsyncClient) -> None:
    health = await client.get("/healthz")
    version = await client.get("/version")

    assert health.json() == {"status": "ok"}
    assert version.json() == {
        "version": "1.2.3",
        "git_sha": "abc1234",
        "built_at": "2026-12-01T00:00:00Z",
    }


async def test_readyz_when_database_is_at_head(client: httpx.AsyncClient) -> None:
    response = await client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok", "migrations": "at_head"}


async def test_readyz_accepts_a_revision_from_a_newer_image(
    client: httpx.AsyncClient, engine: AsyncEngine, alembic_ini: Path
) -> None:
    async with database_revision(engine, alembic_ini, UNKNOWN_REVISION):
        response = await client.get("/readyz")

    assert response.status_code == 200
    assert response.json()["migrations"] == "unknown_revision"


async def test_readyz_fails_while_migrations_are_missing(
    client: httpx.AsyncClient, engine: AsyncEngine, alembic_ini: Path
) -> None:
    async with database_revision(engine, alembic_ini, None):
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["migrations"] == "behind"


async def test_readyz_fails_when_the_database_is_unreachable(
    make_app: AppFactory, database_settings: DatabaseSettings
) -> None:
    unreachable = database_settings.model_copy(
        update={"url": "postgresql+asyncpg://pressline:pressline@127.0.0.1:9/pressline"}
    )
    async with serving(make_app(database=unreachable)) as client:
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"
    assert response.json()["type"] == "urn:pressline:problem:not-ready"


async def test_every_response_carries_the_security_headers(
    client: httpx.AsyncClient, world: World
) -> None:
    for response in (
        await client.get("/healthz"),
        await client.get("/api/v1/batches"),  # a 401 problem
        await client.get("/no-such-page"),
    ):
        csp = response.headers["content-security-policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "'unsafe-inline'" not in csp
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "same-origin"
        assert response.headers["cache-control"] == "no-store"
        assert "strict-transport-security" not in response.headers


async def test_request_id_is_generated_or_echoed(client: httpx.AsyncClient) -> None:
    generated = await client.get("/healthz")
    echoed = await client.get("/healthz", headers={"X-Request-ID": "trace-42.a_b"})
    replaced = await client.get("/healthz", headers={"X-Request-ID": "bad id\x7f"})

    assert len(generated.headers["x-request-id"]) == 32
    assert echoed.headers["x-request-id"] == "trace-42.a_b"
    assert replaced.headers["x-request-id"] != "bad id\x7f"


async def test_unknown_routes_and_methods_are_problems(client: httpx.AsyncClient) -> None:
    missing = await client.get("/api/v1/nothing-here")
    wrong_method = await client.delete("/healthz")

    assert missing.status_code == 404
    assert missing.headers["content-type"] == PROBLEM_JSON
    assert missing.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": 404,
        "detail": "Not Found",
        "instance": "/api/v1/nothing-here",
    }
    assert wrong_method.status_code == 405
    assert wrong_method.headers["content-type"] == PROBLEM_JSON


async def test_unexpected_errors_are_500_problems_that_leak_nothing(app: FastAPI) -> None:
    async def explode() -> None:
        raise RuntimeError("database password is hunter2")

    app.add_api_route("/api/v1/explode", explode)
    async with serving(app) as client:
        response = await client.get("/api/v1/explode")

    assert response.status_code == 500
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == "urn:pressline:problem:internal-error"
    assert "hunter2" not in response.text
    assert "RuntimeError" not in response.text
    assert response.headers["x-request-id"]
    assert response.headers["content-security-policy"]


async def test_openapi_schema_and_cdn_free_docs_page(client: httpx.AsyncClient) -> None:
    schema = await client.get("/api/v1/openapi.json")
    docs = await client.get("/docs")

    assert "/api/v1/batches/{batch_id}/signatures" in schema.json()["paths"]
    assert docs.status_code == 200
    assert docs.headers["content-type"].startswith("text/html")
    assert "POST /api/v1/batches/{batch_id}/signatures" in docs.text
    assert "<script" not in docs.text
    assert "cdn" not in docs.text.lower()
    assert (await client.get("/redoc")).status_code == 404
