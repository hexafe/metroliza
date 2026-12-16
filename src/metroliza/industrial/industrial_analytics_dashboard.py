"""Offline Plotly dashboard writer for cached production analytics."""

from __future__ import annotations

import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import heapq
import html
from io import BytesIO
import json
import os
from pathlib import Path
import re
from time import perf_counter
from typing import Any
from collections.abc import Callable

import numpy as np
from metroliza.charts.full_data_violin import full_data_violin
from metroliza.charts.dashboard_navigation import (
    render_back_to_dashboard_start,
    render_section_navigation_css,
    render_section_header,
    render_section_nav,
    unique_html_id,
)
from metroliza.charts.dashboard_html_controls import (
    DASHBOARD_THEME_STORAGE_KEY,
    render_dashboard_control_bar,
    render_dashboard_controls_css,
    render_dashboard_semantic_css,
    render_dashboard_theme_bootstrap_script,
    render_dashboard_theme_runtime_helpers,
    render_dashboard_visual_dialog,
    render_dashboard_visual_runtime_js,
)
from metroliza.charts.dashboard_shell import (
    classify_dashboard_diagnostics,
    clean_dashboard_copy,
    dashboard_key_takeaway_rows,
    humanize_dashboard_reason_code,
    render_dashboard_hero,
    render_dashboard_compact_hero_css,
    render_dashboard_context,
    render_dashboard_message_section,
    render_dashboard_noscript_notice,
    render_dashboard_noscript_styles,
    render_dashboard_overview_cards,
    render_dashboard_takeaways_section,
)
from metroliza.charts.dashboard_plotly_visuals import apply_dashboard_visual_settings
from metroliza.charts.dashboard_recipe_contract import GROUP_COMPARISON_SCOPE, dashboard_snapshot_id
from metroliza.charts.dashboard_visual_options import dashboard_visual_preview_labels
from metroliza.charts.matplotlib_runtime import serialize_matplotlib_render
from metroliza.exporting.export_summary_utils import resolve_histogram_bin_count
from metroliza.charts.hexafe_plotstats_adapter import (
    build_dashboard_plotly_spec,
    build_histogram_stats_tables,
    build_plotstats_dashboard_spec,
    metroliza_dashboard_plotstats_theme,
    plotstats_export_charts_enabled,
    render_histogram_png,
)
from metroliza.charts.plotly_runtime_assets import copy_plotly_runtime_assets
from metroliza.charts.plotly_stat_helpers import (
    normalize_group_label_key,
    plotly_spec_variants as _plotly_spec_variants,
    series_labels_from_plotly_spec as _shared_series_labels_from_plotly_spec,
    strip_group_count_suffix as _strip_group_count_suffix,
)
from metroliza.industrial.dashboard_manifest import (
    DASHBOARD_SCHEMA,
    ProductionDashboardManifest,
    ProductionDashboardWriteResult,
    build_dashboard_write_result,
    copy_dashboard_manifest_for_render,
    validate_dashboard_manifest,
)
from metroliza.industrial.industrial_analytics_service import (
    ProductionAggregationResult,
    ProductionAnalyticsDiagnostic,
    ProductionGroupstatsResult,
)
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
    ReferenceCohortState,
)
from metroliza.charts.summary_plot_palette import SUMMARY_PLOT_PALETTE
from metroliza.shared.dashboard_interactivity import (
    dashboard_size_limit_bytes,
    normalize_dashboard_interactivity_mapping,
)
from metroliza.shared.lazy_modules import LazyPandas as _LazyPandas


pd = _LazyPandas()


PLOTLY_ASSET_NAME = "plotly-2.27.0.min.js"
PLOTLY_ASSET_SOURCE = (
    Path(__file__).resolve().parents[1] / "resources" / "html_dashboard_assets" / PLOTLY_ASSET_NAME
)
PLOTLY_MODEBAR_REMOVE = (
    "select2d",
    "lasso2d",
    "autoScale2d",
    "toggleSpikelines",
    "hoverClosestCartesian",
    "hoverCompareCartesian",
)
PLOT_COLORWAY = (
    SUMMARY_PLOT_PALETTE["distribution_foreground"],
    "#D55E00",
    "#009E73",
    SUMMARY_PLOT_PALETTE["outlier"],
    SUMMARY_PLOT_PALETTE["central_tendency"],
    SUMMARY_PLOT_PALETTE["distribution_base"],
)
_MANUAL_GROUP_FIELD_NAMES = {"group", "group_name", "csv_group", "tabular_group"}
_MANUAL_GROUP_LABEL_KEY = "_manual_group_label"
DASHBOARD_RAW_POINT_LIMIT = 50_000
DASHBOARD_AGGREGATE_TRACE_TARGET_POINTS = 2_500
DEFAULT_PLOTLY_SPEC_COUNT_BUDGET = 160
DEFAULT_PLOTLY_SERIALIZED_JSON_BYTES_BUDGET = 24_000_000
STATIC_POPULATION_LAYER_OPTIMIZATION = "static_population_layer"
STATIC_GROUP_LAYER_OPTIMIZATION = "static_group_layer"
_STATIC_POPULATION_SOURCE_XY_KEY = "_metroliza_static_population_source_xy"
_STATIC_GROUP_SOURCE_XY_KEY = "_metroliza_static_group_source_xy"
_STATIC_POPULATION_DENSITY_POINT_THRESHOLD = DASHBOARD_RAW_POINT_LIMIT
_AXIS_DEGENERATE_ABS_TOL = 1e-12



class DashboardCancelled(RuntimeError):
    """Raised when dashboard construction is cooperatively cancelled."""


def _raise_if_cancelled(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise DashboardCancelled("Analytics generation was canceled.")

def _metric_population_source_frame(
    source_frame: pd.DataFrame | None,
    metric_field_name: str,
    group_columns: list[str],
    *,
    default_name: str,
) -> pd.DataFrame | None:
    if source_frame is None or source_frame.empty:
        return None
    required_columns = ["process_datetime", metric_field_name, *group_columns]
    if any(column not in source_frame.columns for column in required_columns):
        return None
    return source_frame.loc[source_frame[metric_field_name].notna(), required_columns].copy()


def build_production_dashboard_manifest(
    *,
    frame: pd.DataFrame,
    metric_selection: tuple[ProductionMetricSelection, ...],
    aggregation_state: ProductionAggregationState | None = None,
    aggregation_result: ProductionAggregationResult | None = None,
    groupstats_result: ProductionGroupstatsResult | None = None,
    chart_selection: ProductionChartSelection | None = None,
    cohort_state: ReferenceCohortState | None = None,
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = (),
    dashboard_title: str = "Production Analytics",
    dashboard_subtitle: str = "Cached production data dashboard generated by Metroliza.",
    dashboard_context: dict[str, Any] | None = None,
    plotly_visual_settings: dict[str, Any] | None = None,
    include_plotly_specs: bool = True,
    dashboard_interactivity_options: Any = None,
    source_row_count: int | None = None,
    dashboard_row_count: int | None = None,
    static_population_source_frame: pd.DataFrame | None = None,
    manual_group_colors: dict[str, str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ProductionDashboardManifest:
    """Build a renderer-neutral manifest for the production analytics dashboard."""

    cancel_kwargs = {"cancel_check": cancel_check} if cancel_check is not None else {}
    aggregation = aggregation_state or ProductionAggregationState()
    charts = chart_selection or ProductionChartSelection()
    cohort = cohort_state or ReferenceCohortState()
    interactivity = _normalize_dashboard_interactivity_options(dashboard_interactivity_options)
    population_layer_mode = str(
        interactivity.get("large_group_layer_mode")
        or interactivity.get("population_layer_mode")
        or "auto"
    )
    rendered_row_count = int(dashboard_row_count if dashboard_row_count is not None else len(frame.index))
    selected_source_row_count = int(
        source_row_count if source_row_count is not None else len(frame.index)
    )
    aggregate_frame = (
        aggregation_result.dataframe
        if aggregation_result is not None and not aggregation_result.dataframe.empty
        else pd.DataFrame()
    )

    # A recipe can supersede paint, never the dimension chosen for grouping.
    available_group_colors = _unambiguous_manual_group_colors(frame, manual_group_colors)
    chart_specs: list[dict[str, Any]] = []
    for metric in metric_selection:
        _raise_if_cancelled(cancel_check)
        if metric.field_name not in frame.columns:
            continue
        metric_frame = frame.loc[frame[metric.field_name].notna()]
        if metric_frame.empty:
            continue
        chart_group_columns = _chart_group_columns(metric_frame, aggregation, group_colors=available_group_colors)
        group_colors = available_group_colors if chart_group_columns == ["GROUP"] else {}
        first_chart_index = len(chart_specs)
        _raise_if_cancelled(cancel_check)
        if charts.time_series:
            metric_population_source_frame = _metric_population_source_frame(
                static_population_source_frame,
                metric.field_name,
                chart_group_columns,
                default_name=metric.display_label,
            )
            specs = _build_time_series_charts(
                metric,
                raw_frame=metric_frame,
                static_population_source_frame=metric_population_source_frame,
                aggregate_frame=aggregate_frame,
                aggregation=aggregation,
                group_columns=chart_group_columns,
                plotly_visual_settings=plotly_visual_settings,
                group_colors={} if plotly_visual_settings else group_colors,
                include_plotly_specs=include_plotly_specs,
                population_layer_mode=population_layer_mode,
                **cancel_kwargs,
            )
            chart_specs.extend(spec for spec in specs if spec)
        _raise_if_cancelled(cancel_check)
        if charts.histogram:
            spec = _build_histogram_chart(
                metric,
                metric_frame,
                group_columns=chart_group_columns,
                plotly_visual_settings=plotly_visual_settings,
                group_colors=group_colors,
                include_plotly_specs=include_plotly_specs,
            )
            if spec:
                chart_specs.append(spec)
        _raise_if_cancelled(cancel_check)
        if charts.violin:
            spec = _build_distribution_chart(
                metric,
                metric_frame,
                chart_type="violin",
                group_columns=chart_group_columns,
                plotly_visual_settings=plotly_visual_settings,
                group_colors=group_colors,
                include_plotly_specs=include_plotly_specs,
            )
            if spec:
                chart_specs.append(spec)
        _raise_if_cancelled(cancel_check)
        if charts.box:
            spec = _build_distribution_chart(
                metric,
                metric_frame,
                chart_type="box",
                group_columns=chart_group_columns,
                plotly_visual_settings=plotly_visual_settings,
                group_colors=group_colors,
                include_plotly_specs=include_plotly_specs,
            )
            if spec:
                chart_specs.append(spec)

        if not plotly_visual_settings:
            for chart in chart_specs[first_chart_index:]:
                _apply_manual_group_trace_colors(chart, group_colors)

    _raise_if_cancelled(cancel_check)
    summary = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source_rows": selected_source_row_count,
        "rows": rendered_row_count,
        "aggregate_rows": (
            int(aggregation_result.output_row_count)
            if aggregation_result is not None
            else 0
        ),
        "metric_count": len(metric_selection),
        "chart_count": len(chart_specs),
        "time_bucket": aggregation.time_bucket,
        "aggregation_methods": list(aggregation.aggregation_methods),
        "group_fields": list(aggregation.group_fields),
        "reference_cohort_count": len(cohort.references),
        "reference_cohort_mode": cohort.mode,
        "dashboard_title": dashboard_title,
        "dashboard_subtitle": dashboard_subtitle,
        "dashboard_context": dict(dashboard_context or {}),
        "groupstats_metric_count": (
            groupstats_result.analyzed_metric_count
            if groupstats_result is not None
            else 0
        ),
    }
    available_optimization_options = _available_chart_optimization_options(chart_specs)
    if available_optimization_options:
        summary["available_optimization_options"] = available_optimization_options
    return {
        "schema": DASHBOARD_SCHEMA,
        "summary": summary,
        "metrics": [
            {
                "field_name": metric.field_name,
                "display_label": metric.display_label,
                "source_kind": metric.source_kind,
            }
            for metric in metric_selection
        ],
        "charts": chart_specs,
        "groupstats": _groupstats_payload(groupstats_result),
        "diagnostics": [_diagnostic_payload(diagnostic) for diagnostic in diagnostics],
    }


def _unambiguous_manual_group_colors(frame, manual_group_colors) -> dict[str, str]:
    if not manual_group_colors or "GROUP" not in frame.columns:
        return {}
    keys = {label: normalize_group_label_key(label) for label in frame["GROUP"].dropna().unique()}
    counts = Counter(keys.values())
    return {
        key: manual_group_colors[label]
        for label, key in keys.items()
        if label in manual_group_colors and counts[key] == 1
    }


def _apply_manual_group_trace_colors(chart: dict[str, Any], group_colors: dict[str, str]) -> None:
    if not group_colors:
        return
    for trace in chart.get("plotly_spec", {}).get("data", ()):
        meta = trace.get("meta")
        if not isinstance(meta, dict):
            continue
        group_label = meta.pop(_MANUAL_GROUP_LABEL_KEY, None)
        role = meta.get("metroliza_role")
        if role not in (None, "series", "stat", "static_group_layer", "static_population_layer"):
            continue
        key_name = "metroliza_series_id" if role == "stat" else "metroliza_legend_label"
        color = _assigned_group_color(group_colors, group_label or meta.get(key_name, ""))
        if color:
            _set_manual_group_trace_color(trace, meta, color)


def _set_manual_group_trace_color(trace: dict[str, Any], meta: dict[str, Any], color: str) -> None:
    for style_name in ("marker", "line"):
        style = trace.get(style_name)
        if isinstance(style, dict) and isinstance(style.get("color"), str):
            style["color"] = color
    if isinstance(trace.get("fillcolor"), str):
        trace["fillcolor"] = color
    meta["dashboard_visual_preserve_color"] = True
    meta["dashboard_manual_color"] = True


def resolve_production_dashboard_assets_dir(output_path: str | Path) -> Path:
    """Bound this writer's generated assets root without changing its output."""
    path = Path(output_path)
    name = f"{path.stem}_assets"
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", name):
        return path.with_name(name)
    readable = re.sub(r"[^A-Za-z0-9_.-]+", "-", name)
    digest = hashlib.sha256(os.path.normcase(name).encode("utf-8", "surrogatepass")).hexdigest()[:24]
    return path.with_name(f"{readable[:155]}-{digest}")


def write_production_dashboard(
    manifest: ProductionDashboardManifest,
    output_path: str | Path,
    *,
    assets_dir: str | Path | None = None,
    plotly_spec_count_budget: int | None = DEFAULT_PLOTLY_SPEC_COUNT_BUDGET,
    plotly_serialized_json_bytes_budget: int | None = DEFAULT_PLOTLY_SERIALIZED_JSON_BYTES_BUDGET,
    dashboard_visual_settings: dict[str, Any] | None = None,
    dashboard_interactivity_options: Any = None,
    cancel_check: Callable[[], bool] | None = None,
) -> ProductionDashboardWriteResult:
    """Write an offline production analytics dashboard and local Plotly asset."""

    _raise_if_cancelled(cancel_check)
    cancel_kwargs = {"cancel_check": cancel_check} if cancel_check is not None else {}
    validated_manifest = validate_dashboard_manifest(manifest)
    total_start = perf_counter()
    timings_s = {
        "manifest_clone": 0.0,
        "static_population_layer": 0.0,
        "plotly_json_measurement": 0.0,
        "plotly_json_measurement_initial": 0.0,
        "plotly_json_measurement_embedded": 0.0,
        "plotly_json_measurement_final": 0.0,
        "plotly_budget_resolution": 0.0,
        "plotly_runtime_asset": 0.0,
        "html_rendering": 0.0,
        "html_write": 0.0,
        "total": 0.0,
    }
    destination = Path(output_path)
    if destination.suffix.lower() != ".html":
        destination = destination.with_suffix(".html")
    destination.parent.mkdir(parents=True, exist_ok=True)
    asset_directory = (
        Path(assets_dir)
        if assets_dir is not None
        else resolve_production_dashboard_assets_dir(destination)
    )
    interactivity = _normalize_dashboard_interactivity_options(dashboard_interactivity_options)
    count_budget = _normalize_plotly_budget_value(plotly_spec_count_budget)
    json_bytes_budget = _normalize_plotly_budget_value(plotly_serialized_json_bytes_budget)
    configured_size_limit = dashboard_size_limit_bytes(
        interactivity,
        default_mb=max(1, DEFAULT_PLOTLY_SERIALIZED_JSON_BYTES_BUDGET // 1_000_000),
    )
    if str(interactivity.get("size_limit_mode") or "default") == "unlimited":
        count_budget = None
        json_bytes_budget = None
    elif str(interactivity.get("size_limit_mode") or "default") == "custom":
        count_budget = None
        json_bytes_budget = configured_size_limit
    plotly_budget_status = "within_budget"
    plotly_budget_reason = ""
    manifest_clone_start = perf_counter()
    base_dashboard_manifest = copy_dashboard_manifest_for_render(
        validated_manifest,
        private_optimization_keys=(_STATIC_POPULATION_SOURCE_XY_KEY,),
    )
    timings_s["manifest_clone"] += perf_counter() - manifest_clone_start
    static_population_start = perf_counter()
    population_layer_summary = _apply_static_population_layer_options(
        base_dashboard_manifest,
        interactivity=interactivity,
        **cancel_kwargs,
    )
    _raise_if_cancelled(cancel_check)
    timings_s["static_population_layer"] += perf_counter() - static_population_start
    json_measurement_start = perf_counter()
    spec_sizes = _plotly_spec_sizes(base_dashboard_manifest, **cancel_kwargs)
    plotly_spec_count = len(spec_sizes)
    plotly_serialized_json_bytes = sum(size for size, _index in spec_sizes)
    json_measurement_elapsed = perf_counter() - json_measurement_start
    timings_s["plotly_json_measurement"] += json_measurement_elapsed
    timings_s["plotly_json_measurement_initial"] += json_measurement_elapsed
    dashboard_manifest = base_dashboard_manifest
    if interactivity["mode"] == "static" and plotly_spec_count > 0:
        budget_start = perf_counter()
        dashboard_manifest = _copy_manifest_without_plotly_specs(
            base_dashboard_manifest,
            note_message=(
                "Interactive chart replaced with an image snapshot because Snapshots only "
                "mode was selected; summary content remains available."
            ),
        )
        timings_s["plotly_budget_resolution"] += perf_counter() - budget_start
    else:
        budget_start = perf_counter()
        dashboard_manifest, plotly_budget_status, plotly_budget_reason = (
            _copy_manifest_with_plotly_budget(
                base_dashboard_manifest,
                count_budget=count_budget,
                json_bytes_budget=json_bytes_budget,
                _owned_manifest=True,
                _spec_sizes=spec_sizes,
            )
        )
        timings_s["plotly_budget_resolution"] += perf_counter() - budget_start
    embedded_plotly_spec_count = _count_plotly_specs(dashboard_manifest)
    embedded_json_measurement_start = perf_counter()
    embedded_plotly_serialized_json_bytes = _retained_plotly_spec_bytes(dashboard_manifest, spec_sizes)
    embedded_json_measurement_elapsed = perf_counter() - embedded_json_measurement_start
    timings_s["plotly_json_measurement"] += embedded_json_measurement_elapsed
    timings_s["plotly_json_measurement_embedded"] += embedded_json_measurement_elapsed
    if (
        interactivity["mode"] != "static"
        and plotly_spec_count > 0
        and embedded_plotly_spec_count < plotly_spec_count
    ):
        plotly_budget_status = "over_budget"
        reasons = []
        if count_budget is not None and plotly_spec_count > count_budget:
            reasons.append(f"spec_count>{count_budget}")
        if json_bytes_budget is not None and plotly_serialized_json_bytes > json_bytes_budget:
            reasons.append(f"serialized_json_bytes>{json_bytes_budget}")
        if not reasons:
            reasons.append("specs_omitted")
        plotly_budget_reason = ",".join(reasons)

    _raise_if_cancelled(cancel_check)
    asset_directory.mkdir(parents=True, exist_ok=True)
    plotly_runtime_status = "not_needed"
    if interactivity["mode"] == "static" and plotly_spec_count > 0:
        plotly_runtime_status = "static_snapshot_only"
    elif _manifest_requires_plotly(dashboard_manifest):
        runtime_asset_start = perf_counter()
        plotly_js_path = _copy_plotly_runtime_asset(asset_directory)
        timings_s["plotly_runtime_asset"] += perf_counter() - runtime_asset_start
        if plotly_js_path:
            plotly_runtime_status = "local"
        else:
            budget_start = perf_counter()
            dashboard_manifest = _copy_manifest_without_plotly_specs(
                dashboard_manifest,
                note_message=(
                    "Interactive chart replaced with an image snapshot because the interactive "
                    "chart library was unavailable; summary and statistics remain available."
                ),
            )
            timings_s["plotly_budget_resolution"] += perf_counter() - budget_start
            plotly_runtime_status = "snapshot_only"
    elif plotly_spec_count > 0 and plotly_budget_status == "over_budget":
        plotly_runtime_status = "budget_snapshot_only"

    embedded_plotly_spec_count = _count_plotly_specs(dashboard_manifest)
    final_json_measurement_start = perf_counter()
    embedded_plotly_serialized_json_bytes = _retained_plotly_spec_bytes(dashboard_manifest, spec_sizes)
    final_json_measurement_elapsed = perf_counter() - final_json_measurement_start
    timings_s["plotly_json_measurement"] += final_json_measurement_elapsed
    timings_s["plotly_json_measurement_final"] += final_json_measurement_elapsed
    _apply_dashboard_interactivity_summary(
        dashboard_manifest,
        interactivity,
        population_layer_summary=population_layer_summary,
    )
    _apply_plotly_budget_summary(
        dashboard_manifest,
        status=plotly_budget_status,
        reason=plotly_budget_reason,
        spec_count=plotly_spec_count,
        embedded_spec_count=embedded_plotly_spec_count,
        serialized_json_bytes=plotly_serialized_json_bytes,
        embedded_serialized_json_bytes=embedded_plotly_serialized_json_bytes,
        spec_count_budget=count_budget,
        serialized_json_bytes_budget=json_bytes_budget,
    )
    _apply_plotly_runtime_summary(dashboard_manifest, status=plotly_runtime_status)
    _strip_static_population_private_payloads(dashboard_manifest)

    render_start = perf_counter()
    html_text = _render_dashboard_html(
        dashboard_manifest,
        asset_directory_name=asset_directory.name,
        dashboard_visual_settings=dashboard_visual_settings,
        **cancel_kwargs,
    )
    _raise_if_cancelled(cancel_check)
    timings_s["html_rendering"] += perf_counter() - render_start
    html_bytes = len(html_text.encode("utf-8"))
    write_start = perf_counter()
    destination.write_text(html_text, encoding="utf-8")
    timings_s["html_write"] += perf_counter() - write_start
    timings_s["total"] = perf_counter() - total_start
    return build_dashboard_write_result(
        html_dashboard_path=str(destination),
        html_dashboard_assets_path=str(asset_directory),
        chart_count=len(dashboard_manifest.get("charts") or []),
        interactive_chart_count=embedded_plotly_spec_count,
        plotly_spec_count=plotly_spec_count,
        embedded_plotly_spec_count=embedded_plotly_spec_count,
        plotly_serialized_json_bytes=plotly_serialized_json_bytes,
        embedded_plotly_serialized_json_bytes=embedded_plotly_serialized_json_bytes,
        html_bytes=html_bytes,
        plotly_budget_status=plotly_budget_status,
        plotly_budget_reason=plotly_budget_reason,
        plotly_spec_count_budget=_budget_summary_value(count_budget),
        plotly_serialized_json_bytes_budget=_budget_summary_value(json_bytes_budget),
        plotly_runtime_status=plotly_runtime_status,
        static_population_layer=population_layer_summary,
        timings_s=timings_s,
    )


def _manifest_requires_plotly(manifest: dict[str, Any]) -> bool:
    charts = manifest.get("charts") if isinstance(manifest.get("charts"), list) else []
    return any(isinstance(chart, dict) and isinstance(chart.get("plotly_spec"), dict) for chart in charts)


def _strip_static_population_private_payloads(manifest: dict[str, Any]) -> None:
    charts = manifest.get("charts") if isinstance(manifest.get("charts"), list) else []
    for chart in charts:
        if not isinstance(chart, dict):
            continue
        options = chart.get("optimization_options")
        if not isinstance(options, list):
            continue
        for option in options:
            if isinstance(option, dict):
                option.pop(_STATIC_POPULATION_SOURCE_XY_KEY, None)


def _iter_plotly_specs(manifest: dict[str, Any]):
    charts = manifest.get("charts") if isinstance(manifest.get("charts"), list) else []
    for chart in charts:
        if not isinstance(chart, dict):
            continue
        plotly_spec = chart.get("plotly_spec")
        if isinstance(plotly_spec, dict) and plotly_spec:
            yield plotly_spec


def _count_plotly_specs(manifest: dict[str, Any]) -> int:
    return sum(1 for _spec in _iter_plotly_specs(manifest))


def _measure_plotly_specs_json_bytes(manifest: dict[str, Any]) -> int:
    total = 0
    for plotly_spec in _iter_plotly_specs(manifest):
        total += len(
            json.dumps(
                plotly_spec,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
    return int(total)


def _measure_plotly_spec_json_bytes(plotly_spec: dict[str, Any]) -> int:
    return int(
        len(
            json.dumps(
                plotly_spec,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
    )


def _plotly_spec_sizes(manifest: dict[str, Any], *, cancel_check=None) -> list[tuple[int, int]]:
    sizes = []
    for index, chart in enumerate(manifest["charts"]):
        _raise_if_cancelled(cancel_check)
        spec = chart.get("plotly_spec")
        if isinstance(spec, dict) and spec:
            sizes.append((_measure_plotly_spec_json_bytes(spec), index))
    _raise_if_cancelled(cancel_check)
    return sizes


def _retained_plotly_spec_bytes(manifest: dict[str, Any], sizes: list[tuple[int, int]]) -> int:
    return sum(
        size for size, index in sizes
        if isinstance(manifest["charts"][index].get("plotly_spec"), dict)
        and manifest["charts"][index]["plotly_spec"]
    )


def _normalize_plotly_budget_value(value: Any) -> int | None:
    if value is None:
        return None
    return max(0, int(value))


def _budget_summary_value(value: int | None) -> int | None:
    return None if value is None else int(value)


def _is_over_plotly_count_budget(count: int, budget: int | None) -> bool:
    return budget is not None and int(count) > int(budget)


def _is_over_plotly_json_budget(size_bytes: int, budget: int | None) -> bool:
    return budget is not None and int(size_bytes) > int(budget)


def _axis_range_is_degenerate(minimum: float, maximum: float, *, mode: str = "linear") -> bool:
    if not np.isfinite([minimum, maximum]).all():
        return True
    if str(mode or "").casefold() == "date":
        return maximum <= minimum
    return bool(np.isclose(minimum, maximum, rtol=0.0, atol=_AXIS_DEGENERATE_ABS_TOL))


def _normalize_x_axis_bounds(
    x_min: float,
    x_max: float,
    *,
    mode: str = "linear",
) -> tuple[float, float]:
    x_min = float(x_min)
    x_max = float(x_max)
    if _axis_range_is_degenerate(x_min, x_max, mode=mode):
        x_max = x_min + 1.0
    return x_min, x_max


def _normalize_y_axis_bounds(y_min: float, y_max: float) -> tuple[float, float]:
    y_min = float(y_min)
    y_max = float(y_max)
    if _axis_range_is_degenerate(y_min, y_max):
        return y_min - 0.5, y_max + 0.5
    padding = max((y_max - y_min) * 0.04, 1e-9)
    return y_min - padding, y_max + padding


def _normalize_dashboard_interactivity_options(options: Any) -> dict[str, int | str]:
    return normalize_dashboard_interactivity_mapping(
        options,
        default_sample_size=int(DASHBOARD_RAW_POINT_LIMIT),
        strict=False,
        min_sample_size=1,
        max_sample_size=None,
    )


def _apply_static_population_layer_options(
    manifest: dict[str, Any],
    *,
    interactivity: dict[str, int | str],
    cancel_check=None,
) -> dict[str, Any]:
    selected_mode = str(
        interactivity.get("large_group_layer_mode")
        or interactivity.get("population_layer_mode")
        or "auto"
    )
    group_threshold = int(interactivity.get("large_group_static_threshold") or 5_000)
    total_threshold = int(interactivity.get("large_group_total_static_threshold") or 50_000)
    summary: dict[str, Any] = {
        "mode": selected_mode,
        "group_static_threshold": group_threshold,
        "total_static_threshold": total_threshold,
        "applied_chart_count": 0,
        "source_point_count": 0,
        "rendered_point_count": 0,
        "contributed_point_count": 0,
        "render_strategy_counts": {},
        "skipped_chart_count": 0,
        "applied_group_count": 0,
        "total_triggered_chart_count": 0,
    }
    manifest_summary = manifest.get("summary")
    if isinstance(manifest_summary, dict):
        sample_size = int(interactivity.get("sample_size") or DASHBOARD_RAW_POINT_LIMIT)
        summary["sample_size"] = sample_size
        source_row_count = int(manifest_summary.get("source_rows") or 0)
        rendered_row_count = int(manifest_summary.get("rows") or 0)
        if rendered_row_count and source_row_count > rendered_row_count:
            summary.update(
                {
                    "dashboard_sampled": True,
                    "source_row_count": source_row_count,
                    "dashboard_row_count": rendered_row_count,
                }
            )
    if selected_mode == "interactive":
        summary["status"] = "interactive"
        return summary
    if str(interactivity.get("mode") or "") == "static":
        summary["status"] = "dashboard_static"
        return summary

    charts = manifest.get("charts") if isinstance(manifest.get("charts"), list) else []
    for chart in charts:
        _raise_if_cancelled(cancel_check)
        if not isinstance(chart, dict):
            continue
        options = _static_group_layer_options_for_chart(chart)
        if not options:
            already_static = _static_group_layer_existing_result(
                chart,
                selected_mode=selected_mode,
            )
            if already_static is not None and selected_mode != "interactive":
                summary["applied_chart_count"] += 1
                summary["applied_group_count"] += int(already_static.get("applied_group_count") or 0)
                summary["source_point_count"] += int(already_static.get("source_point_count") or 0)
                summary["rendered_point_count"] += int(already_static.get("rendered_point_count") or 0)
                summary["contributed_point_count"] += int(
                    already_static.get("contributed_point_count")
                    or already_static.get("rendered_point_count")
                    or 0
                )
                continue
            if selected_mode == "static" and _chart_has_static_group_candidate_trace(chart):
                _mark_static_population_layer_skipped(
                    chart,
                    reason="unsupported_chart_type",
                    message="Static group image layers are not available for this chart type yet.",
                )
                summary["skipped_chart_count"] += 1
            continue
        chart_total_source_count = sum(int(option.get("source_point_count") or 0) for option in options)
        total_triggered = selected_mode == "auto" and chart_total_source_count > total_threshold
        if total_triggered:
            summary["total_triggered_chart_count"] += 1
        chart_applied = False
        chart_skipped = False
        for option in options:
            source_point_count = int(option.get("source_point_count") or 0)
            should_apply = selected_mode == "static" or (
                selected_mode == "auto"
                and (source_point_count > group_threshold or total_triggered)
            )
            option["selected_mode"] = selected_mode
            option["applied"] = False
            option["group_static_threshold"] = group_threshold
            option["total_static_threshold"] = total_threshold
            option["chart_total_source_point_count"] = chart_total_source_count
            if not should_apply:
                option["skipped_reason"] = "below_auto_threshold"
                continue
            result = _convert_static_population_layer(chart, option=option)
            if result.get("applied"):
                chart_applied = True
                summary["applied_group_count"] += 1
                summary["source_point_count"] += int(result.get("source_point_count") or 0)
                summary["rendered_point_count"] += int(result.get("rendered_point_count") or 0)
                summary["contributed_point_count"] += int(result.get("contributed_point_count") or 0)
                render_strategy = str(result.get("render_strategy") or "").strip()
                if render_strategy:
                    strategy_counts = summary["render_strategy_counts"]
                    if isinstance(strategy_counts, dict):
                        strategy_counts[render_strategy] = int(strategy_counts.get(render_strategy) or 0) + 1
            else:
                chart_skipped = True
        if chart_applied:
            summary["applied_chart_count"] += 1
        elif chart_skipped:
            summary["skipped_chart_count"] += 1
    if summary["applied_chart_count"]:
        summary["status"] = "applied"
    elif summary["skipped_chart_count"]:
        summary["status"] = "skipped"
    else:
        summary["status"] = "not_applicable"
    return summary


def _static_group_layer_existing_result(
    chart: dict[str, Any],
    *,
    selected_mode: str,
) -> dict[str, Any] | None:
    plotly_spec = chart.get("plotly_spec")
    if not isinstance(plotly_spec, dict):
        return None
    layout = plotly_spec.get("layout")
    images = layout.get("images") if isinstance(layout, dict) else None
    if not isinstance(images, list):
        return None
    static_image_indexes = [
        index
        for index, image in enumerate(images)
        if isinstance(image, dict)
        and image.get("visible") is not False
        and (
            image.get("metroliza_static_group_layer")
            or image.get("metroliza_static_population_layer")
            or image.get("metroliza_static_group_layer_label")
            or _is_population_layer_label(image.get("metroliza_static_population_layer_label"))
            or image.get("metroliza_raw_layer_label")
            or _is_population_layer_label(image.get("metroliza_raw_layer_label"))
        )
    ]
    if not static_image_indexes:
        return None
    source_point_count = 0
    rendered_point_count = 0
    contributed_point_count = 0
    raw_options = chart.get("optimization_options")
    if isinstance(raw_options, list):
        for option in raw_options:
            if not isinstance(option, dict):
                continue
            if not _is_static_layer_option(option):
                continue
            source_point_count += int(option.get("source_point_count") or 0)
            rendered_point_count += int(option.get("sample_point_limit") or 0)
            contributed_point_count += int(
                option.get("contributed_point_count")
                or option.get("sample_point_limit")
                or 0
            )
            option["applied"] = True
            option["selected_mode"] = selected_mode
            option["rendered_point_count"] = int(option.get("sample_point_limit") or 0)
            option.setdefault("contributed_point_count", int(option.get("sample_point_limit") or 0))
            option.setdefault("render_strategy", "sampled_marker_image")
    return {
        "applied": True,
        "applied_group_count": len(static_image_indexes),
        "source_point_count": source_point_count,
        "rendered_point_count": rendered_point_count,
        "contributed_point_count": contributed_point_count,
        "render_strategy": "sampled_marker_image",
    }


def _static_group_layer_options_for_chart(chart: dict[str, Any]) -> list[dict[str, Any]]:
    chart_type = str(chart.get("chart_type") or "").casefold()
    if not _supports_static_population_layer(chart_type):
        return []
    plotly_spec = chart.get("plotly_spec")
    if not isinstance(plotly_spec, dict):
        return []
    traces = plotly_spec.get("data")
    if not isinstance(traces, list):
        return []
    options: list[dict[str, Any]] = []
    for trace_index, trace in enumerate(traces):
        if not _is_static_group_candidate_marker_trace(trace):
            continue
        trace_point_count = _trace_point_count(trace)
        if trace_point_count <= 0:
            continue
        group_label = _trace_group_label(trace)
        existing_option = _existing_static_group_layer_option(
            chart,
            group_label=group_label,
            trace_index=trace_index,
        )
        existing_source_count = (
            int(existing_option.get("source_point_count") or 0)
            if isinstance(existing_option, dict)
            else 0
        )
        source_point_count = max(int(trace_point_count), int(existing_source_count))
        if source_point_count <= 0:
            continue
        option = _ensure_static_group_layer_option(
            chart,
            group_label=group_label,
            trace_index=trace_index,
            prefer_population_id=_is_population_layer_label(group_label),
        )
        option.update(
            {
                "available": True,
                "reason": "group_marker_layer_available",
                "group_label": group_label,
                "trace_index": int(trace_index),
                "source_point_count": int(source_point_count),
                "plotly_trace_point_count": int(trace_point_count),
                "sample_point_limit": int(DASHBOARD_RAW_POINT_LIMIT),
                "supported": True,
                "applied": False,
            }
        )
        options.append(option)
    return options


def _existing_static_group_layer_option(
    chart: dict[str, Any],
    *,
    group_label: str | None = None,
    trace_index: int | None = None,
) -> dict[str, Any] | None:
    raw_options = chart.get("optimization_options")
    if not isinstance(raw_options, list):
        return None
    for option in raw_options:
        if not isinstance(option, dict) or not _is_static_layer_option(option):
            continue
        if trace_index is not None and _static_option_trace_index(option) == int(trace_index):
            return option
        if group_label is not None and _normalize_group_label(option.get("group_label")) == _normalize_group_label(
            group_label
        ):
            return option
    return None


def _ensure_static_group_layer_option(
    chart: dict[str, Any],
    *,
    group_label: str | None = None,
    trace_index: int | None = None,
    prefer_population_id: bool = False,
) -> dict[str, Any]:
    raw_options = chart.get("optimization_options")
    options = raw_options if isinstance(raw_options, list) else []
    for option in options:
        if not isinstance(option, dict) or not _is_static_layer_option(option):
            continue
        if trace_index is not None and _static_option_trace_index(option) == int(trace_index):
            return option
        if group_label is not None and _normalize_group_label(option.get("group_label")) == _normalize_group_label(
            group_label
        ):
            return option
    option_id = STATIC_POPULATION_LAYER_OPTIMIZATION if prefer_population_id else STATIC_GROUP_LAYER_OPTIMIZATION
    option: dict[str, Any] = {"id": option_id}
    if group_label is not None:
        option["group_label"] = group_label
    if trace_index is not None:
        option["trace_index"] = int(trace_index)
    options.append(option)
    chart["optimization_options"] = options
    return option


def _is_static_layer_option(option: dict[str, Any]) -> bool:
    return option.get("id") in {STATIC_POPULATION_LAYER_OPTIMIZATION, STATIC_GROUP_LAYER_OPTIMIZATION}


def _static_option_trace_index(option: dict[str, Any]) -> int:
    try:
        return int(option.get("trace_index"))
    except (TypeError, ValueError):
        return -1


def _supports_static_population_layer(chart_type: str) -> bool:
    return chart_type.startswith("time_series") or chart_type in {"scatter", "point_series"}


def _chart_has_static_group_candidate_trace(chart: dict[str, Any]) -> bool:
    plotly_spec = chart.get("plotly_spec")
    if not isinstance(plotly_spec, dict) or not isinstance(plotly_spec.get("data"), list):
        return False
    return any(_is_static_group_candidate_marker_trace(trace) for trace in plotly_spec["data"])


def _normalize_group_label(label: Any) -> str:
    return _strip_group_count_suffix(str(label or "").strip()).casefold()


def _mark_static_population_layer_skipped(
    chart: dict[str, Any],
    *,
    reason: str,
    message: str,
) -> None:
    option = _ensure_static_group_layer_option(chart)
    option.update(
        {
            "available": False,
            "selected_mode": "static",
            "applied": False,
            "skipped_reason": reason,
        }
    )
    notes = list(chart.get("notes") or []) if isinstance(chart.get("notes"), list) else []
    if message not in notes:
        notes.append(message)
    chart["notes"] = notes


def _convert_static_population_layer(
    chart: dict[str, Any],
    *,
    option: dict[str, Any],
) -> dict[str, Any]:
    plotly_spec = chart.get("plotly_spec")
    if not isinstance(plotly_spec, dict) or not isinstance(plotly_spec.get("data"), list):
        option["skipped_reason"] = "missing_plotly_spec"
        return {"applied": False}
    traces = plotly_spec["data"]
    trace_index = _static_option_trace_index(option)
    if trace_index < 0 or trace_index >= len(traces):
        option["skipped_reason"] = "missing_group_layer"
        return {"applied": False}
    population_index = trace_index
    population_trace = traces[population_index]
    if not _is_static_group_candidate_marker_trace(population_trace):
        option["skipped_reason"] = "unsupported_group_layer_trace"
        return {"applied": False}
    xy = _coerce_trace_xy(population_trace)
    if xy.empty:
        option["skipped_reason"] = "empty_group_layer"
        return {"applied": False}
    view_bounds = _plotly_trace_axis_bounds(traces)
    if not view_bounds:
        option["skipped_reason"] = "axis_bounds_unavailable"
        return {"applied": False}
    source_xy = _static_population_source_xy(option)
    image_bounds = dict(view_bounds)
    if not source_xy.empty and str(source_xy["__x_mode"].iloc[0]) == str(view_bounds.get("x_mode")):
        render_xy = source_xy
        image_bounds = _axis_bounds_with_xy_frame(view_bounds, source_xy)
    else:
        render_xy = xy
    view_bounds = dict(image_bounds)
    sample_limit = int(option.get("sample_point_limit") or DASHBOARD_RAW_POINT_LIMIT)
    group_label = str(option.get("group_label") or _trace_group_label(population_trace))
    color = _trace_color(population_trace) or _plot_color(population_index, group_label)
    marker_size = _static_population_marker_size(population_trace)
    opacity = _static_population_opacity(population_trace)
    render_strategy = "marker_static"
    non_empty_pixel_count = None
    try:
        if len(render_xy.index) > _STATIC_POPULATION_DENSITY_POINT_THRESHOLD:
            png_bytes, non_empty_pixel_count = _render_time_series_density_layer_png(
                render_xy["__x_numeric"].to_numpy(dtype=float),
                render_xy["__y"].to_numpy(dtype=float),
                x_range=(image_bounds["x_min"], image_bounds["x_max"]),
                y_range=(image_bounds["y_min"], image_bounds["y_max"]),
                color=color,
                opacity=opacity,
            )
            render_strategy = "full_density"
        else:
            png_bytes = _render_time_series_raw_layer_png(
                render_xy["__x_numeric"].to_numpy(dtype=float),
                render_xy["__y"].to_numpy(dtype=float),
                x_range=(image_bounds["x_min"], image_bounds["x_max"]),
                y_range=(image_bounds["y_min"], image_bounds["y_max"]),
                color=color,
                marker_size=marker_size,
                opacity=opacity,
            )
    except Exception as exc:
        rendered_fallback = _sample_xy_frame(
            render_xy,
            min(len(render_xy.index), max(1, sample_limit)),
        seed=_stable_seed(
            str(chart.get("id") or ""),
            group_label,
            "static-fallback",
        ),
        )
        png_bytes = _render_time_series_raw_layer_png(
            rendered_fallback["__x_numeric"].to_numpy(dtype=float),
            rendered_fallback["__y"].to_numpy(dtype=float),
            x_range=(image_bounds["x_min"], image_bounds["x_max"]),
            y_range=(image_bounds["y_min"], image_bounds["y_max"]),
            color=color,
            marker_size=marker_size,
            opacity=opacity,
        )
        render_xy = rendered_fallback
        render_strategy = "sampled_marker_fallback"
        option["render_warning"] = f"full_density_render_failed: {type(exc).__name__}"
    layout = plotly_spec.setdefault("layout", {})
    if not isinstance(layout, dict):
        layout = {}
        plotly_spec["layout"] = layout
    image_index = _append_static_population_layout_image(
        layout,
        png_bytes=png_bytes,
        label=group_label,
        color=color,
        bounds=image_bounds,
    )
    proxy_trace = _static_population_layer_proxy_trace(
        label=group_label,
        color=color,
        image_index=image_index,
        render_strategy=render_strategy,
        view_bounds=view_bounds,
        image_bounds=image_bounds,
    )
    trace_meta = population_trace.get("meta")
    if isinstance(trace_meta, dict) and trace_meta.get("dashboard_visual_preserve_color") is True:
        proxy_trace["meta"]["dashboard_visual_preserve_color"] = True
    traces[population_index] = proxy_trace
    _apply_static_population_axis_ranges(layout, view_bounds)
    note = (
        f"{group_label} layer rendered as a static image; hover and point selection are unavailable "
        "for that layer."
    )
    if render_strategy == "full_density":
        note = (
            f"{group_label} layer rendered as a static density image from all source points; "
            "hover and point selection are unavailable for that layer."
        )
    elif render_strategy == "sampled_marker_fallback":
        note = (
            f"{group_label} layer rendered as a sampled static fallback with {len(render_xy.index):,} "
            "points; hover and point selection are unavailable for that layer."
        )
    notes = list(chart.get("notes") or []) if isinstance(chart.get("notes"), list) else []
    if note not in notes:
        notes.append(note)
    chart["notes"] = notes
    rendered_count = int(len(render_xy.index))
    source_count = int(max(len(xy.index), int(option.get("source_point_count") or 0)))
    contributed_count = rendered_count if render_strategy == "sampled_marker_fallback" else source_count
    option.update(
        {
            "applied": True,
            "rendered_point_count": rendered_count,
            "source_point_count": source_count,
            "contributed_point_count": contributed_count,
            "render_strategy": render_strategy,
            "image_index": int(image_index),
            "render_color": color,
            "raster_width": 900,
            "raster_height": 520,
        }
    )
    if non_empty_pixel_count is not None:
        option["non_empty_pixel_count"] = int(non_empty_pixel_count)
    return {
        "applied": True,
        "source_point_count": source_count,
        "rendered_point_count": rendered_count,
        "contributed_point_count": contributed_count,
        "render_strategy": render_strategy,
    }


def _is_population_marker_trace(trace: Any) -> bool:
    if not isinstance(trace, dict):
        return False
    if not _is_static_group_candidate_marker_trace(trace):
        return False
    return _is_population_layer_label(_trace_group_label(trace))


def _is_static_group_candidate_marker_trace(trace: Any) -> bool:
    if not isinstance(trace, dict):
        return False
    if trace.get("metroliza_static_group_layer_index") is not None:
        return False
    if trace.get("metroliza_static_population_layer_index") is not None:
        return False
    meta = trace.get("meta") if isinstance(trace.get("meta"), dict) else {}
    role = str(meta.get("metroliza_role") or "").casefold()
    if role in {"static_group_layer", "static_population_layer"}:
        return False
    trace_type = str(trace.get("type") or "").casefold()
    mode = str(trace.get("mode") or "").casefold()
    return trace_type == "scatter" and "markers" in mode


def _is_static_population_candidate_marker_trace(trace: Any) -> bool:
    return _is_static_group_candidate_marker_trace(trace)


def _trace_group_label(trace: dict[str, Any]) -> str:
    meta = trace.get("meta") if isinstance(trace.get("meta"), dict) else {}
    for candidate in (
        meta.get("metroliza_legend_label"),
        meta.get("metroliza_series_id"),
        trace.get("name"),
    ):
        label = _strip_group_count_suffix(str(candidate or "").strip())
        if label:
            return label
    return "POPULATION"


def _population_trace_label(trace: dict[str, Any]) -> str:
    return _trace_group_label(trace)


def _trace_point_count(trace: Any) -> int:
    if not isinstance(trace, dict):
        return 0
    x_values = trace.get("x")
    y_values = trace.get("y")
    if not isinstance(x_values, list) or not isinstance(y_values, list):
        return 0
    return min(len(x_values), len(y_values))


def _trace_color(trace: dict[str, Any]) -> str | None:
    marker = trace.get("marker") if isinstance(trace.get("marker"), dict) else {}
    color = marker.get("color")
    if isinstance(color, str) and color.strip():
        return color.strip()
    line = trace.get("line") if isinstance(trace.get("line"), dict) else {}
    color = line.get("color")
    if isinstance(color, str) and color.strip():
        return color.strip()
    return None


def _static_population_marker_size(trace: dict[str, Any]) -> float:
    marker = trace.get("marker") if isinstance(trace.get("marker"), dict) else {}
    raw_value = marker.get("size")
    if isinstance(raw_value, list) and raw_value:
        raw_value = raw_value[0]
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        parsed = 4.5
    if not np.isfinite(parsed):
        parsed = 4.5
    return min(18.0, max(5.0, parsed * 1.25))


def _static_population_opacity(trace: dict[str, Any]) -> float:
    marker = trace.get("marker") if isinstance(trace.get("marker"), dict) else {}
    raw_value = marker.get("opacity", trace.get("opacity"))
    if isinstance(raw_value, list) and raw_value:
        raw_value = raw_value[0]
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        parsed = 0.62
    if not np.isfinite(parsed):
        parsed = 0.62
    parsed = min(1.0, max(0.0, parsed))
    return min(1.0, max(0.62, 0.36 + parsed * 0.64))


def _datetime_series_to_epoch_ms(values: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(values, errors="coerce", utc=True)
    if not isinstance(parsed, pd.Series):
        parsed = pd.Series(parsed, index=values.index)
    valid_mask = parsed.notna()
    # Pandas may keep parsed datetimes at ns/us/ms resolution depending on the input and
    # version. Convert through an explicit UTC millisecond dtype so Plotly date math stays
    # stable across pandas releases.
    utc_naive = parsed.dt.tz_convert("UTC").dt.tz_localize(None)
    epoch_ms = utc_naive.astype("datetime64[ms]").astype("int64").astype(float)
    return epoch_ms.where(valid_mask, np.nan)


def _coerce_trace_xy(trace: dict[str, Any]) -> pd.DataFrame:
    x_values = trace.get("x")
    y_values = trace.get("y")
    if not isinstance(x_values, list) or not isinstance(y_values, list):
        return pd.DataFrame(columns=["__x_numeric", "__y", "__x_mode"])
    pair_count = min(len(x_values), len(y_values))
    raw = pd.DataFrame({"__x_raw": x_values[:pair_count], "__y_raw": y_values[:pair_count]})
    y_series = pd.to_numeric(raw["__y_raw"], errors="coerce")
    non_null_x = int(raw["__x_raw"].notna().sum())
    x_numeric_candidate = pd.to_numeric(raw["__x_raw"], errors="coerce")
    numeric_count = int(x_numeric_candidate.notna().sum())
    if (
        not pd.api.types.is_datetime64_any_dtype(raw["__x_raw"])
        and numeric_count
        and numeric_count >= max(1, int(non_null_x * 0.8))
    ):
        x_numeric = x_numeric_candidate
        mode = "linear"
        valid_mask = x_numeric.notna() & y_series.notna()
    else:
        x_datetime = pd.to_datetime(raw["__x_raw"], errors="coerce", utc=True)
        datetime_count = int(x_datetime.notna().sum())
        if datetime_count and datetime_count >= max(1, int(non_null_x * 0.8)):
            x_numeric = _datetime_series_to_epoch_ms(raw["__x_raw"])
            mode = "date"
            valid_mask = x_datetime.notna() & y_series.notna()
        else:
            x_numeric = x_numeric_candidate
            mode = "linear"
            valid_mask = x_numeric.notna() & y_series.notna()
    result = pd.DataFrame(
        {
            "__x_numeric": x_numeric.loc[valid_mask].astype(float),
            "__y": y_series.loc[valid_mask].astype(float),
        }
    )
    result = result.replace([np.inf, -np.inf], np.nan).dropna()
    result["__x_mode"] = mode
    return result

def _plotly_trace_axis_bounds(traces: list[Any]) -> dict[str, Any] | None:
    prepared = [
        xy
        for trace in traces
        if isinstance(trace, dict) and str(trace.get("type") or "").casefold() == "scatter"
        if not (xy := _coerce_trace_xy(trace)).empty
    ]
    if not prepared:
        return None
    x_modes = {str(xy["__x_mode"].iloc[0]) for xy in prepared}
    if len(x_modes) != 1:
        return None
    x_min = min(float(xy["__x_numeric"].min()) for xy in prepared)
    x_max = max(float(xy["__x_numeric"].max()) for xy in prepared)
    y_min = min(float(xy["__y"].min()) for xy in prepared)
    y_max = max(float(xy["__y"].max()) for xy in prepared)
    x_mode = next(iter(x_modes))
    x_min, x_max = _normalize_x_axis_bounds(x_min, x_max, mode=x_mode)
    y_min, y_max = _normalize_y_axis_bounds(y_min, y_max)
    return {
        "x_mode": x_mode,
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
    }


def _axis_bounds_with_xy_frame(
    bounds: dict[str, Any],
    xy: pd.DataFrame,
) -> dict[str, Any]:
    if xy.empty:
        return dict(bounds)
    merged = dict(bounds)
    merged["x_min"] = min(float(bounds["x_min"]), float(xy["__x_numeric"].min()))
    merged["x_max"] = max(float(bounds["x_max"]), float(xy["__x_numeric"].max()))
    merged["y_min"] = min(float(bounds["y_min"]), float(xy["__y"].min()))
    merged["y_max"] = max(float(bounds["y_max"]), float(xy["__y"].max()))
    merged["x_min"], merged["x_max"] = _normalize_x_axis_bounds(
        float(merged["x_min"]),
        float(merged["x_max"]),
        mode=str(merged.get("x_mode") or "linear"),
    )
    if _axis_range_is_degenerate(float(merged["y_min"]), float(merged["y_max"])):
        merged["y_min"] = float(merged["y_min"]) - 0.5
        merged["y_max"] = float(merged["y_max"]) + 0.5
    return merged


def _static_population_source_xy(option: dict[str, Any]) -> pd.DataFrame:
    source = option.get(_STATIC_GROUP_SOURCE_XY_KEY)
    if not isinstance(source, pd.DataFrame):
        source = option.get(_STATIC_POPULATION_SOURCE_XY_KEY)
    if isinstance(source, pd.DataFrame):
        required = {"__x_numeric", "__y", "__x_mode"}
        if required.issubset(source.columns):
            return source.replace([np.inf, -np.inf], np.nan).dropna(
                subset=["__x_numeric", "__y"]
            )
    return pd.DataFrame(columns=["__x_numeric", "__y", "__x_mode"])


def _append_static_population_layout_image(
    layout: dict[str, Any],
    *,
    png_bytes: bytes,
    label: str,
    color: str,
    bounds: dict[str, Any],
) -> int:
    images = layout.setdefault("images", [])
    if not isinstance(images, list):
        images = []
        layout["images"] = images
    image_index = len(images)
    x_mode = str(bounds.get("x_mode") or "linear")
    images.append(
        {
            "source": "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii"),
            "xref": "x",
            "yref": "y",
            "x": _display_x_value(float(bounds["x_min"]), mode=x_mode),
            "y": float(bounds["y_max"]),
            "sizex": float(bounds["x_max"]) - float(bounds["x_min"]),
            "sizey": float(bounds["y_max"]) - float(bounds["y_min"]),
            "xanchor": "left",
            "yanchor": "top",
            "sizing": "stretch",
            "layer": "below",
            "opacity": 1.0,
            "visible": True,
            "metroliza_static_group_layer_color": color,
            "metroliza_static_group_layer": True,
            "metroliza_static_group_layer_label": label,
            "metroliza_static_population_layer_color": color,
            "metroliza_static_population_layer": True,
            "metroliza_static_population_layer_label": label,
        }
    )
    return image_index


def _static_population_layer_proxy_trace(
    *,
    label: str,
    color: str,
    image_index: int,
    render_strategy: str = "marker_static",
    view_bounds: dict[str, Any] | None = None,
    image_bounds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target_id = f"series:{normalize_population_label_key(label)}"
    role = "static_population_layer" if _is_population_layer_label(label) else "static_group_layer"
    x_values: list[Any] = [None]
    y_values: list[Any] = [None]
    if view_bounds:
        x_mode = str(view_bounds.get("x_mode") or "linear")
        x_values = [
            _display_x_value(float(view_bounds["x_min"]), mode=x_mode),
            _display_x_value(float(view_bounds["x_max"]), mode=x_mode),
        ]
        y_values = [float(view_bounds["y_min"]), float(view_bounds["y_max"])]
    return {
        "type": "scatter",
        "mode": "markers",
        "name": f"{label} static layer",
        "x": x_values,
        "y": y_values,
        "showlegend": True,
        "hoverinfo": "skip",
        "opacity": 0.001,
        "marker": {
            "color": color,
            "size": 0.1,
            "symbol": "circle",
            "opacity": 0.001,
        },
        "meta": {
            "metroliza_trace_schema": "metroliza.plotly_trace.v1",
            "metroliza_role": role,
            "metroliza_target_id": target_id,
            "metroliza_series_id": normalize_population_label_key(label),
            "metroliza_legend_label": label,
            "metroliza_render_strategy": render_strategy,
            "metroliza_resolved_color": color,
            "metroliza_chart_kind": "scatter",
            "metroliza_style_capabilities": [],
        },
        "metroliza_static_group_layer_index": int(image_index),
        "metroliza_static_group_layer_label": label,
        "metroliza_static_group_layer_color": color,
        "metroliza_static_group_render_strategy": render_strategy,
        "metroliza_static_population_layer_index": int(image_index),
        "metroliza_static_population_layer_label": label,
        "metroliza_static_population_layer_color": color,
        "metroliza_static_population_render_strategy": render_strategy,
        "metroliza_static_population_view_bounds": dict(view_bounds or {}),
        "metroliza_static_population_image_bounds": dict(image_bounds or view_bounds or {}),
    }


def normalize_population_label_key(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _strip_group_count_suffix(label).casefold()).strip("-")


def _apply_static_population_axis_ranges(layout: dict[str, Any], bounds: dict[str, Any]) -> None:
    x_mode = str(bounds.get("x_mode") or "linear")
    xaxis = layout.setdefault("xaxis", {})
    if isinstance(xaxis, dict):
        if x_mode == "date":
            xaxis["type"] = "date"
        xaxis["range"] = [
            _display_x_value(float(bounds["x_min"]), mode=x_mode),
            _display_x_value(float(bounds["x_max"]), mode=x_mode),
        ]
        xaxis["autorange"] = False
    yaxis = layout.setdefault("yaxis", {})
    if isinstance(yaxis, dict):
        yaxis["range"] = [float(bounds["y_min"]), float(bounds["y_max"])]
        yaxis["autorange"] = False


def _copy_manifest_with_plotly_budget(
    manifest: dict[str, Any],
    *,
    count_budget: int | None,
    json_bytes_budget: int | None,
    _owned_manifest: bool = False,
    _spec_sizes: list[tuple[int, int]] | None = None,
) -> tuple[dict[str, Any], str, str]:
    rendered_manifest = manifest if _owned_manifest else copy_dashboard_manifest_for_render(
        manifest,
        private_optimization_keys=(_STATIC_POPULATION_SOURCE_XY_KEY,),
    )
    if not _is_over_plotly_count_budget(
        _count_plotly_specs(rendered_manifest) if _spec_sizes is None else len(_spec_sizes),
        count_budget,
    ) and not _is_over_plotly_json_budget(
        (_measure_plotly_specs_json_bytes(rendered_manifest) if _spec_sizes is None
         else sum(size for size, _index in _spec_sizes)),
        json_bytes_budget,
    ):
        return rendered_manifest, "within_budget", ""

    charts = rendered_manifest.get("charts") if isinstance(rendered_manifest.get("charts"), list) else []
    candidates: list[tuple[int, int]] = [] if _spec_sizes is None else _spec_sizes
    if _spec_sizes is None:
        for index, chart in enumerate(charts):
            if not isinstance(chart, dict):
                continue
            plotly_spec = chart.get("plotly_spec")
            if isinstance(plotly_spec, dict) and plotly_spec:
                candidates.append((_measure_plotly_spec_json_bytes(plotly_spec), index))
    kept_indexes: set[int] = set()
    current_count = 0
    current_bytes = 0
    for spec_size, index in candidates:
        if count_budget is not None and current_count >= count_budget:
            continue
        if json_bytes_budget is not None and current_bytes + spec_size > json_bytes_budget:
            continue
        kept_indexes.add(index)
        current_count += 1
        current_bytes += spec_size
    omitted_indexes = {index for _spec_size, index in candidates if index not in kept_indexes}
    if omitted_indexes:
        note = (
            "Interactive chart replaced with an image snapshot because this chart would make "
            "the saved dashboard too large; summary content remains available."
        )
        for index in omitted_indexes:
            chart = charts[index]
            if isinstance(chart, dict):
                _omit_chart_plotly_spec(chart, note_message=note)
    reasons = []
    if _is_over_plotly_count_budget(
        _count_plotly_specs(manifest) if _spec_sizes is None else len(_spec_sizes), count_budget,
    ):
        reasons.append(f"spec_count>{count_budget}")
    if _is_over_plotly_json_budget(
        (_measure_plotly_specs_json_bytes(manifest) if _spec_sizes is None
         else sum(size for size, _index in _spec_sizes)), json_bytes_budget,
    ):
        reasons.append(f"serialized_json_bytes>{json_bytes_budget}")
    return rendered_manifest, "over_budget", ",".join(reasons)


def _resolve_bundled_plotly_js_path() -> Path:
    return PLOTLY_ASSET_SOURCE


def _copy_plotly_runtime_asset(asset_directory: Path) -> str | None:
    return copy_plotly_runtime_assets(_resolve_bundled_plotly_js_path(), asset_directory)


def _copy_manifest_without_plotly_specs(
    manifest: dict[str, Any],
    *,
    note_message: str | None = None,
) -> dict[str, Any]:
    note = note_message or (
        "Interactive chart replaced with an image snapshot because the dashboard would "
        "otherwise be too large; summary and statistics remain available."
    )
    pruned_manifest = dict(manifest)
    summary = manifest.get("summary")
    if isinstance(summary, dict):
        pruned_manifest["summary"] = dict(summary)
    charts = manifest.get("charts") if isinstance(manifest.get("charts"), list) else []
    pruned_charts: list[Any] = []
    for chart in charts:
        if not isinstance(chart, dict):
            pruned_charts.append(chart)
            continue
        chart_copy = dict(chart)
        if not isinstance(chart.get("plotly_spec"), dict):
            pruned_charts.append(chart_copy)
            continue
        _omit_chart_plotly_spec(chart_copy, note_message=note)
        pruned_charts.append(chart_copy)
    pruned_manifest["charts"] = pruned_charts
    return pruned_manifest


def _omit_chart_plotly_spec(chart: dict[str, Any], *, note_message: str) -> None:
    chart.pop("plotly_spec", None)
    raw_notes = chart.get("notes")
    notes = list(raw_notes) if isinstance(raw_notes, list) else []
    if note_message not in notes:
        notes.append(note_message)
    chart["notes"] = notes


def _apply_dashboard_interactivity_summary(
    manifest: dict[str, Any],
    interactivity: dict[str, int | str],
    *,
    population_layer_summary: dict[str, Any] | None = None,
) -> None:
    summary = manifest.get("summary")
    if not isinstance(summary, dict):
        return
    summary["dashboard_interactivity"] = {
        "mode": str(interactivity.get("mode") or "auto"),
        "sample_size": int(interactivity.get("sample_size") or DASHBOARD_RAW_POINT_LIMIT),
        "population_layer_mode": str(interactivity.get("population_layer_mode") or "auto"),
        "large_group_layer_mode": str(
            interactivity.get("large_group_layer_mode")
            or interactivity.get("population_layer_mode")
            or "auto"
        ),
        "large_group_static_threshold": int(interactivity.get("large_group_static_threshold") or 5_000),
        "large_group_total_static_threshold": int(
            interactivity.get("large_group_total_static_threshold") or 50_000
        ),
        "size_limit_mode": str(interactivity.get("size_limit_mode") or "default"),
        "size_limit_mb": int(interactivity.get("size_limit_mb") or 0),
    }
    if population_layer_summary:
        summary["static_population_layer"] = dict(population_layer_summary)
        summary["static_group_layers"] = dict(population_layer_summary)


def _apply_plotly_budget_summary(
    manifest: dict[str, Any],
    *,
    status: str,
    reason: str,
    spec_count: int,
    embedded_spec_count: int,
    serialized_json_bytes: int,
    embedded_serialized_json_bytes: int,
    spec_count_budget: int | None,
    serialized_json_bytes_budget: int | None,
) -> None:
    summary = manifest.get("summary")
    if not isinstance(summary, dict):
        return
    summary["plotly_budget_status"] = status
    if reason:
        summary["plotly_budget_reason"] = reason
    else:
        summary.pop("plotly_budget_reason", None)
    summary["plotly_budget"] = {
        "status": status,
        "reason": reason,
        "plotly_spec_count": int(spec_count),
        "embedded_plotly_spec_count": int(embedded_spec_count),
        "replaced_plotly_spec_count": max(0, int(spec_count) - int(embedded_spec_count)),
        "serialized_json_bytes": int(serialized_json_bytes),
        "embedded_serialized_json_bytes": int(embedded_serialized_json_bytes),
        "spec_count_budget": _budget_summary_value(spec_count_budget),
        "serialized_json_bytes_budget": _budget_summary_value(serialized_json_bytes_budget),
    }


def _apply_plotly_runtime_summary(
    manifest: dict[str, Any],
    *,
    status: str,
) -> None:
    summary = manifest.get("summary")
    if isinstance(summary, dict):
        summary["plotly_runtime_status"] = status


def _build_time_series_charts(
    metric: ProductionMetricSelection,
    *,
    raw_frame: pd.DataFrame,
    static_population_source_frame: pd.DataFrame | None = None,
    aggregate_frame: pd.DataFrame,
    aggregation: ProductionAggregationState,
    group_columns: list[str] | None = None,
    plotly_visual_settings: dict[str, Any] | None = None,
    group_colors: dict[str, str] | None = None,
    include_plotly_specs: bool = True,
    population_layer_mode: str = "auto",
    cancel_check=None,
) -> list[dict[str, Any]]:
    method = aggregation.aggregation_methods[0] if aggregation.aggregation_methods else "mean"
    aggregate_metric = f"{metric.field_name}__{method}"
    group_columns = group_columns or []
    charts: list[dict[str, Any]] = []
    raw_point_count = _time_series_point_count(
        raw_frame,
        x_column="process_datetime",
        y_column=metric.field_name,
    )
    static_population_options = _time_series_optimization_options(
        raw_frame,
        static_population_source_frame=static_population_source_frame,
        x_column="process_datetime",
        y_column=metric.field_name,
        group_columns=group_columns,
        default_name=metric.display_label,
    )
    use_hybrid_raw = (
        str(population_layer_mode or "auto").strip().casefold() != "interactive"
        and raw_point_count > DASHBOARD_RAW_POINT_LIMIT
    )
    raw_with_markers_x_axis_title = _raw_with_markers_x_axis_title(aggregation)
    if (
        aggregation.is_aggregated
        and not aggregate_frame.empty
        and "time_bucket_start" in aggregate_frame.columns
        and aggregate_metric in aggregate_frame.columns
        and all(column in aggregate_frame.columns for column in group_columns)
    ):
        traces = _time_series_traces(
            aggregate_frame,
            x_column="time_bucket_start",
            y_column=aggregate_metric,
            group_columns=group_columns,
            default_name=f"{metric.display_label} ({method})",
            time_bucket=aggregation.time_bucket,
            _materialize=include_plotly_specs,
        )
        if traces:
            _raise_if_cancelled(cancel_check)
            charts.append(
                _chart_payload(
                    chart_id=f"time-series-{metric.field_name}-aggregated",
                    title=f"{metric.display_label} over time ({method})",
                    chart_type="time_series",
                    data=traces,
                    layout={
                        "xaxis": {"title": _bucket_axis_title(aggregation.time_bucket)},
                        "yaxis": {"title": f"{metric.display_label} ({method})"},
                        "hovermode": "x unified",
                    },
                    plotly_visual_settings=plotly_visual_settings,
                    include_plotly_specs=include_plotly_specs,
                )
            )
            overlay_traces = _time_series_traces(
                aggregate_frame,
                x_column="time_bucket_start",
                y_column=aggregate_metric,
                group_columns=group_columns,
                default_name=f"{metric.display_label} aggregate",
                group_colors=group_colors,
                time_bucket=None if use_hybrid_raw else aggregation.time_bucket,
                aggregate_marker=True,
                _materialize=include_plotly_specs or use_hybrid_raw,
            )
            if use_hybrid_raw:
                hybrid = _build_hybrid_time_series_chart(
                    metric,
                    raw_frame=raw_frame,
                    static_population_source_frame=static_population_source_frame,
                    aggregate_traces=overlay_traces,
                    group_columns=group_columns,
                    chart_id=f"time-series-{metric.field_name}-raw-aggregate",
                    title=f"{metric.display_label} raw values with {method} markers",
                    chart_type="time_series_raw_aggregate",
                    x_axis_title=raw_with_markers_x_axis_title,
                    y_axis_title=metric.display_label,
                    plotly_visual_settings=plotly_visual_settings,
                    group_colors=group_colors,
                    include_plotly_specs=include_plotly_specs,
                )
                if hybrid:
                    _raise_if_cancelled(cancel_check)
                    charts.append(hybrid)
                return charts
            raw_traces = _time_series_traces(
                raw_frame,
                x_column="process_datetime",
                y_column=metric.field_name,
                group_columns=group_columns,
                default_name=metric.display_label,
                _materialize=include_plotly_specs,
            )
            raw_traces.extend(overlay_traces)
            if raw_traces:
                _raise_if_cancelled(cancel_check)
                charts.append(
                    _chart_payload(
                        chart_id=f"time-series-{metric.field_name}-raw-aggregate",
                        title=f"{metric.display_label} raw values with {method} markers",
                        chart_type="time_series_raw_aggregate",
                        data=raw_traces,
                        layout={
                            "xaxis": {"title": raw_with_markers_x_axis_title},
                            "yaxis": {"title": metric.display_label},
                            "hovermode": "closest",
                        },
                        plotly_visual_settings=plotly_visual_settings,
                        include_plotly_specs=include_plotly_specs,
                        optimization_options=static_population_options,
                    )
                )
        return charts

    if use_hybrid_raw:
        hybrid = _build_hybrid_time_series_chart(
            metric,
            raw_frame=raw_frame,
            static_population_source_frame=static_population_source_frame,
            aggregate_traces=_display_aggregate_time_series_traces(
                raw_frame,
                x_column="process_datetime",
                y_column=metric.field_name,
                group_columns=group_columns,
                default_name=f"{metric.display_label} aggregate",
                group_colors=group_colors,
            ),
            group_columns=group_columns,
            chart_id=f"time-series-{metric.field_name}",
            title=f"{metric.display_label} over time",
            chart_type="time_series",
            x_axis_title="Process time",
            y_axis_title=metric.display_label,
            plotly_visual_settings=plotly_visual_settings,
            group_colors=group_colors,
            include_plotly_specs=include_plotly_specs,
        )
        return [hybrid] if hybrid else []

    traces = _time_series_traces(
        raw_frame,
        x_column="process_datetime",
        y_column=metric.field_name,
        group_columns=group_columns,
        default_name=metric.display_label,
        _materialize=include_plotly_specs,
    )
    if not traces:
        return []
    # Keep the legacy compact caption without changing the grouping used by
    # aggregation, statistics or static layers.
    if (
        group_columns == ["GROUP"] and not group_colors and len(traces) == 1
        and not (plotly_visual_settings or {}).get("schema")
        and not _is_population_layer_label(traces[0]["name"])
    ):
        traces[0]["name"] = metric.display_label
    return [
        _chart_payload(
            chart_id=f"time-series-{metric.field_name}",
            title=f"{metric.display_label} over time",
            chart_type="time_series",
            data=traces,
            layout={
                "xaxis": {"title": "Process time"},
                "yaxis": {"title": metric.display_label},
                "hovermode": "x unified",
            },
            plotly_visual_settings=plotly_visual_settings,
            include_plotly_specs=include_plotly_specs,
            optimization_options=static_population_options,
        )
    ]


def _build_histogram_chart(
    metric: ProductionMetricSelection,
    frame: pd.DataFrame,
    *,
    group_columns: list[str] | None = None,
    plotly_visual_settings: dict[str, Any] | None = None,
    group_colors: dict[str, str] | None = None,
    include_plotly_specs: bool = True,
) -> dict[str, Any]:
    groups = _plot_groups(frame, group_columns=group_columns)
    image_groups, sampling_note = _sample_plot_groups_for_static_image(
        groups,
        metric.field_name,
        seed_parts=("histogram", metric.field_name),
    )
    stats_tables = _histogram_stats_tables(metric, groups)
    plotly_spec = None
    if include_plotly_specs:
        plotly_spec = _build_plotstats_histogram_spec(
            metric,
            image_groups,
            title=f"{metric.display_label} distribution",
            stats_tables=stats_tables,
            plotly_visual_settings=plotly_visual_settings,
            group_colors=group_colors,
        )
    image = _render_distribution_image(
        metric, frame, chart_type="histogram", groups=image_groups, group_colors=group_colors,
    )
    if not stats_tables and not image and plotly_spec is None:
        return {}
    chart = _static_chart_payload(
        chart_id=f"histogram-{metric.field_name}",
        title=f"{metric.display_label} distribution",
        chart_type="histogram",
        group_labels=[label for label, _group in groups],
        image=image,
        stats_tables=stats_tables,
        notes=([sampling_note] if sampling_note else []),
    )
    if plotly_spec is not None:
        chart["plotly_spec"] = plotly_spec
    return chart


def _build_distribution_chart(
    metric: ProductionMetricSelection,
    frame: pd.DataFrame,
    *,
    chart_type: str,
    group_columns: list[str] | None = None,
    plotly_visual_settings: dict[str, Any] | None = None,
    group_colors: dict[str, str] | None = None,
    include_plotly_specs: bool = True,
) -> dict[str, Any]:
    groups = _plot_groups(frame, group_columns=group_columns)
    image_groups, sampling_note = _sample_plot_groups_for_static_image(
        groups,
        metric.field_name,
        seed_parts=(chart_type, metric.field_name),
    )
    plotly_spec = None
    if include_plotly_specs:
        plotly_spec = _build_plotstats_distribution_spec(
            metric,
            image_groups,
            chart_type=chart_type,
            title=f"{metric.display_label} {chart_type}",
            plotly_visual_settings=plotly_visual_settings,
        )
    image = _render_distribution_image(
        metric, frame, chart_type=chart_type, groups=image_groups, group_colors=group_colors,
    )
    if not image and plotly_spec is None:
        return {}
    chart = _static_chart_payload(
        chart_id=f"{chart_type}-{metric.field_name}",
        title=f"{metric.display_label} {chart_type}",
        chart_type=chart_type,
        group_labels=[label for label, _group in groups],
        image=image,
        notes=([sampling_note] if sampling_note else []),
    )
    if plotly_spec is not None:
        chart["plotly_spec"] = plotly_spec
    return chart


def _build_plotstats_histogram_spec(
    metric: ProductionMetricSelection,
    groups: list[tuple[str, pd.DataFrame]],
    *,
    title: str,
    stats_tables: list[dict[str, Any]],
    plotly_visual_settings: dict[str, Any] | None = None,
    group_colors: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    payload_groups: list[dict[str, Any]] = []
    all_values: list[float] = []
    for label, group in groups:
        if metric.field_name not in group.columns:
            continue
        values = _finite_numeric_values(group[metric.field_name])
        if not values:
            continue
        payload_groups.append({"group": str(label), "values": values})
        all_values.extend(values)
    if not all_values:
        return None
    bin_count = int(resolve_histogram_bin_count(all_values).get("bin_count") or 0)
    payload: dict[str, Any] = {
        "type": "histogram",
        "title": title,
        "limits": _plotstats_metric_limits(metric),
        "style": {"axis_label_x": metric.display_label, "axis_label_y": "Frequency (%)"},
    }
    if len(payload_groups) == 1 and not _assigned_group_color(group_colors, payload_groups[0]["group"]):
        payload["values"] = payload_groups[0]["values"]
    else:
        payload["groups"] = payload_groups
    if bin_count > 0:
        payload["bin_count"] = bin_count
    if stats_tables:
        payload["summary_table_rows"] = list(stats_tables[0].get("rows") or [])
    if plotly_visual_settings:
        payload["plotly_visual_settings"] = dict(plotly_visual_settings)
    spec = build_dashboard_plotly_spec(
        payload,
        title=title,
        theme=metroliza_dashboard_plotstats_theme(),
        static=False,
    )
    if spec and plotly_visual_settings:
        apply_dashboard_visual_settings(
            spec,
            payload=payload,
            visual_settings=plotly_visual_settings,
            theme=metroliza_dashboard_plotstats_theme(),
        )
    if spec:
        _apply_histogram_tick_readability(spec)
    return spec


def _build_plotstats_distribution_spec(
    metric: ProductionMetricSelection,
    groups: list[tuple[str, pd.DataFrame]],
    *,
    chart_type: str,
    title: str,
    plotly_visual_settings: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    labels: list[str] = []
    series: list[list[float]] = []
    for label, group in groups:
        if metric.field_name not in group.columns:
            continue
        values = _finite_numeric_values(group[metric.field_name])
        if not values:
            continue
        labels.append(str(label))
        series.append(values)
    if not series:
        return None

    if chart_type == "violin":
        payload_type = "distribution"
        render_mode = "violin"
    elif chart_type == "box":
        payload_type = "iqr"
        render_mode = "iqr"
    else:
        return None

    payload = {
        "type": payload_type,
        "render_mode": render_mode,
        "title": title,
        "labels": labels,
        "series": series,
        "limits": _plotstats_metric_limits(metric),
        "x_label": "Groups",
        "y_label": metric.display_label,
        "style": {"axis_label_x": "Groups", "axis_label_y": metric.display_label},
    }
    if plotly_visual_settings:
        payload["plotly_visual_settings"] = dict(plotly_visual_settings)
    spec = build_dashboard_plotly_spec(
        payload,
        title=title,
        theme=metroliza_dashboard_plotstats_theme(),
        static=False,
    )
    if spec and plotly_visual_settings:
        apply_dashboard_visual_settings(
            spec,
            payload=payload,
            visual_settings=plotly_visual_settings,
            theme=metroliza_dashboard_plotstats_theme(),
        )
    return spec


def _plotstats_metric_limits(metric: ProductionMetricSelection) -> dict[str, float | None]:
    lsl = _coerce_optional_float(metric.lsl)
    usl = _coerce_optional_float(metric.usl)
    nominal = ((lsl + usl) / 2.0) if lsl is not None and usl is not None and lsl <= usl else None
    return {"lsl": lsl, "nominal": nominal, "usl": usl}


def _raw_with_markers_x_axis_title(aggregation: ProductionAggregationState) -> str:
    if aggregation.is_aggregated and aggregation.time_bucket != "none":
        return _bucket_axis_title(aggregation.time_bucket)
    return "Process time"


def _apply_histogram_tick_readability(spec: dict[str, Any]) -> None:
    layout = spec.setdefault("layout", {})
    if not isinstance(layout, dict):
        return
    xaxis = layout.setdefault("xaxis", {})
    if not isinstance(xaxis, dict):
        return
    xaxis["tickformat"] = ".4~g"
    xaxis["tickfont"] = {"size": 10}
    xaxis["tickangle"] = -30
    xaxis["automargin"] = True
    title = xaxis.get("title")
    if isinstance(title, dict):
        title["standoff"] = max(int(title.get("standoff") or 0), 20)
    elif title:
        xaxis["title"] = {"text": str(title), "standoff": 20}
    else:
        xaxis["title"] = {"text": "", "standoff": 20}
    margin = layout.setdefault("margin", {})
    if isinstance(margin, dict):
        margin["b"] = max(int(margin.get("b") or 0), 92)


def _coerce_optional_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _finite_numeric_values(series: pd.Series) -> list[float]:
    values = pd.to_numeric(series, errors="coerce").dropna().to_numpy(dtype=float)
    values = values[np.isfinite(values)]
    return [float(value) for value in values.tolist()]


def _build_hybrid_time_series_chart(
    metric: ProductionMetricSelection,
    *,
    raw_frame: pd.DataFrame,
    static_population_source_frame: pd.DataFrame | None = None,
    aggregate_traces: list[dict[str, Any]],
    group_columns: list[str],
    chart_id: str,
    title: str,
    chart_type: str,
    x_axis_title: str,
    y_axis_title: str,
    plotly_visual_settings: dict[str, Any] | None = None,
    group_colors: dict[str, str] | None = None,
    include_plotly_specs: bool = True,
) -> dict[str, Any]:
    optimization_options = _time_series_optimization_options(
        raw_frame,
        static_population_source_frame=static_population_source_frame,
        x_column="process_datetime",
        y_column=metric.field_name,
        group_columns=group_columns,
        default_name=metric.display_label,
    )
    raw_layers, sampling_note, raw_bounds = _time_series_raw_image_layers(
        raw_frame,
        x_column="process_datetime",
        y_column=metric.field_name,
        group_columns=group_columns,
        default_name=metric.display_label,
        seed_parts=(chart_id, metric.field_name),
        plotly_visual_settings=plotly_visual_settings,
        group_colors=group_colors,
        chart_type=chart_type,
    )
    if raw_layers:
        layout_images = [layer["image"] for layer in raw_layers]
        raw_legend_traces = _raw_layer_legend_traces(raw_layers)
    else:
        layout_images = []
        raw_legend_traces = []
    traces = raw_legend_traces + list(aggregate_traces)
    if not traces:
        return {}
    layout = {
        "xaxis": {"title": x_axis_title},
        "yaxis": {"title": y_axis_title},
        "hovermode": "closest",
    }
    bounds = _hybrid_chart_axis_bounds(raw_bounds=raw_bounds, aggregate_traces=aggregate_traces)
    if bounds:
        layout["xaxis"]["range"] = bounds["x_range"]
        layout["xaxis"]["autorange"] = False
        layout["yaxis"]["range"] = bounds["y_range"]
        layout["yaxis"]["autorange"] = False
    if layout_images:
        layout["images"] = layout_images
    chart = _chart_payload(
        chart_id=chart_id,
        title=title,
        chart_type=chart_type,
        data=traces,
        layout=layout,
        plotly_visual_settings=plotly_visual_settings,
        include_plotly_specs=include_plotly_specs,
    )
    if sampling_note:
        chart["notes"] = [sampling_note]
    if optimization_options:
        chart["optimization_options"] = optimization_options
    return chart


def _time_series_optimization_options(
    frame: pd.DataFrame,
    *,
    static_population_source_frame: pd.DataFrame | None = None,
    x_column: str,
    y_column: str,
    group_columns: list[str],
    default_name: str,
) -> list[dict[str, Any]]:
    return _static_group_layer_optimization_options(
        frame,
        static_population_source_frame=static_population_source_frame,
        x_column=x_column,
        y_column=y_column,
        group_columns=group_columns,
        default_name=default_name,
    )


def _static_group_layer_optimization_options(
    frame: pd.DataFrame,
    *,
    static_population_source_frame: pd.DataFrame | None = None,
    x_column: str,
    y_column: str,
    group_columns: list[str],
    default_name: str,
) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    source_groups: dict[str, pd.DataFrame] = {}
    if static_population_source_frame is not None and not static_population_source_frame.empty:
        source_groups = {
            _normalize_group_label(label): group
            for label, group in _grouped_frames(
                static_population_source_frame,
                group_columns,
                default_name=default_name,
            )
        }
    for group_label, population_frame in _grouped_frames(
        frame,
        group_columns,
        default_name=default_name,
    ):
        option = _static_group_layer_optimization_option(
            group_label=group_label,
            frame=population_frame,
            source_frame=source_groups.get(_normalize_group_label(group_label)),
            x_column=x_column,
            y_column=y_column,
        )
        if option is not None:
            options.append(option)
    return options


def _static_group_layer_optimization_option(
    *,
    group_label: str,
    frame: pd.DataFrame,
    source_frame: pd.DataFrame | None = None,
    x_column: str,
    y_column: str,
) -> dict[str, Any] | None:
    source_xy = pd.DataFrame()
    if source_frame is not None and not source_frame.empty:
        source_xy = _coerce_time_series_xy(
            source_frame,
            x_column=x_column,
            y_column=y_column,
        )
    point_count = _time_series_point_count(
        frame,
        x_column=x_column,
        y_column=y_column,
    )
    source_point_count = max(int(point_count), int(len(source_xy.index)))
    if source_point_count <= DASHBOARD_RAW_POINT_LIMIT and (
        source_xy.empty or len(source_xy.index) <= int(point_count)
    ):
        return None
    option: dict[str, Any] = {
        "id": (
            STATIC_POPULATION_LAYER_OPTIMIZATION
            if _is_population_layer_label(group_label)
            else STATIC_GROUP_LAYER_OPTIMIZATION
        ),
        "available": True,
        "reason": "group_raw_points_exceed_interactive_limit",
        "group_label": group_label,
        "source_point_count": int(source_point_count),
        "sample_point_limit": int(DASHBOARD_RAW_POINT_LIMIT),
    }
    if not source_xy.empty and len(source_xy.index) > int(point_count):
        option[_STATIC_GROUP_SOURCE_XY_KEY] = source_xy
        option[_STATIC_POPULATION_SOURCE_XY_KEY] = source_xy
        option["full_source_point_count"] = int(len(source_xy.index))
    return option


def _population_layer_group(
    frame: pd.DataFrame,
    group_columns: list[str],
    *,
    default_name: str,
) -> tuple[str, pd.DataFrame] | None:
    population_groups = [
        (label, group)
        for label, group in _grouped_frames(frame, group_columns, default_name=default_name)
        if _is_population_layer_label(label)
    ]
    if len(population_groups) == 1:
        return population_groups[0]
    if not population_groups and _frame_has_static_population_group(frame):
        return "POPULATION", frame
    return None


def _frame_has_static_population_group(frame: pd.DataFrame) -> bool:
    if "GROUP" not in frame.columns:
        return False
    labels = [
        str(label)
        for label in frame["GROUP"].dropna().unique().tolist()
        if str(label).strip()
    ]
    return bool(labels) and all(_is_population_layer_label(label) for label in labels)


def _is_population_layer_label(label: Any) -> bool:
    return _strip_group_count_suffix(str(label or "")).casefold() == "population"


def _available_chart_optimization_options(charts: list[dict[str, Any]]) -> list[str]:
    options: list[str] = []
    seen: set[str] = set()
    for chart in charts:
        chart_options = chart.get("optimization_options")
        if not isinstance(chart_options, list):
            continue
        for option in chart_options:
            if not isinstance(option, dict) or not option.get("available"):
                continue
            option_id = str(option.get("id") or "").strip()
            if not option_id or option_id in seen:
                continue
            seen.add(option_id)
            options.append(option_id)
    return options


def _time_series_point_count(
    frame: pd.DataFrame,
    *,
    x_column: str,
    y_column: str,
) -> int:
    if x_column not in frame.columns or y_column not in frame.columns:
        return 0
    y_series = pd.to_numeric(frame[y_column], errors="coerce")
    return int((frame[x_column].notna() & y_series.notna()).sum())


def _display_aggregate_time_series_traces(
    frame: pd.DataFrame,
    *,
    x_column: str,
    y_column: str,
    group_columns: list[str],
    default_name: str,
    group_colors: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    groups = _grouped_frames(frame, group_columns, default_name=default_name)
    for index, (label, group) in enumerate(groups, start=0):
        xy = _coerce_time_series_xy(group, x_column=x_column, y_column=y_column)
        if xy.empty:
            continue
        xy = xy.sort_values("__x_numeric")
        bucket_count = max(
            1,
            min(
                DASHBOARD_AGGREGATE_TRACE_TARGET_POINTS,
                int(np.ceil(len(xy.index) / max(1, DASHBOARD_RAW_POINT_LIMIT // 10))),
            ),
        )
        chunks = np.array_split(xy[["__x_numeric", "__y"]].to_numpy(dtype=float), bucket_count)
        x_values: list[Any] = []
        y_values: list[float] = []
        for chunk in chunks:
            if chunk.size == 0:
                continue
            x_mean = float(np.mean(chunk[:, 0]))
            y_mean = float(np.mean(chunk[:, 1]))
            x_values.append(_display_x_value(x_mean, mode=str(xy["__x_mode"].iloc[0])))
            y_values.append(y_mean)
        if not x_values:
            continue
        color = _plot_color(index, label)
        traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": f"{label} aggregate",
                "x": x_values,
                "y": y_values,
                **({"meta": {_MANUAL_GROUP_LABEL_KEY: label}} if group_colors else {}),
                "marker": _time_series_marker_style(
                    color=color,
                    symbol="x",
                    point_count=len(x_values),
                    aggregate_marker=True,
                ),
                "hovertemplate": (
                    f"{html.escape(label)} aggregate<br>Time=%{{x}}<br>"
                    "Mean=%{y}<extra></extra>"
                ),
            }
        )
    return traces


def _resolved_static_group_colors(
    *,
    labels: list[str],
    default_colors: dict[str, str],
    plotly_visual_settings: dict[str, Any] | None = None,
    chart_type: str = "time_series",
) -> dict[str, str]:
    if not labels:
        return {}
    colors = dict(default_colors)
    if not plotly_visual_settings:
        return colors
    style_probe = {
        "data": [
            {
                "type": "scatter",
                "mode": "markers",
                "name": label,
                "x": [None],
                "y": [None],
                "marker": {"color": colors.get(label) or _plot_color(index, label)},
                "meta": {
                    "metroliza_trace_schema": "metroliza.plotly_trace.v1",
                    "metroliza_series_id": normalize_population_label_key(label),
                    "metroliza_legend_label": label,
                    "metroliza_chart_kind": "scatter",
                },
            }
            for index, label in enumerate(labels)
        ],
        "layout": {},
        "metadata": {"kind": chart_type},
    }
    apply_dashboard_visual_settings(
        style_probe,
        visual_settings=plotly_visual_settings,
        theme=metroliza_dashboard_plotstats_theme(),
    )
    # Population-first draw order is independent of the source layer order.
    for trace in style_probe["data"]:
        resolved = _trace_color(trace)
        if resolved:
            colors[trace["name"]] = resolved
    return colors


def _time_series_raw_image_layers(
    frame: pd.DataFrame,
    *,
    x_column: str,
    y_column: str,
    group_columns: list[str],
    default_name: str,
    seed_parts: tuple[str, ...],
    plotly_visual_settings: dict[str, Any] | None = None,
    group_colors: dict[str, str] | None = None,
    chart_type: str = "time_series",
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    groups = _grouped_frames(frame, group_columns, default_name=default_name)
    prepared: list[tuple[str, pd.DataFrame]] = []
    total_points = 0
    x_modes: set[str] = set()
    for label, group in groups:
        xy = _coerce_time_series_xy(group, x_column=x_column, y_column=y_column)
        if xy.empty:
            continue
        prepared.append((label, xy))
        total_points += len(xy.index)
        x_modes.add(str(xy["__x_mode"].iloc[0]))
    if not prepared or len(x_modes) != 1:
        return [], None, None

    mode = next(iter(x_modes))
    x_min = min(float(xy["__x_numeric"].min()) for _label, xy in prepared)
    x_max = max(float(xy["__x_numeric"].max()) for _label, xy in prepared)
    y_min = min(float(xy["__y"].min()) for _label, xy in prepared)
    y_max = max(float(xy["__y"].max()) for _label, xy in prepared)
    x_min, x_max = _normalize_x_axis_bounds(x_min, x_max, mode=mode)
    y_min, y_max = _normalize_y_axis_bounds(y_min, y_max)

    allocations = _sample_allocations(
        [len(xy.index) for _label, xy in prepared],
        DASHBOARD_RAW_POINT_LIMIT,
    )
    default_colors = {
        label: _assigned_group_color(group_colors, label) or _plot_color(index, label)
        for index, (label, _xy) in enumerate(prepared)
    }
    resolved_colors = _resolved_static_group_colors(
        labels=[label for label, _xy in prepared],
        default_colors=default_colors,
        plotly_visual_settings=plotly_visual_settings,
        chart_type=chart_type,
    )
    layers: list[dict[str, Any]] = []
    sampled_points = 0
    for index, ((label, xy), allocation) in enumerate(zip(prepared, allocations, strict=False)):
        if allocation <= 0:
            continue
        source_count = len(xy.index)
        sample_count = min(source_count, allocation)
        sampled = _sample_xy_frame(
            xy,
            sample_count,
            seed=_stable_seed(*seed_parts, label),
        )
        sampled_points += len(sampled.index)
        color = resolved_colors.get(label) or default_colors[label]
        png_bytes = _render_time_series_raw_layer_png(
            sampled["__x_numeric"].to_numpy(dtype=float),
            sampled["__y"].to_numpy(dtype=float),
            x_range=(x_min, x_max),
            y_range=(y_min, y_max),
            color=color,
        )
        layers.append(
            {
                "label": label,
                "color": color,
                "source_point_count": source_count,
                "sampled_point_count": len(sampled.index),
                "image": {
                    "source": (
                        "data:image/png;base64,"
                        + base64.b64encode(png_bytes).decode("ascii")
                    ),
                    "xref": "x",
                    "yref": "y",
                    "x": _display_x_value(x_min, mode=mode),
                    "y": y_max,
                    "sizex": x_max - x_min,
                    "sizey": y_max - y_min,
                    "sizing": "stretch",
                    "layer": "below",
                    "opacity": 1.0,
                    "visible": True,
                    "metroliza_static_group_layer_color": color,
                    "metroliza_raw_layer": True,
                    "metroliza_raw_layer_label": label,
                    "metroliza_static_group_layer": True,
                    "metroliza_static_group_layer_label": label,
                    **(
                        {
                            "metroliza_static_population_layer_color": color,
                            "metroliza_static_population_layer": True,
                            "metroliza_static_population_layer_label": label,
                        }
                        if _is_population_layer_label(label)
                        else {}
                    ),
                },
            }
        )

    sampling_note = None
    if total_points > sampled_points:
        sampling_note = (
            f"Raw layer shows {sampled_points:,} randomly sampled points from "
            f"{total_points:,} rows; statistics use all rows."
        )
    raw_bounds = {
        "x_mode": mode,
        "x_min": x_min,
        "x_max": x_max,
        "y_min": y_min,
        "y_max": y_max,
    }
    return layers, sampling_note, raw_bounds


def _hybrid_chart_axis_bounds(
    *,
    raw_bounds: dict[str, Any] | None,
    aggregate_traces: list[dict[str, Any]],
) -> dict[str, list[Any]] | None:
    if not raw_bounds:
        return None
    x_mode = str(raw_bounds.get("x_mode") or "")
    try:
        x_min = float(raw_bounds["x_min"])
        x_max = float(raw_bounds["x_max"])
        y_min = float(raw_bounds["y_min"])
        y_max = float(raw_bounds["y_max"])
    except (KeyError, TypeError, ValueError):
        return None
    if not np.isfinite([x_min, x_max, y_min, y_max]).all():
        return None

    for trace in aggregate_traces:
        if not isinstance(trace, dict):
            continue
        x_values = trace.get("x")
        y_values = trace.get("y")
        if isinstance(y_values, list):
            for value in y_values:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    continue
                if not np.isfinite(number):
                    continue
                y_min = min(y_min, number)
                y_max = max(y_max, number)
        if isinstance(x_values, list):
            for value in x_values:
                x_numeric = _hybrid_trace_x_numeric(value, mode=x_mode)
                if x_numeric is None:
                    continue
                x_min = min(x_min, x_numeric)
                x_max = max(x_max, x_numeric)

    x_min, x_max = _normalize_x_axis_bounds(x_min, x_max, mode=x_mode)
    if _axis_range_is_degenerate(y_min, y_max):
        y_min -= 0.5
        y_max += 0.5

    x_range = [
        _display_x_value(x_min, mode=x_mode),
        _display_x_value(x_max, mode=x_mode),
    ]
    return {"x_range": x_range, "y_range": [y_min, y_max]}


def _hybrid_trace_x_numeric(value: Any, *, mode: str) -> float | None:
    if value is None:
        return None
    if mode == "date":
        timestamp = pd.to_datetime(value, errors="coerce", utc=True)
        if pd.isna(timestamp):
            return None
        return float(timestamp.timestamp() * 1000.0)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _coerce_time_series_xy(
    frame: pd.DataFrame,
    *,
    x_column: str,
    y_column: str,
) -> pd.DataFrame:
    if x_column not in frame.columns or y_column not in frame.columns:
        return pd.DataFrame(columns=["__x_numeric", "__y", "__x_mode"])
    y_series = pd.to_numeric(frame[y_column], errors="coerce")
    x_raw = frame[x_column]
    non_null_x = int(x_raw.notna().sum())
    x_numeric_candidate = pd.to_numeric(x_raw, errors="coerce")
    numeric_count = int(x_numeric_candidate.notna().sum())
    if (
        not pd.api.types.is_datetime64_any_dtype(x_raw)
        and numeric_count
        and numeric_count >= max(1, int(non_null_x * 0.8))
    ):
        x_numeric = x_numeric_candidate
        mode = "linear"
        valid_mask = x_numeric.notna() & y_series.notna()
    else:
        x_datetime = pd.to_datetime(x_raw, errors="coerce", utc=True)
        datetime_count = int(x_datetime.notna().sum())
        if datetime_count and datetime_count >= max(1, int(non_null_x * 0.8)):
            x_numeric = _datetime_series_to_epoch_ms(x_raw)
            mode = "date"
            valid_mask = x_datetime.notna() & y_series.notna()
        else:
            x_numeric = x_numeric_candidate
            mode = "linear"
            valid_mask = x_numeric.notna() & y_series.notna()
    result = pd.DataFrame(
        {
            "__x_numeric": x_numeric.loc[valid_mask].astype(float),
            "__y": y_series.loc[valid_mask].astype(float),
        }
    )
    result = result.replace([np.inf, -np.inf], np.nan).dropna()
    result["__x_mode"] = mode
    return result


def _display_x_value(value: float, *, mode: str) -> Any:
    if mode == "date":
        return pd.Timestamp(value, unit="ms", tz="UTC").isoformat()
    return float(value)


def _raw_layer_legend_traces(raw_layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    for index, layer in enumerate(raw_layers):
        label = str(layer.get("label") or f"Raw layer {index + 1}")
        traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": f"{label} raw layer",
                "x": [None],
                "y": [None],
                "showlegend": True,
                "hoverinfo": "skip",
                "marker": {
                    "color": str(layer.get("color") or SUMMARY_PLOT_PALETTE["distribution_foreground"]),
                    "size": 8,
                    "symbol": "circle",
                    "opacity": 0.75,
                },
                "meta": {
                    "metroliza_trace_schema": "metroliza.plotly_trace.v1",
                    "metroliza_role": "static_population_layer"
                    if _is_population_layer_label(label)
                    else "static_group_layer",
                    "metroliza_series_id": normalize_population_label_key(label),
                    "metroliza_legend_label": label,
                    "metroliza_chart_kind": "scatter",
                    "metroliza_resolved_color": str(
                        layer.get("color") or SUMMARY_PLOT_PALETTE["distribution_foreground"]
                    ),
                    "metroliza_style_capabilities": [],
                },
                "metroliza_raw_layer_index": index,
                "metroliza_static_group_layer_color": str(
                    layer.get("color") or SUMMARY_PLOT_PALETTE["distribution_foreground"]
                ),
                "metroliza_static_group_layer_index": index,
                "metroliza_static_group_layer_label": label,
                **(
                    {
                        "metroliza_static_population_layer_color": str(
                            layer.get("color") or SUMMARY_PLOT_PALETTE["distribution_foreground"]
                        ),
                        "metroliza_static_population_layer_index": index,
                        "metroliza_static_population_layer_label": label,
                    }
                    if _is_population_layer_label(label)
                    else {}
                ),
            }
        )
    return traces


def _time_series_traces(
    frame: pd.DataFrame,
    *,
    x_column: str,
    y_column: str,
    group_columns: list[str],
    default_name: str,
    group_colors: dict[str, str] | None = None,
    time_bucket: str | None = None,
    aggregate_marker: bool = False,
    _materialize: bool = True,
) -> list[dict[str, Any]]:
    if x_column not in frame.columns or y_column not in frame.columns:
        return []
    traces = []
    groups = _grouped_frames(frame, group_columns, default_name=default_name)
    for index, (label, group) in enumerate(groups, start=0):
        group = group.sort_values(x_column)
        y_series = pd.to_numeric(group[y_column], errors="coerce")
        valid_mask = group[x_column].notna() & y_series.notna()
        group = group.loc[valid_mask].copy()
        y_series = y_series.loc[valid_mask]
        x_values, y_values = _time_series_trace_values(
            group, y_series, x_column, y_column, time_bucket, materialize=_materialize,
        )
        if not x_values or not y_values:
            continue
        marker_symbol = (
            "x"
            if aggregate_marker
            else ("diamond" if "selected" in label.casefold() else "circle")
        )
        color = _plot_color(index, label)
        trace_name = label
        if aggregate_marker and not label.casefold().endswith("aggregate"):
            trace_name = f"{label} aggregate"
        marker = _time_series_marker_style(
            color=color,
            symbol=marker_symbol,
            point_count=len(x_values),
            aggregate_marker=aggregate_marker,
        )
        traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": trace_name,
                "x": x_values,
                "y": y_values,
                "marker": marker,
                "meta": {
                    "metroliza_trace_schema": "metroliza.plotly_trace.v1",
                    "metroliza_series_id": normalize_population_label_key(label),
                    "metroliza_legend_label": label,
                    "metroliza_chart_kind": "scatter",
                    **({_MANUAL_GROUP_LABEL_KEY: label} if group_colors else {}),
                },
                "hovertemplate": f"{html.escape(label)}<br>Time=%{{x}}<br>Value=%{{y}}<extra></extra>",
            }
        )
    return traces


def _time_series_trace_values(
    frame: pd.DataFrame, y_series: pd.Series, x_column: str, y_column: str,
    time_bucket: str | None, *, materialize: bool,
) -> tuple[list[Any], list[float]]:
    if not materialize and _can_omit_time_series_values(frame, x_column, y_series, time_bucket):
        return [None] * len(frame.index), [0.0] * len(y_series.index)
    return _json_values(frame[x_column], time_bucket=time_bucket), [
        float(value) for value in y_series.tolist()
    ]


def _can_omit_time_series_values(
    frame: pd.DataFrame, x_column: str, y_series: pd.Series, time_bucket: str | None,
) -> bool:
    return (
        (time_bucket is None or (type(time_bucket) is str and time_bucket == "none"))
        and type(x_column) is str
        and _plain_time_series_omission_frame(frame)
        and _json_values_array_supported(_plain_json_values_array(y_series))
        and _json_values_array_supported(_plain_json_values_array(frame[x_column]))
    )


def _plain_time_series_omission_frame(frame: pd.DataFrame) -> bool:
    from pandas.core.flags import Flags

    if type(frame) is not pd.DataFrame:
        return False
    state = frame.__dict__
    if not _plain_pandas_metadata_state(
        state, allowed={"_mgr", "_attrs", "_flags", "_item_cache", "_is_copy"},
    ):
        return False
    attrs, flags = state.get("_attrs"), state.get("_flags")
    if type(attrs) is not dict or attrs or type(flags) is not Flags:
        return False
    if not _plain_pandas_flags(flags):
        return False
    manager = state.get("_mgr")
    blocks = _plain_pandas_manager_blocks(manager, series=False)
    if blocks is None or not _plain_pandas_axis(manager.axes[0], columns=True):
        return False
    if not _plain_pandas_axis(manager.axes[1]):
        return False
    return all(type(block.values) in (np.ndarray, pd.arrays.DatetimeArray) for block in blocks)


def _plain_pandas_axis(axis: Any, *, columns: bool = False) -> bool:
    if type(axis) not in (pd.Index, pd.RangeIndex, pd.DatetimeIndex):
        return False
    state = axis.__dict__
    if not _plain_pandas_metadata_state(
        state, allowed={"_data", "_name", "_cache", "_id", "_references", "_range"},
    ):
        return False
    storage = state.get("_data")
    if type(axis) is pd.RangeIndex:
        return True
    if type(storage) is pd.arrays.StringArray:
        if not columns:
            return False
        storage = storage._ndarray
    if type(storage) is np.ndarray:
        return storage.dtype.kind != "O" or (columns and all(type(label) is str for label in storage))
    return type(storage) is pd.arrays.DatetimeArray


def _histogram_stats_tables(
    metric: ProductionMetricSelection,
    groups: list[tuple[str, pd.DataFrame]],
) -> list[dict[str, Any]]:
    tables = build_histogram_stats_tables(
        [(label, group[metric.field_name]) for label, group in groups if metric.field_name in group.columns],
        backend="metroliza", lsl=metric.lsl, usl=metric.usl,
    )
    return [table.as_dict() for table in tables]


def _render_distribution_image(
    metric: ProductionMetricSelection,
    frame: pd.DataFrame,
    *,
    chart_type: str,
    groups: list[tuple[str, pd.DataFrame]] | None = None,
    group_colors: dict[str, str] | None = None,
) -> dict[str, str] | None:
    groups = groups if groups is not None else _plot_groups(frame, group_columns=_preferred_group_columns(frame))
    if not groups:
        return None
    if chart_type == "histogram" and len(groups) == 1 and not _assigned_group_color(group_colors, groups[0][0]):
        values = _numeric_values(groups[0][1][metric.field_name])
        rendered = render_histogram_png(
            values,
            title=f"{metric.display_label} distribution",
            metric_label=metric.display_label,
            lsl=metric.lsl,
            usl=metric.usl,
        )
        if rendered is not None:
            return {
                "mime_type": "image/png",
                "base64": base64.b64encode(rendered.png_bytes).decode("ascii"),
                "alt": f"{metric.display_label} distribution",
                "backend": rendered.backend,
            }
    try:
        return _render_matplotlib_distribution_image(
            metric, groups, chart_type=chart_type, group_colors=group_colors,
        )
    except Exception:
        return None


@serialize_matplotlib_render
def _render_matplotlib_distribution_image(
    metric: ProductionMetricSelection,
    groups: list[tuple[str, pd.DataFrame]],
    *,
    chart_type: str,
    group_colors: dict[str, str] | None = None,
) -> dict[str, str] | None:
    from metroliza.charts.matplotlib_runtime import configure_headless_matplotlib

    configure_headless_matplotlib()
    import matplotlib.pyplot as plt

    value_groups: list[tuple[str, np.ndarray]] = []
    for label, group in groups:
        values = pd.to_numeric(group[metric.field_name], errors="coerce").dropna().to_numpy(dtype=float)
        values = values[np.isfinite(values)]
        if values.size:
            value_groups.append((label, values))
    if not value_groups:
        return None

    fig, ax = plt.subplots(figsize=(7.8, 4.2))
    try:
        labels = [label for label, _values in value_groups]
        arrays = [values for _label, values in value_groups]
        positions = np.arange(1, len(arrays) + 1)
        if chart_type == "histogram":
            combined = np.concatenate(arrays)
            bins = _histogram_bins([float(value) for value in combined.tolist()])
            bin_count = max(
                1,
                int(round((bins.get("end", 1.0) - bins.get("start", 0.0)) / bins.get("size", 1.0))),
            )
            for index, (label, values) in enumerate(value_groups):
                ax.hist(
                    values,
                    bins=bin_count,
                    alpha=0.52 if len(value_groups) > 1 else 0.82,
                    color=_assigned_group_color(group_colors, label) or _plot_color(index, label),
                    edgecolor=SUMMARY_PLOT_PALETTE["distribution_foreground"],
                    label=label,
                    density=len(value_groups) > 1,
                )
            ax.set_ylabel("Density" if len(value_groups) > 1 else "Count")
        elif chart_type == "violin":
            parts = full_data_violin(
                ax, arrays,
                positions=positions,
                showmeans=False,
                showmedians=True,
                showextrema=True,
            )
            for index, body in enumerate(parts.get("bodies", [])):
                label = labels[index]
                body.set_facecolor(_assigned_group_color(group_colors, label) or _plot_color(index, label))
                body.set_edgecolor(SUMMARY_PLOT_PALETTE["distribution_foreground"])
                body.set_alpha(0.46)
            ax.set_xticks(positions)
            ax.set_xticklabels(labels, rotation=30 if max(len(label) for label in labels) > 12 else 0, ha="right")
            ax.set_ylabel(metric.display_label)
        else:
            box = ax.boxplot(
                arrays,
                positions=positions,
                patch_artist=True,
                showmeans=True,
                showfliers=True,
                medianprops={"color": SUMMARY_PLOT_PALETTE["central_tendency"], "linewidth": 1.15},
                meanprops={
                    "marker": "o",
                    "markerfacecolor": SUMMARY_PLOT_PALETTE["central_tendency"],
                    "markeredgecolor": SUMMARY_PLOT_PALETTE["central_tendency"],
                    "markersize": 4,
                },
                flierprops={
                    "marker": "o",
                    "markersize": 3,
                    "markerfacecolor": SUMMARY_PLOT_PALETTE["outlier"],
                    "markeredgecolor": SUMMARY_PLOT_PALETTE["outlier"],
                    "alpha": 0.85,
                },
            )
            for label, patch in zip(labels, box.get("boxes", []), strict=False):
                patch.set_facecolor(
                    _assigned_group_color(group_colors, label) or SUMMARY_PLOT_PALETTE["distribution_base"]
                )
                patch.set_edgecolor(SUMMARY_PLOT_PALETTE["distribution_foreground"])
                patch.set_alpha(0.45)
            ax.set_xticks(positions)
            ax.set_xticklabels(labels, rotation=30 if max(len(label) for label in labels) > 12 else 0, ha="right")
            ax.set_ylabel(metric.display_label)

        if chart_type in {"violin", "box"}:
            _annotate_distribution_group_stats(ax, labels, arrays, positions)
        if chart_type == "histogram" and (len(value_groups) > 1 or _assigned_group_color(group_colors, labels[0])):
            ax.legend(loc="best", fontsize=8)
        for limit, color, label in (
            (metric.lsl, SUMMARY_PLOT_PALETTE["spec_limit"], "LSL"),
            (metric.usl, SUMMARY_PLOT_PALETTE["spec_limit"], "USL"),
        ):
            if limit is not None and chart_type in {"histogram", "violin", "box"}:
                axis_method = ax.axvline if chart_type == "histogram" else ax.axhline
                axis_method(float(limit), color=color, linestyle="--", linewidth=1.1, label=label)
        ax.set_title(f"{metric.display_label} {chart_type}", color=SUMMARY_PLOT_PALETTE["annotation_text"])
        if chart_type == "histogram":
            ax.set_xlabel(metric.display_label)
        ax.grid(True, axis="y", color=SUMMARY_PLOT_PALETTE["grid"], linewidth=0.5, alpha=0.45)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        fig.tight_layout()
        image_data = BytesIO()
        fig.savefig(image_data, format="png", dpi=150)
        image_data.seek(0)
        return {
            "mime_type": "image/png",
            "base64": base64.b64encode(image_data.getvalue()).decode("ascii"),
            "alt": f"{metric.display_label} {chart_type}",
            "backend": "matplotlib",
        }
    finally:
        plt.close(fig)


def _annotate_distribution_group_stats(
    ax,
    labels: list[str],
    arrays: list[np.ndarray],
    positions: np.ndarray,
) -> None:
    for label, values, position in zip(labels, arrays, positions, strict=False):
        finite = values[np.isfinite(values)]
        if finite.size == 0:
            continue
        mean_value = float(np.mean(finite))
        median_value = float(np.median(finite))
        text = f"n={finite.size:,}\nmean={mean_value:.3g}\nmedian={median_value:.3g}"
        ax.annotate(
            text,
            xy=(position, mean_value),
            xytext=(0, 12),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=7,
            color=SUMMARY_PLOT_PALETTE["annotation_text"],
            bbox={
                "boxstyle": "round,pad=0.22",
                "facecolor": "white",
                "edgecolor": SUMMARY_PLOT_PALETTE["annotation_box_edge"],
                "alpha": 0.82,
            },
        )


def _chart_payload(
    *,
    chart_id: str,
    title: str,
    chart_type: str,
    data: list[dict[str, Any]],
    layout: dict[str, Any],
    plotly_visual_settings: dict[str, Any] | None = None,
    include_plotly_specs: bool = True,
    optimization_options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not include_plotly_specs:
        chart = {
            "id": chart_id,
            "title": title,
            "chart_type": chart_type,
            "notes": [
                "Interactive chart replaced with an image snapshot because Snapshots only mode "
                "was selected; summary content remains available."
            ],
        }
        if optimization_options:
            chart["optimization_options"] = optimization_options
        return chart
    resolved_layout = {
        "title": {"text": title, "font": {"size": 18}, "y": 0.99, "yanchor": "top"},
        "font": {"family": 'Aptos, "Segoe UI", "Helvetica Neue", sans-serif', "color": "#1f2933"},
        "paper_bgcolor": "#ffffff",
        "plot_bgcolor": "#ffffff",
        "colorway": list(PLOT_COLORWAY),
        "dragmode": "zoom",
        "margin": {"l": 56, "r": 24, "t": 116, "b": 56},
        "hoverlabel": {"bgcolor": "#ffffff", "font": {"color": "#1f2933"}},
        "legend": {
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.11,
            "xanchor": "left",
            "x": 0.0,
            "bgcolor": "rgba(255,255,255,0.86)",
            "bordercolor": SUMMARY_PLOT_PALETTE["annotation_box_edge"],
            "borderwidth": 1,
        },
        "xaxis": {
            "gridcolor": SUMMARY_PLOT_PALETTE["grid"],
            "zerolinecolor": SUMMARY_PLOT_PALETTE["grid"],
            "linecolor": SUMMARY_PLOT_PALETTE["axis_spine"],
        },
        "yaxis": {
            "gridcolor": SUMMARY_PLOT_PALETTE["grid"],
            "zerolinecolor": SUMMARY_PLOT_PALETTE["grid"],
            "linecolor": SUMMARY_PLOT_PALETTE["axis_spine"],
        },
    }
    _merge_axis_layout(resolved_layout, layout)
    if plotstats_export_charts_enabled():
        spec = build_plotstats_dashboard_spec(
            {
                "type": chart_type,
                "title": title,
                "traces": data,
                "layout": resolved_layout,
                "plotly_visual_settings": dict(plotly_visual_settings or {}),
            },
            title=title,
            theme="light",
            static=False,
        )
        if spec:
            _apply_time_series_tick_readability(spec, chart_type=chart_type)
            if plotly_visual_settings:
                apply_dashboard_visual_settings(
                    spec,
                    visual_settings=plotly_visual_settings,
                    theme=metroliza_dashboard_plotstats_theme(),
                )
            chart = {
                "id": chart_id,
                "title": title,
                "chart_type": chart_type,
                "plotly_spec": spec,
            }
            if optimization_options:
                chart["optimization_options"] = optimization_options
            return chart
    spec = {
        "data": data,
        "layout": resolved_layout,
        "config": {
            "responsive": True,
            "displaylogo": False,
            "scrollZoom": False,
            "modeBarButtonsToRemove": list(PLOTLY_MODEBAR_REMOVE),
        },
    }
    if plotly_visual_settings:
        apply_dashboard_visual_settings(
            spec,
            visual_settings=plotly_visual_settings,
            theme=metroliza_dashboard_plotstats_theme(),
        )
    _apply_time_series_tick_readability(spec, chart_type=chart_type)
    chart = {
        "id": chart_id,
        "title": title,
        "chart_type": chart_type,
        "plotly_spec": spec,
    }
    if optimization_options:
        chart["optimization_options"] = optimization_options
    return chart


def _static_chart_payload(
    *,
    chart_id: str,
    title: str,
    chart_type: str,
    group_labels: list[str],
    image: dict[str, str] | None = None,
    stats_tables: list[dict[str, Any]] | None = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    chart: dict[str, Any] = {
        "id": chart_id,
        "title": title,
        "chart_type": chart_type,
        "group_labels": [str(label) for label in group_labels],
    }
    if image:
        chart["image"] = image
    if stats_tables:
        chart["stats_tables"] = stats_tables
    if notes:
        chart["notes"] = [str(note) for note in notes if str(note).strip()]
    return chart


def _plot_groups(
    frame: pd.DataFrame,
    *,
    group_columns: list[str] | None = None,
) -> list[tuple[str, pd.DataFrame]]:
    group_columns = group_columns if group_columns is not None else _preferred_group_columns(frame)
    return _grouped_frames(frame, group_columns, default_name="All rows")


def _chart_group_columns(
    frame: pd.DataFrame,
    aggregation: ProductionAggregationState,
    *,
    group_colors: dict[str, str] | None = None,
) -> list[str]:
    selected_columns = [
        column
        for column in aggregation.group_fields
        if column in frame.columns
        and (
            frame[column].nunique(dropna=True) > 1
            or _column_has_single_population_label(frame, column)
        )
    ]
    if (
        "reference_cohort" in frame.columns
        and frame["reference_cohort"].nunique(dropna=True) > 1
        and "reference_cohort" not in selected_columns
    ):
        selected_columns.append("reference_cohort")
    return selected_columns or _preferred_group_columns(frame, group_colors=group_colors)


def _preferred_group_columns(
    frame: pd.DataFrame,
    *,
    group_colors: dict[str, str] | None = None,
) -> list[str]:
    if "GROUP" in frame.columns:
        labels = frame["GROUP"].dropna().unique()
        if (
            len(labels) > 1
            or _column_has_single_population_label(frame, "GROUP")
            or (len(labels) == 1 and _assigned_group_color(group_colors, labels[0]))
        ):
            return ["GROUP"]
    if "reference_cohort" in frame.columns and frame["reference_cohort"].nunique(dropna=True) > 1:
        return ["reference_cohort"]
    for column in ("station", "line", "process_status", "source_db_alias"):
        if column in frame.columns and frame[column].nunique(dropna=True) > 1:
            return [column]
    return []


def _column_has_single_population_label(frame: pd.DataFrame, column: str) -> bool:
    if column not in frame.columns:
        return False
    labels = [
        str(label).strip()
        for label in frame[column].dropna().unique().tolist()
        if str(label).strip()
    ]
    return len(labels) == 1 and _is_population_layer_label(labels[0])


def _grouped_frames(
    frame: pd.DataFrame,
    group_columns: list[str],
    *,
    default_name: str,
) -> list[tuple[str, pd.DataFrame]]:
    if not group_columns:
        return [(default_name, frame)]
    groups = []
    for key, group in frame.groupby(group_columns, dropna=False, sort=True):
        if not isinstance(key, tuple):
            key = (key,)
        label = " | ".join(str(item) if str(item).strip() else "(blank)" for item in key)
        groups.append((label, group))
    return groups


def _plot_color(index: int, label: str) -> str:
    if "selected" in label.casefold():
        return SUMMARY_PLOT_PALETTE["spec_limit"]
    return PLOT_COLORWAY[index % len(PLOT_COLORWAY)]


def _assigned_group_color(group_colors: dict[str, str] | None, label: str) -> str | None:
    return group_colors.get(normalize_group_label_key(label)) if group_colors else None


def _raw_marker_size(point_count: int, *, selected: bool = False) -> float:
    if point_count >= 10_000:
        base = 3.0
    elif point_count >= 3_000:
        base = 4.0
    elif point_count >= 1_000:
        base = 5.0
    elif point_count >= 300:
        base = 6.0
    else:
        base = 7.0
    return min(base + (0.75 if selected else 0.0), 8.0)


def _raw_marker_opacity(point_count: int, *, selected: bool = False) -> float:
    if point_count >= 10_000:
        base = 0.42
    elif point_count >= 3_000:
        base = 0.52
    elif point_count >= 1_000:
        base = 0.62
    elif point_count >= 300:
        base = 0.72
    else:
        base = 0.82
    return min(base + (0.1 if selected else 0.0), 0.9)


def _raw_marker_line_width(point_count: int, *, selected: bool = False) -> float:
    if point_count >= 1_000:
        return 0.25 if selected else 0.0
    return 0.45 if selected else 0.35


def _time_series_marker_style(
    *,
    color: str,
    symbol: str,
    point_count: int,
    aggregate_marker: bool,
) -> dict[str, Any]:
    if aggregate_marker:
        return {
            "color": color,
            "size": 8,
            "symbol": symbol,
            "opacity": 0.94,
            "line": {"color": "#111827", "width": 1.4},
        }

    selected = symbol == "diamond"
    return {
        "color": color,
        "size": _raw_marker_size(point_count, selected=selected),
        "symbol": symbol,
        "opacity": _raw_marker_opacity(point_count, selected=selected),
        "line": {
            "color": color,
            "width": _raw_marker_line_width(point_count, selected=selected),
        },
    }


def _numeric_values(series: pd.Series) -> list[float]:
    values = pd.to_numeric(series, errors="coerce").dropna()
    return [float(value) for value in values.tolist()]


def _sample_plot_groups_for_static_image(
    groups: list[tuple[str, pd.DataFrame]],
    metric_field_name: str,
    *,
    seed_parts: tuple[str, ...],
) -> tuple[list[tuple[str, pd.DataFrame]], str | None]:
    counts = [
        int(pd.to_numeric(group[metric_field_name], errors="coerce").notna().sum())
        if metric_field_name in group.columns
        else 0
        for _label, group in groups
    ]
    total = sum(counts)
    if total <= DASHBOARD_RAW_POINT_LIMIT:
        return groups, None
    allocations = _sample_allocations(counts, DASHBOARD_RAW_POINT_LIMIT)
    sampled_groups: list[tuple[str, pd.DataFrame]] = []
    sampled_total = 0
    for (label, group), allocation, count in zip(groups, allocations, counts, strict=False):
        if count <= 0 or allocation <= 0 or metric_field_name not in group.columns:
            sampled_groups.append((label, group.iloc[0:0].copy()))
            continue
        valid_index = pd.to_numeric(group[metric_field_name], errors="coerce").dropna().index
        valid_group = group.loc[valid_index]
        sample_size = min(len(valid_group.index), allocation)
        sampled = valid_group.sample(
            n=sample_size,
            random_state=_stable_seed(*seed_parts, label),
        ) if sample_size < len(valid_group.index) else valid_group
        sampled_groups.append((label, sampled))
        sampled_total += len(sampled.index)
    note = (
        f"Plot shows {sampled_total:,} randomly sampled points from "
        f"{total:,} rows; statistics use all rows."
    )
    return sampled_groups, note


def _sample_allocations(counts: list[int], limit: int) -> list[int]:
    total = sum(max(0, int(count)) for count in counts)
    if total <= 0 or limit <= 0:
        return [0 for _count in counts]
    if total <= limit:
        return [max(0, int(count)) for count in counts]
    raw_allocations = [max(0.0, (max(0, int(count)) / total) * limit) for count in counts]
    positive_indices = [index for index, count in enumerate(counts) if int(count) > 0]
    if len(positive_indices) > limit:
        allocations = [0 for _count in counts]
        ranked_indices = sorted(
            positive_indices,
            key=lambda index: (int(counts[index]), -index),
            reverse=True,
        )
        for index in ranked_indices[:limit]:
            allocations[index] = 1
        return allocations
    allocations = [
        min(max(0, int(count)), max(1, int(np.floor(raw))))
        if int(count) > 0
        else 0
        for count, raw in zip(counts, raw_allocations, strict=False)
    ]
    if type(counts) is list and type(limit) is int and all(type(count) is int for count in counts):
        return _balance_sample_allocations(counts, raw_allocations, allocations, limit)
    while sum(allocations) > limit:
        candidates = [
            (allocation, index)
            for index, allocation in enumerate(allocations)
            if allocation > 1
        ]
        if not candidates:
            break
        _allocation, index = max(candidates)
        allocations[index] -= 1
    while sum(allocations) < limit:
        candidates = [
            (
                raw_allocations[index] - allocations[index],
                max(0, int(counts[index])) - allocations[index],
                index,
            )
            for index in range(len(allocations))
            if allocations[index] < max(0, int(counts[index]))
        ]
        if not candidates:
            break
        _fraction, _remaining, index = max(candidates)
        allocations[index] += 1
    return allocations


def _balance_sample_allocations(
    counts: list[int], raw: list[float], allocations: list[int], limit: int,
) -> list[int]:
    delta = sum(allocations) - limit
    if delta > 0:
        heap = [(-value, -index) for index, value in enumerate(allocations) if value > 1]
        heapq.heapify(heap)
        while delta > 0 and heap:
            negative_value, negative_index = heapq.heappop(heap)
            index = -negative_index
            allocations[index] -= 1
            delta -= 1
            if allocations[index] > 1:
                heapq.heappush(heap, (negative_value + 1, negative_index))
    else:
        _increase_sample_allocations(counts, raw, allocations, -delta)
    return allocations


def _increase_sample_allocations(
    counts: list[int], raw: list[float], allocations: list[int], remaining: int,
) -> None:
    heap = [
        (allocations[index] - raw[index], allocations[index] - max(0, count), -index)
        for index, count in enumerate(counts) if allocations[index] < max(0, count)
    ]
    heapq.heapify(heap)
    while remaining > 0 and heap:
        _fraction, _capacity, negative_index = heapq.heappop(heap)
        index = -negative_index
        allocations[index] += 1
        remaining -= 1
        if allocations[index] < max(0, counts[index]):
            heapq.heappush(heap, (
                allocations[index] - raw[index],
                allocations[index] - max(0, counts[index]), negative_index,
            ))


def _sample_xy_frame(frame: pd.DataFrame, sample_size: int, *, seed: int) -> pd.DataFrame:
    if sample_size >= len(frame.index):
        return frame.sort_values("__x_numeric")
    return frame.sample(n=sample_size, random_state=seed).sort_values("__x_numeric")


def _stable_seed(*parts: str) -> int:
    digest = hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


@serialize_matplotlib_render
def _render_time_series_raw_layer_png(
    x_values: np.ndarray,
    y_values: np.ndarray,
    *,
    x_range: tuple[float, float],
    y_range: tuple[float, float],
    color: str,
    marker_size: float = 5.0,
    opacity: float = 0.62,
) -> bytes:
    from metroliza.charts.matplotlib_runtime import configure_headless_matplotlib

    configure_headless_matplotlib()
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(9.6, 3.8), dpi=120)
    try:
        fig.patch.set_alpha(0.0)
        ax.set_facecolor((1.0, 1.0, 1.0, 0.0))
        point_count = int(len(x_values))
        base_marker_size = max(2.0, min(18.0, float(marker_size)))
        marker_alpha = max(0.05, min(1.0, float(opacity)))
        if point_count < 10_000:
            rendered_marker_size = max(3.8, base_marker_size * 0.92)
        elif point_count < 30_000:
            rendered_marker_size = max(1.4, base_marker_size * 0.38)
            marker_alpha = max(0.34, marker_alpha * 0.82)
        else:
            rendered_marker_size = max(0.38, base_marker_size * 0.12)
            marker_alpha = max(0.24, marker_alpha * 0.68)
        ax.scatter(
            x_values,
            y_values,
            s=rendered_marker_size,
            alpha=marker_alpha,
            c=color,
            marker=".",
            linewidths=0,
            rasterized=True,
        )
        ax.set_xlim(*x_range)
        ax.set_ylim(*y_range)
        ax.axis("off")
        fig.subplots_adjust(0, 0, 1, 1)
        image_data = BytesIO()
        fig.savefig(image_data, format="png", transparent=True, dpi=120)
        image_data.seek(0)
        return image_data.getvalue()
    finally:
        plt.close(fig)


def _render_time_series_density_layer_png(
    x_values: np.ndarray,
    y_values: np.ndarray,
    *,
    x_range: tuple[float, float],
    y_range: tuple[float, float],
    color: str,
    opacity: float = 0.62,
    width: int = 1152,
    height: int = 456,
) -> tuple[bytes, int]:
    from PIL import Image
    from matplotlib.colors import to_rgb

    width = max(32, int(width))
    height = max(32, int(height))
    x = np.asarray(x_values, dtype=float)
    y = np.asarray(y_values, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    if not bool(np.any(finite)):
        return _transparent_png(width, height), 0
    x = x[finite]
    y = y[finite]
    x_min, x_max = float(x_range[0]), float(x_range[1])
    y_min, y_max = float(y_range[0]), float(y_range[1])
    if (
        not np.isfinite(x_min)
        or not np.isfinite(x_max)
        or _axis_range_is_degenerate(x_min, x_max)
    ):
        x_min = float(np.nanmin(x))
        x_max = float(np.nanmax(x))
        x_min, x_max = _normalize_x_axis_bounds(x_min, x_max)
    if (
        not np.isfinite(y_min)
        or not np.isfinite(y_max)
        or _axis_range_is_degenerate(y_min, y_max)
    ):
        y_min = float(np.nanmin(y))
        y_max = float(np.nanmax(y))
        if _axis_range_is_degenerate(y_min, y_max):
            y_min -= 0.5
            y_max += 0.5

    x_pixels = np.floor(((x - x_min) / (x_max - x_min)) * (width - 1)).astype(np.int64)
    y_pixels = np.floor(((y_max - y) / (y_max - y_min)) * (height - 1)).astype(np.int64)
    in_bounds = (
        (x_pixels >= 0)
        & (x_pixels < width)
        & (y_pixels >= 0)
        & (y_pixels < height)
    )
    if not bool(np.any(in_bounds)):
        return _transparent_png(width, height), 0
    flat_indexes = y_pixels[in_bounds] * width + x_pixels[in_bounds]
    counts = np.bincount(flat_indexes, minlength=width * height).reshape((height, width))
    non_empty = counts > 0
    non_empty_count = int(np.count_nonzero(non_empty))
    if non_empty_count <= 0:
        return _transparent_png(width, height), 0

    alpha_scale = np.log1p(counts.astype(np.float64))
    max_alpha = float(alpha_scale.max())
    alpha = np.zeros((height, width), dtype=np.uint8)
    if max_alpha > 0:
        opacity = max(0.05, min(1.0, float(opacity)))
        min_alpha = max(42.0, 64.0 * opacity)
        max_layer_alpha = max(min_alpha + 1.0, 255.0 * opacity)
        alpha_values = min_alpha + (alpha_scale[non_empty] / max_alpha) * (
            max_layer_alpha - min_alpha
        )
        alpha[non_empty] = np.clip(alpha_values, min_alpha, max_layer_alpha).astype(np.uint8)
    rgb = tuple(int(round(channel * 255)) for channel in to_rgb(color))
    image = np.zeros((height, width, 4), dtype=np.uint8)
    image[:, :, 0] = rgb[0]
    image[:, :, 1] = rgb[1]
    image[:, :, 2] = rgb[2]
    image[:, :, 3] = alpha
    buffer = BytesIO()
    Image.fromarray(image, mode="RGBA").save(buffer, format="PNG", optimize=True)
    buffer.seek(0)
    return buffer.getvalue(), non_empty_count


def _transparent_png(width: int, height: int) -> bytes:
    from PIL import Image

    buffer = BytesIO()
    Image.new("RGBA", (max(1, int(width)), max(1, int(height))), (0, 0, 0, 0)).save(
        buffer,
        format="PNG",
        optimize=True,
    )
    buffer.seek(0)
    return buffer.getvalue()


def _histogram_bins(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    minimum = min(values)
    maximum = max(values)
    if minimum == maximum:
        padding = max(abs(minimum) * 0.01, 0.5)
        minimum -= padding
        maximum += padding
    binning = resolve_histogram_bin_count(values)
    bin_count = max(1, int(binning.get("bin_count") or 1))
    bin_size = (maximum - minimum) / bin_count
    if bin_size <= 0:
        bin_size = 1.0
    return {"start": minimum, "end": maximum, "size": bin_size}


def _merge_axis_layout(base_layout: dict[str, Any], override: dict[str, Any]) -> None:
    for key, value in override.items():
        if key in {"xaxis", "yaxis"} and isinstance(value, dict):
            axis = base_layout.setdefault(key, {})
            axis.update(value)
            if axis.get("title") is not None and not isinstance(axis.get("title"), dict):
                axis["title"] = {"text": str(axis.get("title"))}
        elif key in {"shapes", "annotations"} and isinstance(value, list):
            base_layout.setdefault(key, [])
            base_layout[key].extend(value)
        else:
            base_layout[key] = value


def _apply_time_series_tick_readability(spec: dict[str, Any], *, chart_type: str) -> None:
    if not chart_type.startswith("time_series"):
        return
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    xaxis = layout.setdefault("xaxis", {})
    if not isinstance(xaxis, dict):
        return
    unique_count = _plotly_trace_unique_x_count(spec.get("data"))
    if unique_count < 16:
        return

    xaxis["automargin"] = True
    xaxis["tickangle"] = -34 if unique_count < 80 else -40
    xaxis["tickfont"] = {"size": 10 if unique_count < 200 else 9}
    xaxis["ticklabeloverflow"] = "hide past div"
    if unique_count >= 36:
        xaxis["ticklabelstep"] = max(2, min(8, int(np.ceil(unique_count / 24))))
        xaxis["nticks"] = max(6, min(12, int(np.ceil(unique_count / max(1, xaxis["ticklabelstep"])))))
    else:
        xaxis["nticks"] = max(8, min(14, int(np.ceil(unique_count / 2))))

    margin = layout.setdefault("margin", {})
    if isinstance(margin, dict):
        margin["b"] = max(int(margin.get("b") or 0), 86)


def _plotly_trace_unique_x_count(traces_payload: Any) -> int:
    if not isinstance(traces_payload, list):
        return 0
    seen: set[str] = set()
    for trace in traces_payload:
        if not isinstance(trace, dict):
            continue
        x_values = trace.get("x")
        if not isinstance(x_values, list):
            continue
        for value in x_values:
            if value is None:
                continue
            seen.add(str(value))
    return len(seen)


def _metric_reference_markings(
    metric: ProductionMetricSelection,
    values: list[float],
    *,
    axis: str,
) -> dict[str, list[dict[str, Any]]]:
    finite_values = np.asarray(values, dtype=float)
    finite_values = finite_values[np.isfinite(finite_values)]
    markings: list[tuple[str, float, str, str]] = []
    if metric.lsl is not None:
        markings.append(("LSL", float(metric.lsl), SUMMARY_PLOT_PALETTE["spec_limit"], "dash"))
    if metric.usl is not None:
        markings.append(("USL", float(metric.usl), SUMMARY_PLOT_PALETTE["spec_limit"], "dash"))
    if finite_values.size:
        markings.append(("Mean", float(np.mean(finite_values)), SUMMARY_PLOT_PALETTE["central_tendency"], "solid"))
        markings.append(("Median", float(np.median(finite_values)), SUMMARY_PLOT_PALETTE["annotation_text"], "dot"))
    if not markings:
        return {}

    shapes = []
    annotations = []
    for label, value, color, dash in markings:
        if axis == "y":
            shapes.append(
                {
                    "type": "line",
                    "xref": "paper",
                    "yref": "y",
                    "x0": 0,
                    "x1": 1,
                    "y0": value,
                    "y1": value,
                    "line": {"color": color, "width": 1.1, "dash": dash},
                }
            )
            annotations.append(
                {
                    "xref": "paper",
                    "yref": "y",
                    "x": 1.01,
                    "y": value,
                    "text": label,
                    "showarrow": False,
                    "xanchor": "left",
                    "font": {"size": 11, "color": color},
                }
            )
        else:
            shapes.append(
                {
                    "type": "line",
                    "xref": "x",
                    "yref": "paper",
                    "x0": value,
                    "x1": value,
                    "y0": 0,
                    "y1": 1,
                    "line": {"color": color, "width": 1.1, "dash": dash},
                }
            )
            annotations.append(
                {
                    "xref": "x",
                    "yref": "paper",
                    "x": value,
                    "y": 1.04,
                    "text": label,
                    "showarrow": False,
                    "yanchor": "bottom",
                    "font": {"size": 11, "color": color},
                }
            )
    return {"shapes": shapes, "annotations": annotations}


def _json_values(series: pd.Series, *, time_bucket: str | None = None) -> list[Any]:
    array = _plain_json_values_array(series)
    raw_values = series.tolist()
    na_mask = _json_values_na_mask(array)
    values: list[Any] = []
    for index, value in enumerate(raw_values):
        if (pd.isna(value) if na_mask is None else na_mask[index]):
            values.append(None)
        elif time_bucket and time_bucket != "none":
            values.append(_format_time_bucket_value(value, time_bucket))
        elif hasattr(value, "isoformat"):
            values.append(value.isoformat())
        else:
            values.append(value)
    return values


def _json_values_na_mask(array: Any) -> list[bool] | None:
    return pd.isna(array).tolist() if _json_values_array_supported(array) else None


def _json_values_array_supported(array: Any) -> bool:
    if type(array) not in (np.ndarray, pd.arrays.DatetimeArray):
        return False
    dtype = array.dtype
    if not isinstance(dtype, np.dtype) or not dtype.isnative:
        return False
    if dtype.kind not in "biuMf" or (dtype.kind != "b" and dtype.itemsize != 8):
        return False
    if dtype.kind == "f":
        bits = array.view(np.uint64)
        # Scalar conversion of signaling NaNs must retain its original warning behavior.
        signaling = ((bits & 0x7FF0000000000000) == 0x7FF0000000000000) & (
            (bits & 0x000FFFFFFFFFFFFF) != 0
        ) & ((bits & 0x0008000000000000) == 0)
        if np.any(signaling):
            return False
    return True


def _plain_json_values_array(series: pd.Series) -> Any:
    if type(series) is not pd.Series:
        return None
    state = series.__dict__
    if not _plain_pandas_metadata_state(state) or "tolist" in state:
        return None
    blocks = _plain_pandas_manager_blocks(state.get("_mgr"), series=True)
    if blocks is None:
        return None
    array = blocks[0].values
    return array if type(array) in (np.ndarray, pd.arrays.DatetimeArray) else None


def _plain_pandas_metadata_state(state: Any, *, allowed: set[str] | None = None) -> bool:
    if type(state) is not dict:
        return False
    keys = tuple(state)
    if not all(type(key) is str for key in keys):
        return False
    return allowed is None or all(key in allowed for key in keys)


def _plain_pandas_flags(flags: Any) -> bool:
    from pandas.core.flags import Flags

    if type(flags) is not Flags:
        return False
    state = flags.__dict__
    return _plain_pandas_metadata_state(state) and state.get("_allows_duplicate_labels") is True


def _plain_pandas_manager_blocks(manager: Any, *, series: bool) -> Any:
    from pandas.core.internals.blocks import DatetimeLikeBlock, NumpyBlock
    from pandas.core.internals.managers import BlockManager, SingleBlockManager

    expected_type = SingleBlockManager if series else BlockManager
    if type(manager) is not expected_type:
        return None
    state = manager.__dict__
    if not _plain_pandas_manager_state(state, series=series):
        return None
    blocks = _native_series_manager_blocks(manager, state) if series else manager.blocks
    if type(blocks) is not tuple:
        return None
    if any(type(block) not in (NumpyBlock, DatetimeLikeBlock) for block in blocks):
        return None
    return blocks


def _plain_pandas_manager_state(state: Any, *, series: bool) -> bool:
    if type(state) is not dict:
        return False
    allowed = {"_known_consolidated", "_is_consolidated", "_block"}
    if series:
        allowed.update(("axes", "blocks"))
    return all(type(key) is str and key in allowed for key in tuple(state))


def _native_series_manager_blocks(manager: Any, state: dict[str, Any]) -> Any:
    axes, blocks = state.get("axes"), state.get("blocks")
    if type(axes) is not list or type(blocks) is not tuple:
        return None
    if len(axes) != 1 or len(blocks) != 1:
        return None
    if manager.axes is not axes or manager.blocks is not blocks:
        return None
    if "_block" in state and state["_block"] is not blocks[0]:
        return None
    return blocks


def _format_time_bucket_value(value: Any, time_bucket: str) -> str:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_convert(None)
    if time_bucket == "year":
        return timestamp.strftime("%Y")
    if time_bucket == "month":
        return timestamp.strftime("%Y-%m")
    if time_bucket == "day":
        return timestamp.strftime("%Y-%m-%d")
    if time_bucket == "week":
        return f"Week of {timestamp.strftime('%Y-%m-%d')}"
    if time_bucket == "hour":
        return timestamp.strftime("%Y-%m-%d %H:00")
    return timestamp.isoformat()


def _bucket_axis_title(time_bucket: str) -> str:
    labels = {
        "hour": "Hour",
        "day": "Day",
        "week": "Week starting",
        "month": "Month",
        "year": "Year",
    }
    return labels.get(time_bucket, "Process time")


def _diagnostic_payload(diagnostic: ProductionAnalyticsDiagnostic) -> dict[str, Any]:
    return {
        "severity": diagnostic.severity,
        "code": diagnostic.code,
        "message": diagnostic.message,
        "context": diagnostic.context,
    }


def _groupstats_payload(groupstats_result: ProductionGroupstatsResult | None) -> dict[str, Any]:
    if groupstats_result is None:
        return {"metrics": [], "diagnostics": []}
    return {
        "metrics": list(groupstats_result.metrics),
        "diagnostics": [_diagnostic_payload(diagnostic) for diagnostic in groupstats_result.diagnostics],
    }


def _render_dashboard_html(
    manifest: dict[str, Any],
    *,
    asset_directory_name: str,
    dashboard_visual_settings: dict[str, Any] | None = None,
    cancel_check=None,
) -> str:
    summary = manifest.get("summary") if isinstance(manifest.get("summary"), dict) else {}
    charts = manifest.get("charts") if isinstance(manifest.get("charts"), list) else []
    diagnostics = manifest.get("diagnostics") if isinstance(manifest.get("diagnostics"), list) else []
    groupstats = manifest.get("groupstats") if isinstance(manifest.get("groupstats"), dict) else {}
    plotly_charts = _plotly_chart_payloads(charts)
    _raise_if_cancelled(cancel_check)
    charts_json = json.dumps(plotly_charts, ensure_ascii=False).replace("</", "<\\/")
    _raise_if_cancelled(cancel_check)
    theme_bootstrap_script = render_dashboard_theme_bootstrap_script()
    dashboard_controls_markup = render_dashboard_control_bar(include_visuals=bool(plotly_charts))
    dashboard_controls_css = render_dashboard_controls_css(include_visuals=bool(plotly_charts))
    visual_preview_labels = _dashboard_visual_preview_labels_from_charts(charts)
    visual_dialog_markup = (
        render_dashboard_visual_dialog(preview_labels=visual_preview_labels)
        if plotly_charts
        else ""
    )
    plotly_script = (
        f'  <script src="{html.escape(asset_directory_name)}/{PLOTLY_ASSET_NAME}"></script>'
        if plotly_charts
        else ""
    )
    plotly_runtime = (
        _render_plotly_runtime(
            charts_json,
            snapshot_id=dashboard_snapshot_id(summary, charts),
            dashboard_visual_settings=dashboard_visual_settings,
            preview_labels=visual_preview_labels,
        )
        if plotly_charts
        else ""
    )
    lightbox_markup = _render_chart_lightbox() if plotly_charts else ""
    cards, context_markup, configuration_notes = _summary_presentation(summary)
    diagnostics_groups = classify_dashboard_diagnostics(diagnostics)
    takeaways_markup = render_dashboard_takeaways_section(
        _dashboard_takeaway_rows(
            summary=summary,
            diagnostics=diagnostics_groups,
            groupstats=groupstats,
            charts=charts,
        )
    )
    attention_markup = render_dashboard_message_section(
        section_id="attention-needed",
        title=f"Attention needed ({len(diagnostics_groups.attention)})",
        messages=diagnostics_groups.attention,
        css_class="dashboard-messages attention-needed",
        collapsed=False,
    )
    run_notes = (*diagnostics_groups.run_notes, *configuration_notes)
    run_notes_markup = render_dashboard_message_section(
        section_id="run-notes",
        title=f"Run notes ({len(run_notes)})",
        messages=run_notes,
        css_class="dashboard-messages run-notes",
        collapsed=True,
    )
    groupstats_markup = _render_groupstats(groupstats)
    dashboard_title = str(summary.get("dashboard_title") or "Production Analytics")
    dashboard_subtitle = str(summary.get("dashboard_subtitle") or "").strip()
    dashboard_context = (
        summary.get("dashboard_context") if isinstance(summary.get("dashboard_context"), dict) else {}
    )
    source_label = str(dashboard_context.get("source_label") or "").strip()
    dashboard_headline = source_label if source_label else dashboard_title
    lede_markup = (
        f'<p class="lede">{html.escape(dashboard_subtitle)}</p>' if dashboard_subtitle else ""
    )
    plotly_budget_notice = ""
    plotly_runtime_status = str(summary.get("plotly_runtime_status") or "")
    if plotly_runtime_status == "snapshot_only":
        plotly_budget_notice = (
            '<p class="runtime-note">Interactive charts are unavailable in this dashboard because '
            'the bundled Plotly runtime asset was not found. Snapshot and summary content is shown '
            'instead.</p>'
        )
    elif str(summary.get("plotly_budget_status") or "") == "over_budget":
        budget = summary.get("plotly_budget") if isinstance(summary.get("plotly_budget"), dict) else {}
        total_specs = _summary_int(budget.get("plotly_spec_count")) if budget else None
        embedded_specs = _summary_int(budget.get("embedded_plotly_spec_count")) if budget else None
        replaced_specs = _summary_int(budget.get("replaced_plotly_spec_count")) if budget else None
        json_budget = _summary_int(budget.get("serialized_json_bytes_budget")) if budget else None
        if total_specs is not None and embedded_specs is not None and replaced_specs is not None:
            budget_text = f" within the {json_budget / 1_000_000:.0f} MB Plotly data budget" if json_budget else ""
            replaced_noun = "chart" if replaced_specs == 1 else "charts"
            replaced_verb = "was" if replaced_specs == 1 else "were"
            embedded_noun = "chart" if embedded_specs == 1 else "charts"
            plotly_budget_notice = (
                '<p class="runtime-note">'
                f'{replaced_specs:,} interactive {replaced_noun} {replaced_verb} replaced with '
                f'image snapshots to keep the saved dashboard{budget_text}. '
                f'The export includes interactive data for {embedded_specs:,} of {total_specs:,} {embedded_noun}.</p>'
            )
        else:
            plotly_budget_notice = (
                '<p class="runtime-note">Some interactive charts were replaced with image snapshots '
                'because the saved dashboard would otherwise be too large. Summary content remains '
                'available.</p>'
            )
    used_section_ids = {
        "dashboard-start",
        "key-takeaways",
        "attention-needed",
        "run-notes",
        "groupstats",
    }
    nav_items: list[dict[str, str]] = []
    if takeaways_markup:
        nav_items.append({"id": "key-takeaways", "label": "Key takeaways"})
    if diagnostics_groups.attention:
        nav_items.append({"id": "attention-needed", "label": "Attention needed"})
    if run_notes:
        nav_items.append({"id": "run-notes", "label": "Run notes"})
    if groupstats_markup:
        nav_items.append({"id": "groupstats", "label": "Group comparison"})
        groupstats_markup = _render_dashboard_section(
            section_id="groupstats",
            title="Group comparison",
            body=GROUP_COMPARISON_SCOPE + groupstats_markup,
        )
    chart_sections = []
    for chart in charts:
        _raise_if_cancelled(cancel_check)
        if not isinstance(chart, dict):
            continue
        chart_title = str(chart.get("title") or chart.get("id") or "Chart")
        section_id = unique_html_id(
            f"chart-{chart.get('id') or chart_title}",
            used_section_ids,
            fallback="chart",
        )
        nav_items.append({"id": section_id, "label": chart_title})
        chart_sections.append(_render_chart_section(chart, section_id=section_id))
    chart_markup = "".join(chart_sections)
    nav_markup = render_section_nav(nav_items)
    plotly_failure_notice = (
        '<p id="plotly-runtime-unavailable" class="runtime-note" role="status" hidden>'
        'Interactive charts could not load. Keep the dashboard and its assets folder together. '
        'Available image snapshots and tables are shown below.</p>'
    ) if plotly_charts else ""
    hero_markup = render_dashboard_hero(
        eyebrow=dashboard_title,
        headline=dashboard_headline,
        lede_markup=lede_markup,
        controls_markup=dashboard_controls_markup,
        notice_markup=plotly_budget_notice + plotly_failure_notice + render_dashboard_noscript_notice(),
        context_markup=context_markup,
        overview_markup=cards,
        nav_markup=nav_markup,
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>{html.escape(dashboard_title)}</title>
{theme_bootstrap_script}
{plotly_script}
  <style>
    :root {{
      color-scheme: light;
      --bg: #f6f7f9;
      --bg-base: #f6f7f9;
      --paper: #f6f7f9;
      --paper-strong: #ffffff;
      --panel: #ffffff;
      --panel-strong: #ffffff;
      --card-bg: rgba(255,255,255,0.88);
      --card-soft: rgba(255,255,255,0.70);
      --text: #1f2933;
      --ink: #1f2933;
      --muted: #687385;
      --line: #d8dde6;
      --accent: #1769aa;
      --accent-soft: rgba(23, 105, 170, 0.12);
      --accent-border: rgba(23, 105, 170, 0.24);
      --teal: #245a5a;
      --teal-soft: rgba(36, 90, 90, 0.10);
      --teal-border: rgba(36, 90, 90, 0.18);
      --detail-panel-bg: rgba(31, 41, 51, 0.04);
      --detail-card-bg: rgba(255, 255, 255, 0.68);
      --table-head-bg: rgba(31, 41, 51, 0.04);
      --plot-shell-bg: rgba(255,255,255,0.92);
      --focus-ring: rgba(23, 105, 170, 0.34);
      --overlay-bg: rgba(15, 23, 42, 0.74);
      --runtime-note-bg: rgba(23, 105, 170, 0.10);
    }}
    :root[data-theme="dark"] {{
      color-scheme: dark;
      --bg: #15181d;
      --bg-base: #15181d;
      --paper: #15181d;
      --paper-strong: #252b34;
      --panel: #20252c;
      --panel-strong: #252b34;
      --card-bg: rgba(37, 43, 52, 0.94);
      --card-soft: rgba(32, 37, 44, 0.92);
      --text: #edf1f7;
      --ink: #edf1f7;
      --muted: #aab4c2;
      --line: #384250;
      --accent: #5aa9e6;
      --accent-soft: rgba(90, 169, 230, 0.16);
      --accent-border: rgba(90, 169, 230, 0.32);
      --teal: #79c6be;
      --teal-soft: rgba(121, 198, 190, 0.16);
      --teal-border: rgba(121, 198, 190, 0.26);
      --detail-panel-bg: rgba(237, 241, 247, 0.05);
      --detail-card-bg: rgba(255, 255, 255, 0.03);
      --table-head-bg: rgba(255, 255, 255, 0.06);
      --plot-shell-bg: rgba(18, 25, 33, 0.96);
      --focus-ring: rgba(90, 169, 230, 0.38);
      --overlay-bg: rgba(4, 8, 12, 0.88);
      --runtime-note-bg: rgba(90, 169, 230, 0.12);
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme-choice]) {{
        --bg: #15181d;
        --bg-base: #15181d;
        --paper: #15181d;
        --paper-strong: #252b34;
        --panel: #20252c;
        --panel-strong: #252b34;
        --card-bg: rgba(37, 43, 52, 0.94);
        --card-soft: rgba(32, 37, 44, 0.92);
        --text: #edf1f7;
        --ink: #edf1f7;
        --muted: #aab4c2;
        --line: #384250;
        --accent: #5aa9e6;
        --accent-soft: rgba(90, 169, 230, 0.16);
        --accent-border: rgba(90, 169, 230, 0.32);
        --teal: #79c6be;
        --teal-soft: rgba(121, 198, 190, 0.16);
        --teal-border: rgba(121, 198, 190, 0.26);
        --detail-panel-bg: rgba(237, 241, 247, 0.05);
        --detail-card-bg: rgba(255, 255, 255, 0.03);
        --table-head-bg: rgba(255, 255, 255, 0.06);
        --plot-shell-bg: rgba(18, 25, 33, 0.96);
        --focus-ring: rgba(90, 169, 230, 0.38);
        --overlay-bg: rgba(4, 8, 12, 0.88);
        --runtime-note-bg: rgba(90, 169, 230, 0.12);
      }}
    }}
    html {{
      scroll-behavior: smooth;
    }}
    body {{
      margin: 0;
      background: var(--bg-base);
      color: var(--text);
      font-family: Inter, Segoe UI, Roboto, Arial, sans-serif;
    }}
    .shell {{
      width: min(1480px, calc(100vw - 32px));
      margin: 0 auto;
      padding: 28px 0 52px;
    }}
    .hero {{
      background: var(--panel-strong);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 28px 28px 22px;
    }}
    .hero-top {{
      display: flex;
      justify-content: space-between;
      gap: 18px;
      align-items: flex-start;
      flex-wrap: wrap;
    }}
    .hero-copy {{
      min-width: min(100%, 620px);
      flex: 1 1 620px;
    }}
    .eyebrow {{
      margin: 0 0 10px;
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.18em;
      color: var(--teal);
      font-weight: 700;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(30px, 3.6vw, 46px);
      line-height: 1.05;
      letter-spacing: 0;
    }}
    .lede {{
      margin: 12px 0 0;
      max-width: 780px;
      color: var(--muted);
      line-height: 1.5;
    }}
    .runtime-note {{
      margin: 14px 0 0;
      max-width: 780px;
      border-left: 4px solid var(--accent);
      padding: 10px 14px;
      border-radius: 12px;
      background: var(--runtime-note-bg);
      color: var(--ink);
      line-height: 1.5;
    }}
{dashboard_controls_css}
{render_dashboard_semantic_css()}
    .overview-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-top: 24px;
    }}
    .metric-card {{
      background: var(--panel-strong);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px 18px;
    }}
    .metric-label {{
      color: var(--muted);
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      margin-bottom: 8px;
    }}
    .metric-value {{
      color: var(--ink);
      font-size: 24px;
      font-weight: 700;
    }}
    .metric-value-line {{
      display: block;
      line-height: 1.15;
    }}
{render_section_navigation_css()}
    main {{
      display: block;
    }}
    .measurement-section {{
      margin-top: 18px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 22px;
    }}
    .dashboard-section {{
      scroll-margin-top: 18px;
    }}
    .section-top {{
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: flex-start;
      flex-wrap: wrap;
      margin: 0 0 10px;
    }}
    .section-top h2 {{
      margin: 0;
      font-size: 24px;
      line-height: 1.25;
    }}
    .section-meta {{
      color: var(--muted);
      margin-top: 8px;
      line-height: 1.5;
    }}
    .section-actions {{
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      justify-content: flex-end;
      gap: 10px;
    }}
    .card, .chart-card, .dashboard-messages {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
    }}
    .card {{
      padding: 12px 14px;
    }}
    .card-label {{
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 6px;
    }}
    .card-value {{
      font-size: 20px;
      font-weight: 650;
    }}
    .chart-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 420px), 1fr));
      gap: 14px;
      padding-bottom: 24px;
    }}
    .chart-card {{
      min-height: 420px;
      padding: 12px;
    }}
    .chart-header {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin: 0 0 8px;
    }}
    .chart-title {{
      font-size: 15px;
      font-weight: 650;
      margin: 0;
    }}
    .plotly-expand-trigger {{
      appearance: none;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--panel);
      color: var(--text);
      cursor: pointer;
      font-size: 12px;
      font-weight: 650;
      padding: 5px 8px;
      white-space: nowrap;
    }}
    .plotly-expand-trigger:hover {{
      border-color: var(--accent);
      color: var(--accent);
    }}
    .plotly-chart {{
      width: 100%;
      height: 360px;
    }}
    .chart-image {{
      width: 100%;
      max-height: 360px;
      object-fit: contain;
      background: #ffffff;
      border: 1px solid var(--line);
      border-radius: 6px;
    }}
    .chart-snapshot {{
      margin-top: 10px;
    }}
    .chart-snapshot summary {{
      cursor: pointer;
      color: var(--muted);
      font-size: 12px;
      margin-bottom: 6px;
    }}
    .chart-lightbox {{
      width: min(96vw, 1280px);
      max-width: 1280px;
      border: 0;
      border-radius: 8px;
      padding: 0;
      background: transparent;
    }}
    .chart-lightbox::backdrop {{
      background: rgba(15, 23, 42, 0.74);
    }}
    .chart-lightbox-panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
    }}
    .chart-lightbox-header {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 10px;
    }}
    .chart-lightbox-title {{
      font-size: 16px;
      font-weight: 650;
    }}
    .chart-lightbox-close {{
      appearance: none;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--panel);
      color: var(--text);
      cursor: pointer;
      font-size: 12px;
      font-weight: 650;
      padding: 5px 8px;
    }}
    .chart-lightbox-plotly {{
      width: 100%;
      height: min(82vh, 760px);
    }}
    .chart-notes {{
      margin: 10px 0 0;
      padding-left: 18px;
      color: var(--muted);
      font-size: 12px;
      line-height: 1.35;
    }}
    .chart-stats {{
      margin-top: 10px;
    }}
    .chart-stats summary {{
      cursor: pointer;
      color: var(--muted);
      font-size: 12px;
      font-weight: 650;
      margin-bottom: 8px;
    }}
    .chart-stats-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 10px;
    }}
    .chart-stats-table {{
      border: 1px solid var(--line);
      border-radius: 6px;
      overflow: hidden;
    }}
    .chart-stats-title {{
      padding: 7px 8px;
      font-size: 12px;
      font-weight: 650;
      background: #e2e8f0;
      color: #0f172a;
      border-bottom: 1px solid #cbd5e1;
    }}
    .chart-stats table {{
      font-size: 12px;
    }}
    .chart-stats th {{
      padding: 6px 7px;
      background: #0f172a;
      color: #f8fafc;
      border-bottom: 1px solid #020617;
      text-align: left;
    }}
    .chart-stats td {{
      padding: 5px 7px;
    }}
    .dashboard-messages {{
      padding: 12px 14px;
      margin: 18px 0 0;
    }}
    .dashboard-messages summary {{
      cursor: pointer;
      font-size: 16px;
      font-weight: 650;
      list-style-position: inside;
    }}
    .dashboard-messages summary::marker {{
      color: var(--accent);
    }}
    .dashboard-messages ul {{
      margin: 10px 0 0;
      padding-left: 18px;
    }}
    .attention-needed {{
      border-color: rgba(180, 83, 9, 0.35);
      background: rgba(180, 83, 9, 0.08);
    }}
    .run-notes {{
      background: var(--panel);
    }}
    .insight-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 10px;
      margin: 0 0 12px;
    }}
    .insight-card {{
      background: var(--detail-panel-bg);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px 12px;
    }}
    .insight-label {{
      color: var(--muted);
      font-size: 12px;
      font-weight: 650;
      margin-bottom: 5px;
    }}
    .insight-value {{
      font-size: 13px;
      line-height: 1.4;
    }}
    .stats-section {{
      margin: 0 0 14px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px 14px;
    }}
    .stats-section > summary {{
      cursor: pointer;
      font-size: 17px;
      font-weight: 650;
      list-style-position: inside;
    }}
    .stats-section-grid {{
      display: grid;
      gap: 12px;
      margin-top: 12px;
    }}
    .stats-card {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
      overflow-x: auto;
    }}
    .stats-card h2 {{
      margin: 0 0 10px;
      font-size: 17px;
    }}
    .stats-card > summary {{
      cursor: pointer;
      font-size: 15px;
      font-weight: 650;
      list-style-position: inside;
    }}
    .stats-card-body {{
      margin-top: 10px;
    }}
    .stats-subsection {{
      border-top: 1px solid var(--line);
      margin-top: 10px;
      padding-top: 10px;
    }}
    .stats-subsection summary {{
      cursor: pointer;
      font-size: 14px;
      font-weight: 650;
      margin-bottom: 8px;
    }}
    table {{
      border-collapse: collapse;
      width: 100%;
      font-size: 13px;
    }}
    th, td {{
      border-bottom: 1px solid var(--line);
      padding: 7px 8px;
      text-align: left;
      vertical-align: top;
    }}
    th {{
      color: var(--muted);
      font-weight: 650;
      white-space: nowrap;
    }}
{render_dashboard_compact_hero_css()}
    @media (max-width: 640px) {{
      .shell {{
        width: min(100vw - 20px, 1480px);
        padding: 12px 0 32px;
      }}
      .hero, .measurement-section {{
        padding: 18px;
      }}
      .dashboard-control-bar {{
        justify-content: flex-start;
        margin-top: 12px;
      }}
      .chart-grid {{
        grid-template-columns: 1fr;
      }}
      .chart-card {{
        min-height: 360px;
      }}
      .plotly-chart {{
        height: 310px;
      }}
    }}
    html[data-plotly-unavailable] :is(.plotly-chart, .plotly-expand-trigger, .visual-settings-trigger) {{
      display: none;
    }}
    html[data-plotly-unavailable] .chart-card,
    .chart-card[data-plotly-failed] {{
      min-height: 0;
    }}
  </style>
{render_dashboard_noscript_styles()}
</head>
<body>
  <a class="skip-link" href="#dashboard-content">Skip to dashboard content</a>
  <div class="shell">
    {hero_markup}
    <main id="dashboard-content" tabindex="-1">
    {attention_markup}
    {takeaways_markup}
    {run_notes_markup}
    {groupstats_markup}
    {chart_markup}
    </main>
  </div>
  {lightbox_markup}
  {visual_dialog_markup}
{plotly_runtime}
{_render_dashboard_theme_runtime()}
</body>
</html>
"""


def _plotly_chart_payloads(charts: list[Any]) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for chart in charts:
        if not isinstance(chart, dict) or not isinstance(chart.get("plotly_spec"), dict):
            continue
        payloads.append(
            {
                "id": chart.get("id"),
                "title": chart.get("title") or chart.get("id") or "Chart",
                "plotly_spec": chart.get("plotly_spec"),
                **(
                    {"optimization_options": chart.get("optimization_options")}
                    if isinstance(chart.get("optimization_options"), list)
                    else {}
                ),
            }
        )
    return payloads


def _dashboard_visual_preview_labels_from_charts(charts: list[Any]) -> tuple[str, ...]:
    labels: list[str] = []
    seen: set[str] = set()

    def add_label(raw_label: Any) -> None:
        label = _strip_group_count_suffix(str(raw_label or "").strip())
        key = label.casefold()
        if not key or key in seen:
            return
        seen.add(key)
        labels.append(label)

    for chart in charts:
        if not isinstance(chart, dict):
            continue
        for label in chart.get("group_labels") or []:
            add_label(label)
        for variant in _plotly_spec_variants(chart.get("plotly_spec")):
            for label in _series_labels_from_plotly_spec(variant):
                add_label(label)
    return dashboard_visual_preview_labels(labels)


def _series_labels_from_plotly_spec(spec: dict[str, Any]) -> list[str]:
    return _shared_series_labels_from_plotly_spec(
        spec,
        extra_generic_labels={"all production rows"},
    )


def _render_dashboard_section(*, section_id: str, title: str, body: str, subtitle: str = "") -> str:
    if not str(body or "").strip():
        return ""
    header = render_section_header(
        title,
        subtitle,
        actions=render_back_to_dashboard_start(),
    )
    return (
        f'<section id="{html.escape(section_id)}" class="measurement-section dashboard-section">'
        f"{header}{body}"
        "</section>"
    )


def _render_chart_section(chart: dict[str, Any], *, section_id: str) -> str:
    title = str(chart.get("title") or chart.get("id") or "Chart")
    subtitle_parts = [
        str(chart.get("chart_type") or "").replace("_", " ").title(),
        str(chart.get("field_name") or "").strip(),
    ]
    subtitle = " | ".join(part for part in subtitle_parts if part)
    header = render_section_header(
        title,
        subtitle,
        actions=render_back_to_dashboard_start(),
    )
    return (
        f'<section id="{html.escape(section_id)}" class="measurement-section dashboard-section">'
        f"{header}"
        f'<div class="chart-grid">{_render_chart_shell(chart)}</div>'
        "</section>"
    )


def _render_chart_lightbox() -> str:
    return (
        '<dialog id="chart-lightbox" class="chart-lightbox" aria-modal="true" aria-label="Enlarged chart" data-dashboard-key-component tabindex="-1">'
        '<div class="chart-lightbox-panel">'
        '<div class="chart-lightbox-header">'
        '<div id="chart-lightbox-title" class="chart-lightbox-title">Chart</div>'
        '<button type="button" id="chart-lightbox-close" class="chart-lightbox-close">Close (Esc; Q in viewer)</button>'
        '</div>'
        '<div id="chart-lightbox-plotly" class="chart-lightbox-plotly" aria-label="Enlarged interactive chart"></div>'
        '<p class="plotly-chart-fallback runtime-note" role="status" hidden>'
        'The enlarged interactive chart could not be displayed. Close this view to return to the dashboard.</p>'
        '</div>'
        '</dialog>'
    )


def _production_dashboard_plotly_theme_tokens() -> dict[str, Any]:
    return {
        "light": {
            "colorway": list(PLOT_COLORWAY),
            "paper_bg": "rgba(255,255,255,0)",
            "plot_bg": "#ffffff",
            "font": "#1f2933",
            "grid": SUMMARY_PLOT_PALETTE["grid"],
            "zero": SUMMARY_PLOT_PALETTE["grid"],
            "axis": SUMMARY_PLOT_PALETTE["axis_spine"],
            "legend_bg": "rgba(255,255,255,0.86)",
            "legend_border": SUMMARY_PLOT_PALETTE["annotation_box_edge"],
            "hover_bg": "#ffffff",
            "hover_font": "#1f2933",
            "annotation_bg": "#ffffff",
            "bar_outline": "#ffffff",
            "color_remap": {},
        },
        "dark": {
            "colorway": ["#57b3b3", "#ff9d5c", "#5fd6ba", "#ff8c73", "#b59cff", "#8bb8ff"],
            "paper_bg": "rgba(0,0,0,0)",
            "plot_bg": "#20252c",
            "font": "#edf1f7",
            "grid": "rgba(237,241,247,0.12)",
            "zero": "rgba(237,241,247,0.16)",
            "axis": "rgba(237,241,247,0.22)",
            "legend_bg": "rgba(21,24,29,0.82)",
            "legend_border": "rgba(237,241,247,0.14)",
            "hover_bg": "#10151c",
            "hover_font": "#f8fafc",
            "annotation_bg": "#20252c",
            "bar_outline": "#15181d",
            "color_remap": {
                "#245a5a": "#57b3b3",
                "#d55e00": "#ff9d5c",
                "#009e73": "#5fd6ba",
                "#1f2933": "#edf1f7",
                "#ffffff": "#15181d",
            },
        },
    }


def _render_plotly_runtime(
    charts_json: str,
    *,
    snapshot_id: str = "",
    dashboard_visual_settings: dict[str, Any] | None = None,
    preview_labels: list[str] | tuple[str, ...] | None = None,
) -> str:
    theme_tokens_json = json.dumps(
        _production_dashboard_plotly_theme_tokens(),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    visual_runtime_js = render_dashboard_visual_runtime_js(
        snapshot_id=snapshot_id,
        initial_settings=dashboard_visual_settings,
        preview_labels=preview_labels,
    )
    return (
        f'\n  <script id="production-dashboard-charts" type="application/json">{charts_json}</script>\n'
        "  <script>\n"
        "    const chartData = JSON.parse(document.getElementById('production-dashboard-charts').textContent);\n"
        "    const chartById = new Map(chartData.map((chart) => [chart.id, chart]));\n"
        f"    const productionPlotlyThemeTokens = {theme_tokens_json};\n"
        + visual_runtime_js
        + """
    const currentPlotlyTheme = () => (
      productionPlotlyThemeTokens[document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light']
      || productionPlotlyThemeTokens.light
    );
    const remapPlotlyColor = (value, colorRemap) => {
      if (typeof value !== 'string') return value;
      return colorRemap[value.trim().toLowerCase()] || value;
    };
    const remapPlotlyTraceForTheme = (trace, colorRemap) => {
      if (!trace || typeof trace !== 'object') return trace;
      const nextTrace = Object.assign({}, trace);
      const meta = (nextTrace.meta && typeof nextTrace.meta === 'object') ? nextTrace.meta : {};
      const preserveColor = Boolean(meta.dashboard_visual_preserve_color);
      if (nextTrace.line && typeof nextTrace.line === 'object') {
        nextTrace.line = Object.assign({}, nextTrace.line, {
          color: preserveColor ? nextTrace.line.color : remapPlotlyColor(nextTrace.line.color, colorRemap),
        });
      }
      if (nextTrace.marker && typeof nextTrace.marker === 'object') {
        nextTrace.marker = Object.assign({}, nextTrace.marker);
        if (typeof nextTrace.marker.color === 'string' && !preserveColor) {
          nextTrace.marker.color = remapPlotlyColor(nextTrace.marker.color, colorRemap);
        }
        if (nextTrace.marker.line && typeof nextTrace.marker.line === 'object') {
          nextTrace.marker.line = Object.assign({}, nextTrace.marker.line, {
            color: preserveColor
              ? nextTrace.marker.line.color
              : remapPlotlyColor(nextTrace.marker.line.color, colorRemap),
          });
        }
      }
      if (typeof nextTrace.fillcolor === 'string' && !preserveColor) {
        nextTrace.fillcolor = remapPlotlyColor(nextTrace.fillcolor, colorRemap);
      }
      return nextTrace;
    };
    const applyThemeToPlotlySpec = (rawSpec) => {
      const spec = clonePlotlySpec(rawSpec);
      const layout = (spec.layout && typeof spec.layout === 'object') ? spec.layout : {};
      const theme = currentPlotlyTheme();
      const colorRemap = theme.color_remap || {};
      layout.paper_bgcolor = theme.paper_bg;
      layout.plot_bgcolor = theme.plot_bg;
      const layoutMeta = (layout.meta && typeof layout.meta === 'object') ? layout.meta : {};
      if (!layoutMeta.dashboard_visual_preserve_colorway) {
        layout.colorway = Array.isArray(theme.colorway) ? theme.colorway.slice() : layout.colorway;
      }
      layout.font = Object.assign({}, layout.font || {}, { color: theme.font });
      layout.title = Object.assign({}, layout.title || {}, {
        font: Object.assign({}, ((layout.title || {}).font || {}), { color: theme.font }),
      });
      layout.hoverlabel = Object.assign({}, layout.hoverlabel || {}, {
        bgcolor: theme.hover_bg,
        font: Object.assign({}, ((layout.hoverlabel || {}).font || {}), { color: theme.hover_font }),
      });
      layout.legend = Object.assign({}, layout.legend || {}, {
        bgcolor: theme.legend_bg,
        bordercolor: theme.legend_border,
        font: Object.assign({}, ((layout.legend || {}).font || {}), { color: theme.font }),
      });
      Object.keys(layout).forEach((axisKey) => {
        if (!/^xaxis|^yaxis/.test(axisKey) || !layout[axisKey] || typeof layout[axisKey] !== 'object') return;
        const axis = layout[axisKey];
        layout[axisKey] = Object.assign({}, axis, {
          gridcolor: theme.grid,
          zerolinecolor: theme.zero,
          linecolor: theme.axis,
          color: theme.font,
          title: Object.assign({}, axis.title || {}, {
            font: Object.assign({}, ((axis.title || {}).font || {}), { color: theme.font }),
          }),
        });
      });
      if (Array.isArray(layout.annotations)) {
        layout.annotations = layout.annotations.map((annotation) => {
          if (!annotation || typeof annotation !== 'object') return annotation;
          return Object.assign({}, annotation, {
            bgcolor: Object.prototype.hasOwnProperty.call(annotation, 'bgcolor')
              ? annotation.bgcolor
              : theme.annotation_bg,
            font: Object.assign({}, annotation.font || {}, {
              color: remapPlotlyColor((annotation.font && annotation.font.color) || theme.font, colorRemap),
            }),
          });
        });
      }
      if (Array.isArray(layout.shapes)) {
        layout.shapes = layout.shapes.map((shape) => {
          if (!shape || typeof shape !== 'object' || !shape.line || typeof shape.line !== 'object') return shape;
          return Object.assign({}, shape, {
            line: Object.assign({}, shape.line, {
              color: remapPlotlyColor(shape.line.color, colorRemap),
            }),
          });
        });
      }
      if (Array.isArray(spec.data)) {
        spec.data = spec.data.map((trace) => remapPlotlyTraceForTheme(trace, colorRemap));
      }
      spec.layout = layout;
      return spec;
    };
    const staticImageLayerIndexForTrace = (trace) => {
      if (!trace || typeof trace !== 'object') return null;
      if (typeof trace.metroliza_raw_layer_index === 'number') return trace.metroliza_raw_layer_index;
      if (typeof trace.metroliza_static_population_layer_index === 'number') {
        return trace.metroliza_static_population_layer_index;
      }
      return null;
    };
    const plotlySpecHasStaticImageLayer = (spec) => (
      Boolean(spec && Array.isArray(spec.data) && spec.data.some(
        (trace) => staticImageLayerIndexForTrace(trace) !== null
      ))
    );
    const attachRawLayerLegendHandler = (target, chart) => {
      if (!target || typeof target.on !== 'function' || target.dataset.rawLegendHandler === '1') return;
      target.dataset.rawLegendHandler = '1';
      target.on('plotly_legendclick', function(eventData) {
        const curveNumber = eventData && typeof eventData.curveNumber === 'number' ? eventData.curveNumber : -1;
        const trace = (target.data || [])[curveNumber] || (chart.plotly_spec.data || [])[curveNumber];
        const imageIndex = staticImageLayerIndexForTrace(trace);
        if (imageIndex === null) return true;
        const images = (target.layout && target.layout.images) || [];
        const image = images[imageIndex] || {};
        const nextVisible = image.visible === false;
        const update = {};
        update[`images[${imageIndex}].visible`] = nextVisible;
        Plotly.relayout(target, update);
        Plotly.restyle(target, { visible: nextVisible ? true : 'legendonly' }, [curveNumber]);
        return false;
      });
      target.on('plotly_legenddoubleclick', function() {
        const spec = (chart && chart.plotly_spec) || {};
        return !plotlySpecHasStaticImageLayer(spec);
      });
    };
    const plotlyRenders = new WeakMap();
    function showPlotlyRenderFailure(target) {
      target.hidden = true;
      target.dataset.plotlyReady = 'error';
      const panel = target.closest('.chart-card, .chart-lightbox-panel');
      panel.dataset.plotlyFailed = 'true';
      panel.querySelector('.plotly-chart-fallback').hidden = false;
      const expand = panel.querySelector('.plotly-expand-trigger');
      if (expand) expand.disabled = true;
      const snapshot = panel.querySelector('.chart-snapshot');
      if (snapshot) snapshot.open = true;
    }
    async function renderPlotlyChart(target, chart, configOverrides = {}, force = false) {
      if (!target || !chart || !chart.plotly_spec || !window.Plotly) return;
      const pending = plotlyRenders.get(target);
      if (force && pending?.initializing) {
        // Finish the initial plot before replaying the latest dashboard state.
        pending.refresh = true;
        return;
      }
      let needsNewPlot = !force || target.dataset.plotlyReady !== '1';
      const render = { initializing: needsNewPlot, refresh: false };
      plotlyRenders.set(target, render);
      try {
        target.dataset.dashboardChartKey = String(chart.id || '');
        const chartKey = typeof dashboardChartKeyForContainer === 'function'
          ? dashboardChartKeyForContainer(target)
          : String(chart.id || '');
        do {
          render.refresh = false;
          const baseSpec = clonePlotlySpec(chart.plotly_spec);
          const visualSpec = applyDashboardVisualsToPlotlySpec(baseSpec);
          const markedSpec = typeof applyDashboardPointMarksToPlotlySpec === 'function'
            ? applyDashboardPointMarksToPlotlySpec(visualSpec, chartKey)
            : visualSpec;
          const spec = applyThemeToPlotlySpec(markedSpec);
          const config = Object.assign({}, spec.config || {}, configOverrides);
          if (plotlySpecHasStaticImageLayer(spec) && !Object.prototype.hasOwnProperty.call(config, 'doubleClick')) {
            config.doubleClick = 'reset';
          }
          if (needsNewPlot) {
            await Plotly.newPlot(target, spec.data || [], spec.layout || {}, config);
          } else {
            await Plotly.react(target, spec.data || [], spec.layout || {}, config);
          }
          if (plotlyRenders.get(target) !== render) return;
          needsNewPlot = false;
        } while (render.refresh);
        attachRawLayerLegendHandler(target, chart);
        if (typeof window.metrolizaInstallVisualSelectionHandlers === 'function') {
          window.metrolizaInstallVisualSelectionHandlers(target);
        }
        target.dataset.plotlyReady = '1';
        return true;
      } catch {
        if (plotlyRenders.get(target) === render) showPlotlyRenderFailure(target);
        return false;
      } finally {
        if (plotlyRenders.get(target) === render) plotlyRenders.delete(target);
      }
    }
    function refreshPlotlyCharts() {
      for (const chart of chartData) {
        const target = document.getElementById(chart.id);
        if (target && (target.dataset.plotlyReady === '1' || plotlyRenders.get(target)?.initializing)) {
          renderPlotlyChart(target, chart, {}, true);
        }
      }
    }
    const lightbox = document.getElementById('chart-lightbox');
    const lightboxPlotly = document.getElementById('chart-lightbox-plotly');
    const lightboxTitle = document.getElementById('chart-lightbox-title');
    const lightboxClose = document.getElementById('chart-lightbox-close');
    async function refreshOpenLightboxPlotly() {
      if (!lightbox || !lightbox.open || !lightboxPlotly || !lightboxPlotly.dataset.chartId) return;
      const chart = chartById.get(lightboxPlotly.dataset.chartId);
      if (chart && await renderPlotlyChart(lightboxPlotly, chart, { responsive: true }, true)
          && lightbox.open && lightboxPlotly.dataset.chartId === chart.id) {
        Plotly.Plots.resize(lightboxPlotly);
      }
    }
    function closeLightbox() {
      if (!lightbox || !lightbox.open) return;
      closeDashboardDialog(lightbox);
    }
    async function openLightbox(chartId, trigger) {
      const chart = chartById.get(chartId);
      if (!chart || !lightbox || !lightboxPlotly) return;
      if (lightboxTitle) lightboxTitle.textContent = chart.title || chartId;
      Plotly.purge(lightboxPlotly);
      lightboxPlotly.dataset.plotlyReady = '0';
      lightboxPlotly.removeAttribute('data-raw-legend-handler');
      delete lightboxPlotly.__metrolizaVisualSelectionHandlers;
      lightboxPlotly.dataset.chartId = chartId;
      lightboxPlotly.hidden = false;
      lightbox.querySelector('.plotly-chart-fallback').hidden = true;
      openDashboardDialog(lightbox, trigger);
      if (await renderPlotlyChart(lightboxPlotly, chart, { responsive: true })
          && lightbox.open && lightboxPlotly.dataset.chartId === chartId) {
        Plotly.Plots.resize(lightboxPlotly);
      }
    }
    initializeDashboardVisualControls();
    if (typeof window.Plotly?.newPlot === 'function') {
      for (const chart of chartData) {
        const target = document.getElementById(chart.id);
        renderPlotlyChart(target, chart);
      }
      document.querySelectorAll('.plotly-expand-trigger[data-chart-id]').forEach((trigger) => {
        trigger.addEventListener('click', () => openLightbox(trigger.dataset.chartId, trigger));
      });
    } else {
      document.documentElement.dataset.plotlyUnavailable = 'true';
      document.getElementById('plotly-runtime-unavailable').hidden = false;
      document.querySelectorAll('.plotly-chart').forEach(showPlotlyRenderFailure);
    }
    if (lightbox) {
      lightbox.addEventListener('click', (event) => {
        if (event.target === lightbox) closeLightbox();
      });
      lightbox.addEventListener('close', () => {
        if (lightboxPlotly) {
          plotlyRenders.delete(lightboxPlotly);
          Plotly.purge(lightboxPlotly);
          lightboxPlotly.dataset.plotlyReady = '0';
          lightboxPlotly.removeAttribute('data-raw-legend-handler');
          delete lightboxPlotly.__metrolizaVisualSelectionHandlers;
          lightboxPlotly.removeAttribute('data-chart-id');
        }
      });
    }
    if (lightboxClose) {
      lightboxClose.addEventListener('click', closeLightbox);
    }
    bindDashboardComponentKeys(lightbox, { close: lightboxClose });
  </script>
"""
    )


def _render_dashboard_theme_runtime() -> str:
    """Bind theme controls for both interactive and snapshot-only exports."""

    return (
        "  <script>\n"
        "    (() => {\n"
        f"      const themeStorageKey = {json.dumps(DASHBOARD_THEME_STORAGE_KEY)};\n"
        + render_dashboard_theme_runtime_helpers()
        + """
      const themeOptions = document.querySelectorAll('.theme-option');
      const applyThemeChoice = (choice, { persist = false, rerender = true } = {}) => {
        const normalizedChoice = sanitizeThemeChoice(choice);
        document.documentElement.dataset.themeChoice = normalizedChoice;
        document.documentElement.dataset.theme = resolveTheme(normalizedChoice);
        if (persist) persistThemeChoice(normalizedChoice);
        themeOptions.forEach((button) => {
          const active = button.getAttribute('data-theme-choice') === normalizedChoice;
          button.setAttribute('aria-pressed', active ? 'true' : 'false');
          button.dataset.active = active ? '1' : '0';
        });
        if (rerender && typeof refreshPlotlyCharts === 'function') {
          refreshPlotlyCharts();
          refreshOpenLightboxPlotly();
        }
      };
      applyThemeChoice(readStoredThemeChoice(), { rerender: false });
      themeOptions.forEach((button) => {
        button.addEventListener('click', () => {
          applyThemeChoice(button.getAttribute('data-theme-choice') || 'auto', { persist: true });
        });
      });
      const onSystemThemeChange = () => {
        if (currentThemeChoice() === 'auto') applyThemeChoice('auto');
      };
      if (typeof themeMedia?.addEventListener === 'function') {
        themeMedia.addEventListener('change', onSystemThemeChange);
      } else if (typeof themeMedia?.addListener === 'function') {
        themeMedia.addListener(onSystemThemeChange);
      }
    })();
  </script>
"""
    )


def _summary_presentation(summary: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Partition existing display rows; do not recalculate analytics or alter the manifest."""
    context_labels = {"Sheet", "Filters", "Time bucket", "Aggregation", "Groups"}
    technical_labels = {"Dashboard interactivity"}
    static_layer = summary.get("static_population_layer")
    if not (isinstance(static_layer, dict) and _summary_int(static_layer.get("applied_chart_count"))):
        technical_labels.add("Large group layers")
    counts, context, notes = [], [], []
    for label, value in _summary_card_rows(summary):
        if label == "Source":
            continue  # The identical source label is already the hero headline.
        if label in technical_labels:
            notes.append(f"{label}: {value}")
        elif label in context_labels:
            context.append((label, value))
        else:
            counts.append((label, value))
    return render_dashboard_overview_cards(counts), render_dashboard_context(context), tuple(notes)


def _render_summary_cards(summary: dict[str, Any]) -> str:
    return render_dashboard_overview_cards(_summary_card_rows(summary))


def _summary_int(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _summary_float(value: Any) -> float | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, int | float | np.integer | np.floating):
        number = float(value)
        return number if np.isfinite(number) else None
    text = str(value).strip()
    if not text or text.casefold() in {"n/a", "na", "nan", "none", "-"}:
        return None
    match = re.search(
        r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?",
        text.replace(",", ""),
    )
    if not match:
        return None
    try:
        number = float(match.group(0))
    except ValueError:
        return None
    return number if np.isfinite(number) else None


def _format_takeaway_number(value: Any) -> str:
    number = _summary_float(value)
    if number is None:
        return ""
    magnitude = abs(number)
    if magnitude >= 1000:
        text = f"{number:,.0f}" if float(number).is_integer() else f"{number:,.1f}"
    elif magnitude >= 100:
        text = f"{number:.1f}"
    elif magnitude >= 10:
        text = f"{number:.2f}"
    elif magnitude >= 1:
        text = f"{number:.3f}"
    else:
        text = f"{number:.3g}"
    if "." in text and "e" not in text.casefold():
        text = text.rstrip("0").rstrip(".")
    return text


def _format_takeaway_count(value: Any) -> str:
    number = _summary_float(value)
    if number is None:
        return ""
    nearest = int(round(number))
    if np.isclose(number, nearest, rtol=0.0, atol=1e-9):
        return f"{nearest:,}"
    return _format_takeaway_number(number)


def _format_takeaway_percent(value: Any) -> str:
    text = str(value or "").strip()
    if "%" in text and text.casefold() not in {"n/a", "na", "nan"}:
        return clean_dashboard_copy(text)
    number = _summary_float(value)
    if number is None:
        return ""
    percent = number if abs(number) > 1 else number * 100.0
    formatted = f"{percent:.2f}".rstrip("0").rstrip(".")
    return f"{formatted}%"


def _truthy_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y", "significant"}


def _metric_title(metric: dict[str, Any]) -> str:
    for key in ("metric", "display_label", "label", "field_name"):
        text = str(metric.get(key) or "").strip()
        if text:
            return _friendly_group_field_name(text) if key == "field_name" else text
    return "Metric"


def _sentence_case(value: Any) -> str:
    text = clean_dashboard_copy(value)
    if not text:
        return ""
    return text[:1].upper() + text[1:] if text[:1].islower() else text


def _sentence(value: Any) -> str:
    text = _sentence_case(value)
    if text and text[-1] not in ".!?":
        text = f"{text}."
    return text


def _join_takeaway_sentences(*parts: Any) -> str:
    sentences: list[str] = []
    seen: set[str] = set()
    for part in parts:
        sentence = _sentence(part)
        key = sentence.casefold()
        if sentence and key not in seen:
            seen.add(key)
            sentences.append(sentence)
    return " ".join(sentences)


def _groupstats_metrics(groupstats: dict[str, Any]) -> list[dict[str, Any]]:
    metrics = groupstats.get("metrics") if isinstance(groupstats.get("metrics"), list) else []
    return [metric for metric in metrics if isinstance(metric, dict)]


def _metric_priority(metric: dict[str, Any]) -> float:
    primary = metric.get("primary_insight") if isinstance(metric.get("primary_insight"), dict) else {}
    priority = _summary_float(primary.get("priority_score"))
    if priority is not None:
        return priority
    significant_rows = [
        row
        for row in metric.get("pairwise_rows", [])
        if isinstance(row, dict) and _truthy_flag(row.get("significant"))
    ]
    if significant_rows:
        return 75.0
    capability = _metric_capability_candidate(metric)
    if capability is not None:
        _group, value, _label = capability
        if value < 1.0:
            return 70.0
        if value < 1.33:
            return 55.0
    return 0.0


def _metric_primary_takeaway(metric: dict[str, Any]) -> tuple[str, str] | None:
    primary = metric.get("primary_insight")
    metric_name = _metric_title(metric)
    if isinstance(primary, dict):
        headline = primary.get("headline")
        why = primary.get("why")
        combined = _join_takeaway_sentences(headline, why)
        if combined:
            return "Group insight", f"{metric_name}: {combined}"
    takeaway = metric.get("metric_takeaway")
    if takeaway:
        return "Metric insight", f"{metric_name}: {_sentence(takeaway)}"
    legacy = metric.get("insights")
    if isinstance(legacy, list):
        combined = _join_takeaway_sentences(*legacy[:2])
        if combined:
            return "Metric insight", f"{metric_name}: {combined}"
    return None


def _metric_action_takeaway(metric: dict[str, Any]) -> tuple[str, str] | None:
    primary = metric.get("primary_insight")
    action = primary.get("first_action") if isinstance(primary, dict) else None
    action = action or metric.get("recommended_action")
    if not action:
        return None
    return "Recommended action", f"{_metric_title(metric)}: {_sentence(action)}"


def _best_pairwise_row(metric: dict[str, Any]) -> dict[str, Any] | None:
    rows = metric.get("pairwise_rows") if isinstance(metric.get("pairwise_rows"), list) else []
    significant_rows = [
        row for row in rows if isinstance(row, dict) and _truthy_flag(row.get("significant"))
    ]
    if not significant_rows:
        return None

    def rank(row: dict[str, Any]) -> tuple[float, float]:
        p_value = _summary_float(row.get("adjusted_p_value"))
        if p_value is None:
            p_value = _summary_float(row.get("p_value"))
        effect = abs(_summary_float(row.get("effect_size")) or 0.0)
        return (p_value if p_value is not None else float("inf"), -effect)

    return min(significant_rows, key=rank)


def _metric_pairwise_takeaway(metric: dict[str, Any]) -> tuple[str, str] | None:
    best = _best_pairwise_row(metric)
    if best is None:
        return None
    metric_name = _metric_title(metric)
    group_a = clean_dashboard_copy(best.get("group_a")) or "Group A"
    group_b = clean_dashboard_copy(best.get("group_b")) or "Group B"
    details = [f"{metric_name}: {group_a} and {group_b} differ"]
    delta = _format_takeaway_number(best.get("delta_mean"))
    if delta:
        details.append(f"mean shift {delta}")
    p_value = _format_takeaway_number(best.get("adjusted_p_value") or best.get("p_value"))
    if p_value:
        details.append(f"adjusted p={p_value}")
    effect = _format_takeaway_number(best.get("effect_size"))
    if effect:
        effect_type = clean_dashboard_copy(best.get("effect_type")) or "effect"
        details.append(f"{effect_type}={effect}")
    return "Group difference", f"{'; '.join(details)}."


def _metric_similarity_takeaway(metric: dict[str, Any]) -> tuple[str, str] | None:
    rows = metric.get("pairwise_rows") if isinstance(metric.get("pairwise_rows"), list) else []
    valid_rows = [row for row in rows if isinstance(row, dict)]
    if not valid_rows or any(_truthy_flag(row.get("significant")) for row in valid_rows):
        return None
    return (
        "Group similarity",
        f"{_metric_title(metric)}: compared groups do not show a statistically significant "
        "difference in the available pairwise tests.",
    )


def _metric_capability_candidate(metric: dict[str, Any]) -> tuple[str, float, str] | None:
    candidates: list[tuple[str, float, str]] = []
    rows = metric.get("descriptive_stats") if isinstance(metric.get("descriptive_stats"), list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        group = clean_dashboard_copy(row.get("group")) or "all rows"
        for key, label in (("cpk", "Cpk"), ("capability", "capability"), ("cp", "Cp")):
            value = _summary_float(row.get(key))
            if value is not None:
                candidates.append((group, value, label))
                break
    capability = metric.get("capability") if isinstance(metric.get("capability"), dict) else {}
    for key, label in (("cpk", "Cpk"), ("capability", "capability"), ("cp", "Cp")):
        value = _summary_float(capability.get(key))
        if value is not None:
            candidates.append(("all rows", value, label))
            break
    if not candidates:
        return None
    return min(candidates, key=lambda item: item[1])


def _metric_capability_takeaway(metric: dict[str, Any]) -> tuple[str, str] | None:
    spec_status = str(metric.get("spec_status") or "").strip().casefold()
    if spec_status in {"", "no_spec", "not_applicable", "missing_specs"}:
        return None
    candidate = _metric_capability_candidate(metric)
    if candidate is None:
        return None
    group, value, capability_label = candidate
    formatted = _format_takeaway_number(value)
    metric_name = _metric_title(metric)
    if value < 1.0:
        return (
            "Capability risk",
            f"{metric_name}: {group} is below the capability target "
            f"({capability_label}={formatted}); review centering and variation.",
        )
    if value < 1.33:
        return (
            "Capability watch",
            f"{metric_name}: {group} is marginal against the common 1.33 capability target "
            f"({capability_label}={formatted}).",
        )
    return (
        "Capability",
        f"{metric_name}: reported groups meet the common 1.33 capability target "
        f"(lowest {capability_label}={formatted} in {group}).",
    )


def _chart_stats_rows(table: dict[str, Any]) -> dict[str, Any]:
    rows = table.get("rows") if isinstance(table.get("rows"), list) else []
    normalized: dict[str, Any] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        label = str(row.get("label") or "").strip().casefold()
        if label:
            normalized[label] = row.get("value")
    return normalized


def _chart_spec_takeaway(charts: list[Any]) -> tuple[str, str] | None:
    candidates: list[dict[str, Any]] = []
    valid_tables = 0
    for chart in charts:
        if not isinstance(chart, dict):
            continue
        chart_title = clean_dashboard_copy(chart.get("title")) or "Chart"
        stats_tables = chart.get("stats_tables") if isinstance(chart.get("stats_tables"), list) else []
        for table in stats_tables:
            if not isinstance(table, dict):
                continue
            row_map = _chart_stats_rows(table)
            nok = _summary_float(row_map.get("nok"))
            samples = _summary_float(row_map.get("samples"))
            if nok is None:
                continue
            valid_tables += 1
            group = clean_dashboard_copy(table.get("title")) or "all rows"
            percent = _format_takeaway_percent(row_map.get("nok %"))
            candidates.append(
                {
                    "chart": chart_title,
                    "group": group,
                    "nok": nok,
                    "samples": samples,
                    "percent": percent,
                }
            )
    nonconforming = [candidate for candidate in candidates if candidate["nok"] > 0]
    if nonconforming:
        nonconforming.sort(
            key=lambda item: (
                _summary_float(str(item["percent"]).replace("%", "")) or -1.0,
                item["nok"],
            ),
            reverse=True,
        )
        top = nonconforming[0]
        count = _format_takeaway_count(top["nok"])
        count_number = int(round(top["nok"]))
        part_text = (
            _plural_summary_count(count_number, "part")
            if np.isclose(top["nok"], count_number, rtol=0.0, atol=1e-9)
            else f"{count} parts"
        )
        verb = "is" if np.isclose(top["nok"], 1.0, rtol=0.0, atol=1e-9) else "are"
        sample_text = ""
        sample_count = _format_takeaway_count(top["samples"])
        if sample_count:
            sample_text = f" out of {sample_count}"
        percent_text = f" ({top['percent']})" if top["percent"] else ""
        return (
            "Out of spec",
            f"{top['chart']}: {part_text}{sample_text} {verb} out of spec{percent_text} "
            f"in {top['group']}.",
        )
    if valid_tables:
        return (
            "Specification",
            "No out-of-spec parts are reported in the rendered chart statistics.",
        )
    return None


def _chart_capability_takeaway(charts: list[Any]) -> tuple[str, str] | None:
    candidates: list[tuple[str, str, float]] = []
    for chart in charts:
        if not isinstance(chart, dict):
            continue
        chart_title = clean_dashboard_copy(chart.get("title")) or "Chart"
        stats_tables = chart.get("stats_tables") if isinstance(chart.get("stats_tables"), list) else []
        for table in stats_tables:
            if not isinstance(table, dict):
                continue
            row_map = _chart_stats_rows(table)
            cpk = _summary_float(row_map.get("cpk"))
            if cpk is None:
                continue
            group = clean_dashboard_copy(table.get("title")) or "all rows"
            candidates.append((chart_title, group, cpk))
    if not candidates:
        return None
    chart_title, group, cpk = min(candidates, key=lambda item: item[2])
    formatted = _format_takeaway_number(cpk)
    if cpk < 1.0:
        return (
            "Capability risk",
            f"{chart_title}: {group} has Cpk={formatted}, below the usual capability target.",
        )
    if cpk < 1.33:
        return (
            "Capability watch",
            f"{chart_title}: {group} has Cpk={formatted}; keep this characteristic under review.",
        )
    return (
        "Capability",
        f"{chart_title}: all reported groups meet the common 1.33 Cpk target "
        f"(lowest Cpk={formatted} in {group}).",
    )


def _chart_outlier_takeaway(charts: list[Any]) -> tuple[str, str] | None:
    candidates: list[tuple[str, str, int]] = []
    inspected = 0
    for chart in charts:
        if not isinstance(chart, dict):
            continue
        chart_type = str(chart.get("chart_type") or "").casefold()
        if chart_type not in {"box", "violin"}:
            continue
        spec = chart.get("plotly_spec") if isinstance(chart.get("plotly_spec"), dict) else {}
        traces = spec.get("data") if isinstance(spec.get("data"), list) else []
        for trace in traces:
            if not isinstance(trace, dict):
                continue
            raw_values = trace.get("y") if isinstance(trace.get("y"), list) else []
            values = [
                number
                for number in (_summary_float(value) for value in raw_values)
                if number is not None
            ]
            if len(values) < 4:
                continue
            inspected += 1
            series = np.asarray(values, dtype=float)
            q1, q3 = np.percentile(series, [25, 75])
            iqr = q3 - q1
            if not np.isfinite(iqr) or iqr <= 0:
                continue
            lower = q1 - 1.5 * iqr
            upper = q3 + 1.5 * iqr
            count = int(np.count_nonzero((series < lower) | (series > upper)))
            if count > 0:
                chart_title = clean_dashboard_copy(chart.get("title")) or "Distribution chart"
                group = clean_dashboard_copy(trace.get("name")) or "all rows"
                candidates.append((chart_title, group, count))
    if candidates:
        candidates.sort(key=lambda item: item[2], reverse=True)
        chart_title, group, count = candidates[0]
        verb = "is" if count == 1 else "are"
        return (
            "Outliers",
            f"{chart_title}: {_plural_summary_count(count, 'possible Tukey outlier')} "
            f"{verb} visible "
            f"in {group}.",
        )
    if inspected:
        return (
            "Outliers",
            "No Tukey outliers were detected in the rendered box or violin charts.",
        )
    return None


def _friendly_time_bucket(value: Any) -> str:
    bucket = str(value or "").strip()
    if not bucket or bucket.casefold() in {"none", "raw", "raw rows"}:
        return ""
    labels = {
        "minute": "By minute",
        "hour": "Hourly",
        "day": "Daily",
        "week": "Weekly",
        "month": "Monthly",
    }
    return labels.get(bucket.casefold(), bucket.replace("_", " ").title())


def _friendly_aggregation_methods(value: Any) -> str:
    if isinstance(value, str):
        methods = [value]
    elif isinstance(value, (list, tuple, set)):
        methods = [str(item) for item in value]
    else:
        methods = []
    labels = [method.strip().replace("_", " ").title() for method in methods if method.strip()]
    return ", ".join(labels)


def _friendly_group_field_name(value: Any) -> str:
    raw = str(value or "").strip()
    folded = raw.casefold()
    if not raw:
        return ""
    if raw == "GROUP" or folded in _MANUAL_GROUP_FIELD_NAMES:
        return "Manual groups"
    if folded == "reference_cohort":
        return "Pasted reference cohorts"
    return raw.replace("_", " ").title()


def _friendly_group_fields(value: Any) -> str:
    if isinstance(value, str):
        fields = [value]
    elif isinstance(value, (list, tuple, set)):
        fields = list(value)
    else:
        fields = []
    labels: list[str] = []
    seen: set[str] = set()
    for field in fields:
        label = _friendly_group_field_name(field)
        if not label:
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        labels.append(label)
    return ", ".join(labels)


def _plural_summary_count(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _summary_card_rows(summary: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
    context = summary.get("dashboard_context") if isinstance(summary.get("dashboard_context"), dict) else {}
    rows: list[tuple[str, Any]] = []
    source_label = str(context.get("source_label") or "").strip()
    if source_label:
        rows.append(("Source", source_label))
    sheet_label = str(context.get("sheet_label") or "").strip()
    if sheet_label:
        rows.append(("Sheet", sheet_label))
    rows.append(("Rows rendered", summary.get("rows", summary.get("source_rows"))))
    source_rows = _summary_int(summary.get("source_rows"))
    rendered_rows = _summary_int(summary.get("rows", summary.get("source_rows")))
    if source_rows is not None and rendered_rows is not None and source_rows > rendered_rows:
        rows.append(("Source rows", source_rows))
    aggregate_rows = _summary_int(summary.get("aggregate_rows"))
    if aggregate_rows and aggregate_rows > 0:
        rows.append(("Summary points", aggregate_rows))
    rows.extend(
        [
            ("Metrics", summary.get("metric_count")),
            ("Charts", summary.get("chart_count")),
        ]
    )
    filter_label = str(context.get("filter_label") or "").strip()
    if filter_label:
        rows.append(("Filters", filter_label))

    time_bucket = _friendly_time_bucket(summary.get("time_bucket"))
    if time_bucket:
        rows.append(("Time bucket", time_bucket))

    aggregation = _friendly_aggregation_methods(summary.get("aggregation_methods"))
    if aggregation:
        rows.append(("Aggregation", aggregation))

    group_fields = _friendly_group_fields(summary.get("group_fields"))
    if group_fields:
        rows.append(("Groups", group_fields))
    elif str(context.get("group_label") or "").strip():
        rows.append(("Groups", str(context.get("group_label")).strip()))

    reference_count = _summary_int(summary.get("reference_cohort_count"))
    if reference_count and reference_count > 0:
        rows.append(("Reference rows", reference_count))

    groupstats_metric_count = _summary_int(summary.get("groupstats_metric_count"))
    if groupstats_metric_count and groupstats_metric_count > 0:
        rows.append(
            (
                "Group comparison",
                _plural_summary_count(groupstats_metric_count, "metric"),
            )
        )
    chart_detail = str(context.get("chart_detail") or "").strip()
    if chart_detail:
        rows.append(("Dashboard interactivity", chart_detail))
    static_population = summary.get("static_population_layer")
    static_population_applied = (
        isinstance(static_population, dict)
        and bool(_summary_int(static_population.get("applied_chart_count")))
    )
    population_layer_detail = str(context.get("population_layer_detail") or "").strip()
    if population_layer_detail and not static_population_applied:
        rows.append(("Large group layers", population_layer_detail))
    if isinstance(static_population, dict) and static_population_applied:
        strategy_counts = static_population.get("render_strategy_counts")
        if isinstance(strategy_counts, dict) and _summary_int(strategy_counts.get("full_density")):
            layer_value = (
                f"Full-source density image in "
                f"{_summary_int(static_population.get('applied_chart_count'))} chart(s)"
            )
        else:
            layer_value = (
                f"Static image in "
                f"{_summary_int(static_population.get('applied_chart_count'))} chart(s)"
            )
        rows.append(
            (
                "Large group layers",
                layer_value,
            )
        )

    return tuple(rows)


def _dashboard_takeaway_rows(
    *,
    summary: dict[str, Any],
    diagnostics: Any,
    groupstats: dict[str, Any],
    charts: list[Any],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(label: str, value: Any) -> None:
        if len(rows) >= 8:
            return
        text = clean_dashboard_copy(value)
        if not text:
            return
        key = (label.casefold(), text.casefold())
        if key not in seen:
            seen.add(key)
            rows.append({"label": label, "value": text})

    del summary, diagnostics

    metrics = sorted(_groupstats_metrics(groupstats), key=_metric_priority, reverse=True)
    for metric in metrics:
        if metric.get("skipped"):
            continue
        primary = _metric_primary_takeaway(metric)
        if primary is not None:
            add(*primary)
            action = _metric_action_takeaway(metric)
            if action is not None:
                add(*action)
            continue
        pairwise = _metric_pairwise_takeaway(metric)
        if pairwise is not None:
            add(*pairwise)
            continue
        similarity = _metric_similarity_takeaway(metric)
        if similarity is not None:
            add(*similarity)

    for metric in metrics:
        if metric.get("skipped"):
            continue
        capability = _metric_capability_takeaway(metric)
        if capability is not None:
            add(*capability)

    for insight in (
        _chart_spec_takeaway(charts),
        _chart_capability_takeaway(charts),
        _chart_outlier_takeaway(charts),
    ):
        if insight is not None:
            add(*insight)

    return rows


def _render_groupstats(groupstats: dict[str, Any]) -> str:
    metrics = groupstats.get("metrics") if isinstance(groupstats.get("metrics"), list) else []
    if not metrics:
        return ""
    cards = []
    for metric in metrics:
        if not isinstance(metric, dict):
            continue
        title = str(metric.get("metric") or metric.get("field_name") or "Metric")
        if metric.get("skipped"):
            reason = humanize_dashboard_reason_code(metric.get("skip_reason")) or "Metric was skipped."
            cards.append(
                '<details class="stats-card">'
                f"<summary>{html.escape(title)}</summary>"
                '<div class="stats-card-body">'
                f"<p>Group comparison skipped: {html.escape(reason)}</p>"
                "</div>"
                "</details>"
            )
            continue
        descriptive_rows = metric.get("descriptive_stats")
        distribution_rows = metric.get("distribution_rows")
        omnibus_rows = _groupstats_omnibus_rows(metric.get("omnibus"))
        pairwise_rows = metric.get("pairwise_rows")
        posthoc_rows = metric.get("posthoc_rows")
        descriptive = _render_collapsible_table_section(
            "Descriptive stats",
            descriptive_rows,
            columns=("group", "n", "mean", "std", "median", "iqr", "min", "max", "cp", "capability"),
        )
        distribution = _render_collapsible_table_section(
            "Distribution checks",
            distribution_rows,
            columns=(
                "group",
                "n",
                "skewness",
                "excess_kurtosis",
                "normality_test",
                "normality_p_value",
                "normality_status",
            ),
        )
        omnibus = _render_collapsible_table_section(
            "Overall group test",
            omnibus_rows,
            columns=("test_name", "p_value", "effect_size", "effect_type", "significant"),
        )
        pairwise = _render_collapsible_table_section(
            "Pairwise tests",
            pairwise_rows,
            columns=(
                "group_a",
                "group_b",
                "delta_mean",
                "p_value",
                "adjusted_p_value",
                "effect_size",
                "effect_type",
                "significant",
                "test_used",
            ),
        )
        posthoc = _render_collapsible_table_section(
            "Post-hoc tests",
            posthoc_rows,
            columns=(
                "group_a",
                "group_b",
                "method_name",
                "family",
                "adjusted_p_value",
                "effect_size",
                "effect_type",
                "significant",
            ),
        )
        insight_markup = _render_insight_cards(
            dashboard_key_takeaway_rows(
                primary_insight=metric.get("primary_insight"),
                structured_insights=metric.get("structured_insights"),
                legacy_insights=metric.get("insights"),
            )
        )
        cards.append(
            '<details class="stats-card">'
            f"<summary>{html.escape(title)}</summary>"
            '<div class="stats-card-body">'
            f"{insight_markup}"
            f"{descriptive}"
            f"{distribution}"
            f"{omnibus}"
            f"{pairwise}"
            f"{posthoc}"
            "</div>"
            "</details>"
        )
    if not cards:
        return ""
    label = _plural_summary_count(len(cards), "metric")
    return (
        '<details class="stats-section">'
        f"<summary>Group comparison ({html.escape(label)})</summary>"
        f'<div class="stats-section-grid">{"".join(cards)}</div>'
        "</details>"
    )


def _groupstats_omnibus_rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, dict) or not value:
        return []
    return [value]


def _render_insight_cards(rows: list[dict[str, str]]) -> str:
    if not rows:
        return ""
    cards = "".join(
        '<div class="insight-card">'
        f'<div class="insight-label">{html.escape(row["label"])}</div>'
        f'<div class="insight-value">{html.escape(row["value"])}</div>'
        "</div>"
        for row in rows
    )
    return f'<div class="insight-grid">{cards}</div>'


def _render_table(rows: Any, *, columns: tuple[str, ...]) -> str:
    if not isinstance(rows, list) or not rows:
        return "<p>No rows available.</p>"
    header = "".join(f"<th>{html.escape(_table_label(column))}</th>" for column in columns)
    body_rows = []
    for row in rows[:200]:
        if not isinstance(row, dict):
            continue
        cells = "".join(
            f"<td>{html.escape(_format_table_value(row.get(column)))}</td>"
            for column in columns
        )
        body_rows.append(f"<tr>{cells}</tr>")
    if not body_rows:
        return "<p>No rows available.</p>"
    return f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"


def _row_count(rows: Any) -> int:
    return len(rows) if isinstance(rows, list) else 0


def _render_collapsible_table_section(
    title: str,
    rows: Any,
    *,
    columns: tuple[str, ...],
) -> str:
    row_count = _row_count(rows)
    label = f"{title} ({_plural_summary_count(row_count, 'row')})"
    return (
        '<details class="stats-subsection">'
        f"<summary>{html.escape(label)}</summary>"
        f"{_render_table(rows, columns=columns)}"
        "</details>"
    )


def _table_label(column: str) -> str:
    return column.replace("_", " ").title()


def _format_table_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _render_chart_shell(chart: dict[str, Any]) -> str:
    chart_id = str(chart.get("id") or "")
    title = str(chart.get("title") or "Chart")
    if not chart_id:
        return ""
    stats_markup = _render_chart_stats_tables(chart.get("stats_tables"))
    notes_markup = _render_chart_notes(chart.get("notes"))
    image = chart.get("image") if isinstance(chart.get("image"), dict) else {}
    has_plotly = isinstance(chart.get("plotly_spec"), dict)
    action_markup = (
        f'<button type="button" class="plotly-expand-trigger" data-chart-id="{html.escape(chart_id)}" '
        'aria-haspopup="dialog" aria-controls="chart-lightbox" '
        f'aria-label="Open larger view: {html.escape(title)}">Open large view</button>'
        if has_plotly
        else ""
    )
    snapshot_markup = ""
    fallback_markup = ""
    if has_plotly:
        fallback_markup = (
            '<p class="plotly-chart-fallback runtime-note" role="status" hidden>'
            'The interactive chart could not be displayed.'
        )
        if image.get("base64"):
            fallback_markup += ' Use the image snapshot below.</p>'
        else:
            fallback_markup += (
                ' No image snapshot is included for this chart.</p>'
                '<noscript><p class="runtime-note chart-noscript-notice">'
                'JavaScript is required to display this chart. No image snapshot is included.</p></noscript>'
            )
    if image.get("base64"):
        alt = str(image.get("alt") or title)
        image_markup = (
            f'<img class="chart-image" alt="{html.escape(alt)}" '
            f'src="data:{html.escape(str(image.get("mime_type") or "image/png"))};base64,{image["base64"]}">'
        )
        if has_plotly:
            snapshot_markup = (
                '<details class="chart-snapshot">'
                '<summary>Image snapshot</summary>'
                f"{image_markup}"
                "</details>"
            )
            media_markup = (
                f'<div class="plotly-chart" id="{html.escape(chart_id)}" '
                f'data-dashboard-chart-key="{html.escape(chart_id)}"></div>'
            )
        else:
            media_markup = image_markup
    else:
        media_markup = (
            f'<div class="plotly-chart" id="{html.escape(chart_id)}" '
            f'data-dashboard-chart-key="{html.escape(chart_id)}"></div>'
            if has_plotly
            else ""
        )
    return (
        '<article class="chart-card">'
        '<div class="chart-header">'
        f'<div class="chart-title">{html.escape(title)}</div>'
        f"{action_markup}"
        "</div>"
        f"{media_markup}"
        f"{fallback_markup}"
        f"{snapshot_markup}"
        f"{notes_markup}"
        f"{stats_markup}"
        '</article>'
    )


def _render_chart_notes(notes: Any) -> str:
    if not isinstance(notes, list) or not notes:
        return ""
    cleaned_notes = [
        clean_dashboard_copy(note)
        for note in notes
        if str(note).strip()
    ]
    rows = "".join(
        f"<li>{html.escape(note)}</li>"
        for note in cleaned_notes
        if note
    )
    if not rows:
        return ""
    return f'<ul class="chart-notes">{rows}</ul>'


def _render_chart_stats_tables(stats_tables: Any) -> str:
    if not isinstance(stats_tables, list) or not stats_tables:
        return ""
    table_markup = []
    for table in stats_tables[:6]:
        if not isinstance(table, dict):
            continue
        title = str(table.get("title") or "Stats")
        rows = table.get("rows") if isinstance(table.get("rows"), list) else []
        body = []
        for row in rows[:12]:
            if not isinstance(row, dict):
                continue
            body.append(
                "<tr>"
                f"<td>{html.escape(str(row.get('label') or ''))}</td>"
                f"<td>{html.escape(str(row.get('value') or ''))}</td>"
                "</tr>"
            )
        if not body:
            continue
        table_markup.append(
            '<div class="chart-stats-table">'
            f'<div class="chart-stats-title">{html.escape(title)}</div>'
            "<table><thead><tr><th>Statistic</th><th>Value</th></tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>"
            "</div>"
        )
    if not table_markup:
        return ""
    label = f"Chart statistics ({_plural_summary_count(len(table_markup), 'table')})"
    return (
        '<details class="chart-stats">'
        f"<summary>{html.escape(label)}</summary>"
        f'<div class="chart-stats-grid">{"".join(table_markup)}</div>'
        "</details>"
    )


__all__ = [
    "DASHBOARD_SCHEMA",
    "build_production_dashboard_manifest",
    "write_production_dashboard",
]
