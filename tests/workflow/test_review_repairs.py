"""The other defects the review found: late, stale, cancelled, stalled and unreadable."""

import asyncio
import dataclasses
from datetime import date, timedelta
from decimal import Decimal

import pytest
from psycopg import AsyncConnection
from temporalio.client import WorkflowFailureError, WorkflowUpdateFailedError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.testing import ActivityEnvironment
from workflow_harness import (
    KEY,
    REFERENCE,
    Handle,
    System,
    capture,
    checks,
    invoice_doc,
)

from bap.contracts import (
    CheckName,
    FinalState,
    InvoiceReading,
    Mode,
    PostingState,
)
from bap.db.store import Database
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
from bap.workflow.steps import Recorded
from bap.workflow.workflow import InvoiceWorkflow

pytestmark = pytest.mark.services

DOCUMENT = "0" * 64


def order_for(system: System, values: Values, **changes: object) -> Prepare:
    recorded = Recorded(checks=checks()).model_dump_json()
    (system.recorded / f"{DOCUMENT}.json").write_text(recorded)
    order = Prepare(
        document=DOCUMENT,
        received_on=date(2026, 12, 2),
        reading=InvoiceReading(xml=invoice_doc()),
        link=None,
        values=values,
        corrections=values,
        seen=checks(),
    )
    return order.model_copy(update=changes)


def as_workflow() -> ActivityEnvironment:
    environment = ActivityEnvironment()
    environment.info = dataclasses.replace(environment.info, workflow_id="w", workflow_run_id="r")
    return environment


def dispatch_of(key: str, attempt: int, payload_hash: str, by: str | None = None) -> Dispatch:
    return Dispatch(business_key=key, attempt=attempt, payload_hash=payload_hash, approved_by=by)


CORRECTED = Values(
    issue_date=date(2026, 11, 1), total_net=Decimal("13.00"), total_vat=Decimal("1.40")
)


async def test_a_delayed_prepare_cannot_change_what_was_approved(system: System) -> None:
    gate, reached = asyncio.Event(), asyncio.Event()

    class Slow(Database):
        async def reserve(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
            reached.set()
            await gate.wait()
            return await super().reserve(*args, **kwargs)  # type: ignore[arg-type]

    env = as_workflow()
    zombie = system.posting_activities()
    zombie.database = Slow(system.database.dsn)
    live = system.posting_activities()
    first = order_for(system, values_of(invoice_doc(), "F001"))
    stalled = asyncio.create_task(env.run(zombie.prepare, first))
    await reached.wait()  # its heartbeat times out here, and a second execution takes its place

    answer = await env.run(live.prepare, first)
    assert answer.posting is not None
    key, attempt = answer.posting.business_key, answer.posting.attempt
    await env.run(live.close_attempt, Attempt(business_key=key, attempt=attempt))
    values = first.values.corrected(CORRECTED)
    approved = order_for(system, values, approved_by="Claire")
    checked = await env.run(live.prepare, approved)
    assert checked.posting is not None
    gate.set()
    await stalled

    order = dispatch_of(key, checked.posting.attempt, checked.payload_hash, "Claire")
    await env.run(live.dispatch, order)

    row = await system.database.posting(key)
    assert row is not None
    assert row.state is PostingState.CONFIRMED
    [entry] = system.erp.ledger(row.request.reference)
    assert (entry["DT_FACT"], entry["MT_HT"], entry["MT_TVA"]) == ("20261101", "13.00", "1.40")


async def test_a_dispatch_sends_only_what_was_checked(system: System) -> None:
    env = as_workflow()
    activities = system.posting_activities()
    order = order_for(system, values_of(invoice_doc(), "F001"))
    checked = await env.run(activities.prepare, order)
    assert checked.posting is not None
    other = order_for(system, order.values.corrected(CORRECTED))
    await env.run(activities.prepare, other)  # the row now holds something else

    key, attempt = checked.posting.business_key, checked.posting.attempt
    sent = await env.run(activities.dispatch, dispatch_of(key, attempt, checked.payload_hash))

    assert sent.stale
    assert system.sent() == 0
    assert await system.state() is PostingState.READY


async def test_a_corrected_number_does_not_make_an_invoice_its_own_rival(system: System) -> None:
    env = as_workflow()
    activities = system.posting_activities()
    misread = order_for(system, values_of(invoice_doc(), "F001"))
    first = await env.run(activities.prepare, misread)
    corrected = order_for(system, misread.values.corrected(Values(number="FA-CORRECTED")))
    second = await env.run(activities.prepare, corrected)
    assert first.posting is not None
    assert second.posting is not None
    key = second.posting.business_key
    assert first.posting.business_key != key

    # The reservation under the misread number is retired: nobody sees it as goods taken.
    assert await system.state(first.posting.business_key) is PostingState.VOID
    assert await system.database.requests_of_supplier("F001", key, "w") == []
    assert await system.database.requests_of_supplier("F001", key, "other") == []


async def test_the_send_deadline_is_measured_by_the_database(system: System) -> None:
    """A suspended machine stops the process clock, and the age of the mark goes on."""

    async def sleep_an_hour(point: str) -> None:
        if point == Point.BEFORE_SEND:
            async with await AsyncConnection.connect(
                system.database.dsn, autocommit=True
            ) as connection:
                await connection.execute(
                    "UPDATE postings SET dispatched_at = dispatched_at - %s", (timedelta(hours=1),)
                )

    env = as_workflow()
    activities = system.posting_activities(sleep_an_hour)
    order = order_for(system, values_of(invoice_doc(), "F001"))
    checked = await env.run(activities.prepare, order)
    assert checked.posting is not None
    posting = checked.posting
    send = dispatch_of(posting.business_key, posting.attempt, checked.payload_hash)
    sent = await env.run(activities.dispatch, send)

    assert sent.reason == "too late to send"
    assert system.sent() == 0


async def start_again(system: System, first: Handle) -> Handle:
    handle = await system.client.start_workflow(
        InvoiceWorkflow.run,
        system.invoice(),
        id=first.id,
        task_queue=system.task_queue,
        id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
    )
    system.started.append(handle)
    return handle


async def test_a_cancelled_workflow_still_settles_its_posting(system: System) -> None:
    system.erp.fault(REFERENCE, "late_commit", delay=3)
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.RECONCILING)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        await capture(handle, "cancelled_in_flight")

    assert await system.state() is PostingState.CONFIRMED
    assert system.sent() == 1


async def test_a_new_run_follows_a_posting_left_in_flight_and_never_sends(system: System) -> None:
    system.erp.fault(REFERENCE, "late_commit", delay=3)
    async with system.worker():
        first = await system.start(system.invoice())
        await system.until(first, Phase.RECONCILING)
        await first.terminate()
        assert await system.state() is PostingState.DISPATCHED

        second = await start_again(system, first)
        result = await second.result()
        await capture(second, "adopted_from_an_earlier_run")

    assert result.state is FinalState.POSTED
    assert system.sent() == 1
    posting = await system.database.posting(KEY)
    assert posting is not None
    assert posting.run_id == second.result_run_id or posting.run_id == second.first_execution_run_id


@pytest.mark.parametrize("state", [PostingState.READY, PostingState.VOID, PostingState.REJECTED])
async def test_a_new_run_asks_before_it_sends_a_posting_of_an_earlier_run(
    system: System, state: PostingState
) -> None:
    if state is PostingState.REJECTED:
        system.erp.fault(REFERENCE, "reject")
    reserved = asyncio.Event()

    async def stop(point: str) -> None:
        if point != Point.DISPATCH_BEFORE:
            return
        if state is PostingState.READY:  # an operator terminates it between the two
            reserved.set()
            await asyncio.sleep(3600)
        if state is PostingState.VOID:
            await system.database.set_kill_switch(True, "test")

    async with system.worker(stop):
        first = await system.start(system.invoice())
        if state is PostingState.READY:
            await reserved.wait()
        else:
            await system.until(first, Phase.AWAITING_REVIEW)
        assert await system.state() is state
        await first.terminate()
        sent = system.sent()

    await system.database.set_kill_switch(False, "test")
    async with system.worker():
        second = await start_again(system, first)
        status = await system.until(second, Phase.AWAITING_REVIEW)
        assert status.detail.startswith(
            f"an earlier run of this workflow left this posting {state}"
        )
        assert system.sent() == sent

        await system.approve(second)
        assert (await second.result()).state is FinalState.POSTED

    assert system.sent() == sent + 1


async def test_an_answer_to_an_earlier_question_is_refused(system: System) -> None:
    system.erp.fault(REFERENCE, "reject")
    await system.database.set_mode(Mode.ASSISTED, "test")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        old = await system.answer(handle)
        await handle.execute_update(InvoiceWorkflow.review, old)
        await system.until_detail(handle, "refused")
        late = old.model_copy(update={"name": "Paul"})
        with pytest.raises(WorkflowUpdateFailedError) as failed:
            await handle.execute_update(InvoiceWorkflow.review, late)
        assert "question 1" in str(failed.value.cause)
        assert system.sent() == 1
        unnumbered = Review(question=0, approve=True, name="Paul", reason="r")
        with pytest.raises(WorkflowUpdateFailedError):
            await handle.execute_update(InvoiceWorkflow.review, unnumbered)


async def test_ledger_evidence_names_the_attempt(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    async with system.worker():
        handle = await system.start(system.invoice())
        status = await system.until(handle, Phase.UNRESOLVED)
        stale = LedgerEvidence(
            attempt=status.attempt + 1, name="Claire", day=date(2026, 12, 2), reason="r"
        )
        with pytest.raises(WorkflowUpdateFailedError) as failed:
            await handle.execute_update(InvoiceWorkflow.resolve, stale)

    assert f"attempt {status.attempt + 1}" in str(failed.value.cause)


async def test_a_nul_in_a_reason_does_not_stop_the_invoice(system: System) -> None:
    results = tuple(
        check.model_copy(update={"reason": "Invoice number FA\x00101 is new"})
        if check.name is CheckName.NO_DUPLICATE
        else check
        for check in checks()
    )
    async with system.worker():
        handle = await system.start(system.invoice(results=results))
        assert (await handle.result()).state is FinalState.POSTED


async def test_a_nul_in_what_would_be_posted_goes_to_a_person(system: System) -> None:
    doc = invoice_doc(number="FA-2026-\x00101")
    async with system.worker():
        handle = await system.start(system.invoice(doc=doc))
        status = await system.until(handle, Phase.AWAITING_REVIEW)

    assert status.detail.startswith("the posting could not be prepared")
    assert system.sent() == 0


async def test_a_settle_day_is_set_for_one_attempt(system: System) -> None:
    env = as_workflow()
    activities = system.posting_activities()
    checked = await env.run(activities.prepare, order_for(system, values_of(invoice_doc(), "F001")))
    assert checked.posting is not None
    await system.database.transition(
        KEY,
        PostingState.READY,
        PostingState.DISPATCHED,
        attempt=1,
        payload_hash=checked.payload_hash,
    )
    await system.database.transition(
        KEY, PostingState.DISPATCHED, PostingState.UNRESOLVED, attempt=1
    )

    await system.database.set_settle_day(KEY, 2, date(2026, 12, 1))
    stale = await system.database.posting(KEY)
    await system.database.set_settle_day(KEY, 1, date(2026, 12, 3))
    named = await system.database.posting(KEY)

    assert stale is not None
    assert stale.settle_day is None
    assert named is not None
    assert named.settle_day == date(2026, 12, 3)


async def test_every_question_is_written_down_before_the_wait(system: System) -> None:
    system.erp.fault(REFERENCE, "lost_request")
    await system.database.set_mode(Mode.ASSISTED, "test")
    async with system.worker():
        handle = await system.start(system.invoice())
        await system.until(handle, Phase.AWAITING_REVIEW)
        events = await system.database.events(handle.id)
        [asked] = [e for e in events if e.action == "asked"]
        assert (asked.data["kind"], asked.data["question"]) == ("review", 1)
        assert asked.data["reason"] == "assisted mode"
        assert len(asked.data["checks"]) == len(checks())  # type: ignore[arg-type]

        await system.approve(handle)
        await system.until(handle, Phase.UNRESOLVED)
        events = await system.database.events(handle.id)
        [approved] = [e for e in events if e.action == "approved"]
        assert approved.data["question"] == 1
        ledger = [e for e in events if e.action == "asked" and e.data["kind"] == "ledger"]
        assert [e.data["question"] for e in ledger] == [1]

        system.erp.close_day()
        day = date.fromisoformat(system.erp.http.get("/api/societe").json()["JOUR_COMPTABLE"])
        evidence = LedgerEvidence(attempt=1, name="Claire", day=day - timedelta(days=1), reason="r")
        await handle.execute_update(InvoiceWorkflow.resolve, evidence)
        await handle.result()

    events = await system.database.events(handle.id)
    [accepted] = [e for e in events if e.action == "ledger accepted"]
    assert (accepted.data["kind"], accepted.data["question"]) == ("ledger", 1)


async def test_nobody_is_waited_for_before_the_question_is_written(system: System) -> None:
    down = True
    records = 0

    async def outage(point: str) -> None:
        nonlocal records
        if point == Point.RECORD_BEFORE:
            records += 1
            if records > 1 and down:  # the first record is the decision
                raise RuntimeError("the database is away")

    await system.database.set_mode(Mode.ASSISTED, "test")
    async with system.worker(outage):
        handle = await system.start(system.invoice())
        async with asyncio.timeout(60):
            while records < 3:
                await asyncio.sleep(0.1)
        status = await handle.query(InvoiceWorkflow.status)
        assert status.phase is not Phase.AWAITING_REVIEW
        down = False
        await system.until(handle, Phase.AWAITING_REVIEW)

    events = await system.database.events(handle.id)
    assert [e.action for e in events if e.action == "asked"] == ["asked"]
