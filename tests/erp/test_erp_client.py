"""The typed client: every record type there and back, and writes that are sent once."""

from collections.abc import AsyncIterator
from datetime import date

import pytest
from erp_harness import Erp, posting, world

from bap.contracts import RegisteredInvoice
from bap.erp_client import (
    DayNotClosed,
    ErpClient,
    PostingOutcomeUnknown,
    PostingRejected,
)


@pytest.fixture
async def client(erp: Erp) -> AsyncIterator[ErpClient]:
    async with ErpClient(erp.url, timeout=0.5) as client:
        yield client


async def test_client_reads_back_every_record_it_loaded(erp: Erp, client: ErpClient) -> None:
    records = world()
    erp.load(records)

    assert await client.buyer() == records.buyer
    assert await client.supplier("F001") == records.suppliers[0]
    assert await client.supplier("F999") is None
    assert await client.catalogue("F001") == records.catalogue
    assert await client.orders("F001") == records.orders
    assert await client.receipts("CDE-1") == records.receipts
    assert await client.receipts("CDE-2") == ()
    assert await client.invoices("F001") == records.invoices


async def test_client_follows_every_page(erp: Erp, client: ErpClient) -> None:
    records = world()
    entry = records.catalogue[0]
    many = tuple(entry.model_copy(update={"article": f"A{i:03}"}) for i in range(120))
    erp.load(records.model_copy(update={"catalogue": many}))
    assert await client.catalogue("F001") == many


async def test_posting_appears_in_search_journal_and_registered_invoices(
    erp: Erp, client: ErpClient
) -> None:
    erp.load(world())
    request = posting("BAP réf & 1")
    number = await client.post(request)

    (found,) = await client.search(request.reference)
    assert found.entry_id == number
    assert found.model_dump(exclude={"entry_id", "day"}) == request.model_dump(
        exclude={"business_key"}
    )
    assert (await client.invoices("F001"))[-1] == RegisteredInvoice(
        number=request.invoice_number,
        supplier_id="F001",
        issue_date=request.issue_date,
        total_gross=request.total_gross.amount,
        lines=request.lines,
    )
    with pytest.raises(DayNotClosed):
        await client.journal(found.day)
    day: date = erp.close_day()
    assert await client.journal(day) == (found,)


async def test_late_commit_shows_its_lines_only_once_committed(erp: Erp, client: ErpClient) -> None:
    erp.fault("R", "late_commit", 3600)
    with pytest.raises(PostingOutcomeUnknown):
        await client.post(posting("R"))
    assert await client.invoices("F001") == ()
    erp.close_day()
    (invoice,) = await client.invoices("F001")
    assert invoice.lines == posting("R").lines


async def test_mixed_currencies_are_not_sent(erp: Erp, client: ErpClient) -> None:
    request = posting("R")
    mixed = request.model_copy(
        update={"total_vat": request.total_vat.model_copy(update={"currency": "CHF"})}
    )
    with pytest.raises(ValueError, match="one currency"):
        await client.post(mixed)
    assert erp.requests("POST", "/api/ecritures") == 0


async def test_rejection_carries_the_business_reason(erp: Erp, client: ErpClient) -> None:
    erp.fault("R", "reject")
    with pytest.raises(PostingRejected, match="blocked"):
        await client.post(posting("R"))


@pytest.mark.parametrize(
    "kind",
    [
        "drop_response",
        "late_commit",
        "lost_request",
        "error_500_before",
        "error_500_after",
        "timeout",
        "timeout_no_commit",
        "reject",
    ],
)
async def test_client_never_retries_a_write(erp: Erp, client: ErpClient, kind: str) -> None:
    erp.fault("R", kind, 1.0)
    expected = PostingRejected if kind == "reject" else PostingOutcomeUnknown
    with pytest.raises(expected):
        await client.post(posting("R"))
    assert erp.requests("POST", "/api/ecritures") == 1


async def test_unreachable_erp_is_an_unknown_outcome(erp: Erp, client: ErpClient) -> None:
    erp.kill()
    with pytest.raises(PostingOutcomeUnknown):
        await client.post(posting("R"))
