"""What the exceptions and control screens read, tested without services."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from bap.contracts import CheckName, PostingState
from bap.risk.calibrate import Certificate, Step, Stop
from bap.workflow import worker
from services.api import models, views
from services.api.app import dial_stops

DOCUMENT = "a" * 64
ASKED = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)


def row(**changes: object) -> views.Row:
    values: dict[str, object] = {
        "seq": 1,
        "document": DOCUMENT,
        "file_name": "f.pdf",
        "supplier": "S",
        "number": "1",
        "total": Decimal("12.00"),
        "currency": "EUR",
        "received_on": date(2026, 12, 19),
        "received_at": ASKED - timedelta(days=1),
        "reference": None,
        "phase": models.Phase.HELD,
        "reason": "held",
        "question": None,
        "decided": None,
        "since": ASKED,
        "posting_state": None,
        "holder": None,
        "approved_by": None,
    }
    return views.Row.model_validate(values | changes)


def test_the_summary_says_since_when_who_and_how_the_posting_stands() -> None:
    summary = row(posting_state=PostingState.REJECTED, holder="Anna").summary()

    assert summary.since == ASKED
    assert summary.posting_state is PostingState.REJECTED
    assert summary.holder == "Anna"


def certificate(alpha: str, threshold: int | None) -> Certificate:
    steps = tuple(
        Step(threshold=t, approvals=a, losses=0, p_value=0.0, certified=True)
        for t, a in ((0, 640), (1, 777), (2, 785))
    )
    stop = Stop(alpha=Decimal(alpha), delta=Decimal("0.01"))
    return Certificate(stop=stop, start=0, threshold=threshold, steps=steps, sample_size=1000)


def test_the_dial_says_what_share_of_the_calibration_sample_goes_through() -> None:
    certification = worker.Certification((certificate("0.01", 1), certificate("0.02", None)))

    first, second, third = dial_stops(certification)

    assert (first.share, first.sample_size) == (Decimal("0.777"), 1000)
    assert (second.available, second.share) == (False, None)
    assert (third.available, third.share) == (False, None)


@pytest.mark.parametrize(("status", "held_by"), [("failed", CheckName.PRICE), ("confirmed", None)])
def test_the_summary_names_the_check_that_holds_a_waiting_invoice(
    status: str, held_by: CheckName | None
) -> None:
    checks = [{"name": "price", "status": status, "reason": "too dear"}]
    found = row(
        phase=models.Phase.AWAITING_REVIEW,
        reason="the checks hold the invoice",
        question={"kind": "review", "checks": checks},
        decided={"decision": {"threshold": 3}},
    )

    assert found.summary().held_by == held_by


def test_a_repeat_is_said_to_be_one_before_what_follows_from_it() -> None:
    checks = [
        {"name": "quantity", "status": "failed", "reason": "billed twice"},
        {"name": "no_duplicate", "status": "failed", "reason": "already registered"},
    ]
    found = row(
        phase=models.Phase.AWAITING_REVIEW,
        reason="the checks hold the invoice",
        question={"kind": "review", "checks": checks},
        decided={"decision": {"threshold": 3}},
    ).summary()

    assert (found.held_by, found.reason) == (CheckName.NO_DUPLICATE, "already registered")
