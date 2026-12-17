"""Agreement statistics: Cohen's kappa, percent agreement, confusion matrix."""

from __future__ import annotations

from collections import Counter


def cohen_kappa(a: list[str], b: list[str]) -> dict:
    """Cohen's kappa for two raters' nominal codes of the same units.

    Returns n, observed agreement (po), chance agreement (pe), kappa (None when it
    is undefined: no units, or both raters used one and the same code throughout).
    """
    if len(a) != len(b):
        raise ValueError("Both raters must code the same units")
    n = len(a)
    if n == 0:
        return {"n": 0, "po": None, "pe": None, "kappa": None}
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    kappa = None if pe >= 1.0 else (po - pe) / (1 - pe)
    return {"n": n, "po": round(po, 4), "pe": round(pe, 4), "kappa": None if kappa is None else round(kappa, 4)}


def confusion(a: list[str], b: list[str]) -> dict:
    labels = sorted(set(a) | set(b))
    m = {x: {y: 0 for y in labels} for x in labels}
    for x, y in zip(a, b):
        m[x][y] += 1
    return {"labels": labels, "matrix": m}


def interpret(kappa: float | None) -> str:
    """Landis & Koch (1977) labels."""
    if kappa is None:
        return "not defined"
    if kappa < 0:
        return "poor"
    for limit, label in ((0.20, "slight"), (0.40, "fair"), (0.60, "moderate"), (0.80, "substantial")):
        if kappa <= limit:
            return label
    return "almost perfect"
