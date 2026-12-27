"""The workflow against a real ERP process, Postgres and Temporal."""

import asyncio
from collections.abc import Awaitable
from datetime import date, timedelta

import psycopg
import pytest
from psycopg import AsyncConnection
from temporalio.client import WorkflowUpdateFailedError
from temporalio.testing import ActivityEnvironment
from workflow_harness import (
    KEY,
    REFERENCE,
    System,
    capture,
    checks,
    invoice_doc,
    names,
    raise_at,
)

from bap.contracts import CheckStatus, FinalState, LinkSource, Mode, OrderLink, PostingState
from bap.workflow.models import (
    Attempt,
    Dispatch,
    LedgerEvidence,
    Phase,
    Prepare,
    Review,
    Values,
)
from bap.workflow.posting import values_of
from bap.workflow.probes import Point
from bap.workflow.workflow import InvoiceWorkflow

pytestmark = pytest.mark.services


def ledger_of(day: date) -> LedgerEvidence:
    return LedgerEvidence(name="Claire", day=day, reason="read the end-of-day ledger")


def today_of(system: System) -> date:
    return date.fromisoformat(system.erp.http.get("/api/societe").json()["JOUR_COMPTABLE"])


async def refusal(update: Awaitable[object]) -> str:
    with pytest.raises(WorkflowUpdateFailedError) as failed:
        await update
    return str(failed.value.cause)


async def test_an_approved_invoice_is_posted_once(system: System) -> None:
    async with system.worker():
        handle = await system.start(system.invoice())
        result = await handle.result()
        await capture(handle, "posted_automatically")

    assert result.state is FinalState.POSTED
    assert result.reference == REFERENCE
    [entry] = system.erp.ledger(REFERENCE)
    assert entry["NO_ECR"] == result.erp_entry_id
    assert entry["NO_CDES"] == ["CDE-1"]
    assert entry["LIGNES"] == [
        {"NO_CDE": "CDE-1", "CODE_ART": "VIS-8", "QTE": "100", "PU_HT": "0.12"}
    ]
    assert system.sent() == 1
    events = await system.database.events(handle.id)
    assert names(events) == [
        "received",
        "decided",
        "posting created",
        "ready -> dispatched",
        "dispatched -> confirmed",
        "finished",
    ]
    assert len(events[1].data["decision"]["checks"]) == 10


async def test_a_missing_order_link_is_searched_once(system: System) -> None:
    invoice = system.invoice(
        doc=invoice_doc(order=None),
        results=checks(order_link=CheckStatus.MISSING),
        link=OrderLink(order_numbers=("CDE-1",), source=LinkSource.FUZZY),
        linked=checks(),
    )
    async with system.worker():
        result = await (await system.start(invoice)).result()

    assert result.state is FinalState.POSTED
    assert system.erp.ledger(REFERENCE)[0]["NO_CDES"] == ["CDE-1"]


async def test_shadow_never_posts(system: System) -> None:
    await system.database.set_mode(Mode.SHADOW)
    async with system.worker():
        handle = await system.start(system.invoice())
        result = await handle.result()
        await capture(handle, "shadow")

    assert result.state is FinalState.HELD
    assert result.reason == "shadow mode: would post"
    assert system.sent() == 0
    assert await system.database.posting(KEY) is None
    assert "shadow: would post" in names(await system.database.events(handle.id))


async def test_shadow_switched_on_during_a_review_stops_the_dispatch(system: System) -> None:
    await system.database.set_mode(Mode.ASSISTED)
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        await system.database.set_mode(Mode.SHADOW)
        await system.approve(handle)
        status = await system.until(handle, Phase.AWAITING_REVIEW)

    assert "shadow" in status.detail
    assert system.sent() == 0
    assert await system.state() is PostingState.READY


async def test_kill_switch_between_decision_and_dispatch(system: System) -> None:
    async def throw_the_switch(point: str) -> None:
        if point == Point.DISPATCH_BEFORE and not switched:
            switched.append(True)
            await system.database.set_kill_switch(True)

    switched: list[bool] = []
    async with system.worker(throw_the_switch):
        handle = await system.start(system.invoice())
        status = await system.until(handle, Phase.AWAITING_REVIEW)
        assert status.detail == "the kill switch stopped the posting"
        assert await system.state() is PostingState.READY

        await system.approve(handle)  # the switch is still on
        await system.until(handle, Phase.AWAITING_REVIEW)
        assert system.sent() == 0

        await system.database.set_kill_switch(False)
        await system.approve(handle)
        result = await handle.result()
        await capture(handle, "kill_switch")

    assert result.state is FinalState.POSTED
    assert system.sent() == 1


async def test_kill_switch_at_decision_waits_for_a_person(system: System) -> None:
    await system.database.set_kill_switch(True)
    async with system.worker():
        handle = await system.start(system.invoice())
        status = await system.until(handle, Phase.AWAITING_REVIEW)

    assert status.detail == "the kill switch is on"
    assert system.sent() == 0


async def test_approval_survives_worker_restart(system: System) -> None:
    await system.database.set_mode(Mode.ASSISTED)
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
    async with system.worker():
        await system.approve(handle)
        result = await handle.result()
        await capture(handle, "posted_after_review")

    assert result.state is FinalState.POSTED
    assert system.sent() == 1


async def test_a_held_invoice_can_be_rejected_or_approved_by_a_person(system: System) -> None:
    system.certify(None)
    async with system.worker():
        handle = await system.start(system.invoice(results=checks(price=CheckStatus.FAILED)))
        await system.until(handle, Phase.AWAITING_REVIEW)
        await system.approve(handle, approve=False)
        result = await handle.result()
        await capture(handle, "rejected_by_person")
        assert result.state is FinalState.HELD
        assert result.reason == "rejected by Claire: looked at it"
        assert system.sent() == 0

        second = await system.start(system.invoice(results=checks(price=CheckStatus.FAILED)))
        await system.until(second, Phase.AWAITING_REVIEW)
        await system.approve(second)
        assert (await second.result()).state is FinalState.POSTED

    [approval] = [e for e in await system.database.events(second.id) if e.action == "approved"]
    assert approval.actor == "Claire"


async def test_incomplete_values_need_a_correction(system: System) -> None:
    invoice = system.invoice(supplier_id=None)
    async with system.worker():
        handle = await system.start(invoice)
        await system.until(handle, Phase.AWAITING_REVIEW)
        blind = Review(approve=True, name="Claire", reason="fine")
        why = await refusal(handle.execute_update(InvoiceWorkflow.review, blind))
        assert "supplier_id" in why
        fixed = blind.model_copy(update={"corrections": Values(supplier_id="F001")})
        await handle.execute_update(InvoiceWorkflow.review, fixed)
        result = await handle.result()

    assert result.state is FinalState.POSTED
    [approval] = [e for e in await system.database.events(handle.id) if e.action == "approved"]
    assert approval.data["review"]["corrections"]["supplier_id"] == "F001"


@pytest.mark.parametrize("together", [False, True], ids=["sequential", "concurrent"])
async def test_second_workflow_same_invoice_cannot_post(system: System, together: bool) -> None:
    invoice = system.invoice()
    async with system.worker():
        first = await system.start(invoice)
        if not together:
            await first.result()
        second = await system.start(invoice)
        results = [await first.result(), await second.result()]
        if not together:
            await capture(second, "second_workflow")

    assert sorted(r.state for r in results) == [FinalState.HELD, FinalState.POSTED]
    [held] = [r for r in results if r.state is FinalState.HELD]
    assert held.reason.startswith("already posted / being posted by invoice-")
    assert system.sent() == 1
    assert len(system.erp.ledger(REFERENCE)) == 1


async def test_rejection_holds_the_invoice(system: System) -> None:
    system.erp.fault(REFERENCE, "reject")
    async with system.worker():
        handle = await system.start(system.invoice())
        result = await handle.result()
        await capture(handle, "rejected_by_erp")

    assert result.state is FinalState.HELD
    assert result.reason == "the ERP refused the invoice: the supplier account is blocked"
    assert await system.state() is PostingState.REJECTED
    assert system.sent() == 1


@pytest.mark.parametrize("fault", ["drop_response", "error_500_after", "timeout"])
async def test_lost_response_is_found_not_resent(system: System, fault: str) -> None:
    system.erp.fault(REFERENCE, fault)
    async with system.worker():
        handle = await system.start(system.invoice())
        result = await handle.result()
        if fault == "drop_response":
            await capture(handle, "reconciled")

    assert result.state is FinalState.POSTED
    assert system.sent() == 1
    assert [e["NO_ECR"] for e in system.erp.ledger(REFERENCE)] == [result.erp_entry_id]


async def test_late_commit_within_delay_is_confirmed(system: System) -> None:
    system.erp.fault(REFERENCE, "late_commit", delay=0.8)
    async with system.worker():
        result = await (await system.start(system.invoice())).result()

    assert result.state is FinalState.POSTED
    assert system.sent() == 1
    assert len(system.erp.ledger(REFERENCE)) == 1


@pytest.mark.parametrize("fault", ["lost_request", "error_500_before", "timeout_no_commit"])
async def test_unresolved_goes_to_a_person(system: System, fault: str) -> None:
    system.erp.fault(REFERENCE, fault)
    async with system.worker():
        handle = await system.start(system.invoice())
        status = await system.until(handle, Phase.UNRESOLVED)
        with pytest.raises(WorkflowUpdateFailedError):
            await system.approve(handle)  # only the ledger moves it

    assert status.detail == "not found in the ERP after the commit delay"
    assert status.reference == REFERENCE
    assert await system.state() is PostingState.UNRESOLVED
    assert system.sent() == 1
    assert system.erp.ledger(REFERENCE) == []


async def test_late_commit_beyond_delay_is_unresolved_then_settled_by_the_ledger(
    system: System,
) -> None:
    system.erp.fault(REFERENCE, "late_commit", delay=300)
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = today_of(system)
        early = handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        assert "is not closed" in await refusal(early)

        assert system.erp.close_day() == day  # books the pending invoice
        state = await handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        result = await handle.result()
        await capture(handle, "settled_by_ledger")

    assert state is PostingState.CONFIRMED
    assert result.state is FinalState.POSTED
    assert system.sent() == 1
    assert len(system.erp.ledger(REFERENCE)) == 1


async def test_resubmission_needs_a_closed_day(system: System) -> None:
    old = system.erp.close_day()  # closed before the invoice exists: it proves nothing
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = old + timedelta(days=1)

        stale = handle.execute_update(InvoiceWorkflow.resolve, ledger_of(old))
        assert "cannot show" in await refusal(stale)
        early = handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        assert "is not closed" in await refusal(early)
        assert system.sent() == 1

        system.erp.close_day()
        state = await handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        result = await handle.result()
        await capture(handle, "resubmitted")

    assert state is PostingState.READY
    assert result.state is FinalState.POSTED
    assert system.sent() == 2
    assert len(system.erp.ledger(REFERENCE)) == 1
    refused = [e for e in await system.database.events(handle.id) if e.action == "ledger refused"]
    assert len(refused) == 2


async def test_two_entries_with_our_reference_are_never_resent(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = today_of(system)
        booking = {
            "REF_LIBRE": REFERENCE,
            "CODE_FRS": "F001",
            "NO_FACT": "FA-2026-101",
            "DT_FACT": "20261201",
            "NO_CDES": ["CDE-1"],
            "MT_HT": "12.00",
            "MT_TVA": "2.40",
            "MT_TTC": "14.40",
            "DEV": "EUR",
        }
        for _ in range(2):
            system.erp.http.post("/api/ecritures", json=booking).raise_for_status()
        system.erp.close_day()
        twice = handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        assert "2 entries" in await refusal(twice)

    assert await system.state() is PostingState.UNRESOLVED


@pytest.mark.parametrize(
    ("point", "sent", "settles"),
    [
        (Point.DISPATCH_BEFORE, 0, PostingState.READY),
        (Point.AFTER_MARK, 0, PostingState.UNRESOLVED),
        (Point.BEFORE_SEND, 0, PostingState.UNRESOLVED),
        (Point.AFTER_SEND, 1, PostingState.CONFIRMED),
        (Point.BEFORE_SETTLE, 1, PostingState.CONFIRMED),
        (Point.DISPATCH_AFTER, 1, PostingState.CONFIRMED),
    ],
)
async def test_a_dispatch_that_fails_anywhere_is_not_repeated(
    system: System, point: Point, sent: int, settles: PostingState
) -> None:
    async with system.worker(raise_at(point)):
        handle = await system.start(system.invoice())
        if settles is PostingState.READY:
            await system.until(handle, Phase.AWAITING_REVIEW)
        elif settles is PostingState.UNRESOLVED:
            await system.until(handle, Phase.UNRESOLVED)
        else:
            assert (await handle.result()).state is FinalState.POSTED

    assert await system.state() is settles
    assert system.sent() == sent


async def prepared(system: System) -> Attempt:
    doc = invoice_doc()
    order = Prepare(values=values_of(doc, "F001"), doc=doc, link=None)
    answer = await ActivityEnvironment().run(system.posting_activities().prepare, order)
    assert answer.posting is not None
    return Attempt(business_key=answer.posting.business_key, attempt=answer.posting.attempt)


async def test_repeated_executions_of_dispatch_send_once(system: System) -> None:
    attempt = await prepared(system)
    order = Dispatch(**attempt.model_dump(), approved_by=None)
    activities = system.posting_activities()

    await asyncio.gather(*(ActivityEnvironment().run(activities.dispatch, order) for _ in range(5)))
    await ActivityEnvironment().run(activities.dispatch, order)

    assert system.sent() == 1
    assert await system.state() is PostingState.CONFIRMED


async def test_a_delayed_dispatch_of_a_withdrawn_attempt_sends_nothing(system: System) -> None:
    attempt = await prepared(system)
    activities = system.posting_activities()
    closed = await ActivityEnvironment().run(activities.close_attempt, attempt)
    again = await ActivityEnvironment().run(activities.close_attempt, attempt)

    late = Dispatch(**attempt.model_dump(), approved_by=None)
    await ActivityEnvironment().run(activities.dispatch, late)

    assert closed.state is PostingState.READY
    assert again.attempt == closed.attempt == attempt.attempt + 1
    assert system.sent() == 0


async def test_a_dispatch_that_stalled_after_the_mark_does_not_send(system: System) -> None:
    async def stall(point: str) -> None:
        if point == Point.BEFORE_SEND:
            await asyncio.sleep(1.2)

    attempt = await prepared(system)
    order = Dispatch(**attempt.model_dump(), approved_by=None)
    why = await ActivityEnvironment().run(system.posting_activities(stall).dispatch, order)

    assert why == "too late to send"
    assert system.sent() == 0
    assert await system.state() is PostingState.DISPATCHED


async def test_the_audit_trail_cannot_be_changed(system: System) -> None:
    await prepared(system)
    async with await AsyncConnection.connect(system.database.dsn, autocommit=True) as connection:
        for statement in ("UPDATE events SET actor = 'x'", "DELETE FROM events"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                await connection.execute(statement)
