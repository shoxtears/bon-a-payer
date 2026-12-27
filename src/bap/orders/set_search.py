"""The only set of open orders whose unbilled accepted quantities cover the invoice (R3, R4)."""

from itertools import combinations
from math import comb

from bap.contracts import InvoiceDoc, PurchaseOrder, Records

from .books import Books, available, covers, lines_on, open_books
from .model import NO_DELIVERY, Method, Proposal

MAX_SETS = 100_000
"""Sets tried for one invoice. All sets of 16 open orders; a supplier with more gets a person."""


class TooManySets(Exception):
    pass


def _fitting(
    books: Books, forced: list[PurchaseOrder], pool: list[PurchaseOrder]
) -> list[list[PurchaseOrder]]:
    """Sets of ``forced`` plus some of ``pool`` that cover the invoice and have no order to spare.

    Ends at the second one: R3 holds the invoice when several fit.
    """
    fits: list[frozenset[int]] = []
    tried = 0
    for size in range(0 if forced else 1, len(pool) + 1):
        tried += comb(len(pool), size)
        if tried > MAX_SETS:
            raise TooManySets
        for more in map(frozenset, combinations(range(len(pool)), size)):
            if any(fit <= more for fit in fits):
                continue  # the smaller set fits, so an order could be left out
            if covers(books.case, [*forced, *(pool[i] for i in more)]):
                fits.append(more)
                if len(fits) > 1:
                    break
        if len(fits) > 1:
            break
    return [[*forced, *(pool[i] for i in sorted(fit))] for fit in fits]


def _useful(books: Books, order: PurchaseOrder) -> bool:
    return any(
        available(books.case, article, [order]) > 0
        for _, article in lines_on(books.case, order, books.case.lines)
    )


def _line(books: Books, order: PurchaseOrder) -> str:
    articles = sorted({article for _, article in lines_on(books.case, order, books.case.lines)})
    return f"{order.number}: covers {', '.join(articles)}"


def set_search(doc: InvoiceDoc, records: Records) -> Proposal:
    books = open_books(doc, records, NO_DELIVERY)
    if books.blocked:
        return _abstain(books.blocked)
    forced = list(books.stated)
    pool = [o for o in books.open_orders if o not in forced and _useful(books, o)]
    try:
        fits = _fitting(books, forced, pool)
    except TooManySets:
        return _abstain(f"too many sets of {len(pool)} open orders to try them all")
    if not fits:
        return _abstain("no set of open orders covers the billed goods")
    if len(fits) > 1:
        return _abstain("several sets of open orders cover the billed goods")
    chosen = sorted(fits[0], key=lambda o: o.number)
    return Proposal(
        method=Method.SET_SEARCH,
        order_numbers=tuple(o.number for o in chosen),
        evidence=tuple(_line(books, order) for order in chosen),
        confidence=1.0,
    )


def _abstain(reason: str) -> Proposal:
    return Proposal(method=Method.SET_SEARCH, evidence=(reason,))
