"""One invoice, from arrival to posted once, held, or unresolved and shown to a person."""

import json
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, is_cancelled_exception

with workflow.unsafe.imports_passed_through():
    from bap.contracts import (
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
        Dispatch,
        InvoiceInput,
        InvoiceResult,
        LedgerEvidence,
        Matched,
        Note,
        Phase,
        PostingView,
        Prepare,
        Resolve,
        Review,
        Status,
        Values,
    )
    from bap.workflow.posting_activities import PostingActivities

HEARTBEAT_TIMEOUT = timedelta(seconds=10)
FATAL = ["DocumentMissing", "ValidationError", "IllegalTransition"]
# Reads give up after a few tries, and the workflow decides what that means.
READ = RetryPolicy(maximum_attempts=5, non_retryable_error_types=FATAL)
# Our own bookkeeping is idempotent and must not be lost to an outage of the database.
KEEP = RetryPolicy(maximum_interval=timedelta(minutes=1), non_retryable_error_types=FATAL)
ONCE = RetryPolicy(maximum_attempts=1)
_NOT_CONFIRMED = (CheckStatus.FAILED, CheckStatus.MISSING)
SHORT = timedelta(seconds=30)
LONG = timedelta(minutes=5)


@workflow.defn
class InvoiceWorkflow:
    def __init__(self) -> None:
        self._status = Status(phase=Phase.READING)
        self._review: Review | None = None
        self._posting: PostingView | None = None
        self._resolving = False
        self._resolved: tuple[PostingView, str] | None = None
        self._released_by: str | None = None
        self._notes = 0

    @workflow.run
    async def run(self, invoice: InvoiceInput) -> InvoiceResult:
        result = await self._process(invoice)
        await self._note("system", "finished", result.model_dump_json())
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

    # --- the steps ----------------------------------------------------------------------------

    async def _process(self, invoice: InvoiceInput) -> InvoiceResult:
        try:
            matched, reading = await self._read(invoice)
            decided = await workflow.execute_activity_method(
                ReadingActivities.decide,
                matched,
                start_to_close_timeout=SHORT,
                schedule_to_close_timeout=LONG,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=READ,
            )
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise
            return _held(f"the invoice could not be read or checked: {error.cause}")
        decision = decided.decision
        values = matched.values
        self._update(decision=decision, checks=decision.checks, values=values)
        await self._note(
            "system",
            "decided",
            json.dumps({"mode": decided.mode, "decision": decision.model_dump(mode="json")}),
        )

        approves = decision.outcome is Outcome.APPROVE
        if decided.mode is Mode.SHADOW:
            would = "post" if approves and not values.missing() else "hold"
            await self._note("system", f"shadow: would {would}", values.model_dump_json())
            return _held(f"shadow mode: would {would}")

        approved_by: str | None = None
        refused: Attempt | None = None
        why = ""
        seen = decision.checks
        corrections = Values()
        if decided.mode is Mode.ASSISTED:
            why = "assisted mode"
        elif not approves:
            why = "the checks hold the invoice"
        elif decided.kill_switch:
            why = "the kill switch is on"
        elif values.missing():
            why = f"values are missing: {values.missing()}"

        while True:
            if why:
                review = await self._ask(why)
                values = values.corrected(review.corrections)
                corrections = corrections.corrected(review.corrections)
                seen = self._status.checks
                self._update(values=values)
                if not review.approve:
                    return _held(f"rejected by {review.name}: {review.reason}")
                approved_by = review.name
                why = ""
            try:
                prepared = await workflow.execute_activity_method(
                    PostingActivities.prepare,
                    Prepare(
                        document=invoice.document,
                        received_on=invoice.received_on,
                        reading=reading,
                        link=matched.link,
                        values=values,
                        corrections=corrections,
                        seen=seen,
                        refused=refused,
                        approved_by=approved_by,
                    ),
                    start_to_close_timeout=SHORT,
                    schedule_to_close_timeout=LONG,
                    heartbeat_timeout=HEARTBEAT_TIMEOUT,
                    retry_policy=READ,
                )
            except ActivityError as error:
                if is_cancelled_exception(error):
                    raise
                why = f"the posting could not be prepared: {error.cause}"
                continue
            if prepared.posting is None:
                return _held(prepared.refusal)
            if prepared.changed:
                names = [c.name.value for c in prepared.changed if c.status in _NOT_CONFIRMED]
                self._update(checks=prepared.changed)
                why = f"the checks changed before posting: {', '.join(names)}"
                continue
            posting, why = await self._post(prepared.posting, approved_by)
            if posting.state is PostingState.CONFIRMED:
                return InvoiceResult(
                    state=FinalState.POSTED,
                    reason="posted",
                    reference=posting.reference,
                    erp_entry_id=posting.erp_entry_id,
                )
            if posting.state is PostingState.REJECTED:
                # A person may have it sent again, or corrected, or reject it.
                refused = Attempt(business_key=posting.business_key, attempt=posting.attempt)
                why = f"the ERP refused the invoice: {posting.detail}"
            if posting.state is PostingState.READY and not why:
                # Released on the ledger. It is sent again after another look at the books.
                assert self._released_by is not None
                approved_by = self._released_by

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

    async def _ask(self, why: str) -> Review:
        """Wait, without limit, for a person to approve or reject."""
        self._review = None
        self._update(phase=Phase.AWAITING_REVIEW, detail=why)
        await workflow.wait_condition(lambda: self._review is not None)
        review = self._review
        assert review is not None
        self._update(phase=Phase.POSTING, detail="")
        action = "approved" if review.approve else "rejected"
        decision = self._status.decision
        await self._note(
            review.name,
            action,
            json.dumps(
                {
                    "asked_because": why,
                    "review": review.model_dump(mode="json"),
                    "decision": None if decision is None else decision.model_dump(mode="json"),
                }
            ),
        )
        return review

    async def _post(self, posting: PostingView, approved_by: str | None) -> tuple[PostingView, str]:
        """Dispatch once and follow the posting until it is settled.

        It comes back READY if nothing was sent, with the reason, or if the ledger released it,
        with no reason.
        """
        while True:
            self._posting = posting
            self._update(reference=posting.reference, detail=posting.detail)
            attempt = Attempt(business_key=posting.business_key, attempt=posting.attempt)
            match posting.state:
                case PostingState.READY:
                    self._update(phase=Phase.POSTING)
                    why = await self._dispatch(attempt, approved_by)
                    posting = await workflow.execute_activity_method(
                        PostingActivities.close_attempt,
                        attempt,
                        start_to_close_timeout=SHORT,
                        heartbeat_timeout=HEARTBEAT_TIMEOUT,
                        retry_policy=KEEP,
                    )
                    if posting.state is PostingState.READY:
                        return posting, why or "the posting was not sent"
                case PostingState.DISPATCHED:
                    self._update(phase=Phase.RECONCILING)
                    answer = await workflow.execute_activity_method(
                        PostingActivities.reconcile,
                        attempt,
                        start_to_close_timeout=SHORT,
                        heartbeat_timeout=HEARTBEAT_TIMEOUT,
                        retry_policy=KEEP,
                    )
                    posting = answer.posting
                    if posting.state is PostingState.DISPATCHED:
                        await workflow.sleep(answer.wait)
                case PostingState.UNRESOLVED:
                    self._update(phase=Phase.UNRESOLVED)
                    await workflow.wait_condition(lambda: self._resolved is not None)
                    assert self._resolved is not None
                    posting, self._released_by = self._resolved
                    self._resolved = None
                    if posting.state is PostingState.READY:
                        return posting, ""
                case PostingState.CONFIRMED | PostingState.REJECTED:
                    return posting, ""

    async def _dispatch(self, attempt: Attempt, approved_by: str | None) -> str:
        try:
            return await workflow.execute_activity_method(
                PostingActivities.dispatch,
                Dispatch(**attempt.model_dump(), approved_by=approved_by),
                start_to_close_timeout=timedelta(minutes=1),
                schedule_to_close_timeout=timedelta(minutes=2),
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=ONCE,
            )
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise
            return f"the dispatch failed: {error.cause}"

    async def _note(self, actor: str, action: str, data: str) -> None:
        self._notes += 1
        await workflow.execute_activity_method(
            ReadingActivities.record,
            Note(step=f"note:{self._notes}", actor=actor, action=action, data=data),
            start_to_close_timeout=SHORT,
            heartbeat_timeout=HEARTBEAT_TIMEOUT,
            retry_policy=KEEP,
        )

    def _update(self, **changes: object) -> None:
        self._status = self._status.model_copy(update=changes)


def _held(reason: str) -> InvoiceResult:
    return InvoiceResult(state=FinalState.HELD, reason=reason)
