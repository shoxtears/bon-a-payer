"""What a later delivery, a cancellation or a late activity finds. From the fourth review."""

import asyncio
import dataclasses
from datetime import date
from decimal import Decimal

import pytest
from psycopg import AsyncConnection
from temporalio.client import WorkflowExecutionStatus, WorkflowFailureError
from test_reservations import Invoice, bill, booked, books, load
from test_review_repairs import start_again
from workflow_harness import KEY, REFERENCE, Handle, System, capture, full_doc, invoice_doc

from bap.contracts import (
    Field,
    FinalState,
    Mode,
    PostingRequest,
    PostingState,
    RegisteredInvoice,
    RegisteredLine,
)
from bap.db.store import Database
from bap.erp_client import ErpClient
from bap.workflow.models import Attempt, LedgerEvidence, Phase, Release, Resolve, Values
from bap.workflow.posting import business_key, reference_for, values_of
from bap.workflow.probes import Point, Probe
from bap.workflow.workflow import InvoiceWorkflow

pytestmark = pytest.mark.services

MISREAD = "FA-2026-1O1"


def entries(system: System) -> list[dict[str, object]]:
    day = system.erp.close_day()
    return system.erp.http.get(f"/api/journal/{day.isoformat()}").json()["LIGNES"]


def today(system: System) -> date:
    return date.fromisoformat(system.erp.http.get("/api/societe").json()["JOUR_COMPTABLE"])


def switch_at(system: System, point: Point) -> Probe:
    """The kill switch comes on the first time ``point`` is passed."""
    done: list[bool] = []

    async def probe(name: str) -> None:
        if name == point and not done:
            done.append(True)
            await system.database.set_kill_switch(True, "test")

    return probe


async def correct_the_number(system: System, handle: Handle) -> None:
    await system.until(handle, Phase.AWAITING_REVIEW)
    await system.database.set_kill_switch(False, "test")
    review = await system.answer(handle, corrections=Values(number="FA-2026-101"))
    await handle.execute_update(InvoiceWorkflow.review, review)


async def test_a_file_posted_under_a_corrected_number_is_not_posted_again(system: System) -> None:
    system.judge_for_real()
    doc = full_doc(MISREAD, 100)
    system.erp.fault(REFERENCE, "late_commit", delay=3)
    await system.database.set_kill_switch(True, "test")
    async with system.worker():
        first = await system.start(system.invoice(doc=doc))
        await correct_the_number(system, first)
        await system.until(first, Phase.RECONCILING)
        await first.cancel()
        with pytest.raises(WorkflowFailureError):
            await first.result()
        assert await system.state() is PostingState.CONFIRMED

        # the same file is uploaded again
        second = await system.start(system.invoice(doc=doc), workflow_id=first.id)
        result = await second.result()

    assert result.state is FinalState.HELD
    assert "already in the ledger as number FA-2026-101, entry EC" in result.reason
    assert len(entries(system)) == 1


@pytest.mark.parametrize("state", [PostingState.VOID, PostingState.REJECTED])
async def test_a_new_run_asks_about_a_row_under_another_number(
    system: System, state: PostingState
) -> None:
    misread = business_key(values_of(invoice_doc(MISREAD), "F001"))
    if state is PostingState.REJECTED:
        system.erp.fault(reference_for(misread), "reject")

    async def stop(point: str) -> None:
        if state is PostingState.VOID and point == Point.DISPATCH_BEFORE:
            await system.database.set_kill_switch(True, "test")

    invoice = system.invoice(doc=invoice_doc(MISREAD))
    async with system.worker(stop):
        first = await system.start(invoice)
        await system.until(first, Phase.AWAITING_REVIEW)
        await first.terminate()
        assert await system.state(misread) is state
        sent = system.sent()

    await system.database.set_kill_switch(False, "test")
    system.invoice()  # the same file, now read with the right number
    async with system.worker():
        second = await start_again(system, first)
        status = await system.until(second, Phase.AWAITING_REVIEW)
        assert f"(number {MISREAD})" in status.detail
        assert system.sent() == sent

        await system.approve(second)
        assert (await second.result()).state is FinalState.POSTED
        if state is PostingState.VOID:
            await capture(second, "asked_about_another_number")

    assert system.sent() == sent + 1


async def test_an_erp_invoice_with_our_number_and_total_does_not_hide_our_row(
    system: System,
) -> None:
    """The ERP already holds FA-A over 14.40. Ours, same number and total, bills 100 more."""
    there = RegisteredInvoice(
        number="FA-A",
        supplier_id="F001",
        issue_date=date(2026, 11, 1),
        total_gross=Decimal("14.40"),
        lines=(
            RegisteredLine(
                order_number="CDE-A",
                article="VIS-8",
                quantity=Decimal(100),
                unit_price=Decimal("0.12"),
            ),
        ),
    )
    load(system, books({"CDE-A": 200}).model_copy(update={"invoices": (there,)}))
    activities = system.posting_activities()
    ours = Invoice(system, "a", bill("FA-A", 100, "0.120", "CDE-A"), activities)
    stopped = await ours.prepare()
    ours.order = ours.order.model_copy(update={"seen": stopped.changed, "approved_by": "Claire"})
    assert (await ours.prepare()).posting is not None
    other = Invoice(system, "c", bill("FA-C", 100, "0.118", "CDE-A"), activities)

    answer = await other.prepare()

    assert answer.posting is None
    await ours.dispatch()
    await other.dispatch()
    assert booked(system, [ours, other]) == {"CDE-A": Decimal(100)}


@pytest.mark.parametrize("corrected", [False, True], ids=["as read", "after a correction"])
async def test_an_invoice_rejected_before_a_reservation_asks_again(
    system: System, corrected: bool
) -> None:
    await system.database.set_kill_switch(True, "test")
    read = invoice_doc(MISREAD) if corrected else invoice_doc()
    async with system.worker():
        first = await system.start(system.invoice(doc=read, content=b"first"))
        await system.until(first, Phase.AWAITING_REVIEW)
        changes = Values(number="FA-2026-101") if corrected else Values()
        review = await system.answer(first, approve=False, corrections=changes)
        await first.execute_update(InvoiceWorkflow.review, review)
        assert (await first.result()).state is FinalState.HELD
        await system.database.set_kill_switch(False, "test")

        # The same invoice in another file, and for a correction, read either way.
        deliveries = [invoice_doc(), *([invoice_doc(MISREAD)] if corrected else [])]
        for position, doc in enumerate(deliveries):
            again = await system.start(system.invoice(doc=doc, content=f"{position}".encode()))
            status = await system.until(again, Phase.AWAITING_REVIEW)
            assert status.detail.startswith(f"workflow {first.id} left this posting void: ")
            assert "rejected by Claire" in status.detail
            await system.approve(again, approve=False)
            await again.result()

    assert system.sent() == 0


async def test_a_late_reservation_is_released_after_posting(system: System) -> None:
    workflow_id = "invoice-late-reservation"

    async def late_prepare(point: str) -> None:
        """A ``prepare`` given up on writes a row under another key, before the end."""
        if point != Point.DISPATCH_AFTER:
            return
        posting = await system.database.posting(KEY)
        assert posting is not None
        other = posting.request.model_copy(
            update={"business_key": "F001|OLD|EUR|14.4", "reference": "BAP-OLD"}
        )
        async with await AsyncConnection.connect(
            system.database.dsn, autocommit=True
        ) as connection:
            await connection.execute(
                "INSERT INTO postings (business_key, state, reference, payload_hash, request,"
                " workflow_id, run_id) VALUES (%s, 'ready', %s, 'x', %s, %s, 'r')",
                (other.business_key, other.reference, other.model_dump_json(), workflow_id),
            )

    async with system.worker(late_prepare):
        handle = await system.start(system.invoice(), workflow_id=workflow_id)
        assert (await handle.result()).state is FinalState.POSTED

    assert await system.state("F001|OLD|EUR|14.4") is PostingState.VOID


async def test_a_cancellation_at_the_end_does_not_drop_the_release(system: System) -> None:
    started, go = asyncio.Event(), asyncio.Event()

    class Slow(Database):
        async def release(self, workflow_id: str, reason: str) -> None:
            started.set()
            await go.wait()
            await super().release(workflow_id, reason)

    database = system.database
    system.database = Slow(database.dsn)
    await database.set_mode(Mode.ASSISTED, "test")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        await system.approve(handle, approve=False)
        await started.wait()
        await handle.cancel()
        await asyncio.sleep(0.5)
        assert await running(handle)  # it waits for the release
        go.set()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        events = await database.events(handle.id)

    assert [e for e in events if e.action == "finished"] == []


async def running(handle: Handle) -> bool:
    return (await handle.describe()).status is WorkflowExecutionStatus.RUNNING


@pytest.mark.parametrize("when", [Phase.RECONCILING, Phase.UNRESOLVED])
async def test_a_cancelled_workflow_still_takes_the_ledgers_answer(
    system: System, when: Phase
) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, when)
        await handle.cancel()
        await system.until(handle, Phase.UNRESOLVED)
        await asyncio.sleep(0.5)
        assert await running(handle)
        events = await system.database.events(handle.id)
        assert [e.data["kind"] for e in events if e.action == "asked"] == ["ledger"]

        day = today(system)
        system.erp.close_day()
        evidence = LedgerEvidence(attempt=1, name="Claire", day=day, reason="read it")
        state = await handle.execute_update(InvoiceWorkflow.resolve, evidence)
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        if when is Phase.UNRESOLVED:
            await capture(handle, "cancelled_then_settled_by_ledger")

    assert state is PostingState.READY  # it never arrived
    assert await system.state() is PostingState.VOID  # and is not sent after a cancellation
    assert system.sent() == 1


async def test_a_cancelled_new_run_still_asks_about_the_adopted_posting(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        first = await system.start(system.invoice())
        await system.until(first, Phase.RECONCILING)
        await first.terminate()
        second = await start_again(system, first)
        await system.until(second, Phase.RECONCILING)
        await second.cancel()
        await system.until(second, Phase.UNRESOLVED)
        await asyncio.sleep(0.5)
        assert await running(second)
        events = await system.database.events(second.id)

    assert "asked" in [e.action for e in events]


async def test_shadow_counts_an_unbooked_quantity_as_a_hold(system: System) -> None:
    doc = invoice_doc()
    [line] = doc.lines
    unknown = line.model_copy(update={"article": Field(value="ECROU")})
    await system.database.set_mode(Mode.SHADOW, "test")
    async with system.worker():
        handle = await system.start(
            system.invoice(doc=doc.model_copy(update={"lines": (line, unknown)}))
        )
        result = await handle.result()

    assert result.reason == "shadow mode: would hold"


def stall_first_dispatch(reached: asyncio.Event) -> Probe:
    async def probe(point: str) -> None:
        if point == Point.DISPATCH_BEFORE and not reached.is_set():
            reached.set()
            await asyncio.Event().wait()

    return probe


async def marked_under_the_misread_number(
    system: System, reached: asyncio.Event
) -> tuple[Handle, PostingRequest]:
    """Run 1 ends with a READY row, and its dispatch marks it while run 2 waits for a person."""
    first = await system.start(system.invoice(doc=invoice_doc(MISREAD)))
    await reached.wait()
    await first.terminate()
    misread = business_key(values_of(invoice_doc(MISREAD), "F001"))
    row = await system.database.posting(misread)
    assert row is not None

    second = await system.start(system.invoice(), workflow_id=first.id)
    await system.until_detail(second, f"(number {MISREAD})")
    marked = await system.database.transition(
        misread,
        PostingState.READY,
        PostingState.DISPATCHED,
        attempt=row.attempt,
        payload_hash=row.payload_hash,
    )
    assert marked is not None
    return second, row.request


async def test_a_posting_found_under_the_misread_number_is_not_shown_as_the_corrected_one(
    system: System,
) -> None:
    reached = asyncio.Event()
    async with system.worker(stall_first_dispatch(reached)):
        second, sent = await marked_under_the_misread_number(system, reached)
        async with ErpClient(system.posting_activities().erp_url) as erp:
            await erp.post(sent)
        await system.approve(second)
        result = await second.result()

    assert result.state is FinalState.HELD
    assert f"already in the ledger under number {MISREAD}" in result.reason
    assert ", entry EC" in result.reason
    assert [entry["NO_FACT"] for entry in entries(system)] == [MISREAD]


async def test_a_posting_marked_before_prepare_is_followed_and_a_release_asks_again(
    system: System,
) -> None:
    misread = business_key(values_of(invoice_doc(MISREAD), "F001"))
    reached = asyncio.Event()

    async with system.worker(stall_first_dispatch(reached)):
        second, _ = await marked_under_the_misread_number(system, reached)
        await system.approve(second)

        status = await system.until(second, Phase.UNRESOLVED)
        assert f"this file was sent under number {MISREAD}" in status.detail
        day = today(system)
        system.erp.close_day()
        evidence = LedgerEvidence(attempt=status.attempt, name="Claire", day=day, reason="read it")
        await second.execute_update(InvoiceWorkflow.resolve, evidence)

        # The approval was given about the old number: she is asked about the new one.
        status = await system.until_detail(second, f"under number {MISREAD}")
        assert "post this invoice as number FA-2026-101" in status.detail
        assert await system.state(misread) is PostingState.VOID
        assert system.sent() == 0

        await system.approve(second)
        assert (await second.result()).state is FinalState.POSTED

    assert await system.state(misread) is PostingState.VOID
    assert system.sent() == 1
    assert len(entries(system)) == 1


def another_run(invoice: Invoice) -> None:
    info = invoice.environment.info
    invoice.environment.info = dataclasses.replace(info, workflow_run_id="run2")


@pytest.mark.parametrize("answered", [True, False], ids=["booked", "no answer"])
async def test_a_dispatch_that_marks_during_prepare_stops_the_new_reservation(
    system: System, answered: bool
) -> None:
    """The old dispatch marks after ``prepare`` has read the row as READY."""
    load(system, books({"CDE-A": 200}))
    old = Invoice(system, "a", bill("FA-1", 100, "0.120", "CDE-A"), system.posting_activities())
    first = (await old.prepare()).posting
    assert first is not None
    if not answered:
        system.erp.fault(first.reference, "lost_request")

    class Late(Database):
        async def take_over(self, business_key: str, workflow_id: str, run_id: str) -> None:
            await old.dispatch()
            await super().take_over(business_key, workflow_id, run_id)

    activities = system.posting_activities()
    activities.database = Late(system.database.dsn)
    new = Invoice(system, "a", bill("FA-7", 100, "0.120", "CDE-A"), activities)
    another_run(new)
    asked = (await new.prepare()).earlier
    assert asked is not None
    attempt = Attempt(business_key=asked.business_key, attempt=asked.attempt)
    new.order = new.order.model_copy(update={"approved_by": "Claire", "asked_about": attempt})

    answer = await new.prepare()

    if answered:
        assert "already in the ledger as number FA-1, entry EC" in answer.refusal
    else:
        assert answer.posting is not None
        assert answer.posting.business_key == first.business_key  # followed, not replaced
        assert answer.posting.state is PostingState.DISPATCHED
    await new.dispatch()
    assert system.sent() == 1


async def test_an_accepted_discrepancy_still_holds_its_quantities(system: System) -> None:
    load(system, books({"CDE-A": 100}))
    activities = system.posting_activities()
    first = Invoice(system, "a", bill("FA-A", 100, "0.120", "CDE-A"), activities)
    posting = (await first.prepare()).posting
    assert posting is not None
    system.erp.fault(posting.reference, "lost_request")
    await first.dispatch()
    sent = Attempt(business_key=posting.business_key, attempt=posting.attempt)
    while True:
        looked = await first.environment.run(activities.reconcile, sent)
        if looked.posting.state is not PostingState.DISPATCHED:
            break
        await asyncio.sleep(0.5)
    day = today(system)
    # A person finds it in the ledger without its lines, and accepts that entry.
    booking = {
        "REF_LIBRE": posting.reference,
        "CODE_FRS": "F001",
        "NO_FACT": "FA-A",
        "DT_FACT": "20261201",
        "NO_CDES": ["CDE-A"],
        "MT_HT": "12.00",
        "MT_TVA": "2.40",
        "MT_TTC": "14.40",
        "DEV": "EUR",
    }
    number = system.erp.http.post("/api/ecritures", json=booking).json()["NO_ECR"]
    system.erp.close_day()
    evidence = LedgerEvidence(
        attempt=posting.attempt, name="Claire", day=day, reason="read it", entry_id=number
    )
    order = Resolve(business_key=posting.business_key, attempt=posting.attempt, evidence=evidence)
    resolved = await first.environment.run(activities.resolve_from_ledger, order)
    assert resolved.posting.state is PostingState.DISCREPANT

    second = Invoice(system, "c", bill("FA-C", 100, "0.118", "CDE-A"), activities)
    answer = await second.prepare()

    assert answer.posting is None
    assert answer.changed


async def test_a_rejection_in_another_file_asks_instead_of_refusing(system: System) -> None:
    load(system, books({"CDE-A": 200}))
    doc = bill("FA-A", 100, "0.120", "CDE-A")
    rejecting = Invoice(system, "a", doc, system.posting_activities())

    class Meanwhile(Database):
        async def requests_of_supplier(
            self, supplier_id: str, except_key: str, workflow_id: str
        ) -> list[PostingRequest]:
            release = Release(reason="rejected by Claire: no", rejected=(values_of(doc, "F001"),))
            await rejecting.environment.run(rejecting.activities.release, release)
            return await super().requests_of_supplier(supplier_id, except_key, workflow_id)

    activities = system.posting_activities()
    activities.database = Meanwhile(system.database.dsn)

    answer = await Invoice(system, "b", doc, activities).prepare()

    assert not answer.refusal
    assert answer.earlier is not None
    assert answer.earlier.state is PostingState.VOID
    assert "rejected by Claire" in answer.note
