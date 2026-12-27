"""R5: the price is the agreed one."""

from dataclasses import dataclass
from decimal import Decimal

from bap.contracts import AdjustmentKind, CheckName, CheckResult, PurchaseOrder

from .case import Case, Line
from .findings import Findings
from .limits import CHARGE_LIMIT, CURRENCY, PRICE_TOLERANCE, TOTAL_EXCESS_LIMIT
from .orders import UNREAD_ORDER, identified_articles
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


def catalogue_price(case: Case, order: PurchaseOrder, article: str) -> Decimal | None:
    """The price that was valid on the order date."""
    valid = [
        entry
        for entry in case.records.catalogue
        if entry.supplier_id == order.supplier_id
        and entry.article.strip() == article
        and entry.valid_from <= order.ordered_on
        and (entry.valid_to is None or order.ordered_on <= entry.valid_to)
    ]
    return max(valid, key=lambda e: e.valid_from).unit_price if valid else None


def agreed_price(case: Case, article: str) -> Decimal | None:
    """The highest over the billed orders; None when one of them has no price on the books."""
    prices: list[Decimal] = []
    for order in case.orders:
        for line in order.lines:
            if line.article.strip() != article:
                continue
            price = line.unit_price
            if price is None:
                price = catalogue_price(case, order, article)
            if price is None:
                return None
            prices.append(price)
    return max(prices, default=None)


def _check_unit_prices(case: Case, found: Findings) -> None:
    excesses: list[Decimal] = []
    complete = True
    for article, lines in identified_articles(case, found).items():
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
    if total > TOTAL_EXCESS_LIMIT and reliable and not case.incomplete:
        found.fail(
            f"Total excess over agreed prices {euros(total)}, limit {euros(TOTAL_EXCESS_LIMIT)}"
        )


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
    _check_unit_prices(case, found)
    _check_charges(case, found)
    _check_currency(case, found)
    return found.result("Prices, charges and currency are within the policy")
