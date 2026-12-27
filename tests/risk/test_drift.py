import numpy as np

from bap.contracts import CheckName, CheckResult, CheckStatus
from bap.risk.drift import alarms, reference_rates, windows

STATUSES = (CheckStatus.CONFIRMED, CheckStatus.FAILED, CheckStatus.MISSING)
RESULTS = {
    (name, status): CheckResult(name=name, status=status, reason="test")
    for name in CheckName
    for status in STATUSES
}


def invoices(count: int, failed: int = 0, missing: int = 0) -> list[tuple[CheckResult, ...]]:
    """All checks confirmed, except the price check of the first invoices."""
    built: list[tuple[CheckResult, ...]] = []
    for index in range(count):
        price = CheckStatus.CONFIRMED
        if index < failed:
            price = CheckStatus.FAILED
        elif index < failed + missing:
            price = CheckStatus.MISSING
        built.append(
            tuple(
                RESULTS[name, price if name is CheckName.PRICE else CheckStatus.CONFIRMED]
                for name in CheckName
            )
        )
    return built


def drawn(count: int, rng: np.random.Generator) -> list[tuple[CheckResult, ...]]:
    """Each check fails and is missing at its own rate, from never to one in ten."""
    columns: list[list[CheckResult]] = []
    for position, name in enumerate(CheckName):
        failed, missing = 0.01 * position, 0.01 * (len(CheckName) - 1 - position)
        picks = rng.choice(3, size=count, p=[1 - failed - missing, failed, missing])
        columns.append([RESULTS[name, STATUSES[pick]] for pick in picks.tolist()])
    return list(zip(*columns, strict=True))


def test_a_window_like_the_reference_rarely_raises_an_alarm() -> None:
    rng = np.random.default_rng(20261227)
    reference = reference_rates(drawn(3000, rng))
    stream = drawn(2000 * 100, rng)
    raised = [bool(alarms(window, reference)) for window in windows(stream)]
    assert len(raised) == 2000
    assert sum(raised) / 2000 <= 0.001 + 3 * float(np.sqrt(0.001 * 0.999 / 2000))


def test_a_failed_rate_that_goes_from_2_to_20_percent_raises_an_alarm() -> None:
    (alarm,) = alarms(invoices(100, failed=20), reference_rates(invoices(3000, failed=60)))
    assert (alarm.check, alarm.status) == (CheckName.PRICE, CheckStatus.FAILED)
    assert alarm.expected == 0.02
    assert alarm.observed == 0.20
    assert alarm.p_value < 0.001 / 20


def test_missing_is_watched_like_failed() -> None:
    (alarm,) = alarms(invoices(100, missing=20), reference_rates(invoices(3000, missing=60)))
    assert (alarm.check, alarm.status) == (CheckName.PRICE, CheckStatus.MISSING)


def test_a_rate_never_seen_in_the_reference_still_tolerates_one_case() -> None:
    reference = reference_rates(invoices(3000))
    assert alarms(invoices(100, failed=1), reference) == ()
    (alarm,) = alarms(invoices(100, failed=5), reference)
    assert alarm.expected == 0.5 / 3001


def test_a_rate_that_was_always_reached_is_smoothed_too() -> None:
    reference = reference_rates(invoices(200, failed=200))
    assert alarms(invoices(100, failed=99), reference) == ()


def test_windows_are_consecutive_and_full() -> None:
    assert list(windows(range(7), size=3)) == [range(0, 3), range(3, 6)]
    assert list(windows([1, 2], size=3)) == []
