"""The contracts reject the shapes that would let a wrong decision or posting through."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from bap.contracts import (
    POSTING_TRANSITIONS,
    CheckName,
    CheckResult,
    CheckStatus,
    Decision,
    Field,
    InvoiceDoc,
    InvoiceLine,
    InvoiceReading,
    Money,
    Number,
    Outcome,
    PostingState,
)


def checks(**changed: CheckStatus) -> tuple[CheckResult, ...]:
    return tuple(
        CheckResult(name=n, status=changed.get(n.value, CheckStatus.CONFIRMED), reason="r")
        for n in CheckName
    )


def test_binary_floats_are_rejected() -> None:
    with pytest.raises(ValidationError, match="binary floats"):
        Field[Number].model_validate({"value": 0.1})
    with pytest.raises(ValidationError, match="binary floats"):
        Money.model_validate({"amount": 1.0})


def test_money_does_not_mix_currencies() -> None:
    assert Money(amount=Decimal("1.10")) + Money(amount=Decimal("2.20")) == Money(
        amount=Decimal("3.30")
    )
    with pytest.raises(ValueError, match="cannot combine"):
        Money(amount=Decimal(1)) - Money(amount=Decimal(1), currency="CHF")


def test_document_survives_json_with_exact_decimals() -> None:
    doc = InvoiceDoc(
        total_gross=Field[Number](value=Decimal("1200.10")),
        lines=(InvoiceLine(quantity=Field[Number](value=Decimal("0.300"))),),
    )
    again = InvoiceDoc.model_validate_json(doc.model_dump_json())
    assert again == doc
    assert str(again.lines[0].quantity.value) == "0.300"


def test_reading_needs_a_source() -> None:
    with pytest.raises(ValidationError, match="page, XML or both"):
        InvoiceReading()


def test_failed_check_can_never_be_approved() -> None:
    with pytest.raises(ValidationError, match="failed check"):
        Decision(
            outcome=Outcome.APPROVE,
            checks=checks(price=CheckStatus.FAILED),
            score=0,
            threshold=10,
        )


@pytest.mark.parametrize("threshold", [None, 0])
def test_approval_needs_a_threshold_that_covers_the_score(threshold: int | None) -> None:
    with pytest.raises(ValidationError, match="not within the threshold"):
        Decision(
            outcome=Outcome.APPROVE,
            checks=checks(bank_account=CheckStatus.MISSING),
            score=1,
            threshold=threshold,
        )


def test_score_is_the_number_of_missing_checks() -> None:
    with pytest.raises(ValidationError, match="score is 0 but 1"):
        Decision(
            outcome=Outcome.HOLD,
            checks=checks(tax=CheckStatus.MISSING),
            score=0,
            threshold=None,
        )


def test_each_check_appears_exactly_once() -> None:
    with pytest.raises(ValidationError, match="exactly once"):
        Decision(outcome=Outcome.HOLD, checks=checks()[:9], score=0, threshold=None)


def test_what_may_have_been_booked_never_returns_to_ready() -> None:
    """A refusal booked nothing, a void reservation was never sent, and UNRESOLVED goes back only
    on the ERP's closed ledger.
    """
    sources = {s for s, targets in POSTING_TRANSITIONS.items() if PostingState.READY in targets}
    assert sources == {PostingState.UNRESOLVED, PostingState.REJECTED, PostingState.VOID}
    assert set(POSTING_TRANSITIONS) == set(PostingState)
