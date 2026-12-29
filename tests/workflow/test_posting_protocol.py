"""The workflow against a real ERP process, Postgres and Temporal."""

import asyncio
from collections.abc import Awaitable
from datetime import date, timedelta
from decimal import Decimal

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
    full_doc,
    invoice_doc,
    names,
    raise_at,
)

from bap.contracts import (
    CheckName,
    CheckStatus,
    FinalState,
    InvoiceDoc,
    InvoiceReading,
    LinkSource,
    Mode,
    OrderLink,
    Outcome,
    PostingState,
)
from bap.db.store import IllegalTransition
from bap.workflow.models import (
    Attempt,
    Dispatch,
    LedgerEvidence,
    Phase,
    Prepare,
    Values,
)
from bap.workflow.posting import business_key, reference_for, values_of
from bap.workflow.posting_activities import Timing
from bap.workflow.probes import Point
from bap.workflow.steps import Recorded
from bap.workflow.workflow import InvoiceWorkflow

pytestmark = pytest.mark.services


def ledger_of(day: date) -> LedgerEvidence:
    return LedgerEvidence(attempt=1, name="Claire", day=day, reason="read the end-of-day ledger")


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
    assert len(events[1].data["decision"]["checks"]) == len(CheckName)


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
    await system.database.set_mode(Mode.SHADOW, "Claire")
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
    await system.database.set_mode(Mode.ASSISTED, "Claire")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        await system.database.set_mode(Mode.SHADOW, "Claire")
        await system.approve(handle)
        status = await system.until(handle, Phase.AWAITING_REVIEW)

    assert "shadow" in status.detail
    assert system.sent() == 0
    assert await system.state() is PostingState.VOID


async def test_kill_switch_between_decision_and_dispatch(system: System) -> None:
    async def throw_the_switch(point: str) -> None:
        if point == Point.DISPATCH_BEFORE and not switched:
            switched.append(True)
            await system.database.set_kill_switch(True, "Claire")

    switched: list[bool] = []
    async with system.worker(throw_the_switch):
        handle = await system.start(system.invoice())
        status = await system.until(handle, Phase.AWAITING_REVIEW)
        assert status.detail == "the kill switch stopped the posting"
        assert await system.state() is PostingState.VOID

        await system.approve(handle)  # the switch is still on
        await system.until(handle, Phase.AWAITING_REVIEW)
        assert system.sent() == 0

        await system.database.set_kill_switch(False, "Claire")
        await system.approve(handle)
        result = await handle.result()
        await capture(handle, "kill_switch")

    assert result.state is FinalState.POSTED
    assert system.sent() == 1


async def test_kill_switch_at_decision_waits_for_a_person(system: System) -> None:
    await system.database.set_kill_switch(True, "Claire")
    async with system.worker():
        handle = await system.start(system.invoice())
        status = await system.until(handle, Phase.AWAITING_REVIEW)

    assert status.detail == "the kill switch is on"
    assert system.sent() == 0


async def test_approval_survives_worker_restart(system: System) -> None:
    await system.database.set_mode(Mode.ASSISTED, "Claire")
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
        # The rejection is remembered: she is also asked about it.
        await system.until_detail(second, "rejected by Claire")
        await system.approve(second)
        assert (await second.result()).state is FinalState.POSTED

    events = await system.database.events(second.id)
    assert [e.actor for e in events if e.action == "approved"] == ["Claire", "Claire"]


async def test_incomplete_values_need_a_correction(system: System) -> None:
    invoice = system.invoice(supplier_id=None)
    async with system.worker():
        handle = await system.start(invoice)
        await system.until(handle, Phase.AWAITING_REVIEW)
        blind = await system.answer(handle, reason="fine")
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
        status = await system.until(handle, Phase.AWAITING_REVIEW)
        assert status.detail == "the ERP refused the invoice: the supplier account is blocked"
        assert await system.state() is PostingState.REJECTED

        await system.approve(handle, approve=False)
        result = await handle.result()
        await capture(handle, "rejected_by_erp")

    assert result.state is FinalState.HELD
    assert result.reason == "rejected by Claire: looked at it"
    assert await system.state() is PostingState.REJECTED
    assert system.sent() == 1


async def test_a_refused_invoice_is_sent_again_on_a_persons_word(system: System) -> None:
    system.erp.fault(REFERENCE, "reject")
    system.erp.fault(REFERENCE, "reject")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        await system.approve(handle)  # refused once more: it asks again
        await system.until(handle, Phase.AWAITING_REVIEW)
        assert system.sent() == 2

        await system.approve(handle)
        result = await handle.result()
        await capture(handle, "resent_after_refusal")

    assert result.state is FinalState.POSTED
    assert system.sent() == 3
    assert len(system.erp.ledger(REFERENCE)) == 1
    reopened = [
        e for e in await system.database.events(handle.id) if e.action == "rejected -> ready"
    ]
    assert [e.actor for e in reopened] == ["Claire", "Claire"]
    assert [e.data["attempt"] for e in reopened] == [2, 3]


async def test_a_correction_after_a_refusal_makes_a_new_posting(system: System) -> None:
    system.erp.fault(REFERENCE, "reject")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        fixed = await system.answer(
            handle,
            reason="the total was misread",
            corrections=Values(total_gross=Decimal("14.41")),
        )
        await handle.execute_update(InvoiceWorkflow.review, fixed)
        result = await handle.result()

    assert result.state is FinalState.POSTED
    assert result.reference != REFERENCE
    assert await system.state() is PostingState.REJECTED
    assert system.sent() == 2


async def test_only_our_own_refused_posting_is_reopened(system: System) -> None:
    send = await prepared(system)
    attempt = Attempt(business_key=send.business_key, attempt=send.attempt)
    system.erp.fault(REFERENCE, "reject")
    activities = system.posting_activities()
    await ActivityEnvironment().run(activities.dispatch, send)
    assert await system.state() is PostingState.REJECTED

    with pytest.raises(IllegalTransition):  # ``reserve`` is the only way
        await system.database.transition(
            KEY, PostingState.REJECTED, PostingState.READY, attempt=attempt.attempt, actor="Claire"
        )
    posting = await system.database.posting(KEY)
    assert posting is not None
    for number, person in ((attempt.attempt, None), (attempt.attempt - 1, "Claire")):
        unchanged_row = await system.database.reserve(
            posting.request,
            posting.payload_hash,
            posting.workflow_id,
            posting.run_id,
            revision=await system.database.revision("F001"),
            attempt=number,
            person=person,
        )
        assert unchanged_row is not None
        assert unchanged_row.state is PostingState.REJECTED

    order = prepare_order(invoice_doc())
    stale = order.model_copy(
        update={
            "approved_by": "Claire",
            "asked_about": attempt.model_copy(update={"attempt": attempt.attempt - 1}),
        }
    )
    for unchanged in (order, stale):
        answer = await ActivityEnvironment().run(activities.prepare, unchanged)
        assert answer.posting is not None
        assert answer.posting.state is PostingState.REJECTED


@pytest.mark.parametrize(
    "second",
    [full_doc("FA-2026-999"), full_doc("FA-2026-101", quantity=140)],
    ids=["reissued under a new number", "same number, other total"],
)
async def test_two_invoices_for_the_same_goods_are_not_both_posted(
    system: System, second: InvoiceDoc
) -> None:
    system.judge_for_real()
    first = full_doc()
    reference = reference_for(business_key(values_of(first, "F001")))
    system.erp.fault(reference, "late_commit", delay=600)
    async with system.worker():
        ahead = await system.start(system.invoice(doc=first, content=b"first"))
        await system.until(ahead, Phase.UNRESOLVED)  # sent, and the ERP does not show it
        behind = await system.start(system.invoice(doc=second, content=b"second"))
        status = await system.until(behind, Phase.AWAITING_REVIEW)
        await capture(behind, "changed_before_posting_automatic")

    assert status.detail.startswith("the checks changed before posting")
    assert status.decision is not None
    assert status.decision.outcome is Outcome.APPROVE  # on the books alone it looked fine
    failed = {c.name for c in status.checks if c.status is CheckStatus.FAILED}
    assert failed & {CheckName.QUANTITY, CheckName.NO_DUPLICATE}
    assert system.sent() == 1
    system.erp.close_day()
    billed = system.erp.http.get("/api/factures", params={"CODE_FRS": "F001"}).json()["LIGNES"]
    assert len(billed) == 2  # the one from before, and the first


async def test_an_approval_covers_only_the_checks_it_was_given_for(system: System) -> None:
    system.judge_for_real()
    await system.database.set_mode(Mode.ASSISTED, "Claire")
    async with system.worker():
        first = await system.start(system.invoice(doc=full_doc(), content=b"first"))
        await system.until(first, Phase.AWAITING_REVIEW)
        second = await system.start(
            system.invoice(doc=full_doc("FA-2026-999", quantity=100), content=b"second")
        )
        # 150 and 100 of the 200 that are left: each fits alone, and both were seen as fine.
        shown = await system.until(second, Phase.AWAITING_REVIEW)
        await system.approve(first)
        assert (await first.result()).state is FinalState.POSTED

        await system.approve(second)
        status = await system.until_detail(second, "changed before posting")
        assert system.sent() == 1
        assert shown.checks != status.checks

        await system.approve(second)  # now the person has seen them
        assert (await second.result()).state is FinalState.POSTED
        await capture(second, "changed_before_posting")

    assert system.sent() == 2


async def test_changes_of_the_settings_are_audited(system: System) -> None:
    await system.database.set_mode(Mode.SHADOW, "Claire")
    await system.database.set_kill_switch(True, "Paul")

    events = await system.database.events("settings")

    assert [(e.actor, e.action, e.data) for e in events[-2:]] == [
        ("Claire", "mode changed", {"old": "automatic", "new": "shadow"}),
        ("Paul", "kill switch changed", {"old": False, "new": True}),
    ]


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


def book_by_hand(system: System, gross: str = "14.40") -> str:
    """Someone books an entry with our reference in the ERP."""
    booking = {
        "REF_LIBRE": REFERENCE,
        "CODE_FRS": "F001",
        "NO_FACT": "FA-2026-101",
        "DT_FACT": "20261201",
        "NO_CDES": ["CDE-1"],
        "MT_HT": "12.00",
        "MT_TVA": "2.40",
        "MT_TTC": gross,
        "DEV": "EUR",
    }
    response = system.erp.http.post("/api/ecritures", json=booking)
    response.raise_for_status()
    return response.json()["NO_ECR"]


async def test_of_two_entries_a_person_can_name_the_one_that_counts(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = today_of(system)
        first, second = book_by_hand(system), book_by_hand(system)
        system.erp.close_day()

        unnamed = handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        why = await refusal(unnamed)
        assert "2 entries" in why
        assert first in why
        assert second in why
        foreign = ledger_of(day).model_copy(update={"entry_id": "EC99999999"})
        assert first in await refusal(handle.execute_update(InvoiceWorkflow.resolve, foreign))
        assert await system.state() is PostingState.UNRESOLVED

        named = ledger_of(day).model_copy(update={"entry_id": second})
        await handle.execute_update(InvoiceWorkflow.resolve, named)
        result = await handle.result()

    assert result.state is FinalState.DISCREPANT
    assert result.erp_entry_id == second
    assert system.sent() == 3  # ours, and the two by hand
    posting = await system.database.posting(KEY)
    assert posting is not None
    assert "Claire" in posting.detail
    assert "2 entries" in posting.detail


async def test_an_entry_with_other_amounts_can_be_accepted(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = today_of(system)
        entry = book_by_hand(system, gross="15.00")
        system.erp.close_day()
        unnamed = handle.execute_update(InvoiceWorkflow.resolve, ledger_of(day))
        assert entry in await refusal(unnamed)

        named = ledger_of(day).model_copy(update={"entry_id": entry})
        await handle.execute_update(InvoiceWorkflow.resolve, named)
        assert (await handle.result()).state is FinalState.DISCREPANT

    posting = await system.database.posting(KEY)
    assert posting is not None
    assert "total_gross 15.00 EUR instead of 14.40 EUR" in posting.detail
    assert "Claire" in posting.detail


async def test_naming_an_entry_never_leads_to_a_resubmission(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.UNRESOLVED)
        day = today_of(system)
        system.erp.close_day()
        named = ledger_of(day).model_copy(update={"entry_id": "EC00000001"})
        assert "no entry" in await refusal(handle.execute_update(InvoiceWorkflow.resolve, named))

    assert await system.state() is PostingState.UNRESOLVED
    assert system.sent() == 1


@pytest.mark.parametrize(
    ("point", "sent", "settles"),
    [
        (Point.DISPATCH_BEFORE, 0, PostingState.VOID),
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
        if settles is PostingState.VOID:
            await system.until(handle, Phase.AWAITING_REVIEW)
        elif settles is PostingState.UNRESOLVED:
            await system.until(handle, Phase.UNRESOLVED)
        else:
            assert (await handle.result()).state is FinalState.POSTED

    assert await system.state() is settles
    assert system.sent() == sent


def prepare_order(doc: InvoiceDoc, **changes: object) -> Prepare:
    order = Prepare(
        document="0" * 64,
        received_on=date(2026, 12, 2),
        reading=InvoiceReading(xml=doc),
        link=None,
        values=values_of(doc, "F001"),
        seen=checks(),
    )
    return order.model_copy(update=changes)


async def prepared(system: System) -> Dispatch:
    """The dispatch that follows one ``prepare``."""
    order = prepare_order(system_invoice(system))
    answer = await ActivityEnvironment().run(system.posting_activities().prepare, order)
    assert answer.posting is not None
    return Dispatch(
        business_key=answer.posting.business_key,
        attempt=answer.posting.attempt,
        payload_hash=answer.payload_hash,
        approved_by=None,
    )


def system_invoice(system: System) -> InvoiceDoc:
    """The recorded answers that ``prepare`` will ask the steps for."""
    recorded = Recorded(checks=checks()).model_dump_json()
    (system.recorded / f"{'0' * 64}.json").write_text(recorded)
    return invoice_doc()


async def test_repeated_executions_of_dispatch_send_once(system: System) -> None:
    order = await prepared(system)
    activities = system.posting_activities()

    await asyncio.gather(*(ActivityEnvironment().run(activities.dispatch, order) for _ in range(5)))
    await ActivityEnvironment().run(activities.dispatch, order)

    assert system.sent() == 1
    assert await system.state() is PostingState.CONFIRMED


async def test_a_delayed_dispatch_of_a_withdrawn_attempt_sends_nothing(system: System) -> None:
    order = await prepared(system)
    attempt = Attempt(business_key=order.business_key, attempt=order.attempt)
    activities = system.posting_activities()
    closed = await ActivityEnvironment().run(activities.close_attempt, attempt)
    again = await ActivityEnvironment().run(activities.close_attempt, attempt)

    await ActivityEnvironment().run(activities.dispatch, order)

    assert closed.state is PostingState.VOID
    assert again.attempt == closed.attempt == attempt.attempt + 1
    assert system.sent() == 0


async def test_a_dispatch_that_stalled_after_the_mark_does_not_send(system: System) -> None:
    async def stall(point: str) -> None:
        if point == Point.BEFORE_SEND:
            await asyncio.sleep(0.7)

    order = await prepared(system)
    impatient = Timing(margin=2.0, http_timeout=1.0, send_deadline=0.5)
    activities = system.posting_activities(stall, impatient)
    why = await ActivityEnvironment().run(activities.dispatch, order)

    assert why.reason == "too late to send"
    assert system.sent() == 0
    assert await system.state() is PostingState.DISPATCHED


async def test_the_audit_trail_cannot_be_changed(system: System) -> None:
    await prepared(system)
    async with await AsyncConnection.connect(system.database.dsn, autocommit=True) as connection:
        for statement in ("UPDATE events SET actor = 'x'", "DELETE FROM events"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                await connection.execute(statement)
