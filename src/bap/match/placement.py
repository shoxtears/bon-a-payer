"""R4 and R5: what each billed order has room for and agreed, and where billed units go.

The price check and the booking both use this, so that what was judged is what is booked.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from bap.contracts import (
    CatalogueEntry,
    GoodsReceipt,
    PurchaseOrder,
    RegisteredInvoice,
    Unit,
)

from .limits import MEASURE_TOLERANCE
from .normalise import reference


def accepted_quantity(
    receipts: Iterable[GoodsReceipt], numbers: frozenset[str], article: str
) -> Decimal:
    return sum(
        (
            line.accepted
            for receipt in receipts
            if reference(receipt.order_number) in numbers
            for line in receipt.lines
            if line.article.strip() == article
        ),
        Decimal(0),
    )


def billed_quantity(
    earlier: Iterable[RegisteredInvoice], numbers: frozenset[str], article: str
) -> Decimal:
    """What the earlier invoices of the supplier billed against these orders."""
    return sum(
        (
            line.quantity
            for invoice in earlier
            for line in invoice.lines
            if reference(line.order_number) in numbers and line.article.strip() == article
        ),
        Decimal(0),
    )


def quantity_limit(
    receipts: Iterable[GoodsReceipt], orders: Sequence[PurchaseOrder], article: str
) -> Decimal:
    """R4: what may be billed in all against these orders."""
    numbers = frozenset(reference(order.number) for order in orders)
    accepted = accepted_quantity(receipts, numbers, article)
    units = {
        line.unit for order in orders for line in order.lines if line.article.strip() == article
    }
    if not units or Unit.PIECE in units:
        return accepted
    return accepted * (1 + MEASURE_TOLERANCE)


def _catalogue_price(
    catalogue: Iterable[CatalogueEntry], order: PurchaseOrder, article: str
) -> Decimal | None:
    """The price that was valid on the order date."""
    valid = [
        entry
        for entry in catalogue
        if entry.supplier_id == order.supplier_id
        and entry.article.strip() == article
        and entry.valid_from <= order.ordered_on
        and (entry.valid_to is None or order.ordered_on <= entry.valid_to)
    ]
    return max(valid, key=lambda e: e.valid_from).unit_price if valid else None


def order_price(
    order: PurchaseOrder, article: str, catalogue: Sequence[CatalogueEntry]
) -> Decimal | None:
    """The agreed price on an order that lists the article; None if the books have none."""
    prices: list[Decimal] = []
    for line in order.lines:
        if line.article.strip() != article:
            continue
        price = line.unit_price
        if price is None:
            price = _catalogue_price(catalogue, order, article)
        if price is None:
            return None
        prices.append(price)
    return max(prices, default=None)


@dataclass(frozen=True)
class Wanted:
    """The quantity of one invoice line, and the order it names (letters and digits)."""

    quantity: Decimal
    named: str | None


@dataclass(frozen=True)
class Share:
    """Part of one wanted quantity on one order."""

    wanted: int
    """Position in the list of wanted quantities."""
    order: PurchaseOrder
    article: str
    """As this order writes it."""
    agreed: Decimal | None
    quantity: Decimal


@dataclass
class _Place:
    order: PurchaseOrder
    number: str
    article: str
    agreed: Decimal | None
    room: Decimal


def _places(
    article: str,
    orders: Sequence[PurchaseOrder],
    receipts: Sequence[GoodsReceipt],
    earlier: Sequence[RegisteredInvoice],
    catalogue: Sequence[CatalogueEntry],
) -> list[_Place]:
    """The orders that list the article, in the order in which they are filled."""
    places: list[_Place] = []
    for order in orders:
        written = next((x.article for x in order.lines if x.article.strip() == article), None)
        if written is None:
            continue
        number = reference(order.number)
        room = quantity_limit(receipts, (order,), article) - billed_quantity(
            earlier, frozenset({number}), article
        )
        price = order_price(order, article, catalogue)
        places.append(_Place(order, number, written, price, max(room, Decimal(0))))
    # dearest first; an order without a price on the books comes last
    return sorted(
        places,
        key=lambda p: (p.agreed is None, -(p.agreed or 0), p.order.ordered_on, p.number),
    )


def _lowest(places: list[_Place]) -> _Place:
    """The order with the lowest agreed price; at equal prices the older, then the lower number."""
    return min(
        places,
        key=lambda p: (p.agreed is None, p.agreed or 0, p.order.ordered_on, p.number),
    )


def place(
    article: str,
    wanted: Sequence[Wanted],
    orders: Sequence[PurchaseOrder],
    receipts: Sequence[GoodsReceipt],
    earlier: Sequence[RegisteredInvoice],
    catalogue: Sequence[CatalogueEntry],
) -> tuple[Share, ...]:
    """R5: put the billed quantities of one article on the billed orders that list it.

    ``earlier`` are the earlier invoices of the supplier. Nothing is placed if no order lists
    the article.
    """
    places = _places(article, orders, receipts, earlier, catalogue)
    if not places:
        return ()
    shares: list[Share] = []
    rest = [w.quantity for w in wanted]

    def put(index: int, where: _Place, quantity: Decimal) -> None:
        shares.append(Share(index, where.order, where.article, where.agreed, quantity))
        rest[index] -= quantity

    def fill(index: int, where: _Place) -> None:
        taken = min(rest[index], where.room)
        if taken > 0:
            where.room -= taken
            put(index, where, taken)

    # lines that name their order claim its room before any other quantity is placed
    for index, line in enumerate(wanted):
        for where in places:
            if where.number == line.named:
                fill(index, where)
    for index in range(len(wanted)):
        for where in places:
            fill(index, where)
    for index in range(len(wanted)):
        if rest[index]:
            put(index, _lowest(places), rest[index])
    return tuple(shares)
