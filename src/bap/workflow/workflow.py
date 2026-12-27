"""One invoice, from arrival to posted once, held, or unresolved and shown to a person."""

import asyncio
import json
from collections.abc import Coroutine, Sequence
from datetime import timedelta

from pydantic import JsonValue
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, is_cancelled_exception

with workflow.unsafe.imports_passed_through():
    from bap.contracts import (
        CheckResult,
        CheckStatus,
        FinalState,
        InvoiceReading,
        Mode,
        Outcome,
        PostingState,
    )
    from bap.workflow.activities import ReadingActivities
    from bap.workflow.models import (
        Attempt,
        Decided,
        Dispatch,
        Dispatched,
        InvoiceInput,
        InvoiceResult,
        LedgerEvidence,
        Matched,
        Note,
        Phase,
        PostingView,
        Prepare,
        Prepared,
        Release,
        Resolve,
        Review,
        Status,
        Values,
    )
    from bap.workflow.posting_activities import PostingActivities

HEARTBEAT_TIMEOUT = timedelta(seconds=10)
FATAL = ["DocumentMissing", "ValidationError", "IllegalTransition", "BadData"]
# Reads give up after a few tries, and the workflow decides what that means.
READ = RetryPolicy(maximum_attempts=5, non_retryable_error_types=FATAL)
# Our own bookkeeping is idempotent and must not be lost to an outage of the database.
KEEP = RetryPolicy(maximum_interval=timedelta(minutes=1), non_retryable_error_types=FATAL)
ONCE = RetryPolicy(maximum_attempts=1)
RELEASE = "release"
"""The patch that added the release of reservations. Older histories run without it."""
SHORT = timedelta(seconds=30)
LONG = timedelta(minutes=5)


@workflow.defn
class InvoiceWorkflow:
    def __init__(self) -> None:
        self._status = Status(phase=Phase.READING)
        self._review: Review | None = None
        self._resolving = False
        self._resolved: tuple[PostingView, str] | None = None
        self._posting: PostingView | None = None
        self._notes = 0
        self._patched = False
        self._rejected: tuple[Values, ...] = ()

    @workflow.run
    async def run(self, invoice: InvoiceInput) -> InvoiceResult:
        # Asked at the start: runs begun on code between the commits 2338882 and 2a7cc72, which
        # ran only in tests, put the marker later and do not replay (ADR 0002).
        self._patched = workflow.patched(RELEASE)
        try:
            result = await self._process(invoice)
        except BaseException as error:
            if self._patched and is_cancelled_exception(error):
                await _to_the_end(self._release("the workflow was cancelled"))
            raise
        if self._patched:
            # However it ended: a ``prepare`` that was given up on may have left a row.
            await _to_the_end(self._release(result.reason))
        await self._note("system", "finished", result.model_dump(mode="json"))
        self._update(phase=Phase.DONE, detail=result.reason)
        await workflow.wait_condition(workflow.all_handlers_finished)
        return result

    @workflow.query
    def status(self) -> Status:
        return self._status

    # --- a person ---------------------------------------------------------------------------

    @workflow.update
    def review(self, review: Review) -> None:
        self._review = review

    @review.validator
    def _check_review(self, review: Review) -> None:
        if self._status.phase is not Phase.AWAITING_REVIEW or self._review is not None:
            raise ApplicationError("this invoice is not waiting for a review")
        if review.question != self._status.question:
            raise ApplicationError(
                f"this answer is for question {review.question}, "
                f"and the open question is {self._status.question}: read it again"
            )
        missing = self._status.values.corrected(review.corrections).missing()
        if review.approve and missing:
            raise ApplicationError(f"cannot be posted without a correction of: {missing}")

    @workflow.update
    async def resolve(self, evidence: LedgerEvidence) -> PostingState:
        assert self._posting is not None
        order = Resolve(
            business_key=self._posting.business_key,
            attempt=self._posting.attempt,
            evidence=evidence,
        )
        self._resolving = True
        try:
            answer = await workflow.execute_activity_method(
                PostingActivities.resolve_from_ledger,
                order,
                start_to_close_timeout=SHORT,
                schedule_to_close_timeout=LONG,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=READ,
            )
        finally:
            self._resolving = False
        if answer.refusal:
            raise ApplicationError(answer.refusal, type="LedgerRefused")
        self._resolved = (answer.posting, evidence.name)
        return answer.posting.state

    @resolve.validator
    def _check_resolve(self, evidence: LedgerEvidence) -> None:
        waiting = self._status.phase is Phase.UNRESOLVED and self._resolved is None
        if not waiting or self._resolving:
            raise ApplicationError("this invoice is not waiting for the ledger")
        if evidence.attempt != self._status.attempt:
            raise ApplicationError(
                f"this answer is for attempt {evidence.attempt}, "
                f"and the posting is at attempt {self._status.attempt}: read it again"
            )

    # --- the invoice --------------------------------------------------------------------------

    async def _process(self, invoice: InvoiceInput) -> InvoiceResult:
        released = ""
        if self._patched:
            adopted = await _to_the_end(self._adopt())
        else:
            adopted = await self._adopt()
        if adopted is not None:
            if adopted.state is PostingState.CONFIRMED:
                return _posted(adopted)
            if adopted.state is PostingState.DISCREPANT:
                return _discrepant(adopted)
            released = "the ledger released the posting of an earlier run: post it now?"

        try:
            matched, reading = await self._read(invoice)
            decided = await self._decide(matched)
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise
            return _held(f"the invoice could not be read or checked: {error.cause}")

        approves = decided.decision.outcome is Outcome.APPROVE
        missing = matched.values.missing()
        if decided.mode is Mode.SHADOW:
            complete = not missing and not matched.not_booked
            would = "post" if approves and complete else "hold"
            await self._note(
                "system", f"shadow: would {would}", matched.values.model_dump(mode="json")
            )
            return _held(f"shadow mode: would {would}")

        why = released
        if decided.mode is Mode.ASSISTED:
            why = why or "assisted mode"
        elif not approves:
            why = why or "the checks hold the invoice"
        elif decided.kill_switch:
            why = why or "the kill switch is on"
        elif missing:
            why = why or f"values are missing: {missing}"
        return await self._post(invoice, reading, matched, why)

    async def _adopt(self) -> PostingView | None:
        """Follow to its end what an earlier run left in flight."""
        adopted = await workflow.execute_activity_method(
            PostingActivities.adopt,
            start_to_close_timeout=SHORT,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=KEEP,
        )
        if adopted is None:
            return None
        posting, _ = await self._follow(adopted)
        return posting

    async def _post(
        self, invoice: InvoiceInput, reading: InvoiceReading, matched: Matched, why: str
    ) -> InvoiceResult:
        """Ask when there is a reason to, then prepare and send, until the invoice has ended.

        Every dispatch follows its own ``prepare``, which looks at the books again.
        """
        values = matched.values
        corrections = Values()
        seen = self._status.checks
        approved_by: str | None = None
        asked_about: Attempt | None = None
        not_booked: tuple[str, ...] = ()
        shown_not_booked: tuple[str, ...] = ()
        while True:
            if why:
                review = await self._ask(why)
                values = values.corrected(review.corrections)
                corrections = corrections.corrected(review.corrections)
                self._update(values=values)
                if not review.approve:
                    self._rejected = _complete(matched.values, values)
                    return _held(f"rejected by {review.name}: {review.reason}")
                approved_by, seen, why = review.name, self._status.checks, ""
                shown_not_booked = not_booked
            try:
                order = Prepare(
                    document=invoice.document,
                    received_on=invoice.received_on,
                    reading=reading,
                    link=matched.link,
                    values=values,
                    corrections=corrections,
                    seen=seen,
                    asked_about=asked_about,
                    shown_not_booked=shown_not_booked,
                    approved_by=approved_by,
                )
                if self._patched:
                    # A cancellation waits, so that no reservation appears after the release.
                    prepared = await _to_the_end(self._prepare(order))
                else:
                    prepared = await self._prepare(order)
            except ActivityError as error:
                if is_cancelled_exception(error):
                    raise
                why = f"the posting could not be prepared: {error.cause}"
                if self._patched:
                    await self._release(why)
                continue
            if prepared.refusal:
                return _held(prepared.refusal)
            if prepared.changed or prepared.not_booked:
                reasons = list(prepared.not_booked)
                if prepared.changed:
                    self._update(checks=prepared.changed)
                    worse = _not_confirmed(prepared.changed)
                    reasons.insert(0, f"the checks changed before posting: {worse}")
                not_booked = prepared.not_booked
                why = "; ".join(reasons)
                continue
            if prepared.earlier is not None:
                asked_about = _attempt(prepared.earlier)
                # A history from before the note has none.
                state = prepared.earlier.state
                why = prepared.note or f"an earlier run of this workflow left this posting {state}"
                continue
            assert prepared.posting is not None
            # Set when what is followed was posted under another key, before a correction.
            other = prepared.note

            once = self._send_and_follow(
                prepared.posting, prepared.payload_hash, approved_by, other
            )
            # What may be in flight is followed to its end, a ledger answer included. A
            # cancellation takes effect afterwards.
            ended = await (_to_the_end(once) if self._patched else once)
            posting, sent, released_by = ended

            match posting.state:
                case PostingState.CONFIRMED if other:
                    # Not what the person approved, and nothing else may be sent for this file.
                    entry = posting.erp_entry_id
                    return _held(f"this file is already in the ledger {other}, entry {entry}")
                case PostingState.CONFIRMED:
                    return _posted(posting)
                case PostingState.DISCREPANT:
                    return _discrepant(posting)
                case PostingState.REJECTED:
                    # A person may have it sent again, or corrected, or reject it.
                    asked_about = _attempt(posting)
                    why = f"the ERP refused the invoice: {posting.detail}"
                    if other:
                        why = f"the ERP refused the posting {other}: {posting.detail}"
                case _ if released_by is not None and other:
                    # The person released another number than the one that would be sent now: ask.
                    why = _released_another(other, values)
                    await self._release(why)
                case _ if released_by is not None:
                    # Released on the ledger. It is sent again after another look at the books.
                    approved_by = released_by
                case _:
                    # Nothing was sent. A row that changed under us is simply prepared again.
                    why = "" if sent.stale else sent.reason or "the posting was not sent"

    # --- the posting --------------------------------------------------------------------------

    async def _send_and_follow(
        self, posting: PostingView, payload_hash: str, approved_by: str | None, other: str
    ) -> tuple[PostingView, Dispatched, str | None]:
        """Send if it is READY, settle it, and say who released it on the ledger, if anyone."""
        sent = Dispatched()
        if posting.state is PostingState.READY:
            posting, sent = await self._send(posting, payload_hash, approved_by)
        released_by = None
        if posting.state is not PostingState.READY:
            posting, released_by = await self._follow(posting, other)
        return posting, sent, released_by

    async def _send(
        self, posting: PostingView, payload_hash: str, approved_by: str | None
    ) -> tuple[PostingView, Dispatched]:
        """One dispatch, followed until the row has left DISPATCHED. A cancellation waits."""
        return await _to_the_end(self._dispatch_and_settle(posting, payload_hash, approved_by))

    async def _dispatch_and_settle(
        self, posting: PostingView, payload_hash: str, approved_by: str | None
    ) -> tuple[PostingView, Dispatched]:
        self._show(posting, Phase.POSTING)
        attempt = _attempt(posting)
        try:
            sent = await workflow.execute_activity_method(
                PostingActivities.dispatch,
                Dispatch(
                    **attempt.model_dump(), payload_hash=payload_hash, approved_by=approved_by
                ),
                start_to_close_timeout=timedelta(minutes=1),
                schedule_to_close_timeout=timedelta(minutes=2),
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=ONCE,
            )
        except ActivityError as error:
            sent = Dispatched(reason=f"the dispatch failed: {error.cause}")
        posting = await workflow.execute_activity_method(
            PostingActivities.close_attempt,
            attempt,
            start_to_close_timeout=SHORT,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=KEEP,
        )
        return await self._reconcile(posting), sent

    async def _reconcile(self, posting: PostingView) -> PostingView:
        while posting.state is PostingState.DISPATCHED:
            self._show(posting, Phase.RECONCILING)
            answer = await workflow.execute_activity_method(
                PostingActivities.reconcile,
                _attempt(posting),
                start_to_close_timeout=SHORT,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=KEEP,
            )
            posting = answer.posting
            if posting.state is PostingState.DISPATCHED:
                await workflow.sleep(answer.wait)
        return posting

    async def _follow(
        self, posting: PostingView, other: str = ""
    ) -> tuple[PostingView, str | None]:
        """Settle a posting that may have been sent, without sending.

        ``other`` says as what it was posted, if not as the values that the person sees. Also
        return who released it on the ledger, if someone did.
        """
        posting = await _to_the_end(self._reconcile(posting))
        released_by = None
        while posting.state is PostingState.UNRESOLVED:
            why = posting.detail or "the outcome is unknown"
            if other:
                why = f"this file was sent {other}: {why}"
            await self._record_question("ledger", posting.attempt, why)
            self._show(posting, Phase.UNRESOLVED)
            self._update(detail=why)
            await workflow.wait_condition(lambda: self._resolved is not None)
            assert self._resolved is not None
            answered = posting.attempt
            posting, name = self._resolved
            self._resolved = None
            self._update(phase=Phase.POSTING)
            await self._note(
                name,
                "ledger accepted",
                {"kind": "ledger", "question": answered, "state": posting.state},
            )
            released_by = name if posting.state is PostingState.READY else None
        return posting, released_by

    def _show(self, posting: PostingView, phase: Phase) -> None:
        self._posting = posting
        self._update(
            phase=phase,
            reference=posting.reference,
            detail=posting.detail,
            attempt=posting.attempt,
        )

    # --- the steps ----------------------------------------------------------------------------

    async def _read(self, invoice: InvoiceInput) -> tuple[Matched, InvoiceReading]:
        await workflow.execute_activity_method(
            ReadingActivities.receive,
            invoice,
            start_to_close_timeout=SHORT,
            schedule_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )
        xml = await workflow.execute_activity_method(
            ReadingActivities.parse,
            invoice,
            start_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )
        page = await workflow.execute_activity_method(
            ReadingActivities.extract,
            invoice,
            start_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )
        reading = await workflow.execute_activity_method(
            ReadingActivities.verify,
            args=[invoice, xml, page],
            start_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )
        matched: Matched = await workflow.execute_activity_method(
            ReadingActivities.match,
            args=[invoice, reading],
            start_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )
        return matched, reading

    async def _decide(self, matched: Matched) -> Decided:
        decided = await workflow.execute_activity_method(
            ReadingActivities.decide,
            matched,
            start_to_close_timeout=SHORT,
            schedule_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )
        decision = decided.decision
        self._update(decision=decision, checks=decision.checks, values=matched.values)
        await self._note(
            "system",
            "decided",
            {"mode": decided.mode, "decision": decision.model_dump(mode="json")},
        )
        return decided

    async def _prepare(self, order: Prepare) -> Prepared:
        return await workflow.execute_activity_method(
            PostingActivities.prepare,
            order,
            start_to_close_timeout=SHORT,
            schedule_to_close_timeout=LONG,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=READ,
        )

    async def _release(self, reason: str) -> None:
        # A ledger answer that is still running may yet make a row READY.
        await workflow.wait_condition(workflow.all_handlers_finished)
        await workflow.execute_activity_method(
            PostingActivities.release,
            Release(reason=reason, rejected=self._rejected),
            start_to_close_timeout=SHORT,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=KEEP,
        )

    async def _ask(self, why: str) -> Review:
        """Wait, without limit, for a person to approve or reject."""
        question = self._status.question + 1
        await self._record_question("review", question, why)
        self._review = None
        self._update(phase=Phase.AWAITING_REVIEW, detail=why, question=question)
        await workflow.wait_condition(lambda: self._review is not None)
        review = self._review
        assert review is not None
        self._update(phase=Phase.POSTING, detail="")
        decision = self._status.decision
        await self._note(
            review.name,
            "approved" if review.approve else "rejected",
            {
                "kind": "review",
                "question": question,
                "asked_because": why,
                "review": review.model_dump(mode="json"),
                "decision": None if decision is None else decision.model_dump(mode="json"),
            },
        )
        return review

    async def _record_question(self, kind: str, question: int, why: str) -> None:
        """Written before the wait, so that our database knows who is waited for."""
        await self._note(
            "system",
            "asked",
            {
                "kind": kind,
                "question": question,
                "reason": why,
                "checks": [c.model_dump(mode="json") for c in self._status.checks],
            },
        )

    async def _note(self, actor: str, action: str, data: dict[str, JsonValue]) -> None:
        self._notes += 1
        await workflow.execute_activity_method(
            ReadingActivities.record,
            Note(step=f"note:{self._notes}", actor=actor, action=action, data=json.dumps(data)),
            start_to_close_timeout=SHORT,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=KEEP,
        )

    def _update(self, **changes: object) -> None:
        self._status = self._status.model_copy(update=changes)


async def _to_the_end[T](work: Coroutine[object, object, T]) -> T:
    """Let ``work`` finish even if the workflow is cancelled, then pass the cancellation on."""
    task = asyncio.create_task(work)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return task.result()


def _complete(*versions: Values) -> tuple[Values, ...]:
    """Those that have a key, once each."""
    whole = [v for v in versions if not v.missing()]
    return tuple(v for position, v in enumerate(whole) if v not in whole[:position])


def _released_another(other: str, values: Values) -> str:
    now = f"{values.number} over {values.total_gross} {values.currency}"
    return f"the ledger released the posting {other}: post this invoice as number {now}?"


def _attempt(posting: PostingView) -> Attempt:
    return Attempt(business_key=posting.business_key, attempt=posting.attempt)


def _not_confirmed(checks: Sequence[CheckResult]) -> str:
    worse = (CheckStatus.FAILED, CheckStatus.MISSING)
    return ", ".join(c.name.value for c in checks if c.status in worse)


def _posted(posting: PostingView) -> InvoiceResult:
    return InvoiceResult(
        state=FinalState.POSTED,
        reason="posted",
        reference=posting.reference,
        erp_entry_id=posting.erp_entry_id,
    )


def _discrepant(posting: PostingView) -> InvoiceResult:
    return InvoiceResult(
        state=FinalState.DISCREPANT,
        reason=posting.detail,
        reference=posting.reference,
        erp_entry_id=posting.erp_entry_id,
    )


def _held(reason: str) -> InvoiceResult:
    return InvoiceResult(state=FinalState.HELD, reason=reason)
