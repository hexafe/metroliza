"""Helpers for workbook-level Group Analysis payload construction.

Metric payload rows emitted by :func:`build_group_analysis_payload` include an
optional ``pooled_descriptive_stats`` object with the count, mean, sample
standard deviation, minimum, and maximum of the finite measurements across
the populated groups. The combined sample has no group identity. Sample standard
deviation uses N - 1 and needs at least two measurements.

Metric rows also include an optional ``chart_payload`` object intended for
worksheet writers that render embedded chart images.

``chart_payload`` keys:
* ``groups``: ordered list of ``{'group': str, 'values': list[float]}``
  containing finite numeric MEAS values per group.
* ``all_values``: flattened finite numeric values across all groups.
* ``spec_limits``: normalized ``{'lsl': float|None, 'nominal': float|None,
  'usl': float|None}`` limits for chart overlays.

These fields are additive and optional so existing consumers can ignore them.
"""

from __future__ import annotations

import math

import numpy as np

from metroliza.shared.extension_interfaces import AnalysisRequest, analyze

from metroliza.analytics.grouping_labels import GroupDescriptor, normalize_default_group_label, normalize_group_labels
from metroliza.analytics.group_analysis_result import (
    analysis_issues as analysis_issues,
    group_result,
    project_group_metric,
    resolve_distribution_fit_policy,
)
from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric, resolve_group_options
from metroliza.analytics.row_table import RowTable, coerce_to_row_table
from metroliza.reports.characteristic_alias_service import resolve_characteristic_aliases_bulk

_SKIP_REASON_MESSAGES = {
    'forced_single_reference_scope_mismatch': (
        'Single-reference group analysis skipped: grouped rows span multiple references.'
    ),
    'forced_multi_reference_scope_mismatch': (
        'Multi-reference group analysis skipped: grouped rows span only one reference.'
    ),
    'insufficient_groups': 'Group Analysis skipped: at least 2 groups are required.',
    'missing_reference_metadata': (
        'Group Analysis skipped: reports need reference metadata for grouped comparisons.'
    ),
    'missing_numeric_meas': 'Group Analysis skipped: no numeric MEAS values are available.',
    'no_eligible_metrics': 'Group Analysis skipped: no eligible metrics are available.',
}

_SPEC_STATUSES = ('EXACT_MATCH', 'LIMIT_MISMATCH', 'NOM_MISMATCH', 'INVALID_SPEC')
_SPEC_STATUS_LABELS = {
    'EXACT_MATCH': 'Exact match',
    'LIMIT_MISMATCH': 'Limits differ',
    'NOM_MISMATCH': 'Nominal differs',
    'INVALID_SPEC': 'Spec missing / Invalid spec.',
}

_PLOT_SKIP_REASON_MESSAGES = {
    'standard_only': 'Standard-level plotting is disabled for Light mode.',
    'metric_excluded': 'Metric is excluded from analysis by comparability policy.',
    'insufficient_groups': 'At least 2 groups with numeric data are required.',
    'low_group_samples': 'At least 3 numeric samples per group are required for violin plots.',
    'low_total_samples': 'At least 6 total numeric samples are required for histogram plots.',
    'eligible': 'Eligible',
}

LARGE_EXPORT_DISTRIBUTION_FIT_POLICY = {
    'mode': 'skip_large_exports',
    'max_fit_samples_per_metric': 10000,
}

_FLAG_LOW_N = 'LOW N'
_FLAG_IMBALANCED_N = 'IMBALANCED N'
_FLAG_SEVERELY_IMBALANCED_N = 'SEVERELY IMBALANCED N'
_FLAG_SPEC_QUESTION = 'SPEC?'


class GroupAnalysisCancelled(RuntimeError):
    """Raised when cooperative Group Analysis cancellation is requested."""


class _ColumnList(list):
    """List with the pandas-compatible ``tolist`` spelling used by transition tests."""

    def tolist(self):
        return list(self)


def _is_missing_value(value):
    if value is None:
        return True
    try:
        missing = value != value
    except (TypeError, ValueError):
        missing = False
    if isinstance(missing, (bool, np.bool_)):
        return bool(missing)

    module_name = type(value).__module__
    type_name = type(value).__name__
    return module_name.startswith(('pandas', 'numpy')) and type_name in {'NAType', 'NaTType'}


def _hashable_marker(value):
    if _is_missing_value(value):
        return ('__missing__',)
    try:
        hash(value)
    except TypeError:
        return repr(value)
    return value


def _sort_marker(value):
    return _is_missing_value(value), str(value)


def _as_row_table(table) -> RowTable:
    if isinstance(table, RowTable):
        return table.copy()
    try:
        return coerce_to_row_table(table)
    except (TypeError, ValueError):
        return RowTable(rows=(), columns=())


def _table_empty(table) -> bool:
    return table is None or len(_as_row_table(table)) == 0


def _column_values(table, column_name, *, default=None):
    row_table = _as_row_table(table)
    if column_name not in row_table.columns:
        return [default for _ in range(len(row_table))]
    return row_table[column_name].tolist()


def _iter_row_mappings(table):
    return _as_row_table(table).iter_rows(as_dict=True)


def _filter_table(table, predicate) -> RowTable:
    row_table = _as_row_table(table)
    kept_rows = []
    for row_index, row in enumerate(row_table.iter_rows(as_dict=True)):
        if predicate(row):
            kept_rows.append(row_table.rows[row_index])
    return RowTable(rows=tuple(kept_rows), columns=tuple(row_table.columns))


def _filter_known_reference_rows(table) -> RowTable:
    """Keep reference-specific comparisons clear of unknown report identity."""
    row_table = _as_row_table(table)
    return _filter_table(row_table, lambda row: bool(_normalize_text(row.get('REFERENCE'))))


def _group_table(table, columns, *, sort=True):
    row_table = _as_row_table(table)
    grouping_columns = (columns,) if isinstance(columns, str) else tuple(columns)
    grouped_rows = {}
    keys_by_marker = {}
    for row in row_table.rows:
        row_map = dict(zip(row_table.columns, row))
        key = tuple(row_map.get(column) for column in grouping_columns)
        marker = tuple(_hashable_marker(value) for value in key)
        keys_by_marker.setdefault(marker, key)
        grouped_rows.setdefault(marker, []).append(row)

    markers = list(grouped_rows)
    if sort:
        markers.sort(key=lambda marker: tuple(_sort_marker(value) for value in keys_by_marker[marker]))

    for marker in markers:
        key = keys_by_marker[marker]
        yield key[0] if len(key) == 1 else key, RowTable(
            rows=tuple(grouped_rows[marker]),
            columns=tuple(row_table.columns),
        )


def _unique_values(values, *, dropna=True):
    seen = set()
    output = []
    for value in values:
        if dropna and _is_missing_value(value):
            continue
        marker = _hashable_marker(value)
        if marker in seen:
            continue
        seen.add(marker)
        output.append(value)
    return output


def _nunique(values, *, dropna=True):
    return len(_unique_values(values, dropna=dropna))


def _normalize_text(value, *, missing=''):
    if _is_missing_value(value):
        return missing
    return str(value).strip()


def _coerce_numeric_scalar(value):
    """Convert a scalar-like value to float, returning None when coercion fails."""
    if _is_missing_value(value):
        return None
    if isinstance(value, str) and value.strip() == '':
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isnan(parsed):
        return None
    return parsed


def _coerce_numeric_values(values, *, precision=None):
    output = []
    for value in values:
        parsed = _coerce_numeric_scalar(value)
        if parsed is not None and precision is not None:
            parsed = round(parsed, precision)
        output.append(parsed)
    return output


def _first_value(values):
    return values[0] if values else None


def _emit_progress(progress_callback, message):
    if callable(progress_callback):
        progress_callback(message)


def _cancel_requested(*callbacks):
    for callback in callbacks:
        if callable(callback) and callback():
            return True
    return False


def _check_cancelled(*, should_cancel=None, cancel_check=None):
    if _cancel_requested(should_cancel, cancel_check):
        raise GroupAnalysisCancelled('Group Analysis was canceled.')


def _join_flags(flags):
    ordered_unique = []
    for flag in (_FLAG_LOW_N, _FLAG_SEVERELY_IMBALANCED_N, _FLAG_IMBALANCED_N, _FLAG_SPEC_QUESTION):
        if flag in flags and flag not in ordered_unique:
            ordered_unique.append(flag)
    return '; '.join(ordered_unique) if ordered_unique else 'none'


def _build_metric_level_flags(group_counts, *, spec_status):
    flags = []
    positive_counts = [int(count) for count in group_counts if int(count) > 0]
    if len(positive_counts) >= 2:
        ratio = max(positive_counts) / min(positive_counts)
        if ratio >= 3.0:
            flags.append(_FLAG_SEVERELY_IMBALANCED_N)
        elif ratio >= 2.0:
            flags.append(_FLAG_IMBALANCED_N)

    if str(spec_status or '').strip().upper() != 'EXACT_MATCH':
        flags.append(_FLAG_SPEC_QUESTION)
    return flags


def get_spec_status_label(spec_status):
    """Return user-facing spec status label for worksheets."""
    status = str(spec_status or '').strip().upper()
    return _SPEC_STATUS_LABELS.get(status, _SPEC_STATUS_LABELS['INVALID_SPEC'])


def _normalize_spec_status_key(value):
    status = str(value or '').strip().upper()
    return status if status in _SPEC_STATUS_LABELS else 'INVALID_SPEC'


def _status_to_skip_reason(status):
    mapping = {
        'EXACT_MATCH': '',
        'LIMIT_MISMATCH': 'limit_mismatch',
        'NOM_MISMATCH': 'nom_mismatch',
        'INVALID_SPEC': 'invalid_spec',
    }
    return mapping.get(_normalize_spec_status_key(status), 'invalid_spec')


def build_diagnostics_comment(*, include_metric, allow_pairwise, allow_capability, spec_status, pairwise_rows_count=0, skipped_reason=None):
    """Return explanatory diagnostics comment for analyzed or skipped metrics."""
    if skipped_reason:
        reason = str(skipped_reason).strip().lower()
        if reason == 'insufficient_groups':
            return 'Skipped: fewer than 2 groups have numeric data.'
        return f'Skipped: {reason.replace("_", " ")}.'

    status = _normalize_spec_status_key(spec_status)
    if not include_metric:
        return f'Skipped by policy for status: {get_spec_status_label(status)}.'
    if status == 'LIMIT_MISMATCH':
        return 'Analyzed with caution: limits differ across groups; pairwise comparison is allowed, capability metrics are disabled.'
    if status == 'NOM_MISMATCH':
        return 'Descriptive-only: nominal differs across groups; direct pairwise interpretation is disabled.'
    if status == 'INVALID_SPEC':
        return 'Descriptive-only: spec missing/invalid; capability metrics are disabled.'
    if pairwise_rows_count == 0:
        return 'Analyzed: exact match; pairwise enabled but no valid group pairs produced results.'
    if not allow_capability:
        return 'Analyzed with caution: exact match; capability metrics are disabled.'
    return 'Analyzed: exact match; pairwise and capability checks enabled.'


def _plot_skip_reason_message(reason):
    normalized = str(reason or '').strip().lower()
    return _PLOT_SKIP_REASON_MESSAGES.get(normalized, normalized.replace('_', ' '))


def _build_metric_plot_eligibility(*, grouped_values, analysis_level, include_metric):
    """Return conservative plot-eligibility metadata for worksheet layout and diagnostics."""
    normalized_level = str(analysis_level or 'light').strip().lower()
    if normalized_level != 'standard':
        return {
            'violin': {'eligible': False, 'skip_reason': 'standard_only'},
            'histogram': {'eligible': False, 'skip_reason': 'standard_only'},
        }

    if not include_metric:
        return {
            'violin': {'eligible': False, 'skip_reason': 'metric_excluded'},
            'histogram': {'eligible': False, 'skip_reason': 'metric_excluded'},
        }

    finite_counts = [int(np.isfinite(np.asarray(values, dtype=float)).sum()) for values in grouped_values.values()]
    populated_counts = [count for count in finite_counts if count > 0]
    if len(populated_counts) < 2:
        return {
            'violin': {'eligible': False, 'skip_reason': 'insufficient_groups'},
            'histogram': {'eligible': False, 'skip_reason': 'insufficient_groups'},
        }

    violin_skip_reason = '' if all(count >= 3 for count in populated_counts) else 'low_group_samples'
    histogram_skip_reason = '' if sum(populated_counts) >= 6 else 'low_total_samples'

    return {
        'violin': {'eligible': violin_skip_reason == '', 'skip_reason': violin_skip_reason},
        'histogram': {'eligible': histogram_skip_reason == '', 'skip_reason': histogram_skip_reason},
    }


def _round_display_value(value, *, precision=3):
    """Round numeric values for display payloads while preserving nulls."""
    parsed = _coerce_numeric_scalar(value)
    if parsed is None:
        return None
    return round(parsed, precision)


def _round_display_value_adj_p(value):
    """Round adjusted p-values for display payloads."""
    return _round_display_value(value, precision=4)


def _build_metric_chart_payload(*, grouped_values, spec_payload, spec_status):
    """Build chart data and show reference lines only for a shared valid spec."""
    shared_spec = spec_payload if spec_status == 'EXACT_MATCH' else {}
    groups = []
    all_values = []
    for group_name in sorted(grouped_values):
        arr = np.asarray(grouped_values[group_name], dtype=float)
        arr = arr[np.isfinite(arr)]
        group_values = arr.astype(float).tolist()
        groups.append({'group': group_name, 'values': group_values})
        all_values.extend(group_values)

    return {
        'groups': groups,
        'all_values': [float(value) for value in all_values],
        'spec_limits': {
            'lsl': shared_spec.get('lsl'),
            'nominal': shared_spec.get('nominal'),
            'usl': shared_spec.get('usl'),
        },
    }


def resolve_group_analysis_scope(requested_scope, reference_count):
    """Resolve effective Group Analysis scope from user selection and reference count."""
    normalized_scope = str(requested_scope or 'auto').strip().lower()
    if normalized_scope == 'auto':
        return 'single_reference' if int(reference_count or 0) <= 1 else 'multi_reference'
    return normalized_scope


def build_group_analysis_skip_reason(code, **context):
    """Return canonical skip-reason payload for message + diagnostics surfaces."""
    return {
        'code': code,
        'message': _SKIP_REASON_MESSAGES.get(code, 'Group Analysis skipped.'),
        'diagnostics': context,
    }


def normalize_metric_identity(metric_name, reference=None, *, scope='single_reference'):
    """Return a deterministic metric identity for diagnostics and analysis payloads."""
    normalized_metric = str(metric_name or '').strip()
    normalized_reference = str(reference or '').strip()
    normalized_scope = str(scope or 'single_reference').strip().lower()

    if normalized_scope == 'multi_reference':
        return f'{normalized_reference} :: {normalized_metric}' if normalized_reference else normalized_metric
    return normalized_metric


def _build_canonical_metric_series(frame):
    """Build canonical metric identities preferring HEADER-AX over HEADER-only labels."""
    table = _as_row_table(frame)
    canonical = []
    for row in table.iter_rows(as_dict=True):
        header_ax = _normalize_text(row.get('HEADER - AX'))
        header = _normalize_text(row.get('HEADER'))
        axis = _normalize_text(row.get('AX'))
        composed = f'{header} - {axis}' if header and axis else header
        canonical.append(header_ax or composed)
    return _ColumnList(canonical)


def _resolve_canonical_metric_aliases(frame, canonical_metric_series, *, alias_db_path=None, alias_connection=None):
    """Resolve canonical metric identities with reference-aware alias mappings."""
    table = _as_row_table(frame)
    resolved_metric_values = _ColumnList(_normalize_text(value) for value in canonical_metric_series)
    if alias_db_path is None:
        return resolved_metric_values

    if not any(resolved_metric_values):
        return resolved_metric_values

    reference_values = [
        _normalize_text(value) or None
        for value in _column_values(table, 'REFERENCE', default=None)
    ]
    lookup_keys = list(zip(resolved_metric_values, reference_values))
    unique_lookup_keys = list(dict.fromkeys(key for key in lookup_keys if key[0]))
    resolved_lookup = resolve_characteristic_aliases_bulk(unique_lookup_keys, alias_db_path, connection=alias_connection)

    return _ColumnList(
        resolved_lookup.get(key) or metric_name
        for metric_name, key in zip(resolved_metric_values, lookup_keys)
    )


def normalize_spec_limits(lsl, nominal, usl, *, precision=3):
    """Normalize spec values to rounded numeric payload fields with explicit nulls."""

    def _to_rounded(value):
        parsed = _coerce_numeric_scalar(value)
        if parsed is None:
            return None
        return round(parsed, precision)

    return {
        'lsl': _to_rounded(lsl),
        'nominal': _to_rounded(nominal),
        'usl': _to_rounded(usl),
    }


def classify_spec_status(spec_payload):
    """Classify normalized spec payload for diagnostics and skip narratives."""
    lsl = spec_payload.get('lsl')
    nominal = spec_payload.get('nominal')
    usl = spec_payload.get('usl')

    if lsl is None or nominal is None or usl is None:
        return 'INVALID_SPEC'
    if lsl > usl:
        return 'INVALID_SPEC'
    if not (lsl <= nominal <= usl):
        return 'INVALID_SPEC'
    return 'EXACT_MATCH'


def classify_metric_spec_status(metric_rows_df, spec_columns):
    """Classify a metric's cross-row spec comparability status."""
    metric_rows = _as_row_table(metric_rows_df)
    if metric_rows.empty:
        return 'INVALID_SPEC', {'lsl': None, 'nominal': None, 'usl': None}

    def _coerced_spec_values(column_name):
        if not column_name:
            return [None for _ in range(len(metric_rows))]
        return _coerce_numeric_values(_column_values(metric_rows, column_name), precision=3)

    lsl_values = _coerced_spec_values(spec_columns.get('lsl'))
    nominal_values = _coerced_spec_values(spec_columns.get('nominal'))
    usl_values = _coerced_spec_values(spec_columns.get('usl'))

    canonical_spec = {
        'lsl': _first_value(lsl_values),
        'nominal': _first_value(nominal_values),
        'usl': _first_value(usl_values),
    }

    invalid_spec = any(
        lsl is None
        or nominal is None
        or usl is None
        or lsl > usl
        or nominal < lsl
        or nominal > usl
        for lsl, nominal, usl in zip(lsl_values, nominal_values, usl_values)
    )
    if invalid_spec:
        return 'INVALID_SPEC', canonical_spec

    if _nunique(nominal_values, dropna=False) > 1:
        return 'NOM_MISMATCH', canonical_spec
    if _nunique(list(zip(lsl_values, usl_values)), dropna=False) > 1:
        return 'LIMIT_MISMATCH', canonical_spec
    return 'EXACT_MATCH', canonical_spec


def _build_metric_spec_records(metric_rows_df, spec_columns):
    """Build explicit per-row spec records for package-backed analysis."""
    spec_records = []
    for row in _iter_row_mappings(metric_rows_df):
        spec_records.append(
            normalize_spec_limits(
                row.get(spec_columns['lsl']) if spec_columns.get('lsl') else None,
                row.get(spec_columns['nominal']) if spec_columns.get('nominal') else None,
                row.get(spec_columns['usl']) if spec_columns.get('usl') else None,
            )
        )
    return spec_records


def _resolve_analysis_policy(spec_status, analysis_level):
    """Resolve level-aware comparability behavior for a metric."""
    status = _normalize_spec_status_key(spec_status)
    shared_policy = {
        'EXACT_MATCH': {
            'include_metric': True,
            'allow_pairwise': True,
            'allow_capability': True,
        },
        'LIMIT_MISMATCH': {
            'include_metric': True,
            'allow_pairwise': True,
            'allow_capability': False,
        },
        'NOM_MISMATCH': {
            'include_metric': True,
            'allow_pairwise': False,
            'allow_capability': False,
        },
        'INVALID_SPEC': {
            'include_metric': True,
            'allow_pairwise': False,
            'allow_capability': False,
        },
    }
    return dict(shared_policy.get(status, shared_policy['INVALID_SPEC']))


def compute_group_descriptive_stats(grouped_values):
    """Build compact descriptive-stat rows from grouped numeric vectors."""
    rows = []
    for group_name in sorted(grouped_values):
        arr = np.asarray(grouped_values[group_name], dtype=float)
        arr = arr[np.isfinite(arr)]
        if arr.size == 0:
            continue
        rows.append(
            {
                'group': group_name,
                'n': int(arr.size),
                'mean': float(np.mean(arr)),
                'std': float(np.std(arr, ddof=1)) if arr.size > 1 else None,
                'min': float(np.min(arr)),
                'max': float(np.max(arr)),
            }
        )
    return rows


def _build_group_flags(row, metric_flags):
    """Return spec-aligned quality flags for a group descriptive row."""
    flags = []
    if int(row.get('n') or 0) < 5:
        flags.append(_FLAG_LOW_N)
    flags.extend(metric_flags)
    return _join_flags(flags)


def build_group_descriptive_rows(grouped_values, *, spec_payload, allow_capability, spec_status='EXACT_MATCH'):
    """Build final per-group rows with expanded statistics and capability columns."""
    base_rows = compute_group_descriptive_stats(grouped_values)
    output = []
    metric_flags = _build_metric_level_flags([row.get('n', 0) for row in base_rows], spec_status=spec_status)
    for row in base_rows:
        values = np.asarray(grouped_values.get(row['group'], []), dtype=float)
        values = values[np.isfinite(values)]
        q1, median, q3 = np.percentile(values, [25, 50, 75]) if values.size else (None, None, None)
        iqr = (float(q3) - float(q1)) if q1 is not None and q3 is not None else None
        capability = (
            compute_capability_payload(values, spec_payload)
            if allow_capability
            else {'cp': None, 'capability': None, 'capability_type': None}
        )

        raw_output_row = {
            'group': row.get('group'),
            'n': row.get('n'),
            'mean': row.get('mean'),
            'std': row.get('std'),
            'median': float(median) if median is not None else None,
            'iqr': iqr,
            'min': row.get('min'),
            'max': row.get('max'),
            'cp': capability.get('cp'),
            'capability': capability.get('capability'),
            'capability_type': capability.get('capability_type'),
            'capability_ci': capability.get('capability_ci'),
            'capability_status': capability.get('status'),
            'capability_mode': capability.get('capability_mode'),
        }
        raw_output_row['flags'] = _build_group_flags(raw_output_row, metric_flags)

        output_row = {
            'group': raw_output_row.get('group'),
            'n': raw_output_row.get('n'),
            'mean': _round_display_value(raw_output_row.get('mean')),
            'std': _round_display_value(raw_output_row.get('std')),
            'median': _round_display_value(raw_output_row.get('median')),
            'iqr': _round_display_value(raw_output_row.get('iqr')),
            'min': _round_display_value(raw_output_row.get('min')),
            'max': _round_display_value(raw_output_row.get('max')),
            'cp': _round_display_value(raw_output_row.get('cp')),
            'capability': _round_display_value(raw_output_row.get('capability')),
            'capability_type': raw_output_row.get('capability_type'),
            'capability_ci': raw_output_row.get('capability_ci'),
            'capability_status': raw_output_row.get('capability_status'),
            'capability_mode': raw_output_row.get('capability_mode'),
            'flags': raw_output_row.get('flags'),
        }
        output.append(output_row)
    return output




def _safe_numeric(value):
    return _coerce_numeric_scalar(value)


def _pairwise_practical_magnitude(effect_value):
    numeric_effect = _safe_numeric(effect_value)
    if numeric_effect is None:
        return 'unknown'

    absolute_effect = abs(numeric_effect)
    if absolute_effect < 0.2:
        return 'tiny'
    if absolute_effect < 0.5:
        return 'small'
    if absolute_effect < 0.8:
        return 'moderate'
    return 'large'


def _pairwise_takeaway(*, adjusted_p_value, effect_size, flags='none'):
    adjusted_p = _safe_numeric(adjusted_p_value)
    magnitude = _pairwise_practical_magnitude(effect_size)
    has_small_sample = _FLAG_LOW_N in str(flags or '')

    if adjusted_p is None:
        base = 'Statistical signal is incomplete, so treat this pair as unresolved.'
    elif adjusted_p <= 0.01:
        base = 'These groups differ clearly after correction.'
    elif adjusted_p <= 0.05:
        base = 'These groups show a reliable difference after correction.'
    else:
        base = 'There is not enough corrected evidence to call this a clear difference.'

    magnitude_text = {
        'tiny': 'The practical gap looks tiny.',
        'small': 'The practical gap looks small.',
        'moderate': 'The practical gap looks moderate.',
        'large': 'The practical gap looks large enough to matter.',
        'unknown': 'The practical gap was not reported clearly.',
    }[magnitude]

    if adjusted_p is not None and adjusted_p > 0.05 and magnitude in {'moderate', 'large'}:
        magnitude_text = 'The observed gap may matter, but the corrected evidence is still weak.'
    elif adjusted_p is not None and adjusted_p <= 0.05 and magnitude == 'tiny':
        magnitude_text = 'The result is statistically reliable, but the practical gap looks tiny.'

    if has_small_sample:
        magnitude_text += ' Low sample size means extra caution is needed.'
    return f'{base} {magnitude_text}'


def _pairwise_action(*, adjusted_p_value, effect_size, flags='none'):
    adjusted_p = _safe_numeric(adjusted_p_value)
    magnitude = _pairwise_practical_magnitude(effect_size)
    has_small_sample = _FLAG_LOW_N in str(flags or '')

    if has_small_sample:
        action = 'Verify with more data before changing the process.'
        if adjusted_p is not None and adjusted_p <= 0.05 and magnitude == 'large':
            action += ' This pair is still worth early investigation.'
        return action

    if adjusted_p is not None and adjusted_p <= 0.05 and magnitude == 'large':
        return 'Prioritize investigation; check setup, operator, tooling, or material differences.'
    if adjusted_p is not None and adjusted_p <= 0.05 and magnitude in {'moderate', 'small'}:
        return 'Review process differences, then confirm the gap matters operationally before changing settings.'
    if adjusted_p is not None and adjusted_p <= 0.05:
        return 'Keep monitoring; the signal is real but the practical gap looks small.'
    if magnitude in {'moderate', 'large'}:
        return 'Collect more data and verify before making a process change.'
    return 'No immediate action; continue monitoring.'


def _difference_status_label(*, adjusted_p_value, effect_size, flags='none'):
    adjusted_p = _safe_numeric(adjusted_p_value)
    magnitude = _pairwise_practical_magnitude(effect_size)
    flags_text = str(flags or '')

    if adjusted_p is not None and adjusted_p <= 0.05:
        return 'DIFFERENCE'
    if _FLAG_LOW_N in flags_text or _FLAG_SEVERELY_IMBALANCED_N in flags_text or _FLAG_IMBALANCED_N in flags_text:
        return 'USE CAUTION'
    if magnitude in {'moderate', 'large'}:
        return 'APPROXIMATE'
    return 'NO DIFFERENCE'


def _distribution_metric_note(distribution_difference):
    verdict = str((distribution_difference or {}).get('comment / verdict') or '').strip()
    if not verdict:
        return ''
    lowered = verdict.lower()
    if 'no statistically significant' in lowered:
        return 'Shape note: no clear distribution-shape difference after correction.'
    if 'statistically significant' in lowered or 'difference' in lowered:
        return 'Shape note: spread or pattern differs across groups, not just the average.'
    return f'Shape note: {verdict}'


def _distribution_shape_signal_level(distribution_difference):
    verdict = str((distribution_difference or {}).get('comment / verdict') or '').strip()
    if not verdict:
        return None
    lowered = verdict.lower()
    if 'no statistically significant distribution shape difference' in lowered or 'no distribution shape difference' in lowered:
        return None
    if lowered.startswith('caution:'):
        return 'caution'
    if 'difference' in lowered or 'mismatch' in lowered:
        return 'difference'
    return None


def _distribution_shape_message(distribution_difference):
    verdict = str((distribution_difference or {}).get('comment / verdict') or '').strip()
    if not verdict:
        return ''

    lowered = verdict.lower()
    if 'no statistically significant distribution shape difference' in lowered or 'no distribution shape difference' in lowered:
        return ''
    if lowered.startswith('caution: distribution fit quality is unreliable'):
        return 'review spread and consistency cautiously; fit quality is unreliable for one or more groups.'
    if lowered == 'difference detected in distribution shape.':
        return 'spread or pattern differs across groups.'
    return verdict.rstrip('.!?') + '.'


def _pairwise_status_label(row):
    label = str((row or {}).get('difference_label') or '').strip()
    if label:
        return label
    return _difference_status_label(
        adjusted_p_value=(row or {}).get('adjusted_p_value'),
        effect_size=(row or {}).get('effect_size'),
        flags=(row or {}).get('flags'),
    )


def _priority_pairwise_row(pairwise_rows):
    if not pairwise_rows:
        return None

    status_rank = {
        'DIFFERENCE': 0,
        'USE CAUTION': 1,
        'APPROXIMATE': 2,
        'NO DIFFERENCE': 3,
    }
    return sorted(
        pairwise_rows,
        key=lambda row: (
            status_rank.get(_pairwise_status_label(row), 4),
            _safe_numeric(row.get('adjusted_p_value')) is None,
            _safe_numeric(row.get('adjusted_p_value')) if _safe_numeric(row.get('adjusted_p_value')) is not None else float('inf'),
            -abs(_safe_numeric(row.get('effect_size')) or 0.0),
            str(row.get('group_a') or ''),
            str(row.get('group_b') or ''),
        ),
    )[0]


def _format_primary_pairwise_signal(pairwise_rows):
    best = _priority_pairwise_row(pairwise_rows)
    if best is None:
        return ''

    status_label = _pairwise_status_label(best)
    detail_parts = []
    adjusted_p = _safe_numeric(best.get('adjusted_p_value'))
    effect_size = _safe_numeric(best.get('effect_size'))
    if adjusted_p is not None:
        detail_parts.append(f'adj p={adjusted_p:.4f}')
    if effect_size is not None:
        detail_parts.append(f'effect={effect_size:.3f}')

    detail_suffix = f" ({', '.join(detail_parts)})" if detail_parts else ''
    return f"Primary signal: {best.get('group_a')} vs {best.get('group_b')} is {status_label}{detail_suffix}."


def _format_mean_range_signal(desc_rows):
    sorted_by_mean = sorted(
        [row for row in (desc_rows or []) if row.get('mean') is not None],
        key=lambda row: row.get('mean'),
    )
    if not sorted_by_mean:
        return ''

    low = sorted_by_mean[0]
    high = sorted_by_mean[-1]
    return (
        f"Mean range: lowest={low.get('group')} ({low.get('mean'):.4g}), "
        f"highest={high.get('group')} ({high.get('mean'):.4g})."
    )


def _recommended_metric_action(*, pairwise_rows, distribution_difference, analysis_policy):
    if not analysis_policy.get('allow_pairwise'):
        return 'Recommended action: use descriptive results only; direct pairwise interpretation is not supported for this metric.'

    significant_rows = [row for row in pairwise_rows if str(row.get('difference') or '').strip().upper() == 'YES']
    if significant_rows:
        ranked = sorted(
            significant_rows,
            key=lambda row: (
                _safe_numeric(row.get('adjusted_p_value')) is None,
                _safe_numeric(row.get('adjusted_p_value')) if _safe_numeric(row.get('adjusted_p_value')) is not None else float('inf'),
                -abs(_safe_numeric(row.get('effect_size')) or 0.0),
            ),
        )
        strongest = ranked[0]
        return (
            'Recommended action: start with '
            f"{strongest.get('group_a')} vs {strongest.get('group_b')} and verify likely process drivers before changing settings."
        )

    shape_signal = _distribution_shape_signal_level(distribution_difference)
    if shape_signal == 'caution':
        return 'Recommended action: review spread and consistency by group, but treat the shape signal cautiously because fit quality is unreliable.'
    if shape_signal == 'difference':
        return 'Recommended action: review spread and consistency by group; averages may look similar, but the distribution pattern differs.'

    return 'Recommended action: no immediate escalation; keep monitoring and collect more data if the gap still matters.'


def _metric_index_status(*, pairwise_rows, diagnostics_comment, distribution_difference=None):
    labels = [
        _difference_status_label(
            adjusted_p_value=row.get('adjusted_p_value'),
            effect_size=row.get('effect_size'),
            flags=row.get('flags'),
        )
        for row in (pairwise_rows or [])
    ]
    if 'DIFFERENCE' in labels:
        return 'DIFFERENCE'
    if _distribution_shape_signal_level(distribution_difference) is not None:
        return 'USE CAUTION'
    if 'USE CAUTION' in labels or 'Descriptive-only' in str(diagnostics_comment or ''):
        return 'USE CAUTION'
    if 'APPROXIMATE' in labels:
        return 'APPROXIMATE'
    return 'NO DIFFERENCE'


def _metric_takeaway(*, pairwise_rows, diagnostics_comment, distribution_difference):
    if pairwise_rows:
        best = _priority_pairwise_row(pairwise_rows)
        summary = f"{best.get('group_a')} vs {best.get('group_b')}: {_pairwise_status_label(best) or 'REVIEW'}."
        action = str(best.get('suggested_action') or '').strip()
        return f'{summary} {action}'.strip()

    shape_signal = _distribution_shape_signal_level(distribution_difference)
    shape_message = _distribution_shape_message(distribution_difference)
    if shape_signal == 'caution':
        return 'Review spread and consistency cautiously because distribution-fit quality is unreliable for one or more groups.'
    if shape_message:
        return f'{shape_message} Review spread and consistency by group.'
    return str(diagnostics_comment or 'Review descriptive statistics only.').strip()

def _build_pairwise_test_rationale(*, group_count, test_used):
    test_name = str(test_used or '').strip().lower()
    if group_count <= 2:
        if 'mann-whitney' in test_name:
            return 'Chosen because only two groups are compared and a rank-based comparison is safer here.'
        if 'welch' in test_name:
            return 'Chosen because only two groups are compared and unequal-variance assumptions were safer.'
        if 'student' in test_name or 't-test' in test_name:
            return 'Chosen because only two groups are compared and the parametric assumptions were acceptable.'
        return 'Chosen because only two groups are compared.'
    if 'mann-whitney' in test_name:
        return 'Chosen because the data are better handled by a rank-based comparison.'
    if 'welch' in test_name:
        return 'Chosen because parametric assumptions were not reliable enough for a pooled-variance test.'
    if 'student' in test_name or 't-test' in test_name:
        return 'Chosen because the groups were suitable for a standard parametric comparison.'
    return 'Chosen to provide a consistent pairwise comparison across groups.'


def _resolve_pairwise_comment(*, pairwise_eligible, significant, flags):
    """Return standardized pairwise comment vocabulary for worksheet consumers."""
    if not pairwise_eligible:
        return 'DESCRIPTIVE ONLY'
    if flags and flags != 'none':
        return 'USE CAUTION'
    return 'DIFFERENCE' if significant else 'NO DIFFERENCE'


def build_pairwise_rows(
    metric_identity,
    grouped_values,
    *,
    alpha=0.05,
    correction_method='holm',
    pairwise_eligible=True,
    spec_status='EXACT_MATCH',
):
    """Build enriched pairwise A/B rows for worksheet output."""
    raw_rows = compute_pairwise_rows(
        metric_identity,
        grouped_values,
        alpha=alpha,
        correction_method=correction_method,
    )
    return _build_pairwise_rows_from_source_rows(
        metric_identity,
        grouped_values,
        raw_rows,
        pairwise_eligible=pairwise_eligible,
        spec_status=spec_status,
    )


def _build_pairwise_rows_from_source_rows(
    metric_identity,
    grouped_values,
    raw_rows,
    *,
    pairwise_eligible=True,
    spec_status='EXACT_MATCH',
):
    """Apply Metroliza worksheet-facing pairwise enrichments to source rows."""
    means = {
        group_name: float(np.mean(np.asarray(values, dtype=float)))
        for group_name, values in grouped_values.items()
        if np.asarray(values, dtype=float).size
    }

    counts_by_group = {
        group_name: int(np.isfinite(np.asarray(values, dtype=float)).sum())
        for group_name, values in grouped_values.items()
    }
    metric_flags = _build_metric_level_flags(counts_by_group.values(), spec_status=spec_status)

    output = []
    group_count = len(grouped_values)
    for row in raw_rows:
        group_a = row.get('group_a')
        group_b = row.get('group_b')
        n_a = counts_by_group.get(group_a)
        n_b = counts_by_group.get(group_b)
        delta_mean = _round_display_value(row.get('delta_mean'), precision=3)
        if delta_mean is None and group_a in means and group_b in means:
            delta_mean = _round_display_value(means[group_a] - means[group_b], precision=3)

        adj_p = row.get('adjusted_p_value')
        significant = bool(row.get('significant'))
        flags = []
        if (n_a or 0) < 5 or (n_b or 0) < 5:
            flags.append(_FLAG_LOW_N)
        flags.extend(metric_flags)
        flags_text = _join_flags(flags)
        difference = 'YES' if pairwise_eligible and significant else 'NO'
        comment = _resolve_pairwise_comment(
            pairwise_eligible=pairwise_eligible,
            significant=significant,
            flags=flags_text,
        )
        # A failed or undersized comparison cannot support a negative conclusion.
        unresolved = pairwise_eligible and adj_p is None and not significant
        if unresolved:
            difference = comment = 'UNRESOLVED'

        rounded_adj_p = _round_display_value_adj_p(adj_p)
        rounded_effect_size = _round_display_value(row.get('effect_size'))
        output.append(
            {
                'group_a': group_a,
                'group_b': group_b,
                'n_a': n_a,
                'n_b': n_b,
                'delta_mean': delta_mean,
                'adjusted_p_value': rounded_adj_p,
                'effect_size': rounded_effect_size,
                'effect_type': row.get('effect_type'),
                'difference': difference,
                'difference_label': 'UNRESOLVED' if unresolved else _difference_status_label(
                    adjusted_p_value=rounded_adj_p,
                    effect_size=rounded_effect_size,
                    flags=flags_text,
                ),
                'comment': comment,
                'flags': flags_text,
                'metric': metric_identity,
                'p_value': row.get('p_value'),
                'test_used': row.get('test_used'),
                'method_family': row.get('method_family'),
                'comparison_estimate': row.get('comparison_estimate'),
                'comparison_estimate_label': row.get('comparison_estimate_label'),
                'comparison_ci': row.get('comparison_ci'),
                'effect_size_ci': row.get('effect_size_ci'),
                **{
                    key: row[key]
                    for key in ('effect_size_ci_level', 'effect_size_ci_method')
                    if key in row
                },
                'warnings': list(row.get('warnings') or []),
                'test_rationale': _build_pairwise_test_rationale(group_count=group_count, test_used=row.get('test_used')),
                'takeaway': _pairwise_takeaway(adjusted_p_value=rounded_adj_p, effect_size=rounded_effect_size, flags=flags_text),
                'suggested_action': _pairwise_action(adjusted_p_value=rounded_adj_p, effect_size=rounded_effect_size, flags=flags_text),
            }
        )
    return output
def build_comparability_summary(spec_status, analysis_policy):
    """Build comparability/spec summary block for metric section rendering."""
    status = _normalize_spec_status_key(spec_status)
    interpretation_by_status = {
        'EXACT_MATCH': 'Specs are aligned across groups; direct capability and pairwise interpretation is valid.',
        'LIMIT_MISMATCH': 'Analyzed with caution: limits differ across groups; pairwise comparison is allowed, capability metrics are disabled.',
        'NOM_MISMATCH': 'Descriptive-only: nominal differs across groups; direct pairwise interpretation is disabled.',
        'INVALID_SPEC': 'Descriptive-only: spec missing/invalid; capability metrics are disabled.',
    }
    limitations = []
    if not analysis_policy.get('allow_pairwise'):
        limitations.append('pairwise disabled')
    if not analysis_policy.get('allow_capability'):
        limitations.append('capability disabled')

    return {
        'status': status,
        'interpretation_limits': '; '.join(limitations) if limitations else 'none',
        'summary': interpretation_by_status.get(status, 'Spec comparability could not be determined.'),
    }


def _build_analysis_restriction_fields(spec_status, analysis_policy):
    """Return stable worksheet labels/flags for metric index and overview rendering."""
    status = _normalize_spec_status_key(spec_status)
    pairwise_allowed = bool((analysis_policy or {}).get('allow_pairwise'))
    capability_allowed = bool((analysis_policy or {}).get('allow_capability'))
    restriction_label_by_status = {
        'EXACT_MATCH': 'Full analysis',
        'LIMIT_MISMATCH': 'Pairwise yes; capability off',
        'NOM_MISMATCH': 'Descriptive only',
        'INVALID_SPEC': 'Descriptive only',
    }
    return {
        'pairwise_allowed': pairwise_allowed,
        'capability_allowed': capability_allowed,
        'analysis_restriction_label': restriction_label_by_status.get(status, 'Descriptive only'),
    }


def build_metric_insights(metric_row):
    """Generate deterministic 1-3 line insight block for a metric."""
    desc_rows = metric_row.get('descriptive_stats', [])
    pairwise_rows = metric_row.get('pairwise_rows', [])
    comparability = metric_row.get('comparability_summary', {})
    spec_status = metric_row.get('spec_status') or comparability.get('status')
    restriction_label = str(metric_row.get('analysis_restriction_label') or '').strip()
    if not restriction_label:
        restriction_label = _build_analysis_restriction_fields(
            spec_status,
            metric_row.get('analysis_policy') or {},
        ).get('analysis_restriction_label', 'Descriptive only')
    status_label = get_spec_status_label(spec_status)

    insight_lines = [f'Status: {status_label}; mode={restriction_label}.']
    primary_signal = _format_primary_pairwise_signal(pairwise_rows)
    if primary_signal:
        insight_lines.append(primary_signal)
    elif metric_row.get('analysis_policy', {}).get('allow_pairwise'):
        insight_lines.append('Primary signal: no valid pairwise rows were produced.')
    else:
        insight_lines.append('Primary signal: pairwise comparison is disabled for this metric.')

    distribution_difference = metric_row.get('distribution_difference') or {}
    shape_message = _distribution_shape_message(distribution_difference)
    if shape_message:
        insight_lines.append(f'Shape signal: {shape_message}')
    else:
        mean_range_signal = _format_mean_range_signal(desc_rows)
        if mean_range_signal:
            insight_lines.append(mean_range_signal)

    return insight_lines[:3]


def _engine_primary_insight(package_analysis):
    """Return the engine-owned primary insight payload when the package exposes it."""
    primary = package_analysis.get('primary_insight') if isinstance(package_analysis, dict) else {}
    if isinstance(primary, dict) and any(str(primary.get(key) or '').strip() for key in ('headline', 'why', 'first_action')):
        return dict(primary)

    structured = package_analysis.get('structured_insights') if isinstance(package_analysis, dict) else []
    if isinstance(structured, list) and structured:
        first = structured[0]
        if isinstance(first, dict):
            return dict(first)
    return {}


def _engine_insight_lines(package_analysis):
    primary = _engine_primary_insight(package_analysis)
    if primary:
        lines = [
            str(primary.get('headline') or '').strip(),
            str(primary.get('why') or '').strip(),
            str(primary.get('first_action') or '').strip(),
        ]
        cautions = [
            str(item).strip()
            for item in (primary.get('confidence_or_caution') or [])
            if str(item).strip()
        ]
        if cautions:
            lines.append('Caution: ' + '; '.join(cautions))
        return [line for line in lines if line][:4]

    return [
        str(item)
        for item in ((package_analysis or {}).get('insights') or [])
        if str(item).strip()
    ][:4]


def _engine_status_to_index_status(primary_insight):
    status_class = str((primary_insight or {}).get('status_class') or '').strip().lower()
    if status_class in {'meaningful_difference', 'meaningful_omnibus_difference'}:
        return 'DIFFERENCE'
    if status_class in {'no_actionable_difference', 'capable_confident'}:
        return 'NO DIFFERENCE'
    if status_class:
        return 'USE CAUTION'
    return ''


def _engine_metric_takeaway(primary_insight):
    if not primary_insight:
        return ''
    headline = str(primary_insight.get('headline') or '').strip()
    why = str(primary_insight.get('why') or '').strip()
    if headline and why:
        return f'{headline.capitalize()}. {why}'
    return headline or why


def _engine_recommended_action(primary_insight):
    return str((primary_insight or {}).get('first_action') or '').strip()


def compute_pairwise_rows(metric_identity, grouped_values, *, alpha=0.05, correction_method='holm'):
    """Build pairwise comparison rows for a single metric."""
    package_analysis = analyze_group_metric(
        metric_identity,
        grouped_values,
        spec_records=[],
        alpha=alpha,
        correction_method=correction_method,
    )
    output = []
    group_count = len(grouped_values)
    for row in package_analysis.get('pairwise_rows', []):
        output.append(
            {
                'metric': row.get('metric') or metric_identity,
                'group_a': row.get('group_a'),
                'group_b': row.get('group_b'),
                'p_value': row.get('p_value'),
                'adjusted_p_value': row.get('adjusted_p_value'),
                'effect_size': row.get('effect_size'),
                'effect_type': row.get('effect_type'),
                'test_used': row.get('test_used'),
                'method_family': row.get('method_family'),
                'comparison_estimate': row.get('comparison_estimate'),
                'comparison_estimate_label': row.get('comparison_estimate_label'),
                'comparison_ci': row.get('comparison_ci'),
                'effect_size_ci': row.get('effect_size_ci'),
                'warnings': list(row.get('warnings') or []),
                'test_rationale': _build_pairwise_test_rationale(group_count=group_count, test_used=row.get('test_used')),
                'significant': row.get('significant'),
            }
        )
    return output


def _spec_capability_mode(lsl, usl):
    if lsl is not None and usl is not None:
        return 'bilateral'
    if usl is not None:
        return 'upper_only'
    if lsl is not None:
        return 'lower_only'
    return 'unusable'


def compute_capability_payload(values, spec_payload):
    """Compute capability payload in a deterministic and nullable structure."""
    from metroliza.shared.stats_utils import compute_capability_confidence_intervals, safe_process_capability

    def _not_applicable_payload(*, status, sigma=None, mean_value=None, capability_mode=None):
        return {
            'cp': None,
            'capability': None,
            'capability_type': None,
            'cpk': None,
            'capability_ci': {'cp': None, 'cpk': None},
            'status': status,
            'sigma': sigma,
            'mean': mean_value,
            'capability_mode': capability_mode,
        }

    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    lsl = spec_payload.get('lsl')
    usl = spec_payload.get('usl')
    nominal = spec_payload.get('nominal')
    has_lsl = lsl is not None
    has_usl = usl is not None
    capability_mode = _spec_capability_mode(lsl, usl)

    if arr.size == 0:
        return _not_applicable_payload(status='insufficient_data')
    if arr.size < 2:
        # A single finite value has no sample spread, so capability needs more data.
        return _not_applicable_payload(
            status='insufficient_data',
            mean_value=float(arr[0]),
            capability_mode=capability_mode,
        )

    # Same zero-variance rule as the engine: floating-point noise must not read as a tiny sigma.
    # The tolerance is absolute (np.isclose atol=1e-8), so it assumes mm/in-scale units; metres with
    # micrometre resolution would need a relative rule here and in hexafe-groupstats together.
    sigma = float(np.std(arr, ddof=1))
    sigma = 0.0 if np.isclose(sigma, 0.0) else sigma
    mean_value = float(np.mean(arr))

    if capability_mode == 'unusable':
        return _not_applicable_payload(
            status='not_applicable',
            sigma=sigma,
            mean_value=mean_value,
            capability_mode=capability_mode,
        )

    if has_lsl and has_usl and lsl > usl:
        return _not_applicable_payload(
            status='not_applicable',
            sigma=sigma,
            mean_value=mean_value,
            capability_mode=capability_mode,
        )

    if sigma <= 0:
        return _not_applicable_payload(
            status='not_applicable',
            sigma=sigma,
            mean_value=mean_value,
            capability_mode=capability_mode,
        )

    if capability_mode == 'bilateral':
        cp, cpk = safe_process_capability(
            nominal,
            usl,
            lsl,
            sigma,
            mean_value,
        )
        cp_value = None if cp == 'N/A' else cp
        cpk_value = None if cpk == 'N/A' else cpk
        capability_type = 'Cpk'
    elif capability_mode == 'upper_only':
        cp_value = None
        cpk_value = (usl - mean_value) / (3.0 * sigma)
        capability_type = 'Cpk+'
    else:
        cp_value = None
        cpk_value = (mean_value - lsl) / (3.0 * sigma)
        capability_type = 'Cpk-'

    if cpk_value is None:
        return _not_applicable_payload(
            status='not_applicable',
            sigma=sigma,
            mean_value=mean_value,
            capability_mode=capability_mode,
        )

    capability_value = float(cpk_value)
    cpk_value = float(cpk_value)
    status = 'ok' if cp_value is not None or cpk_value is not None else 'not_applicable'
    capability_ci = compute_capability_confidence_intervals(
        sample_size=arr.size,
        cp=cp_value,
        cpk=cpk_value,
    )

    return {
        'cp': cp_value,
        'capability': capability_value,
        'capability_type': capability_type,
        'cpk': cpk_value,
        'capability_ci': capability_ci,
        'status': status,
        'sigma': sigma,
        'mean': mean_value,
        'capability_mode': capability_mode,
    }


# Plain-language text for the warning codes the statistics engine attaches to a metric.
_ENGINE_WARNING_TEXT = {
    'ci_unavailable_n_lt_25': 'Capability confidence interval not shown: a group has fewer than 25 values.',
    'ci_approximate_n_lt_100': 'Capability confidence interval is approximate: a group has fewer than 100 values.',
    'small_n': 'A group has a small sample: treat its results as indicative only.',
    'insufficient_n': 'Too few values for some calculations on this metric.',
    'contains_group_with_n_lt_2': 'A group has fewer than 2 values, so group tests are limited.',
    'fewer_than_two_non_empty_groups': 'Fewer than two groups have values, so groups cannot be compared.',
    'zero_variance': 'Values in a group do not vary, so capability cannot be calculated for it.',
    # A constant group raises all three codes; one shared sentence keeps it to one row.
    'constant_values': 'A group has identical values, so its distribution and group test are not meaningful.',
    'constant_distribution': 'A group has identical values, so its distribution and group test are not meaningful.',
    'contains_constant_group': 'A group has identical values, so its distribution and group test are not meaningful.',
    'empty_after_nan_drop': 'A group has no values left after removing missing values.',
    'normaltest_rejected': 'Values do not look normally distributed; normal-based capability may mislead.',
    'high_skew': 'The distribution is strongly skewed.',
    'high_kurtosis': 'The distribution has heavy tails or a sharp peak.',
    'one_sided_spec': 'One-sided specification: only the upper or lower capability index applies.',
    'test_returned_nan': 'The statistical test gave no result for this metric.',
    'simulation_low_iterations': 'The simulation check used few iterations, so its result is rough.',
    'input_length_mismatch': 'Groups and values did not line up, so the test was not run.',
}
# Exception text from the engine is cut to keep one caution readable in a cell.
_ENGINE_WARNING_DETAIL_LIMIT = 300
_ENGINE_WARNING_PREFIX_TEXT = {
    'test_error': 'The statistical test failed',
    'posthoc_error': 'The post-hoc comparison failed',
}


def describe_engine_warning(warning):
    """Return user text for one engine warning code; text that is already a sentence passes through."""
    text = str(warning or '').strip()
    if not text:
        return ''
    if text in _ENGINE_WARNING_TEXT:
        return _ENGINE_WARNING_TEXT[text]
    prefix, separator, detail = text.partition(':')
    if separator and prefix in _ENGINE_WARNING_PREFIX_TEXT:
        detail = detail.strip()
        if len(detail) > _ENGINE_WARNING_DETAIL_LIMIT:
            detail = detail[:_ENGINE_WARNING_DETAIL_LIMIT].rstrip() + '...'
        return f'{_ENGINE_WARNING_PREFIX_TEXT[prefix]}: {detail}' if detail else f'{_ENGINE_WARNING_PREFIX_TEXT[prefix]}.'
    if ' ' in text:
        return text
    return f'Statistics engine note: {text.replace("_", " ")}.'


def build_metric_cautions(metric_rows):
    """List each analyzed metric's engine warnings as user text, once per metric and text.

    They stay out of the warning count: small samples would otherwise inflate it.
    """
    cautions = []
    for metric_row in metric_rows:
        seen = set()
        for warning in metric_row.get('warnings') or []:
            caution = describe_engine_warning(warning)
            if caution and caution not in seen:
                seen.add(caution)
                cautions.append({'metric': metric_row.get('metric'), 'caution': caution})
    return cautions


def build_group_analysis_diagnostics_payload(
    *,
    effective_scope,
    requested_scope,
    requested_level,
    execution_status,
    reference_count,
    group_count,
    metric_rows,
    skipped_metrics,
    warning_summary,
    histogram_skip_summary,
    unmatched_metrics_summary,
    skip_reason=None,
    excluded_measurements=None,
):
    """Build diagnostics payload for worksheet rendering and debugging."""
    status_counts = {status: 0 for status in _SPEC_STATUSES}
    for row in metric_rows:
        status = str(row.get('spec_status') or '').upper()
        if status in status_counts:
            status_counts[status] += 1

    diagnostics_metric_rows = []
    for metric_row in metric_rows:
        spec_status = _normalize_spec_status_key(metric_row.get('spec_status'))
        policy = metric_row.get('analysis_policy') or {}
        diagnostics_metric_rows.append(
            {
                'metric': metric_row.get('metric'),
                'groups': metric_row.get('group_count'),
                'spec_status': spec_status,
                'spec_status_label': get_spec_status_label(spec_status),
                'pairwise_comparisons': len(metric_row.get('pairwise_rows', []) or []),
                'included_in_light': 'YES' if _resolve_analysis_policy(spec_status, 'light').get('include_metric') else 'NO',
                'included_in_standard': 'YES' if _resolve_analysis_policy(spec_status, 'standard').get('include_metric') else 'NO',
                'comment': metric_row.get('diagnostics_comment')
                or build_diagnostics_comment(
                    include_metric=policy.get('include_metric', True),
                    allow_pairwise=policy.get('allow_pairwise', False),
                    allow_capability=policy.get('allow_capability', False),
                    spec_status=spec_status,
                    pairwise_rows_count=len(metric_row.get('pairwise_rows', []) or []),
                ),
            }
        )

    for skipped in skipped_metrics:
        reason = str(skipped.get('reason') or '').strip().lower()
        if reason in {'nom_mismatch', 'limit_mismatch', 'invalid_spec'}:
            spec_status = _normalize_spec_status_key(reason)
        else:
            spec_status = 'INVALID_SPEC'
        included_in_light = (
            reason != 'insufficient_groups'
            and _resolve_analysis_policy(spec_status, 'light').get('include_metric')
        )
        diagnostics_metric_rows.append(
            {
                'metric': skipped.get('metric'),
                'groups': skipped.get('group_count'),
                'spec_status': spec_status,
                'spec_status_label': get_spec_status_label(spec_status),
                'pairwise_comparisons': 0,
                'included_in_light': 'YES' if included_in_light else 'NO',
                'included_in_standard': 'NO',
                'comment': _skip_comment(skipped),
            }
        )

    return {
        'requested_scope': str(requested_scope or 'auto').strip().lower(),
        'requested_level': str(requested_level or 'light').strip().lower(),
        'execution_status': str(execution_status or 'skipped').strip().lower(),
        'effective_scope': effective_scope,
        'reference_count': int(reference_count),
        'group_count': int(group_count),
        'metric_count': len(metric_rows),
        'skipped_metric_count': len(skipped_metrics),
        'status_counts': status_counts,
        'warning_summary': warning_summary,
        'histogram_skip_summary': histogram_skip_summary,
        'unmatched_metrics_summary': unmatched_metrics_summary,
        'excluded_measurements': excluded_measurements or _empty_excluded_measurements(),
        'skip_reason': skip_reason,
        'metrics': metric_rows,
        'skipped_metrics': skipped_metrics,
        'metric_diagnostics_rows': diagnostics_metric_rows,
        'metric_cautions': build_metric_cautions(metric_rows),
    }


def _empty_excluded_measurements():
    return {'count': 0, 'by_metric': {}}


def _classify_meas_exclusion(raw_value, coerced_value):
    """Return why a MEAS value is dropped before analysis, or None when it is kept.

    ``missing`` covers blank, non-numeric and null values. ``non_finite`` covers
    NaN, +inf and -inf, including NaN that numeric coercion turns into None.
    """
    if coerced_value is not None:
        return None if math.isfinite(coerced_value) else 'non_finite'
    try:
        float(raw_value)
    except (TypeError, ValueError, OverflowError):
        return 'missing'
    return 'non_finite'


def _find_excluded_measurements(working, raw_meas_values):
    """Keep the original group even if every measurement in it is excluded."""
    excluded = []
    coerced_values = _column_values(working, 'MEAS')
    for index, (raw_value, coerced_value) in enumerate(zip(raw_meas_values, coerced_values)):
        if coerced_value is not None and math.isfinite(coerced_value):
            continue
        reason = _classify_meas_exclusion(raw_value, coerced_value)
        if reason:
            excluded.append((index, reason))
    if not excluded:
        return []
    metrics = _column_values(working, '__canonical_metric__')
    references = _column_values(working, 'REFERENCE')
    groups = _column_values(working, 'GROUP')
    return [(metrics[index], references[index], groups[index], reason) for index, reason in excluded]


def _build_excluded_measurements_summary(excluded_rows, *, effective_scope, eligible_metrics=None):
    """Aggregate excluded MEAS rows per metric identity, mirroring the metric rows' identity."""
    allowed = None
    if eligible_metrics is not None:
        allowed = {str(value).strip() for value in eligible_metrics if str(value).strip()}

    by_metric = {}
    excluded_groups = {}
    for canonical_metric, reference, group, reason in excluded_rows:
        metric_name = _normalize_text(canonical_metric)
        if not metric_name or (allowed is not None and metric_name not in allowed):
            continue
        identity = normalize_metric_identity(metric_name, reference, scope=effective_scope)
        counts = by_metric.setdefault(identity, {'missing': 0, 'non_finite': 0})
        counts[reason] += 1
        excluded_groups.setdefault(identity, set()).add(group)

    return {
        'count': sum(counts['missing'] + counts['non_finite'] for counts in by_metric.values()),
        'by_metric': dict(sorted(by_metric.items())),
    }, excluded_groups


def _excluded_measurement_messages(excluded_measurements):
    for metric, counts in sorted(((excluded_measurements or {}).get('by_metric') or {}).items()):
        missing = int(counts.get('missing') or 0)
        non_finite = int(counts.get('non_finite') or 0)
        total = missing + non_finite
        if total <= 0:
            continue
        parts = [f'{value} {label}' for value, label in ((missing, 'missing'), (non_finite, 'non-finite')) if value]
        noun = 'measurement' if total == 1 else 'measurements'
        yield metric, f"{metric}: excluded {total} {noun} ({', '.join(parts)}) before analysis."


def _warning_scope(metric, labels, group_index):
    ordered = sorted(set(labels), key=lambda label: (group_index.get(label, (len(group_index), None))[0], label))
    return {
        'metric': metric,
        'groups': [
            {'group': label, 'group_id': group_index.get(label, (None, None))[1]}
            for label in ordered
        ],
    }


def report_warning_scopes(measurements, *, code, effective_scope, default_group_label, group_descriptors,
                          alias_db_path=None, alias_connection=None):
    """Recover identities for Reports warnings that occur outside the analyzed partitions."""
    table = _as_row_table(measurements)
    if code == 'reports_missing_reference':
        table = _filter_table(table, lambda row: not _normalize_text(row.get('REFERENCE')))
    metrics = _resolve_canonical_metric_aliases(
        table, _build_canonical_metric_series(table), alias_db_path=alias_db_path, alias_connection=alias_connection,
    )
    index = {group.label: (i, group.group_id) for i, group in enumerate(group_descriptors)}
    labels = normalize_group_labels(_column_values(table, 'GROUP'), missing_label=default_group_label, normalize_blank=True)
    if code == 'grouping_not_applied':
        # An unmatched assignment has no accepted group ID, even if a rule has this label.
        index = {}
        labels = ['Unmatched assignments'] * len(table)
    by_metric = {}
    for metric, reference, label in zip(metrics, _column_values(table, 'REFERENCE'), labels, strict=True):
        identity = normalize_metric_identity(metric or 'Unknown characteristic', reference, scope=effective_scope)
        by_metric.setdefault(identity, set()).add(label)
    if not by_metric:
        return [_warning_scope('No selected characteristics', ['No selected groups'], {})]
    return [_warning_scope(metric, labels, index) for metric, labels in sorted(by_metric.items())]


def _metric_warning_details(metric_rows, skipped_metrics, excluded_measurements, excluded_groups, group_index):
    for metric, message in _excluded_measurement_messages(excluded_measurements):
        scope = _warning_scope(metric, excluded_groups.get(metric, ()), group_index)
        yield {'code': 'excluded_measurements', 'message': message, 'scopes': [scope]}

    for row in sorted(metric_rows, key=lambda row: str(row.get('metric') or '')):
        metric = row.get('metric')
        limits = row.get('comparability_summary', {}).get('interpretation_limits')
        for code, text in (('interpretation_limits', limits), ('metric_flags', row.get('metric_flags'))):
            if text and text != 'none':
                scope = _warning_scope(metric, (r['group'] for r in row.get('descriptive_stats', ())), group_index)
                yield {'code': code, 'message': f'{metric}: {text}', 'scopes': [scope]}

    for row in sorted(skipped_metrics, key=lambda row: str(row.get('metric') or '')):
        reason = row.get('reason') or 'unknown'
        scope = _warning_scope(row.get('metric'), row.get('groups', ()), group_index)
        yield {'code': reason, 'message': _skip_comment(row), 'scopes': [scope]}


def _skip_comment(row):
    reason = row.get('reason') or _status_to_skip_reason(row.get('spec_status'))
    return build_diagnostics_comment(
        include_metric=False, allow_pairwise=False, allow_capability=False, spec_status=None, skipped_reason=reason,
    )


def _build_warning_summary(metric_rows, skipped_metrics, excluded_measurements=None, *, excluded_groups=None,
                           group_index=None):
    """Count events once. Keep the legacy messages and reason totals for existing readers."""
    details = list(_metric_warning_details(
        metric_rows, skipped_metrics, excluded_measurements, excluded_groups or {}, group_index or {},
    ))
    warning_counts = {}
    for skipped in skipped_metrics:
        reason = str(skipped.get('reason') or 'unknown')
        warning_counts[reason] = warning_counts.get(reason, 0) + 1

    return {
        'count': len(details),
        'messages': [item['message'] for item in details if item['code'] not in warning_counts],
        'skip_reason_counts': dict(sorted(warning_counts.items())),
        **({'details': details} if group_index is not None else {}),
    }


def _build_histogram_skip_summary(*, analysis_level, metric_rows, skipped_metrics):
    normalized_level = str(analysis_level or 'light').strip().lower()
    if normalized_level != 'standard':
        return {
            'applies': False,
            'count': 0,
            'reason_counts': {},
        }

    reason_counts = {}
    total_count = 0

    for metric_row in metric_rows:
        histogram_meta = ((metric_row.get('plot_eligibility') or {}).get('histogram') or {})
        if bool(histogram_meta.get('eligible')):
            continue
        reason = str(histogram_meta.get('skip_reason') or 'unknown')
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
        total_count += 1

    for skipped in skipped_metrics:
        reason = str(skipped.get('reason') or 'unknown')
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
        total_count += 1

    return {
        'applies': True,
        'count': total_count,
        'reason_counts': dict(sorted(reason_counts.items())),
    }


def _build_unmatched_metrics_summary(metric_frame, *, metric_column, reference_column):
    metric_table = _as_row_table(metric_frame)
    if reference_column is None or reference_column not in metric_table.columns:
        return {'count': 0, 'metrics': []}

    expected_references = sorted(
        {
            str(reference).strip()
            for reference in _column_values(metric_table, reference_column)
            if not _is_missing_value(reference) and str(reference).strip()
        }
    )
    if not expected_references:
        return {'count': 0, 'metrics': []}

    unmatched_metrics = []
    for metric_name, metric_subset in _group_table(metric_table, metric_column, sort=True):
        present_references = sorted(
            {
                str(reference).strip()
                for reference in _column_values(metric_subset, reference_column)
                if not _is_missing_value(reference) and str(reference).strip()
            }
        )
        missing_references = [reference for reference in expected_references if reference not in present_references]
        if missing_references:
            unmatched_metrics.append(
                {
                    'metric': str(metric_name),
                    'present_references': present_references,
                    'missing_references': missing_references,
                }
            )

    return {'count': len(unmatched_metrics), 'metrics': unmatched_metrics}


def _normalize_grouped_working_df(grouped_df, *, alias_db_path=None, alias_connection=None,
                                  default_group_label='POPULATION', excluded_rows=None):
    """Normalize grouped rows and drop rows without a finite MEAS.

    When ``excluded_rows`` is a list, the dropped rows are appended to it as
    ``(canonical_metric, reference, group, reason)`` tuples. Kept rows are unaffected.
    """
    default_group_label = normalize_default_group_label(default_group_label)
    working = _as_row_table(grouped_df)
    if 'GROUP' not in working.columns:
        working['GROUP'] = [default_group_label for _ in range(len(working))]
    working['GROUP'] = normalize_group_labels(
        working['GROUP'],
        missing_label=default_group_label,
        normalize_blank=True,
    )
    raw_meas_values = _column_values(working, 'MEAS')
    working['MEAS'] = _coerce_numeric_values(raw_meas_values)

    canonical_metric_series = _build_canonical_metric_series(working)
    working['__canonical_metric__'] = _resolve_canonical_metric_aliases(
        working,
        canonical_metric_series,
        alias_db_path=alias_db_path,
        alias_connection=alias_connection,
    )

    if 'NOMINAL' not in working.columns and 'NOM' in working.columns:
        working['NOMINAL'] = _coerce_numeric_values(_column_values(working, 'NOM'))
    elif 'NOMINAL' in working.columns:
        working['NOMINAL'] = _coerce_numeric_values(_column_values(working, 'NOMINAL'))

    if 'USL' not in working.columns and {'NOM', '+TOL'}.issubset(set(working.columns)):
        working['USL'] = [
            (nom + tol) if nom is not None and tol is not None else None
            for nom, tol in zip(
                _coerce_numeric_values(_column_values(working, 'NOM')),
                _coerce_numeric_values(_column_values(working, '+TOL')),
            )
        ]
    elif 'USL' in working.columns:
        working['USL'] = _coerce_numeric_values(_column_values(working, 'USL'))

    if 'LSL' not in working.columns and {'NOM', '-TOL'}.issubset(set(working.columns)):
        working['LSL'] = [
            (nom + tol) if nom is not None and tol is not None else None
            for nom, tol in zip(
                _coerce_numeric_values(_column_values(working, 'NOM')),
                _coerce_numeric_values(_column_values(working, '-TOL')),
            )
        ]
    elif 'LSL' in working.columns:
        working['LSL'] = _coerce_numeric_values(_column_values(working, 'LSL'))

    if excluded_rows is not None:
        excluded_rows.extend(_find_excluded_measurements(working, raw_meas_values))
    return _filter_table(working, lambda row: row['MEAS'] is not None and math.isfinite(row['MEAS']))


def evaluate_group_analysis_readiness(grouped_df, *, requested_scope='auto', eligible_metrics=None,
                                      alias_db_path=None, alias_connection=None):
    """Check minimum runnable conditions and return skip metadata when unmet."""
    original_table = _as_row_table(grouped_df)
    grouped_table = _filter_known_reference_rows(original_table)

    reference_count = int(_nunique(_column_values(grouped_table, 'REFERENCE'), dropna=True))
    effective_scope = resolve_group_analysis_scope(requested_scope, reference_count)
    forced_scope = str(requested_scope or 'auto').strip().lower()

    if original_table.rows and not grouped_table.rows:
        return {
            'runnable': False,
            'effective_scope': effective_scope,
            'skip_reason': build_group_analysis_skip_reason('missing_reference_metadata'),
        }

    if forced_scope == 'single_reference' and reference_count > 1:
        return {
            'runnable': False,
            'effective_scope': effective_scope,
            'skip_reason': build_group_analysis_skip_reason(
                'forced_single_reference_scope_mismatch',
                requested_scope=forced_scope,
                effective_scope=effective_scope,
                reference_count=reference_count,
            ),
        }

    if forced_scope == 'multi_reference' and reference_count <= 1:
        return {
            'runnable': False,
            'effective_scope': effective_scope,
            'skip_reason': build_group_analysis_skip_reason(
                'forced_multi_reference_scope_mismatch',
                requested_scope=forced_scope,
                effective_scope=effective_scope,
                reference_count=reference_count,
            ),
        }

    working = _normalize_grouped_working_df(grouped_table, alias_db_path=alias_db_path, alias_connection=alias_connection)

    if working.empty:
        return {
            'runnable': False,
            'effective_scope': effective_scope,
            'skip_reason': build_group_analysis_skip_reason('missing_numeric_meas'),
        }

    group_count = int(_nunique(_column_values(working, 'GROUP'), dropna=True))
    if group_count < 2:
        return {
            'runnable': False,
            'effective_scope': effective_scope,
            'skip_reason': build_group_analysis_skip_reason('insufficient_groups', group_count=group_count),
        }

    metric_column = '__canonical_metric__'
    if metric_column in working.columns:
        metric_values = [_normalize_text(value) for value in _column_values(working, metric_column)]
        if eligible_metrics is not None:
            allowed = {str(value).strip() for value in eligible_metrics if str(value).strip()}
            metric_values = [value for value in metric_values if value in allowed]
        eligible_metric_count = int(sum(1 for value in metric_values if value))
    else:
        eligible_metric_count = 0

    if eligible_metric_count == 0:
        return {
            'runnable': False,
            'effective_scope': effective_scope,
            'skip_reason': build_group_analysis_skip_reason('no_eligible_metrics'),
        }

    return {
        'runnable': True,
        'effective_scope': effective_scope,
        'skip_reason': None,
    }


def _partition_metric_analysis_inputs(
    metric_rows_df,
    *,
    metric_identity,
    effective_scope,
    reference_column,
    spec_columns,
    analysis_level,
    alpha,
    correction_method,
    posthoc_method,
    include_effect_size_ci,
    ci_level,
    ci_bootstrap_iterations,
    capability_benchmark,
    simulation_validation_iterations,
    simulation_random_seed,
    backend,
    enable_rust_in_auto,
    distribution_diagnostics,
):
    reference_value = None
    if effective_scope == 'multi_reference' and reference_column is not None and reference_column in metric_rows_df.columns:
        reference_candidates = [
            _normalize_text(value)
            for value in _column_values(metric_rows_df, reference_column)
            if _normalize_text(value)
        ]
        reference_value = reference_candidates[0] if reference_candidates else None

    grouped_values = {
        group_name: np.asarray(_column_values(group_df, 'MEAS'), dtype=float)
        for group_name, group_df in _group_table(metric_rows_df, 'GROUP', sort=True)
    }
    package_analysis = analyze_group_metric(
        metric_identity,
        grouped_values,
        spec_records=_build_metric_spec_records(metric_rows_df, spec_columns),
        alpha=alpha,
        correction_method=correction_method,
        posthoc_method=posthoc_method,
        include_effect_size_ci=include_effect_size_ci,
        ci_level=ci_level,
        ci_bootstrap_iterations=ci_bootstrap_iterations,
        capability_benchmark=capability_benchmark,
        simulation_validation_iterations=simulation_validation_iterations,
        simulation_random_seed=simulation_random_seed,
        backend=backend,
        enable_rust_in_auto=enable_rust_in_auto,
        distribution_diagnostics=distribution_diagnostics,
    )
    spec_status = package_analysis['spec_status']
    spec_payload = package_analysis['spec_payload']
    statistical_spec_payload = package_analysis.get('statistical_spec_payload') or spec_payload
    policy = dict(package_analysis['analysis_policy'])
    return {
        'metric': metric_identity,
        'reference': reference_value,
        'grouped_values': grouped_values,
        'spec_status': spec_status,
        'spec_payload': spec_payload,
        'statistical_spec_payload': statistical_spec_payload,
        'analysis_policy': policy,
        'package_analysis': package_analysis,
    }


def _build_metric_descriptive_stage(*, metric_partition):
    descriptive_stats = [dict(row) for row in metric_partition['package_analysis']['descriptive_stats']]
    metric_flags = _build_metric_level_flags(
        [row.get('n', 0) for row in descriptive_stats],
        spec_status=metric_partition['spec_status'],
    )
    for row in descriptive_stats:
        row['flags'] = _build_group_flags(row, metric_flags)

    capability = dict(metric_partition['package_analysis'].get('capability') or {})
    return {
        'descriptive_stats': descriptive_stats,
        'capability': capability,
    }


def _pooled_descriptive_stats(grouped_values):
    """Freeze the already-normalized float64 groups without boxing each observation."""
    request = AnalysisRequest(tuple(values.tobytes() for values in grouped_values.values()))
    return analyze(request).as_payload()


def _build_metric_pairwise_stage(*, metric_partition, alpha, correction_method):
    policy = metric_partition['analysis_policy']
    pairwise_rows = (
        _build_pairwise_rows_from_source_rows(
            metric_partition['metric'],
            metric_partition['grouped_values'],
            metric_partition['package_analysis']['pairwise_rows'],
            pairwise_eligible=policy['allow_pairwise'],
            spec_status=metric_partition['spec_status'],
        )
        if policy['allow_pairwise']
        else []
    )
    return {'pairwise_rows': pairwise_rows}


def compute_distribution_difference(*args, **kwargs):
    """Keep the existing service entry point without requiring shape analysis at import time."""
    from metroliza.analytics.distribution_shape_analysis import compute_distribution_difference as compare_shapes

    return compare_shapes(*args, **kwargs)


def _build_metric_distribution_stage(*, metric_partition, pairwise_stage, alpha, correction_method, fit_cache, fit_policy):
    return compute_distribution_difference(
        metric_partition['metric'],
        metric_partition['grouped_values'],
        comparison_pairs=[(r['group_a'], r['group_b']) for r in pairwise_stage['pairwise_rows']],
        alpha=alpha,
        correction_method=correction_method,
        fit_cache=fit_cache,
        fit_policy=fit_policy,
    )


def _distribution_skip_reason(distribution_stage, pairwise_rows, policy):
    if not distribution_stage:
        return 'Distribution tests skipped because distribution diagnostics are turned off.'
    if pairwise_rows:
        return None
    if not policy['allow_pairwise']:
        return 'Distribution tests skipped because pairwise comparisons are disabled for this specification.'
    return 'Distribution tests skipped because no group pairs were eligible for comparison.'


def _build_pooled_metric_result(metric_partition, *, fit_policy, fit_cache, distribution_diagnostics):
    groups = metric_partition['grouped_values']
    stats = _pooled_descriptive_stats(groups)
    if not distribution_diagnostics:
        return {'pooled_descriptive_stats': stats}
    from metroliza.analytics.distribution_shape_analysis import build_pooled_fit_risk

    common_spec = metric_partition['analysis_policy']['allow_capability']
    risk = build_pooled_fit_risk(
        groups, spec=metric_partition['spec_payload'] if common_spec else {},
        statistical_spec=metric_partition['statistical_spec_payload'] if common_spec else {},
        sample_size=stats['n'], fit_policy=fit_policy, fit_cache=fit_cache,
    )
    return {'pooled_descriptive_stats': stats, 'pooled_fit_risk': risk}


def _identify_descriptive_groups(rows, group_index):
    try:
        rows.sort(key=lambda row: group_index[row['group']][0])
        for row in rows:
            row['group_id'] = group_index[row['group']][1]
    except KeyError as exc:
        raise ValueError("A descriptive group is missing from the selected grouping definitions.") from exc


def _identify_pairwise_groups(rows, group_index):
    try:
        for row in rows:
            row['group_a_id'] = group_index[row['group_a']][1]
            row['group_b_id'] = group_index[row['group_b']][1]
    except KeyError as exc:
        raise ValueError("A pairwise group is missing from the selected grouping definitions.") from exc


def _identify_metric_groups(metric, group_index):
    """Bind downstream results only to groups and pairs accepted by the core analysis."""
    descriptions = metric['descriptive_stats']
    _identify_descriptive_groups(descriptions, group_index)
    accepted = {row['group']: (i, row['group_id']) for i, row in enumerate(descriptions)}
    _identify_pairwise_groups(metric['pairwise_rows'], accepted)
    _identify_descriptive_groups(metric['capability_rows'], accepted)
    capability = metric['capability']
    if capability.get('group') is not None:
        capability['group_id'] = accepted[capability['group']][1]
    pairs = {(r['group_a'], r['group_b']): r for r in metric['pairwise_rows']}
    for row in metric['distribution_pairwise_rows']:
        pair = pairs[row['Group A'], row['Group B']]
        row['group_a_id'] = pair['group_a_id']
        row['group_b_id'] = pair['group_b_id']


def _assemble_metric_payload(
    *,
    metric_partition,
    descriptive_stage,
    pairwise_stage,
    distribution_stage,
    normalized_level,
    include_chart_payloads=True,
    pooled_result=None,
    group_index=None,
):
    descriptive_stats = descriptive_stage['descriptive_stats']
    pairwise_rows = pairwise_stage['pairwise_rows']
    distribution_omnibus = distribution_stage.get('omnibus_row')
    profile_by_group = {row.get('Group'): row for row in distribution_stage.get('profile_rows', [])}
    for desc_row in descriptive_stats:
        group_profile = profile_by_group.get(desc_row.get('group')) or {}
        desc_row['best_fit_model'] = group_profile.get('best fit model') or group_profile.get('Best fit model')
        desc_row['fit_quality'] = group_profile.get('fit quality') or group_profile.get('Fit quality')
        desc_row['distribution_shape_caution'] = group_profile.get('Warning / notes summary')

    spec_status = metric_partition['spec_status']
    spec_payload = metric_partition['spec_payload']
    statistical_spec_payload = metric_partition.get('statistical_spec_payload') or spec_payload
    policy = metric_partition['analysis_policy']
    metric_level_flags = _join_flags(_build_metric_level_flags((row.get('n', 0) for row in descriptive_stats), spec_status=spec_status))
    comparability_summary = build_comparability_summary(spec_status, policy)
    restriction_fields = _build_analysis_restriction_fields(spec_status, policy)
    plot_eligibility = _build_metric_plot_eligibility(
        grouped_values=metric_partition['grouped_values'],
        analysis_level=normalized_level,
        include_metric=policy.get('include_metric', True),
    )
    diagnostics_comment = build_diagnostics_comment(
        include_metric=policy.get('include_metric', True),
        allow_pairwise=policy.get('allow_pairwise', False),
        allow_capability=policy.get('allow_capability', False),
        spec_status=spec_status,
        pairwise_rows_count=len(pairwise_rows),
    )
    distribution_skip_reason = _distribution_skip_reason(distribution_stage, pairwise_rows, policy)
    if distribution_skip_reason:
        diagnostics_comment = f'{diagnostics_comment} {distribution_skip_reason}'
    histogram_meta = plot_eligibility.get('histogram') or {}
    if normalized_level == 'standard' and not bool(histogram_meta.get('eligible')):
        diagnostics_comment = (
            f"{diagnostics_comment} Histogram omitted: {_plot_skip_reason_message(histogram_meta.get('skip_reason'))}."
        )
    package_analysis = metric_partition['package_analysis']
    primary_insight = _engine_primary_insight(package_analysis)
    engine_insights = _engine_insight_lines(package_analysis)
    engine_index_status = _engine_status_to_index_status(primary_insight)
    engine_takeaway = _engine_metric_takeaway(primary_insight)
    engine_action = _engine_recommended_action(primary_insight)

    metric_payload = {
        'metric': metric_partition['metric'],
        'reference': metric_partition['reference'],
        'group_count': len(metric_partition['grouped_values']),
        'descriptive_stats': descriptive_stats,
        'pairwise_rows': pairwise_rows,
        'distribution_difference': distribution_omnibus,
        'distribution_pairwise_rows': distribution_stage.get('pairwise_rows', []),
        'distribution_skip_reason': distribution_skip_reason,
        'posthoc_rows': list(package_analysis.get('posthoc_rows') or []),
        'capability_rows': [dict(row) for row in package_analysis.get('capability_rows') or ()],
        'metric_summary': package_analysis.get('metric_summary') or {},
        'spec': spec_payload,
        'spec_status': spec_status,
        'spec_status_label': get_spec_status_label(spec_status),
        'analysis_policy': policy,
        'pairwise_allowed': restriction_fields['pairwise_allowed'],
        'capability_allowed': restriction_fields['capability_allowed'],
        'analysis_restriction_label': package_analysis.get('analysis_restriction_label')
        or restriction_fields['analysis_restriction_label'],
        'capability': descriptive_stage['capability'],
        'backend_used': package_analysis.get('backend_used'),
        'selection_detail': package_analysis.get('selection_detail'),
        'posthoc_family': package_analysis.get('posthoc_family'),
        'posthoc_method_name': package_analysis.get('posthoc_method_name'),
        'pairwise_strategy': package_analysis.get('pairwise_strategy'),
        'posthoc_strategy': package_analysis.get('posthoc_strategy'),
        'capability_strategy': package_analysis.get('capability_strategy'),
        'correction_method': package_analysis.get('correction_method'),
        'correction_policy': package_analysis.get('correction_policy'),
        'distribution_flags': list(package_analysis.get('distribution_flags') or []),
        'simulation_validation': package_analysis.get('simulation_validation'),
        'capability_benchmark': package_analysis.get('capability_benchmark'),
        'posthoc_method': package_analysis.get('posthoc_method'),
        'backend_requested': package_analysis.get('backend_requested'),
        'enable_rust_in_auto': package_analysis.get('enable_rust_in_auto'),
        'warnings': list(package_analysis.get('warnings') or []),
        'structured_insights': package_analysis.get('structured_insights', []),
        'primary_insight': primary_insight,
        'comparability_summary': comparability_summary,
        'plot_eligibility': plot_eligibility,
        'chart_payload': (
            _build_metric_chart_payload(
                grouped_values=metric_partition['grouped_values'],
                spec_payload=statistical_spec_payload,
                spec_status=spec_status,
            )
            if include_chart_payloads
            else None
        ),
        'diagnostics_comment': diagnostics_comment,
        'metric_flags': metric_level_flags,
        'metric_note': _distribution_metric_note(distribution_omnibus),
        'recommended_action': engine_action or _recommended_metric_action(
            pairwise_rows=pairwise_rows,
            distribution_difference=distribution_omnibus,
            analysis_policy=policy,
        ),
    }
    metric_payload['index_status'] = engine_index_status or _metric_index_status(
        pairwise_rows=pairwise_rows,
        diagnostics_comment=diagnostics_comment,
        distribution_difference=distribution_omnibus,
    )
    if not policy.get('allow_pairwise') and metric_payload['index_status'] == 'NO DIFFERENCE':
        metric_payload['index_status'] = 'USE CAUTION'
    metric_payload['metric_takeaway'] = engine_takeaway or _metric_takeaway(
        pairwise_rows=pairwise_rows,
        diagnostics_comment=diagnostics_comment,
        distribution_difference=distribution_omnibus,
    )
    metric_payload['insights'] = engine_insights or build_metric_insights(metric_payload)
    if group_index:
        _identify_metric_groups(metric_payload, group_index)
    if pooled_result:
        metric_payload.update(pooled_result)
    return metric_payload


def _freeze_eligible_metrics(eligible_metrics):
    """Share one selection across readiness, exclusions, filtering and result identity."""
    if eligible_metrics is None:
        return None
    return frozenset(name for value in eligible_metrics if (name := str(value).strip()))


def build_group_analysis_payload(
    grouped_df,
    *,
    requested_scope='auto',
    eligible_metrics=None,
    alpha=0.05,
    correction_method='holm',
    posthoc_method='auto',
    include_effect_size_ci=False,
    ci_level=0.95,
    ci_bootstrap_iterations=1000,
    capability_benchmark=1.33,
    simulation_validation_iterations=0,
    simulation_random_seed=42,
    backend='auto',
    enable_rust_in_auto=False,
    distribution_diagnostics=True,
    analysis_level='light',
    alias_db_path=None,
    alias_connection=None,
    distribution_fit_policy=None,
    default_group_label='POPULATION',
    progress_callback=None,
    should_cancel=None,
    cancel_check=None,
    include_chart_payloads=True,
    include_pooled_descriptive_stats=False,
    group_descriptors: tuple[GroupDescriptor, ...] = (),
):
    """Assemble Group Analysis, reusing the supplied connection for alias reads.

    With distribution diagnostics disabled the same descriptive, pooled and
    pairwise results are available without running shape comparisons or risk fits.
    """
    default_group_label = normalize_default_group_label(default_group_label)
    group_index = {group.label: (rank, group.group_id) for rank, group in enumerate(group_descriptors)}
    provenance = {'group_descriptors': group_descriptors} if group_descriptors else {}
    grouped_table = _filter_known_reference_rows(grouped_df)
    eligible_metrics = _freeze_eligible_metrics(eligible_metrics)

    _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
    _emit_progress(progress_callback, 'Preparing Group Analysis...')

    readiness = evaluate_group_analysis_readiness(
        grouped_df,
        requested_scope=requested_scope,
        eligible_metrics=eligible_metrics,
        alias_db_path=alias_db_path,
        alias_connection=alias_connection,
    )
    _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
    reference_count = int(_nunique(_column_values(grouped_table, 'REFERENCE'), dropna=True))
    effective_scope = readiness['effective_scope']
    normalized_level = str(analysis_level or 'light').strip().lower()

    if 'GROUP' in grouped_table.columns:
        grouped_series = normalize_group_labels(
            _column_values(grouped_table, 'GROUP'),
            missing_label=default_group_label,
            normalize_blank=True,
        )
        group_count = int(_nunique(grouped_series, dropna=True))
    else:
        group_count = 0

    distribution_fit_policy = resolve_distribution_fit_policy(distribution_fit_policy)
    options = resolve_group_options(
        alpha=alpha, correction_method=correction_method, posthoc_method=posthoc_method,
        include_effect_size_ci=include_effect_size_ci, ci_level=ci_level,
        ci_bootstrap_iterations=ci_bootstrap_iterations, capability_benchmark=capability_benchmark,
        simulation_validation_iterations=simulation_validation_iterations,
        simulation_random_seed=simulation_random_seed, backend=backend,
        enable_rust_in_auto=enable_rust_in_auto, distribution_diagnostics=distribution_diagnostics,
    )
    result_settings = dict(
        requested_scope=requested_scope, effective_scope=effective_scope, level=normalized_level,
        descriptors=group_descriptors, eligible_metrics=eligible_metrics, fit_policy=distribution_fit_policy,
        options=options,
    )
    if not readiness['runnable']:
        _emit_progress(progress_callback, 'Group Analysis skipped.')
        diagnostics = build_group_analysis_diagnostics_payload(
            effective_scope=effective_scope,
            requested_scope=requested_scope,
            requested_level=normalized_level,
            execution_status='skipped',
            reference_count=reference_count,
            group_count=group_count,
            metric_rows=[],
            skipped_metrics=[],
            warning_summary={'count': 0, 'messages': [], 'skip_reason_counts': {}, 'details': []},
            histogram_skip_summary={'applies': normalized_level == 'standard', 'count': 0, 'reason_counts': {}},
            unmatched_metrics_summary={'count': 0, 'metrics': []},
            skip_reason=readiness['skip_reason'],
        )
        return {
            **provenance,
            'analysis_result': group_result(**result_settings, skip=readiness['skip_reason']['code']),
            'status': 'skipped',
            'analysis_level': normalized_level,
            'readiness': readiness,
            'effective_scope': effective_scope,
            'skip_reason': readiness['skip_reason'],
            'metric_rows': [],
            'diagnostics': diagnostics,
        }

    excluded_rows = []
    working = _normalize_grouped_working_df(
        grouped_table,
        alias_db_path=alias_db_path,
        alias_connection=alias_connection,
        default_group_label=default_group_label,
        excluded_rows=excluded_rows,
    )
    excluded_measurements, excluded_groups = _build_excluded_measurements_summary(
        excluded_rows,
        effective_scope=effective_scope,
        eligible_metrics=eligible_metrics,
    )
    metric_column = '__canonical_metric__'
    reference_column = 'REFERENCE' if 'REFERENCE' in working.columns else None
    spec_columns = {
        'lsl': 'LSL' if 'LSL' in working.columns else None,
        'nominal': 'NOMINAL' if 'NOMINAL' in working.columns else None,
        'usl': 'USL' if 'USL' in working.columns else None,
    }

    metrics = []
    skipped_metrics = []
    metric_frame = working.copy()
    metric_frame[metric_column] = [
        _normalize_text(value)
        for value in _column_values(metric_frame, metric_column)
    ]
    metric_frame = _filter_table(metric_frame, lambda row: bool(row.get(metric_column)))

    if eligible_metrics is not None:
        metric_frame = _filter_table(metric_frame, lambda row: row.get(metric_column) in eligible_metrics)

    group_count = int(_nunique(_column_values(metric_frame, 'GROUP'), dropna=True))
    unmatched_metrics_summary = _build_unmatched_metrics_summary(
        metric_frame,
        metric_column=metric_column,
        reference_column=reference_column,
    )

    grouping_columns = [metric_column]
    if effective_scope == 'multi_reference' and reference_column is not None:
        grouping_columns.append(reference_column)

    result_metrics = []
    distribution_fit_cache = {}
    metric_groups = list(_group_table(metric_frame, grouping_columns, sort=True))
    total_metrics = len(metric_groups)

    for metric_index, (key_tuple, metric_rows_df) in enumerate(metric_groups, start=1):
        _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
        if not isinstance(key_tuple, tuple):
            key_tuple = (key_tuple,)
        metric_name = key_tuple[0]
        reference_value = key_tuple[1] if len(key_tuple) > 1 else None
        metric_identity = normalize_metric_identity(metric_name, reference_value, scope=effective_scope)

        _emit_progress(progress_callback, f'Analyzing metric {metric_index}/{total_metrics}: {metric_identity}')
        _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
        # Presets enforce their own rule count. Keep the full manual comparison family.
        groups = sorted(set(_column_values(metric_rows_df, 'GROUP')))
        if len(groups) < 2:
            skipped_metrics.append({'metric': metric_identity, 'reason': 'insufficient_groups',
                                    'group_count': len(groups), 'groups': groups})
            _emit_progress(progress_callback, f'Skipped metric {metric_index}/{total_metrics}: {metric_identity}')
            continue
        metric_partition = _partition_metric_analysis_inputs(
            metric_rows_df,
            metric_identity=metric_identity,
            effective_scope=effective_scope,
            reference_column=reference_column,
            spec_columns=spec_columns,
            analysis_level=analysis_level,
            **options,
        )
        _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
        if not metric_partition['analysis_policy']['include_metric']:
            skipped_metrics.append({'metric': metric_identity, 'reason': metric_partition['spec_status'].lower(),
                                    'group_count': len(groups), 'groups': groups})
            _emit_progress(progress_callback, f'Skipped metric {metric_index}/{total_metrics}: {metric_identity}')
            continue

        _emit_progress(progress_callback, f'Building descriptive rows {metric_index}/{total_metrics}: {metric_identity}')
        descriptive_stage = _build_metric_descriptive_stage(metric_partition=metric_partition)
        _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
        _emit_progress(progress_callback, f'Building pairwise rows {metric_index}/{total_metrics}: {metric_identity}')
        pairwise_stage = _build_metric_pairwise_stage(
            metric_partition=metric_partition,
            alpha=alpha,
            correction_method=correction_method,
        )
        _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
        distribution_stage = {}
        if distribution_diagnostics:
            _emit_progress(progress_callback, f'Fitting distribution shape {metric_index}/{total_metrics}: {metric_identity}')
            distribution_stage = _build_metric_distribution_stage(
                metric_partition=metric_partition,
                pairwise_stage=pairwise_stage,
                alpha=alpha,
                correction_method=correction_method,
                fit_cache=distribution_fit_cache,
                fit_policy=distribution_fit_policy,
            )
        _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
        _emit_progress(progress_callback, f'Assembling metric payload {metric_index}/{total_metrics}: {metric_identity}')
        pooled_result = (
            _build_pooled_metric_result(
                metric_partition, fit_policy=distribution_fit_policy, fit_cache=distribution_fit_cache,
                distribution_diagnostics=distribution_diagnostics,
            )
            if include_pooled_descriptive_stats else None
        )
        metrics.append(
            _assemble_metric_payload(
                metric_partition=metric_partition,
                descriptive_stage=descriptive_stage,
                pairwise_stage=pairwise_stage,
                distribution_stage=distribution_stage,
                normalized_level=normalized_level,
                include_chart_payloads=include_chart_payloads,
                pooled_result=pooled_result,
                group_index=group_index,
            )
        )
        result_metrics.append(project_group_metric(metric_rows_df, metric_partition, metrics[-1]))
        _emit_progress(progress_callback, f'Completed metric {metric_index}/{total_metrics}: {metric_identity}')

    _check_cancelled(should_cancel=should_cancel, cancel_check=cancel_check)
    warning_summary = _build_warning_summary(
        metrics, skipped_metrics, excluded_measurements, excluded_groups=excluded_groups, group_index=group_index,
    )
    diagnostics = build_group_analysis_diagnostics_payload(
        effective_scope=effective_scope,
        requested_scope=requested_scope,
        requested_level=normalized_level,
        execution_status='ran',
        reference_count=reference_count,
        group_count=group_count,
        metric_rows=metrics,
        skipped_metrics=skipped_metrics,
        warning_summary=warning_summary,
        histogram_skip_summary=_build_histogram_skip_summary(
            analysis_level=normalized_level,
            metric_rows=metrics,
            skipped_metrics=skipped_metrics,
        ),
        unmatched_metrics_summary=unmatched_metrics_summary,
        excluded_measurements=excluded_measurements,
    )

    return {
        **provenance,
        'analysis_result': group_result(
            **result_settings, metrics=result_metrics, skipped=skipped_metrics, excluded=excluded_measurements,
        ),
        'status': 'ready',
        'analysis_level': normalized_level,
        'readiness': readiness,
        'effective_scope': effective_scope,
        'skip_reason': None,
        'metric_rows': metrics,
        'diagnostics': diagnostics,
    }
