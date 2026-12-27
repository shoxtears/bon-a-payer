"""R5: the price is the agreed one."""

from dataclasses import dataclass
from decimal import Decimal

from bap.contracts import AdjustmentKind, CheckName, CheckResult

from .case import Case, Line, codes_for
from .findings import Findings
from .limits import CHARGE_LIMIT, CURRENCY, PRICE_TOLERANCE, TOTAL_EXCESS_LIMIT
from .orders import UNREAD_ORDER, identified_articles
from .placement import Wanted, order_price, place
from .values import euros, money, read_number, read_text


@dataclass(frozen=True)
class BilledPrice:
    """``amount`` for ``per`` units, kept apart so that no division loses exactness."""

    amount: Decimal
    per: Decimal
    quantity: Decimal | None

    def above(self, unit_price: Decimal) -> bool:
        return self.amount > unit_price * self.per

    def excess(self, agreed: Decimal) -> Decimal | None:
        """Quantity times the difference; None without a quantity."""
        if self.quantity is None:
            return None
        if self.per == 1:
            return self.quantity * (self.amount - agreed)
        return (self.amount - agreed * self.per) * (1 if self.quantity > 0 else -1)

    def __str__(self) -> str:
        # only the text is rounded; comparisons use the exact ratio
        return euros(self.amount if self.per == 1 else round(self.amount / self.per, 4))


def billed_price(line: Line) -> BilledPrice | None:
    """The stated unit price, else net amount divided by quantity."""
    if line.unit_price is not None:
        return BilledPrice(line.unit_price, Decimal(1), line.quantity)
    if line.net is None or line.quantity is None or line.quantity == 0:
        return None
    sign = 1 if line.quantity > 0 else -1
    return BilledPrice(sign * line.net, abs(line.quantity), line.quantity)


def order_prices(case: Case, article: str) -> list[Decimal | None]:
    """The agreed price on each billed order that lists the article."""
    return [
        order_price(order, article, case.records.catalogue)
        for order in case.orders
        if any(line.article.strip() == article for line in order.lines)
    ]


def agreed_price(case: Case, article: str) -> Decimal | None:
    """The highest over the billed orders; None when one of them has no price on the books."""
    prices = order_prices(case, article)
    known = [price for price in prices if price is not None]
    return max(known, default=None) if len(known) == len(prices) else None


def _check_unit_prices(case: Case, articles: dict[str, list[Line]], found: Findings) -> None:
    excesses: list[Decimal] = []
    complete = True
    for article, lines in articles.items():
        agreed = agreed_price(case, article)
        for line in lines:
            found.look(line.path("unit_price"), line.path("quantity"), line.path("net"))
            price = billed_price(line)
            if price is None:
                found.miss(f"{line.label}: the unit price was not read")
            elif price.amount < 0:
                found.fail(f"{line.label}: the unit price {price} is negative")
            if line.quantity is None:
                found.miss(f"{line.label}: the quantity was not read")
            if agreed is None:
                found.miss(f"{line.label}: no agreed price is on the books")
            if price is None or agreed is None:
                complete = False
                continue
            limit = agreed * (1 + PRICE_TOLERANCE)
            compared = (
                f"{line.label}: billed {price}, agreed {euros(agreed)}, limit {money(limit)} EUR"
            )
            if not price.above(limit):
                found.hold(compared)
            elif case.incomplete:
                found.miss(f"{compared}, and {UNREAD_ORDER.lower()}")
            else:
                found.fail(compared)
            excess = price.excess(agreed)
            if excess is None:
                complete = False
            elif price.above(agreed):
                excesses.append(excess)
    total = sum(excesses, Decimal(0))
    complete = complete and all(case.article(line) is not None for line in case.lines)
    # with lines left out, a negative share could still bring the sum down
    reliable = complete or all(excess >= 0 for excess in excesses)
    if reliable:
        _check_total(case, found, "Total excess over agreed prices", total)


def _check_total(case: Case, found: Findings, what: str, total: Decimal) -> None:
    """The 50.00 that both sums over the whole invoice may reach."""
    if total <= TOTAL_EXCESS_LIMIT:
        return
    compared = f"{what} {euros(total)}, limit {euros(TOTAL_EXCESS_LIMIT)}"
    if case.incomplete:
        found.miss(f"{compared}, and {UNREAD_ORDER.lower()}")
    else:
        found.fail(compared)


def _billed_amount(line: Line) -> Decimal | None:
    """Quantity times billed unit price; the net amount when the price is derived from it."""
    if line.quantity is None or billed_price(line) is None:
        return None
    return line.net if line.unit_price is None else line.quantity * line.unit_price


def _agreed_cost(case: Case, article: str, lines: list[Line]) -> Decimal | None:
    """What the billed orders agreed for the billed quantity; None if it cannot be told."""
    prices = order_prices(case, article)
    known = {price for price in prices if price is not None}
    quantities = [line.quantity for line in lines if line.quantity is not None]
    if None in prices or len(quantities) < len(lines):
        return None
    # with one price the placement does not matter, and neither does what was billed before
    if len(known) == 1:
        return sum(quantities, Decimal(0)) * known.pop()
    if case.supplier is None:
        return None
    shares = place(
        article,
        [Wanted(q, line.named_order) for q, line in zip(quantities, lines, strict=True)],
        case.orders,
        case.records.receipts,
        case.earlier_invoices,
        case.records.catalogue,
    )
    return sum((s.quantity * s.agreed for s in shares if s.agreed is not None), Decimal(0))


def _may_be_more_of(case: Case, article: str) -> bool:
    """Whether a line that could not be identified may bill this article too."""
    return any(
        case.article(line) is None
        and (
            (line.code is None and line.description is None)
            or article in codes_for(line, case.order_lines())
        )
        for line in case.lines
    )


def _check_article_costs(case: Case, articles: dict[str, list[Line]], found: Findings) -> None:
    """An article costs at most what the billed orders agreed for it together.

    With a single agreed price the 2% here never binds before the 2% on each unit price. The
    amount above the cost still counts towards the 50.00 shared by all articles.
    """
    above: list[Decimal] = []
    for article, lines in articles.items():
        amounts = [a for line in lines if (a := _billed_amount(line)) is not None]
        cost = _agreed_cost(case, article, lines)
        if case.supplier is None and len(set(order_prices(case, article))) > 1:
            found.miss(f"{article}: earlier invoices are unknown, so its cost cannot be placed")
        # a part of an article has another cost than the whole, so a part is not judged
        if cost is None or len(amounts) < len(lines) or _may_be_more_of(case, article):
            continue
        amount = sum(amounts, Decimal(0))
        limit = cost * (1 + PRICE_TOLERANCE)
        compared = (
            f"{article}: billed {euros(amount)}, the billed orders agreed {euros(cost)} for it, "
            f"limit {money(limit.normalize())} EUR"
        )
        if amount > limit:
            if case.incomplete:
                found.miss(f"{compared}, and {UNREAD_ORDER.lower()}")
            else:
                found.fail(compared)
        above.append(max(amount - cost, Decimal(0)))
    what = "Amounts above what the billed orders agreed add up to"
    _check_total(case, found, what, sum(above, Decimal(0)))


def _check_charges(case: Case, found: Findings) -> None:
    amounts: list[Decimal] = []
    for index, adjustment in enumerate(case.doc.adjustments):
        if adjustment.kind is not AdjustmentKind.CHARGE:
            continue
        found.look(f"adjustments.{index}.amount")
        amount = read_number(adjustment.amount)
        if amount is None:
            found.miss("The amount of an extra charge was not read")
        else:
            amounts.append(amount)
    total = sum(amounts, Decimal(0))
    compared = f"Extra charges {euros(total)}, limit {euros(CHARGE_LIMIT)}"
    if total > CHARGE_LIMIT:
        found.fail(compared)
    elif amounts:
        found.hold(compared)


def _check_currency(case: Case, found: Findings) -> None:
    found.look("currency")
    currency = read_text(case.doc.currency)
    if currency is None:
        found.miss("The currency was not read")
    elif currency != CURRENCY:
        found.fail(f"The invoice is in {currency}, orders are in {CURRENCY}")


def check_price(case: Case) -> CheckResult:
    found = Findings(CheckName.PRICE)
    articles = identified_articles(case, found)
    _check_unit_prices(case, articles, found)
    _check_article_costs(case, articles, found)
    _check_charges(case, found)
    _check_currency(case, found)
    return found.result("Prices, charges and currency are within the policy")
