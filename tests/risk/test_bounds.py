"""Clopper-Pearson bounds against values that can be checked by hand."""

import pytest

from bap.risk.bounds import lower, upper


def test_no_loss_in_200_bounds_the_rate_at_1_49_percent() -> None:
    assert upper(0, 200) == pytest.approx(0.014867, abs=1e-6)


def test_299_approvals_without_a_loss_are_needed_for_1_percent() -> None:
    assert upper(0, 299) < 0.01 < upper(0, 298)


def test_without_a_loss_the_upper_bound_has_a_closed_form() -> None:
    assert upper(0, 50, level=0.99) == pytest.approx(1 - 0.01 ** (1 / 50))


def test_lower_mirrors_upper() -> None:
    assert lower(7, 100) == pytest.approx(1 - upper(93, 100))


def test_bounds_at_the_edges() -> None:
    assert upper(0, 0) == 1.0
    assert lower(0, 0) == 0.0
    assert upper(10, 10) == 1.0
    assert lower(0, 10) == 0.0
