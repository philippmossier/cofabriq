"""Small-sample statistics for the eval outputs.

The sets are small (5 to 22 cases per number), so a rate alone overstates
what it shows: 10/10 is compatible with a true rate of 0.72. Every rate an
eval prints comes with its Wilson 95% interval, which stays inside [0, 1]
and is honest at 0/n and n/n, where the normal approximation collapses.

A precision measured on a balanced set (as many negatives as positives) is
not the precision a user sees: in the stream, positives are rarer.
`precision_at` moves it to the base rate the store shows.
"""

import math


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """The Wilson score interval of k successes in n (95% by default)."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def rate(k: int, n: int) -> str:
    """`8/10 [0.49, 0.94]`: the count and its interval."""
    low, high = wilson(k, n)
    return f"{k}/{n} [{low:.2f}, {high:.2f}]"


def share(value: float, n: int) -> str:
    """`rate` for a share kept as a float over n cases."""
    return rate(round(value * n), n)


def precision_at(base: float, tpr: float, fpr: float, wrong: float = 0.0) -> float:
    """The precision a method would have where a share `base` of the cases
    is positive: its hit rate on positives (`tpr`), its false alarm rate on
    negatives (`fpr`), and `wrong`, the share of positives it answers with
    a wrong claim (a duplicate verdict naming the wrong issue)."""
    hits = base * tpr
    claims = base * (tpr + wrong) + (1 - base) * fpr
    return hits / claims if claims else 0.0
