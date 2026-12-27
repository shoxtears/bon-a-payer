"""Score each open order on its own and choose greedily: what most teams would build first."""

from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import InvoiceDoc, PurchaseOrder, Records
from bap.match.case import Line
from bap.match.normalise import reference

from .books import Books, available, covers, lines_on, open_books
from .model import NO_DELIVERY, Delivery, Method, Proposal

# tuned on development seeds 30000 to 30099
GOODS = 0.45
NUMBER = 0.25
DELIVERY = 0.25
QUANTITY = 0.6
THRESHOLD = 0.2
MARGIN = 0.005
"""Two orders closer than this cannot be told apart."""
OTHER_PRICE = Decimal("0.5")
"""Weight of goods whose billed price is not the price of this order."""


def edits(a: str, b: str) -> int:
    """Edit distance in which two swapped neighbours count as one edit."""
    before: list[int] = []
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
    return row[-1]


def _likeness(order: PurchaseOrder, misread: Sequence[str]) -> tuple[float, str | None]:
    """How close a stated number that is not on our books comes to the number of this order."""
    number = reference(order.number)
    distance, nearest = min(((edits(number, m), m) for m in misread), default=(99, None))
    score = {1: 1.0, 2: 0.5}.get(distance, 0.0)
    return score, nearest if score else None


def _worth(line: Line) -> Decimal:
    stated = line.net or (line.quantity or Decimal(0)) * (line.unit_price or Decimal(1))
    return abs(stated) or Decimal(1)


def _agreed(order: PurchaseOrder, article: str) -> set[Decimal]:
    return {
        x.unit_price
        for x in order.lines
        if x.article.strip() == article and x.unit_price is not None
    }


def _score(
    books: Books, order: PurchaseOrder, open_lines: list[Line], misread: list[str]
) -> tuple[float, str]:
    """Score between 0 and 1 and the reasons for it. 0 when the order takes none of the goods."""
    matched = lines_on(books.case, order, open_lines)
    taken: dict[str, Decimal] = {}
    value = Decimal(0)
    arrived = [
        (line.article.strip(), line.accepted)
        for r in books.case.records.receipts
        if reference(r.order_number) == reference(order.number)
        for line in r.lines
        if available(books.case, line.article.strip(), [order]) > 0
    ]
    billed_as_arrived = 0
    for line, article in matched:
        quantity = line.quantity or Decimal(0)
        left = available(books.case, article, [order]) - taken.get(article, Decimal(0))
        if quantity <= 0 or quantity > left:
            continue
        taken[article] = taken.get(article, Decimal(0)) + quantity
        prices = _agreed(order, article)
        same = not prices or line.unit_price is None or line.unit_price in prices
        value += _worth(line) * (1 if same else OTHER_PRICE)
        if (article, quantity) in arrived:
            arrived.remove((article, quantity))
            billed_as_arrived += 1
    if not taken:
        return 0.0, ""
    goods = float(value / sum(_worth(line) for line in open_lines))
    number, nearest = _likeness(order, misread)
    delivery = books.delivered(order)
    score = (
        GOODS * goods
        + NUMBER * number
        + DELIVERY * (delivery is not None)
        + QUANTITY * billed_as_arrived / max(1, billed_as_arrived + len(arrived))
    )
    reasons = [f"takes {', '.join(sorted(taken))} ({goods:.0%} of the open value)"]
    if nearest:
        reasons.append(f"number close to {nearest}")
    if delivery:
        reasons.append(delivery)
    return score, "; ".join(reasons)


def _take(books: Books, order: PurchaseOrder, open_lines: list[Line]) -> list[Line]:
    """The lines that remain when this order has taken what it can."""
    taken: dict[str, Decimal] = {}
    gone: set[int] = set()
    for line, article in lines_on(books.case, order, open_lines):
        quantity = line.quantity or Decimal(0)
        if taken.get(article, Decimal(0)) + quantity <= available(books.case, article, [order]):
            taken[article] = taken.get(article, Decimal(0)) + quantity
            gone.add(line.index)
    return [line for line in open_lines if line.index not in gone]


def fuzzy(doc: InvoiceDoc, records: Records, delivery: Delivery = NO_DELIVERY) -> Proposal:
    books = open_books(doc, records, delivery)
    if books.blocked:
        return _abstain(books.blocked)
    chosen: list[PurchaseOrder] = []
    reasons: dict[str, str] = {}
    scores: list[float] = []
    open_lines = list(books.case.lines)
    misread = list(books.misread)
    for order in books.stated:
        chosen.append(order)
        reasons[order.number] = "stated on the invoice"
        open_lines = _take(books, order, open_lines)
    while open_lines:
        ranked = sorted(
            (
                (*_score(books, o, open_lines, misread), o)
                for o in books.open_orders
                if o not in chosen
            ),
            key=lambda r: r[0],
            reverse=True,
        )
        if not ranked or ranked[0][0] < THRESHOLD:
            return _abstain("no order scores high enough for the remaining goods")
        score, reason, best = ranked[0]
        if len(ranked) > 1 and score - ranked[1][0] < MARGIN:
            return _abstain(f"{best.number} and {ranked[1][2].number} fit equally well")
        chosen.append(best)
        reasons[best.number] = reason
        scores.append(score)
        open_lines = _take(books, best, open_lines)
        nearest = _likeness(best, misread)[1]
        if nearest:
            misread.remove(nearest)
    for order in [o for o in chosen if o not in books.stated]:
        rest = [o for o in chosen if o != order]
        if rest and covers(books.case, rest):
            chosen = rest
    if not covers(books.case, chosen):
        return _abstain("the chosen orders do not cover the billed goods together")
    chosen.sort(key=lambda o: o.number)
    return Proposal(
        method=Method.FUZZY,
        order_numbers=tuple(o.number for o in chosen),
        evidence=tuple(f"{o.number}: {reasons[o.number]}" for o in chosen),
        confidence=round(min([1.0, *scores]), 3),
    )


def _abstain(reason: str) -> Proposal:
    return Proposal(method=Method.FUZZY, evidence=(reason,))
