"""The posting protocol. ``dispatch`` is the only code that writes to the ERP."""

import asyncio

import httpx
from pydantic import BaseModel, ValidationError, model_validator
from temporalio import activity

from bap.contracts import CheckResult, PostingState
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
    PostingView,
    Prepare,
    Prepared,
    Reconciled,
    Resolve,
    Resolved,
)
from bap.workflow.probes import Point, Probe, no_probe
from bap.workflow.steps import Steps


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
    async def prepare(self, order: Prepare) -> Prepared:
        """Reserve first, then look: the only way to a dispatch.

        1. Write our READY row and commit it.
        2. Read our other rows of this supplier that are posted or may still be.
        3. Read the ERP.
        4. Run the ten checks again on the books with those rows added.

        This order needs no lock. Of two invoices that arrive together, at least one reads the
        rows after the other has written its own, so at least one sees the other. There is no
        rule for who wins: if both see each other, both go to a person.
        """
        await self.probe(Point.PREPARE_BEFORE)
        info = activity.info()
        owner = (str(info.workflow_id), str(info.workflow_run_id))
        key = rules.business_key(order.values)
        posting = await self.database.posting(key)
        ours = posting is None or (posting.workflow_id, posting.run_id) == owner
        reopen = (
            ours
            and posting is not None
            and posting.state is PostingState.REJECTED
            and order.approved_by is not None
            and order.refused == Attempt(business_key=key, attempt=posting.attempt)
        )
        changed: list[CheckResult] = []
        checks: tuple[CheckResult, ...] = ()
        if reopen or (ours and (posting is None or posting.state is PostingState.READY)):
            reading = rules.with_values(order.reading, order.corrections)
            doc = reading.xml or reading.page
            assert doc is not None
            supplier_id = order.values.supplier_id
            assert supplier_id is not None

            # The row others will see needs its billed lines, so the books are read for them
            # first. This read is not part of the look.
            async with self._erp() as erp:
                records = await load_records(erp, supplier_id)
            request = rules.build_request(order.values, doc, order.link, records)
            if reopen:
                assert posting is not None
                assert order.approved_by is not None
                await self.database.transition(
                    key,
                    PostingState.REJECTED,
                    PostingState.READY,
                    attempt=posting.attempt,
                    actor=order.approved_by,
                    owner=owner,
                )
            posting = await self.database.prepare(request, rules.payload_hash(request), *owner)

            if (posting.workflow_id, posting.run_id) == owner:
                others = await self.database.requests_of_supplier(supplier_id, key)
                async with self._erp() as erp:
                    records = await load_records(erp, supplier_id, named_orders(doc))
                books = rules.with_our_rows(records, others)
                request = rules.build_request(order.values, doc, order.link, books)
                posting = await self.database.prepare(request, rules.payload_hash(request), *owner)
                checks = await self.steps.run_checks(
                    order.document, reading, books, order.received_on, order.link
                )
                changed = rules.worse(order.seen, checks)
        assert posting is not None
        if (posting.workflow_id, posting.run_id) != owner:
            refusal = f"already posted / being posted by {posting.workflow_id} ({posting.state})"
            await self.database.record(
                Event(
                    workflow_id=owner[0],
                    step=f"{owner[1]}:refused",
                    actor="system",
                    action="posting refused",
                    data={"business_key": key, "reason": refusal},
                )
            )
            return Prepared(refusal=refusal)
        if changed:
            await self.database.record(
                Event(
                    workflow_id=owner[0],
                    step=None,
                    actor="system",
                    action="changed before posting",
                    data={
                        "business_key": key,
                        "checks": [c.model_dump(mode="json") for c in changed],
                    },
                )
            )
        await self.probe(Point.PREPARE_AFTER)
        return Prepared(posting=view(posting), changed=checks if changed else ())

    @activity.defn
    async def dispatch(self, order: Dispatch) -> str:
        """Mark, send once, settle. Return why nothing was sent, or an empty string.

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
        )
        if posting is None:
            return await self._why_not(order)
        await self.probe(Point.AFTER_MARK)
        async with self._erp() as erp:
            await self.probe(Point.BEFORE_SEND)
            # Reconciliation stops looking a fixed time after the mark. A process that stalled
            # here must not send after that.
            if clock.time() - started > self.timing.send_deadline:
                return "too late to send"
            entry_id, refusal = None, None
            try:
                async with asyncio.timeout(self.timing.http_timeout):
                    entry_id = await erp.post(posting.request)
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
        return ""

    async def _why_not(self, order: Dispatch) -> str:
        settings = await self.database.settings()
        if settings.kill_switch:
            return "the kill switch stopped the posting"
        return f"the posting was not sent in {settings.mode} mode"

    @activity.defn
    async def close_attempt(self, order: Attempt) -> PostingView:
        """After a dispatch, however it ended: say what the row says.

        A row still READY was not sent, and the withdrawal makes sure that a delayed execution
        of the same dispatch cannot send it later.
        """
        await self.probe(Point.CLOSE_BEFORE)
        await self.database.withdraw(order.business_key, order.attempt)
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
            await self.database.set_settle_day(key, settle_day)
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
        if named is not None:
            # A named entry only ever confirms. It never leads to a resubmission.
            if named not in found:
                listed = ", ".join(found) or "none"
                return await self._refuse(
                    posting,
                    order,
                    f"no entry {named} under our reference; entries found: {listed}",
                )
            _, doubt = rules.compare(posting.request, list(found.values()))
            differs = rules.differences(posting.request, found[named])
            entry_id = named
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
            PostingState.READY if entry_id is None else PostingState.CONFIRMED,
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
