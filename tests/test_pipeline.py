"""The workflow steps and the evaluation judge the same invoices in the same way.

The page of the generator stands in for a model's reading, so the test needs no recorded run.
Every third invoice loses its order numbers, so that the order search runs too.
"""

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from temporalio.testing import ActivityEnvironment

from bap.contracts import (
    CheckName,
    CheckStatus,
    FileFormat,
    InvoiceDoc,
    OrderLink,
    Records,
)
from bap.db import DEFAULT_DSN
from bap.db.store import Database
from bap.eval import data
from bap.eval.arms import cached_words
from bap.extract.arms import PageReading
from bap.pipeline import (
    Judgement,
    LiveSteps,
    approves,
    assess,
    books_of,
    by_set_search,
    read_invoice,
    unlinked,
)
from bap.risk.calibrate import THRESHOLDS
from bap.workflow import posting
from bap.workflow.activities import ReadingActivities
from bap.workflow.documents import Documents
from bap.workflow.models import InvoiceInput
from bap.workflow.posting import build_request
from tests.test_policy_agreement import as_read

sys.path.append(str(Path(__file__).parent / "erp"))
from erp_harness import Erp


class Recorded:
    """An extraction arm that answers from a table of readings by file."""

    def __init__(self, docs: dict[bytes, InvoiceDoc]) -> None:
        self.docs = docs

    def extract(self, content: bytes) -> PageReading:
        return PageReading(self.docs[content], "ok")


def page_of(position: int, item: data.Item) -> InvoiceDoc | None:
    page = as_read(item.history).page
    if page is None or position % 3:
        return page
    lines = tuple(
        line.model_copy(update={"order_reference": InvoiceDoc().number}) for line in page.lines
    )
    return page.model_copy(update={"order_references": (), "lines": lines})


@pytest.fixture
def erp(tmp_path: Path) -> Iterator[Erp]:
    server = Erp(tmp_path)
    server.start()
    yield server
    server.kill()
    server.http.close()


def dev_invoices(count: int) -> list[data.Item]:
    """The first invoices of dev as this machine draws them. ``data.dataset`` compares each file
    with the manifest, and some scans come out with other bytes on x86-64 than on arm64."""
    items: list[data.Item] = []
    for position in range(count):
        seed = data.DEV_FIRST_SEED + position
        (history,) = data.histories("dev", seed, position, data.SIZES["dev"])
        content = data.rendered(history)
        items.append(data.Item(history, content, data.sha256(content)))
    return items


async def test_workflow_steps_and_evaluation_give_the_same_checks(erp: Erp, tmp_path: Path) -> None:
    items = dev_invoices(40)
    pages = {item.content: page_of(i, item) for i, item in enumerate(items)}
    documents = Documents(tmp_path / "documents")
    searched: list[str] = []

    def search(doc: InvoiceDoc, records: Records) -> OrderLink | None:
        searched.append(str(doc.number.value))
        return by_set_search(doc, records)

    steps = LiveSteps(
        documents,
        erp.url,
        Recorded({k: v for k, v in pages.items() if v is not None}),
        words=cached_words,
        find_orders=search,
    )
    activities = ReadingActivities(Database(DEFAULT_DSN), steps, documents, erp.url)
    run = ActivityEnvironment().run
    linked = 0
    for item in items:
        history = item.history
        erp.http.post("/admin/reset").raise_for_status()
        erp.load(history.records)
        invoice = InvoiceInput(
            document=documents.put(item.content), received_on=history.received_on
        )
        xml = await run(activities.parse, invoice)
        page = await run(activities.extract, invoice)
        reading = await run(activities.verify, invoice, xml, page)
        searched.clear()
        matched = await run(activities.match, invoice, reading)
        unsearched = await steps.run_checks(
            invoice.document, reading, history.records, history.received_on, None
        )
        assert len(searched) == unlinked(unsearched), history.history_id

        offline = read_invoice(
            item.content, pages[item.content], history.records, words=cached_words
        )
        judged = assess(offline, history.records, history.received_on)

        assert reading.bindings == offline.bindings, history.history_id
        assert matched.checks == judged.checks, history.history_id
        assert matched.link == judged.link, history.history_id
        assert matched.values.model_dump() == judged.values.model_dump(exclude={"orders"})
        linked += matched.link is not None
        for _ in range(2):  # as for the decision and again before the dispatch
            again = await steps.run_checks(
                invoice.document, reading, history.records, history.received_on, matched.link
            )
            assert [(c.name, c.status) for c in again] == [
                (c.name, c.status) for c in matched.checks
            ], history.history_id
    assert linked
    formats = {item.history.file_format for item in items}
    assert formats == set(FileFormat)


def test_a_ubl_file_has_no_page_to_verify() -> None:
    item = next(i for i in data.dataset("dev") if i.history.file_format is FileFormat.UBL)
    history = item.history
    reading = read_invoice(item.content, None, history.records, words=cached_words)
    judged = assess(reading, history.records, history.received_on)
    status = {c.name: c.status for c in judged.checks}

    assert reading.page is None
    assert reading.bindings == ()
    assert status[CheckName.BINDING] is CheckStatus.NOT_APPLICABLE
    assert status[CheckName.XML_MATCHES_PAGE] is CheckStatus.NOT_APPLICABLE


def approvable() -> tuple[data.Item, Judgement]:
    """The first invoice of dev with a page that nothing holds."""
    for item in data.dataset("dev"):
        history = item.history
        if history.page is None:
            continue
        reading = as_read(history)
        judged = assess(reading, history.records, history.received_on)
        if approves(judged, 0):
            return item, judged
    raise AssertionError("no invoice of dev passes")


def test_the_judgement_carries_the_request_that_would_be_posted() -> None:
    item, judged = approvable()
    history = item.history
    doc = history.xml or history.page
    assert doc is not None

    books = books_of(history.records, doc)
    assert judged.request == build_request(judged.values, doc, judged.link, books)
    assert judged.unbooked == ()


def test_a_line_that_the_allocation_drops_holds_the_invoice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item, judged = approvable()
    history = item.history
    monkeypatch.setattr(posting, "allocate", lambda *_: ())
    reading = as_read(history)

    dropped = assess(reading, history.records, history.received_on)

    assert dropped.checks == judged.checks
    assert dropped.unbooked
    assert not approves(dropped, max(THRESHOLDS))
