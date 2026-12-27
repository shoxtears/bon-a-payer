"""Notices that the checks answer differently than they did on the calibration sample.

The guarantee covers invoices like those of calibration. An alarm says that the recent ones may
not be. No alarm does not show that they are.
"""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence

from bap.contracts import CheckName, CheckResult, CheckStatus, Model
from bap.risk.bounds import binom_test

WATCHED = (CheckStatus.FAILED, CheckStatus.MISSING)
# A false alarm rate of 0.1% per window, split over the 20 tests made on each.
LEVEL = 0.001 / (len(CheckName) * len(WATCHED))

type Rates = Mapping[tuple[CheckName, CheckStatus], float]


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


def reference_rates(invoices: Sequence[Sequence[CheckResult]]) -> Rates:
    """How often each check is failed or missing on the calibration sample.

    A rate of 0 or 1 is replaced by (k + 1/2) / (n + 1), so that one odd case raises no alarm.
    """
    seen, n = _count(invoices), len(invoices)
    counts = {(name, status): seen[name, status] for name in CheckName for status in WATCHED}
    return {key: (k + 0.5) / (n + 1) if k in (0, n) else k / n for key, k in counts.items()}


def alarms(window: Sequence[Sequence[CheckResult]], reference: Rates) -> tuple[Alarm, ...]:
    """Compare a window with the reference rates. Each item is the check results of one invoice.

    The rates are taken as exact, so the false alarm rate of 0.1% is nominal.
    """
    seen = _count(window)
    raised: list[Alarm] = []
    for (name, status), rate in reference.items():
        k = seen[name, status]
        p = binom_test(k, len(window), rate)
        if p <= LEVEL:
            raised.append(
                Alarm(
                    check=name,
                    status=status,
                    expected=rate,
                    observed=k / len(window),
                    p_value=p,
                )
            )
    return tuple(raised)


def windows[T](items: Sequence[T], size: int = 100) -> Iterator[Sequence[T]]:
    """Consecutive windows of ``size`` items. A rest that does not fill one is left out."""
    for start in range(0, len(items) - size + 1, size):
        yield items[start : start + size]
