"""One invoice set against the books: what several checks need to know."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from bap.contracts import (
    CatalogueEntry,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
    OrderLine,
    OrderLink,
    PurchaseOrder,
    Records,
    RegisteredInvoice,
    SupplierRecord,
    Unit,
)

from .findings import Findings
from .limits import MEASURE_TOLERANCE
from .normalise import description, reference
from .parties import find_supplier
from .values import read_number, read_text, shown


@dataclass(frozen=True)
class Line:
    index: int
    code: str | None
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    """As stated. See ``price.billed_price`` for the derived one."""
    vat_rate: Decimal | None
    net: Decimal | None

    @property
    def label(self) -> str:
        what = self.code or self.description
        return f"Line {self.index + 1}" + (f" ({shown(what)})" if what else "")

    def path(self, name: str) -> str:
        return f"lines.{self.index}.{name}"


def read_line(index: int, line: InvoiceLine) -> Line:
    return Line(
        index=index,
        code=read_text(line.article),
        description=read_text(line.description, shown),
        quantity=read_number(line.quantity),
        unit_price=read_number(line.unit_price),
        vat_rate=read_number(line.vat_rate),
        net=read_number(line.net),
    )


def stated_order_numbers(doc: InvoiceDoc) -> dict[str, str]:
    """Normalised number to the number as written, from the header and the lines."""
    fields = [*doc.order_references, *(line.order_reference for line in doc.lines)]
    numbers: dict[str, str] = {}
    for field in fields:
        if (number := read_text(field, reference)) is not None:
            numbers.setdefault(number, shown(field.value or ""))
    return numbers


def codes_for(line: Line, listed: Iterable[OrderLine | CatalogueEntry]) -> set[str]:
    """Article codes among ``listed`` that the line can stand for: by code, else description."""
    if line.code is not None:
        return {item.article.strip() for item in listed if item.article.strip() == line.code}
    if line.description is None or not (wanted := description(line.description)):
        return set()
    return {item.article.strip() for item in listed if description(item.description) == wanted}


def only(codes: set[str]) -> str | None:
    return next(iter(codes)) if len(codes) == 1 else None


@dataclass(frozen=True)
class Case:
    records: Records
    received_on: date
    doc: InvoiceDoc
    supplier: SupplierRecord | None
    lines: tuple[Line, ...]
    orders: tuple[PurchaseOrder, ...]
    """The known orders: stated or found by the search, and on our books."""
    unknown_numbers: tuple[str, ...]
    """Stated numbers that are not on our books and that no search replaced."""
    incomplete: bool
    """An order number in the header was not read, so the known orders may not be all."""

    @property
    def order_numbers(self) -> frozenset[str]:
        return frozenset(reference(order.number) for order in self.orders)

    @property
    def earlier_invoices(self) -> tuple[RegisteredInvoice, ...]:
        if self.supplier is None:
            return ()
        mine = self.supplier.supplier_id
        return tuple(i for i in self.records.invoices if i.supplier_id == mine)

    def order_lines(self, orders: tuple[PurchaseOrder, ...] | None = None) -> list[OrderLine]:
        return [
            line for order in (self.orders if orders is None else orders) for line in order.lines
        ]

    def article(self, line: Line) -> str | None:
        """The article of the line on the known orders."""
        return only(codes_for(line, self.order_lines()))

    def accepted(self, article: str, numbers: frozenset[str]) -> Decimal | None:
        """None when no receipt of these orders accepted anything."""
        total = sum(
            (
                line.accepted
                for receipt in self.records.receipts
                if reference(receipt.order_number) in numbers
                for line in receipt.lines
                if line.article.strip() == article
            ),
            Decimal(0),
        )
        return total if total > 0 else None

    def billed_earlier(self, article: str, numbers: frozenset[str]) -> Decimal:
        return sum(
            (
                line.quantity
                for invoice in self.earlier_invoices
                for line in invoice.lines
                if reference(line.order_number) in numbers and line.article.strip() == article
            ),
            Decimal(0),
        )

    def quantity_limit(self, article: str, orders: tuple[PurchaseOrder, ...]) -> Decimal:
        """R4: what may be billed in all against these orders."""
        numbers = frozenset(reference(order.number) for order in orders)
        accepted = self.accepted(article, numbers) or Decimal(0)
        units = {line.unit for line in self.order_lines(orders) if line.article.strip() == article}
        if not units or Unit.PIECE in units:
            return accepted
        return accepted * (1 + MEASURE_TOLERANCE)

    def orders_numbered(self, numbers: frozenset[str]) -> tuple[PurchaseOrder, ...]:
        return tuple(o for o in self.records.orders if reference(o.number) in numbers)

    def look_at_orders(self, found: Findings) -> None:
        found.look("order_references")
        for line in self.lines:
            found.look(line.path("order_reference"), line.path("article"))
            if line.code is None:
                found.look(line.path("description"))


def build_case(
    reading: InvoiceReading, records: Records, received_on: date, link: OrderLink | None
) -> Case:
    # the XML is the source of values when there is one
    doc = reading.xml or reading.page
    assert doc is not None  # the contract requires one of the two
    stated = stated_order_numbers(doc)
    on_books = {reference(order.number) for order in records.orders}
    searched = {reference(n) for n in link.order_numbers} & on_books if link else set[str]()
    known = frozenset((stated.keys() & on_books) | searched)
    unknown = () if searched else tuple(w for n, w in stated.items() if n not in on_books)
    unread = any(read_text(field, reference) is None for field in doc.order_references)
    return Case(
        records=records,
        received_on=received_on,
        doc=doc,
        supplier=find_supplier(doc.supplier, records.suppliers),
        lines=tuple(read_line(i, line) for i, line in enumerate(doc.lines)),
        orders=tuple(o for o in records.orders if reference(o.number) in known),
        unknown_numbers=unknown,
        incomplete=unread and not searched,
    )
