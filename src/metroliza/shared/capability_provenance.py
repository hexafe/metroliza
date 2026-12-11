"""User wording for the capability provenance carried by Group Analysis rows.

The canonical payload already stores, per group, the specification mode, the
capability status and the confidence intervals. These helpers only translate
those stored fields into text; they never recompute a statistic.
"""

from collections.abc import Mapping
from math import isfinite

# Bump when capability or distribution-fit conventions change.
CAPABILITY_METHOD_VERSION = 1

POOLED_FIT_RISK_COLUMNS = (
    ('Fit model', 'model'),
    ('Fit quality', 'quality'),
    ('NOK', 'observed_count'),
    ('NOK %', 'observed_percent'),
    ('Est. NOK %', 'nok_percent'),
    ('Est. PPM', 'ppm_nok'),
    ('Yield %', 'yield_percent'),
)


def limit_fit_quality_for_sample(quality, sample_size):
    """Keep limited samples from implying reliable modeled risk."""
    tiers = ('unreliable', 'weak', 'medium', 'strong')
    if quality not in tiers or sample_size is None:
        return quality
    n = max(0, int(sample_size or 0))
    if 0 < n < 10:
        return 'unreliable'
    if n < 25 and quality == 'strong':
        return 'medium'
    return quality


_LIMITS_LABELS = {
    'bilateral': 'Two-sided limits',
    'upper_only': 'Upper limit only',
    'lower_only': 'Lower limit only',
}

_ONE_SIDED_MODES = ('upper_only', 'lower_only')
# The engine reports this when capability could not be built; the row reason already explains it.
_UNAVAILABLE_STRATEGY = 'capability unavailable'


def _has_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _normalized_token(value: object) -> str:
    return str(value or '').strip().lower()


def capability_limits_label(mode: object) -> str:
    """Return the user wording for a stored capability mode, or '' when unknown."""
    return _LIMITS_LABELS.get(_normalized_token(mode), '')


def capability_unavailable_reason(status: object, mode: object) -> str:
    """Explain a missing capability value from the stored status and mode only."""
    normalized_status = _normalized_token(status)
    normalized_mode = _normalized_token(mode)
    if normalized_status == 'insufficient_data':
        return 'not enough data'
    if normalized_status != 'not_applicable':
        return ''
    if normalized_mode == 'unusable':
        return 'no specification limits'
    if normalized_mode == 'bilateral' or normalized_mode in _ONE_SIDED_MODES:
        return 'zero spread'
    return ''


def format_capability_provenance(row: Mapping[str, object]) -> str:
    """Return the limits wording, or the reason a capability value is missing."""
    if _has_finite_number(row.get('capability')):
        return capability_limits_label(row.get('capability_mode'))
    reason = capability_unavailable_reason(row.get('capability_status'), row.get('capability_mode'))
    return f'Not available: {reason}' if reason else ''


def capability_interval_entries(row: Mapping[str, object]) -> list[tuple[str, object]]:
    """Return (label, interval) pairs for the stored capability intervals.

    Cp is listed only for two-sided limits; the Cpk interval is labelled with
    the stored capability type so one-sided rows never read as two-sided.
    """
    intervals = row.get('capability_ci')
    if not isinstance(intervals, Mapping):
        return []
    entries: list[tuple[str, object]] = []
    if _normalized_token(row.get('capability_mode')) == 'bilateral':
        entries.append(('Cp', intervals.get('cp')))
    capability_type = str(row.get('capability_type') or '').strip() or 'Cpk'
    entries.append((capability_type, intervals.get('cpk')))
    return entries


def format_capability_strategy(strategy: object) -> str:
    """Return the stored capability strategy as readable text, or '' when it adds nothing."""
    text = str(strategy or '').strip()
    if text.lower() == _UNAVAILABLE_STRATEGY:
        return ''
    # Engine strategies are sentences; only code-like tokens get underscores replaced.
    return text.replace('_', ' ') if ' ' not in text else text
