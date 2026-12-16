"""Versioned, presentation-independent Group Analysis projection for Reports."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
import json
import marshal
from operator import itemgetter
from typing import Any, Literal, TypedDict

from metroliza.analytics.grouping_labels import GroupDescriptor
from metroliza.analytics.row_table import RowTable

from metroliza.shared.numeric_coercion import coerce_finite_float as _number


class AnalysisIssue(TypedDict):
    code: str
    severity: Literal['info', 'warning', 'error']
    recovery: str


class AssumptionCheck(TypedDict):
    status: str
    p_value: float | None
    passed: bool | None


class GroupStatistics(TypedDict):
    key: str
    label: str
    n: int
    mean: float | None
    std: float | None
    median: float | None
    normality: AssumptionCheck
    issues: list[AnalysisIssue]


class PairComparison(TypedDict):
    group_a: str
    group_b: str
    n_a: int
    n_b: int
    delta_mean: float | None
    test_used: str | None
    method_family: str | None
    p_value: float | None
    adjusted_p_value: float | None
    effect_type: str | None
    effect_size: float | None
    issues: list[AnalysisIssue]


class OmnibusComparison(TypedDict):
    test: str | None
    p_value: float | None
    effect_type: str | None
    effect_size: float | None
    issues: list[AnalysisIssue]


class GroupMetricResult(TypedDict):
    metric: str
    reference: str | None
    spec_status: str
    backend: str | None
    input_digest: str
    selection_mode: str | None
    variance_test: str | None
    variance: AssumptionCheck
    omnibus: OmnibusComparison
    issues: list[AnalysisIssue]
    groups: list[GroupStatistics]
    pairs: list[PairComparison]


class GroupAnalysisConfiguration(TypedDict):
    method: str
    method_version: int
    engine_version: str
    requested_scope: str
    effective_scope: str | None
    analysis_level: str
    groups: list[dict[str, str]]
    eligible_metrics: list[str] | None
    fit_policy: dict[str, str | int | None]
    options: dict[str, str | int | float | bool] | None


class SkippedMetric(TypedDict):
    metric: str
    group_count: int
    issues: list[AnalysisIssue]


class ExcludedMeasurements(TypedDict):
    count: int
    by_metric: dict[str, dict[str, int]]


class GroupAnalysisResult(TypedDict):
    schema_version: int
    configuration: GroupAnalysisConfiguration
    configuration_id: str
    status: Literal['ready', 'skipped']
    issues: list[AnalysisIssue]
    excluded_measurements: ExcludedMeasurements
    skipped_metrics: list[SkippedMetric]
    metrics: list[GroupMetricResult]


_RECOVERY = {
    'skipped_n_lt_3': 'at_least_3_per_group',
    'insufficient_n': 'at_least_2_per_group',
    'contains_group_with_n_lt_2': 'at_least_2_per_group',
    'reports_missing_reference': 'complete_reference',
    'missing_reference_metadata': 'complete_reference',
    'grouping_not_applied': 'review_grouping',
    'insufficient_groups': 'review_grouping',
    'no_comparable_metrics': 'review_grouping',
}


_ERROR_CODES = frozenset({'test_error', 'posthoc_error'})
_REASON_CODES = _RECOVERY.keys() | _ERROR_CODES | {
    'forced_single_reference_scope_mismatch', 'forced_multi_reference_scope_mismatch',
    'missing_numeric_meas', 'no_eligible_metrics', 'invalid_spec', 'nom_mismatch', 'limit_mismatch',
    'ci_unavailable_n_lt_25', 'ci_approximate_n_lt_100', 'small_n', 'zero_variance',
    'constant_values', 'constant_distribution', 'contains_constant_group', 'empty_after_nan_drop',
    'normaltest_rejected', 'high_skew', 'high_kurtosis', 'one_sided_spec', 'test_returned_nan',
    'simulation_low_iterations', 'input_length_mismatch', 'fewer_than_two_non_empty_groups',
    'games_howell_unavailable', 'games_howell_df_unavailable', 'games_howell_manual_fallback',
    'dunn_unavailable', 'unavailable', 'not_checked', 'failed', 'skipped_constant',
}


def _reason_code(warning: object) -> str:
    text = str(warning)
    # Only the two engine error codes have a detail suffix. A metric name can
    # itself be a valid code, so never interpret arbitrary "name: ..." text.
    prefix, separator, detail = text.partition(':')
    if separator and prefix in _ERROR_CODES and not detail.startswith(' removed '):
        return prefix
    return text if text in _REASON_CODES else 'engine_warning'


def _analysis_issue(code: str) -> AnalysisIssue:
    severity: Literal['info', 'warning', 'error'] = 'warning'
    if code == 'skipped_n_lt_3':
        severity = 'info'
    elif code in ('test_error', 'posthoc_error', 'input_length_mismatch'):
        severity = 'error'
    return AnalysisIssue(code=code, severity=severity, recovery=_RECOVERY.get(code, 'review_inputs'))


def analysis_issues(warnings: Iterable[object]) -> list[AnalysisIssue]:
    return [_analysis_issue(code) for code in sorted({_reason_code(w) for w in warnings if w})]


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')


DEFAULT_DISTRIBUTION_FIT_POLICY = {
    'mode': 'always',
    'max_fit_samples_per_metric': None,
}


def resolve_distribution_fit_policy(policy=None):
    resolved = dict(DEFAULT_DISTRIBUTION_FIT_POLICY)
    if policy:
        resolved.update(policy)
    resolved['mode'] = str(resolved.get('mode') or 'always').strip().lower()
    max_fit_samples = resolved.get('max_fit_samples_per_metric')
    resolved['max_fit_samples_per_metric'] = int(max_fit_samples) if max_fit_samples not in {None, ''} else None
    return resolved


def group_result(
    *,
    requested_scope: str,
    effective_scope: str | None,
    level: str,
    descriptors: Sequence[GroupDescriptor],
    fit_policy: Mapping[str, str | int | None],
    options: dict[str, str | int | float | bool] | None,
    eligible_metrics: Iterable[str] | None = None,
    skip: str | None = None,
    metrics: list[GroupMetricResult] | None = None,
    skipped: Iterable[Mapping[str, Any]] = (),
    excluded: ExcludedMeasurements | None = None,
) -> GroupAnalysisResult:
    """Bind the effective method separately from data, presentation and execution evidence."""
    from hexafe_groupstats import __version__ as engine_version

    configuration: GroupAnalysisConfiguration = {
        'method': 'reports.group_analysis', 'method_version': 1, 'engine_version': engine_version,
        'requested_scope': str(requested_scope or 'auto').strip().lower(),
        'effective_scope': effective_scope, 'analysis_level': level,
        'groups': [{'id': d.group_id, 'role': d.role} for d in descriptors],
        'eligible_metrics': None if eligible_metrics is None else sorted(set(eligible_metrics)),
        'fit_policy': {k: fit_policy[k] for k in ('mode', 'max_fit_samples_per_metric')},
        'options': options.copy() if options is not None else None,
    }
    return GroupAnalysisResult(
        schema_version=1, configuration=configuration, configuration_id=sha256(_canonical_json(configuration)).hexdigest(),
        status='skipped' if skip else 'ready', issues=analysis_issues([skip]),
        excluded_measurements={
            'count': excluded['count'] if excluded else 0,
            'by_metric': {k: counts.copy() for k, counts in excluded['by_metric'].items()} if excluded else {},
        },
        skipped_metrics=[
            {'metric': m['metric'], 'group_count': m['group_count'], 'issues': analysis_issues([m['reason']])}
            for m in skipped
        ],
        metrics=metrics or [],
    )


_INPUT_FIELDS = (
    'REPORT_ID', 'MEASUREMENT_ID', 'PARSER_ID', 'REFERENCE', 'SAMPLE_NUMBER',
    'HEADER', 'AX', 'ROW_ORDER', 'SOURCE_IDENTITY', 'SOURCE_UNIT', 'MEAS', 'LSL', 'NOMINAL', 'USL',
)
_DIGEST_BATCH_SIZE = 256


def _digest_batch(batch: list[tuple[Any, ...]]) -> bytes:
    # Format 2 encodes scalar types and lengths without object-reference
    # tracking. These local digest bytes are never stored or deserialized.
    try:
        return marshal.dumps(batch, 2)
    except ValueError:
        # Non-SQL callers can supply e.g. Decimal sample numbers. Keep the
        # legacy text conversion for these without reformatting SQLite rows.
        scalar_types = (str, bytes, int, float, bool, type(None))
        return marshal.dumps([
            tuple(value if type(value) in scalar_types else str(value) for value in row)
            for row in batch
        ], 2)


def _input_digest(rows: RowTable, keys: Mapping[str, str], metric: str, spec_status: str) -> str:
    """Bind the metric and ordered occurrences in bounded batches of normalized tuples."""
    indexes = {name: index for index, name in enumerate(rows.columns)}
    fields = tuple(name for name in _INPUT_FIELDS if name in indexes)
    digest = sha256(_canonical_json([metric, spec_status, fields]))
    pick = itemgetter(indexes['GROUP'], *(indexes[name] for name in fields))
    resolve_keys = any(label != key for label, key in keys.items())
    for start in range(0, len(rows), _DIGEST_BATCH_SIZE):
        batch = list(map(pick, rows.rows[start:start + _DIGEST_BATCH_SIZE]))
        if resolve_keys:
            batch = [(keys[row[0]], *row[1:]) for row in batch]
        digest.update(_digest_batch(batch))
    return digest.hexdigest()


def _check(check: object) -> AssumptionCheck:
    p = _number(getattr(check, 'p_value', None))
    status = getattr(check, 'status', 'unavailable')
    passed = getattr(check, 'passed', {'passed': True, 'failed': False}.get(status))
    return AssumptionCheck(status=status, p_value=p, passed=None if p is None or passed is None else bool(passed))


def _statistics(
    descriptive: Iterable[Mapping[str, Any]], engine: object, assumptions: object,
) -> list[GroupStatistics]:
    raw = {s.group: s for s in getattr(engine, 'descriptive_stats', ())}
    checks = {c.group: c for c in getattr(assumptions, 'normality', ())}
    output = []
    for row in descriptive:
        label = row['group']
        stats = raw.get(label)
        check = _check(checks.get(label))
        warnings = list(row.get('warnings') or ())
        if check['status'] != 'ok':
            warnings.append(check['status'])
        output.append(GroupStatistics(
            key=row.get('group_id', label), label=label, n=int(row['n']),
            mean=_number(getattr(stats, 'mean', row.get('mean'))),
            std=_number(getattr(stats, 'std', row.get('std'))),
            median=_number(getattr(stats, 'median', row.get('median'))),
            normality=check, issues=analysis_issues(warnings),
        ))
    return output


def _comparison(row: Mapping[str, Any], groups: Mapping[str, GroupStatistics]) -> PairComparison:
    a, b = groups[row['group_a']], groups[row['group_b']]
    warnings = list(row.get('warnings') or ())
    if row.get('test_used') == 'insufficient_n':
        warnings.append('insufficient_n')
    return PairComparison(
        group_a=a['key'], group_b=b['key'], n_a=a['n'], n_b=b['n'],
        delta_mean=_number(row.get('delta_mean')), test_used=row.get('test_used'),
        method_family=row.get('method_family'), p_value=_number(row.get('p_value')),
        adjusted_p_value=_number(row.get('adjusted_p_value')), effect_type=row.get('effect_type'),
        effect_size=_number(row.get('effect_size')), issues=analysis_issues(warnings),
    )


def project_group_metric(
    rows: RowTable, partition: Mapping[str, Any], metric: Mapping[str, Any],
) -> GroupMetricResult:
    """Use actual engine checks and unrounded estimates, before any renderer formatting."""
    package = partition['package_analysis']
    engine = package.get('result')
    assumptions = getattr(engine, 'assumptions', None)
    variance = getattr(assumptions, 'variance_homogeneity', None)
    groups = _statistics(metric['descriptive_stats'], engine, assumptions)
    by_label = {g['label']: g for g in groups}
    ranks = {g['key']: i for i, g in enumerate(groups)}
    pairs = []
    if partition['analysis_policy']['allow_pairwise']:
        pairs = [_comparison(p, by_label) for p in package['pairwise_rows']]
        pairs.sort(key=lambda p: sorted((ranks[p['group_a']], ranks[p['group_b']])))
    omnibus = package.get('omnibus') or {}
    # The rendering payload omits a shared reference from single-reference labels.
    reference = next(rows.iter_rows(as_dict=True))['REFERENCE']
    return GroupMetricResult(
        metric=metric['metric'], reference=str(reference).strip(), spec_status=metric['spec_status'],
        backend=metric['backend_used'],
        input_digest=_input_digest(rows, {g['label']: g['key'] for g in groups}, metric['metric'], metric['spec_status']),
        selection_mode=getattr(getattr(assumptions, 'selection_mode', None), 'value', None),
        variance_test=getattr(variance, 'test', None), variance=_check(variance),
        omnibus={
            'test': omnibus.get('test_name'), 'p_value': _number(omnibus.get('p_value')),
            'effect_size': _number(omnibus.get('effect_size')), 'effect_type': omnibus.get('effect_type'),
            'issues': analysis_issues(omnibus.get('warnings') or ()),
        },
        issues=analysis_issues(metric['warnings']), groups=groups, pairs=pairs,
    )
