"""End-to-end analytics workflow for cached production and CSV/Excel sources."""

from __future__ import annotations

import stat
import sqlite3
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal
from uuid import UUID, uuid4

from metroliza.industrial.realtime.timestamps import canonical_utc_timestamp
from metroliza.industrial.contracts import (
    IndustrialAnalyticsRequest,
    validate_industrial_analytics_request,
)
from metroliza.industrial.dashboard_manifest import (
    ProductionDashboardManifest,
    ProductionDashboardWriteResult,
)
from metroliza.charts.chart_render_service import deterministic_grouped_downsample_frame
from metroliza.charts.hexafe_plotstats_adapter import histogram_stats_request
from metroliza.charts.dashboard_visual_options import dashboard_visual_settings_to_plotly_settings
from metroliza.industrial.industrial_analytics_dashboard import (
    DashboardCancelled,
    DASHBOARD_RAW_POINT_LIMIT,
    build_production_dashboard_manifest,
    resolve_production_dashboard_assets_dir,
    write_production_dashboard,
)
from metroliza.industrial.industrial_analytics_service import (
    ProductionAnalyticsDiagnostic,
    ProductionGroupstatsCancelled,
    ProductionGroupstatsResult,
    aggregate_production_frame,
    analyze_production_groupstats,
    apply_reference_cohorts,
    discover_production_metric_candidates,
    load_production_analytics_frame,
)
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionFilterState,
    ProductionMetricSelection,
    ReferenceCohortState,
)
from metroliza.shared.progress_status import build_three_line_status, format_progress_duration
from metroliza.shared.output_verification import (
    require_nonempty_output_file,
    verify_published_output,
)
from metroliza.shared.safe_bugreport import record_temporary_resource
from metroliza.shared.safe_bugreport_context import (
    OutputVerificationKind,
    TemporaryResourceKind,
    TemporaryResourcePhase,
    TemporaryResourceSize,
)
from metroliza.shared.dashboard_interactivity import (
    normalize_dashboard_interactivity_mapping,
    summarize_dashboard_population_layer_options,
    summarize_dashboard_sampling_options,
    summarize_dashboard_size_limit_options,
)
from metroliza.shared.path_checks import path_exists
from metroliza.tabular.tabular_typed_filter import TabularTypedFilterScope
from metroliza.tabular.tabular_analytics_service import (
    TABULAR_GROUP_COLUMN,
    TABULAR_INPUT_SUFFIXES,
    TabularAnalyticsLoadResult,
    TabularAnalyticsWorkbookResult,
    TabularColumnFilter,
    TabularLoadCancelled,
    apply_tabular_grouping,
    cleanup_tabular_load_result,
    export_tabular_analytics_workbook,
    load_tabular_analytics_file,
    materialize_tabular_dataframe,
    summarize_tabular_grouping,
)

if TYPE_CHECKING:
    from metroliza.industrial.industrial_analytics_workbook import (
        IndustrialAnalyticsWorkbookResult,
    )

AnalyticsSourceKind = Literal["production_cache", "tabular_file"]
CancelCheck = Callable[[], bool]
ProgressCallback = Callable[[str], None]
TABULAR_FAST_DASHBOARD_ROW_LIMIT = DASHBOARD_RAW_POINT_LIMIT
TABULAR_MAX_GROUP_PAIRS = 10_000


class AnalyticsCancelled(RuntimeError):
    """Raised when an analytics run is canceled before output finalization."""


@dataclass(frozen=True)
class IndustrialAnalyticsRunResult:
    """End-to-end analytics run result."""

    source_kind: AnalyticsSourceKind
    html_dashboard_path: str
    html_dashboard_assets_path: str
    html_dashboard_chart_count: int
    html_dashboard_interactive_chart_count: int = 0
    html_dashboard_plotly_spec_count: int = 0
    html_dashboard_embedded_plotly_spec_count: int = 0
    html_dashboard_plotly_serialized_json_bytes: int = 0
    html_dashboard_embedded_plotly_serialized_json_bytes: int = 0
    html_dashboard_html_bytes: int = 0
    html_dashboard_plotly_budget_status: str = "within_budget"
    html_dashboard_plotly_budget_reason: str = ""
    workbook_path: str = ""
    workbook_sheet_names: tuple[str, ...] = ()
    parameter_sheet_count: int = 0
    row_count: int = 0
    aggregate_row_count: int = 0
    metric_count: int = 0
    groupstats_metric_count: int = 0
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...] = field(default_factory=tuple)


@histogram_stats_request()
def run_production_cache_analytics(
    *,
    db_file: str,
    output_dashboard_file: str,
    metric_selection: tuple[ProductionMetricSelection, ...] = (),
    filter_state: ProductionFilterState | None = None,
    aggregation_state: ProductionAggregationState | None = None,
    cohort_state: ReferenceCohortState | None = None,
    chart_selection: ProductionChartSelection | None = None,
    output_workbook_file: str | None = None,
    separate_parameter_sheets: bool = True,
    cancel_check: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    dashboard_visual_settings: dict | None = None,
    output_assets_dir: str | Path | None = None,
) -> IndustrialAnalyticsRunResult:
    """Run production analytics from the local Oznak cache."""

    request = validate_industrial_analytics_request(
        IndustrialAnalyticsRequest(
            source_kind="production_cache",
            db_file=db_file,
            output_dashboard_file=output_dashboard_file,
            output_workbook_file=output_workbook_file or "",
            metric_selection=tuple(metric_selection or ()),
            filter_state=filter_state,
            aggregation_state=aggregation_state,
            cohort_state=cohort_state,
            chart_selection=chart_selection,
            separate_parameter_sheets=separate_parameter_sheets,
            dashboard_visual_settings=dashboard_visual_settings,
        ),
        require_runnable=True,
    )

    start_time = time.perf_counter()
    total_steps = 6 if output_workbook_file else 5
    _emit_progress(
        progress_callback,
        "Loading production data...",
        "Reading cached rows and selected metrics",
        step=1,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    metrics = request.metric_selection or tuple(
        candidate.to_selection()
        for candidate in discover_production_metric_candidates(request.db_file)[:5]
    )
    aggregation = request.aggregation_state
    charts = request.chart_selection
    cohort = request.cohort_state

    loaded = load_production_analytics_frame(
        request.db_file,
        filter_state=request.filter_state,
        metric_selection=metrics,
    )
    _emit_progress(
        progress_callback,
        "Applying references...",
        "Marking selected comparison cohorts",
        step=2,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    cohorted = apply_reference_cohorts(loaded.dataframe, cohort)
    _emit_progress(
        progress_callback,
        "Aggregating metrics...",
        "Computing selected grouping and time buckets",
        step=3,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    aggregated = aggregate_production_frame(cohorted.dataframe, aggregation, metrics)
    _emit_progress(
        progress_callback,
        "Running statistical analysis...",
        "Analyzing selected metrics" if charts.groupstats else "Group comparison disabled for this run",
        step=4,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    groupstats = _analyze_groupstats_if_enabled(
        cohorted.dataframe,
        metrics,
        aggregation_state=aggregation,
        cohort_state=cohort,
        chart_selection=charts,
        cancel_check=cancel_check,
        progress_callback=progress_callback,
        start_time=start_time,
        step=4,
        total_steps=total_steps,
    )
    _raise_if_cancelled(cancel_check)
    diagnostics = (
        loaded.diagnostics
        + cohorted.diagnostics
        + aggregated.diagnostics
        + groupstats.diagnostics
    )
    _emit_progress(
        progress_callback,
        "Writing dashboard...",
        "Rendering HTML dashboard and chart payloads",
        step=5,
        total_steps=total_steps,
        start_time=start_time,
    )
    dashboard = _write_dashboard(
        frame=cohorted.dataframe,
        metrics=metrics,
        aggregation=aggregation,
        aggregated=aggregated,
        groupstats=groupstats,
        charts=charts,
        cohort=cohort,
        diagnostics=diagnostics,
        output_dashboard_file=request.output_dashboard_file,
        output_assets_dir=output_assets_dir,
        dashboard_title="Production Analytics",
        dashboard_subtitle=_cache_data_through(cohorted.dataframe),
        cancel_check=cancel_check,
        plotly_visual_settings=dashboard_visual_settings_to_plotly_settings(
            request.dashboard_visual_settings
        ),
        dashboard_visual_settings=request.dashboard_visual_settings,
    )
    workbook = None
    if request.output_workbook_file:
        _emit_progress(
            progress_callback,
            "Writing workbook...",
            "Creating Excel sheets and selected plots",
            step=6,
            total_steps=total_steps,
            start_time=start_time,
        )
        _raise_if_cancelled(cancel_check)
        workbook = _export_production_workbook_with_temp(
            output_workbook_file=request.output_workbook_file,
            dataframe=cohorted.dataframe,
            metric_selection=metrics,
            aggregation_result=aggregated,
            groupstats_result=groupstats,
            diagnostics=diagnostics,
            separate_parameter_sheets=request.separate_parameter_sheets,
            chart_selection=charts,
            group_fields=aggregation.group_fields,
            cancel_check=cancel_check,
        )
    _emit_complete(
        progress_callback,
        start_time=start_time,
        includes_workbook=bool(request.output_workbook_file),
    )
    return _run_result(
        source_kind="production_cache",
        dashboard=dashboard,
        workbook=workbook,
        row_count=len(cohorted.dataframe.index),
        aggregate_row_count=aggregated.output_row_count,
        metric_count=len(metrics),
        groupstats_metric_count=groupstats.analyzed_metric_count,
        diagnostics=diagnostics,
    )


def _tabular_read_progress(callback, total_steps, start_time):
    def report(event):
        count = event.get("rows_loaded", 0)
        detail = {
            "chunk_loaded": f"Imported {count:,} rows",
            "indexing": "Indexing imported rows",
            "counting": "Checking the size of the selected rows",
            "selected": f"Read {count:,} selected rows",
        }.get(event["stage"])
        if detail:
            _emit_progress(
                callback, "Loading CSV/Excel data...", detail,
                step=1, total_steps=total_steps, start_time=start_time,
            )

    return report


def _load_analytics_source(request, progress, cancel_check):
    try:
        return load_tabular_analytics_file(
            request.input_file,
            sheet_name=request.sheet_name,
            timestamp_column=request.timestamp_column,
            reference_column=request.reference_column,
            progress_callback=progress,
            cancel_check=cancel_check,
        )
    except TabularLoadCancelled as exc:
        raise AnalyticsCancelled("Analytics run was canceled.") from exc


@histogram_stats_request()
def run_tabular_file_analytics(
    *,
    input_file: str,
    output_dashboard_file: str,
    tabular_load_result: TabularAnalyticsLoadResult | None = None,
    metric_selection: tuple[ProductionMetricSelection, ...] = (),
    sheet_name: str | int | None = None,
    timestamp_column: str | None = None,
    reference_column: str | None = None,
    tabular_filter_columns: tuple[str, ...] | list[str] | None = None,
    tabular_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
    tabular_column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None = None,
    tabular_filter_expression: str | None = None,
    tabular_typed_filter: TabularTypedFilterScope | None = None,
    dashboard_detail_mode: str = "full",
    grouping_df=None,
    grouping_default_group_label: str | None = None,
    aggregation_state: ProductionAggregationState | None = None,
    cohort_state: ReferenceCohortState | None = None,
    chart_selection: ProductionChartSelection | None = None,
    output_workbook_file: str | None = None,
    separate_parameter_sheets: bool = True,
    cancel_check: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    dashboard_visual_settings: dict | None = None,
    dashboard_interactivity_options: object | None = None,
    _progress_started_at: float | None = None,
    _loading_progress_emitted: bool = False,
    _grouping_snapshot=None,
    output_assets_dir: str | Path | None = None,
) -> IndustrialAnalyticsRunResult:
    """Run analytics from a CSV or Excel file."""

    request = validate_industrial_analytics_request(
        IndustrialAnalyticsRequest(
            source_kind="tabular_file",
            input_file=input_file,
            output_dashboard_file=output_dashboard_file,
            output_workbook_file=output_workbook_file or "",
            metric_selection=tuple(metric_selection or ()),
            aggregation_state=aggregation_state,
            cohort_state=cohort_state,
            chart_selection=chart_selection,
            separate_parameter_sheets=separate_parameter_sheets,
            sheet_name=sheet_name,
            timestamp_column=timestamp_column,
            reference_column=reference_column,
            tabular_load_result=tabular_load_result,
            tabular_filter_columns=tabular_filter_columns or (),
            tabular_filter_keys=tabular_filter_keys or (),
            tabular_column_filters=tabular_column_filters or (),
            tabular_filter_expression=tabular_filter_expression or "",
            _tabular_typed_filter=tabular_typed_filter,
            dashboard_detail_mode=dashboard_detail_mode,
            dashboard_interactivity_options=dashboard_interactivity_options,
            grouping_df=grouping_df,
            _grouping_snapshot=_grouping_snapshot,
            grouping_default_group_label=grouping_default_group_label,
            dashboard_visual_settings=dashboard_visual_settings,
        ),
        require_runnable=True,
    )

    start_time = (
        float(_progress_started_at)
        if _progress_started_at is not None
        else time.perf_counter()
    )
    total_steps = 6 if output_workbook_file else 5
    read_progress = _tabular_read_progress(progress_callback, total_steps, start_time)
    if not _loading_progress_emitted:
        _emit_progress(
            progress_callback,
            "Loading CSV/Excel data...",
            "Checking loaded rows and metric columns"
            if tabular_load_result is not None
            else "Reading rows and detecting metric columns",
            step=1,
            total_steps=total_steps,
            start_time=start_time,
        )
    _raise_if_cancelled(cancel_check)
    if request.tabular_load_result is not None:
        _validate_tabular_load_snapshot(
            request.tabular_load_result,
            input_file=request.input_file,
            sheet_name=request.sheet_name,
            timestamp_column=request.timestamp_column,
            reference_column=request.reference_column,
        )
        loaded = request.tabular_load_result
    else:
        loaded = _load_analytics_source(request, read_progress, cancel_check)
        try:
            return run_tabular_file_analytics(
                input_file=request.input_file,
                output_dashboard_file=request.output_dashboard_file,
                tabular_load_result=loaded,
                metric_selection=request.metric_selection,
                sheet_name=request.sheet_name,
                timestamp_column=request.timestamp_column,
                reference_column=request.reference_column,
                tabular_filter_columns=request.tabular_filter_columns,
                tabular_filter_keys=request.tabular_filter_keys,
                tabular_column_filters=request.tabular_column_filters,
                tabular_filter_expression=request.tabular_filter_expression,
                dashboard_detail_mode=request.dashboard_detail_mode,
                grouping_df=request.grouping_df,
                _grouping_snapshot=request._grouping_snapshot,
                grouping_default_group_label=request.grouping_default_group_label,
                aggregation_state=request.aggregation_state,
                cohort_state=request.cohort_state,
                chart_selection=request.chart_selection,
                output_workbook_file=request.output_workbook_file or None,
                separate_parameter_sheets=request.separate_parameter_sheets,
                cancel_check=cancel_check,
                progress_callback=progress_callback,
                dashboard_visual_settings=request.dashboard_visual_settings,
                # Preserve whether the caller explicitly supplied interactivity
                # settings. Contract validation materializes an ``auto`` default,
                # which would otherwise override the legacy full/fast detail-mode
                # defaults on this internal second pass.
                dashboard_interactivity_options=dashboard_interactivity_options,
                _progress_started_at=start_time,
                _loading_progress_emitted=True,
                output_assets_dir=output_assets_dir,
            )
        finally:
            cleanup_tabular_load_result(loaded)
    metrics = request.metric_selection or tuple(
        candidate.to_selection() for candidate in loaded.metric_candidates[:5]
    )
    required_columns = (
        None
        if request.output_workbook_file
        else _tabular_required_columns_for_analytics(
            metrics=metrics,
            aggregation_state=request.aggregation_state,
            filter_columns=request.tabular_filter_columns,
            column_filters=request.tabular_column_filters,
            grouping_df=request.grouping_df,
        )
    )
    if required_columns and loaded.csv_config.get("source") == "industrial_cache":
        required_columns = (*required_columns, "process_timestamp")
    try:
        filtered = materialize_tabular_dataframe(
            loaded,
            filter_columns=request.tabular_filter_columns,
            selected_filter_keys=request.tabular_filter_keys,
            column_filters=request.tabular_column_filters,
            row_filter_expression=request.tabular_filter_expression,
            required_columns=required_columns,
            typed_scope=request.tabular_typed_filter,
            cancel_check=cancel_check,
            progress_callback=read_progress,
        )
    except TabularLoadCancelled as exc:
        raise AnalyticsCancelled("Analytics run was canceled.") from exc
    except sqlite3.OperationalError:
        _raise_if_cancelled(cancel_check)
        raise
    _raise_if_cancelled(cancel_check)
    projection_diagnostic = _tabular_projection_diagnostic(
        loaded=loaded,
        required_columns=required_columns,
    )
    grouped = apply_tabular_grouping(
        filtered.dataframe, request.grouping_df, default_group=request.grouping_default_group_label,
    )
    _emit_progress(
        progress_callback,
        "Applying groups and references...",
        "Assigning manual groups and comparison cohorts",
        step=2,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    aggregation = _aggregation_with_tabular_grouping(
        request.aggregation_state,
        grouping_applied=grouped.applied,
    )
    charts = request.chart_selection
    cohort = request.cohort_state
    if charts.groupstats and not _tabular_groupstats_can_form_groups(
        grouped_group_count=grouped.group_count,
        aggregation=aggregation,
        cohort=cohort,
    ):
        charts = replace(charts, groupstats=False)
    cohorted = apply_reference_cohorts(grouped.dataframe, cohort)
    if grouped.applied and len(cohorted.dataframe.index) != len(grouped.dataframe.index):
        grouped = summarize_tabular_grouping(
            cohorted.dataframe,
            default_group=request.grouping_default_group_label,
            group_colors=grouped.group_colors,
        )
    _emit_progress(
        progress_callback,
        "Aggregating metrics...",
        "Computing selected grouping and time buckets",
        step=3,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    aggregated = aggregate_production_frame(cohorted.dataframe, aggregation, metrics)
    _emit_progress(
        progress_callback,
        "Running statistical analysis...",
        "Analyzing selected metrics" if charts.groupstats else "Group comparison disabled for this run",
        step=4,
        total_steps=total_steps,
        start_time=start_time,
    )
    _raise_if_cancelled(cancel_check)
    groupstats = _analyze_groupstats_if_enabled(
        cohorted.dataframe,
        metrics,
        aggregation_state=aggregation,
        cohort_state=cohort,
        chart_selection=charts,
        cancel_check=cancel_check,
        progress_callback=progress_callback,
        start_time=start_time,
        max_group_pairs=TABULAR_MAX_GROUP_PAIRS,
        step=4,
        total_steps=total_steps,
    )
    _raise_if_cancelled(cancel_check)
    diagnostics = (
        loaded.diagnostics
        + projection_diagnostic
        + filtered.diagnostics
        + grouped.diagnostics
        + cohorted.diagnostics
        + aggregated.diagnostics
        + groupstats.diagnostics
    )
    dashboard_interactivity = _normalize_dashboard_interactivity_options(
        dashboard_interactivity_options,
        detail_mode=request.dashboard_detail_mode,
    )
    dashboard_frame, dashboard_diagnostics = _tabular_dashboard_frame_for_interactivity(
        cohorted.dataframe,
        options=dashboard_interactivity,
    )
    diagnostics = diagnostics + dashboard_diagnostics
    _emit_progress(
        progress_callback,
        "Writing dashboard...",
        (
            "Rendering dashboard with all selected rows"
            if dashboard_interactivity["mode"] == "full"
            else "Rendering dashboard with image snapshots"
            if dashboard_interactivity["mode"] == "static"
            else "Rendering dashboard with bounded interactive chart data"
        ),
        step=5,
        total_steps=total_steps,
        start_time=start_time,
    )
    dashboard = _write_dashboard(
        frame=dashboard_frame,
        source_row_count=len(cohorted.dataframe.index),
        static_population_source_frame=cohorted.dataframe,
        metrics=metrics,
        aggregation=aggregation,
        aggregated=aggregated,
        groupstats=groupstats,
        charts=charts,
        cohort=cohort,
        diagnostics=diagnostics,
        output_dashboard_file=request.output_dashboard_file,
        output_assets_dir=output_assets_dir,
        dashboard_title="Metroliza CSV Summary Dashboard",
        dashboard_subtitle=(_cache_data_through(cohorted.dataframe)
                            if loaded.csv_config.get("source") == "industrial_cache" else ""),
        manual_group_colors=dict(grouped.group_colors),
        dashboard_context=_tabular_dashboard_context(
            loaded=loaded,
            request=request,
            filtered_applied=filtered.applied,
            grouped_applied=grouped.applied,
            interactivity_options=dashboard_interactivity,
            source_row_count=len(cohorted.dataframe.index),
            dashboard_row_count=len(dashboard_frame.index),
        ),
        cancel_check=cancel_check,
        plotly_visual_settings=dashboard_visual_settings_to_plotly_settings(
            request.dashboard_visual_settings
        ),
        dashboard_visual_settings=request.dashboard_visual_settings,
        dashboard_interactivity_options=dashboard_interactivity,
    )
    workbook = None
    if request.output_workbook_file:
        _emit_progress(
            progress_callback,
            "Writing workbook...",
            "Creating Excel sheets and selected plots",
            step=6,
            total_steps=total_steps,
            start_time=start_time,
        )
        _raise_if_cancelled(cancel_check)
        selected_fields = {metric.field_name for metric in metrics}
        selected_candidates = tuple(
            candidate for candidate in loaded.metric_candidates if candidate.field_name in selected_fields
        )
        workbook = _export_tabular_workbook_with_temp(
            output_workbook_file=request.output_workbook_file,
            dataframe=cohorted.dataframe,
            metric_candidates=selected_candidates,
            aggregation_result=aggregated,
            groupstats_result=groupstats,
            diagnostics=diagnostics,
            separate_parameter_sheets=request.separate_parameter_sheets,
            chart_selection=charts,
            group_fields=aggregation.group_fields,
            cancel_check=cancel_check,
        )
    _emit_complete(
        progress_callback,
        start_time=start_time,
        includes_workbook=bool(request.output_workbook_file),
    )
    return _run_result(
        source_kind="tabular_file",
        dashboard=dashboard,
        workbook=workbook,
        row_count=len(cohorted.dataframe.index),
        aggregate_row_count=aggregated.output_row_count,
        metric_count=len(metrics),
        groupstats_metric_count=groupstats.analyzed_metric_count,
        diagnostics=diagnostics,
    )


def _normalize_dashboard_interactivity_options(
    options: object | None,
    *,
    detail_mode: str,
) -> dict[str, int | str]:
    default_mode = "full" if str(detail_mode or "").strip().casefold() == "full" else "auto"
    return normalize_dashboard_interactivity_mapping(
        options,
        default_mode=default_mode,
        default_sample_size=int(TABULAR_FAST_DASHBOARD_ROW_LIMIT),
        strict=False,
        min_sample_size=1,
        max_sample_size=None,
    )


def _dashboard_interactivity_label(
    options: dict[str, int | str],
    *,
    source_row_count: int | None = None,
    dashboard_row_count: int | None = None,
) -> str:
    sampling = summarize_dashboard_sampling_options(
        options,
        default_sample_size=int(TABULAR_FAST_DASHBOARD_ROW_LIMIT),
        source_row_count=source_row_count,
        dashboard_row_count=dashboard_row_count,
    )
    size_limit = summarize_dashboard_size_limit_options(options)
    return f"{sampling}; {size_limit}"


def _dashboard_population_layer_label(options: dict[str, int | str]) -> str:
    return summarize_dashboard_population_layer_options(options)


def _cache_data_through(frame):
    """Describe the selected source rows before dashboard sampling."""
    timestamps = frame.get("process_timestamp", frame.get("process_datetime"))
    latest = ""
    if timestamps is not None:
        values = timestamps.dropna().astype(str)
        # The cache also stores driver datetime.isoformat() strings. Naive
        # timestamps are UTC here. Normalize the separator and suffix before
        # comparing, so a whole second sorts before its fractional part.
        utc = values.str.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)?"
        )
        if utc.any():
            candidates = values[utc].str.replace(" ", "T", regex=False).str.rstrip("Z")
            try:
                latest = canonical_utc_timestamp(candidates.max())
                values = values[~utc]
            except (ValueError, OverflowError):
                pass
        for value in values.unique():
            try:
                latest = max(latest, canonical_utc_timestamp(value))
            except (ValueError, OverflowError):
                continue
    return f"Data through (UTC): {latest or 'unknown'} · Selected cached rows"


def _tabular_dashboard_context(
    *,
    loaded: TabularAnalyticsLoadResult,
    request: IndustrialAnalyticsRequest,
    filtered_applied: bool,
    grouped_applied: bool,
    interactivity_options: dict[str, int | str],
    source_row_count: int | None = None,
    dashboard_row_count: int | None = None,
) -> dict[str, object]:
    source_files = tuple(loaded.source_files or ())
    if not source_files and request.input_file:
        source_files = (request.input_file,)
    source_label = (
        f"{len(source_files)} CSV/Excel files"
        if len(source_files) > 1
        else Path(source_files[0]).name
        if source_files
        else "CSV/Excel source"
    )
    sheet_label = str(loaded.sheet_name or request.sheet_name or "").strip()
    return {
        "source_label": source_label,
        "sheet_label": sheet_label,
        "filter_label": "Applied" if filtered_applied else "None",
        "group_label": "Manual groups" if grouped_applied else " · ".join(request.aggregation_state.group_fields) or "None",
        "chart_detail": _dashboard_interactivity_label(
            interactivity_options,
            source_row_count=source_row_count,
            dashboard_row_count=dashboard_row_count,
        ),
        "population_layer_detail": _dashboard_population_layer_label(interactivity_options),
    }


def _tabular_dashboard_frame_for_interactivity(
    dataframe,
    *,
    options: dict[str, int | str],
) -> tuple[object, tuple[ProductionAnalyticsDiagnostic, ...]]:
    mode = str(options.get("mode") or "auto")
    if mode not in {"auto", "sampled", "static"}:
        return dataframe, ()
    row_count = int(len(getattr(dataframe, "index", ())))
    limit = max(1, int(options.get("sample_size") or TABULAR_FAST_DASHBOARD_ROW_LIMIT))
    if row_count <= limit:
        return dataframe, ()
    if TABULAR_GROUP_COLUMN in dataframe.columns:
        sampled = deterministic_grouped_downsample_frame(
            dataframe,
            limit,
            grouping_key=TABULAR_GROUP_COLUMN,
            value_column=None,
        )
    else:
        sampled = dataframe.sample(n=limit, random_state=20260518).sort_index(kind="stable")
    sampled = sampled.reset_index(drop=True)
    diagnostic = ProductionAnalyticsDiagnostic(
        severity="info",
        code="tabular_dashboard_fast_sample",
        message=(
            f"Interactive dashboard charts use a reproducible random sample of "
            f"{len(sampled.index):,} rows from {row_count:,}; aggregate tables, "
            "group comparison, and workbook output use all selected rows."
        ),
        context={
            "dashboard_interactivity_mode": mode,
            "sample_size": limit,
            "input_row_count": row_count,
            "dashboard_row_count": int(len(sampled.index)),
        },
    )
    return sampled, (diagnostic,)


def _tabular_groupstats_can_form_groups(
    *,
    grouped_group_count: int,
    aggregation: ProductionAggregationState,
    cohort: ReferenceCohortState,
) -> bool:
    """Return whether tabular groupstats has a configured grouping source."""

    if int(grouped_group_count or 0) >= 2:
        return True
    if aggregation.time_bucket != "none" or bool(aggregation.group_fields):
        return True
    return bool(cohort.is_applied and cohort.mode in {"compare_rest", "group_selected"})


def _emit_progress(
    progress_callback: ProgressCallback | None,
    stage_line: str,
    detail_line: str,
    *,
    step: int,
    total_steps: int,
    start_time: float,
) -> None:
    if progress_callback is None:
        return
    safe_step = max(1, min(step, total_steps))
    progress_callback(
        build_three_line_status(
            stage_line,
            f"{detail_line} ({safe_step}/{total_steps})",
            _progress_timing_line(
                completed_steps=safe_step - 1,
                total_steps=total_steps,
                start_time=start_time,
            ),
        )
    )


def _emit_complete(
    progress_callback: ProgressCallback | None,
    *,
    start_time: float,
    includes_workbook: bool,
) -> None:
    if progress_callback is None:
        return
    detail_line = "Dashboard and workbook generated" if includes_workbook else "Dashboard generated"
    progress_callback(
        build_three_line_status(
            "Analytics complete",
            detail_line,
            f"{format_progress_duration(time.perf_counter() - start_time)} elapsed, ETA 0:00",
        )
    )


def _progress_timing_line(
    *,
    completed_steps: int,
    total_steps: int,
    start_time: float,
) -> str:
    elapsed_seconds = max(0.0, time.perf_counter() - start_time)
    elapsed_display = format_progress_duration(elapsed_seconds)
    if completed_steps <= 0:
        return f"{elapsed_display} elapsed, ETA --"
    remaining_steps = max(total_steps - completed_steps, 0)
    if remaining_steps <= 0:
        return f"{elapsed_display} elapsed, ETA 0:00"
    seconds_per_step = elapsed_seconds / completed_steps
    return f"{elapsed_display} elapsed, ETA {format_progress_duration(seconds_per_step * remaining_steps)}"


def _aggregation_with_tabular_grouping(
    aggregation: ProductionAggregationState,
    *,
    grouping_applied: bool,
) -> ProductionAggregationState:
    if not grouping_applied:
        return aggregation
    if TABULAR_GROUP_COLUMN in aggregation.group_fields:
        return aggregation
    return replace(aggregation, group_fields=(TABULAR_GROUP_COLUMN, *aggregation.group_fields))


def _tabular_required_columns_for_analytics(
    *,
    metrics: tuple[ProductionMetricSelection, ...],
    aggregation_state: ProductionAggregationState,
    filter_columns: tuple[str, ...] | list[str] | None,
    column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None,
    grouping_df,
) -> tuple[str, ...]:
    required: list[str] = [
        "source_row_number",
        "source_file",
        "source_sheet",
        "process_datetime",
        "reference",
    ]
    required.extend(metric.field_name for metric in metrics)
    required.extend(aggregation_state.group_fields)
    required.extend(str(column) for column in (filter_columns or ()))
    for column_filter in column_filters or ():
        if isinstance(column_filter, TabularColumnFilter):
            required.append(column_filter.column)
    if grouping_df is not None:
        required.append("source_row_number")
    return tuple(dict.fromkeys(column for column in required if str(column or "").strip()))


def _tabular_projection_diagnostic(
    *,
    loaded: TabularAnalyticsLoadResult,
    required_columns: tuple[str, ...] | None,
) -> tuple[ProductionAnalyticsDiagnostic, ...]:
    if required_columns is None or loaded.sqlite_store is None:
        return ()
    available_count = int(len(loaded.sqlite_store.columns))
    projected_count = int(len(required_columns))
    if projected_count >= available_count:
        return ()
    return (
        ProductionAnalyticsDiagnostic(
            severity="info",
            code="tabular_sqlite_column_pruning",
            message=(
                "CSV Summary prepared only the columns needed for this run to keep large files "
                "responsive."
            ),
            context={
                "available_column_count": available_count,
                "projected_column_count": projected_count,
                "projected_columns": list(required_columns),
            },
        ),
    )


def _validate_tabular_load_snapshot(
    loaded: TabularAnalyticsLoadResult,
    *,
    input_file: str,
    sheet_name: str | int | None,
    timestamp_column: str | None,
    reference_column: str | None,
) -> None:
    expected_timestamp_column = _resolve_snapshot_column_name(
        loaded,
        timestamp_column,
    )
    expected_reference_column = _resolve_snapshot_column_name(
        loaded,
        reference_column,
    )
    if loaded.source_snapshots:
        _validate_tabular_source_snapshots(loaded.source_snapshots)
        if len(loaded.source_snapshots) == 1:
            source_path = Path(input_file)
            loaded_path = Path(loaded.source_snapshots[0].path)
            if loaded_path.resolve() != source_path.resolve():
                raise ValueError("Reload CSV/Excel data before export: selected source file changed.")
        if sheet_name is not None and loaded.sheet_name is not None and str(sheet_name) != loaded.sheet_name:
            raise ValueError("Reload CSV/Excel data before export: selected Excel sheet changed.")
        if timestamp_column is not None and loaded.timestamp_column != expected_timestamp_column:
            raise ValueError("Reload CSV/Excel data before export: selected time column changed.")
        if reference_column is not None and loaded.reference_column != expected_reference_column:
            raise ValueError("Reload CSV/Excel data before export: selected part/id column changed.")
        return

    source_path = Path(input_file)
    loaded_path = Path(loaded.source_file) if loaded.source_file else source_path
    try:
        source_path.stat()
    except OSError as exc:
        raise ValueError(f"Reload CSV/Excel data before export: source file is unavailable ({exc}).") from exc
    if loaded_path.resolve() != source_path.resolve():
        raise ValueError("Reload CSV/Excel data before export: selected source file changed.")
    if (loaded.source_size is not None or loaded.source_mtime_ns is not None
            or any(Path(path).suffix.lower() in TABULAR_INPUT_SUFFIXES
                   for path in (loaded.source_file, *loaded.source_files))):
        raise ValueError("Reload CSV/Excel data before export: the snapshot has no source identity.")
    if sheet_name is not None and loaded.sheet_name is not None and str(sheet_name) != loaded.sheet_name:
        raise ValueError("Reload CSV/Excel data before export: selected Excel sheet changed.")
    if timestamp_column is not None and loaded.timestamp_column != expected_timestamp_column:
        raise ValueError("Reload CSV/Excel data before export: selected time column changed.")
    if reference_column is not None and loaded.reference_column != expected_reference_column:
        raise ValueError("Reload CSV/Excel data before export: selected part/id column changed.")


def _resolve_snapshot_column_name(
    loaded: TabularAnalyticsLoadResult,
    requested: str | None,
) -> str | None:
    """Map a user-facing source column to the snapshot's canonical field name."""

    if requested is None:
        return None
    requested_text = str(requested).strip()
    if not requested_text:
        return requested_text
    direct = loaded.column_mapping.get(requested_text)
    if direct is not None:
        return str(direct)
    requested_key = requested_text.casefold()
    for source_name, canonical_name in loaded.column_mapping.items():
        if str(source_name).casefold() == requested_key:
            return str(canonical_name)
    return requested_text


def _validate_tabular_source_snapshots(snapshots) -> None:
    for snapshot in snapshots:
        try:
            snapshot.require_current()
        except (OSError, ValueError) as exc:
            raise ValueError(f"Reload CSV/Excel data before export: {exc}") from exc


def _analyze_groupstats_if_enabled(
    dataframe,
    metrics: tuple[ProductionMetricSelection, ...],
    *,
    aggregation_state: ProductionAggregationState,
    cohort_state: ReferenceCohortState,
    chart_selection: ProductionChartSelection,
    cancel_check: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    start_time: float | None = None,
    max_group_pairs: int | None = None,
    step: int = 4,
    total_steps: int = 5,
) -> ProductionGroupstatsResult:
    if not chart_selection.groupstats:
        return ProductionGroupstatsResult()

    def emit_metric_progress(message: str) -> None:
        _emit_progress(
            progress_callback,
            "Running statistical analysis...",
            str(message or "Analyzing selected metrics"),
            step=step,
            total_steps=total_steps,
            start_time=start_time if start_time is not None else time.perf_counter(),
        )

    try:
        return analyze_production_groupstats(
            dataframe,
            metrics,
            aggregation_state=aggregation_state,
            cohort_state=cohort_state,
            progress_callback=emit_metric_progress,
            max_group_pairs=max_group_pairs,
            cancel_check=cancel_check,
        )
    except ProductionGroupstatsCancelled as exc:
        raise AnalyticsCancelled("Analytics run was canceled.") from exc


def _write_dashboard(
    *,
    frame,
    source_row_count: int | None = None,
    static_population_source_frame=None,
    metrics: tuple[ProductionMetricSelection, ...],
    aggregation: ProductionAggregationState,
    aggregated,
    groupstats: ProductionGroupstatsResult,
    charts: ProductionChartSelection,
    cohort: ReferenceCohortState,
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...],
    output_dashboard_file: str,
    dashboard_title: str,
    dashboard_subtitle: str,
    cancel_check: CancelCheck | None,
    plotly_visual_settings: dict[str, object] | None = None,
    dashboard_visual_settings: dict[str, object] | None = None,
    dashboard_interactivity_options: dict[str, object] | None = None,
    dashboard_context: dict[str, object] | None = None,
    output_assets_dir: str | Path | None = None,
    manual_group_colors: dict[str, str] | None = None,
) -> ProductionDashboardWriteResult:
    interactivity_mode = str((dashboard_interactivity_options or {}).get("mode") or "auto")
    cancel_kwargs = {"cancel_check": cancel_check} if cancel_check is not None else {}
    try:
        manifest: ProductionDashboardManifest = build_production_dashboard_manifest(
            frame=frame,
            metric_selection=metrics,
            aggregation_state=aggregation,
            aggregation_result=aggregated,
            groupstats_result=groupstats,
            chart_selection=charts,
            cohort_state=cohort,
            diagnostics=diagnostics,
            dashboard_title=dashboard_title,
            dashboard_subtitle=dashboard_subtitle,
            dashboard_context=dashboard_context,
            plotly_visual_settings=plotly_visual_settings,
            include_plotly_specs=interactivity_mode.strip().casefold() != "static",
            dashboard_interactivity_options=dashboard_interactivity_options,
            source_row_count=source_row_count,
            dashboard_row_count=len(getattr(frame, "index", ())),
            static_population_source_frame=static_population_source_frame,
            manual_group_colors=manual_group_colors,
            **cancel_kwargs,
        )
    except DashboardCancelled as exc:
        raise AnalyticsCancelled(str(exc)) from exc
    _raise_if_cancelled(cancel_check)
    target_path = _html_output_path(output_dashboard_file)
    staging = _StagedAnalyticsOutput(target_path, TemporaryResourceKind.ANALYTICS_DASHBOARD_STAGING)
    try:
        dashboard = write_production_dashboard(
            manifest,
            staging.path,
            assets_dir=_render_dashboard_assets(target_path, output_assets_dir),
            dashboard_visual_settings=dashboard_visual_settings,
            dashboard_interactivity_options=dashboard_interactivity_options,
            **cancel_kwargs,
        )
        _raise_if_cancelled(cancel_check)
        require_nonempty_output_file(dashboard["html_dashboard_path"], OutputVerificationKind.ANALYTICS_DASHBOARD_STAGING)
        staging.transfer(Path(dashboard["html_dashboard_path"]))
        verify_published_output(target_path, OutputVerificationKind.ANALYTICS_DASHBOARD)
    except DashboardCancelled as exc:
        staging.remove()
        raise AnalyticsCancelled(str(exc)) from exc
    except Exception:
        staging.remove()
        raise
    dashboard["html_dashboard_path"] = str(target_path)
    return dashboard


def _render_dashboard_assets(target_path, publication_base):
    """External atomic publication owns commit/retirement of this isolated generation."""
    if publication_base is None:
        return _dashboard_assets_dir(target_path)
    base = Path(publication_base)
    return base.with_name(f"{base.name}.generation-{uuid4().hex}")


def _export_production_workbook_with_temp(
    *,
    output_workbook_file: str,
    dataframe,
    metric_selection: tuple[ProductionMetricSelection, ...],
    aggregation_result,
    groupstats_result: ProductionGroupstatsResult,
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...],
    separate_parameter_sheets: bool,
    chart_selection: ProductionChartSelection,
    group_fields: tuple[str, ...],
    cancel_check: CancelCheck | None,
) -> IndustrialAnalyticsWorkbookResult:
    from metroliza.industrial.industrial_analytics_workbook import (
        export_production_analytics_workbook,
    )

    target_path = _workbook_output_path(output_workbook_file)
    staging = _StagedAnalyticsOutput(target_path, TemporaryResourceKind.ANALYTICS_WORKBOOK_STAGING)
    try:
        workbook = export_production_analytics_workbook(
            dataframe=dataframe,
            metric_selection=metric_selection,
            output_file=staging.path,
            aggregation_result=aggregation_result,
            groupstats_result=groupstats_result,
            diagnostics=diagnostics,
            separate_parameter_sheets=separate_parameter_sheets,
            chart_selection=chart_selection,
            group_fields=group_fields,
        )
        _raise_if_cancelled(cancel_check)
        require_nonempty_output_file(workbook.output_file, OutputVerificationKind.ANALYTICS_WORKBOOK_STAGING)
        staging.transfer(Path(workbook.output_file))
        verify_published_output(target_path, OutputVerificationKind.ANALYTICS_WORKBOOK)
    except Exception:
        staging.remove()
        raise
    return replace(workbook, output_file=str(target_path))


def _export_tabular_workbook_with_temp(
    *,
    output_workbook_file: str,
    dataframe,
    metric_candidates,
    aggregation_result,
    groupstats_result: ProductionGroupstatsResult,
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...],
    separate_parameter_sheets: bool,
    chart_selection: ProductionChartSelection,
    group_fields: tuple[str, ...],
    cancel_check: CancelCheck | None,
) -> TabularAnalyticsWorkbookResult:
    target_path = _workbook_output_path(output_workbook_file)
    staging = _StagedAnalyticsOutput(target_path, TemporaryResourceKind.ANALYTICS_WORKBOOK_STAGING)
    try:
        workbook = export_tabular_analytics_workbook(
            dataframe=dataframe,
            metric_candidates=metric_candidates,
            output_file=staging.path,
            aggregation_result=aggregation_result,
            groupstats_result=groupstats_result,
            diagnostics=diagnostics,
            separate_parameter_sheets=separate_parameter_sheets,
            chart_selection=chart_selection,
            group_fields=group_fields,
        )
        _raise_if_cancelled(cancel_check)
        require_nonempty_output_file(workbook.output_file, OutputVerificationKind.ANALYTICS_WORKBOOK_STAGING)
        staging.transfer(Path(workbook.output_file))
        verify_published_output(target_path, OutputVerificationKind.ANALYTICS_WORKBOOK)
    except Exception:
        staging.remove()
        raise
    return replace(workbook, output_file=str(target_path))


def _raise_if_cancelled(cancel_check: CancelCheck | None) -> None:
    if cancel_check is not None and cancel_check():
        raise AnalyticsCancelled("Analytics generation was canceled.")


def _html_output_path(output_file: str | Path) -> Path:
    path = Path(output_file)
    if path.suffix.lower() != ".html":
        path = path.with_suffix(".html")
    return path


def _workbook_output_path(output_file: str | Path) -> Path:
    path = Path(output_file)
    if path.suffix.lower() != ".xlsx":
        path = path.with_suffix(".xlsx")
    return path


class _StagedAnalyticsOutput:
    """Own one staging path from renderer handoff through transfer or cleanup."""

    def __init__(self, target: Path, kind: TemporaryResourceKind) -> None:
        self.path = target.with_name(f".metroliza-analytics-{uuid4().hex}.tmp{target.suffix}")
        self._target = target
        self._kind = kind
        self._resource_id: UUID | None = None

    def _observe_size(self) -> TemporaryResourceSize | None:
        """Bucket only metadata from the owned entry, without following a link."""
        try:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode):
                return TemporaryResourceSize.UNKNOWN
            if info.st_size == 0:
                return TemporaryResourceSize.EMPTY
            if info.st_size < 1 << 20:
                return TemporaryResourceSize.UNDER_1_MIB
            if info.st_size < 16 << 20:
                return TemporaryResourceSize.FROM_1_TO_UNDER_16_MIB
            return TemporaryResourceSize.AT_LEAST_16_MIB
        except Exception:
            # An observation failure leaves existence unknown until a mutation succeeds.
            return None

    def _record_creation(self) -> None:
        if self._resource_id is None:
            self._resource_id = record_temporary_resource(self._kind, TemporaryResourcePhase.CREATED)

    def _record_release(self, phase: TemporaryResourcePhase, size: TemporaryResourceSize | None) -> None:
        self._record_creation()
        if self._resource_id is not None:
            record_temporary_resource(
                self._kind, phase, size=size or TemporaryResourceSize.UNKNOWN,
                resource_id=self._resource_id,
            )

    def transfer(self, output: Path) -> None:
        if output != self.path:
            output.replace(self._target)
            return
        size = self._observe_size()
        if size is not None:
            self._record_creation()
        output.replace(self._target)
        self._record_release(TemporaryResourcePhase.TRANSFERRED, size)

    def remove(self) -> None:
        size = self._observe_size()
        if size is not None:
            self._record_creation()
        try:
            self.path.unlink()
        except FileNotFoundError:
            return
        self._record_release(TemporaryResourcePhase.REMOVED, size)


def _dashboard_assets_dir(target_path: Path) -> Path:
    return resolve_production_dashboard_assets_dir(target_path)


def _run_result(
    *,
    source_kind: AnalyticsSourceKind,
    dashboard: ProductionDashboardWriteResult,
    workbook: IndustrialAnalyticsWorkbookResult | TabularAnalyticsWorkbookResult | None,
    row_count: int,
    aggregate_row_count: int,
    metric_count: int,
    groupstats_metric_count: int,
    diagnostics: tuple[ProductionAnalyticsDiagnostic, ...],
) -> IndustrialAnalyticsRunResult:
    workbook_path = ""
    workbook_sheet_names: tuple[str, ...] = ()
    parameter_sheet_count = 0
    if workbook is not None:
        workbook_path = str(workbook.output_file)
        workbook_sheet_names = tuple(workbook.sheet_names)
        parameter_sheet_count = int(workbook.parameter_sheet_count)
    budget = (
        dashboard.get("html_dashboard_plotly_budget")
        if isinstance(dashboard.get("html_dashboard_plotly_budget"), dict)
        else {}
    )
    return IndustrialAnalyticsRunResult(
        source_kind=source_kind,
        html_dashboard_path=str(dashboard.get("html_dashboard_path") or ""),
        html_dashboard_assets_path=str(dashboard.get("html_dashboard_assets_path") or ""),
        html_dashboard_chart_count=int(dashboard.get("html_dashboard_chart_count") or 0),
        html_dashboard_interactive_chart_count=int(
            dashboard.get("html_dashboard_interactive_chart_count") or 0
        ),
        html_dashboard_plotly_spec_count=int(dashboard.get("html_dashboard_plotly_spec_count") or 0),
        html_dashboard_embedded_plotly_spec_count=int(
            dashboard.get("html_dashboard_embedded_plotly_spec_count") or 0
        ),
        html_dashboard_plotly_serialized_json_bytes=int(
            dashboard.get("html_dashboard_plotly_serialized_json_bytes") or 0
        ),
        html_dashboard_embedded_plotly_serialized_json_bytes=int(
            dashboard.get("html_dashboard_embedded_plotly_serialized_json_bytes") or 0
        ),
        html_dashboard_html_bytes=int(dashboard.get("html_dashboard_html_bytes") or 0),
        html_dashboard_plotly_budget_status=str(budget.get("status") or "within_budget"),
        html_dashboard_plotly_budget_reason=str(budget.get("reason") or ""),
        workbook_path=workbook_path,
        workbook_sheet_names=workbook_sheet_names,
        parameter_sheet_count=parameter_sheet_count,
        row_count=int(row_count),
        aggregate_row_count=int(aggregate_row_count),
        metric_count=int(metric_count),
        groupstats_metric_count=int(groupstats_metric_count),
        diagnostics=diagnostics,
    )


def default_dashboard_path(base_file: str | Path, *, suffix: str = "analytics") -> str:
    path = Path(base_file)
    stem = path.stem or "analytics"
    return str(_unique_default_output_path(path.with_name(f"{stem}_{suffix}.html")))


def default_workbook_path(base_file: str | Path, *, suffix: str = "analytics") -> str:
    path = Path(base_file)
    stem = path.stem or "analytics"
    return str(_unique_default_output_path(path.with_name(f"{stem}_{suffix}.xlsx")))


def _unique_default_output_path(path: Path) -> Path:
    if not path_exists(path):
        return path
    suffix = path.suffix
    stem = path.stem
    parent = path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not path_exists(candidate):
            return candidate
        counter += 1


__all__ = [
    "AnalyticsCancelled",
    "IndustrialAnalyticsRunResult",
    "default_dashboard_path",
    "default_workbook_path",
    "run_production_cache_analytics",
    "run_tabular_file_analytics",
]
