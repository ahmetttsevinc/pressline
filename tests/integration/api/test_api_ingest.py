"""REST push with an API key and CSV upload into a batch."""

from __future__ import annotations

import hashlib

import httpx
import pytest
from tests.integration.api.api_helpers import (
    PROBLEM_JSON,
    SIMULATOR_URL,
    AppFactory,
    ManualMonotonic,
    World,
    as_json,
    csrf,
    login,
    revolution,
    serving,
)
from tests.integration.services.service_helpers import audit_entries

from pressline.adapters.csv_source import records_to_csv
from pressline.api.state import AppState
from pressline.audit.service import AuditAction
from pressline.config import WebSettings
from pressline.domain.models import Batch, SignatureMeaning
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

PUSH_URL = "/api/v1/ingest/revolutions"
CSV_URL = "/api/v1/ingest/csv"


@pytest.fixture
async def api_key(app_state: AppState, world: World) -> str:
    created = await app_state.services.api_keys.create(world.people.admin, "line gateway")
    return created.plaintext


@pytest.fixture
async def planned_batch(app_state: AppState, world: World) -> Batch:
    return await app_state.services.batches.create(
        world.people.operator,
        batch_number="B-CSV",
        product_id=world.product.id,
        machine_id=world.machine.id,
        planned_quantity=1000,
    )


async def test_api_key_ingest_rejected_without_key(
    client: httpx.AsyncClient, app_state: AppState, world: World
) -> None:
    response = await client.post(PUSH_URL, json=as_json(revolution(1)))

    assert response.status_code == 401
    assert response.headers["content-type"] == PROBLEM_JSON
    assert "X-API-Key" in response.json()["detail"]
    machine = await app_state.services.machines.get_by_code("PRESS01")
    assert machine.last_revolution_id is None


async def test_invalid_api_key_is_rejected_even_with_a_session(
    client: httpx.AsyncClient, world: World
) -> None:
    await login(client, "admin")

    response = await client.post(
        PUSH_URL, json=as_json(revolution(1)), headers={"X-API-Key": "plk_00000000_nope"}
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "invalid or revoked API key"


async def test_pushed_revolution_is_ingested_and_duplicates_are_reported(
    client: httpx.AsyncClient, api_key: str
) -> None:
    headers = {"X-API-Key": api_key}

    first = await client.post(PUSH_URL, json=as_json(revolution(1)), headers=headers)
    again = await client.post(PUSH_URL, json=as_json(revolution(1)), headers=headers)

    assert first.status_code == 200
    assert first.json()["summary"] == {"accepted": 1, "duplicates": 0, "rejected": 0}
    assert first.json()["results"][0]["status"] == "accepted"
    assert first.json()["results"][0]["duplicate"] is False
    assert again.status_code == 200
    assert again.json()["results"][0]["duplicate"] is True
    assert again.json()["results"][0]["status"] == "duplicate"


async def test_rejected_revolutions_are_reported_per_item(
    client: httpx.AsyncClient, api_key: str
) -> None:
    payload = [as_json(revolution(1)), as_json(revolution(2, stations=35))]

    response = await client.post(PUSH_URL, json=payload, headers={"X-API-Key": api_key})

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"accepted": 1, "duplicates": 0, "rejected": 1}
    assert [r["status"] for r in body["results"]] == ["accepted", "rejected"]
    assert body["results"][1]["reason"] == "expected 36 station measurements, got 35"


async def test_malformed_payloads_are_validation_problems(
    client: httpx.AsyncClient, api_key: str
) -> None:
    headers = {"X-API-Key": api_key}
    negative = as_json(revolution(1))
    negative["measurements"][0]["weight_mg"] = -1

    bad_value = await client.post(PUSH_URL, json=negative, headers=headers)
    too_many = await client.post(
        PUSH_URL, json=[as_json(revolution(i)) for i in range(1, 102)], headers=headers
    )

    assert bad_value.status_code == 422
    assert bad_value.json()["type"] == "urn:pressline:problem:request-validation"
    assert too_many.status_code == 422


async def test_oversized_request_body_is_rejected_with_413(
    client: httpx.AsyncClient, api_key: str
) -> None:
    response = await client.post(
        PUSH_URL,
        content=b"[" + b" " * (3 * 1024 * 1024) + b"]",
        headers={"X-API-Key": api_key, "content-type": "application/json"},
    )

    assert response.status_code == 413
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["type"] == "urn:pressline:problem:content-too-large"


async def upload(
    client: httpx.AsyncClient, token: str, batch_id: int, content: str, name: str = "history.csv"
) -> httpx.Response:
    return await client.post(
        CSV_URL,
        data={"batch_id": str(batch_id)},
        files={"file": (name, content.encode(), "text/csv")},
        headers=csrf(token),
    )


async def test_csv_upload_imports_into_the_batch_and_is_audited(
    client: httpx.AsyncClient,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    planned_batch: Batch,
) -> None:
    rows = records_to_csv([revolution(1), revolution(2), revolution(3)]).splitlines()
    bad_line = rows[40].split(",")  # line 41 of the file: a tablet of revolution 2
    bad_line[-1] = "-5.0"  # weight_mg
    rows[40] = ",".join(bad_line)
    content = "\n".join(rows) + "\n"
    token = await login(client, "operator")

    response = await upload(client, token, planned_batch.id, content, name="../../etc/x.csv")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_id"] == planned_batch.id
    assert body["file_name"] == "x.csv"
    assert body["sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert body["report"]["rows_total"] == 3 * 36
    assert body["report"]["rows_rejected"] == 36
    assert body["report"]["revolutions_rejected"] == 1
    assert body["report"]["errors"][0]["line_number"] == 41
    assert body["pipeline"] == {"accepted": 2, "duplicates": 0, "rejected": 0}
    entry = (await audit_entries(uow_factory))[-1]
    assert entry.action == AuditAction.CSV_IMPORTED
    assert entry.entity_id == str(planned_batch.id)
    assert entry.payload["sha256"] == body["sha256"]
    assert entry.payload["revolutions_accepted"] == 2
    assert entry.payload["revolutions_rejected"] == 1


async def test_csv_upload_rules(
    client: httpx.AsyncClient,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    planned_batch: Batch,
    rate_clock: ManualMonotonic,
) -> None:
    content = records_to_csv([revolution(1)])
    qa_token = await login(client, "qa")
    by_qa = await upload(client, qa_token, planned_batch.id, content)
    token = await login(client, "operator")

    unknown_batch = await upload(client, token, 999999, content)
    bad_header = await upload(client, token, planned_batch.id, "a,b,c\n1,2,3\n")
    rate_clock.advance(60)  # every attempt counts against the upload limit of 3 per minute
    without_csrf = await client.post(
        CSV_URL, data={"batch_id": str(planned_batch.id)}, files={"file": ("x.csv", b"")}
    )
    without_batch = await client.post(
        CSV_URL, files={"file": ("x.csv", content.encode())}, headers=csrf(token)
    )

    assert by_qa.status_code == 403
    assert unknown_batch.status_code == 404
    assert bad_header.status_code == 422
    assert bad_header.json()["type"] == "urn:pressline:problem:invalid-csv"
    assert without_csrf.status_code == 403
    assert without_batch.status_code == 422
    assert AuditAction.CSV_IMPORTED not in {e.action for e in await audit_entries(uow_factory)}


async def test_csv_upload_into_a_decided_batch_is_a_conflict(
    client: httpx.AsyncClient, app_state: AppState, world: World, planned_batch: Batch
) -> None:
    services = app_state.services
    await services.batches.start(world.people.operator, planned_batch.id)
    await services.batches.complete(world.people.operator, planned_batch.id)
    await services.signatures.sign_batch(
        session_user=world.people.qa,
        username="qa",
        password="qa-pass-1",
        batch_id=planned_batch.id,
        meaning=SignatureMeaning.REJECTED,
        reason="Rejected for the test of decided batches.",
    )
    token = await login(client, "operator")

    response = await upload(client, token, planned_batch.id, records_to_csv([revolution(1)]))

    assert response.status_code == 409
    assert "decided batch" in response.json()["detail"]


async def test_csv_upload_size_limit(make_app: AppFactory, planned_batch: Batch) -> None:
    app = make_app(web=WebSettings(simulator_control_url=SIMULATOR_URL, max_upload_bytes=2000))
    content = records_to_csv([revolution(1)])
    assert len(content) > 2000
    async with serving(app) as client:
        token = await login(client, "operator")
        response = await upload(client, token, planned_batch.id, content)

    assert response.status_code == 413
    assert response.json()["type"] == "urn:pressline:problem:content-too-large"


async def test_csv_upload_is_rate_limited(client: httpx.AsyncClient, planned_batch: Batch) -> None:
    token = await login(client, "operator")
    content = records_to_csv([revolution(1)])

    statuses = [
        (await upload(client, token, planned_batch.id, content)).status_code for _ in range(4)
    ]

    assert statuses == [200, 200, 200, 429]
