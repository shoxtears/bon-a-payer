"""The guarantee, checked by drawing many calibration sets from a world with known risks.

Scores run from 0 to 4 and riskier invoices have higher scores. The risk among the approved
invoices is 0.50% at threshold 0, then 1.02%, 2.03% and 5.05%: each stop has one threshold
just above its alpha.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from decimal import Decimal
from itertools import chain, repeat

import numpy as np
import pytest

from bap.risk.calibrate import (
    STOPS,
    Certificate,
    Judged,
    Stop,
    calibrate,
    choose_start,
    dial,
    p_value,
)

DRAWS = 2000
SIZE = 3000
SEED = 20261227

# Score: (share of all invoices, probability that an approval is wrong). The rest is vetoed.
WORLD = {
    0: (0.40, 0.0050),
    1: (0.20, 0.0206),
    2: (0.12, 0.0708),
    3: (0.08, 0.3223),
    4: (0.05, 0.6000),
}
VETOED = 1 - sum(share for share, _ in WORLD.values())

ONE_PERCENT = STOPS[0]


def true_risk(threshold: int) -> float:
    approved = [(share, risk) for score, (share, risk) in WORLD.items() if score <= threshold]
    return sum(share * risk for share, risk in approved) / sum(share for share, _ in approved)


def unsafe(threshold: int | None, stop: Stop) -> bool:
    return threshold is not None and true_risk(threshold) > float(stop.alpha)


def draws(count: int, size: int = SIZE, seed: int = SEED) -> list[list[Judged]]:
    outcomes = [Judged(vetoed=True, score=0, loss=False)]
    probabilities = [VETOED]
    for score, (share, risk) in WORLD.items():
        outcomes += [Judged(False, score, True), Judged(False, score, False)]
        probabilities += [share * risk, share * (1 - risk)]
    counts = np.random.default_rng(seed).multinomial(size, probabilities, size=count)
    # The order within a sample does not matter to the rule.
    return [list(chain.from_iterable(map(repeat, outcomes, row.tolist()))) for row in counts]


def limit(delta: float) -> float:
    """delta plus three Monte Carlo standard errors."""
    return delta + 3 * float(np.sqrt(delta * (1 - delta) / DRAWS))


def share(samples: Sequence[list[Judged]], event: Callable[[list[Judged]], bool]) -> float:
    return sum(map(event, samples)) / len(samples)


def test_the_world_has_one_threshold_just_above_each_alpha() -> None:
    risks = [true_risk(threshold) for threshold in range(4)]
    assert risks == pytest.approx([0.0050, 0.0102, 0.0203, 0.0505], abs=1e-4)


def first_unsafe(stop: Stop) -> int:
    return next(threshold for threshold in range(11) if unsafe(threshold, stop))


@pytest.mark.parametrize("start", [0, first_unsafe(ONE_PERCENT)])
def test_guarantee_by_simulation(start: int) -> None:
    """Starting on the unsafe threshold itself is the hardest case."""

    def wrong(sample: list[Judged]) -> bool:
        return unsafe(calibrate(sample, start, ONE_PERCENT).threshold, ONE_PERCENT)

    assert share(draws(DRAWS), wrong) <= limit(float(ONE_PERCENT.delta))


@pytest.mark.parametrize("starts", ["chosen on dev", "on the unsafe thresholds"])
def test_all_three_stops_hold_jointly(starts: str) -> None:
    dev = draws(1, size=1000, seed=SEED + 1)[0]
    if starts == "chosen on dev":
        first = [choose_start(dev, stop, SIZE) for stop in STOPS]
    else:
        first = [first_unsafe(stop) for stop in STOPS]
    certified = [
        [calibrate(sample, start, stop) for start, stop in zip(first, STOPS, strict=True)]
        for sample in draws(DRAWS)
    ]
    wrong = sum(any(unsafe(c.threshold, c.stop) for c in three) for three in certified)
    assert wrong / DRAWS <= limit(0.05)
    if starts == "chosen on dev":
        # A rule that never certifies would pass the line above.
        assert sum(three[2].threshold is not None for three in certified) / DRAWS > 0.9


def test_the_guarantee_test_has_teeth() -> None:
    def naive(sample: list[Judged]) -> bool:
        """The loosest threshold whose observed risk is at most alpha."""
        tally = Counter(sample)
        approvals = losses = 0
        loosest = None
        for threshold in range(11):
            wrong = tally[Judged(False, threshold, True)]
            approvals += wrong + tally[Judged(False, threshold, False)]
            losses += wrong
            if losses <= float(ONE_PERCENT.alpha) * approvals:
                loosest = threshold
        return unsafe(loosest, ONE_PERCENT)

    assert share(draws(DRAWS), naive) > limit(float(ONE_PERCENT.delta))


def invoices(score: int, count: int, losses: int = 0) -> list[Judged]:
    return [Judged(False, score, index < losses) for index in range(count)]


def test_none_when_nothing_is_safe() -> None:
    sample = invoices(0, 2000, losses=200)
    certificate = calibrate(sample, 0, ONE_PERCENT)
    assert certificate.threshold is None
    assert [step.certified for step in certificate.steps] == [False]
    assert certificate.sample_size == 2000


def test_zero_approvals_never_certify() -> None:
    assert p_value(0, 0, Decimal("0.05")) == 1.0
    sample = [Judged(True, 0, False)] * 500
    for stop in STOPS:
        certificate = calibrate(sample, 0, stop)
        assert certificate.threshold is None
        assert certificate.steps[0].approvals == 0


def test_start_not_certified_gives_none() -> None:
    sample = invoices(0, 1000) + invoices(2, 500, losses=100)
    assert calibrate(sample, 0, ONE_PERCENT).threshold == 0
    certificate = calibrate(sample, 2, ONE_PERCENT)
    assert certificate.threshold is None
    assert [step.threshold for step in certificate.steps] == [2]


def test_the_sequence_stops_at_the_first_rejection_and_keeps_the_last_certified() -> None:
    sample = invoices(0, 1000) + invoices(1, 500, losses=1) + invoices(2, 500, losses=100)
    certificate = calibrate(sample, 0, ONE_PERCENT)
    assert certificate.threshold == 1
    assert certificate.start == 0
    assert [(s.threshold, s.approvals, s.losses, s.certified) for s in certificate.steps] == [
        (0, 1000, 0, True),
        (1, 1500, 1, True),
        (2, 2000, 101, False),
    ]


def test_a_score_that_calibration_never_saw_is_not_approved() -> None:
    certificate = calibrate(invoices(0, 1000) + invoices(2, 100), 0, ONE_PERCENT)
    assert all(step.certified for step in certificate.steps)
    assert certificate.threshold == 2


def test_nothing_is_certified_below_the_start() -> None:
    """The start may be looser than anything in the sample. The sequence never tested 0."""
    certificate = calibrate(invoices(0, 2100), 1, ONE_PERCENT)
    assert certificate.steps[0].certified
    assert certificate.threshold is None


def test_power_table() -> None:
    alpha, delta = ONE_PERCENT.alpha, float(ONE_PERCENT.delta)
    assert p_value(7, 1500, alpha) <= delta < p_value(8, 1500, alpha)
    for true, power in [("0.002", 0.988), ("0.003", 0.914), ("0.005", 0.524)]:
        assert p_value(7, 1500, Decimal(true)) == pytest.approx(power, abs=0.001)
    assert p_value(0, 299, alpha) <= 0.05 < p_value(0, 298, alpha)


def test_start_is_the_strictest_threshold_close_to_the_best_power() -> None:
    # Too few approvals at 0, plenty from 1 on, too many losses from 2 on.
    dev = invoices(0, 30) + invoices(1, 700) + invoices(2, 270, losses=60)
    assert choose_start(dev, ONE_PERCENT, SIZE) == 1
    # With many approvals at 0 already, the looser threshold gains less than 0.01.
    dev = invoices(0, 900) + invoices(1, 100)
    assert choose_start(dev, ONE_PERCENT, SIZE) == 0


def test_start_is_zero_when_no_threshold_has_any_power() -> None:
    assert choose_start([Judged(True, 0, False)] * 10, ONE_PERCENT, SIZE) == 0


def test_dial_calibrates_the_three_stops_from_their_own_starts() -> None:
    dev, sample = draws(2, seed=SEED + 2)
    certificates = dial(dev, sample)
    assert all(isinstance(c, Certificate) for c in certificates)
    assert [(c.stop.alpha, c.stop.delta) for c in certificates] == [
        (Decimal("0.01"), Decimal("0.03")),
        (Decimal("0.02"), Decimal("0.01")),
        (Decimal("0.05"), Decimal("0.01")),
    ]
    assert [c.start for c in certificates] == [choose_start(dev, s, SIZE) for s in STOPS]
