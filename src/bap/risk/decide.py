"""Turns the ten check results into approve or hold."""

from collections.abc import Sequence
from decimal import Decimal

from bap.contracts import CheckResult, CheckStatus, Decision, Outcome


def decide(checks: Sequence[CheckResult], threshold: int | None, alpha: Decimal | None) -> Decision:
    """Any failed check holds. So does a missing threshold, and too many missing checks."""
    failed = any(check.status is CheckStatus.FAILED for check in checks)
    score = sum(check.status is CheckStatus.MISSING for check in checks)
    approve = not failed and threshold is not None and score <= threshold
    return Decision(
        outcome=Outcome.APPROVE if approve else Outcome.HOLD,
        checks=tuple(checks),
        score=score,
        threshold=threshold,
        alpha=alpha,
    )
