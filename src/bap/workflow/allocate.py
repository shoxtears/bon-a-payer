"""Which order each billed quantity is booked against."""

import unicodedata
from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import (
    GoodsReceipt,
    InvoiceLine,
    PurchaseOrder,
    RegisteredInvoice,
    RegisteredLine,
)


def allocate(
    lines: Sequence[InvoiceLine],
    orders: Sequence[PurchaseOrder],
    receipts: Sequence[GoodsReceipt],
    invoices: Sequence[RegisteredInvoice],
) -> tuple[RegisteredLine, ...]:
    """Fill the billed orders, oldest first, up to what is accepted and not yet billed.

    Any rest goes to the last order that carries the article. A line without a quantity or a
    price, or with an article that is on none of the orders, books nothing.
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
    for line in lines:
        article = _article(line, oldest_first)
        quantity, price = line.quantity.value, _unit_price(line)
        if article is None or quantity is None or price is None:
            continue
        carrying = [o.number for o in oldest_first if any(x.article == article for x in o.lines)]
        if not carrying:
            continue
        rest = quantity
        for number in carrying:
            taken = min(rest, max(free.get((number, article), Decimal(0)), Decimal(0)))
            if taken > 0:
                free[number, article] -= taken
                booked[number, article, price] = booked.get((number, article, price), 0) + taken
                rest -= taken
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
    wanted = _plain(line.description.value)
    return next(
        (x.article for o in orders for x in o.lines if _plain(x.description) == wanted), None
    )


def _plain(text: str) -> str:
    """Without case, accents, punctuation and repeated spaces, as the policy compares them."""
    decomposed = unicodedata.normalize("NFKD", text.casefold().replace(".", ""))
    kept = (c if c.isalnum() else " " for c in decomposed if not unicodedata.combining(c))
    return " ".join("".join(kept).split())


def _unit_price(line: InvoiceLine) -> Decimal | None:
    if line.unit_price.value is not None:
        return line.unit_price.value
    if line.net.value is None or not line.quantity.value:
        return None
    return line.net.value / line.quantity.value
