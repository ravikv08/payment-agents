"""Compare query results with reference rows: order and extra columns do not matter, values do."""
from __future__ import annotations

import math
from decimal import Decimal


def norm(v):
    if isinstance(v, bool) or v is None:
        return v
    return float(v) if isinstance(v, (int, float, Decimal)) else str(v)


def from_text(v):
    """Databricks returns every value as text; read numbers back as numbers."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def same(a, b, rel: float = 1e-6) -> bool:
    """Numbers must agree to two decimals. The overall and card approval rates differ by only 0.08 points, so no looser."""
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=rel, abs_tol=6e-3)
    return a == b


def matches(ref: list, got: list, rel: float = 1e-6) -> bool:
    """Every reference row is present (extra columns allowed); extra rows are allowed only when their numbers are all zero."""
    left = [[norm(v) for v in r] for r in got]
    for r in ref:
        want = [norm(v) for v in r]
        hit = next((g for g in left if all(any(same(w, x, rel) for x in g) for w in want)), None)
        if hit is None:
            return False
        left.remove(hit)
    return all(not any(isinstance(x, float) and x for x in g) for g in left)
