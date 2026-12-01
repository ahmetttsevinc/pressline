"""``/ws/live``: handshake rules, heartbeat and the full NOTIFY path to a client.

Starlette's ``TestClient`` runs the application (and its lifespan) on its own
event loop in a background thread; these tests are therefore synchronous and
reach into that loop with ``client.portal``.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient, WebSocketTestSession
from starlette.websockets import WebSocketDisconnect
from tests.integration.api.api_helpers import BASE_URL, AppFactory, World, revolution
from tests.integration.services.service_helpers import PASSWORDS

from pressline.api.state import STATE_ATTRIBUTE, AppState
from pressline.ingest.pipeline import IngestStatus

LIVE_URL = "/ws/live?machine=PRESS01"
ORIGIN = {"Origin": BASE_URL}


@pytest.fixture
def test_client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=BASE_URL) as client:
        yield client


def log_in(client: TestClient, username: str) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"username": username, "password": PASSWORDS[username]}
    )
    assert response.status_code == 200, response.text


def running_state(app: FastAPI) -> AppState:
    state = getattr(app.state, STATE_ATTRIBUTE)
    assert isinstance(state, AppState)
    return state


def next_message(ws: WebSocketTestSession, message_type: str, limit: int = 50) -> dict[str, Any]:
    """Receive until a message of ``message_type`` arrives (heartbeats come every 0.2 s)."""
    for _ in range(limit):
        message: dict[str, Any] = ws.receive_json()
        if message["type"] == message_type:
            return message
    raise AssertionError(f"no {message_type!r} message within {limit} messages")


def close_code(client: TestClient, url: str, headers: dict[str, str]) -> int:
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect(url, headers=headers) as ws,
    ):
        ws.receive_json()  # only reached if the handshake was wrongly accepted
    return closed.value.code


def test_live_feed_requires_a_logged_in_session(test_client: TestClient, world: World) -> None:
    assert close_code(test_client, LIVE_URL, ORIGIN) == 1008


def test_live_feed_rejects_foreign_or_missing_origins(
    test_client: TestClient, world: World
) -> None:
    log_in(test_client, "operator")

    assert close_code(test_client, LIVE_URL, {"Origin": "https://evil.example"}) == 1008
    assert close_code(test_client, LIVE_URL, {}) == 1008
    assert close_code(test_client, "/ws/live?machine=a%20b", ORIGIN) == 1008


def test_live_feed_accepts_the_public_url_origin(make_app: AppFactory, world: World) -> None:
    app = make_app(public_url="https://pressline.example")
    with TestClient(app, base_url=BASE_URL) as client:
        log_in(client, "qa")
        with client.websocket_connect(
            LIVE_URL, headers={"Origin": "https://pressline.example"}
        ) as ws:
            heartbeat = next_message(ws, "heartbeat")

    assert heartbeat == {"type": "heartbeat", "ts": "2026-03-02T08:00:00+00:00"}


def test_revolution_summary_travels_from_pipeline_to_websocket_client(
    app: FastAPI, test_client: TestClient, world: World
) -> None:
    log_in(test_client, "operator")
    state = running_state(app)
    deadline = time.monotonic() + 10
    while not state.listener.is_connected:
        assert time.monotonic() < deadline, "the LISTEN connection did not come up"
        time.sleep(0.05)

    with test_client.websocket_connect(LIVE_URL, headers=ORIGIN) as ws:
        next_message(ws, "heartbeat")  # the client is subscribed and served
        assert test_client.portal is not None
        result = test_client.portal.call(state.pipeline.process, revolution(41))
        summary = next_message(ws, "revolution")

    assert result.status is IngestStatus.ACCEPTED
    assert summary["machine_code"] == "PRESS01"
    assert summary["revolution_id"] == 41
    assert len(summary["main_force_kn"]) == 36
    assert summary["mean_weight_mg"] == pytest.approx(500.0, abs=1.0)
    assert state.hub.client_count == 0
