"""HTTP-level smoke checks: health, version and security headers."""

from __future__ import annotations

import os

import httpx


def test_liveness(http: httpx.Client) -> None:
    response = http.get("/healthz")

    assert response.status_code == 200


def test_readiness(http: httpx.Client) -> None:
    response = http.get("/readyz")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_version_reports_build(http: httpx.Client) -> None:
    response = http.get("/version")

    assert response.status_code == 200
    body = response.json()
    assert set(body) >= {"version", "git_sha", "built_at"}
    expected_sha = os.environ.get("EXPECTED_GIT_SHA")
    if expected_sha:
        assert body["git_sha"] == expected_sha


def test_security_headers_on_login_page(http: httpx.Client) -> None:
    response = http.get("/login", headers={"Accept": "text/html"})

    assert response.status_code == 200
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "referrer-policy" in response.headers


def test_api_requires_login(http: httpx.Client) -> None:
    response = http.get("/api/v1/batches")

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/problem+json")
