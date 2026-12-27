"""R3 and R4: the goods were ordered, arrived, and are billed once."""

from decimal import Decimal

from bap.contracts import CheckName, CheckResult, OrderStatus

from .case import Case, Line, codes_for
from .findings import Findings
from .values import plain

UNREAD_ORDER = "An order number on the invoice was not read"


def _check_known_orders(case: Case, found: Findings) -> None:
    for order in case.orders:
        if order.status is not OrderStatus.OPEN:
            found.fail(f"Order {order.number} is {order.status.value}")
        if case.supplier is not None and order.supplier_id != case.supplier.supplier_id:
            found.fail(f"Order {order.number} belongs to another supplier")


def _check_articles_are_ordered(case: Case, found: Findings) -> None:
    listed = case.order_lines()
    # with a number still unexplained, the article may be on that order
    all_known = not case.unknown_numbers and not case.incomplete
    numbers = ", ".join(order.number for order in case.orders)
    for line in case.lines:
        if line.code is None and line.description is None:
            found.miss(f"{line.label} has neither an article code nor a description")
        elif not codes_for(line, listed):
            note = f"{line.label} is not on order {numbers}"
            if all_known:
                found.fail(note)
            else:
                found.miss(note)


def check_order_link(case: Case) -> CheckResult:
    found = Findings(CheckName.ORDER_LINK)
    case.look_at_orders(found)
    for number in case.unknown_numbers:
        found.miss(f"Order number {number} is not on our books and was not replaced")
    if case.incomplete:
        found.miss(UNREAD_ORDER)
    if not case.lines:
        found.miss("No invoice line was read")
    if not case.orders:
        found.miss("No order on our books is known for this invoice")
        return found.result("")
    _check_known_orders(case, found)
    _check_articles_are_ordered(case, found)
    if case.supplier is None:
        found.miss("The supplier of the orders cannot be compared, no supplier record was found")
    numbers = ", ".join(order.number for order in case.orders)
    return found.result(f"All billed articles are on open order {numbers} of this supplier")


def identified_articles(case: Case, found: Findings) -> dict[str, list[Line]]:
    """Lines per article on the known orders; notes as missing what cannot be placed."""
    case.look_at_orders(found)
    lines: dict[str, list[Line]] = {}
    if not case.orders:
        found.miss("No order on our books is known for this invoice")
        return lines
    if not case.lines:
        found.miss("No invoice line was read")
    for line in case.lines:
        article = case.article(line)
        if article is None:
            found.miss(f"{line.label} cannot be identified on the known orders")
        else:
            lines.setdefault(article, []).append(line)
    return lines


def check_receipt(case: Case) -> CheckResult:
    found = Findings(CheckName.RECEIPT)
    for article in identified_articles(case, found):
        accepted = case.accepted(article, case.order_numbers)
        if accepted is not None:
            found.hold(f"{article}: {plain(accepted)} accepted")
        elif case.incomplete:
            found.miss(
                f"{article}: nothing accepted on the orders read, and {UNREAD_ORDER.lower()}"
            )
        else:
            found.fail(f"{article}: no accepted quantity on the billed orders")
    return found.result("Every billed article has an accepted quantity")


def check_quantity(case: Case) -> CheckResult:
    found = Findings(CheckName.QUANTITY)
    articles = identified_articles(case, found)
    if case.supplier is None:
        found.miss("Earlier invoices cannot be looked up, no supplier record was found")
    if case.incomplete:
        found.miss(UNREAD_ORDER)
    for article, lines in articles.items():
        found.look(*(line.path("quantity") for line in lines))
        read = [line.quantity for line in lines if line.quantity is not None]
        unread = len(lines) - len(read)
        for line in lines:
            if line.quantity is None:
                found.miss(f"{line.label}: the quantity was not read")
            elif line.quantity <= 0:
                found.fail(f"{line.label}: the quantity {plain(line.quantity)} is not above zero")
        now = sum(read, Decimal(0))
        earlier = case.billed_earlier(article, case.order_numbers)
        limit = case.quantity_limit(article, case.orders)
        compared = (
            f"{article}: billed now {plain(now)} plus earlier {plain(earlier)}, "
            f"limit {plain(limit)}"
        )
        # an unread return could bring a partial sum back under the limit
        partial_return = unread and any(q < 0 for q in read)
        if now + earlier <= limit:
            found.hold(compared)
        elif not case.incomplete and not partial_return:
            found.fail(compared)
    return found.result("Billed quantities are within the accepted ones")
