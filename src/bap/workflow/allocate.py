"""Which order each billed quantity is booked against."""

from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import (
    GoodsReceipt,
    InvoiceLine,
    PurchaseOrder,
    RegisteredInvoice,
    RegisteredLine,
)
from bap.match.normalise import description, reference


def allocate(
    lines: Sequence[InvoiceLine],
    orders: Sequence[PurchaseOrder],
    receipts: Sequence[GoodsReceipt],
    invoices: Sequence[RegisteredInvoice],
) -> tuple[RegisteredLine, ...]:
    """Fill the billed orders, oldest first, up to what is accepted and not yet billed.

    A line that names one of them is booked against that one first. Any rest goes to the last
    order that carries the article. A line without a quantity or a price, or with an article
    that is on none of the orders, books nothing.
    """
    oldest_first = sorted(orders, key=lambda order: (order.ordered_on, order.number))
    free: dict[tuple[str, str], Decimal] = {}
    for receipt in receipts:
        for received in receipt.lines:
            place = (receipt.order_number, received.article)
            free[place] = free.get(place, Decimal(0)) + received.accepted
    for invoice in invoices:
        for billed in invoice.lines:
            place = (billed.order_number, billed.article)
            free[place] = free.get(place, Decimal(0)) - billed.quantity

    booked: dict[tuple[str, str, Decimal], Decimal] = {}

    def take(number: str, article: str, price: Decimal, wanted: Decimal) -> Decimal:
        """Book what the order still has room for and return that quantity."""
        taken = min(wanted, max(free.get((number, article), Decimal(0)), Decimal(0)))
        if taken <= 0:
            return Decimal(0)
        free[number, article] -= taken
        booked[number, article, price] = booked.get((number, article, price), Decimal(0)) + taken
        return taken

    # Lines that name their order claim its room before the other lines are placed.
    waiting: list[tuple[list[str], str, Decimal, Decimal]] = []
    for line in lines:
        article = _article(line, oldest_first)
        quantity, price = line.quantity.value, _unit_price(line)
        if article is None or quantity is None or price is None:
            continue
        carrying = [o.number for o in oldest_first if any(x.article == article for x in o.lines)]
        if not carrying:
            continue
        named = reference(line.order_reference.value or "")
        for number in carrying:
            if named and reference(number) == named:
                quantity -= take(number, article, price, quantity)
        waiting.append((carrying, article, price, quantity))

    for carrying, article, price, rest in waiting:
        for number in carrying:
            rest -= take(number, article, price, rest)
        if rest:
            last = (carrying[-1], article, price)
            booked[last] = booked.get(last, Decimal(0)) + rest
    return tuple(
        RegisteredLine(order_number=number, article=article, quantity=quantity, unit_price=price)
        for (number, article, price), quantity in booked.items()
    )


def _article(line: InvoiceLine, orders: Sequence[PurchaseOrder]) -> str | None:
    """The article code. Without one on the invoice, the description identifies the article."""
    if line.article.value is not None:
        return line.article.value
    if line.description.value is None:
        return None
    wanted = description(line.description.value)
    return next(
        (x.article for o in orders for x in o.lines if description(x.description) == wanted), None
    )


def _unit_price(line: InvoiceLine) -> Decimal | None:
    if line.unit_price.value is not None:
        return line.unit_price.value
    if line.net.value is None or not line.quantity.value:
        return None
    return line.net.value / line.quantity.value
