"""The smallest sets of open orders whose unbilled accepted quantities cover the invoice."""

from itertools import combinations
from math import comb

from bap.contracts import InvoiceDoc, PurchaseOrder, Records

from .books import Books, available, covers, lines_on, open_books
from .model import NO_DELIVERY, Delivery, Method, Proposal

MAX_SETS = 100_000
"""Sets tried for one invoice. All sets of 16 open orders; a supplier with more gets a person."""


class TooManySets(Exception):
    pass


def _smallest(
    books: Books, forced: list[PurchaseOrder], pool: list[PurchaseOrder]
) -> list[list[PurchaseOrder]]:
    """All sets of the smallest size that covers: ``forced`` plus some of ``pool``."""
    tried = 0
    for extra in range(0 if forced else 1, len(pool) + 1):
        tried += comb(len(pool), extra)
        if tried > MAX_SETS:
            raise TooManySets
        sets = ([*forced, *more] for more in combinations(pool, extra))
        fits = [chosen for chosen in sets if covers(books.case, chosen)]
        if fits:
            return fits
    return []


def _useful(books: Books, order: PurchaseOrder) -> bool:
    return any(
        available(books.case, article, [order]) > 0
        for _, article in lines_on(books.case, order, books.case.lines)
    )


def _line(books: Books, order: PurchaseOrder) -> str:
    articles = sorted({article for _, article in lines_on(books.case, order, books.case.lines)})
    note = books.delivered(order)
    return f"{order.number}: covers {', '.join(articles)}" + (f"; {note}" if note else "")


def set_search(doc: InvoiceDoc, records: Records, delivery: Delivery = NO_DELIVERY) -> Proposal:
    books = open_books(doc, records, delivery)
    if books.blocked:
        return _abstain(books.blocked)
    forced = list(books.stated)
    pool = [o for o in books.open_orders if o not in forced and _useful(books, o)]
    # the receipt that carries the delivery note number is what arrived
    noted = [o for o in pool if books.noted(o)]
    forced += noted
    pool = [o for o in pool if o not in noted]
    # an accountant looks first at what arrived on that delivery
    delivered = [o for o in pool if books.delivered(o)]
    try:
        fits = _smallest(books, forced, delivered) if delivered else []
        fits = fits or _smallest(books, forced, pool)
    except TooManySets:
        return _abstain(f"too many sets of {len(pool)} open orders to try them all")
    if not fits:
        return _abstain("no set of open orders covers the billed goods")
    if len(fits) > 1:
        return _abstain(f"{len(fits)} sets of {len(fits[0])} orders cover the billed goods")
    chosen = sorted(fits[0], key=lambda o: o.number)
    return Proposal(
        method=Method.SET_SEARCH,
        order_numbers=tuple(o.number for o in chosen),
        evidence=tuple(_line(books, order) for order in chosen),
        confidence=1.0,
    )


def _abstain(reason: str) -> Proposal:
    return Proposal(method=Method.SET_SEARCH, evidence=(reason,))
