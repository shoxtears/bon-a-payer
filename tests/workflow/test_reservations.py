"""Invoices that want the same goods at the same time, on real Postgres."""

import asyncio
import contextlib
import dataclasses
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

import pytest
from erp_harness import entry
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from workflow_harness import (
    KEY,
    REFERENCE,
    System,
    capture,
    checks,
    full_doc,
    invoice_doc,
    world,
)

from bap.contracts import (
    CheckName,
    CheckStatus,
    Field,
    FinalState,
    GoodsReceipt,
    InvoiceDoc,
    InvoiceReading,
    PostingRequest,
    PostingState,
    PurchaseOrder,
    ReceiptLine,
    Records,
)
from bap.db.store import Database
from bap.workflow.models import (
    Attempt,
    Dispatch,
    LedgerEvidence,
    Phase,
    Prepare,
    Prepared,
)
from bap.workflow.posting import values_of
from bap.workflow.posting_activities import PostingActivities
from bap.workflow.probes import Point, Probe, no_probe
from bap.workflow.steps import Recorded
from bap.workflow.workflow import InvoiceWorkflow

pytestmark = pytest.mark.services


def books(accepted: dict[str, int]) -> Records:
    """Orders of screws at 0.12, each with that quantity accepted and nothing billed."""
    base = world()
    order = base.orders[0]
    orders: list[PurchaseOrder] = []
    receipts: list[GoodsReceipt] = []
    for position, (number, quantity) in enumerate(accepted.items()):
        line = order.lines[0].model_copy(update={"quantity": Decimal(quantity)})
        orders.append(
            order.model_copy(
                update={
                    "number": number,
                    "ordered_on": date(2026, 11, 1 + position),
                    "lines": (line,),
                }
            )
        )
        receipts.append(
            GoodsReceipt(
                number=f"BR-{number}",
                order_number=number,
                received_on=date(2026, 11, 20),
                lines=(ReceiptLine(article=line.article, accepted=Decimal(quantity)),),
            )
        )
    return base.model_copy(
        update={"orders": tuple(orders), "receipts": tuple(receipts), "invoices": ()}
    )


def bill(number: str, quantity: int, price: str, *orders: str) -> InvoiceDoc:
    """``full_doc`` naming these orders, at this price, so that no two totals are alike."""
    doc = full_doc(number, quantity)
    net = (quantity * Decimal(price)).quantize(Decimal("0.01"))
    vat = (net * Decimal("0.2")).quantize(Decimal("0.01"))
    [line] = doc.lines
    [row] = doc.vat_table
    return doc.model_copy(
        update={
            "order_references": tuple(Field[str](value=order) for order in orders),
            "lines": (
                line.model_copy(
                    update={"unit_price": Field(value=Decimal(price)), "net": Field(value=net)}
                ),
            ),
            "vat_table": (
                row.model_copy(update={"base": Field(value=net), "tax": Field(value=vat)}),
            ),
            "total_net": Field(value=net),
            "total_vat": Field(value=vat),
            "total_gross": Field(value=net + vat),
        }
    )


def order_for(system: System, document: str, doc: InvoiceDoc) -> Prepare:
    """A dispatch is asked for an invoice that was seen as fine."""
    recorded = Recorded(checks=checks()).model_dump_json()
    (system.recorded / f"{document}.json").write_text(recorded)
    return Prepare(
        document=document,
        received_on=date(2026, 12, 2),
        reading=InvoiceReading(xml=doc),
        link=None,
        values=values_of(doc, "F001"),
        seen=checks(),
    )


class Invoice:
    """One workflow's ``prepare``, and its dispatch if it got a reservation."""

    def __init__(
        self, system: System, name: str, doc: InvoiceDoc, activities: PostingActivities
    ) -> None:
        self.environment = ActivityEnvironment()
        self.environment.info = dataclasses.replace(
            self.environment.info, workflow_id=name, workflow_run_id="run"
        )
        self.order = order_for(system, name.encode().hex().rjust(64, "0"), doc)
        self.activities = activities
        self.answer = Prepared()

    async def prepare(self) -> Prepared:
        self.answer = await self.environment.run(self.activities.prepare, self.order)
        return self.answer

    async def dispatch(self) -> None:
        posting = self.answer.posting
        if posting is None or self.answer.changed:
            return
        await self.environment.run(
            self.activities.dispatch,
            Dispatch(
                business_key=posting.business_key,
                attempt=posting.attempt,
                payload_hash=self.answer.payload_hash,
                approved_by=None,
            ),
        )


def booked(system: System, invoices: Sequence[Invoice]) -> dict[str, Decimal]:
    """Quantity per order in the ERP's entries of these invoices."""
    total: dict[str, Decimal] = {}
    response = system.erp.close_day()
    journal = system.erp.http.get(f"/api/journal/{response.isoformat()}").json()["LIGNES"]
    for booking in journal:
        for line in booking["LIGNES"]:
            total[line["NO_CDE"]] = total.get(line["NO_CDE"], Decimal(0)) + Decimal(line["QTE"])
    assert len(journal) <= len(invoices)
    return total


class Paused(Database):
    """Stops after its first read of our other rows, until the test lets it go on."""

    def __init__(self, dsn: str) -> None:
        super().__init__(dsn)
        self.read = asyncio.Event()
        self.go = asyncio.Event()

    async def requests_of_supplier(
        self, supplier_id: str, except_key: str, workflow_id: str
    ) -> list[PostingRequest]:
        rows = await super().requests_of_supplier(supplier_id, except_key, workflow_id)
        if not self.read.is_set():
            self.read.set()
            await self.go.wait()
        return rows


def load(system: System, records: Records) -> None:
    system.erp.http.post("/admin/reset").raise_for_status()
    system.erp.load(records)
    system.judge_for_real()


async def test_three_invoices_cannot_share_two_units(system: System) -> None:
    """One unit is 100 screws. CDE-A and CDE-B have accepted one each."""
    load(system, books({"CDE-A": 100, "CDE-B": 100}))
    paused = system.posting_activities()
    paused.database = Paused(system.database.dsn)
    first = Invoice(system, "a", bill("FA-A", 100, "0.120", "CDE-A"), system.posting_activities())
    both = Invoice(system, "b", bill("FA-B", 100, "0.119", "CDE-A", "CDE-B"), paused)
    third = Invoice(system, "c", bill("FA-C", 100, "0.118", "CDE-B"), system.posting_activities())

    await first.prepare()
    middle = asyncio.create_task(both.prepare())  # it sees the first, and stops
    await paused.database.read.wait()
    await third.prepare()  # it claims CDE-B
    paused.database.go.set()
    await middle

    invoices = (first, both, third)
    for invoice in invoices:
        await invoice.dispatch()

    quantities = booked(system, invoices)
    assert quantities == {"CDE-A": Decimal(100), "CDE-B": Decimal(100)}, quantities


async def test_reservations_under_load_never_exceed_what_arrived(system: System) -> None:
    """Ten invoices of one unit each want the four units of three orders, at once."""
    accepted = {"CDE-A": 200, "CDE-B": 100, "CDE-C": 100}
    load(system, books(accepted))
    named = [("CDE-A",), ("CDE-B",), ("CDE-C",), ("CDE-A", "CDE-B"), ("CDE-B", "CDE-C")]
    invoices = [
        Invoice(
            system,
            f"w{n}",
            bill(f"FA-{n}", 100, f"0.{120 - n}", *named[n % len(named)]),
            system.posting_activities(),
        )
        for n in range(10)
    ]

    async def until_looked(invoice: Invoice) -> None:
        while True:  # as Temporal does when the rows kept moving
            with contextlib.suppress(ApplicationError):
                await invoice.prepare()
                return

    await asyncio.gather(*(until_looked(invoice) for invoice in invoices))
    for invoice in invoices:
        await invoice.dispatch()

    quantities = booked(system, invoices)
    assert quantities
    assert all(quantities[order] <= accepted[order] for order in quantities), quantities


async def test_a_moved_revision_takes_another_look(system: System) -> None:
    load(system, books({"CDE-A": 100}))
    paused = system.posting_activities()
    paused.database = Paused(system.database.dsn)
    slow = Invoice(system, "a", bill("FA-A", 100, "0.120", "CDE-A"), paused)
    fast = Invoice(system, "b", bill("FA-B", 100, "0.119", "CDE-A"), system.posting_activities())

    looking = asyncio.create_task(slow.prepare())
    await paused.database.read.wait()
    await fast.prepare()
    paused.database.go.set()
    answer = await looking

    assert fast.answer.posting is not None
    assert answer.posting is None  # nothing was reserved
    assert CheckName.QUANTITY in {c.name for c in answer.changed if c.status is CheckStatus.FAILED}


async def test_a_rejected_invoice_frees_its_goods(system: System) -> None:
    load(system, books({"CDE-A": 100}))
    async with system.worker(stopped_before_the_first_send(system)):
        first = await system.start(
            system.invoice(doc=bill("FA-A", 100, "0.120", "CDE-A"), content=b"first")
        )
        await system.until(first, Phase.AWAITING_REVIEW)
        await system.approve(first, approve=False)
        assert (await first.result()).state is FinalState.HELD
        await system.database.set_kill_switch(False, "test")

        second = await system.start(
            system.invoice(doc=bill("FA-B", 100, "0.119", "CDE-A"), content=b"second")
        )
        assert (await second.result()).state is FinalState.POSTED


def stopped_before_the_first_send(system: System) -> Probe:
    """The kill switch comes on between the first reservation and its dispatch."""
    done: list[bool] = []

    async def probe(point: str) -> None:
        if point == Point.DISPATCH_BEFORE and not done:
            done.append(True)
            await system.database.set_kill_switch(True, "test")

    return probe


async def test_a_corrected_number_retires_the_old_key(system: System) -> None:
    load(system, books({"CDE-A": 100}))
    activities = system.posting_activities()
    first = Invoice(system, "a", bill("FA-1", 100, "0.120", "CDE-A"), activities)
    await first.prepare()
    corrected = Invoice(system, "a", bill("FA-7", 100, "0.120", "CDE-A"), activities)

    answer = await corrected.prepare()

    assert answer.posting is not None
    assert answer.posting.state is PostingState.READY
    assert first.answer.posting is not None
    old = await system.database.posting(first.answer.posting.business_key)
    assert old is not None
    assert old.state is PostingState.VOID
    assert old.detail == f"replaced by {answer.posting.business_key}"
    await first.dispatch()
    assert system.sent() == 0


@pytest.mark.parametrize("state", [PostingState.VOID, PostingState.REJECTED])
async def test_a_replacement_of_a_stopped_invoice_asks_a_person(
    system: System, state: PostingState
) -> None:
    probe = no_probe
    if state is PostingState.VOID:
        probe = stopped_before_the_first_send(system)
    else:
        system.erp.fault(REFERENCE, "reject")
    async with system.worker(probe):
        first = await system.start(system.invoice())
        await system.until(first, Phase.AWAITING_REVIEW)
        await system.approve(first, approve=False)
        await first.result()
        await system.database.set_kill_switch(False, "test")
        assert await system.state() is state
        sent = system.sent()

        second = await system.start(system.invoice())
        status = await system.until(second, Phase.AWAITING_REVIEW)
        assert status.detail.startswith(f"workflow {first.id} left this posting {state}: ")
        assert system.sent() == sent  # a rejected invoice does not post by itself

        await system.approve(second)
        assert (await second.result()).state is FinalState.POSTED
        await capture(second, f"replaced_a_{state}_posting")

    posting = await system.database.posting(KEY)
    assert posting is not None
    assert posting.workflow_id == second.id
    assert system.sent() == sent + 1


async def test_a_cancellation_before_the_dispatch_frees_the_goods(system: System) -> None:
    reserved, cancelled = asyncio.Event(), asyncio.Event()

    async def hold(point: str) -> None:
        if point == Point.PREPARE_AFTER:
            reserved.set()
            await cancelled.wait()

    async with system.worker(hold):
        handle = await system.start(system.invoice())
        await reserved.wait()
        assert await system.state() is PostingState.READY
        await handle.cancel()
        await asyncio.sleep(0.5)
        cancelled.set()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        await capture(handle, "cancelled_before_dispatch")

    assert await system.state() is PostingState.VOID
    assert system.sent() == 0


async def test_a_withdrawn_dispatch_can_never_send(system: System) -> None:
    load(system, books({"CDE-A": 100}))
    invoice = Invoice(system, "a", bill("FA-A", 100, "0.120", "CDE-A"), system.posting_activities())
    await invoice.prepare()
    withdrawn = invoice.answer
    assert withdrawn.posting is not None
    attempt = Attempt(
        business_key=withdrawn.posting.business_key, attempt=withdrawn.posting.attempt
    )
    await invoice.environment.run(invoice.activities.close_attempt, attempt)

    await invoice.dispatch()  # late, while the row is VOID
    await invoice.prepare()  # reserved again, with the same content
    again = invoice.answer
    invoice.answer = withdrawn
    await invoice.dispatch()  # later still

    assert system.sent() == 0
    assert again.posting is not None
    assert again.posting.attempt > attempt.attempt
    invoice.answer = again
    await invoice.dispatch()
    assert system.sent() == 1


async def test_an_unbooked_quantity_goes_to_a_person(system: System) -> None:
    doc = invoice_doc()
    [line] = doc.lines
    unknown = line.model_copy(update={"article": Field(value="ECROU")})
    async with system.worker():
        handle = await system.start(
            system.invoice(doc=doc.model_copy(update={"lines": (line, unknown)}))
        )
        status = await system.until(handle, Phase.AWAITING_REVIEW)
        assert "Line 2 (ECROU)" in status.detail
        assert system.sent() == 0  # nothing incomplete is sent by itself

        await system.approve(handle)  # the person has read the sentence
        assert (await handle.result()).state is FinalState.POSTED
        await capture(handle, "approved_with_an_unbooked_quantity")

    assert system.sent() == 1


async def test_a_discrepancy_ends_in_its_own_state(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = date.fromisoformat(system.erp.http.get("/api/societe").json()["JOUR_COMPTABLE"])
        booking = entry(REFERENCE) | {"NO_FACT": "FA-2026-101"}
        response = system.erp.http.post("/api/ecritures", json=booking)
        number = response.json()["NO_ECR"]
        system.erp.close_day()
        evidence = LedgerEvidence(
            attempt=1, name="Claire", day=day, reason="read it", entry_id=number
        )
        await handle.execute_update(InvoiceWorkflow.resolve, evidence)
        result = await handle.result()
        await capture(handle, "discrepant")

    assert result.state is FinalState.DISCREPANT
    assert result.erp_entry_id == number
    assert "total_gross" in result.reason
    assert await system.state() is PostingState.DISCREPANT


@pytest.mark.parametrize(
    ("fault", "state"),
    [("error_422_after", PostingState.CONFIRMED), ("reject", PostingState.REJECTED)],
)
async def test_only_a_documented_code_reopens(
    system: System, fault: str, state: PostingState
) -> None:
    system.erp.fault(REFERENCE, fault)
    async with system.worker():
        handle = await system.start(system.invoice())
        if state is PostingState.CONFIRMED:
            assert (await handle.result()).state is FinalState.POSTED
        else:
            await system.until(handle, Phase.AWAITING_REVIEW)

    assert await system.state() is state
    assert system.sent() == 1
    assert len(system.erp.ledger(REFERENCE)) == (state is PostingState.CONFIRMED)
