"""Prepare selected Reports measurements and compute Group Analysis without Qt."""

from dataclasses import dataclass

from metroliza.analytics.row_table import RowTable
from metroliza.exporting.export_grouping_utils import apply_group_assignments, get_default_group_label
from metroliza.exporting.export_query_service import ensure_sample_number_column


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
    for metric in payload.get("metric_rows", ()):
        pairs = metric.get("pairwise_rows")
        if not pairs:
            continue
        pair = pairs[0]
        pair_names = (pair.get("group_a"), pair.get("group_b"))
        label_a, label_b = map(_preview_label, pair_names)
        if label_a == label_b or any(
            _preview_label(row["group"]) in (label_a, label_b)
            for row in metric.get("descriptive_stats", ())
            if row["group"] not in pair_names
        ):
            return None
        group_a = _preview_group(label_a, pair.get("n_a"))
        group_b = _preview_group(label_b, pair.get("n_b"))
        outcome = _preview_outcome(pair)
        characteristic = _preview_label(metric.get("metric"))
        text = f"Group Analysis preview · one pair\n{characteristic}\n{group_a} vs {group_b}\n{outcome}"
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
        # The count also includes skipped metrics, so add to it rather than recounting the messages.
        warning_summary['count'] = int(warning_summary.get('count') or 0) + len(warnings)
    return payload, warnings
