"""The request and response bodies. They make the OpenAPI document of the interface."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import JsonValue

from bap.contracts import (
    CheckName,
    CheckResult,
    Evidence,
    FieldBinding,
    InvoiceDoc,
    Mode,
    Model,
    Number,
    OrderLink,
    PostingRequest,
    PostingState,
)
from bap.erp_client import LedgerEntry
from bap.workflow.models import Text, Values


class Phase(StrEnum):
    READING = "reading"
    AWAITING_REVIEW = "awaiting_review"
    POSTING = "posting"
    RECONCILING = "reconciling"
    UNRESOLVED = "unresolved"
    POSTED = "posted"
    HELD = "held"
    DISCREPANT = "discrepant"
    """In the ledger, but not once and as sent. Never counted as posted."""
    GONE = "gone"
    """Not finished, and no workflow is running for it: it was cancelled, or it failed."""


class View(StrEnum):
    REVIEW = "review"
    UNRESOLVED = "unresolved"
    POSTED = "posted"
    HELD = "held"
    DISCREPANT = "discrepant"
    ALL = "all"


class Summary(Model):
    id: str
    """SHA-256 of the file. Its workflow has this id, with ``demo-`` before it in the demo."""
    file_name: str
    supplier: str | None
    number: str | None
    total: Decimal | None
    currency: str | None
    phase: Phase
    reason: str
    received_on: date
    received_at: datetime
    reference: str | None
    """Under which the invoice is posted or being posted."""
    since: datetime
    """When it was last asked about or finished; otherwise when it was received."""
    posting_state: PostingState | None
    holder: str | None
    """Who took the case. A name only: there is no login."""
    approved_by: str | None
    """The person who approved it. None for a posted invoice means that nobody had to."""
    held_by: CheckName | None
    """The check that keeps a waiting invoice for a person, when it is a check."""


class HolderBody(Model):
    held: bool
    """True to take the case, False to give it back."""


class InvoiceList(Model):
    items: tuple[Summary, ...]
    next_cursor: str | None


class Received(Model):
    id: str
    new: bool
    """False when the same file was received before."""


class Check(CheckResult):
    evidence: tuple[Evidence, ...]
    """Of the fields that the check looked at, from the page and from the XML."""


class Orders(Model):
    named: tuple[str, ...]
    """As the invoice states them."""
    link: OrderLink | None
    """Found by the order search, when the invoice names none that fits."""
    billed: tuple[str, ...]
    """The orders that the posting books against."""


class PageSize(Model):
    """In PDF points. Evidence boxes use the same unit, from the top left."""

    width: float
    height: float


class PostingRow(Model):
    state: PostingState
    label: str
    """The state in the words that a person reads."""
    reference: str
    attempt: int
    erp_entry_id: str | None
    detail: str
    payload_hash: str
    request: PostingRequest
    updated_at: datetime


class AuditEntry(Model):
    id: int
    at: datetime
    actor: str
    action: str
    data: dict[str, JsonValue]


class Detail(Model):
    summary: Summary
    question: int | None
    """The open question of a review. An answer names it."""
    attempt: int | None
    """Of the open question about the ledger. An answer names it."""
    values: Values | None
    """What is or would be posted."""
    checks: tuple[Check, ...]
    xml: InvoiceDoc | None
    """Read from the XML; its evidence has XPaths."""
    page: InvoiceDoc | None
    """Read from the pages; its evidence has boxes."""
    bindings: tuple[FieldBinding, ...]
    orders: Orders
    posting: PostingRow | None
    events: tuple[AuditEntry, ...]
    pages: tuple[PageSize, ...]
    """Empty for an XML file."""


class ReviewBody(Model):
    question: int
    approve: bool
    reason: Text
    corrections: Values = Values()


class ResolveBody(Model):
    attempt: int
    day: date
    reason: Text
    entry_id: str | None = None


class Resolved(Model):
    state: PostingState


class DialStop(Model):
    alpha: Decimal
    delta: Decimal
    available: bool
    threshold: int | None
    reason: str
    """Why the stop cannot be chosen; empty when it can."""
    share: Decimal | None
    """Of the calibration sample, what the threshold approves without a person."""
    sample_size: int | None


class SettingsView(Model):
    mode: Mode
    kill_switch: bool
    stop: Decimal
    """The ``alpha`` of the stop in force."""
    stops: tuple[DialStop, ...]
    valid: bool
    """Whether the calibration report was made for the software that runs."""
    differences: tuple[str, ...]
    """What differs; nothing is certified while there is any."""


class SettingsChange(Model):
    """What is not given stays as it is."""

    mode: Mode | None = None
    kill_switch: bool | None = None
    stop: Number | None = None


class Ledger(Model):
    reference: str
    entries: tuple[LedgerEntry, ...]


class Problem(Model):
    detail: str
