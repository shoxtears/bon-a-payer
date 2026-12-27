"""Exact McNemar tests on two rules that decided the same invoices.

Each entry of the two sequences is what happened to one invoice under one rule.
"""

from collections.abc import Sequence

from bap.risk.bounds import binom_cdf


def discordant(first: Sequence[bool], second: Sequence[bool]) -> tuple[int, int]:
    """The invoices true only for the first rule and those true only for the second."""
    pairs = list(zip(first, second, strict=True))
    return sum(a and not b for a, b in pairs), sum(b and not a for a, b in pairs)


def mcnemar(ours: Sequence[bool], theirs: Sequence[bool]) -> float:
    """One-sided p-value against "our rule loses no less often". The entries are losses."""
    only_ours, only_theirs = discordant(ours, theirs)
    if only_theirs == 0:
        return 1.0
    return 1.0 - binom_cdf(only_theirs - 1, only_theirs + only_ours, 0.5)


def mcnemar_two_sided(first: Sequence[bool], second: Sequence[bool]) -> float:
    """p-value against "the two rules succeed equally often"."""
    only_first, only_second = discordant(first, second)
    total = only_first + only_second
    if total == 0:
        return 1.0
    return min(1.0, 2 * binom_cdf(min(only_first, only_second), total, 0.5))
