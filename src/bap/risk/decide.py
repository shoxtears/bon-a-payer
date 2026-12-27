"""Turns the ten check results into approve or hold."""

from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import CheckName, CheckResult, CheckStatus, Decision, Outcome


def vetoed(checks: Sequence[CheckResult]) -> bool:
    """Held at every threshold: a check failed, or the billed orders are not certain, and then
    there is nothing to post against."""
    return any(
        check.status is CheckStatus.FAILED
        or (check.name is CheckName.ORDER_LINK and check.status is CheckStatus.MISSING)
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
