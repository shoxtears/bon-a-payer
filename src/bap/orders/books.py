"""One invoice against the supplier's orders, with the rules of ``bap.match``."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from bap.contracts import InvoiceDoc, InvoiceReading, OrderStatus, PurchaseOrder, Records
from bap.match.case import Case, Line, build_case, codes_for, only, stated_order_numbers
from bap.match.normalise import reference

from .model import Delivery


@dataclass(frozen=True)
class Books:
    case: Case
    open_orders: tuple[PurchaseOrder, ...]
    """Open orders of the invoice's supplier."""
    stated: tuple[PurchaseOrder, ...]
    """Stated on the invoice and on our books: they are billed, whatever else is (R3)."""
    misread: tuple[str, ...]
    """Stated numbers that are not on our books, normalised."""
    delivery: Delivery

    @property
    def blocked(self) -> str | None:
        """Why no set of orders can satisfy R3."""
        if self.case.supplier is None:
            return "the supplier is not on our books"
        for order in self.stated:
            if order not in self.open_orders:
                return f"stated order {order.number} is not an open order of this supplier"
        if not self.case.lines:
            return "no invoice line was read"
        return None

    def delivered(self, order: PurchaseOrder) -> str | None:
        """The receipt of this order that the delivery on the invoice points to."""
        number = reference(order.number)
        notes = {reference(note) for note in self.delivery.notes}
        receipts = [r for r in self.case.records.receipts if reference(r.order_number) == number]
        for receipt in receipts:
            if reference(receipt.number) in notes:
                return f"receipt {receipt.number} has the delivery note number"
        for receipt in receipts:
            if receipt.received_on in self.delivery.dates:
                return f"receipt {receipt.number} is of the delivery date"
        return None

    def noted(self, order: PurchaseOrder) -> bool:
        notes = {reference(note) for note in self.delivery.notes}
        return any(
            reference(r.number) in notes and reference(r.order_number) == reference(order.number)
            for r in self.case.records.receipts
        )


def open_books(doc: InvoiceDoc, records: Records, delivery: Delivery) -> Books:
    # no check that depends on the day of arrival is run
    case = build_case(InvoiceReading(page=doc), records, date.max, None)
    mine = case.supplier.supplier_id if case.supplier else None
    numbers = stated_order_numbers(doc)
    on_books = {reference(order.number) for order in records.orders}
    return Books(
        case=case,
        open_orders=tuple(
            o for o in records.orders if o.supplier_id == mine and o.status is OrderStatus.OPEN
        ),
        stated=case.orders,
        misread=tuple(n for n in numbers if n not in on_books),
        delivery=delivery,
    )


def billed(case: Case, orders: Sequence[PurchaseOrder]) -> dict[str, Decimal] | None:
    """Quantity per article on the invoice, or None if a line is on none of these orders."""
    listed = case.order_lines(tuple(orders))
    quantities: dict[str, Decimal] = {}
    for line in case.lines:
        article = only(codes_for(line, listed))
        if article is None:
            return None
        quantities[article] = quantities.get(article, Decimal(0)) + (line.quantity or 0)
    return quantities


def available(case: Case, article: str, orders: Sequence[PurchaseOrder]) -> Decimal:
    """R4: accepted and not yet billed, over these orders taken together."""
    numbers = frozenset(reference(order.number) for order in orders)
    return case.quantity_limit(article, tuple(orders)) - case.billed_earlier(article, numbers)


def covers(case: Case, orders: Sequence[PurchaseOrder]) -> bool:
    """R3 and R4 for every billed article."""
    quantities = billed(case, orders)
    if quantities is None:
        return False
    return all(q <= available(case, article, orders) for article, q in quantities.items())


def lines_on(case: Case, order: PurchaseOrder, lines: Iterable[Line]) -> list[tuple[Line, str]]:
    """Which of the lines the order can stand for, with the article code."""
    listed = case.order_lines((order,))
    return [(line, a) for line in lines if (a := only(codes_for(line, listed))) is not None]
