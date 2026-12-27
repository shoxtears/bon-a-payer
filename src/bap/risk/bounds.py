"""Exact binomial distribution and the Clopper-Pearson bounds built on it.

SciPy ships no type information, so it is reached only through the typed functions here.
"""

from functools import lru_cache
from importlib import import_module

_stats = import_module("scipy.stats")


def binom_cdf(k: int, n: int, p: float) -> float:
    """P[Bin(n, p) <= k]."""
    return float(_stats.binom.cdf(k, n, p))


def binom_quantile(q: float, n: int, p: float) -> int:
    """The smallest k with P[Bin(n, p) <= k] >= q."""
    return int(_stats.binom.ppf(q, n, p))


# Cached because the drift alarm asks the same few questions for window after window.
@lru_cache(maxsize=4096)
def binom_test(k: int, n: int, p: float) -> float:
    """p-value of the two-sided exact test of k successes in n trials against the rate p."""
    return float(_stats.binomtest(k, n, p, alternative="two-sided").pvalue)


def upper(k: int, n: int, level: float = 0.95) -> float:
    """One-sided upper bound at ``level`` for a rate seen k times in n. 1.0 when n is 0.

    A two-sided interval at 95% is ``lower`` and ``upper``, each at level 0.975.
    """
    if k == n:
        return 1.0
    return float(_stats.beta.ppf(level, k + 1, n - k))


def lower(k: int, n: int, level: float = 0.95) -> float:
    """One-sided lower bound at ``level`` for a rate seen k times in n. 0.0 when n is 0."""
    if k == 0:
        return 0.0
    return float(_stats.beta.ppf(1 - level, k, n - k + 1))
