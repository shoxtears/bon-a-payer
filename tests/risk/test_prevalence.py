import pytest

from bap.risk.bounds import lower, upper
from bap.risk.prevalence import risk_at_prevalence


def test_formula() -> None:
    result = risk_at_prevalence({"price": (5, 100)}, (60, 100), {"price": 1.0}, 0.20)
    assert result is not None
    assert result.point == pytest.approx(0.0204, abs=0.00005)


def test_miss_rates_are_weighted_by_the_mix_and_bounded_per_kind() -> None:
    misses = {"price": (2, 100), "iban": (10, 100)}
    result = risk_at_prevalence(misses, (60, 100), {"price": 0.75, "iban": 0.25}, 0.20)
    assert result is not None
    m = 0.75 * 0.02 + 0.25 * 0.10
    assert result.point == pytest.approx(0.2 * m / (0.2 * m + 0.8 * 0.6))
    level = 1 - 0.025 / 2
    m_high = 0.75 * upper(2, 100, level) + 0.25 * upper(10, 100, level)
    c_low = lower(60, 100, 0.975)
    assert result.upper == pytest.approx(0.2 * m_high / (0.2 * m_high + 0.8 * c_low))
    assert result.upper > result.point


def test_none_when_nothing_would_be_approved() -> None:
    assert risk_at_prevalence({"price": (0, 100)}, (0, 100), {"price": 1.0}, 0.20) is None


def test_the_mix_names_the_same_kinds_as_the_misses() -> None:
    with pytest.raises(ValueError, match="same kinds"):
        risk_at_prevalence({"price": (0, 10), "iban": (0, 10)}, (5, 10), {"price": 1.0}, 0.2)
