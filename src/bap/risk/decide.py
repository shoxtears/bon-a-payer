"""Turns the eleven check results into approve or hold."""

from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import CheckName, CheckResult, CheckStatus, Decision, Outcome

MONEY = frozenset(
    {
        CheckName.DOCUMENT_TYPE,
        CheckName.ORDER_LINK,
        CheckName.RECEIPT,
        CheckName.QUANTITY,
        CheckName.PRICE,
        CheckName.TAX,
        CheckName.NO_DUPLICATE,
    }
)
"""The checks that say what we owe. A supplier could leave out a quantity to escape them."""


def vetoed(checks: Sequence[CheckResult]) -> bool:
    """Held at every threshold: a check failed, one of ``MONEY`` could not be decided, or the
    results were made without ``document_type``, by the software before version 2."""
    return all(c.name is not CheckName.DOCUMENT_TYPE for c in checks) or any(
        check.status is CheckStatus.FAILED
        or (check.name in MONEY and check.status is CheckStatus.MISSING)
        for check in checks
    )


def decide(checks: Sequence[CheckResult], threshold: int | None, alpha: Decimal | None) -> Decision:
    """A veto holds. So does a missing threshold, and so do too many missing checks."""
    score = sum(check.status is CheckStatus.MISSING for check in checks)
    approve = not vetoed(checks) and threshold is not None and score <= threshold
    return Decision(
        outcome=Outcome.APPROVE if approve else Outcome.HOLD,
        checks=tuple(checks),
        score=score,
        threshold=threshold,
        alpha=alpha,
    )
