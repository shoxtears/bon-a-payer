"""R8: the invoice is not a second one for the same goods."""

from decimal import Decimal

from bap.contracts import CheckName, CheckResult, PurchaseOrder, RegisteredInvoice

from .case import Case, codes_for, only
from .findings import Findings
from .normalise import reference
from .values import euros, read_number, read_text, shown


def billed_now(case: Case, orders: tuple[PurchaseOrder, ...]) -> dict[str, Decimal] | None:
    """Quantity per article; None when a line has no quantity or cannot be identified."""
    catalogue = [
        e
        for e in case.records.catalogue
        if case.supplier is not None and e.supplier_id == case.supplier.supplier_id
    ]
    totals: dict[str, Decimal] = {}
    for line in case.lines:
        article = (
            line.code
            or only(codes_for(line, case.order_lines(orders)))
            or only(codes_for(line, catalogue))
        )
        if article is None or line.quantity is None:
            return None
        totals[article] = totals.get(article, Decimal(0)) + line.quantity
    return totals or None


def billed_then(invoice: RegisteredInvoice) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for line in invoice.lines:
        article = line.article.strip()
        totals[article] = totals.get(article, Decimal(0)) + line.quantity
    return totals


def orders_of_both(case: Case, invoice: RegisteredInvoice) -> tuple[PurchaseOrder, ...]:
    numbers = case.order_numbers | {reference(line.order_number) for line in invoice.lines}
    return case.orders_numbered(frozenset(numbers))


def receipts_cover_both(
    case: Case, orders: tuple[PurchaseOrder, ...], now: dict[str, Decimal]
) -> bool:
    """R4 over the orders of both; the earlier invoice is among those already billed."""
    numbers = frozenset(reference(order.number) for order in orders)
    return all(
        quantity + case.billed_earlier(article, numbers) <= case.quantity_limit(article, orders)
        for article, quantity in now.items()
    )


def _compare_goods(case: Case, earlier: RegisteredInvoice, found: Findings) -> None:
    """Same total and same articles in the same quantities."""
    gross = read_number(case.doc.total_gross)
    if gross is not None and gross != earlier.total_gross:
        return
    orders = orders_of_both(case, earlier)
    now, then = billed_now(case, orders), billed_then(earlier)
    name = f"invoice {earlier.number} of {euros(earlier.total_gross)}"
    if now is not None and now != then:
        return
    if gross is None or now is None:
        found.miss(f"It cannot be told whether this repeats {name}, a value was not read")
    elif not case.orders:
        found.miss(f"Same total and articles as {name}, and no order is known to compare receipts")
    elif receipts_cover_both(case, orders, now):
        found.hold(f"Same total and articles as {name}, and the receipts cover both")
    elif case.incomplete:
        found.miss(f"Same total and articles as {name}, and an order number was not read")
    else:
        found.fail(f"Same total and articles as {name}, and the receipts do not cover both")


def check_no_duplicate(case: Case) -> CheckResult:
    found = Findings(CheckName.NO_DUPLICATE)
    found.look("number", "total_gross")
    for line in case.lines:
        found.look(line.path("article"), line.path("quantity"))
    number = read_text(case.doc.number, reference)
    if number is None:
        found.miss("The invoice number was not read")
    if case.supplier is None:
        found.miss("Earlier invoices cannot be looked up, no supplier record was found")
    for earlier in case.earlier_invoices:
        if number is not None and reference(earlier.number) == number:
            written = shown(case.doc.number.value or "")
            found.fail(f"Invoice number {written} is already registered as {earlier.number}")
        else:
            _compare_goods(case, earlier, found)
    count = len(case.earlier_invoices)
    return found.result(
        f"Invoice number {shown(case.doc.number.value or '')} and its goods repeat no earlier "
        f"invoice (earlier invoices compared: {count})"
    )
