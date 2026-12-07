"""Prepare selected Reports measurements and compute Group Analysis without Qt."""

from dataclasses import dataclass

from metroliza.analytics.row_table import RowTable
from metroliza.exporting.export_grouping_utils import apply_group_assignments, get_default_group_label
from metroliza.exporting.export_query_service import ensure_sample_number_column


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
    """One desktop comparison and whether its full evidence is in the workbook."""

    text: str
    workbook_has_group_analysis: bool


def _preview_label(value, limit=72):
    value = str(value or "Unavailable")
    snippet = value[:limit].replace("\r", "↵").replace("\n", "↵")
    return snippet + ("…" if len(value) > limit else "")


def _preview_group(pair, label, count):
    sample_size = pair.get(count)
    return f"{_preview_label(pair.get(label))} (N={sample_size if sample_size is not None else 'unavailable'})"


def project_report_group_analysis_preview(payload, *, workbook_has_group_analysis):
    """Select the first existing comparison in the published Group Analysis order."""
    for metric in payload.get("metric_rows", ()):
        pairs = metric.get("pairwise_rows")
        if not pairs:
            continue
        pair = pairs[0]
        group_a = _preview_group(pair, "group_a", "n_a")
        group_b = _preview_group(pair, "group_b", "n_b")
        warning = pair.get("flags")
        outcome = _preview_label(pair.get("difference_label"))
        if warning and warning != "none":
            outcome = f"{outcome} · {_preview_label(warning)}"
        characteristic = _preview_label(metric.get("metric"))
        text = f"Group Analysis preview · one pair\n{characteristic}\n{group_a} vs {group_b}\n{outcome}"
        return ReportGroupAnalysisPreview(text, workbook_has_group_analysis)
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
            'warning_summary': {'count': 1, 'messages': [message]},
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


def analyze_report_groups(
    prepared: ReportGroupAnalysisInput, *, alias_db_path=None, alias_connection=None,
    group_descriptors=(), progress_callback=None, should_cancel=None,
) -> tuple[dict, list[str]]:
    """Build the existing analysis payload and the Reports scope warnings."""
    if prepared.has_unmatched_assignments:
        payload = _unmatched_assignments_payload(prepared.analysis_level, prepared.requested_scope)
        return payload, [payload['skip_reason']['message']]

    from metroliza.analytics.group_analysis_service import (
        LARGE_EXPORT_DISTRIBUTION_FIT_POLICY,
        build_group_analysis_payload,
    )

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
    warnings = []
    if not payload.get('metric_rows'):
        warnings.append(
            'Group Analysis has no metric with measurements from two groups '
            'in the selected reference scope; review group assignments.'
        )
    if prepared.has_missing_reference:
        warnings.append(
            'Reports without a reference remain in measurement charts, but '
            'reference-specific Group Analysis cannot compare them; complete '
            'reference metadata to include those reports in grouped comparisons.'
        )
    if warnings:
        warning_summary = payload.setdefault('diagnostics', {}).setdefault(
            'warning_summary', {'count': 0, 'messages': []}
        )
        warning_summary['messages'] = [*warning_summary.get('messages', []), *warnings]
        warning_summary['count'] = len(warning_summary['messages'])
    return payload, warnings
