"""Presentation of stored pairwise effect-size confidence intervals."""

from collections.abc import Mapping
from decimal import Decimal
from math import isfinite


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if isfinite(value) else None
    except OverflowError:
        return None


def format_pairwise_effect_size_interval(row: Mapping[str, object]) -> str:
    """Render stored bounds without assuming a confidence level or method."""
    interval = row.get("effect_size_ci")
    if not isinstance(interval, (list, tuple)) or len(interval) != 2:
        return "Unavailable"
    lower, upper = map(_finite_number, interval)
    if lower is None or upper is None or lower > upper:
        return "Unavailable"

    label = "CI"
    details = []
    level = _finite_number(row.get("effect_size_ci_level"))
    if level is not None and 0 < level < 1:
        percent = Decimal(str(level)).scaleb(2).normalize()
        label = f"{percent:f}% CI"
    else:
        details.append("confidence level unavailable")

    method = row.get("effect_size_ci_method")
    details.append("percentile bootstrap" if method == "percentile_bootstrap" else "method unavailable")
    return f"{label} {lower:.4g} to {upper:.4g} ({', '.join(details)})"
