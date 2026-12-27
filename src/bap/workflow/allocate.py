"""The lines that are booked: each billed quantity on the order where R5 places it."""

from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import (
    InvoiceLine,
    PurchaseOrder,
    Records,
    RegisteredLine,
)
from bap.match.case import Line, codes_for, only, read_line
from bap.match.placement import Wanted, place


def allocate(
    lines: Sequence[InvoiceLine],
    orders: Sequence[PurchaseOrder],
    records: Records,
    supplier_id: str,
) -> tuple[RegisteredLine, ...]:
    """Book each line at its billed unit price on the billed orders.

    A line without a quantity or a price, or whose article cannot be identified on the orders,
    books nothing.
    """
    listed = [item for order in orders for item in order.lines]
    billed: dict[str, list[tuple[Wanted, Decimal]]] = {}
    for index, stated in enumerate(lines):
        line = read_line(index, stated)
        article = only(codes_for(line, listed))
        price = _unit_price(line)
        if article is None or line.quantity is None or price is None:
            continue
        billed.setdefault(article, []).append((Wanted(line.quantity, line.named_order), price))

    earlier = [i for i in records.invoices if i.supplier_id == supplier_id]
    booked: dict[tuple[str, str, Decimal], Decimal] = {}
    for article, wanted in billed.items():
        shares = place(
            article,
            [w for w, _ in wanted],
            orders,
            records.receipts,
            earlier,
            records.catalogue,
        )
        for share in shares:
            row = (share.order.number, share.article, wanted[share.wanted][1])
            booked[row] = booked.get(row, Decimal(0)) + share.quantity
    return tuple(
        RegisteredLine(order_number=number, article=article, quantity=quantity, unit_price=price)
        for (number, article, price), quantity in booked.items()
    )


def _unit_price(line: Line) -> Decimal | None:
    if line.unit_price is not None:
        return line.unit_price
    if line.net is None or not line.quantity:
        return None
    return line.net / line.quantity
