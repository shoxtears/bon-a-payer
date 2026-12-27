"""Notices that the checks answer differently than they did on the calibration sample.

The guarantee covers invoices like those of calibration. An alarm says that the recent ones may
not be. No alarm does not show that they are.
"""

from collections import Counter
from collections.abc import Iterator, Sequence

from bap.contracts import CheckName, CheckResult, CheckStatus, Model
from bap.risk.bounds import binom_test

WATCHED = (CheckStatus.FAILED, CheckStatus.MISSING)
# A false alarm rate of 0.1% per window, split over the 20 tests made on each.
LEVEL = 0.001 / (len(CheckName) * len(WATCHED))


class Alarm(Model):
    check: CheckName
    status: CheckStatus
    expected: float
    """Rate on the reference invoices."""
    observed: float
    """Rate in the window."""
    p_value: float


def _count(invoices: Sequence[Sequence[CheckResult]]) -> Counter[tuple[CheckName, CheckStatus]]:
    return Counter((check.name, check.status) for checks in invoices for check in checks)


def alarms(
    window: Sequence[Sequence[CheckResult]], reference: Sequence[Sequence[CheckResult]]
) -> tuple[Alarm, ...]:
    """Compare how often each check is failed or missing with its rate on the reference.

    Each item is the check results of one invoice. The reference rate is taken as exact. A rate
    of 0 or 1 is replaced by (k + 1/2) / (n + 1), so that one odd case raises no alarm.
    """
    seen, usual = _count(window), _count(reference)
    raised: list[Alarm] = []
    for name in CheckName:
        for status in WATCHED:
            k, n = usual[name, status], len(reference)
            rate = (k + 0.5) / (n + 1) if k in (0, n) else k / n
            p = binom_test(seen[name, status], len(window), rate)
            if p <= LEVEL:
                observed = seen[name, status] / len(window)
                raised.append(
                    Alarm(check=name, status=status, expected=rate, observed=observed, p_value=p)
                )
    return tuple(raised)


def windows[T](items: Sequence[T], size: int = 100) -> Iterator[Sequence[T]]:
    """Consecutive windows of ``size`` items. A rest that does not fill one is left out."""
    for start in range(0, len(items) - size + 1, size):
        yield items[start : start + size]
