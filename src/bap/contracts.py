"""Types shared by every part of the system.

This module holds data shapes only. The rules live in ``docs/POLICY.md`` and are implemented
twice, by the invoice foundry and by the matching code, without a shared helper. Do not add
rule logic, tolerances or normalisation here: it would make the two implementations agree by
construction.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, model_validator
from pydantic import Field as Constraint


class Model(BaseModel):
    """Immutable, closed record."""

    model_config = ConfigDict(frozen=True, extra="forbid")


def _no_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("binary floats are not allowed for amounts; pass a string or a Decimal")
    return value


Number = Annotated[Decimal, BeforeValidator(_no_float), Constraint(allow_inf_nan=False)]
"""Exact decimal. Rates are percentages: ``Decimal("5.5")`` is 5.5%."""

CurrencyCode = Annotated[str, Constraint(pattern=r"^[A-Z]{3}$")]


class Money(Model):
    """An amount in one currency, used wherever an amount leaves the document that states it."""

    amount: Number
    currency: CurrencyCode = "EUR"

    def __add__(self, other: Money) -> Money:
        self._same_currency(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: Money) -> Money:
        self._same_currency(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def _same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise ValueError(f"cannot combine {self.currency} and {other.currency}")


# --- What was read from a document ------------------------------------------------------------


class EvidenceSource(StrEnum):
    PDF_TEXT = "pdf_text"
    PAGE_IMAGE = "page_image"
    XML = "xml"


class BBox(Model):
    """Rectangle in PDF points (1/72 inch), origin at the top left of the page."""

    x0: float
    y0: float
    x1: float
    y1: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("bbox corners are out of order")
        return self


class Evidence(Model):
    """Where a value was seen."""

    source: EvidenceSource
    text: str
    """The characters as they stand in the document, before any conversion."""
    page: int | None = Constraint(default=None, ge=1)
    """1-based. None for XML."""
    bbox: BBox | None = None
    xpath: str | None = None


class Field[T](Model):
    """One value read from a document. ``value`` is None when nothing was read."""

    value: T | None = None
    evidence: tuple[Evidence, ...] = ()

    @property
    def is_read(self) -> bool:
        return self.value is not None


class PartyFields(Model):
    name: Field[str] = Field[str]()
    siren: Field[str] = Field[str]()
    siret: Field[str] = Field[str]()
    vat_id: Field[str] = Field[str]()


class InvoiceLine(Model):
    article: Field[str] = Field[str]()
    """The supplier's article code."""
    description: Field[str] = Field[str]()
    quantity: Field[Number] = Field[Number]()
    unit: Field[str] = Field[str]()
    unit_price: Field[Number] = Field[Number]()
    """Net price for one unit, after any line discount."""
    vat_rate: Field[Number] = Field[Number]()
    net: Field[Number] = Field[Number]()
    order_reference: Field[str] = Field[str]()
    """Order number printed on the line, for invoices that bill several orders."""


class AdjustmentKind(StrEnum):
    CHARGE = "charge"
    ALLOWANCE = "allowance"


class Adjustment(Model):
    """Freight, packaging or a discount that applies to the whole document."""

    kind: AdjustmentKind
    label: Field[str] = Field[str]()
    amount: Field[Number] = Field[Number]()
    """Net and never negative; ``kind`` carries the sign."""
    vat_rate: Field[Number] = Field[Number]()


class VatRow(Model):
    """One row of the VAT table."""

    rate: Field[Number] = Field[Number]()
    base: Field[Number] = Field[Number]()
    tax: Field[Number] = Field[Number]()


class InvoiceDoc(Model):
    """The content of one invoice, from one source (the page or the XML)."""

    document_type: Field[str] = Constraint(default=Field[str](), exclude_if=lambda f: f == Field())
    """What the document says it is. XML: the type code. Page: the headings and what stands
    beside them, one per line. Left out when unread, so that older records keep their bytes."""
    preceding_invoice: Field[str] = Constraint(
        default=Field[str](), exclude_if=lambda f: f == Field()
    )
    """XML only: the numbers of earlier invoices that it refers to (EN 16931 BT-25), "" for a
    reference without a number. Left out when there is none."""
    number: Field[str] = Field[str]()
    issue_date: Field[date] = Field[date]()
    currency: Field[CurrencyCode] = Field[CurrencyCode]()
    supplier: PartyFields = PartyFields()
    buyer: PartyFields = PartyFields()
    order_references: tuple[Field[str], ...] = ()
    lines: tuple[InvoiceLine, ...] = ()
    adjustments: tuple[Adjustment, ...] = ()
    vat_table: tuple[VatRow, ...] = ()
    total_net: Field[Number] = Field[Number]()
    total_vat: Field[Number] = Field[Number]()
    total_gross: Field[Number] = Field[Number]()
    ibans: tuple[Field[str], ...] = ()


class BindingStatus(StrEnum):
    OK = "ok"
    WRONG_FIELD = "wrong_field"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"


class FieldBinding(Model):
    """The verifier's opinion on whether a value belongs to the field it was put in."""

    path: str
    """Dotted path into ``InvoiceDoc``, for example ``total_gross`` or ``lines.2.unit_price``."""
    status: BindingStatus
    detail: str = ""


class InvoiceReading(Model):
    """Everything that was read from one file. At least one of ``page`` and ``xml`` is present."""

    page: InvoiceDoc | None = None
    xml: InvoiceDoc | None = None
    bindings: tuple[FieldBinding, ...] = ()

    @model_validator(mode="after")
    def _has_content(self) -> Self:
        if self.page is None and self.xml is None:
            raise ValueError("a reading needs a page, XML or both")
        return self


# --- What is on the books ---------------------------------------------------------------------


class Company(Model):
    name: str
    siren: str | None = None
    vat_id: str | None = None
    address: str = ""


class BankAccount(Model):
    iban: str
    valid_from: date
    valid_to: date | None = None
    """Last day of validity, inclusive. None means open-ended."""
    verified: bool = True


class SupplierRecord(Model):
    supplier_id: str
    company: Company
    accounts: tuple[BankAccount, ...] = ()


class Unit(StrEnum):
    PIECE = "piece"
    KILOGRAM = "kilogram"
    LITRE = "litre"
    METRE = "metre"


class CatalogueEntry(Model):
    supplier_id: str
    article: str
    description: str
    unit: Unit
    unit_price: Number
    vat_rate: Number
    valid_from: date
    valid_to: date | None = None
    """Last day of validity, inclusive. None means open-ended."""


class OrderStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class OrderLine(Model):
    article: str
    description: str
    unit: Unit
    quantity: Number
    unit_price: Number | None = None
    """None for call-off orders, where the catalogue price applies."""


class PurchaseOrder(Model):
    number: str
    supplier_id: str
    ordered_on: date
    status: OrderStatus = OrderStatus.OPEN
    currency: CurrencyCode = "EUR"
    lines: tuple[OrderLine, ...]


class ReceiptLine(Model):
    article: str
    accepted: Number


class GoodsReceipt(Model):
    number: str
    order_number: str
    received_on: date
    lines: tuple[ReceiptLine, ...]


class RegisteredLine(Model):
    order_number: str
    article: str
    quantity: Number
    unit_price: Number


class RegisteredInvoice(Model):
    """An invoice that is already posted in the ERP."""

    number: str
    supplier_id: str
    issue_date: date
    total_gross: Number
    lines: tuple[RegisteredLine, ...]


class Records(Model):
    """The state of the books on the day the invoice arrives."""

    buyer: Company
    suppliers: tuple[SupplierRecord, ...]
    catalogue: tuple[CatalogueEntry, ...]
    orders: tuple[PurchaseOrder, ...]
    receipts: tuple[GoodsReceipt, ...] = ()
    invoices: tuple[RegisteredInvoice, ...] = ()


# --- One independent world --------------------------------------------------------------------


class FileFormat(StrEnum):
    FACTURX = "facturx"
    UBL = "ubl"
    PDF = "pdf"
    SCAN = "scan"


class History(Model):
    """One generated invoice with its own supplier, orders, receipts and earlier invoices.

    ``billed_orders`` and ``tags`` are ground truth. Nothing that reads, matches or decides may
    see them; pass ``records`` and ``received_on`` instead.
    """

    history_id: str
    seed: int
    received_on: date
    records: Records
    page: InvoiceDoc | None
    """What the page shows. None for UBL files, which have no page."""
    xml: InvoiceDoc | None
    """What the XML says. None for plain and scanned PDF files."""
    file_format: FileFormat
    layout: str | None
    billed_orders: tuple[str, ...]
    """The orders the goods come from. Empty when there is none or when it cannot be known."""
    tags: tuple[str, ...] = ()
    """Problems and harmless oddities that were built into this history."""


# --- Judging ----------------------------------------------------------------------------------


class LinkSource(StrEnum):
    AGENT = "agent"
    FUZZY = "fuzzy"
    PERSON = "person"


class OrderLink(Model):
    """Orders found by a search because the invoice does not name them properly."""

    order_numbers: tuple[str, ...] = Constraint(min_length=1)
    source: LinkSource
    reason: str = ""


class CheckName(StrEnum):
    DOCUMENT_TYPE = "document_type"
    ORDER_LINK = "order_link"
    RECEIPT = "receipt"
    PRICE = "price"
    QUANTITY = "quantity"
    TAX = "tax"
    BANK_ACCOUNT = "bank_account"
    XML_MATCHES_PAGE = "xml_matches_page"
    BINDING = "binding"
    IDENTITY = "identity"
    NO_DUPLICATE = "no_duplicate"


class CheckStatus(StrEnum):
    CONFIRMED = "confirmed"
    FAILED = "failed"
    MISSING = "missing"
    NOT_APPLICABLE = "not_applicable"


class CheckResult(Model):
    name: CheckName
    status: CheckStatus
    reason: str
    """One sentence for the accountant, with the values that were compared."""
    fields: tuple[str, ...] = ()
    """Dotted paths into ``InvoiceDoc`` that the check looked at."""


class Outcome(StrEnum):
    APPROVE = "approve"
    HOLD = "hold"


class Decision(Model):
    outcome: Outcome
    checks: tuple[CheckResult, ...]
    score: int = Constraint(ge=0, le=len(CheckName))
    """Number of checks with status ``missing``."""
    threshold: int | None
    """Largest acceptable score. None means that no threshold is certified: always hold."""
    alpha: Number | None = None
    """The stop of the dial, as a fraction: ``Decimal("0.01")`` is 1%."""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        names = sorted(check.name for check in self.checks)
        # Decisions recorded before version 2 have no document type. ``decide`` never
        # approves without one; recorded ones have to replay.
        before = sorted(set(CheckName) - {CheckName.DOCUMENT_TYPE})
        if names != sorted(CheckName) and names != before:
            raise ValueError("a decision needs each of the eleven checks exactly once")
        missing = sum(check.status is CheckStatus.MISSING for check in self.checks)
        if missing != self.score:
            raise ValueError(f"score is {self.score} but {missing} checks are missing")
        if self.outcome is Outcome.APPROVE:
            if any(check.status is CheckStatus.FAILED for check in self.checks):
                raise ValueError("an invoice with a failed check cannot be approved")
            if self.threshold is None or self.score > self.threshold:
                raise ValueError("the score is not within the threshold")
        return self


# --- Posting ----------------------------------------------------------------------------------


class Mode(StrEnum):
    SHADOW = "shadow"
    """Decide and record; post nothing."""
    ASSISTED = "assisted"
    """A person confirms every invoice."""
    AUTOMATIC = "automatic"
    """Approved invoices are posted without a person."""


class PostingState(StrEnum):
    READY = "ready"
    DISPATCHED = "dispatched"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"
    VOID = "void"
    """Reserved and provably never sent. It keeps the business key and holds no goods."""
    DISCREPANT = "discrepant"
    """Booked, but not once and as sent. A person named the entry that stands for it."""


POSTING_TRANSITIONS: dict[PostingState, frozenset[PostingState]] = {
    PostingState.READY: frozenset({PostingState.DISPATCHED, PostingState.VOID}),
    # A new reservation after another look at the books, under a new attempt number.
    PostingState.VOID: frozenset({PostingState.READY}),
    PostingState.DISPATCHED: frozenset(
        {PostingState.CONFIRMED, PostingState.REJECTED, PostingState.UNRESOLVED}
    ),
    # Only a person moves a posting out of UNRESOLVED, on the evidence of the ERP's
    # end-of-day ledger: it was posted after all, or it was not and may be sent again.
    PostingState.UNRESOLVED: frozenset(
        {PostingState.CONFIRMED, PostingState.DISCREPANT, PostingState.READY}
    ),
    PostingState.CONFIRMED: frozenset(),
    PostingState.DISCREPANT: frozenset(),
    # The ERP refused and booked nothing. A person may send it again once the cause is fixed.
    PostingState.REJECTED: frozenset({PostingState.READY}),
}


class PostingRequest(Model):
    """What is sent to the ERP."""

    business_key: str
    reference: str
    """Free text stored by the ERP; the only thing its search looks at."""
    supplier_id: str
    invoice_number: str
    issue_date: date
    order_numbers: tuple[str, ...]
    lines: tuple[RegisteredLine, ...]
    """What is billed per order and article, so that later invoices are checked against it."""
    total_net: Money
    total_vat: Money
    total_gross: Money


class PostingRecord(Model):
    """Our own record of one posting. ``business_key`` is unique in the database."""

    request: PostingRequest
    payload_hash: str
    state: PostingState
    workflow_id: str
    updated_at: AwareDatetime
    erp_entry_id: str | None = None
    detail: str = ""


class FinalState(StrEnum):
    """Where an invoice ends. Exactly one applies."""

    POSTED = "posted"
    HELD = "held"
    UNRESOLVED = "unresolved"
    DISCREPANT = "discrepant"
    """In the ledger, but not once and as sent. Never counted as posted."""
