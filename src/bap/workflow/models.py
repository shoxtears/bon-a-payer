"""What goes into the workflow, between it and its activities, and out of it."""

from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import Field as Constraint

from bap.contracts import (
    CheckResult,
    CurrencyCode,
    Decision,
    FinalState,
    InvoiceReading,
    Mode,
    Model,
    Number,
    OrderLink,
    PostingState,
)
from bap.match.normalise import reference

Text = Annotated[str, Constraint(min_length=1, pattern=r"\S")]


class InvoiceInput(Model):
    document: Annotated[str, Constraint(pattern=r"^[0-9a-f]{64}$")]
    """SHA-256 of the file in the document store."""
    received_on: date


class InvoiceResult(Model):
    state: FinalState
    reason: str
    reference: str | None = None
    erp_entry_id: str | None = None


class Values(Model):
    """What a posting needs from the invoice. Also the corrections a person may make."""

    supplier_id: Text | None = None
    number: Text | None = None
    issue_date: date | None = None
    currency: CurrencyCode | None = None
    total_net: Number | None = None
    total_vat: Number | None = None
    total_gross: Number | None = None

    def missing(self) -> list[str]:
        absent = [name for name, value in self if value is None]
        if self.number is not None and not reference(self.number):
            absent.append("number")
        return absent

    def corrected(self, corrections: "Values") -> "Values":
        return self.model_copy(update=corrections.model_dump(exclude_none=True))


class Matched(Model):
    values: Values
    checks: tuple[CheckResult, ...]
    link: OrderLink | None
    not_booked: tuple[str, ...] = ()
    """What a posting of these values would leave out."""


class Decided(Model):
    decision: Decision
    mode: Mode
    kill_switch: bool


class Review(Model):
    question: int
    """``Status.question`` of the screen that was answered."""
    approve: bool
    name: Text
    reason: Text
    corrections: Values = Values()


class LedgerEvidence(Model):
    """A person's statement that the ERP's ledger of ``day`` is closed and can be read."""

    attempt: int
    """``Status.attempt`` of the screen that was answered."""
    name: Text
    day: date
    reason: Text
    entry_id: str | None = None
    """When the ERP holds something else than our posting under our reference: the entry that
    stands for this invoice."""


class Note(Model):
    """An entry of the audit trail that the workflow asks for."""

    step: str
    actor: str
    action: str
    data: str = "{}"
    """A JSON object."""


class PostingView(Model):
    business_key: str
    reference: str
    state: PostingState
    attempt: int
    erp_entry_id: str | None
    detail: str


class Prepared(Model):
    posting: PostingView | None = None
    refusal: str = ""
    payload_hash: str = ""
    """Of the request that was checked. The dispatch sends nothing else."""
    earlier: PostingView | None = None
    """A row that was stopped, or left by an earlier run: a person is asked first."""
    note: str = ""
    """What stopped that row, for the question."""
    changed: tuple[CheckResult, ...] = ()
    """The ten checks as they are now, when they are worse than what was seen: nothing is sent."""
    not_booked: tuple[str, ...] = ()
    """Billed quantities that the request does not hold, not yet shown to the person."""


class Release(Model):
    """What the end of a workflow leaves behind."""

    reason: str
    rejected: tuple[Values, ...] = ()
    """The invoice as a person rejected it: as read, and as corrected."""


class Attempt(Model):
    business_key: str
    attempt: int


class Prepare(Model):
    document: str
    received_on: date
    reading: InvoiceReading
    link: OrderLink | None
    values: Values
    """What will be posted: the values as read, with the person's corrections."""
    corrections: Values = Values()
    seen: tuple[CheckResult, ...]
    """The checks the decision was made on, or that the person who approved was shown."""
    asked_about: Attempt | None = None
    """The refused or stopped attempt that the person who approved was shown."""
    shown_not_booked: tuple[str, ...] = ()
    """The ``not_booked`` sentences that the person who approved was shown."""
    approved_by: str | None = None


class Dispatch(Attempt):
    payload_hash: str
    approved_by: str | None


class Dispatched(Model):
    """Why nothing was sent, if nothing was. What happened otherwise is in the row."""

    reason: str = ""
    stale: bool = False
    """The row no longer held what was checked."""


class Reconciled(Model):
    posting: PostingView
    wait: float
    """Seconds until the next search, while the posting is still DISPATCHED."""


class Resolve(Attempt):
    evidence: LedgerEvidence


class Resolved(Model):
    posting: PostingView
    refusal: str = ""


class Phase(StrEnum):
    READING = "reading"
    AWAITING_REVIEW = "awaiting_review"
    POSTING = "posting"
    RECONCILING = "reconciling"
    UNRESOLVED = "unresolved"
    """Shown to a person, who answers with the ledger."""
    DONE = "done"


class Status(Model):
    phase: Phase
    detail: str = ""
    question: int = 0
    """Counts the questions asked. An answer names the one it answers."""
    attempt: int = 0
    """Of the posting. An answer with the ledger names it."""
    decision: Decision | None = None
    checks: tuple[CheckResult, ...] = ()
    """What a person is asked to judge: the decision's checks, or newer ones."""
    values: Values = Values()
    reference: str | None = None
