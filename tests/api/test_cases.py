"""What the exceptions and control screens read, tested without services."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from temporalio.client import Client

from bap.contracts import PostingState
from bap.db.store import Database, Event
from bap.risk.calibrate import Certificate, Step, Stop
from bap.workflow import worker
from bap.workflow.documents import Documents
from services.api import models, views
from services.api.app import create_app, dial_stops
from services.api.context import Context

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


class Events(Database):
    def __init__(self) -> None:
        super().__init__("postgresql://unused")
        self.recorded: list[Event] = []

    async def record(self, event: Event) -> None:
        self.recorded.append(event)


async def take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, found: views.Row, held: bool, user: str
) -> tuple[httpx.Response, Events]:
    database = Events()

    async def summary(dsn: str, prefix: str, document: str) -> views.Row:
        return found

    monkeypatch.setattr(views, "summary", summary)
    unused = Path("unused")
    context = Context(
        database=database,
        documents=Documents(tmp_path),
        temporal=await Client.connect("127.0.0.1:1", lazy=True),
        task_queue="",
        erp_url="",
        calibration=unused,
        page_cache=unused,
    )
    app = create_app(replace(context))
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as api:
        response = await api.put(
            f"/api/invoices/{DOCUMENT}/holder", json={"held": held}, headers={"X-User": user}
        )
    return response, database


@pytest.mark.parametrize(
    ("holder", "held", "action"), [(None, True, "taken"), ("Anna", False, "given back")]
)
async def test_a_case_is_taken_and_given_back_in_the_audit_trail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, holder: str | None, held: bool, action: str
) -> None:
    response, database = await take(tmp_path, monkeypatch, row(holder=holder), held, "Anna")

    assert response.status_code == 204
    assert [(e.actor, e.action, e.workflow_id) for e in database.recorded] == [
        ("Anna", action, DOCUMENT)
    ]


@pytest.mark.parametrize("held", [True, False])
async def test_a_case_that_another_person_has_stays_with_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    response, database = await take(tmp_path, monkeypatch, row(holder="Anna"), held, "Claire")

    assert (response.status_code, response.json()) == (409, {"detail": "Anna has this case"})
    assert database.recorded == []


async def test_a_posted_invoice_is_no_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = row(phase=models.Phase.POSTED)

    response, database = await take(tmp_path, monkeypatch, found, True, "Claire")

    assert response.status_code == 409
    assert database.recorded == []
