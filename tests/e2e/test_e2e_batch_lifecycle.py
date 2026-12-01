"""Journeys 3 and 4: batch lifecycle with electronic signature, and four-eyes."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect
from tests.e2e.helpers import ACCOUNTS, unique_batch_number
from tests.e2e.pages import BatchDetailPage, BatchListPage

pytestmark = pytest.mark.usefixtures("keep_press_running")


def complete_running_batch(page: Page) -> None:
    """PRESS01 can run one batch at a time: complete whatever is running."""
    running = BatchListPage(page).open(state="RUNNING")
    if running.links().count() > 0:
        running.links().first.click()
        BatchDetailPage(page).complete()


def run_batch_to_completion(page: Page, prefix: str) -> BatchDetailPage:
    """Create, start and complete a batch once its SPC baseline exists."""
    complete_running_batch(page)
    detail = BatchListPage(page).create(unique_batch_number(prefix))
    detail.start()
    detail.wait_for_control_charts()
    detail.complete()
    return detail


def test_batch_is_released_by_qa_with_reauthentication(operator: Page, qa: Page) -> None:
    batch = run_batch_to_completion(operator, "E2E-LIFE")
    batch_id = batch.batch_id()
    expect(batch.sign_unavailable).to_be_visible()
    # Release is blocked while HIGH alarms are open; a real operator would review them.
    batch.acknowledge_open_alarms("Reviewed during batch record review (E2E).")

    qa_view = BatchDetailPage(qa).open(batch_id)
    qa_view.sign(
        meaning="RELEASED",
        reason="All in-process controls within limits.",
        username="qa",
        password="not-the-password",
    )
    expect(qa_view.sign_error).to_contain_text("Signature refused")
    expect(qa_view.signatures).to_have_count(0)

    qa_view.sign(
        meaning="RELEASED",
        reason="All in-process controls within limits.",
        username="qa",
        password=ACCOUNTS["qa"],
    )

    expect(qa_view.flash).to_have_text("Batch RELEASED with your electronic signature.")
    expect(qa_view.state).to_have_attribute("data-state", "RELEASED")
    expect(qa_view.signatures).to_have_count(1)
    expect(qa_view.signatures.get_by_test_id("signature-meaning")).to_have_text("RELEASED")
    expect(qa_view.signatures.get_by_test_id("signature-signer")).to_contain_text(
        qa.get_by_test_id("current-user").inner_text()
    )


def test_operator_who_started_the_batch_cannot_release_it(operator: Page) -> None:
    """Four-eyes principle, end to end.

    Starting a batch needs role operator and signing needs role QA, so the UI
    never offers one account both actions: the operator sees no sign form, and
    a hand-crafted signature POST with a valid session and CSRF token is
    refused by the server. The underlying domain rule (the user who started a
    batch may not release it, whatever their roles) is unit-tested in
    ``tests/unit/domain`` and at service level in ``tests/integration/services``.
    """
    batch = run_batch_to_completion(operator, "E2E-4EYES")

    expect(batch.sign_unavailable).to_be_visible()
    expect(operator.get_by_test_id("sign-form")).to_have_count(0)
    status = batch.post_form(
        f"/batches/{batch.batch_id()}/sign",
        {
            "meaning": "RELEASED",
            "reason": "Trying to release my own batch.",
            "username": "operator",
            "password": ACCOUNTS["operator"],
        },
    )

    assert status == 403
    batch.page.reload()
    expect(batch.state).to_have_attribute("data-state", "COMPLETED")
    expect(batch.signatures).to_have_count(0)
