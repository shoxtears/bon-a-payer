"""Intervals by resampling (protocol sections 2, 5 and 7)."""

from collections.abc import Mapping, Sequence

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


def paired_resampling(
    qualities: Mapping[str, Sequence[float]],
    approved: Sequence[bool],
    loss: Sequence[bool],
    *,
    seed: int,
    resamples: int = RESAMPLES,
    level: float = 0.95,
) -> dict[str, tuple[float, float]] | None:
    """H2: by rule, the percentile interval of its wrong approvals minus ours, per approval.

    ``approved`` marks what our rule approves and a rule approves the highest of its
    ``qualities``. Each resample draws invoices with replacement; our rule keeps its choice,
    and every other rule takes as many approvals, with ties in a new random order. None when no
    resample has an approval.
    """
    rng = np.random.default_rng(seed)
    ours, wrong = np.array(approved, dtype=bool), np.array(loss, dtype=bool)
    size = len(ours)
    # 0 is the best level of a rule
    levels = {
        name: np.unique(-np.array(values, dtype=float), return_inverse=True)[1]
        for name, values in qualities.items()
    }
    found: dict[str, list[float]] = {name: [] for name in qualities}
    for _ in range(resamples):
        copies = np.bincount(rng.integers(size, size=size), minlength=size)
        n = int(copies[ours].sum())
        if n == 0:
            continue
        ours_wrong = int(copies[ours & wrong].sum())
        for name, level_of in levels.items():
            total = np.cumsum(np.bincount(level_of, weights=copies)).astype(int)
            bad = np.cumsum(np.bincount(level_of, weights=copies * wrong)).astype(int)
            # the level that holds the n-th approval is taken in part
            last = int(np.searchsorted(total, n))
            before, bad_before = (int(total[last - 1]), int(bad[last - 1])) if last else (0, 0)
            in_level, bad_in_level = int(total[last]) - before, int(bad[last]) - bad_before
            drawn = rng.hypergeometric(bad_in_level, in_level - bad_in_level, n - before)
            found[name].append((bad_before + int(drawn) - ours_wrong) / n)
    if not all(found.values()):
        return None
    tail = (1 - level) / 2 * 100
    return {
        name: (float(low), float(high))
        for name, values in found.items()
        for low, high in [np.percentile(values, [tail, 100 - tail])]
    }
