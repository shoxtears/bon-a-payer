"""From a file and the books to the eleven checks, for the workflow and for the evaluation.

``judge`` is the pure part. ``LiveSteps`` runs it in the workflow, ``assess`` in the
evaluation: the same books, the same order search and the same checks.

A UBL file has no page. The XML is its only reading, the verifier is not run, and ``binding``
and ``xml_matches_page`` report ``not_applicable``.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    FieldBinding,
    InvoiceDoc,
    InvoiceReading,
    OrderLink,
    Outcome,
    PostingRequest,
    Records,
    SupplierRecord,
)
from bap.erp_client import ErpClient
from bap.extract.arms import Arm, Words
from bap.match import run_checks
from bap.match.normalise import reference
from bap.match.parties import find_supplier
from bap.orders import set_search, to_link
from bap.read.container import open_file
from bap.read.page import page_words
from bap.read.xml import read_xml
from bap.risk.decide import decide
from bap.verify import verify
from bap.workflow.activities import load_records, named_orders
from bap.workflow.documents import Documents
from bap.workflow.models import Values
from bap.workflow.posting import build_request, not_booked, values_of
from bap.workflow.steps import Threshold

type FindOrders = Callable[[InvoiceDoc, Records], OrderLink | None]


@dataclass(frozen=True)
class Judgement:
    checks: tuple[CheckResult, ...]
    values: Values
    link: OrderLink | None
    request: PostingRequest | None
    """What would be posted, built by the code that posts. None while a value is missing."""
    unbooked: tuple[str, ...] = ()
    """What ``not_booked`` says the request leaves out. The workflow asks a person then."""

    @property
    def held(self) -> bool:
        """What holds an invoice beside the checks: nothing whole can be posted."""
        return bool(self.values.missing()) or bool(self.unbooked)


def approves(judged: Judgement, threshold: int | None) -> bool:
    """Whether the invoice is posted without a person at this threshold."""
    decided = decide(judged.checks, threshold, None)
    return decided.outcome is Outcome.APPROVE and not judged.held


def no_search(doc: InvoiceDoc, records: Records) -> OrderLink | None:
    return None


def by_set_search(doc: InvoiceDoc, records: Records) -> OrderLink | None:
    return to_link(set_search(doc, records))


def source_of(reading: InvoiceReading) -> InvoiceDoc:
    """The XML is the source of values when there is one."""
    doc = reading.xml or reading.page
    assert doc is not None  # the contract requires one of the two
    return doc


def supplier_of(doc: InvoiceDoc, suppliers: tuple[SupplierRecord, ...]) -> str | None:
    found = find_supplier(doc.supplier, suppliers)
    return found.supplier_id if found else None


def books_of(records: Records, doc: InvoiceDoc) -> Records:
    """What ``load_records`` reads from an ERP that holds ``records``."""
    supplier_id = supplier_of(doc, records.suppliers)
    named = {reference(number) for number in named_orders(doc)}
    orders = tuple(
        o for o in records.orders if o.supplier_id == supplier_id or reference(o.number) in named
    )
    numbers = {o.number for o in orders}
    return records.model_copy(
        update={
            "orders": orders,
            "catalogue": tuple(c for c in records.catalogue if c.supplier_id == supplier_id),
            "invoices": tuple(i for i in records.invoices if i.supplier_id == supplier_id),
            "receipts": tuple(r for r in records.receipts if r.order_number in numbers),
        }
    )


def xml_of(content: bytes) -> InvoiceDoc | None:
    """Raise ``UnreadableInvoice`` for a file or an attachment that cannot be read."""
    xml = open_file(content).xml
    return None if xml is None else read_xml(xml)


def read_invoice(
    content: bytes, page: InvoiceDoc | None, records: Records, words: Words = page_words
) -> InvoiceReading:
    """The reading of one file, given what the extraction arm read from its page."""
    xml = xml_of(content)
    if page is None:
        return InvoiceReading(xml=xml)
    books = books_of(records, xml or page)
    return InvoiceReading(xml=xml, page=page, bindings=verify(page, words(content), xml, books))


def judge(
    reading: InvoiceReading, records: Records, received_on: date, link: OrderLink | None
) -> Judgement:
    doc = source_of(reading)
    values = values_of(doc, supplier_of(doc, records.suppliers))
    request = None if values.missing() else build_request(values, doc, link, records)
    return Judgement(
        run_checks(reading, records, received_on, link),
        values,
        link,
        request,
        () if request is None else not_booked(doc, request),
    )


def unlinked(checks: Sequence[CheckResult]) -> bool:
    """The only case in which the order search runs."""
    return any(c.name is CheckName.ORDER_LINK and c.status is CheckStatus.MISSING for c in checks)


def assess(
    reading: InvoiceReading,
    records: Records,
    received_on: date,
    find_orders: FindOrders = by_set_search,
) -> Judgement:
    """One invoice as the workflow judges it: load the books, check, search, check again."""
    doc = source_of(reading)
    books = books_of(records, doc)
    judged = judge(reading, books, received_on, None)
    if unlinked(judged.checks) and (link := find_orders(doc, books)) is not None:
        return judge(reading, books, received_on, link)
    return judged


class LiveSteps:
    """The ``Steps`` of the workflow with the real parts."""

    def __init__(
        self,
        documents: Documents,
        erp_url: str,
        arm: Arm,
        *,
        words: Words = page_words,
        find_orders: FindOrders = by_set_search,
        threshold: Threshold | None = None,
    ) -> None:
        self.documents = documents
        self.erp_url = erp_url
        self.arm = arm
        self.words = words
        self.search = find_orders
        self.threshold = threshold or Threshold()

    async def _reading[**P, T](self, run: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run a step that opens the file, in a thread."""
        return await asyncio.to_thread(run, *args, **kwargs)

    async def read_xml(self, document: str) -> InvoiceDoc | None:
        return await self._reading(xml_of, self.documents.get(document))

    async def read_page(self, document: str) -> InvoiceDoc | None:
        content = self.documents.get(document)
        if open_file(content).media_type != "application/pdf":
            return None
        return (await self._reading(self.arm.extract, content)).doc

    async def verify_bindings(
        self, document: str, xml: InvoiceDoc | None, page: InvoiceDoc | None
    ) -> tuple[FieldBinding, ...]:
        if page is None:
            return ()
        source = xml or page
        async with ErpClient(self.erp_url) as erp:
            supplier_id = supplier_of(source, await erp.suppliers())
            records = await load_records(erp, supplier_id, named_orders(source))
        words = await self._reading(self.words, self.documents.get(document))
        return verify(page, words, xml, records)

    async def identify_supplier(
        self, document: str, reading: InvoiceReading, suppliers: tuple[SupplierRecord, ...]
    ) -> str | None:
        return supplier_of(source_of(reading), suppliers)

    async def find_orders(
        self, document: str, reading: InvoiceReading, records: Records
    ) -> OrderLink | None:
        return await asyncio.to_thread(self.search, source_of(reading), records)

    async def run_checks(
        self,
        document: str,
        reading: InvoiceReading,
        records: Records,
        received_on: date,
        link: OrderLink | None,
    ) -> tuple[CheckResult, ...]:
        return judge(reading, records, received_on, link).checks

    async def current_threshold(self) -> Threshold:
        return self.threshold
