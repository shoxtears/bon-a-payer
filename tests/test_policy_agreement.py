"""Two programs read ``docs/POLICY.md`` separately: the oracle and the checks must agree.

The reading is perfect here (the document as generated), so every difference is a difference in
the understanding of the policy. Corrections that came out of it are listed in its part 3.
"""

import pytest

from bap.contracts import (
    CheckName,
    CheckResult,
    CheckStatus,
    FileFormat,
    History,
    InvoiceReading,
    LinkSource,
    OrderLink,
)
from bap.foundry import MAIN, Problem, Truth, forced, generate, oracle
from bap.match import run_checks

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


def judge(history: History, truth: Truth) -> tuple[CheckResult, ...]:
    """The checks with a perfect reading and an order search that finds the only fitting set."""
    found = None
    if history.billed_orders and "R3" not in truth.broken_rules:
        found = OrderLink(order_numbers=history.billed_orders, source=LinkSource.PERSON)
    reading = InvoiceReading(page=history.page, xml=history.xml)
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
