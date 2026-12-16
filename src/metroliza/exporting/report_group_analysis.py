"""Prepare selected Reports measurements and compute Group Analysis without Qt."""

from dataclasses import dataclass

from metroliza.analytics.row_table import RowTable
from metroliza.exporting.export_grouping_utils import apply_group_assignments, get_default_group_label
from metroliza.exporting.export_query_service import ensure_sample_number_column
from metroliza.shared.pairwise_interval import format_pairwise_effect_size_interval


_PREVIEW_LABEL_LIMIT = 80  # Keep the full label length supported by Reports grouping presets.


@dataclass(frozen=True, slots=True)
class ReportGroupAnalysisInput:
    """The selected rows after matching report-group assignments."""

    measurements: RowTable
    requested_scope: str
    analysis_level: str
    default_group_label: str
    duplicate_assignment_keys: list[str] | None
    has_unmatched_assignments: bool
    has_missing_reference: bool


@dataclass(frozen=True, slots=True)
class ReportGroupAnalysisPreview:
    """One desktop comparison and the worksheet containing its evidence, if any."""

    text: str
    workbook_sheet_name: str | None


@dataclass(frozen=True, slots=True)
class ReportGroupAnalysisRows:
    """Desktop rows for one characteristic, in the order supplied by the analysis."""

    metric: str
    groups: tuple[dict, ...]
    pooled: dict | None
    pairs: tuple[dict, ...]


def iter_report_group_analysis_rows(payload):
    """Project one characteristic at a time without rerunning tests or rounding numbers."""
    for metric in payload.get('metric_rows', ()):
        yield ReportGroupAnalysisRows(
            metric=metric.get('metric'),
            groups=tuple(metric.get('descriptive_stats') or ()),
            pooled=metric.get('pooled_descriptive_stats'),
            pairs=tuple(
                {**pair, 'effect_size_ci': format_pairwise_effect_size_interval(pair)}
                for pair in metric.get('pairwise_rows') or ()
            ),
        )


@dataclass(frozen=True, slots=True)
class ReportGroupAnalysisDiagnostic:
    """A stable Reports analysis code with display copy and optional domain context."""

    code: str
    message: str
    context: tuple[tuple[str, str | int], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, 'context', tuple(
            (key, value if type(value) is int else str(value)) for key, value in self.context
        ))


@dataclass(frozen=True, slots=True)
class ReportGroupAnalysisResult:
    """The rendering payload, its Reports-level warnings, and any reason analysis skipped."""

    payload: dict
    warnings: tuple[ReportGroupAnalysisDiagnostic, ...]
    skip: ReportGroupAnalysisDiagnostic | None = None

    @property
    def diagnostics(self) -> tuple[ReportGroupAnalysisDiagnostic, ...]:
        """Include a skip reason once, even when it also serves as a warning."""
        if self.skip is not None and self.skip not in self.warnings:
            return (self.skip, *self.warnings)
        return self.warnings

    @property
    def warning_messages(self) -> list[str]:
        """Project the existing warning text in its original order."""
        return [warning.message for warning in self.warnings]


def _preview_label(value):
    text = str(value or "Unavailable")
    if len(text) > _PREVIEW_LABEL_LIMIT:
        prefix = (_PREVIEW_LABEL_LIMIT - 1) // 2
        suffix = _PREVIEW_LABEL_LIMIT - prefix - 1
        text = f"{text[:prefix]}…{text[-suffix:]}"
    return text.replace("\r", "↵").replace("\n", "↵")


def _preview_group(label, sample_size):
    return f"{label} (N={sample_size if sample_size is not None else 'unavailable'})"


def _preview_outcome(pair):
    status = pair.get("difference_label")
    if pair.get("adjusted_p_value") is None:
        takeaway = pair.get("takeaway") or "Comparison unresolved"
        status = takeaway.partition(". ")[0].rstrip(".")
    outcome = _preview_label(status)
    warning = pair.get("flags")
    return f"{outcome} · {_preview_label(warning)}" if warning and warning != "none" else outcome


def project_report_group_analysis_preview(payload, *, workbook_sheet_name):
    """Show the first comparison if each displayed group is unambiguous in its characteristic."""
    for metric in iter_report_group_analysis_rows(payload):
        if not metric.pairs:
            continue
        pair = metric.pairs[0]
        pair_names = (pair.get("group_a"), pair.get("group_b"))
        label_a, label_b = map(_preview_label, pair_names)
        if label_a == label_b or any(
            _preview_label(row["group"]) in (label_a, label_b)
            for row in metric.groups
            if row["group"] not in pair_names
        ):
            return None
        group_a = _preview_group(label_a, pair.get("n_a"))
        group_b = _preview_group(label_b, pair.get("n_b"))
        outcome = _preview_outcome(pair)
        characteristic = _preview_label(metric.metric)
        evidence = [_preview_label(pair.get('test_used'))]
        for label, key in (('Delta mean', 'delta_mean'), ('Adj p', 'adjusted_p_value'), ('Effect size', 'effect_size')):
            if pair.get(key) is not None:
                evidence.append(f'{label} {pair[key]}')
        text = (f"Group Analysis preview · one pair\n{characteristic}\n{group_a} vs {group_b}\n"
                f"{' · '.join(evidence)}\n{outcome}")
        return ReportGroupAnalysisPreview(text, workbook_sheet_name)
    return None


def _unmatched_assignments_payload(mode, requested_scope):
    message = (
        'Group Analysis skipped: grouping assignments could not be matched '
        'to the exported measurement rows.'
    )
    reason = {'code': 'grouping_not_applied', 'message': message}
    return {
        'status': 'skipped',
        'analysis_level': mode,
        'effective_scope': requested_scope,
        'skip_reason': reason,
        'readiness': {'ready': False, 'skip_reason': reason.copy()},
        'diagnostics': {
            'metric_count': 0,
            'group_count': 0,
            'reference_count': 0,
            'warning_summary': {'count': 0, 'messages': [], 'details': []},
        },
        'metric_rows': [],
    }


def prepare_report_group_analysis(
    measurements, assignments, *, analysis_level: str, requested_scope: str,
) -> ReportGroupAnalysisInput:
    """Align report assignments with the already selected measurement rows."""
    if 'SAMPLE_NUMBER' not in measurements.columns:
        measurements = ensure_sample_number_column(measurements)
    default_group_label = get_default_group_label(assignments)
    grouped, applied, merge_keys, duplicate_count = apply_group_assignments(
        measurements,
        assignments,
        group_analysis_mode=True,
        fallback_group_label=default_group_label,
    )
    has_unmatched_assignments = assignments is not None and not applied
    return ReportGroupAnalysisInput(
        measurements=grouped,
        requested_scope=requested_scope,
        analysis_level=analysis_level,
        default_group_label=default_group_label,
        duplicate_assignment_keys=merge_keys if applied and duplicate_count else None,
        has_unmatched_assignments=has_unmatched_assignments,
        has_missing_reference=not has_unmatched_assignments and (
            'REFERENCE' not in grouped.columns or any(
                value is None or (isinstance(value, str) and not value.strip()) for value in grouped['REFERENCE']
            )
        ),
    )


def _append_report_warnings(payload, prepared, warnings, group_descriptors, alias_db_path, alias_connection):
    from metroliza.analytics.group_analysis_service import report_warning_scopes

    summary = payload.setdefault('diagnostics', {}).setdefault('warning_summary', {'count': 0, 'messages': []})
    for warning in warnings:
        scopes = report_warning_scopes(
            prepared.measurements, code=warning.code, effective_scope=payload.get('effective_scope'),
            default_group_label=prepared.default_group_label, group_descriptors=group_descriptors,
            alias_db_path=alias_db_path, alias_connection=alias_connection,
        )
        summary.setdefault('details', []).append({'code': warning.code, 'message': warning.message, 'scopes': scopes})
        summary.setdefault('messages', []).append(warning.message)
        # Skipped metrics are counted independently of the legacy messages.
        summary['count'] = int(summary.get('count') or 0) + 1


def run_report_group_analysis(
    prepared: ReportGroupAnalysisInput, *, alias_db_path=None, alias_connection=None,
    group_descriptors=(), progress_callback=None, should_cancel=None,
) -> ReportGroupAnalysisResult:
    """Build the analysis payload and expose Reports warnings and skips as diagnostics."""
    from metroliza.analytics.group_analysis_service import (
        LARGE_EXPORT_DISTRIBUTION_FIT_POLICY,
        analysis_issues,
        build_group_analysis_payload,
        group_result,
    )

    if prepared.has_unmatched_assignments:
        payload = _unmatched_assignments_payload(prepared.analysis_level, prepared.requested_scope)
        reason = payload['skip_reason']
        payload['analysis_result'] = group_result(
            requested_scope=prepared.requested_scope, effective_scope=None, level=prepared.analysis_level,
            descriptors=group_descriptors, fit_policy=LARGE_EXPORT_DISTRIBUTION_FIT_POLICY,
            options=None, skip=reason['code'],
        )
        skip = ReportGroupAnalysisDiagnostic(
            reason['code'], reason['message'], (('requested_scope', prepared.requested_scope),),
        )
        _append_report_warnings(payload, prepared, (skip,), group_descriptors, alias_db_path, alias_connection)
        return ReportGroupAnalysisResult(payload, (skip,), skip)

    payload = build_group_analysis_payload(
        prepared.measurements,
        requested_scope=prepared.requested_scope,
        analysis_level=prepared.analysis_level,
        alias_db_path=alias_db_path,
        alias_connection=alias_connection,
        default_group_label=prepared.default_group_label,
        distribution_fit_policy=LARGE_EXPORT_DISTRIBUTION_FIT_POLICY,
        progress_callback=progress_callback,
        should_cancel=should_cancel,
        include_chart_payloads=(prepared.analysis_level == 'standard'),
        include_pooled_descriptive_stats=True,
        group_descriptors=group_descriptors,
    )
    scope_context = (('requested_scope', prepared.requested_scope),)
    warnings = []
    if not payload.get('metric_rows'):
        warnings.append(ReportGroupAnalysisDiagnostic(
            'no_comparable_metrics',
            'Group Analysis has no metric with measurements from two groups '
            'in the selected reference scope; review group assignments.',
            scope_context,
        ))
    if prepared.has_missing_reference:
        warnings.append(ReportGroupAnalysisDiagnostic(
            'reports_missing_reference',
            'Reports without a reference remain in measurement charts, but '
            'reference-specific Group Analysis cannot compare them; complete '
            'reference metadata to include those reports in grouped comparisons.',
            scope_context,
        ))
    reason = payload.get('skip_reason')
    skip = ReportGroupAnalysisDiagnostic(
        reason['code'], reason['message'], tuple(reason['diagnostics'].items()),
    ) if reason else None
    result = ReportGroupAnalysisResult(payload, tuple(warnings), skip)
    if 'analysis_result' in payload:
        payload['analysis_result']['issues'] = analysis_issues(d.code for d in result.diagnostics)
    if warnings:
        _append_report_warnings(payload, prepared, warnings, group_descriptors, alias_db_path, alias_connection)
    return result


def analyze_report_groups(
    prepared: ReportGroupAnalysisInput, *, alias_db_path=None, alias_connection=None,
    group_descriptors=(), progress_callback=None, should_cancel=None,
) -> tuple[dict, list[str]]:
    """Adapt the structured result for callers that still take a list of warning strings."""
    result = run_report_group_analysis(
        prepared, alias_db_path=alias_db_path, alias_connection=alias_connection,
        group_descriptors=group_descriptors, progress_callback=progress_callback, should_cancel=should_cancel,
    )
    return result.payload, result.warning_messages
