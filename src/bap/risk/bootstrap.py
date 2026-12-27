"""Intervals for sets whose invoices are not independent (protocol section 2)."""

from collections.abc import Sequence

import numpy as np

RESAMPLES = 10_000


def cluster_bootstrap(
    clusters: Sequence[str],
    numerators: Sequence[float],
    denominators: Sequence[float],
    *,
    seed: int,
    resamples: int = RESAMPLES,
    level: float = 0.95,
) -> tuple[float, float] | None:
    """Percentile interval of ``sum(numerators) / sum(denominators)`` over resampled clusters.

    Entry i of each sequence belongs to invoice i; whole clusters are drawn with replacement,
    so every invoice of a drawn cluster counts with the same weight. None when no resample has
    a denominator.
    """
    names, of_cluster = np.unique(np.array(clusters), return_inverse=True)
    top = np.bincount(of_cluster, weights=np.array(numerators, dtype=float))
    bottom = np.bincount(of_cluster, weights=np.array(denominators, dtype=float))
    rng = np.random.default_rng(seed)
    drawn = rng.integers(len(names), size=(resamples, len(names)))
    above, below = top[drawn].sum(axis=1), bottom[drawn].sum(axis=1)
    ratios = above[below > 0] / below[below > 0]
    if len(ratios) == 0:
        return None
    tail = (1 - level) / 2 * 100
    low, high = np.percentile(ratios, [tail, 100 - tail])
    return float(low), float(high)
