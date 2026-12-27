"""Two programs read ``docs/POLICY.md`` separately: the oracle and the checks must agree.

The reading is perfect here (the document as generated), so every difference is a difference in
the understanding of the policy. Corrections that came out of it are listed in its part 3.
"""

import random
from decimal import Decimal
from importlib import import_module

import pytest

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    Field,
    FileFormat,
    History,
    InvoiceDoc,
    InvoiceReading,
    LinkSource,
    OrderLink,
    RegisteredInvoice,
    RegisteredLine,
    Unit,
)
from bap.foundry import MAIN, Problem, Truth, forced, generate, oracle
from bap.match import run_checks
from bap.workflow.allocate import allocate
from tests.foundry.test_oracle import ORDERED, _billed, _Order

RULES = {
    CheckName.IDENTITY: "R2",
    CheckName.ORDER_LINK: "R3",
    CheckName.RECEIPT: "R4",
    CheckName.QUANTITY: "R4",
    CheckName.PRICE: "R5",
    CheckName.TAX: "R6",
    CheckName.BANK_ACCOUNT: "R7",
    CheckName.NO_DUPLICATE: "R8",
    CheckName.XML_MATCHES_PAGE: "R9",
}


def _typed(doc: InvoiceDoc | None, stated: str) -> InvoiceDoc | None:
    return doc and doc.model_copy(update={"document_type": Field[str](value=stated)})


def as_read(history: History) -> InvoiceReading:
    """A perfect reading. The generator makes ordinary invoices only, so the title and the type
    code, which its documents do not carry, are those of one."""
    return InvoiceReading(page=_typed(history.page, "Facture"), xml=_typed(history.xml, "380"))


def judge(history: History, truth: Truth) -> tuple[CheckResult, ...]:
    """The checks with a perfect reading and an order search that finds the only fitting set."""
    found = None
    if history.billed_orders and "R3" not in truth.broken_rules:
        found = OrderLink(order_numbers=history.billed_orders, source=LinkSource.PERSON)
    reading = as_read(history)
    return run_checks(reading, history.records, history.received_on, found)


def names(checks: tuple[CheckResult, ...], status: CheckStatus) -> set[CheckName]:
    return {check.name for check in checks if check.status is status}


def test_an_approvable_invoice_fails_no_check() -> None:
    for seed in range(10_000, 11_000):
        history = generate(seed, MAIN)
        truth = oracle(history)
        if truth.should_approve:
            assert not names(judge(history, truth), CheckStatus.FAILED), history.history_id


@pytest.mark.parametrize("kind", Problem)
def test_a_broken_rule_fails_its_check(kind: Problem) -> None:
    """Rule for rule equal. Only without a known order may a broken rule show as ``missing``."""
    exact = 0
    for seed in range(11_000, 11_100):
        history = generate(seed, forced(MAIN, kind))
        truth = oracle(history)
        checks = judge(history, truth)
        failed = {RULES[name] for name in names(checks, CheckStatus.FAILED)}
        missing = names(checks, CheckStatus.MISSING)
        expected = set(truth.broken_rules)
        assert expected
        if CheckName.ORDER_LINK in missing:
            assert failed <= expected <= failed | {RULES[name] for name in missing}
        else:
            assert failed == expected, history.history_id
            exact += 1
    assert exact >= 50


def test_the_formats_are_all_covered() -> None:
    formats = {generate(seed, MAIN).file_format for seed in range(10_000, 10_100)}
    assert formats == set(FileFormat)


def shared_articles(rng: random.Random) -> History | None:
    """Up to three orders that share articles at different prices."""
    numbers = ["PO-1", "PO-2", "PO-10"][: rng.randint(1, 3)]
    prices = rng.choice([["1.00", "100.00"], ["10.00", "10.20", "10.50"], ["5.00", "7.00"]])
    orders = [
        _Order(number, rng.choice(["0", "1", "5", "10", "100"]), rng.choice(prices), article)
        for number in numbers
        for article in ("A1", "A2")
        if rng.random() < 0.8
    ]
    if {order.number for order in orders} != set(numbers):
        return None
    lines: list[tuple[str, str] | tuple[str, str, str]] = []
    articles: list[str] = []
    for order in orders:
        quantity = rng.choice([order.accepted, "1", "10", "101"])
        factor = Decimal(rng.choice(["1", "1", "0.98", "1.02", "1.0201"]))
        price = str(Decimal(rng.choice([order.price, *prices])) * factor)
        line = (quantity if quantity != "0" else "1", price)
        lines.append((*line, rng.choice(numbers)) if rng.random() < 0.4 else line)
        articles.append(order.article)
    billed = rng.choice(orders)
    before = RegisteredLine(
        order_number=billed.number,
        article=billed.article,
        quantity=Decimal(rng.choice([1, 3, 10])),
        unit_price=Decimal(billed.price),
    )
    earlier = RegisteredInvoice(
        number="OLD-1",
        supplier_id="S1",
        issue_date=ORDERED,
        total_gross=Decimal(1),
        lines=(before,),
    )
    return _billed(
        orders,
        lines,
        unit=rng.choice([Unit.PIECE, Unit.KILOGRAM]),
        articles=articles,
        earlier=(earlier,) if rng.random() < 0.4 else (),
    )


def test_articles_on_several_orders_are_priced_and_booked_alike() -> None:
    truth_of = import_module("bap.foundry.oracle")
    rng = random.Random(5)  # noqa: S311
    seen = {True: 0, False: 0}
    for history in filter(None, (shared_articles(rng) for _ in range(1500))):
        truth = oracle(history)
        page = history.page
        assert page is not None
        checks = run_checks(InvoiceReading(page=page), history.records, history.received_on)
        breaks = "R5" in truth.broken_rules
        seen[breaks] += 1
        expected = CheckStatus.FAILED if breaks else CheckStatus.CONFIRMED
        assert {c.status for c in checks if c.name is CheckName.PRICE} == {expected}, history

        booked = allocate(page.lines, history.records.orders, history.records, "S1")
        for article in {line.article.value for line in page.lines}:
            lines = [line for line in page.lines if line.article.value == article]
            agreed = {
                order.number: truth_of._order_price(history, order, article)
                for order in history.records.orders
            }
            shares = [line for line in booked if line.article == article]
            assert sum(s.quantity for s in shares) == sum(x.quantity.value or 0 for x in lines)
            cost = sum(s.quantity * agreed[s.order_number] for s in shares)
            assert cost == truth_of._cost(history, article, lines), history
    assert min(seen.values()) > 200
