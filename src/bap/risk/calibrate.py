"""Learn then Test with a fixed sequence (arXiv 2110.01052).

A threshold t approves every invoice without a veto (``bap.risk.decide``) whose score (the number of
missing checks) is at most t. Its risk is the share of wrong approvals among the approved ones.

Dev data picks where the sequence starts. Calibration data then tests one threshold after the
other, from the start to looser ones, against "the risk is above alpha", and stops at the first
one it cannot reject. The returned threshold has a risk above alpha with probability at most
delta, over the draw of the calibration sample. This needs a sample drawn independently of dev and
like the invoices to be decided. It does not need the risk to grow with the threshold.
"""

from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from typing import NamedTuple

from bap.contracts import CheckName, Model
from bap.risk.bounds import binom_cdf, binom_quantile

THRESHOLDS = range(len(CheckName) + 1)


class Judged(NamedTuple):
    """One invoice whose right answer is known."""

    vetoed: bool
    score: int
    loss: bool
    """Approving it would be wrong."""


class Stop(Model):
    """One position of the dial: at most ``alpha`` wrong approvals, error budget ``delta``."""

    alpha: Decimal
    delta: Decimal


# The budgets add up to 0.05, so all three certificates hold together with 95% confidence.
STOPS = (
    Stop(alpha=Decimal("0.01"), delta=Decimal("0.03")),
    Stop(alpha=Decimal("0.02"), delta=Decimal("0.01")),
    Stop(alpha=Decimal("0.05"), delta=Decimal("0.01")),
)


class Step(Model):
    """The test of one threshold on the calibration sample."""

    threshold: int
    approvals: int
    losses: int
    p_value: float
    certified: bool


class Certificate(Model):
    stop: Stop
    start: int
    threshold: int | None
    """The loosest certified threshold that calibration has seen at work: a looser one that
    approved no further invoice there does not count. None means that every invoice is held."""
    steps: tuple[Step, ...]
    sample_size: int


def p_value(losses: int, approvals: int, alpha: Decimal) -> float:
    """P[Bin(approvals, alpha) <= losses], and 1.0 without approvals.

    Small values speak against "the risk is above alpha".
    """
    if approvals == 0:
        return 1.0
    return binom_cdf(losses, approvals, float(alpha))


def _count(tally: Counter[Judged], threshold: int) -> tuple[int, int]:
    """Approvals and losses among them."""
    approved = [(j, c) for j, c in tally.items() if not j.vetoed and j.score <= threshold]
    return sum(c for _, c in approved), sum(c for j, c in approved if j.loss)


def _tolerated_losses(approvals: int, stop: Stop) -> int:
    """The most losses with which a threshold is still certified, or -1 if none."""
    most = binom_quantile(float(stop.delta), approvals, float(stop.alpha))
    return most if p_value(most, approvals, stop.alpha) <= float(stop.delta) else most - 1


def choose_start(dev: Sequence[Judged], stop: Stop, n: int) -> int:
    """The threshold where the sequence starts, chosen on dev for a calibration sample of size n.

    For every threshold, dev gives the approval share a and the risk estimate
    r = (k + 1/2) / (approved on dev + 1), with k losses. The power of the threshold is the
    probability that the calibration sample certifies it, taken as
    P[Bin(round(a * n), r) <= tolerated losses]. The start is the strictest threshold whose power
    is within 0.01 of the best.
    """
    tally = Counter(dev)
    powers: list[float] = []
    for threshold in THRESHOLDS:
        approved, losses = _count(tally, threshold)
        risk = (losses + 0.5) / (approved + 1)
        approvals = round(approved / len(dev) * n)
        powers.append(binom_cdf(_tolerated_losses(approvals, stop), approvals, risk))
    best = max(powers)
    return next(t for t, power in zip(THRESHOLDS, powers, strict=True) if power >= best - 0.01)


def calibrate(sample: Sequence[Judged], start: int, stop: Stop) -> Certificate:
    """Test thresholds from ``start`` to looser ones up to the first that fails. The result is the
    highest score among the invoices that the last certified threshold approves.

    So no invoice is approved with more missing checks than one in the sample had. If ``start``
    fails, nothing is certified and nothing stricter is tried. The same holds if every approved
    invoice scores below ``start``: the sequence never tested such a threshold.
    """
    tally = Counter(sample)
    steps: list[Step] = []
    last_certified: int | None = None
    for threshold in THRESHOLDS[start:]:
        approvals, losses = _count(tally, threshold)
        p = p_value(losses, approvals, stop.alpha)
        certified = p <= float(stop.delta)
        steps.append(
            Step(
                threshold=threshold,
                approvals=approvals,
                losses=losses,
                p_value=p,
                certified=certified,
            )
        )
        if not certified:
            break
        last_certified = threshold
    seen = [
        judged.score
        for judged in tally
        if last_certified is not None and not judged.vetoed and judged.score <= last_certified
    ]
    highest = max(seen, default=None)
    return Certificate(
        stop=stop,
        start=start,
        threshold=highest if highest is not None and highest >= start else None,
        steps=tuple(steps),
        sample_size=len(sample),
    )


def dial(dev: Sequence[Judged], sample: Sequence[Judged]) -> tuple[Certificate, ...]:
    """One certificate for each of the three stops, in the order of ``STOPS``."""
    return tuple(calibrate(sample, choose_start(dev, stop, len(sample)), stop) for stop in STOPS)
