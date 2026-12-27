"""The posting protocol. ``dispatch`` is the only code that writes to the ERP."""

import asyncio

import httpx
from pydantic import BaseModel, ValidationError, model_validator
from temporalio import activity
from temporalio.exceptions import ApplicationError

from bap.contracts import CheckResult, Money, PostingRequest, PostingState
from bap.db.store import Database, Event, Posting
from bap.erp_client import (
    DayNotClosed,
    ErpClient,
    LedgerEntry,
    PostingOutcomeUnknown,
    PostingRejected,
)
from bap.workflow import posting as rules
from bap.workflow.activities import load_records, named_orders
from bap.workflow.models import (
    Attempt,
    Dispatch,
    Dispatched,
    PostingView,
    Prepare,
    Prepared,
    Reconciled,
    Release,
    Resolve,
    Resolved,
    Values,
)
from bap.workflow.probes import Point, Probe, no_probe
from bap.workflow.steps import Steps

ROUNDS = 5


class Timing(BaseModel, frozen=True):
    """Seconds."""

    commit_delay: float = 30.0
    """The ERP's documented limit for a booking to appear after its response was lost."""
    margin: float = 30.0
    poll: float = 5.0
    http_timeout: float = 10.0
    """For the whole request."""
    send_deadline: float = 5.0
    """A dispatch that has not started to send this long after its mark does not send."""

    @model_validator(mode="after")
    def _window_covers_the_send(self) -> "Timing":
        if self.margin < self.send_deadline + self.http_timeout:
            raise ValueError("the margin must cover the send deadline and the HTTP timeout")
        return self


def _owner() -> tuple[str, str]:
    info = activity.info()
    return str(info.workflow_id), str(info.workflow_run_id)


def _stopped(posting: Posting, same_workflow: bool) -> str:
    who = "an earlier run of this workflow" if same_workflow else f"workflow {posting.workflow_id}"
    why = f": {posting.detail}" if posting.detail else ""
    return f"{who} left this posting {posting.state}{why}"


def _in_the_ledger(row: Posting) -> str:
    number = row.request.invoice_number
    if row.erp_entry_id is not None:
        return f"this file is already in the ledger as number {number}, entry {row.erp_entry_id}"
    return f"this file may already be in the ledger as number {number} ({row.state})"


def _header(values: Values) -> PostingRequest:
    """The key and the header of an invoice, with nothing booked."""
    assert values.supplier_id is not None
    assert values.number is not None
    assert values.issue_date is not None
    assert values.currency is not None
    assert values.total_net is not None
    assert values.total_vat is not None
    assert values.total_gross is not None
    key = rules.business_key(values)
    return PostingRequest(
        business_key=key,
        reference=rules.reference_for(key),
        supplier_id=values.supplier_id,
        invoice_number=values.number,
        issue_date=values.issue_date,
        order_numbers=(),
        lines=(),
        total_net=Money(amount=values.total_net, currency=values.currency),
        total_vat=Money(amount=values.total_vat, currency=values.currency),
        total_gross=Money(amount=values.total_gross, currency=values.currency),
    )


def view(posting: Posting) -> PostingView:
    return PostingView(
        business_key=posting.request.business_key,
        reference=posting.request.reference,
        state=posting.state,
        attempt=posting.attempt,
        erp_entry_id=posting.erp_entry_id,
        detail=posting.detail,
    )


class PostingActivities:
    def __init__(
        self,
        database: Database,
        steps: Steps,
        erp_url: str,
        timing: Timing,
        probe: Probe = no_probe,
    ) -> None:
        self.database = database
        self.steps = steps
        self.erp_url = erp_url
        self.timing = timing
        self.probe = probe

    def _erp(self) -> ErpClient:
        return ErpClient(self.erp_url, timeout=self.timing.http_timeout)

    async def _current(self, business_key: str) -> Posting:
        posting = await self.database.posting(business_key)
        assert posting is not None
        return posting

    @activity.defn
    async def adopt(self) -> PostingView | None:
        """Take over a posting that an earlier run of this workflow left in flight."""
        await self.probe(Point.ADOPT_BEFORE)
        workflow_id, run_id = _owner()
        key = await self.database.in_flight_of_earlier_runs(workflow_id, run_id)
        if key is None:
            # A second execution of this activity finds the row already ours.
            key = await self.database.in_flight_of_run(workflow_id, run_id)
        if key is None:
            return None
        await self.database.take_over(key, workflow_id, run_id)
        posting = await self._current(key)
        await self.probe(Point.ADOPT_AFTER)
        return view(posting)

    @activity.defn
    async def prepare(self, order: Prepare) -> Prepared:
        """Look, then reserve if nothing has changed: the only way to a dispatch.

        The ERP is read once, with no lock held. Then our other rows are read with the
        supplier's revision, the checks run on both, and ``reserve`` writes the READY row only
        if the revision has not moved. So a row that others have read never changes under them.
        """
        await self.probe(Point.PREPARE_BEFORE)
        owner = _owner()
        key = rules.business_key(order.values)
        # What this file was posted as may have another key: a number, total or supplier that
        # was misread once and corrected. The workflow id finds those rows.
        rows = await self.database.rows_of_workflow(owner[0], key)
        stopped = (PostingState.READY, PostingState.VOID, PostingState.REJECTED)
        in_flight = (PostingState.DISPATCHED, PostingState.UNRESOLVED)
        # First what is in flight and must be followed, then what is in the ledger.
        for other in sorted(rows, key=lambda r: (r.state not in in_flight, r.state in stopped)):
            match other.state:
                case PostingState.READY | PostingState.VOID | PostingState.REJECTED:
                    if other.run_id == owner[1]:
                        continue  # ``reserve`` retires it
                    if order.approved_by is None or order.asked_about != Attempt(
                        business_key=other.request.business_key, attempt=other.attempt
                    ):
                        note = f"{_stopped(other, True)} (number {other.request.invoice_number})"
                        return Prepared(earlier=view(other), note=note)
                    await self._adopt_stopped(other, owner)
                case PostingState.DISPATCHED | PostingState.UNRESOLVED:
                    return await self._follow_other(other, owner)
                case _:
                    return await self._refused(other, owner, _in_the_ledger(other))
        before = await self.database.posting(key)
        asked = before is not None and order.asked_about == Attempt(
            business_key=key, attempt=before.attempt
        )
        person = order.approved_by if asked else None
        if before is not None:
            same_workflow = before.workflow_id == owner[0]
            same_run = same_workflow and before.run_id == owner[1]
            match before.state:
                case PostingState.VOID | PostingState.REJECTED:
                    # Our own run goes on after what it did not send. Anything else asks.
                    own = same_run and before.state is PostingState.VOID
                    if not own and person is None:
                        if same_run:
                            return Prepared(posting=view(before))
                        return Prepared(earlier=view(before), note=_stopped(before, same_workflow))
                case _ if not same_workflow:
                    return await self._refused(before, owner)
                case PostingState.READY:
                    if not same_run and person is None:
                        return Prepared(earlier=view(before), note=_stopped(before, True))
                case PostingState.DISPATCHED | PostingState.UNRESOLVED:
                    if not same_run:
                        await self.database.take_over(key, *owner)
                    return Prepared(posting=view(await self._current(key)))
                case PostingState.CONFIRMED | PostingState.DISCREPANT:
                    if not same_run:
                        return await self._refused(before, owner)
                    return Prepared(posting=view(before))

        reading = rules.with_values(order.reading, order.corrections)
        doc = reading.xml or reading.page
        assert doc is not None
        supplier_id = order.values.supplier_id
        assert supplier_id is not None
        # Noted before the ERP is read: it shows these. Every other row is added to its books,
        # also one that is confirmed meanwhile. Counted twice, it only asks a person.
        settled = await self.database.settled_of_supplier(supplier_id)
        async with self._erp() as erp:
            records = await load_records(erp, supplier_id, named_orders(doc))

        for _ in range(ROUNDS):
            revision = await self.database.revision(supplier_id)
            others = await self.database.requests_of_supplier(supplier_id, key, owner[0])
            books = rules.with_our_rows(
                records, [other for other in others if other.business_key not in settled]
            )
            request = rules.build_request(order.values, doc, order.link, books)
            checks = await self.steps.run_checks(
                order.document, reading, books, order.received_on, order.link
            )
            changed = rules.worse(order.seen, checks)
            missing = rules.not_booked(doc, request)
            if missing == order.shown_not_booked:
                missing = ()
            if changed or missing:
                return await self._stop(owner, key, checks if changed else (), changed, missing)
            checked = rules.payload_hash(request)
            row = await self.database.reserve(
                request,
                checked,
                *owner,
                revision=revision,
                attempt=None if before is None else before.attempt,
                person=person,
            )
            if row is None:
                continue
            if row.request.business_key != key and row.workflow_id == owner[0]:
                # ``reserve`` wrote nothing: another row of ours may be in the ledger.
                if row.state in in_flight:
                    return await self._follow_other(row, owner)
                if row.state in (PostingState.CONFIRMED, PostingState.DISCREPANT):
                    return await self._refused(row, owner, _in_the_ledger(row))
            unsent = row.state in (PostingState.VOID, PostingState.REJECTED)
            if unsent and (row.workflow_id, row.run_id) != owner:
                # Written since we looked, for example a rejection in another file: ask.
                return Prepared(earlier=view(row), note=_stopped(row, row.workflow_id == owner[0]))
            if (row.workflow_id, row.run_id) != owner:
                return await self._refused(row, owner)
            await self.probe(Point.PREPARE_AFTER)
            return Prepared(posting=view(row), payload_hash=checked)
        raise ApplicationError("the supplier's postings kept changing", type="BooksMoving")

    async def _follow_other(self, row: Posting, owner: tuple[str, str]) -> Prepared:
        """A posting of this file under another key may be in flight: follow it, send nothing."""
        key, request = row.request.business_key, row.request
        await self.database.take_over(key, *owner)
        total = request.total_gross
        note = f"under number {request.invoice_number} over {total.amount} {total.currency}"
        return Prepared(posting=view(await self._current(key)), note=note)

    async def _stop(
        self,
        owner: tuple[str, str],
        key: str,
        checks: tuple[CheckResult, ...],
        changed: list[CheckResult],
        missing: tuple[str, ...],
    ) -> Prepared:
        """Nothing is reserved, and what this workflow still held is given up."""
        await self.database.release(owner[0], "stopped before posting, a person is asked")
        await self.database.record(
            Event(
                workflow_id=owner[0],
                step=None,
                actor="system",
                action="changed before posting",
                data={
                    "business_key": key,
                    "checks": [c.model_dump(mode="json") for c in changed],
                    "not_booked": list(missing),
                },
            )
        )
        await self.probe(Point.PREPARE_AFTER)
        return Prepared(changed=checks, not_booked=missing)

    async def _adopt_stopped(self, row: Posting, owner: tuple[str, str]) -> None:
        """A person has seen the row under another key that an earlier run left."""
        key = row.request.business_key
        await self.database.take_over(key, *owner)
        # Nothing of the earlier run may send it any more. A VOID or REJECTED row stays.
        await self.database.transition(
            key,
            PostingState.READY,
            PostingState.VOID,
            attempt=row.attempt,
            detail="replaced by a later run",
        )

    async def _refused(
        self, posting: Posting, owner: tuple[str, str], refusal: str = ""
    ) -> Prepared:
        refusal = refusal or (
            f"already posted / being posted by {posting.workflow_id} ({posting.state})"
        )
        await self.database.record(
            Event(
                workflow_id=owner[0],
                step=f"{owner[1]}:refused",
                actor="system",
                action="posting refused",
                data={"business_key": posting.request.business_key, "reason": refusal},
            )
        )
        return Prepared(refusal=refusal)

    @activity.defn
    async def release(self, order: Release) -> None:
        """The workflow ends: free what it reserved and did not send, and keep a rejection."""
        workflow_id, run_id = _owner()
        await self.database.release(workflow_id, order.reason)
        for values in order.rejected:
            request = _header(values)
            await self.database.remember_rejection(
                request, rules.payload_hash(request), workflow_id, run_id, order.reason
            )

    @activity.defn
    async def dispatch(self, order: Dispatch) -> Dispatched:
        """Mark, send once, settle.

        Run it as often as you like: only the call that gets the row from READY to DISPATCHED
        sends. It is still given one attempt, and the workflow reads the row afterwards and
        does not rely on this answer to know what happened.
        """
        await self.probe(Point.DISPATCH_BEFORE)
        clock = asyncio.get_running_loop()
        started = clock.time()
        posting = await self.database.transition(
            order.business_key,
            PostingState.READY,
            PostingState.DISPATCHED,
            attempt=order.attempt,
            actor=order.approved_by or "system",
            person_approved=order.approved_by is not None,
            payload_hash=order.payload_hash,
        )
        if posting is None:
            return await self._why_not(order)
        await self.probe(Point.AFTER_MARK)
        async with self._erp() as erp:
            await self.probe(Point.BEFORE_SEND)
            # Reconciliation stops looking a fixed time after the mark. A process that stalled
            # here must not send after that. Its own clock stands still while the machine is
            # suspended, so the database's clock is asked as well.
            row = await self._current(order.business_key)
            late = (
                row.state is not PostingState.DISPATCHED
                or row.attempt != order.attempt
                or row.age is None
                or row.age >= self.timing.send_deadline
                or clock.time() - started >= self.timing.send_deadline
            )
            if late:
                return Dispatched(reason="too late to send")
            entry_id, refusal = None, None
            try:
                async with asyncio.timeout(self.timing.http_timeout):
                    entry_id = await erp.post(row.request)
            except PostingRejected as error:
                refusal = str(error)
            except (PostingOutcomeUnknown, TimeoutError):
                pass
            await self.probe(Point.AFTER_SEND)
        if entry_id is not None or refusal is not None:
            await self.probe(Point.BEFORE_SETTLE)
            await self.database.transition(
                order.business_key,
                PostingState.DISPATCHED,
                PostingState.REJECTED if entry_id is None else PostingState.CONFIRMED,
                attempt=order.attempt,
                detail=refusal or "",
                erp_entry_id=entry_id,
            )
        await self.probe(Point.DISPATCH_AFTER)
        return Dispatched()

    async def _why_not(self, order: Dispatch) -> Dispatched:
        row = await self._current(order.business_key)
        ready = row.state is PostingState.READY and row.attempt == order.attempt
        if row.state is PostingState.VOID or (ready and row.payload_hash != order.payload_hash):
            return Dispatched(reason="the posting changed after it was checked", stale=True)
        settings = await self.database.settings()
        if settings.kill_switch:
            return Dispatched(reason="the kill switch stopped the posting")
        return Dispatched(reason=f"the posting was not sent in {settings.mode} mode")

    @activity.defn
    async def close_attempt(self, order: Attempt) -> PostingView:
        """After a dispatch, however it ended: say what the row says.

        A row still READY was not sent. It becomes VOID, so that it holds no goods and a
        delayed execution of the same dispatch cannot send it later.
        """
        await self.probe(Point.CLOSE_BEFORE)
        await self.database.transition(
            order.business_key,
            PostingState.READY,
            PostingState.VOID,
            attempt=order.attempt,
            detail="not sent",
        )
        posting = await self._current(order.business_key)
        await self.probe(Point.CLOSE_AFTER)
        return view(posting)

    @activity.defn
    async def reconcile(self, order: Attempt) -> Reconciled:
        """One search of the ERP by our reference."""
        await self.probe(Point.RECONCILE_BEFORE)
        posting = await self._current(order.business_key)
        if posting.state is PostingState.DISPATCHED and posting.attempt == order.attempt:
            posting = await self._search(posting)
        await self.probe(Point.RECONCILE_AFTER)
        return Reconciled(posting=view(posting), wait=self.timing.poll)

    async def _search(self, posting: Posting) -> Posting:
        # Judged before the search: "not found" counts only if the search began after the window.
        assert posting.age is not None
        expired = posting.age >= self.timing.commit_delay + self.timing.margin
        entries: tuple[LedgerEntry, ...] = ()
        missing = "not found in the ERP after the commit delay"
        try:
            async with self._erp() as erp:
                entries = await erp.search(posting.request.reference)
        except (httpx.HTTPError, ValidationError) as error:
            missing = f"the ERP could not be searched: {type(error).__name__}"
        entry_id, doubt = None, missing
        if entries:
            entry_id, doubt = rules.compare(posting.request, entries)
        elif not expired:
            return posting
        day = None
        if entry_id is None:
            try:
                async with self._erp() as erp:
                    day = await erp.accounting_day()
            except (httpx.HTTPError, ValidationError):
                day = None  # read when the person answers
        await self.database.transition(
            posting.request.business_key,
            PostingState.DISPATCHED,
            PostingState.UNRESOLVED if entry_id is None else PostingState.CONFIRMED,
            attempt=posting.attempt,
            detail=doubt,
            erp_entry_id=entry_id,
            settle_day=day,
        )
        return await self._current(posting.request.business_key)

    @activity.defn
    async def resolve_from_ledger(self, order: Resolve) -> Resolved:
        """Settle an UNRESOLVED posting on the ERP's closed ledger, or say why not."""
        await self.probe(Point.RESOLVE_BEFORE)
        posting = await self._current(order.business_key)
        refusal = ""
        # Anything else was settled by an earlier execution of this activity.
        if posting.state is PostingState.UNRESOLVED and posting.attempt == order.attempt:
            refusal = await self._resolve(posting, order)
            posting = await self._current(order.business_key)
        await self.probe(Point.RESOLVE_AFTER)
        return Resolved(posting=view(posting), refusal=refusal)

    async def _resolve(self, posting: Posting, order: Resolve) -> str:
        key, day = order.business_key, order.evidence.day
        settle_day = posting.settle_day
        if settle_day is None:
            async with self._erp() as erp:
                settle_day = await erp.accounting_day()
            await self.database.set_settle_day(key, order.attempt, settle_day)
        if day < settle_day:
            return await self._refuse(
                posting,
                order,
                f"the ledger of {day} cannot show that the invoice never arrived: "
                f"the day {settle_day} or a later one is needed",
            )
        async with self._erp() as erp:
            try:
                journal = await erp.journal(day)
            except DayNotClosed:
                return await self._refuse(posting, order, f"the day {day} is not closed")
            # The journal covers one day. The search covers every day, and after the close it
            # includes everything the ERP had accepted.
            found = {e.entry_id: e for e in await erp.search(posting.request.reference)}
        found |= {e.entry_id: e for e in journal if e.reference == posting.request.reference}
        entry_id, detail = None, f"ledger of {day}: {order.evidence.reason}"
        named = order.evidence.entry_id
        settled = PostingState.CONFIRMED
        if named is not None:
            # A named entry only ever confirms. It never leads to a resubmission.
            if named not in found:
                listed = ", ".join(found) or "none"
                return await self._refuse(
                    posting,
                    order,
                    f"no entry {named} under our reference; entries found: {listed}",
                )
            exact, doubt = rules.compare(posting.request, list(found.values()))
            differs = rules.differences(posting.request, found[named])
            entry_id = named
            if exact is None:
                settled = PostingState.DISCREPANT
            detail = "; ".join(
                part
                for part in (
                    f"ledger of {day}: {order.evidence.name} chose entry {named}",
                    doubt,
                    differs and f"it says {differs}",
                    order.evidence.reason,
                )
                if part
            )
        elif found:
            entry_id, doubt = rules.compare(posting.request, list(found.values()))
            if entry_id is None:
                return await self._refuse(posting, order, doubt)
        await self.database.transition(
            key,
            PostingState.UNRESOLVED,
            PostingState.READY if entry_id is None else settled,
            attempt=order.attempt,
            actor=order.evidence.name,
            detail=detail,
            erp_entry_id=entry_id,
        )
        return ""

    async def _refuse(self, posting: Posting, order: Resolve, refusal: str) -> str:
        await self.database.record(
            Event(
                workflow_id=posting.workflow_id,
                step=None,
                actor=order.evidence.name,
                action="ledger refused",
                data={"day": order.evidence.day.isoformat(), "reason": refusal},
            )
        )
        return refusal
