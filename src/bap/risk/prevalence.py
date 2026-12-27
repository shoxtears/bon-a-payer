"""The risk among approved invoices if problems were more or less common than in the data.

This is hypothetical: it assumes that the miss rate of each kind of problem and the pass rate of
clean invoices stay the same, and that only the share of problem invoices changes.
"""

from collections.abc import Mapping

from bap.contracts import Model
from bap.risk.bounds import lower, upper


class Interval(Model):
    point: float
    upper: float
    """Holds with 95% confidence: 2.5% goes to the miss rates and 2.5% to the clean pass rate."""


def _risk(p: float, miss: float, clean: float) -> float:
    return p * miss / (p * miss + (1 - p) * clean)


def risk_at_prevalence(
    miss_by_kind: Mapping[str, tuple[int, int]],
    clean_pass: tuple[int, int],
    mix: Mapping[str, float],
    p: float,
) -> Interval | None:
    """p * m / (p * m + (1 - p) * c) at problem share ``p``. None if nothing would be approved.

    ``miss_by_kind`` gives (approved, invoices) for invoices with each kind of problem,
    ``clean_pass`` the same for invoices without one. ``mix`` weighs the kinds; m is the weighted
    miss rate and c the clean pass rate. For the upper end, each of the K miss rates gets its
    upper bound at level 1 - 0.025 / K (Bonferroni) and c its lower bound at level 0.975.
    """
    if mix.keys() != miss_by_kind.keys():
        raise ValueError("mix and miss_by_kind must name the same kinds")
    total = sum(mix.values())
    level = 1 - 0.025 / len(mix)
    miss = sum(mix[kind] * k / n for kind, (k, n) in miss_by_kind.items()) / total
    miss_high = sum(mix[kind] * upper(k, n, level) for kind, (k, n) in miss_by_kind.items()) / total
    clean = clean_pass[0] / clean_pass[1]
    if p * miss + (1 - p) * clean == 0:
        return None
    return Interval(
        point=_risk(p, miss, clean), upper=_risk(p, miss_high, lower(*clean_pass, 0.975))
    )
