"""The statistics of the Phase 0 gate (spec §9). Plain numpy: no model code."""

from collections.abc import Sequence

import numpy as np

from pebblin_core.dates.editor_models import Signals


def icc_2_1(matrix: np.ndarray) -> float:
    """ICC(2,1) of Shrout and Fleiss: two-way random effects, absolute agreement, single
    measures. Rows are pairs, columns are runs (seeds). A row with a missing run (NaN) is
    left out. NaN with fewer than two rows or columns, or with no variance at all."""
    x = np.asarray(matrix, dtype=float)
    if x.ndim != 2:
        raise ValueError("expected a 2-D matrix: rows are pairs, columns are runs")
    x = x[~np.isnan(x).any(axis=1)]
    n, k = x.shape
    if n < 2 or k < 2:
        return float("nan")
    grand = x.mean()
    ss_rows = k * ((x.mean(axis=1) - grand) ** 2).sum()
    ss_cols = n * ((x.mean(axis=0) - grand) ** 2).sum()
    ss_error = ((x - grand) ** 2).sum() - ss_rows - ss_cols
    ms_rows = ss_rows / (n - 1)
    ms_cols = ss_cols / (k - 1)
    ms_error = ss_error / ((n - 1) * (k - 1))
    denominator = ms_rows + (k - 1) * ms_error + k * (ms_cols - ms_error) / n
    if np.isclose(denominator, 0.0):
        return float("nan")
    return float((ms_rows - ms_error) / denominator)


def _ranks(values: Sequence[float]) -> np.ndarray:
    """Ranks from 1, ties sharing their average rank."""
    x = np.asarray(values, dtype=float)
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(len(x))
    i = 0
    while i < len(x):
        j = i
        while j + 1 < len(x) and x[order[j + 1]] == x[order[i]]:
            j += 1
        ranks[order[i : j + 1]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def auc(labels: list[int], scores: list[float]) -> float:
    """The area under the ROC curve: the chance that a positive (1) scores above a negative
    (0), ties counting half. NaN unless both classes are present."""
    y = np.asarray(labels, dtype=int)
    positives, negatives = int((y == 1).sum()), int((y == 0).sum())
    if len(y) != len(scores):
        raise ValueError("labels and scores differ in length")
    if positives == 0 or negatives == 0:
        return float("nan")
    rank_sum = _ranks(scores)[y == 1].sum()
    return float((rank_sum - positives * (positives + 1) / 2) / (positives * negatives))


def spearman(a: Sequence[float], b: Sequence[float]) -> float:
    """Spearman's rank correlation (Pearson's on average ranks). NaN if either is constant."""
    if len(a) != len(b):
        raise ValueError("a and b differ in length")
    ra, rb = _ranks(a), _ranks(b)
    if len(ra) < 2 or ra.std() == 0 or rb.std() == 0:
        return float("nan")
    return float(np.corrcoef(ra, rb)[0, 1])


def mean_signal(s: Signals) -> float:
    """The mean of the four hidden ratings, from 1 to 5."""
    return (s.reciprocity + s.shared_ground + s.humour_fit + s.friction_handled) / 4
