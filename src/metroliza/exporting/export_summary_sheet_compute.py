"""Pure computation helpers for summary-sheet export orchestration."""

from __future__ import annotations

from typing import Any

import numpy as np

from metroliza.charts.chart_render_service import (
    ChartSamplingPolicy,
    build_violin_payload_vectorized,
    sample_frame_for_chart,
)
from metroliza.exporting.export_sheet_writer import build_summary_panel_write_plan
from metroliza.exporting.export_summary_composition_service import build_summary_table_composition
from metroliza.exporting.export_summary_sheet_planner import build_summary_image_anchor_plan
from metroliza.exporting.export_summary_utils import (
    build_summary_panel_labels,
    build_trend_plot_payload,
    compute_estimated_tail_metrics,
    compute_measurement_summary,
    compute_normality_status,
    resolve_nominal_and_limits,
)
from metroliza.charts.export_chart_payload_helpers import resolve_summary_annotation_strategy
from metroliza.charts.export_chart_payload_helpers import build_histogram_table_data
from metroliza.shared.stats_utils import is_one_sided_geometric_tolerance, safe_process_capability


def _is_missing_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    try:
        missing = value != value
    except (TypeError, ValueError):
        missing = False
    if isinstance(missing, bool):
        return missing
    module_name = type(value).__module__
    type_name = type(value).__name__
    return module_name.startswith(("pandas", "numpy")) and type_name in {"NAType", "NaTType"}


def _coerce_float(value: Any) -> float:
    if _is_missing_value(value):
        return np.nan
    try:
        return float(value)
    except (TypeError, ValueError):
        return np.nan


def _column_values(table: Any, column_name: str) -> list[Any]:
    getter = getattr(table, "get", None)
    if callable(getter):
        values = getter(column_name)
    elif _has_column(table, column_name):
        values = table[column_name]
    else:
        values = None

    if values is None:
        return []
    tolist = getattr(values, "tolist", None)
    if callable(tolist):
        return list(tolist())
    return list(values)


def _has_column(table: Any, column_name: str) -> bool:
    return column_name in getattr(table, "columns", ())


def _numeric_array(values: Any, *, dropna: bool) -> np.ndarray:
    if values is None:
        return np.asarray([], dtype=float)
    try:
        raw_values = values.to_numpy(copy=False)
    except AttributeError:
        raw_values = values
    except TypeError:
        raw_values = values.to_numpy()

    try:
        numeric = np.asarray(raw_values, dtype=float)
    except (TypeError, ValueError):
        numeric = np.fromiter((_coerce_float(value) for value in raw_values), dtype=float)
    if numeric.ndim != 1:
        numeric = numeric.reshape(-1)
    if dropna:
        numeric = numeric[np.isfinite(numeric)]
    return numeric.astype(float, copy=False)


def _normalize_grouping_value(value: Any) -> str:
    if _is_missing_value(value):
        return ""
    return str(value).strip()


def retrieve_summary_statistics(
    header_group: Any,
    *,
    sql_summary: dict[str, Any] | None,
    nom: float | None,
    usl: float | None,
    lsl: float | None,
) -> dict[str, Any]:
    """Resolve stable summary statistics for a header group.

    Uses the SQL aggregate when complete, otherwise falls back to the existing
    in-memory summary helper.
    """

    meas_values = _numeric_array(_column_values(header_group, 'MEAS'), dropna=True)
    summary_stats = None
    one_sided_mode = bool(is_one_sided_geometric_tolerance(nom, lsl))
    below_lsl_count = 0 if one_sided_mode or lsl is None else int(np.sum(meas_values < lsl))
    above_usl_count = 0 if usl is None else int(np.sum(meas_values > usl))
    observed_nok_count = below_lsl_count + above_usl_count
    if sql_summary is not None:
        sample_size = int(sql_summary.get('sample_size') or 0)
        average_raw = sql_summary.get('average')
        minimum_raw = sql_summary.get('minimum')
        maximum_raw = sql_summary.get('maximum')
        sigma_raw = sql_summary.get('sigma')
        has_complete_sql_summary = (
            sample_size > 0
            and average_raw is not None
            and minimum_raw is not None
            and maximum_raw is not None
        )
        if has_complete_sql_summary:
            average = float(average_raw)
            sigma = float(sigma_raw or 0.0)
            cp, cpk = safe_process_capability(nom, usl, lsl, sigma, average)
            normality = compute_normality_status(
                meas_values,
                one_sided=one_sided_mode,
                location_bound=lsl,
            )
            summary_stats = {
                'minimum': float(minimum_raw),
                'maximum': float(maximum_raw),
                'sigma': sigma,
                'average': average,
                'median': float(np.median(meas_values)) if meas_values.size else np.nan,
                'cp': cp,
                'cpk': cpk,
                'sample_size': sample_size,
                'nok_count': observed_nok_count,
                'nok_pct': (observed_nok_count / sample_size),
                'observed_nok_count': observed_nok_count,
                'observed_nok_below_lsl_count': below_lsl_count,
                'observed_nok_above_usl_count': above_usl_count,
                'observed_nok_pct': (observed_nok_count / sample_size),
                'estimated_nok_pct': None,
                'estimated_nok_ppm': None,
                'estimated_yield_pct': None,
                'normality_status': normality['status'],
                'normality_text': normality['text'],
                'normality_test_name': normality.get('test_name', 'Shapiro'),
                'normality_p_value': normality.get('p_value'),
                'nom': nom,
                'lsl': lsl,
                'usl': usl,
                'spec_type': 'one_sided_upper' if one_sided_mode else 'two_sided',
            }

    if summary_stats is None:
        summary_stats = compute_measurement_summary(header_group, usl=usl, lsl=lsl, nom=nom)

    sample_size = int(summary_stats.get('sample_size') or 0)
    summary_stats['nom'] = nom
    summary_stats['lsl'] = lsl
    summary_stats['usl'] = usl
    summary_stats['spec_type'] = 'one_sided_upper' if one_sided_mode else 'two_sided'
    summary_stats['observed_nok_below_lsl_count'] = below_lsl_count
    summary_stats['observed_nok_above_usl_count'] = above_usl_count
    summary_stats['observed_nok_count'] = observed_nok_count
    summary_stats['nok_count'] = observed_nok_count
    summary_stats['observed_nok_pct'] = (observed_nok_count / sample_size) if sample_size else 0
    summary_stats['nok_pct'] = summary_stats['observed_nok_pct']
    summary_stats.setdefault('normality_test_name', 'Shapiro')
    summary_stats.setdefault('normality_p_value', None)
    summary_stats.setdefault('estimated_nok_pct', None)
    summary_stats.setdefault('estimated_nok_ppm', None)
    summary_stats.setdefault('estimated_yield_pct', None)
    return summary_stats


def normalize_summary_group_frame(header_group: Any, *, grouping_key: str | None = None) -> Any:
    """Return a copy with numeric measurement values normalized once."""

    normalized = header_group.copy()
    normalized['MEAS'] = _numeric_array(_column_values(normalized, 'MEAS'), dropna=False)
    if grouping_key and _has_column(normalized, grouping_key):
        normalized[grouping_key] = [
            _normalize_grouping_value(value)
            for value in _column_values(normalized, grouping_key)
        ]
    return normalized


def resolve_sampling_context(
    header_group: Any,
    *,
    grouping_applied: bool,
    sampling_policy: ChartSamplingPolicy,
    violin_plot_min_samplesize: int,
) -> dict[str, Any]:
    """Build shared sampled frames and typed chart payload inputs.

    Sampling work is cached per chart type while exposing the derived frames and
    typed payload structures needed by downstream render helpers.
    """

    distribution_key = 'GROUP' if grouping_applied else 'SAMPLE_NUMBER'
    scatter_key = 'SAMPLE_NUMBER'
    sampled_frames = {}
    for chart_type in ('distribution', 'iqr', 'histogram', 'trend'):
        sampled_frames[chart_type] = sample_frame_for_chart(
            header_group,
            chart_type,
            sampling_policy,
            grouping_key=distribution_key if grouping_applied and chart_type in {'distribution', 'iqr'} else None,
        )

    violin_grouping_key = distribution_key if grouping_applied else '__all_measurements__'
    distribution_labels, distribution_values, can_render_violin = build_violin_payload_vectorized(
        sampled_frames['distribution'],
        violin_grouping_key,
        violin_plot_min_samplesize,
    )
    iqr_labels, iqr_values, _ = build_violin_payload_vectorized(
        sampled_frames['iqr'],
        violin_grouping_key,
        violin_plot_min_samplesize,
    )

    return {
        'distribution_key': distribution_key,
        'scatter_key': scatter_key,
        'sampled_frames': sampled_frames,
        'distribution_payload': {
            'labels': distribution_labels,
            'values': distribution_values,
            'can_render_violin': can_render_violin,
        },
        'iqr_payload': {
            'labels': iqr_labels,
            'values': iqr_values,
        },
        'histogram_payload': {
            'measurements': _numeric_array(_column_values(sampled_frames['histogram'], 'MEAS'), dropna=True),
            'sampled_group': sampled_frames['histogram'],
        },
        'trend_payload': {
            'sampled_group': sampled_frames['trend'],
            'payload': build_trend_plot_payload(
                sampled_frames['trend'],
                grouping_active=False,
                label_column='SAMPLE_NUMBER',
            ),
        },
    }


def prepare_summary_chart_payloads(
    *,
    header: str,
    grouping_applied: bool,
    sampling_context: dict[str, Any],
    summary_stats: dict[str, Any],
) -> dict[str, Any]:
    """Prepare pure chart payload metadata for the summary sheet."""

    distribution_payload = dict(sampling_context['distribution_payload'])
    iqr_payload = dict(sampling_context['iqr_payload'])

    if grouping_applied:
        distribution_counts = compute_group_sample_counts(
            sampling_context['sampled_frames']['distribution'],
            sampling_context['distribution_key'],
        )
        iqr_counts = compute_group_sample_counts(
            sampling_context['sampled_frames']['iqr'],
            sampling_context['distribution_key'],
        )
        distribution_payload['labels'] = append_group_sample_counts(distribution_payload['labels'], distribution_counts)
        iqr_payload['labels'] = append_group_sample_counts(iqr_payload['labels'], iqr_counts)

    distribution_labels = build_summary_panel_labels(
        distribution_payload.get('labels') or [],
        grouping_active=grouping_applied,
    )
    iqr_labels = build_summary_panel_labels(
        iqr_payload.get('labels') or [],
        grouping_active=grouping_applied,
    )

    distribution_title = header if distribution_payload['can_render_violin'] else f"{header} (means)"
    summary_point_count = len(distribution_labels)
    annotation_strategy = resolve_summary_annotation_strategy(x_point_count=summary_point_count)

    histogram_table_payload = build_histogram_table_data(summary_stats)
    summary_table_composition = build_summary_table_composition(summary_stats, histogram_table_payload)

    return {
        'distribution': {
            **distribution_payload,
            'labels': distribution_labels,
            'title': distribution_title,
        },
        'iqr': {
            **iqr_payload,
            'labels': iqr_labels,
        },
        'trend': sampling_context['trend_payload']['payload'],
        'histogram': {
            **sampling_context['histogram_payload'],
            'histogram_table_payload': histogram_table_payload,
        },
        'composition': summary_table_composition,
        'annotation_strategy': annotation_strategy,
    }


def finalize_histogram_summary_payload(
    summary_stats: dict[str, Any],
    distribution_fit_result: dict[str, Any],
    *,
    lsl: float | None,
    usl: float | None,
) -> dict[str, Any]:
    """Return a copy of summary stats enriched with modeled tail metrics."""

    updated_summary_stats = dict(summary_stats)
    updated_summary_stats.update(compute_estimated_tail_metrics(
        distribution_fit_result, lsl=lsl, usl=usl, sample_size=summary_stats.get('sample_size'),
    ))
    histogram_table_payload = build_histogram_table_data(updated_summary_stats)
    summary_table_composition = build_summary_table_composition(updated_summary_stats, histogram_table_payload)
    return {
        'summary_stats': updated_summary_stats,
        'histogram_table_payload': histogram_table_payload,
        'summary_table_composition': summary_table_composition,
    }


def build_summary_worksheet_plan(*, header: str, col: int, panel_subtitle: str) -> dict[str, Any]:
    """Return stable worksheet write metadata for one summary header panel."""

    anchors = build_summary_image_anchor_plan(col)
    panel_plan = build_summary_panel_write_plan(anchors, header)
    return {
        'summary_anchors': anchors,
        'panel_plan': panel_plan,
        'header_cell': panel_plan['header_cell'],
        'subtitle_value': panel_subtitle,
        'image_slots': panel_plan['image_slots'],
    }


_METADATA_SUBTITLE_SEPARATOR = " \u2022 "


def _truncate_metadata_subtitle_value(value: object, *, max_length: int = 34) -> str:
    text = str(value or "").strip()
    if len(text) <= max_length:
        return text
    return text[: max_length - 3].rstrip() + "..."


def build_summary_panel_metadata_subtitle(
    panel_subtitle: object,
    metadata_rows: list[dict[str, object]] | None,
) -> str:
    """Append high-signal report metadata to the compact summary-sheet subtitle."""

    base_text = str(panel_subtitle or "").strip()
    row_by_label = {
        str(row.get("label") or "").strip(): str(row.get("value") or "").strip()
        for row in (metadata_rows or [])
        if isinstance(row, dict)
    }
    segments: list[str] = []
    for label in ("Part", "Revision", "Template", "Operator"):
        value = row_by_label.get(label)
        if value:
            display_label = "Rev" if label == "Revision" else label
            segments.append(f"{display_label}: {_truncate_metadata_subtitle_value(value)}")
        if len(segments) >= 3:
            break

    metadata_text = _METADATA_SUBTITLE_SEPARATOR.join(segments)
    if base_text and metadata_text:
        return f"{base_text}{_METADATA_SUBTITLE_SEPARATOR}{metadata_text}"
    return base_text or metadata_text


def compute_group_sample_counts(sampled_group: Any, grouping_key: str) -> dict[str, int]:
    if sampled_group is None or sampled_group.empty:
        return {}
    if not _has_column(sampled_group, grouping_key) or not _has_column(sampled_group, 'MEAS'):
        return {}

    grouped_counts: dict[str, int] = {}
    for group_value, measurement in zip(
        _column_values(sampled_group, grouping_key),
        _column_values(sampled_group, 'MEAS'),
    ):
        if _is_missing_value(group_value) or not np.isfinite(_coerce_float(measurement)):
            continue
        label = str(group_value)
        grouped_counts[label] = grouped_counts.get(label, 0) + 1
    return grouped_counts


def append_group_sample_counts(labels: list[str], sample_counts: dict[str, int]) -> list[str]:
    if not labels:
        return []
    return [f"{str(label)} (n={int(sample_counts.get(str(label), 0))})" for label in labels]


def resolve_summary_stages(
    header_group: Any,
    *,
    sql_summary: dict[str, Any] | None,
    grouping_applied: bool,
    density_mode: str,
    violin_plot_min_samplesize: int,
    header: str,
    col: int,
    metadata_rows: list[dict[str, object]] | None = None,
) -> dict[str, Any]:
    """Compute all pure summary planning stages in one contract-friendly payload."""

    limits = resolve_nominal_and_limits(header_group)
    normalized_group = normalize_summary_group_frame(
        header_group,
        grouping_key='GROUP' if grouping_applied else 'SAMPLE_NUMBER',
    )
    summary_stats = retrieve_summary_statistics(
        normalized_group,
        sql_summary=sql_summary,
        nom=limits['nom'],
        usl=limits['usl'],
        lsl=limits['lsl'],
    )
    from metroliza.charts.chart_render_service import resolve_chart_sampling_policy

    sampling_context = resolve_sampling_context(
        normalized_group,
        grouping_applied=grouping_applied,
        sampling_policy=resolve_chart_sampling_policy(density_mode=density_mode),
        violin_plot_min_samplesize=violin_plot_min_samplesize,
    )
    chart_payloads = prepare_summary_chart_payloads(
        header=header,
        grouping_applied=grouping_applied,
        sampling_context=sampling_context,
        summary_stats=summary_stats,
    )
    worksheet_plan = build_summary_worksheet_plan(
        header=header,
        col=col,
        panel_subtitle=build_summary_panel_metadata_subtitle(
            chart_payloads['composition']['panel_subtitle'],
            metadata_rows,
        ),
    )
    return {
        'limits': limits,
        'summary_stats': summary_stats,
        'normalized_group': normalized_group,
        'sampling_context': sampling_context,
        'chart_payloads': chart_payloads,
        'worksheet_plan': worksheet_plan,
    }
