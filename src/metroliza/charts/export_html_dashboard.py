"""Generate HTML dashboard sidecars for export summary charts."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import copy
import errno
import html
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
from threading import local, Lock, RLock
from time import perf_counter, sleep
from typing import Any, Iterator
from collections.abc import Sequence
from unicodedata import normalize
from uuid import uuid4
from weakref import WeakValueDictionary

from metroliza.charts.dashboard_navigation import (
    render_back_to_section,
    render_back_to_dashboard_start,
    render_section_navigation_css,
    render_section_header,
    render_section_nav,
)
from metroliza.charts.dashboard_shell import (
    clean_dashboard_copy,
    dashboard_key_takeaway_rows,
    humanize_dashboard_reason_code,
    render_dashboard_hero,
    render_dashboard_compact_hero_css,
    render_dashboard_noscript_notice,
    render_dashboard_noscript_styles,
    should_hide_dashboard_debug_text,
)
from metroliza.charts.dashboard_html_controls import (
    DASHBOARD_THEME_STORAGE_KEY,
    latest_dashboard_timestamp,
    render_dashboard_control_bar,
    render_dashboard_component_keys_js,
    render_dashboard_controls_css,
    render_dashboard_semantic_css,
    render_dashboard_snapshot_metadata,
    render_dashboard_theme_bootstrap_script,
    render_dashboard_theme_runtime_helpers,
    render_dashboard_visual_dialog,
    render_dashboard_visual_runtime_js,
    render_plotly_runtime_fallback_helpers,
    resolve_dashboard_freshness,
)
from metroliza.charts.distribution_iqr_plotly_specs import build_distribution_iqr_plotly_spec
from metroliza.charts.dashboard_plotly_visuals import apply_dashboard_visual_settings
from metroliza.charts.dashboard_recipe_contract import GROUP_COMPARISON_SCOPE, dashboard_snapshot_id
from metroliza.charts.dashboard_visual_options import dashboard_visual_preview_labels
from metroliza.charts.chart_numeric_helpers import (
    coerce_string_list as _coerce_string_list,
    finite_float_list as _finite_float_list,
    finite_series_list as _finite_series_list,
)
from metroliza.exporting.export_summary_utils import resolve_histogram_bin_count
from metroliza.shared.diagnostic_events import ExportFailureStage, observe_export_stage
from metroliza.charts.hexafe_plotstats_adapter import (
    build_plotstats_dashboard_spec,
    normalize_distribution_stat_legend,
    plotstats_export_charts_enabled,
)
from metroliza.charts.plotly_runtime_assets import copy_plotly_runtime_assets
from metroliza.charts.plotly_stat_helpers import (
    legend_only_reference_trace as _legend_only_reference_trace,
    payload_distribution_series as _payload_distribution_series,
    plotly_spec_variants as _plotly_spec_variants,
    series_labels_from_plotly_spec as _series_labels_from_plotly_spec,
    stat_legend_prefix as _stat_legend_prefix,
    strip_group_count_suffix as _strip_group_count_suffix,
)
from metroliza.charts.value_formatting import format_metrology_legend_value as _shared_format_metrology_legend_value
from metroliza.shared.capability_provenance import (
    POOLED_FIT_RISK_COLUMNS,
    format_capability_provenance,
    format_capability_strategy,
)
from metroliza.shared.grouping_labels import group_definition_rows, group_warning_rows
from metroliza.shared.pairwise_interval import format_pairwise_effect_size_interval
from metroliza.shared.path_checks import path_exists, path_is_dir


_PLOTLY_COLORWAY = [
    "#245a5a",
    "#d66e2f",
    "#476f95",
    "#7a8f3d",
    "#b2503c",
    "#6a5f85",
]
_PLOTLY_DARK_COLORWAY = [
    "#57b3b3",
    "#ff9d5c",
    "#7ca8ff",
    "#9ccf56",
    "#ff8c73",
    "#b59cff",
]
_GENERATED_COMPONENT_MAX_BYTES = 180
_DASHBOARD_IMAGE_COMPONENT_MAX_BYTES = 64
_DASHBOARD_GENERATION_COMPONENT_MAX_BYTES = 80
_DASHBOARD_INTERNAL_COMPONENT_MAX_BYTES = 80
_DASHBOARD_IDENTITY_HEX_LENGTH = 24
_GENERATION_SUFFIX_BYTES = len(".generation-") + 32
_PLOTLY_JS_ASSET_DIRNAME = "html_dashboard_assets"
_PLOTLY_JS_FILENAME = "plotly-2.27.0.min.js"
_DASHBOARD_THEME_STORAGE_KEY = DASHBOARD_THEME_STORAGE_KEY
_PLOTLY_MODEBAR_REMOVE = [
    "lasso2d",
    "select2d",
    "autoScale2d",
    "toggleSpikelines",
]
_DEFAULT_PLOTLY_SPEC_COUNT_BUDGET = 160
_DEFAULT_PLOTLY_SERIALIZED_JSON_BYTES_BUDGET = 24_000_000
_DASHBOARD_PUBLICATION_LOCKS_GUARD = Lock()
_DASHBOARD_PUBLICATION_LOCKS: WeakValueDictionary[Path, RLock] = WeakValueDictionary()
_DASHBOARD_PUBLICATION_LOCK_STATE = local()
_STAT_DASH_BY_LABEL = {
    "Min": "dot",
    "Q1": "dash",
    "Median": "solid",
    "Mean": "dashdot",
    "Q3": "dash",
    "Max": "dot",
}


def _canonical_path_entry(path: Path) -> Path:
    """Resolve parent aliases without following the replaceable final entry."""

    return path.parent.resolve(strict=False) / path.name


def _check_publication_lock_canceled(should_cancel) -> None:
    if should_cancel is not None and should_cancel():
        from metroliza.exporting.output_publication import OutputPublicationCanceled

        raise OutputPublicationCanceled()


def _retry_publication_lock(acquire, should_cancel, retryable_errors) -> None:
    while True:
        _check_publication_lock_canceled(should_cancel)
        try:
            acquire()
            return
        except OSError as exc:
            if exc.errno not in retryable_errors:
                raise
            sleep(0.05)


def _lock_dashboard_publication_file(handle: Any, should_cancel) -> None:
    if os.name == "nt":  # pragma: no cover - exercised by Windows release smoke.
        import msvcrt

        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        _retry_publication_lock(lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1), should_cancel,
                                {errno.EACCES, errno.EAGAIN, errno.EDEADLK})
        return

    import fcntl

    if should_cancel is None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    else:
        _retry_publication_lock(lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB),
                                should_cancel, {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK})


def _unlock_dashboard_publication_file(handle: Any) -> None:
    if os.name == "nt":  # pragma: no cover - exercised by Windows release smoke.
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _dashboard_thread_lock(lock_path: Path) -> RLock:
    with _DASHBOARD_PUBLICATION_LOCKS_GUARD:
        thread_lock = _DASHBOARD_PUBLICATION_LOCKS.get(lock_path)
        if thread_lock is None:
            thread_lock = RLock()
            _DASHBOARD_PUBLICATION_LOCKS[lock_path] = thread_lock
        return thread_lock


def _output_lock_path(output_path: Path) -> Path:
    canonical_path = _canonical_path_entry(output_path)
    # POSIX may mount case-insensitive volumes. Fold spelling before hashing a
    # bounded sidecar name so those aliases still lock the same directory entry.
    name = normalize("NFC", canonical_path.name).casefold()
    return canonical_path.with_name(
        _bounded_dashboard_component(
            f".{name}", suffix=".publish.lock",
            max_bytes=_DASHBOARD_INTERNAL_COMPONENT_MAX_BYTES,
        )
    )


def _hide_publication_lock_file(path: Path) -> None:
    from ctypes import windll
    from stat import FILE_ATTRIBUTE_HIDDEN

    attributes = path.stat().st_file_attributes
    if not attributes & FILE_ATTRIBUTE_HIDDEN:
        windll.kernel32.SetFileAttributesW(str(path), attributes | FILE_ATTRIBUTE_HIDDEN)


@contextmanager
def _acquire_publication_thread_lock(lock_path: Path, should_cancel) -> Iterator[None]:
    lock = _dashboard_thread_lock(lock_path)
    if should_cancel is None:
        lock.acquire()
    else:
        while True:
            _check_publication_lock_canceled(should_cancel)
            if lock.acquire(timeout=0.05):
                break
    try:
        yield
    finally:
        lock.release()


@contextmanager
def _dashboard_publication_lock(dashboard_path: Path, *, should_cancel=None) -> Iterator[None]:
    """Serialize one output's complete generation lifecycle across writers."""

    lock_path = _output_lock_path(dashboard_path)
    with _acquire_publication_thread_lock(lock_path, should_cancel):
        held_paths = getattr(_DASHBOARD_PUBLICATION_LOCK_STATE, "held_paths", [])
        if lock_path in held_paths:
            held_paths.append(lock_path)
            try:
                yield
            finally:
                held_paths.pop()
            return

        # The lock file intentionally persists: unlinking it while another process
        # waits on its inode could split future writers across two different locks.
        with lock_path.open("a+b") as handle:
            _lock_dashboard_publication_file(handle, should_cancel)
            held_paths.append(lock_path)
            _DASHBOARD_PUBLICATION_LOCK_STATE.held_paths = held_paths
            try:
                if os.name == "nt":
                    _hide_publication_lock_file(lock_path)
                yield
            finally:
                held_paths.pop()
                _unlock_dashboard_publication_file(handle)


def _new_dashboard_timing_summary() -> dict[str, float]:
    return {
        "image_asset_writes": 0.0,
        "image_asset_writes_section_charts": 0.0,
        "image_asset_writes_group_analysis": 0.0,
        "payload_metadata": 0.0,
        "plotly_spec_generation": 0.0,
        "plotly_spec_generation_section_charts": 0.0,
        "plotly_spec_generation_group_analysis": 0.0,
        "plotly_json_measurement": 0.0,
        "plotly_json_measurement_initial": 0.0,
        "plotly_json_measurement_embedded": 0.0,
        "plotly_budget_pruning": 0.0,
        "group_analysis_normalization": 0.0,
        "plotly_runtime_asset": 0.0,
        "html_rendering": 0.0,
        "html_write": 0.0,
        "total": 0.0,
    }


def resolve_html_dashboard_path(excel_file: str | Path) -> Path:
    """Return the default HTML dashboard path for an exported workbook."""

    excel_path = Path(str(excel_file))
    stem = excel_path.stem or "metroliza_export"
    return excel_path.with_name(_bounded_dashboard_output_component(f"{stem}_dashboard", suffix=".html"))


def resolve_html_dashboard_assets_dir(html_path: str | Path) -> Path:
    """Return the asset directory paired with an HTML dashboard."""

    dashboard_path = Path(str(html_path))
    stem = dashboard_path.stem or "metroliza_dashboard"
    return dashboard_path.with_name(_bounded_dashboard_component(
        stem, suffix="_assets",
        max_bytes=_DASHBOARD_GENERATION_COMPONENT_MAX_BYTES - _GENERATION_SUFFIX_BYTES,
    ))


def _validate_dashboard_path_pair(dashboard_path: Path, asset_base: Path) -> None:
    expected_asset_base = resolve_html_dashboard_assets_dir(dashboard_path)
    if _canonical_path_entry(asset_base) == _canonical_path_entry(expected_asset_base):
        return
    raise ValueError(
        "Dashboard assets_dir must match resolve_html_dashboard_assets_dir(output_path)."
    )


def _resolve_bundled_plotly_js_path() -> Path:
    package_root = Path(__file__).resolve().parents[1]
    return package_root / "resources" / _PLOTLY_JS_ASSET_DIRNAME / _PLOTLY_JS_FILENAME


def _normalize_dashboard_theme(theme: str | None) -> str:
    return "dark" if str(theme or "").strip().lower() == "dark" else "light"


def _build_plotly_theme_tokens(theme: str) -> dict[str, Any]:
    normalized_theme = _normalize_dashboard_theme(theme)
    if normalized_theme == "dark":
        return {
            "colorway": list(_PLOTLY_DARK_COLORWAY),
            "text": "#edf3fb",
            "paper_bg": "rgba(0,0,0,0)",
            "plot_bg": "rgba(10,17,27,0.96)",
            "grid": "rgba(233,241,251,0.10)",
            "zero": "rgba(233,241,251,0.14)",
            "axis": "rgba(233,241,251,0.18)",
            "legend_bg": "rgba(8,16,26,0.82)",
            "legend_border": "rgba(233,241,251,0.10)",
            "hover_bg": "#07111a",
            "hover_text": "#f8fbff",
            "annotation_bg": "rgba(8,16,26,0.88)",
            "reference_limit": "#ffb454",
            "reference_nominal": "#5fd6ba",
            "mean_line": "#57b3b3",
            "trend_marker": "#ff9d5c",
            "bar_outline": "rgba(8,16,26,0.92)",
        }
    return {
        "colorway": list(_PLOTLY_COLORWAY),
        "text": "#162330",
        "paper_bg": "rgba(255,255,255,0)",
        "plot_bg": "rgba(255,255,255,0.88)",
        "grid": "rgba(22,35,48,0.08)",
        "zero": "rgba(22,35,48,0.12)",
        "axis": "rgba(22,35,48,0.18)",
        "legend_bg": "rgba(255,255,255,0.72)",
        "legend_border": "rgba(22,35,48,0.08)",
        "hover_bg": "#162330",
        "hover_text": "#f8fafc",
        "annotation_bg": "rgba(255,255,255,0.84)",
        "reference_limit": "#B45309",
        "reference_nominal": "#0F766E",
        "mean_line": "#245a5a",
        "trend_marker": "#d66e2f",
        "bar_outline": "#ffffff",
    }


def summarize_dashboard_chart_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Build a compact, JSON-safe payload summary for dashboard diagnostics."""

    if not isinstance(payload, dict):
        return {}

    chart_type = str(payload.get("type") or "").strip().lower()
    summary: dict[str, Any] = {
        "type": chart_type,
        "title": str(payload.get("title") or ""),
    }

    if chart_type == "histogram":
        visual_metadata = payload.get("visual_metadata") if isinstance(payload.get("visual_metadata"), dict) else {}
        modeled_overlays = visual_metadata.get("modeled_overlays") if isinstance(visual_metadata, dict) else {}
        summary.update(
            {
                "sample_count": len(_finite_float_list(payload.get("values"))),
                "bin_count": payload.get("bin_count"),
                "limits": {
                    "lsl": payload.get("lsl"),
                    "usl": payload.get("usl"),
                    "nominal": (payload.get("limits") or {}).get("nominal") if isinstance(payload.get("limits"), dict) else None,
                },
                "annotation_count": len(visual_metadata.get("annotation_rows") or []),
                "summary_row_count": len(((visual_metadata.get("summary_stats_table") or {}).get("rows") or [])),
                "overlay_count": len((modeled_overlays or {}).get("rows") or []),
            }
        )
        return summary

    if chart_type == "distribution":
        labels = _coerce_string_list(payload.get("labels"))
        raw_series = payload.get("series") if "series" in payload else payload.get("values")
        series = _finite_series_list(raw_series, label_count=len(labels) or None)
        summary.update(
            {
                "render_mode": payload.get("render_mode") or "violin",
                "group_count": len(labels),
                "series_sizes": [len(values) for values in series[:6]],
                "label_preview": labels[:6],
                "legend_items": len(((payload.get("legend") or {}).get("items") or [])),
            }
        )
        if payload.get("render_mode") == "scatter":
            summary["point_count"] = min(
                len(_finite_float_list(payload.get("x_values"))),
                len(_finite_float_list(payload.get("y_values"))),
            )
        return summary

    if chart_type == "iqr":
        labels = _coerce_string_list(payload.get("labels"))
        raw_series = payload.get("series") if "series" in payload else payload.get("values")
        series = _finite_series_list(raw_series, label_count=len(labels) or None)
        summary.update(
            {
                "group_count": len(labels),
                "series_sizes": [len(values) for values in series[:6]],
                "label_preview": labels[:6],
                "legend_items": len(((payload.get("legend") or {}).get("items") or [])),
            }
        )
        return summary

    if chart_type == "trend":
        summary.update(
            {
                "point_count": min(
                    len(_finite_float_list(payload.get("x_values"))),
                    len(_finite_float_list(payload.get("y_values"))),
                ),
                "label_preview": _coerce_string_list(payload.get("labels"))[:8],
                "horizontal_limits": [value for value in (payload.get("horizontal_limits") or []) if value is not None],
            }
        )
        return summary

    return summary


def extract_dashboard_chart_details(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Build display-focused chart metadata for richer dashboard rendering."""

    if not isinstance(payload, dict):
        return {}

    chart_type = str(payload.get("type") or "").strip().lower()
    if chart_type != "histogram":
        return {}

    visual_metadata = payload.get("visual_metadata") if isinstance(payload.get("visual_metadata"), dict) else {}
    summary_stats_table = (
        visual_metadata.get("summary_stats_table")
        if isinstance(visual_metadata.get("summary_stats_table"), dict)
        else {}
    )
    modeled_overlays = (
        visual_metadata.get("modeled_overlays")
        if isinstance(visual_metadata.get("modeled_overlays"), dict)
        else {}
    )
    style = payload.get("style") if isinstance(payload.get("style"), dict) else {}
    raw_limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    limits = {
        "nominal": raw_limits.get("nominal"),
        "lsl": raw_limits.get("lsl", payload.get("lsl")),
        "usl": raw_limits.get("usl", payload.get("usl")),
    }
    overlay_labels = []
    for index, row in enumerate(modeled_overlays.get("rows") or [], start=1):
        normalized_label = _resolve_histogram_overlay_label(row, index=index)
        if normalized_label:
            overlay_labels.append(normalized_label)

    return {
        "sample_count": len(_finite_float_list(payload.get("values"))),
        "bin_count": payload.get("bin_count"),
        "axis_labels": {
            "x": str(style.get("axis_label_x") or "Measurement"),
            "y": str(style.get("axis_label_y") or "Frequency (%)"),
        },
        "limits": _normalize_limits(limits),
        "summary_stats_table": {
            "title": str(summary_stats_table.get("title") or payload.get("summary_table_title") or "Parameter"),
            "rows": _normalize_summary_rows(
                (summary_stats_table.get("rows") or [])
                or (payload.get("summary_table_rows") or [])
            ),
        },
        "annotations": _normalize_histogram_annotation_rows(
            (visual_metadata.get("annotation_rows") or [])
            or (payload.get("annotation_rows") or [])
        ),
        "specification_lines": _normalize_histogram_specification_lines(
            (visual_metadata.get("specification_lines") or [])
            or (payload.get("specification_lines") or [])
        ),
        "modeled_overlays": {
            "status": str(modeled_overlays.get("status") or ("enabled" if overlay_labels else "disabled")),
            "rows": overlay_labels,
        },
    }


def write_export_html_dashboard(
    *,
    excel_file: str | Path | None = None,
    output_path: str | Path,
    assets_dir: str | Path,
    sections: list[dict[str, Any]],
    chart_observability_summary: dict[str, Any] | None = None,
    backend_diagnostics_lines: list[str] | None = None,
    group_analysis_payload: dict[str, Any] | None = None,
    group_analysis_plot_assets: dict[str, Any] | None = None,
    source_label: str | None = None,
    dashboard_mode: str = "workbook_sidecar",
    plotly_spec_count_budget: int | None = _DEFAULT_PLOTLY_SPEC_COUNT_BUDGET,
    plotly_serialized_json_bytes_budget: int | None = _DEFAULT_PLOTLY_SERIALIZED_JSON_BYTES_BUDGET,
    plotly_visual_settings: dict[str, Any] | None = None,
    dashboard_visual_settings: dict[str, Any] | None = None,
    report_scope: dict[str, Any] | None = None,
    report_warnings: tuple[str, ...] = (),
    baseline_comparison_rows: Sequence[tuple[str, str | int | float]] = (),
    diagnostic_stage=None,
) -> dict[str, Any]:
    """Publish one serialized dashboard generation without mixing writer assets."""

    dashboard_path = Path(str(output_path))
    asset_base = Path(str(assets_dir))
    _validate_dashboard_path_pair(dashboard_path, asset_base)
    dashboard_path.parent.mkdir(parents=True, exist_ok=True)

    with _dashboard_publication_lock(dashboard_path):
        generation_id = uuid4().hex
        generation_directory = asset_base.with_name(
            f"{asset_base.name}.generation-{generation_id}"
        )
        temporary_dashboard_path = dashboard_path.with_name(
            f".metroliza-html-{generation_id}.tmp"
        )

        try:
            result = _write_export_html_dashboard_generation(
                excel_file=excel_file,
                output_path=temporary_dashboard_path,
                assets_dir=generation_directory,
                sections=sections,
                chart_observability_summary=chart_observability_summary,
                backend_diagnostics_lines=backend_diagnostics_lines,
                group_analysis_payload=group_analysis_payload,
                group_analysis_plot_assets=group_analysis_plot_assets,
                source_label=source_label or dashboard_path.name,
                dashboard_mode=dashboard_mode,
                plotly_spec_count_budget=plotly_spec_count_budget,
                plotly_serialized_json_bytes_budget=plotly_serialized_json_bytes_budget,
                plotly_visual_settings=plotly_visual_settings,
                dashboard_visual_settings=dashboard_visual_settings,
                report_scope=report_scope,
                report_warnings=report_warnings,
                baseline_comparison_rows=baseline_comparison_rows,
                diagnostic_stage=diagnostic_stage,
            )
            observe_export_stage(diagnostic_stage, ExportFailureStage.HTML_PUBLICATION)
            os.replace(temporary_dashboard_path, dashboard_path)
        except BaseException as exc:
            observe_export_stage(diagnostic_stage, exception=exc)
            try:
                temporary_dashboard_path.unlink(missing_ok=True)
            except Exception:
                pass
            try:
                shutil.rmtree(generation_directory, ignore_errors=True)
            except Exception:
                pass
            raise

        observe_export_stage(diagnostic_stage, ExportFailureStage.CLEANUP)
        _remove_obsolete_dashboard_generations(asset_base, keep=generation_directory)
        result["html_dashboard_path"] = str(dashboard_path)
        result["html_dashboard_assets_path"] = str(generation_directory)
        result["html_dashboard_generation"] = generation_id
        return result


def _section_chart_entry(
    raw_section: dict[str, Any],
    raw_chart: dict[str, Any],
    section_index: int,
    chart_index: int,
    *,
    asset_directory: Path,
    timings_s: dict[str, float],
    plotly_visual_settings: dict[str, Any] | None,
    diagnostic_stage,
) -> dict[str, Any]:
    """Write one section chart image and return its dashboard manifest entry."""

    observe_export_stage(diagnostic_stage, ExportFailureStage.PNG_WRITE)
    image_bytes = _coerce_image_bytes(raw_chart.get("image_buffer"))
    image_name = _bounded_dashboard_component(
        f"section_{section_index:03d}_{_slugify(raw_section.get('header') or 'header')}_"
        f"{_slugify(raw_chart.get('chart_type') or 'chart')}_{chart_index:02d}",
        suffix=".png", max_bytes=_DASHBOARD_IMAGE_COMPONENT_MAX_BYTES,
        identity=json.dumps([
            section_index, str(raw_section.get("header") or "header"),
            str(raw_chart.get("chart_type") or "chart"), chart_index,
        ]),
    )
    image_path = asset_directory / image_name
    asset_start = perf_counter()
    image_path.write_bytes(image_bytes)
    image_write_elapsed = perf_counter() - asset_start
    timings_s["image_asset_writes"] += image_write_elapsed
    timings_s["image_asset_writes_section_charts"] += image_write_elapsed
    metadata_start = perf_counter()
    payload_summary = summarize_dashboard_chart_payload(raw_chart.get("payload"))
    payload_details = extract_dashboard_chart_details(raw_chart.get("payload"))
    timings_s["payload_metadata"] += perf_counter() - metadata_start
    spec_start = perf_counter()
    observe_export_stage(diagnostic_stage, ExportFailureStage.PLOTLY_SPEC)
    plotly_spec = _build_plotly_chart_spec_bundle(
        raw_chart.get("payload"),
        title=str(raw_chart.get("title") or raw_chart.get("chart_type") or "Chart"),
        plotly_visual_settings=plotly_visual_settings,
    )
    spec_elapsed = perf_counter() - spec_start
    timings_s["plotly_spec_generation"] += spec_elapsed
    timings_s["plotly_spec_generation_section_charts"] += spec_elapsed
    return (
        {
            "chart_type": str(raw_chart.get("chart_type") or ""),
            "title": str(raw_chart.get("title") or ""),
            "backend": str(raw_chart.get("backend") or ""),
            "note": str(raw_chart.get("note") or ""),
            "image_path": f"{asset_directory.name}/{image_name}",
            "payload_summary": payload_summary,
            "payload_details": payload_details,
            "plotly_spec": plotly_spec,
            "plotly_chart_key": f"section-{section_index:03d}:chart-{chart_index:02d}",
        }
    )


def _build_section_entries(
    sections: list[dict[str, Any]],
    *,
    asset_directory: Path,
    timings_s: dict[str, float],
    plotly_visual_settings: dict[str, Any] | None,
    diagnostic_stage,
) -> tuple[list[dict[str, Any]], int, int]:
    """Return section manifest entries, the chart count and the Plotly spec count."""

    plotly_spec_count = 0
    section_entries: list[dict[str, Any]] = []
    chart_count = 0
    for section_index, raw_section in enumerate(sections, start=1):
        charts: list[dict[str, Any]] = []
        for chart_index, raw_chart in enumerate(raw_section.get("charts") or [], start=1):
            chart = _section_chart_entry(
                raw_section, raw_chart, section_index, chart_index,
                asset_directory=asset_directory, timings_s=timings_s,
                plotly_visual_settings=plotly_visual_settings, diagnostic_stage=diagnostic_stage,
            )
            if chart["plotly_spec"]:
                plotly_spec_count += 1
            charts.append(chart)
            chart_count += 1

        section_entries.append(
            {
                "id": f"section-{section_index:03d}",
                "header": str(raw_section.get("header") or ""),
                "subtitle": str(raw_section.get("subtitle") or ""),
                "reference": str(raw_section.get("reference") or ""),
                "axis": str(raw_section.get("axis") or ""),
                "grouping_applied": bool(raw_section.get("grouping_applied")),
                "sample_size": int(raw_section.get("sample_size") or 0),
                "limits": _normalize_limits(raw_section.get("limits")),
                "summary_rows": _normalize_summary_rows(raw_section.get("summary_rows")),
                "metadata_rows": _normalize_summary_rows(raw_section.get("metadata_rows")),
                "data_through": _section_data_through(raw_section),
                "charts": charts,
            }
        )
    return section_entries, chart_count, plotly_spec_count


def _write_export_html_dashboard_generation(
    *,
    excel_file: str | Path | None = None,
    output_path: str | Path,
    assets_dir: str | Path,
    sections: list[dict[str, Any]],
    chart_observability_summary: dict[str, Any] | None = None,
    backend_diagnostics_lines: list[str] | None = None,
    group_analysis_payload: dict[str, Any] | None = None,
    group_analysis_plot_assets: dict[str, Any] | None = None,
    source_label: str | None = None,
    dashboard_mode: str = "workbook_sidecar",
    plotly_spec_count_budget: int | None = _DEFAULT_PLOTLY_SPEC_COUNT_BUDGET,
    plotly_serialized_json_bytes_budget: int | None = _DEFAULT_PLOTLY_SERIALIZED_JSON_BYTES_BUDGET,
    plotly_visual_settings: dict[str, Any] | None = None,
    dashboard_visual_settings: dict[str, Any] | None = None,
    report_scope: dict[str, Any] | None = None,
    report_warnings: tuple[str, ...] = (),
    baseline_comparison_rows: Sequence[tuple[str, str | int | float]] = (),
    diagnostic_stage=None,
) -> dict[str, Any]:
    """Build one isolated HTML dashboard generation."""

    total_start = perf_counter()
    timings_s = _new_dashboard_timing_summary()
    plotly_spec_count = 0
    dashboard_path = Path(str(output_path))
    asset_directory = Path(str(assets_dir))
    dashboard_path.parent.mkdir(parents=True, exist_ok=True)
    asset_directory.mkdir(parents=True, exist_ok=True)

    section_entries, chart_count, section_spec_count = _build_section_entries(
        sections, asset_directory=asset_directory, timings_s=timings_s,
        plotly_visual_settings=plotly_visual_settings, diagnostic_stage=diagnostic_stage,
    )
    plotly_spec_count += section_spec_count

    group_analysis_start = perf_counter()
    normalized_group_analysis = _normalize_group_analysis_manifest(
        group_analysis_payload,
        group_analysis_plot_assets,
        asset_directory=asset_directory,
        diagnostic_stage=diagnostic_stage,
        timings_s=timings_s,
        plotly_visual_settings=plotly_visual_settings,
    )
    timings_s["group_analysis_normalization"] += perf_counter() - group_analysis_start
    chart_count += int(normalized_group_analysis.get("plot_count") or 0) if normalized_group_analysis else 0
    interactive_chart_count = _count_plotly_specs(section_entries, normalized_group_analysis)
    plotly_spec_count = interactive_chart_count
    observe_export_stage(diagnostic_stage, ExportFailureStage.PLOTLY_JSON)
    json_measurement_start = perf_counter()
    plotly_serialized_json_bytes = _measure_plotly_specs_json_bytes(
        section_entries,
        normalized_group_analysis,
    )
    json_measurement_elapsed = perf_counter() - json_measurement_start
    timings_s["plotly_json_measurement"] += json_measurement_elapsed
    timings_s["plotly_json_measurement_initial"] += json_measurement_elapsed
    plotly_budget_status = "within_budget"
    plotly_budget_reason = ""
    count_budget = _normalize_plotly_budget_value(plotly_spec_count_budget)
    json_bytes_budget = _normalize_plotly_budget_value(plotly_serialized_json_bytes_budget)
    over_count_budget = _is_over_plotly_count_budget(plotly_spec_count, count_budget)
    over_json_budget = _is_over_plotly_json_budget(plotly_serialized_json_bytes, json_bytes_budget)
    if interactive_chart_count > 0 and (over_count_budget or over_json_budget):
        pruning_start = perf_counter()
        _drop_plotly_specs_over_budget(
            section_entries,
            normalized_group_analysis,
            count_budget=count_budget,
            json_bytes_budget=json_bytes_budget,
        )
        timings_s["plotly_budget_pruning"] += perf_counter() - pruning_start
        interactive_chart_count = _count_plotly_specs(section_entries, normalized_group_analysis)
        plotly_budget_status = "over_budget"
        reasons = []
        if over_count_budget:
            reasons.append(f"spec_count>{count_budget}")
        if over_json_budget:
            reasons.append(f"serialized_json_bytes>{json_bytes_budget}")
        plotly_budget_reason = ",".join(reasons)
    plotly_runtime_status = "not_needed"
    observe_export_stage(diagnostic_stage, ExportFailureStage.ASSET_PUBLICATION)
    runtime_asset_start = perf_counter()
    plotly_js_path = (
        _copy_plotly_runtime_asset(asset_directory)
        if interactive_chart_count > 0
        else None
    )
    timings_s["plotly_runtime_asset"] += perf_counter() - runtime_asset_start
    if interactive_chart_count > 0 and not plotly_js_path:
        _drop_plotly_specs(section_entries, normalized_group_analysis)
        interactive_chart_count = 0
        plotly_runtime_status = "snapshot_only"
    elif plotly_spec_count > 0 and plotly_budget_status == "over_budget" and interactive_chart_count == 0:
        plotly_runtime_status = "budget_snapshot_only"
    elif plotly_js_path:
        plotly_runtime_status = "local"

    observe_export_stage(diagnostic_stage, ExportFailureStage.PLOTLY_JSON)
    embedded_json_measurement_start = perf_counter()
    embedded_plotly_serialized_json_bytes = _measure_plotly_specs_json_bytes(
        section_entries,
        normalized_group_analysis,
    )
    embedded_json_measurement_elapsed = perf_counter() - embedded_json_measurement_start
    timings_s["plotly_json_measurement"] += embedded_json_measurement_elapsed
    timings_s["plotly_json_measurement_embedded"] += embedded_json_measurement_elapsed
    timings_s["total"] = perf_counter() - total_start
    data_through = latest_dashboard_timestamp(
        section.get("data_through") for section in section_entries
    )
    manifest = {
        "excel_file": str(Path(str(excel_file)).name) if excel_file else "",
        "source_label": str(source_label or (Path(str(excel_file)).name if excel_file else dashboard_path.name)),
        "dashboard_mode": str(dashboard_mode or "workbook_sidecar"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "data_through": data_through,
        "section_count": len(section_entries),
        "chart_count": chart_count,
        "interactive_chart_count": interactive_chart_count,
        "plotly_js_path": plotly_js_path,
        "plotly_runtime_status": plotly_runtime_status,
        "plotly_budget": {
            "status": plotly_budget_status,
            "reason": plotly_budget_reason,
            "plotly_spec_count": int(plotly_spec_count),
            "embedded_plotly_spec_count": int(interactive_chart_count),
            "replaced_plotly_spec_count": max(0, int(plotly_spec_count) - int(interactive_chart_count)),
            "serialized_json_bytes": int(plotly_serialized_json_bytes),
            "embedded_serialized_json_bytes": int(embedded_plotly_serialized_json_bytes),
            "spec_count_budget": _budget_summary_value(count_budget),
            "serialized_json_bytes_budget": _budget_summary_value(json_bytes_budget),
        },
        "sections": section_entries,
        "group_analysis": normalized_group_analysis,
        "chart_observability_summary": chart_observability_summary or {},
        "backend_diagnostics_lines": [str(line) for line in (backend_diagnostics_lines or []) if str(line).strip()],
    }
    manifest.update(_report_scope_manifest(report_scope, report_warnings))
    if baseline_comparison_rows:
        manifest["baseline_comparison_rows"] = baseline_comparison_rows
    observe_export_stage(diagnostic_stage, ExportFailureStage.HTML_RENDER)
    render_start = perf_counter()
    html_text = _render_dashboard_html(
        manifest,
        dashboard_visual_settings=dashboard_visual_settings,
    )
    timings_s["html_rendering"] += perf_counter() - render_start
    html_bytes = len(html_text.encode("utf-8"))
    write_start = perf_counter()
    observe_export_stage(diagnostic_stage, ExportFailureStage.HTML_WRITE)
    dashboard_path.write_text(html_text, encoding="utf-8")
    timings_s["html_write"] += perf_counter() - write_start
    timings_s["total"] = perf_counter() - total_start
    return {
        "html_dashboard_path": str(dashboard_path),
        "html_dashboard_assets_path": str(asset_directory),
        "html_dashboard_section_count": int(len(section_entries)),
        "html_dashboard_chart_count": int(chart_count),
        "html_dashboard_interactive_chart_count": int(interactive_chart_count),
        "html_dashboard_plotly_spec_count": int(plotly_spec_count),
        "html_dashboard_embedded_plotly_spec_count": int(interactive_chart_count),
        "html_dashboard_plotly_serialized_json_bytes": int(plotly_serialized_json_bytes),
        "html_dashboard_embedded_plotly_serialized_json_bytes": int(
            embedded_plotly_serialized_json_bytes
        ),
        "html_dashboard_html_bytes": int(html_bytes),
        "html_dashboard_plotly_budget": {
            "status": plotly_budget_status,
            "reason": plotly_budget_reason,
            "spec_count_budget": _budget_summary_value(count_budget),
            "serialized_json_bytes_budget": _budget_summary_value(json_bytes_budget),
        },
        "html_dashboard_timings_s": {key: float(value) for key, value in timings_s.items()},
    }


def _remove_obsolete_dashboard_generations(asset_base: Path, *, keep: Path) -> None:
    """Best-effort cleanup after the new HTML generation is committed."""

    candidates = list(asset_base.parent.glob(f"{asset_base.name}.generation-*"))
    if path_exists(asset_base):
        candidates.append(asset_base)
    for candidate in candidates:
        if candidate == keep:
            continue
        try:
            if path_is_dir(candidate):
                shutil.rmtree(candidate)
            else:
                candidate.unlink(missing_ok=True)
        except OSError:
            # Windows viewers may temporarily retain an asset handle. The old
            # generation is no longer referenced and can be removed next run.
            continue


def _coerce_image_bytes(image_buffer: Any) -> bytes:
    if isinstance(image_buffer, (bytes, bytearray)):
        return bytes(image_buffer)
    if hasattr(image_buffer, "getvalue"):
        return bytes(image_buffer.getvalue())
    raise TypeError("Dashboard chart image buffer must expose bytes or getvalue().")


def _copy_plotly_runtime_asset(asset_directory: Path) -> str | None:
    return copy_plotly_runtime_assets(_resolve_bundled_plotly_js_path(), asset_directory)


def _bounded_dashboard_output_component(stem: str, *, suffix: str) -> str:
    """Retain short valid suggested names; bound only generated long/unsafe ones."""
    name = stem + suffix
    if (len(name.encode("utf-8", "surrogatepass")) <= _GENERATED_COMPONENT_MAX_BYTES
            and re.search(r'[<>:"/\\|?*\x00-\x1f]', name) is None):
        return name
    return _bounded_dashboard_component(stem, suffix=suffix)


def _bounded_dashboard_component(
    value: str,
    *,
    suffix: str = "",
    max_bytes: int = _GENERATED_COMPONENT_MAX_BYTES,
    identity: str | None = None,
) -> str:
    """Bound safe ASCII stems in filesystem bytes, retaining complete identity.

    Labels stay intact in dashboard content. The digest uses the complete input;
    indexed image identities also distinguish labels with the same readable slug.
    This bounds components only, not the user's parent path or final filename.
    """

    suffix_bytes = len(suffix.encode("utf-8", "surrogatepass"))
    minimum_bytes = _DASHBOARD_IDENTITY_HEX_LENGTH + suffix_bytes + 2
    if max_bytes < minimum_bytes:
        raise ValueError("Generated component budget cannot retain identity and suffix.")
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).rstrip(". ") or "item"
    reserved = safe.split(".", 1)[0].upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
    if reserved:
        safe = f"_{safe}"
    if identity is None and safe == value and len(safe) + suffix_bytes <= max_bytes:
        return safe + suffix
    # Keep case aliases on Windows in the same generated namespace and lock.
    digest_source = identity if identity is not None else os.path.normcase(value)
    digest = sha256(digest_source.encode("utf-8", "surrogatepass")).hexdigest()[:_DASHBOARD_IDENTITY_HEX_LENGTH]
    tail = f"-{digest}{suffix}"
    tail_bytes = len(tail.encode("utf-8", "surrogatepass"))
    return safe[:max_bytes - tail_bytes].rstrip(". ") + tail


def _slugify(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return normalized or "item"


def _normalize_limits(limits: Any) -> dict[str, Any]:
    if not isinstance(limits, dict):
        return {"nominal": None, "lsl": None, "usl": None}
    return {
        "nominal": limits.get("nominal"),
        "lsl": limits.get("lsl"),
        "usl": limits.get("usl"),
    }


def _normalize_summary_rows(rows: Any) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for row in rows or []:
        if isinstance(row, dict):
            label = row.get("label")
            value = row.get("value")
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            label, value = row[0], row[1]
        else:
            continue
        normalized.append(
            {
                "label": "" if label is None else str(label),
                "value": _format_display_value(value),
            }
        )
    return normalized


def _section_data_through(raw_section: dict[str, Any]) -> str:
    direct_value = next(
        (
            raw_section.get(key)
            for key in (
                "data_through",
                "last_event_time",
                "latest_event_time",
                "window_end",
                "report_end",
            )
            if raw_section.get(key) not in (None, "")
        ),
        "",
    )
    if direct_value:
        return str(direct_value).strip()

    timestamp_labels = {
        "data through",
        "last event time",
        "latest event time",
        "window end",
        "report end",
        "measurement end",
        "period end",
    }
    candidates: list[str] = []
    for row in (*_normalize_summary_rows(raw_section.get("metadata_rows")),
                *_normalize_summary_rows(raw_section.get("summary_rows"))):
        normalized_label = re.sub(r"[^a-z0-9]+", " ", row["label"].casefold()).strip()
        if normalized_label in timestamp_labels and row["value"].strip():
            candidates.append(row["value"].strip())
    return latest_dashboard_timestamp(candidates)


def _normalize_histogram_annotation_rows(rows: Any) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        label = str(row.get("label") or row.get("kind") or "").strip()
        text = str(row.get("text") or "").strip()
        if not label and not text:
            continue
        normalized.append(
            {
                "label": label or "Annotation",
                "value": text or _format_display_value(row.get("x")),
            }
        )
    return normalized


def _normalize_histogram_specification_lines(rows: Any) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        enabled = bool(row.get("enabled", row.get("value") is not None))
        if not enabled:
            continue
        label = str(row.get("label") or row.get("id") or "Spec line").strip()
        normalized.append({"label": label, "value": _format_display_value(row.get("value"))})
    return normalized


def _resolve_histogram_overlay_label(row: Any, *, index: int) -> str:
    if not isinstance(row, dict):
        return ""
    kind = str(row.get("kind") or "").strip().lower()
    explicit_label = str(row.get("label") or "").strip()
    if explicit_label:
        return explicit_label
    if kind == "curve_note":
        return str(row.get("label") or "Overlay note").strip()
    if row.get("fill_to_baseline"):
        return "Tail shading"
    if row.get("dash"):
        return "KDE reference (dashed)"
    if kind == "curve":
        return "Selected model curve" if index == 1 else f"Curve overlay {index}"
    return kind.replace("_", " ").strip().title() or f"Overlay {index}"


def _format_display_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        if math.isclose(value, round(value), rel_tol=0.0, abs_tol=1e-9):
            return str(int(round(value)))
        return f"{value:.4f}".rstrip("0").rstrip(".")
    if isinstance(value, (list, tuple)):
        return ", ".join(_format_display_value(item) for item in value if _format_display_value(item))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _coerce_finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _coerce_finite_float_list(values: Any) -> list[float]:
    return _finite_float_list(values)


def _infer_decimal_places(values: list[float], *, max_decimals: int = 6) -> int:
    if not values:
        return 0
    for decimals in range(max_decimals + 1):
        tolerance = max(1e-12, 10.0 ** (-(decimals + 3)))
        if all(math.isclose(value, round(value, decimals), rel_tol=0.0, abs_tol=tolerance) for value in values):
            return decimals
    return max_decimals


def _plotly_fixed_format(decimals: int) -> str:
    precision = max(0, min(int(decimals), 8))
    return ".0f" if precision == 0 else f".{precision}f"


def _legend_line_x_values(category_labels: list[str]) -> list[Any]:
    if category_labels:
        return [0.5, len(category_labels) + 0.5]
    return [None, None]


def _mean_precision_from_values(values: list[float], *, max_precision: int = 8) -> int:
    decimals = _infer_decimal_places(values) if values else None
    cap = max(0, int(max_precision))
    return min(4, cap) if decimals is None else max(0, min(decimals + 1, cap))


def _mean_precision_from_payload(payload: dict[str, Any]) -> int:
    chart_type = str(payload.get("type") or "").strip().casefold()
    values: list[float] = []
    if chart_type in {"distribution", "iqr"}:
        for series in _payload_distribution_series(payload):
            values.extend(_coerce_finite_float_list(series))
    else:
        values.extend(_coerce_finite_float_list(payload.get("values")))
    return _mean_precision_from_values(values, max_precision=4 if chart_type == "histogram" else 8)


def _resolve_limit_values(payload: dict[str, Any]) -> dict[str, Any]:
    limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    return {
        "lsl": limits.get("lsl", payload.get("lsl")),
        "nominal": limits.get("nominal", payload.get("nominal")),
        "usl": limits.get("usl", payload.get("usl")),
    }


def _coerce_xy_points(x_values: Any, y_values: Any, *, labels: Any = None) -> list[tuple[float, float, str]]:
    points: list[tuple[float, float, str]] = []
    raw_labels = _coerce_string_list(labels)
    for index, (x_value, y_value) in enumerate(
        zip(_coerce_finite_float_list(x_values), _coerce_finite_float_list(y_values))
    ):
        label = ""
        if index < len(raw_labels) and raw_labels[index] is not None:
            label = str(raw_labels[index])
        points.append((x_value, y_value, label))
    return points


def _resolve_plotly_histogram_bin_count(values: list[float], *, preferred: Any = None) -> int:
    binning = resolve_histogram_bin_count(values)
    resolved_count = int(binning.get("bin_count") or 0)
    if resolved_count > 0:
        return resolved_count
    preferred_count = int(preferred or 0) if _coerce_finite_float(preferred) is not None else 0
    return max(1, preferred_count)


def _resolve_plotly_histogram_bins(
    values: list[float],
    *,
    preferred: Any = None,
) -> dict[str, float]:
    if not values:
        return {}

    minimum = min(values)
    maximum = max(values)
    if math.isclose(minimum, maximum, rel_tol=1e-9, abs_tol=1e-9):
        padding = max(abs(minimum) * 0.01, 0.5)
        minimum -= padding
        maximum += padding

    bin_count = _resolve_plotly_histogram_bin_count(values, preferred=preferred)
    bin_size = (maximum - minimum) / max(bin_count, 1)
    if not math.isfinite(bin_size) or bin_size <= 0:
        bin_size = 1.0

    return {
        "start": minimum,
        "end": maximum,
        "size": bin_size,
    }


def _plotly_histogram_probability_max(values: list[float], bins: dict[str, Any]) -> float | None:
    if not values:
        return None
    start = _coerce_finite_float(bins.get("start"))
    end = _coerce_finite_float(bins.get("end"))
    size = _coerce_finite_float(bins.get("size"))
    if start is None or end is None or size is None or size <= 0 or end <= start:
        return None
    bin_count = max(1, int(math.ceil((end - start) / size)))
    counts = [0] * bin_count
    for value in values:
        if value < start or value > end:
            continue
        index = min(bin_count - 1, max(0, int((value - start) / size)))
        counts[index] += 1
    if not counts:
        return None
    return float(max(counts) / max(len(values), 1))


def _apply_plotly_histogram_y_range(layout: dict[str, Any], max_height: float | None) -> None:
    if max_height is None or not math.isfinite(float(max_height)) or max_height <= 0:
        return
    yaxis = layout.setdefault("yaxis", {})
    if isinstance(yaxis, dict):
        yaxis["range"] = [0.0, max(float(max_height) * 1.08, 1e-9)]


def _build_plotly_base_layout(*, title: str, x_label: str, y_label: str, theme: str = "light") -> dict[str, Any]:
    tokens = _build_plotly_theme_tokens(theme)
    return {
        "title": {"text": str(title or ""), "font": {"size": 18}},
        "font": {"family": 'Aptos, "Segoe UI", "Helvetica Neue", sans-serif', "color": tokens["text"]},
        "paper_bgcolor": tokens["paper_bg"],
        "plot_bgcolor": tokens["plot_bg"],
        "colorway": list(tokens["colorway"]),
        "dragmode": "zoom",
        "margin": {"l": 56, "r": 24, "t": 58, "b": 56},
        "hoverlabel": {"bgcolor": tokens["hover_bg"], "font": {"color": tokens["hover_text"]}},
        "xaxis": {
            "title": {"text": str(x_label or "")},
            "gridcolor": tokens["grid"],
            "zerolinecolor": tokens["zero"],
            "linecolor": tokens["axis"],
        },
        "yaxis": {
            "title": {"text": str(y_label or "")},
            "gridcolor": tokens["grid"],
            "zerolinecolor": tokens["zero"],
            "linecolor": tokens["axis"],
        },
        "legend": {
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "left",
            "x": 0.0,
            "bgcolor": tokens["legend_bg"],
            "bordercolor": tokens["legend_border"],
            "borderwidth": 1,
        },
    }


def _build_plotly_config() -> dict[str, Any]:
    return {
        "responsive": True,
        "scrollZoom": False,
        "displaylogo": False,
        "modeBarButtonsToRemove": list(_PLOTLY_MODEBAR_REMOVE),
    }


def _plotly_theme_color_remap(tokens: dict[str, Any]) -> dict[str, Any]:
    colorway = tokens.get("colorway") if isinstance(tokens.get("colorway"), list) else []
    return {
        "#245a5a": tokens.get("mean_line"),
        "#d66e2f": tokens.get("trend_marker"),
        "#476f95": colorway[2] if len(colorway) > 2 else "#476f95",
        "#7a8f3d": colorway[3] if len(colorway) > 3 else "#7a8f3d",
        "#b2503c": colorway[4] if len(colorway) > 4 else "#b2503c",
        "#6a5f85": colorway[5] if len(colorway) > 5 else "#6a5f85",
        "#b45309": tokens.get("reference_limit"),
        "#0f766e": tokens.get("reference_nominal"),
        "#162330": tokens.get("text"),
        "#ffffff": tokens.get("bar_outline"),
    }


def _remap_plotly_theme_color(value: Any, color_remap: dict[str, Any]) -> Any:
    if not isinstance(value, str):
        return value
    return color_remap.get(value.strip().lower(), value)


def _retint_plotly_trace_for_theme(trace: Any, color_remap: dict[str, Any]) -> Any:
    if not isinstance(trace, dict):
        return trace

    next_trace = dict(trace)
    meta = next_trace.get("meta") if isinstance(next_trace.get("meta"), dict) else {}
    preserve_color = bool(meta.get("dashboard_visual_preserve_color"))
    line = next_trace.get("line")
    if isinstance(line, dict):
        next_trace["line"] = {
            **line,
            "color": line.get("color")
            if preserve_color
            else _remap_plotly_theme_color(line.get("color"), color_remap),
        }

    marker = next_trace.get("marker")
    if isinstance(marker, dict):
        next_marker = dict(marker)
        if isinstance(next_marker.get("color"), str) and not preserve_color:
            next_marker["color"] = _remap_plotly_theme_color(next_marker.get("color"), color_remap)
        marker_line = next_marker.get("line")
        if isinstance(marker_line, dict):
            next_marker["line"] = {
                **marker_line,
                "color": marker_line.get("color")
                if preserve_color
                else _remap_plotly_theme_color(marker_line.get("color"), color_remap),
            }
        next_trace["marker"] = next_marker

    if isinstance(next_trace.get("fillcolor"), str) and not preserve_color:
        next_trace["fillcolor"] = _remap_plotly_theme_color(next_trace.get("fillcolor"), color_remap)
    return next_trace


def _derive_plotly_spec_theme(spec: dict[str, Any], *, theme: str) -> dict[str, Any]:
    """Create an alternate themed spec without rebuilding chart data arrays."""

    themed_spec = copy.deepcopy(spec)
    if not isinstance(themed_spec, dict):
        return {}
    layout = themed_spec.get("layout")
    if not isinstance(layout, dict):
        layout = {}
    tokens = _build_plotly_theme_tokens(theme)
    color_remap = _plotly_theme_color_remap(tokens)

    layout["paper_bgcolor"] = tokens["paper_bg"]
    layout["plot_bgcolor"] = tokens["plot_bg"]
    layout_meta = layout.get("meta") if isinstance(layout.get("meta"), dict) else {}
    if not bool(layout_meta.get("dashboard_visual_preserve_colorway")):
        layout["colorway"] = list(tokens["colorway"])
    layout["font"] = {**(layout.get("font") if isinstance(layout.get("font"), dict) else {}), "color": tokens["text"]}
    title = layout.get("title")
    if isinstance(title, dict):
        title_font = title.get("font") if isinstance(title.get("font"), dict) else {}
        layout["title"] = {**title, "font": {**title_font, "color": tokens["text"]}}
    hoverlabel = layout.get("hoverlabel") if isinstance(layout.get("hoverlabel"), dict) else {}
    hover_font = hoverlabel.get("font") if isinstance(hoverlabel.get("font"), dict) else {}
    layout["hoverlabel"] = {
        **hoverlabel,
        "bgcolor": tokens["hover_bg"],
        "font": {**hover_font, "color": tokens["hover_text"]},
    }
    legend = layout.get("legend") if isinstance(layout.get("legend"), dict) else {}
    legend_font = legend.get("font") if isinstance(legend.get("font"), dict) else {}
    layout["legend"] = {
        **legend,
        "bgcolor": tokens["legend_bg"],
        "bordercolor": tokens["legend_border"],
        "font": {**legend_font, "color": tokens["text"]},
    }

    for axis_key, axis in list(layout.items()):
        if not (
            isinstance(axis_key, str)
            and (axis_key.startswith("xaxis") or axis_key.startswith("yaxis"))
            and isinstance(axis, dict)
        ):
            continue
        axis_title = axis.get("title") if isinstance(axis.get("title"), dict) else {}
        axis_title_font = axis_title.get("font") if isinstance(axis_title.get("font"), dict) else {}
        layout[axis_key] = {
            **axis,
            "gridcolor": tokens["grid"],
            "zerolinecolor": tokens["zero"],
            "linecolor": tokens["axis"],
            "color": tokens["text"],
            "title": {**axis_title, "font": {**axis_title_font, "color": tokens["text"]}},
        }

    annotations = layout.get("annotations")
    if isinstance(annotations, list):
        themed_annotations = []
        for annotation in annotations:
            if not isinstance(annotation, dict):
                themed_annotations.append(annotation)
                continue
            font = annotation.get("font") if isinstance(annotation.get("font"), dict) else {}
            themed_annotations.append(
                {
                    **annotation,
                    "font": {
                        **font,
                        "color": _remap_plotly_theme_color(
                            font.get("color", tokens["text"]),
                            color_remap,
                        ),
                    },
                }
            )
        layout["annotations"] = themed_annotations

    shapes = layout.get("shapes")
    if isinstance(shapes, list):
        themed_shapes = []
        for shape in shapes:
            if not isinstance(shape, dict) or not isinstance(shape.get("line"), dict):
                themed_shapes.append(shape)
                continue
            line = shape["line"]
            themed_shapes.append(
                {
                    **shape,
                    "line": {
                        **line,
                        "color": _remap_plotly_theme_color(line.get("color"), color_remap),
                    },
                }
            )
        layout["shapes"] = themed_shapes

    data = themed_spec.get("data")
    if isinstance(data, list):
        themed_spec["data"] = [_retint_plotly_trace_for_theme(trace, color_remap) for trace in data]
    themed_spec["layout"] = layout
    return themed_spec


def _build_vertical_reference_shapes(
    *,
    nominal: Any = None,
    lsl: Any = None,
    usl: Any = None,
    theme: str = "light",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tokens = _build_plotly_theme_tokens(theme)
    shapes: list[dict[str, Any]] = []
    annotations: list[dict[str, Any]] = []
    for label, value, color, dash in (
        ("LSL", lsl, tokens["reference_limit"], "dash"),
        ("Nominal", nominal, tokens["reference_nominal"], "dot"),
        ("USL", usl, tokens["reference_limit"], "dash"),
    ):
        numeric = _coerce_finite_float(value)
        if numeric is None:
            continue
        shapes.append(
            {
                "type": "line",
                "xref": "x",
                "yref": "paper",
                "x0": numeric,
                "x1": numeric,
                "y0": 0,
                "y1": 1,
                "line": {"color": color, "width": 2, "dash": dash},
            }
        )
        annotations.append(
            {
                "xref": "x",
                "yref": "paper",
                "x": numeric,
                "y": 1.02,
                "text": f"{label}={_format_metrology_legend_value(label, numeric)}",
                "showarrow": False,
                "font": {"size": 11, "color": color},
                "bgcolor": "#ffffff",
                "bordercolor": "#cbd5e1",
                "borderwidth": 1,
                "borderpad": 3,
                "opacity": 1.0,
            }
        )
    return shapes, annotations


def _build_horizontal_reference_shapes(
    *,
    nominal: Any = None,
    lsl: Any = None,
    usl: Any = None,
    theme: str = "light",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tokens = _build_plotly_theme_tokens(theme)
    shapes: list[dict[str, Any]] = []
    annotations: list[dict[str, Any]] = []
    for label, value, color, dash in (
        ("LSL", lsl, tokens["reference_limit"], "dash"),
        ("Nominal", nominal, tokens["reference_nominal"], "dot"),
        ("USL", usl, tokens["reference_limit"], "dash"),
    ):
        numeric = _coerce_finite_float(value)
        if numeric is None:
            continue
        shapes.append(
            {
                "type": "line",
                "xref": "paper",
                "yref": "y",
                "x0": 0,
                "x1": 1,
                "y0": numeric,
                "y1": numeric,
                "line": {"color": color, "width": 2, "dash": dash},
            }
        )
        annotations.append(
            {
                "xref": "paper",
                "yref": "y",
                "x": 1.0,
                "y": numeric,
                "xanchor": "right",
                "yanchor": "top",
                "yshift": -4,
                "text": f"{label}={_format_metrology_legend_value(label, numeric)}",
                "showarrow": False,
                "font": {"size": 11, "color": color},
                "bgcolor": "#ffffff",
                "bordercolor": "#cbd5e1",
                "borderwidth": 1,
                "borderpad": 3,
                "opacity": 1.0,
            }
        )
    return shapes, annotations


def _finite_axis_range_from_mapping(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, dict):
        return None
    minimum = _coerce_finite_float(value.get("min"))
    maximum = _coerce_finite_float(value.get("max"))
    if minimum is None or maximum is None or minimum >= maximum:
        return None
    return minimum, maximum


def _horizontal_reference_x_values(
    layout: dict[str, Any],
    x_values: list[float],
    *,
    payload: dict[str, Any] | None = None,
) -> list[float]:
    xaxis = layout.get("xaxis") if isinstance(layout.get("xaxis"), dict) else {}
    axis_range = xaxis.get("range") if isinstance(xaxis, dict) else None
    if isinstance(axis_range, list | tuple) and len(axis_range) >= 2:
        start = _coerce_finite_float(axis_range[0])
        end = _coerce_finite_float(axis_range[1])
        if start is not None and end is not None and start < end:
            return [start, end]

    if isinstance(payload, dict):
        explicit_range = _finite_axis_range_from_mapping(payload.get("x_domain"))
        if explicit_range is None:
            explicit_range = _finite_axis_range_from_mapping(payload.get("x_limits"))
        if explicit_range is not None:
            return [explicit_range[0], explicit_range[1]]

    finite_x = [float(value) for value in x_values if math.isfinite(float(value))]
    if not finite_x:
        return [0.0, 1.0]
    minimum = min(finite_x)
    maximum = max(finite_x)
    if math.isclose(minimum, maximum):
        return [minimum - 0.5, maximum + 0.5]
    return [minimum, maximum]


def _build_horizontal_reference_traces(
    *,
    x_values: list[float],
    reference_values: list[tuple[str, Any, str, str]],
    theme: str,
    mean_precision: int | None = None,
) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    seen: set[str] = set()
    for label, raw_value, color, dash in reference_values:
        numeric = _coerce_finite_float(raw_value)
        if numeric is None:
            continue
        formatted = _format_metrology_legend_value(label, numeric, mean_precision=mean_precision)
        name = f"{label}={formatted}"
        if name in seen:
            continue
        seen.add(name)
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": name,
                "x": list(x_values),
                "y": [numeric, numeric],
                "line": {"color": color, "width": 2, "dash": dash},
                "hovertemplate": f"{name}<extra></extra>",
                "showlegend": True,
            }
        )
    return traces


def _apply_plotly_categorical_axis(layout: dict[str, Any], axis_key: str, axis_layout: dict[str, Any] | None) -> None:
    if not isinstance(axis_layout, dict):
        return

    tick_values = _coerce_finite_float_list(axis_layout.get("display_positions"))
    tick_labels = [str(item) for item in (axis_layout.get("display_labels") or [])]
    axis = layout.setdefault(axis_key, {})
    if tick_values and len(tick_values) == len(tick_labels):
        axis.update({"tickmode": "array", "tickvals": tick_values, "ticktext": tick_labels})

    rotation = int(axis_layout.get("rotation") or 0)
    if rotation:
        axis["tickangle"] = -rotation


def _apply_plotly_sample_label_axis(
    layout: dict[str, Any],
    axis_key: str,
    positions: list[float],
    labels: list[str],
    axis_layout: dict[str, Any] | None,
) -> None:
    _apply_plotly_categorical_axis(layout, axis_key, axis_layout)

    axis = layout.setdefault(axis_key, {})
    if axis.get("tickmode") == "array":
        return

    tick_values: list[float] = []
    tick_labels: list[str] = []
    seen_positions: set[float] = set()
    for position, label in zip(positions, labels, strict=False):
        numeric = _coerce_finite_float(position)
        text = str(label or "").strip()
        if numeric is None or not text or numeric in seen_positions:
            continue
        seen_positions.add(numeric)
        tick_values.append(float(numeric))
        tick_labels.append(text)

    if tick_values and len(tick_values) == len(tick_labels):
        thinned_values, thinned_labels = _thin_plotly_tick_labels(
            tick_values,
            tick_labels,
            max_ticks=24,
        )
        axis.update({"tickmode": "array", "tickvals": thinned_values, "ticktext": thinned_labels})


def _thin_plotly_tick_labels(
    tick_values: list[float],
    tick_labels: list[str],
    *,
    max_ticks: int,
) -> tuple[list[float], list[str]]:
    if len(tick_values) <= max_ticks or len(tick_values) != len(tick_labels):
        return tick_values, tick_labels

    stride = max(1, math.ceil(len(tick_values) / max_ticks))
    selected_indexes = list(range(0, len(tick_values), stride))
    if selected_indexes[-1] != len(tick_values) - 1:
        selected_indexes.append(len(tick_values) - 1)
    selected_indexes = sorted(set(selected_indexes))
    return (
        [tick_values[index] for index in selected_indexes],
        [tick_labels[index] for index in selected_indexes],
    )


def _apply_plotly_histogram_axis_readability(layout: dict[str, Any]) -> None:
    xaxis = layout.setdefault("xaxis", {})
    xaxis["tickformat"] = ".4~g"
    xaxis["tickfont"] = {"size": 10}
    xaxis["tickangle"] = -30
    xaxis["automargin"] = True
    title = xaxis.get("title")
    if isinstance(title, dict):
        title["standoff"] = max(int(title.get("standoff") or 0), 20)
    else:
        xaxis["title"] = {"text": str(title or "Measurement"), "standoff": 20}
    margin = layout.setdefault("margin", {})
    margin["b"] = max(int(margin.get("b") or 0), 92)


def _build_plotly_histogram_spec(payload: dict[str, Any], *, title: str, theme: str = "light") -> dict[str, Any]:
    values = _coerce_finite_float_list(payload.get("values"))
    if not values:
        return {}
    tokens = _build_plotly_theme_tokens(theme)

    limits = _resolve_limit_values(payload)
    lsl = limits.get("lsl")
    usl = limits.get("usl")
    mean_precision = _mean_precision_from_values(values, max_precision=4)
    mean_value = _coerce_finite_float(((payload.get("summary") or {}).get("mean") if isinstance(payload.get("summary"), dict) else None))
    if mean_value is None and values:
        mean_value = float(sum(values) / len(values))
    bins = _resolve_plotly_histogram_bins(
        values,
        preferred=payload.get("bin_count"),
    )

    layout = _build_plotly_base_layout(
        title=title,
        x_label=str(((payload.get("style") or {}).get("axis_label_x") if isinstance(payload.get("style"), dict) else "") or "Measurement"),
        y_label=str(((payload.get("style") or {}).get("axis_label_y") if isinstance(payload.get("style"), dict) else "") or "Frequency (%)"),
        theme=theme,
    )
    layout["yaxis"]["tickformat"] = ".0%"
    _apply_plotly_histogram_axis_readability(layout)
    histogram_max_height = _plotly_histogram_probability_max(values, bins)
    _apply_plotly_histogram_y_range(layout, histogram_max_height)
    x_view = payload.get("x_view") if isinstance(payload.get("x_view"), dict) else {}
    x_min = _coerce_finite_float(x_view.get("min"))
    x_max = _coerce_finite_float(x_view.get("max"))
    if x_min is not None and x_max is not None and x_min < x_max:
        layout["xaxis"]["range"] = [x_min, x_max]
    layout["bargap"] = 0.04

    traces: list[dict[str, Any]] = [
        {
            "type": "histogram",
            "name": "Frequency",
            "x": values,
            "histnorm": "probability",
            "xbins": bins,
            "bingroup": f"hist-{_slugify(title)[:40]}",
            "marker": {"color": tokens["colorway"][0], "line": {"color": tokens["bar_outline"], "width": 1}},
            "opacity": 0.86,
            "hovertemplate": "Measurement=%{x}<br>Frequency=%{y:.2%}<extra></extra>",
        }
    ]
    traces.extend(
        _build_histogram_reference_legend_traces(
            payload=payload,
            lsl=lsl,
            usl=usl,
            mean_value=mean_value,
            theme=theme,
            mean_precision=mean_precision,
            line_height=histogram_max_height,
        )
    )
    traces.extend(
        _build_histogram_overlay_traces(
            payload=payload,
            theme=theme,
        )
    )

    return {
        "data": traces,
        "layout": layout,
        "config": _build_plotly_config(),
    }


def _apply_histogram_annotation_contrast(annotations: list[dict[str, Any]]) -> None:
    for annotation in annotations:
        if isinstance(annotation, dict):
            annotation["bgcolor"] = "#ffffff"
            annotation["bordercolor"] = annotation.get("bordercolor") or "#cbd5e1"
            annotation["borderwidth"] = max(int(annotation.get("borderwidth") or 0), 1)
            annotation["borderpad"] = max(int(annotation.get("borderpad") or 0), 3)
            annotation["opacity"] = 1.0


def _histogram_annotation_positions(annotations: list[dict[str, Any]]) -> list[tuple[dict[str, Any], float]]:
    positions: list[tuple[dict[str, Any], float]] = []
    for annotation in annotations:
        if not isinstance(annotation, dict):
            continue
        if str(annotation.get("xref") or "").strip().casefold() != "x":
            continue
        if str(annotation.get("yref") or "").strip().casefold() != "paper":
            continue
        x_value = _coerce_finite_float(annotation.get("x"))
        if x_value is None:
            continue
        positions.append((annotation, x_value))
    return positions


def _stagger_histogram_annotations(
    layout: dict[str, Any],
    annotations: list[tuple[dict[str, Any], float]],
    *,
    bin_width: float | None = None,
) -> None:
    if len(annotations) <= 1:
        return
    sorted_annotations = sorted(
        annotations,
        key=lambda item: (item[1], str(item[0].get("text") or "")),
    )
    x_values = [x_value for _annotation, x_value in sorted_annotations]
    span = max(x_values) - min(x_values)
    threshold = 0.0
    if bin_width is not None and math.isfinite(bin_width) and bin_width > 0:
        threshold = max(threshold, bin_width * 0.75)
    if span > 0:
        threshold = max(threshold, span * 0.03)
    threshold = max(threshold, 1e-9)

    clusters: list[list[tuple[dict[str, Any], float]]] = []
    for item in sorted_annotations:
        if not clusters or abs(item[1] - clusters[-1][-1][1]) > threshold:
            clusters.append([item])
        else:
            clusters[-1].append(item)

    max_y = 1.08
    for cluster in clusters:
        if len(cluster) <= 1:
            cluster[0][0]["y"] = 1.08
            continue
        for offset, (annotation, _x_value) in enumerate(cluster):
            y_value = 1.08 + (offset * 0.08)
            annotation["y"] = y_value
            max_y = max(max_y, y_value)

    if max_y > 1.08:
        margin = layout.setdefault("margin", {})
        if isinstance(margin, dict):
            extra_steps = int(round((max_y - 1.08) / 0.08))
            margin["t"] = max(int(margin.get("t") or 0), 78 + extra_steps * 22)


def _build_histogram_reference_legend_traces(
    *,
    payload: dict[str, Any],
    lsl: Any,
    usl: Any,
    mean_value: float | None,
    theme: str,
    mean_precision: int | None = None,
    line_height: float | None = None,
) -> list[dict[str, Any]]:
    tokens = _build_plotly_theme_tokens(theme)
    reference_values = _collect_histogram_reference_values(payload, lsl=lsl, usl=usl, mean_value=mean_value)
    height = float(line_height) if line_height is not None and math.isfinite(float(line_height)) else 0.0
    traces: list[dict[str, Any]] = []
    for label, numeric, color, dash in (
        ("Min", reference_values.get("min"), tokens["reference_nominal"], "dot"),
        ("Q1", reference_values.get("q1"), tokens["reference_nominal"], "dot"),
        ("Median", reference_values.get("median"), tokens["reference_nominal"], "dot"),
        ("Mean", reference_values.get("mean"), tokens["mean_line"], "dashdot"),
        ("Q3", reference_values.get("q3"), tokens["reference_nominal"], "dot"),
        ("Max", reference_values.get("max"), tokens["reference_nominal"], "dot"),
        ("LSL", reference_values.get("lsl"), tokens["reference_limit"], "dash"),
        ("Nominal", reference_values.get("nominal"), tokens["reference_nominal"], "solid"),
        ("USL", reference_values.get("usl"), tokens["reference_limit"], "dash"),
    ):
        if numeric is None:
            continue
        formatted = _format_metrology_legend_value(label, numeric, mean_precision=mean_precision)
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": f"{label}={formatted}",
                "x": [numeric, numeric],
                "y": [0.0, height],
                "line": {"color": color, "width": 2, "dash": dash},
                "hovertemplate": f"{label}={formatted}<extra></extra>",
                "showlegend": True,
            }
        )
        if label not in {"Mean", "LSL", "Nominal", "USL"}:
            traces[-1]["visible"] = "legendonly"
    return traces


def _build_histogram_overlay_traces(
    *,
    payload: dict[str, Any],
    theme: str,
) -> list[dict[str, Any]]:
    tokens = _build_plotly_theme_tokens(theme)
    rows = _histogram_modeled_overlay_rows(payload)
    traces: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        kind = str(row.get("kind") or "").strip().casefold()
        if kind and kind != "curve":
            continue
        points = _histogram_overlay_points(row)
        if len(points) < 2:
            continue
        label = _histogram_overlay_row_label(row, index=index)
        dash = row.get("dash") if isinstance(row.get("dash"), (list, tuple)) else []
        trace: dict[str, Any] = {
            "type": "scatter",
            "mode": "lines",
            "name": label,
            "x": [x_value for x_value, _y_value in points],
            "y": [y_value for _x_value, y_value in points],
            "line": {
                "color": str(row.get("color") or tokens["mean_line"]),
                "width": float(row.get("linewidth") or row.get("stroke_width") or 1.5),
                "dash": _plotly_dash_name(dash),
            },
            "opacity": float(row.get("alpha") if _coerce_finite_float(row.get("alpha")) is not None else 1.0),
            "hovertemplate": f"{label}<br>x=%{{x}}<br>frequency=%{{y:.2%}}<extra></extra>",
            "showlegend": True,
        }
        if row.get("fill_to_baseline"):
            trace["fill"] = "tozeroy"
            trace["fillcolor"] = str(row.get("fill_color") or row.get("color") or tokens["reference_limit"])
        traces.append(trace)
    return traces


def _histogram_modeled_overlay_rows(payload: dict[str, Any]) -> list[Any]:
    visual_metadata = payload.get("visual_metadata") if isinstance(payload.get("visual_metadata"), dict) else {}
    modeled_overlays = (
        visual_metadata.get("modeled_overlays")
        if isinstance(visual_metadata.get("modeled_overlays"), dict)
        else {}
    )
    rows = modeled_overlays.get("rows") if isinstance(modeled_overlays, dict) else None
    if isinstance(rows, list):
        return rows
    rows = payload.get("modeled_overlay_rows")
    return rows if isinstance(rows, list) else []


def _histogram_overlay_points(row: dict[str, Any]) -> list[tuple[float, float]]:
    x_values = _coerce_finite_float_list(row.get("x"))
    y_values = _coerce_finite_float_list(row.get("plotly_y"))
    if len(y_values) != len(x_values):
        y_values = _coerce_finite_float_list(row.get("y"))
    return [
        (float(x_value), max(float(y_value), 0.0))
        for x_value, y_value in zip(x_values, y_values, strict=False)
        if math.isfinite(float(x_value)) and math.isfinite(float(y_value))
    ]


def _histogram_overlay_row_label(row: dict[str, Any], *, index: int) -> str:
    explicit = str(row.get("label") or row.get("text") or "").strip()
    if explicit:
        return explicit
    if row.get("fill_to_baseline"):
        return "Tail shading"
    dash = row.get("dash")
    if isinstance(dash, (list, tuple)) and dash:
        return "KDE reference"
    return "Selected model curve" if index == 1 else f"Model curve {index}"


def _plotly_dash_name(dash: Any) -> str:
    if not isinstance(dash, (list, tuple)) or not dash:
        return "solid"
    if len(dash) >= 2:
        first = _coerce_finite_float(dash[0])
        second = _coerce_finite_float(dash[1])
        if first is not None and second is not None:
            if first <= second:
                return "dash"
            return "longdash"
    return "dash"


def _collect_histogram_reference_values(
    payload: dict[str, Any],
    *,
    lsl: Any,
    usl: Any,
    mean_value: float | None,
) -> dict[str, float | None]:
    resolved = {
        "lsl": _coerce_finite_float(lsl),
        "usl": _coerce_finite_float(usl),
        "nominal": None,
        "mean": _coerce_finite_float(mean_value),
        "median": None,
        "q1": None,
        "q3": None,
        "min": None,
        "max": None,
    }
    limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    resolved["nominal"] = _coerce_finite_float(limits.get("nominal", payload.get("nominal")))

    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    resolved["median"] = _coerce_finite_float(summary.get("median"))
    resolved["q1"] = _coerce_finite_float(summary.get("q1"))
    resolved["q3"] = _coerce_finite_float(summary.get("q3"))

    visual_metadata = payload.get("visual_metadata") if isinstance(payload.get("visual_metadata"), dict) else {}
    summary_stats_table = (
        visual_metadata.get("summary_stats_table")
        if isinstance(visual_metadata.get("summary_stats_table"), dict)
        else {}
    )
    for row in summary_stats_table.get("rows") or []:
        label: str
        value: Any
        if isinstance(row, dict):
            label = str(row.get("label") or "").strip().lower()
            value = row.get("value")
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            label = str(row[0] or "").strip().lower()
            value = row[1]
        else:
            continue
        numeric = _coerce_finite_float(value)
        if numeric is None:
            continue
        if label == "median" and resolved["median"] is None:
            resolved["median"] = numeric
        elif label in {"q1", "quartile 1", "first quartile"} and resolved["q1"] is None:
            resolved["q1"] = numeric
        elif label in {"q3", "quartile 3", "third quartile"} and resolved["q3"] is None:
            resolved["q3"] = numeric

    values = sorted(_coerce_finite_float_list(payload.get("values")))
    if values:
        resolved["min"] = min(values)
        resolved["max"] = max(values)
        if resolved["median"] is None:
            resolved["median"] = _percentile_sorted(values, 0.5)
        if resolved["q1"] is None:
            resolved["q1"] = _percentile_sorted(values, 0.25)
        if resolved["q3"] is None:
            resolved["q3"] = _percentile_sorted(values, 0.75)

    return resolved


def _percentile_sorted(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return float(values[0])
    position = max(0.0, min(1.0, float(fraction))) * (len(values) - 1)
    lower_index = int(math.floor(position))
    upper_index = int(math.ceil(position))
    if lower_index == upper_index:
        return float(values[lower_index])
    weight = position - lower_index
    return float(values[lower_index] * (1.0 - weight) + values[upper_index] * weight)


def _build_plotly_distribution_spec(payload: dict[str, Any], *, title: str, theme: str = "light") -> dict[str, Any]:
    render_mode = str(payload.get("render_mode") or "violin").strip().lower()
    tokens = _build_plotly_theme_tokens(theme)
    limits = _resolve_limit_values(payload)
    lsl = limits.get("lsl")
    usl = limits.get("usl")
    nominal = limits.get("nominal")

    if render_mode == "scatter":
        points = _coerce_xy_points(
            payload.get("x_values"),
            payload.get("y_values"),
            labels=payload.get("labels"),
        )
        if not points:
            return {}
        x_values = [point[0] for point in points]
        y_values = [point[1] for point in points]
        point_labels = [point[2] or _format_display_value(point[0]) for point in points]
        y_decimal_places = _infer_decimal_places(y_values)
        y_tick_format = _plotly_fixed_format(y_decimal_places)
        layout = _build_plotly_base_layout(
            title=title,
            x_label=str(payload.get("x_label") or "Sample number"),
            y_label=str(payload.get("y_label") or "Measurement"),
            theme=theme,
        )
        layout["xaxis"]["tickformat"] = ".0f"
        layout["yaxis"]["tickformat"] = y_tick_format
        _apply_plotly_categorical_axis(
            layout,
            "xaxis",
            payload.get("layout") if isinstance(payload.get("layout"), dict) else None,
        )
        _apply_plotly_sample_label_axis(
            layout,
            "xaxis",
            x_values,
            point_labels,
            payload.get("layout") if isinstance(payload.get("layout"), dict) else None,
        )
        x_domain = _finite_axis_range_from_mapping(payload.get("x_domain"))
        if x_domain is not None:
            layout["xaxis"]["range"] = [x_domain[0], x_domain[1]]
        y_limits = payload.get("y_limits") if isinstance(payload.get("y_limits"), dict) else {}
        y_min = _coerce_finite_float(y_limits.get("min"))
        y_max = _coerce_finite_float(y_limits.get("max"))
        if y_min is not None and y_max is not None and y_min < y_max:
            layout["yaxis"]["range"] = [y_min, y_max]
        x_hover_label = str(payload.get("x_label") or "Sample number")
        y_hover_label = str(payload.get("y_label") or "Measurement")
        mean_line = payload.get("mean_line") if isinstance(payload.get("mean_line"), dict) else {}
        mean_value = _coerce_finite_float(mean_line.get("value"))
        reference_x = _horizontal_reference_x_values(layout, x_values, payload=payload)
        reference_traces = _build_horizontal_reference_traces(
            x_values=reference_x,
            reference_values=[
                ("LSL", lsl, tokens["reference_limit"], "dash"),
                ("Nominal", nominal, tokens["reference_nominal"], "solid"),
                ("USL", usl, tokens["reference_limit"], "dash"),
                ("Mean", mean_value, tokens["mean_line"], "dashdot"),
            ],
            theme=theme,
            mean_precision=_mean_precision_from_values(y_values),
        )
        return {
            "data": [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "name": "Measurements",
                    "x": x_values,
                    "y": y_values,
                    "ids": [str(label) for label in point_labels],
                    "customdata": point_labels,
                    "marker": {"color": tokens["colorway"][0], "size": 8, "opacity": 0.82},
                    "hovertemplate": (
                        f"{x_hover_label}=%{{customdata}}<br>"
                        f"{y_hover_label}=%{{y:{y_tick_format}}}<extra></extra>"
                    ),
                    "showlegend": True,
                }
            ]
            + reference_traces,
            "layout": layout,
            "config": _build_plotly_config(),
        }

    shared_payload = {**payload, "render_mode": "violin"}
    spec = build_distribution_iqr_plotly_spec(
        shared_payload,
        title=title,
        chart_type="distribution",
        static=False,
        theme=theme,
    )
    return spec or {}


def _build_plotly_iqr_spec(payload: dict[str, Any], *, title: str, theme: str = "light") -> dict[str, Any]:
    spec = build_distribution_iqr_plotly_spec(
        payload,
        title=title,
        chart_type="iqr",
        static=False,
        theme=theme,
    )
    return spec or {}


def _build_distribution_stat_legend_traces(
    *,
    labels: list[str],
    series_list: list[list[float]],
    limits: dict[str, Any],
    tokens: dict[str, Any],
    group_colors: dict[str, str] | None = None,
    mean_precision: int | None = None,
) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    populated_count = sum(1 for series in series_list if _coerce_finite_float_list(series))
    group_colors = group_colors or {}
    legend_x = _legend_line_x_values(labels)
    for label, series in zip(labels, series_list, strict=False):
        values = sorted(_coerce_finite_float_list(series))
        if not values:
            continue
        stat_group_label = _strip_group_count_suffix(label)
        prefix = _stat_legend_prefix(stat_group_label, populated_count=populated_count)
        stats = {
            "Min": min(values),
            "Q1": _percentile_sorted(values, 0.25),
            "Median": _percentile_sorted(values, 0.5),
            "Mean": sum(values) / len(values),
            "Q3": _percentile_sorted(values, 0.75),
            "Max": max(values),
        }
        for stat_label, value in stats.items():
            traces.append(
                _legend_only_reference_trace(
                    name=(
                        f"{prefix}{stat_label}="
                        f"{_format_metrology_legend_value(stat_label, value, mean_precision=mean_precision)}"
                    ),
                    value=value,
                    color=group_colors.get(stat_group_label, tokens["mean_line"]),
                    dash=_STAT_DASH_BY_LABEL.get(stat_label, "dot"),
                    x_values=legend_x,
                )
            )
    for label, key in (("LSL", "lsl"), ("Nominal", "nominal"), ("USL", "usl")):
        value = _coerce_finite_float(limits.get(key))
        if value is None:
            continue
        traces.append(
            _legend_only_reference_trace(
                name=f"{label}={_format_metrology_legend_value(label, value, mean_precision=mean_precision)}",
                value=value,
                color=(
                    tokens["reference_nominal"]
                    if label == "Nominal"
                    else tokens["reference_limit"]
                ),
                dash="solid" if label == "Nominal" else "dash",
                x_values=legend_x,
            )
        )
    return traces


def _format_metrology_legend_value(
    label: str,
    value: float | None,
    *,
    mean_precision: int | None = None,
) -> str:
    return _shared_format_metrology_legend_value(
        label,
        value,
        mean_precision=mean_precision,
        mean_default_precision=4,
    )


def _group_colors_from_traces(
    traces: list[dict[str, Any]],
    labels: list[str],
    tokens: dict[str, Any],
) -> dict[str, str]:
    colors = {
        _strip_group_count_suffix(label): tokens["colorway"][index % len(tokens["colorway"])]
        for index, label in enumerate(labels)
    }
    for index, trace in enumerate(traces):
        trace_type = str(trace.get("type") or "").strip().casefold()
        if trace_type not in {"violin", "box"}:
            continue
        group_label = _strip_group_count_suffix(str(trace.get("name") or ""))
        if not group_label and index < len(labels):
            group_label = _strip_group_count_suffix(labels[index])
        marker = trace.get("marker") if isinstance(trace.get("marker"), dict) else {}
        line = trace.get("line") if isinstance(trace.get("line"), dict) else {}
        color = marker.get("color") or line.get("color") or trace.get("fillcolor")
        if isinstance(color, str) and color:
            colors[group_label] = color
    return colors


def _build_plotly_trend_spec(payload: dict[str, Any], *, title: str, theme: str = "light") -> dict[str, Any]:
    points = _coerce_xy_points(
        payload.get("x_values"),
        payload.get("y_values"),
        labels=payload.get("labels"),
    )
    if not points:
        return {}
    tokens = _build_plotly_theme_tokens(theme)
    points.sort(key=lambda item: item[0])
    x_values = [point[0] for point in points]
    y_values = [point[1] for point in points]
    sample_labels = [point[2] or _format_display_value(point[0]) for point in points]
    y_decimal_places = _infer_decimal_places(y_values)
    y_tick_format = _plotly_fixed_format(y_decimal_places)
    layout = _build_plotly_base_layout(
        title=title,
        x_label=str(payload.get("x_label") or "Sample number"),
        y_label=str(payload.get("y_label") or "Measurement"),
        theme=theme,
    )
    layout["xaxis"]["tickformat"] = ".0f"
    layout["yaxis"]["tickformat"] = y_tick_format
    layout["hovermode"] = "x unified"
    limits = payload.get("limits") if isinstance(payload.get("limits"), dict) else {}
    _apply_plotly_categorical_axis(
        layout,
        "xaxis",
        payload.get("layout") if isinstance(payload.get("layout"), dict) else None,
    )
    _apply_plotly_sample_label_axis(
        layout,
        "xaxis",
        x_values,
        sample_labels,
        payload.get("layout") if isinstance(payload.get("layout"), dict) else None,
    )
    x_limits = payload.get("x_limits") if isinstance(payload.get("x_limits"), dict) else {}
    x_min = _coerce_finite_float(x_limits.get("min"))
    x_max = _coerce_finite_float(x_limits.get("max"))
    if x_min is not None and x_max is not None and x_min < x_max:
        layout["xaxis"]["range"] = [x_min, x_max]
    y_limits = payload.get("y_limits") if isinstance(payload.get("y_limits"), dict) else {}
    y_min = _coerce_finite_float(y_limits.get("min"))
    y_max = _coerce_finite_float(y_limits.get("max"))
    if y_min is not None and y_max is not None and y_min < y_max:
        layout["yaxis"]["range"] = [y_min, y_max]
    x_hover_label = str(payload.get("x_label") or "Sample number")
    y_hover_label = str(payload.get("y_label") or "Measurement")
    named_reference_values = [
        ("LSL", limits.get("lsl"), tokens["reference_limit"], "dash"),
        ("Nominal", limits.get("nominal"), tokens["reference_nominal"], "solid"),
        ("USL", limits.get("usl"), tokens["reference_limit"], "dash"),
    ]
    if not any(_coerce_finite_float(value) is not None for _label, value, _color, _dash in named_reference_values):
        named_reference_values = [
            (f"Limit {index}", limit, tokens["reference_limit"], "dash")
            for index, limit in enumerate(payload.get("horizontal_limits") or [], start=1)
        ]
    mean_line = payload.get("mean_line") if isinstance(payload.get("mean_line"), dict) else {}
    mean_value = _coerce_finite_float(mean_line.get("value"))
    if mean_value is None and y_values:
        mean_value = float(sum(y_values) / len(y_values))
    reference_x = _horizontal_reference_x_values(layout, x_values, payload=payload)
    reference_traces = _build_horizontal_reference_traces(
        x_values=reference_x,
        reference_values=[
            *named_reference_values,
            ("Mean", mean_value, tokens["mean_line"], "dashdot"),
        ],
        theme=theme,
        mean_precision=_mean_precision_from_values(y_values),
    )
    traces = [
        {
            "type": "scatter",
            "mode": "markers",
            "name": "Measurements",
            "x": x_values,
            "y": y_values,
            "ids": [str(label) for label in sample_labels],
            "customdata": sample_labels,
            "marker": {"size": 8, "color": tokens["trend_marker"]},
            "hovertemplate": (
                f"{x_hover_label}=%{{customdata}}<br>"
                f"{y_hover_label}=%{{y:{y_tick_format}}}<extra></extra>"
            ),
            "showlegend": True,
        }
    ]
    trend_trace = _build_subtle_trend_trace(x_values, y_values, theme=theme)
    if trend_trace:
        traces.append(trend_trace)
    traces.extend(reference_traces)
    return {
        "data": traces,
        "layout": layout,
        "config": _build_plotly_config(),
    }


def _build_subtle_trend_trace(
    x_values: list[float],
    y_values: list[float],
    *,
    theme: str = "light",
) -> dict[str, Any] | None:
    if len(x_values) < 2 or len(y_values) < 2 or len(x_values) != len(y_values):
        return None
    x_mean = sum(x_values) / len(x_values)
    y_mean = sum(y_values) / len(y_values)
    denominator = sum((x_value - x_mean) ** 2 for x_value in x_values)
    if denominator <= 0:
        return None
    slope = (
        sum(
            (x_value - x_mean) * (y_value - y_mean)
            for x_value, y_value in zip(x_values, y_values, strict=False)
        )
        / denominator
    )
    intercept = y_mean - slope * x_mean
    x_min = min(x_values)
    x_max = max(x_values)
    tokens = _build_plotly_theme_tokens(theme)
    return {
        "type": "scatter",
        "mode": "lines",
        "name": "Trend",
        "x": [x_min, x_max],
        "y": [slope * x_min + intercept, slope * x_max + intercept],
        "line": {"color": tokens["trend_marker"], "width": 1.1, "dash": "dash"},
        "opacity": 0.35,
        "hovertemplate": "Trend<extra></extra>",
        "showlegend": True,
    }


def _build_group_analysis_plotly_spec(
    metric_name: str,
    plot_key: str,
    chart_payload: dict[str, Any] | None,
    *,
    theme: str = "light",
) -> dict[str, Any]:
    if not isinstance(chart_payload, dict):
        return {}
    tokens = _build_plotly_theme_tokens(theme)

    groups = chart_payload.get("groups") or []
    normalized_groups = []
    all_values: list[float] = []
    for index, group in enumerate(groups, start=1):
        if not isinstance(group, dict):
            continue
        label = str(group.get("group") or f"Group {index}")
        values = _coerce_finite_float_list(group.get("values"))
        if not values:
            continue
        normalized_groups.append((label, values))
        all_values.extend(values)
    if not normalized_groups:
        return {}

    spec_limits = chart_payload.get("spec_limits") if isinstance(chart_payload.get("spec_limits"), dict) else {}
    plot_key_normalized = str(plot_key or "").strip().lower()
    if plot_key_normalized == "violin":
        payload = {
            "type": "distribution",
            "title": f"{metric_name} - Violin",
            "render_mode": "violin",
            "labels": [label for label, _values in normalized_groups],
            "series": [values for _label, values in normalized_groups],
            "x_label": "Group",
            "y_label": "Measurement",
            "limits": dict(spec_limits),
        }
        if plotstats_export_charts_enabled():
            spec = build_plotstats_dashboard_spec(
                payload,
                title=f"{metric_name} - Violin",
                theme=theme,
                static=False,
            )
            if spec:
                return normalize_distribution_stat_legend(spec, payload)
        return _build_plotly_distribution_spec(payload, title=f"{metric_name} - Violin", theme=theme)

    if plot_key_normalized == "histogram":
        if plotstats_export_charts_enabled():
            payload = {
                "type": "histogram",
                "title": f"{metric_name} - Histogram",
                "groups": [
                    {"group": label, "values": values}
                    for label, values in normalized_groups
                ],
                "limits": dict(spec_limits),
            }
            spec = build_plotstats_dashboard_spec(
                payload,
                title=f"{metric_name} - Histogram",
                theme=theme,
                static=False,
            )
            if spec:
                return spec
        layout = _build_plotly_base_layout(
            title=f"{metric_name} - Histogram",
            x_label="Measurement",
            y_label="Frequency (%)",
            theme=theme,
        )
        layout["yaxis"]["tickformat"] = ".0%"
        layout["bargap"] = 0.04
        layout["hovermode"] = "x unified"
        bins = _resolve_plotly_histogram_bins(all_values)
        histogram_max_height = max(
            (
                height
                for _label, values in normalized_groups
                if (height := _plotly_histogram_probability_max(values, bins)) is not None
            ),
            default=None,
        )
        _apply_plotly_histogram_y_range(layout, histogram_max_height)
        reference_payload = {
            "values": [],
            "limits": dict(spec_limits),
        }
        reference_traces = _build_histogram_reference_legend_traces(
            payload=reference_payload,
            lsl=spec_limits.get("lsl"),
            usl=spec_limits.get("usl"),
            mean_value=None,
            theme=theme,
            mean_precision=_mean_precision_from_values(all_values, max_precision=4),
            line_height=histogram_max_height,
        )
        line_height = (
            float(histogram_max_height)
            if histogram_max_height is not None and math.isfinite(float(histogram_max_height))
            else 0.0
        )
        group_mean_precision = _mean_precision_from_values(all_values, max_precision=4)
        for index, (label, values) in enumerate(normalized_groups, start=1):
            mean_value = float(sum(values) / len(values))
            color = tokens["colorway"][(index - 1) % len(tokens["colorway"])]
            formatted = _format_metrology_legend_value(
                "Mean",
                mean_value,
                mean_precision=group_mean_precision,
            )
            reference_traces.append(
                {
                    "type": "scatter",
                    "mode": "lines",
                    "name": f"({label}) Mean={formatted}",
                    "x": [mean_value, mean_value],
                    "y": [0.0, line_height],
                    "line": {"color": color, "width": 2, "dash": "dashdot"},
                    "hovertemplate": f"({label}) Mean={formatted}<extra></extra>",
                    "showlegend": True,
                }
            )
        return {
            "data": [
                {
                    "type": "histogram",
                    "name": label,
                    "x": values,
                    "histnorm": "probability",
                    "xbins": bins,
                    "bingroup": f"group-hist-{_slugify(metric_name)[:32]}",
                    "marker": {
                        "color": tokens["colorway"][(index - 1) % len(tokens["colorway"])],
                        "line": {"color": tokens["bar_outline"], "width": 0.8},
                    },
                    "opacity": 0.55,
                    "hovertemplate": f"{label}<br>Measurement=%{{x}}<br>Frequency=%{{y:.2%}}<extra></extra>",
                }
                for index, (label, values) in enumerate(normalized_groups, start=1)
            ]
            + reference_traces,
            "layout": {**layout, "barmode": "overlay"},
            "config": _build_plotly_config(),
        }

    return {}


def _build_plotly_chart_spec(
    payload: dict[str, Any] | None,
    *,
    title: str,
    theme: str = "light",
    plotly_visual_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}

    chart_type = str(payload.get("type") or "").strip().lower()
    spec: dict[str, Any] = {}
    if chart_type in {"distribution", "iqr"}:
        spec = build_distribution_iqr_plotly_spec(
            payload,
            title=title,
            chart_type=chart_type,
            static=False,
            theme=theme,
        )
        if spec:
            spec = normalize_distribution_stat_legend(spec, payload)
            return apply_dashboard_visual_settings(
                spec,
                payload=payload,
                visual_settings=plotly_visual_settings, theme=theme,
            )
    if plotstats_export_charts_enabled():
        spec = build_plotstats_dashboard_spec(payload, title=title, theme=theme, static=False)
        if spec:
            return apply_dashboard_visual_settings(
                normalize_distribution_stat_legend(spec, payload),
                payload=payload,
                visual_settings=plotly_visual_settings, theme=theme,
            )
    if chart_type == "histogram":
        spec = _build_plotly_histogram_spec(payload, title=title, theme=theme)
    if chart_type == "distribution":
        spec = _build_plotly_distribution_spec(payload, title=title, theme=theme)
        spec = normalize_distribution_stat_legend(spec, payload) if spec else spec
    elif chart_type == "iqr":
        spec = _build_plotly_iqr_spec(payload, title=title, theme=theme)
        spec = normalize_distribution_stat_legend(spec, payload) if spec else spec
    elif chart_type == "trend":
        spec = _build_plotly_trend_spec(payload, title=title, theme=theme)
    if not spec:
        return {}
    return apply_dashboard_visual_settings(
        spec,
        payload=payload,
        visual_settings=plotly_visual_settings, theme=theme,
    )


def _build_plotly_chart_spec_bundle(
    payload: dict[str, Any] | None,
    *,
    title: str,
    plotly_visual_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    light_spec = _build_plotly_chart_spec(
        payload,
        title=title,
        theme="light",
        plotly_visual_settings=plotly_visual_settings,
    )
    if not light_spec:
        return {}
    return _dashboard_theme_variants(light_spec, payload, plotly_visual_settings)


def _dashboard_theme_variants(
    light_spec: dict[str, Any],
    payload: dict[str, Any] | None,
    settings: dict[str, Any] | None,
) -> dict[str, Any]:
    dark_spec = _derive_plotly_spec_theme(light_spec, theme="dark")
    if dark_spec and settings and settings.get("recipe"):
        apply_dashboard_visual_settings(dark_spec, payload=payload, visual_settings=settings, theme="dark")
    return {"light": light_spec, "dark": dark_spec or light_spec}


def _build_group_analysis_plotly_spec_bundle(
    metric_name: str,
    plot_key: str,
    chart_payload: dict[str, Any] | None,
    *,
    plotly_visual_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    light_spec = _build_group_analysis_plotly_spec(metric_name, plot_key, chart_payload, theme="light")
    if not light_spec:
        return {}
    payload = _group_analysis_plotly_payload_for_visuals(plot_key, chart_payload)
    apply_dashboard_visual_settings(
        light_spec, payload=payload, visual_settings=plotly_visual_settings, theme="light",
    )
    return _dashboard_theme_variants(light_spec, payload, plotly_visual_settings)


def _group_analysis_plotly_payload_for_visuals(
    plot_key: str,
    chart_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(chart_payload, dict):
        return {}
    groups = chart_payload.get("groups") if isinstance(chart_payload.get("groups"), list) else []
    return {
        "type": "histogram" if str(plot_key or "").strip().casefold() == "histogram" else "distribution",
        "groups": groups,
        "labels": [
            str(group.get("group") or f"Group {index}")
            for index, group in enumerate(groups, start=1)
            if isinstance(group, dict)
        ],
    }


def _format_ci_interval(interval: Any, *, digits: int = 3) -> str:
    if not isinstance(interval, dict):
        return ""
    lower = _coerce_finite_float(interval.get("lower"))
    upper = _coerce_finite_float(interval.get("upper"))
    if lower is None or upper is None:
        return ""
    return f"95% CI {lower:.{int(digits)}f} to {upper:.{int(digits)}f}"


def _format_capability_ci_value(value: Any) -> str:
    if not isinstance(value, dict):
        return _format_display_value(value)

    parts = []
    for label, key in (("Cp", "cp"), ("Cpk", "cpk")):
        interval_text = _format_ci_interval(value.get(key), digits=3)
        if interval_text:
            parts.append(f"{label}: {interval_text}")

    return "; ".join(parts) if parts else "N/A"


def _format_group_analysis_descriptive_rows(rows: Any, *, capability_allowed: bool = True) -> list[dict[str, Any]]:
    formatted = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        shown = {key: value for key, value in row.items() if key not in {"capability_status", "capability_mode"}}
        limits_text = format_capability_provenance(row) if capability_allowed else ""
        if limits_text:
            shown["capability_limits"] = limits_text
        formatted.append(shown)
    return formatted


def _humanize_field_label(value: str) -> str:
    overrides = {
        "group": "Group",
        "n": "N",
        "std": "Std dev",
        "cp": "Cp",
        "cpk": "Cpk",
        "NOK": "NOK",
        "group_a": "Group A",
        "group_b": "Group B",
        "n_a": "N A",
        "n_b": "N B",
        "group_a_id": "Group A ID",
        "group_b_id": "Group B ID",
        "delta_mean": "Delta mean",
        "adjusted_p_value": "Adj p",
        "effect_size": "Effect size",
        "effect_size_ci": "Effect size CI",
        "test_rationale": "Test / why",
        "best_fit_model": "Best fit model",
        "fit_quality": "Fit quality",
        "distribution_shape_caution": "Shape caution",
        "capability_type": "Capability type",
        "capability_ci": "Capability CI",
        "capability_limits": "Capability limits",
        "metric_takeaway": "Takeaway",
        "recommended_action": "Recommended action",
        "diagnostics_comment": "Diagnostics",
        "metric_flags": "Flags",
    }
    if value in overrides:
        return overrides[value]
    if any(token in value for token in (" ", "/", "%", "(", ")")):
        return value
    return value.replace("_", " ").strip().title()


def _group_analysis_copy_functions(labels):
    labels = sorted({label for label in labels if label}, key=lambda label: (-len(label), label))
    if not labels:
        return clean_dashboard_copy, should_hide_dashboard_debug_text
    alternatives = "|".join(map(re.escape, labels))
    pattern = re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)")

    def protect(value):
        text = str(value or "")
        # The delimiter is absent from the original text and untouched by dashboard copy cleanup.
        delimiter = f"\x00{len(text)}\x00"
        while delimiter in text:
            delimiter += "\x00"
        matches = []

        def hold(match):
            matches.append(match.group())
            return f"{delimiter}{len(matches) - 1}{delimiter}"

        return pattern.sub(hold, text), delimiter, matches

    def clean(value):
        protected, delimiter, matches = protect(value)
        parts = clean_dashboard_copy(protected).split(delimiter)
        return "".join(matches[int(part)] if index % 2 else part for index, part in enumerate(parts))

    def hide(value):
        return should_hide_dashboard_debug_text(protect(value)[0])

    return clean, hide


def _format_group_analysis_pairwise_rows(rows):
    rows = [row for row in (rows or []) if isinstance(row, dict) and row]
    if not any("effect_size_ci" in row for row in rows):
        return rows
    return [
        {**row, "effect_size_ci": format_pairwise_effect_size_interval(row)}
        for row in rows
    ]


def _combined_sample_display(value: float) -> str:
    compact = f"{value:.6g}"
    # Keep the precision used for individual groups, including large offsets.
    return compact if round(float(compact), 3) == round(value, 3) else str(value)


def _normalize_combined_sample(summary: Any, fit_risk: Any = None) -> dict[str, Any]:
    if not isinstance(summary, dict) or not summary.get("n"):
        return {}

    fields = (("n", "n"), ("mean", "mean"), ("Sample SD", "std"), ("min", "min"), ("max", "max"))
    from metroliza.shared.extension_interfaces import section_from_payload

    table = section_from_payload(summary).table
    stats = dict(zip(table.columns, table.values, strict=True))
    values = dict(stats)
    if isinstance(fit_risk, dict):
        fields += POOLED_FIT_RISK_COLUMNS
        values.update({key: fit_risk.get(key) for _, key in POOLED_FIT_RISK_COLUMNS})
    row, titles = {}, {}
    for label, key in fields:
        value = values.get(key)
        if isinstance(value, float) and value and math.isfinite(value):
            display = _combined_sample_display(value) if key in stats else f"{value:.6g}"
            if key in stats and float(display) != value:
                titles[label] = str(value)
            value = display
        row[label] = value
    return {**_normalize_rows_table([row]), "cell_titles": [titles]}


def _normalize_group_analysis_cautions(warnings, *, clean_copy, hide_copy) -> list[str]:
    if not warnings:
        return []

    # Keep the Group Analysis service deferred until there are engine cautions to translate.
    from metroliza.analytics.group_analysis_service import describe_engine_warning

    cautions = (describe_engine_warning(warning) for warning in warnings)
    return list(dict.fromkeys(
        cleaned for caution in cautions
        if (cleaned := clean_copy(caution)) and not hide_copy(caution)
    ))


def _group_analysis_metric_summary_rows(metric, *, capability_allowed):
    strategy = format_capability_strategy(metric.get("capability_strategy")) if capability_allowed else ""
    rows = [
        ("Spec status", metric.get("spec_status_label")),
        ("Restrictions", metric.get("analysis_restriction_label")),
        ("Capability method", f"Capability strategy: {strategy}" if strategy else ""),
        ("Takeaway", metric.get("metric_takeaway")),
        ("Recommended action", metric.get("recommended_action")),
        ("Flags", metric.get("metric_flags")),
    ]
    if reason := metric.get("distribution_skip_reason"):
        rows.append(("Distribution", reason))
    return _normalize_summary_rows(rows)


def _normalize_group_analysis_manifest(
    payload: dict[str, Any] | None,
    plot_assets: dict[str, Any] | None,
    *,
    asset_directory: Path,
    diagnostic_stage=None,
    timings_s: dict[str, float] | None = None,
    plotly_visual_settings: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None

    descriptors = payload.get("group_descriptors")
    clean_copy, hide_copy = _group_analysis_copy_functions(group.label for group in (descriptors or ()))
    group_definitions = (
        {"group_definitions": _normalize_rows_table(group_definition_rows(descriptors))}
        if descriptors else {}
    )
    diagnostics = payload.get("diagnostics") if isinstance(payload.get("diagnostics"), dict) else {}
    warning_summary = diagnostics.get("warning_summary") if isinstance(diagnostics.get("warning_summary"), dict) else {}
    histogram_skip_summary = (
        diagnostics.get("histogram_skip_summary")
        if isinstance(diagnostics.get("histogram_skip_summary"), dict)
        else {}
    )
    skip_reason = payload.get("skip_reason") if isinstance(payload.get("skip_reason"), dict) else {}
    if not skip_reason:
        readiness = payload.get("readiness") if isinstance(payload.get("readiness"), dict) else {}
        skip_reason = readiness.get("skip_reason") if isinstance(readiness.get("skip_reason"), dict) else {}

    metric_assets = plot_assets.get("metrics") if isinstance(plot_assets, dict) else {}
    metrics = []
    plot_count = 0
    for metric_index, raw_metric in enumerate(payload.get("metric_rows") or [], start=1):
        if not isinstance(raw_metric, dict):
            continue

        metric_name = str(raw_metric.get("metric") or f"Metric {metric_index}")
        per_metric_assets = metric_assets.get(metric_name) if isinstance(metric_assets, dict) else {}
        chart_payload = raw_metric.get("chart_payload") if isinstance(raw_metric.get("chart_payload"), dict) else {}
        plots = []
        for plot_key in ("violin", "histogram"):
            plot_asset = per_metric_assets.get(plot_key) if isinstance(per_metric_assets, dict) else {}
            image_buffer = plot_asset.get("image_data") if isinstance(plot_asset, dict) else None
            spec_start = perf_counter()
            observe_export_stage(diagnostic_stage, ExportFailureStage.PLOTLY_SPEC)
            plotly_spec = _build_group_analysis_plotly_spec_bundle(
                metric_name,
                plot_key,
                chart_payload,
                plotly_visual_settings=plotly_visual_settings,
            )
            if timings_s is not None:
                spec_elapsed = perf_counter() - spec_start
                timings_s["plotly_spec_generation"] = (
                    float(timings_s.get("plotly_spec_generation", 0.0))
                    + spec_elapsed
                )
                timings_s["plotly_spec_generation_group_analysis"] = (
                    float(timings_s.get("plotly_spec_generation_group_analysis", 0.0))
                    + spec_elapsed
                )
            if image_buffer is None and not plotly_spec:
                continue
            image_relative_path = ""
            if image_buffer is not None:
                observe_export_stage(diagnostic_stage, ExportFailureStage.PNG_WRITE)
                image_name = _bounded_dashboard_component(
                    f"group_metric_{metric_index:03d}_{_slugify(metric_name)}_{plot_key}",
                    suffix=".png", max_bytes=_DASHBOARD_IMAGE_COMPONENT_MAX_BYTES,
                    identity=json.dumps([metric_index, metric_name, plot_key]),
                )
                image_path = asset_directory / image_name
                asset_start = perf_counter()
                image_path.write_bytes(_coerce_image_bytes(image_buffer))
                if timings_s is not None:
                    image_write_elapsed = perf_counter() - asset_start
                    timings_s["image_asset_writes"] = (
                        float(timings_s.get("image_asset_writes", 0.0))
                        + image_write_elapsed
                    )
                    timings_s["image_asset_writes_group_analysis"] = (
                        float(timings_s.get("image_asset_writes_group_analysis", 0.0))
                        + image_write_elapsed
                    )
                image_relative_path = f"{asset_directory.name}/{image_name}"
            plots.append(
                {
                    "chart_type": plot_key,
                    "title": f"{metric_name} - {_humanize_field_label(plot_key)}",
                    "backend": "matplotlib",
                    "note": str(plot_asset.get("description") or ""),
                    "image_path": image_relative_path,
                    "payload_summary": {},
                    "payload_details": {},
                    "plotly_spec": plotly_spec,
                    "plotly_chart_key": f"group-analysis:metric-{metric_index:03d}:{plot_key}",
                }
            )
            plot_count += 1

        distribution_difference = raw_metric.get("distribution_difference")
        distribution_rows = _normalize_summary_rows(
            [
                (str(key), _format_display_value(value))
                for key, value in (distribution_difference.items() if isinstance(distribution_difference, dict) else [])
                if _format_display_value(value)
            ]
        )

        capability_allowed = raw_metric.get("capability_allowed") is not False
        summary_rows = _group_analysis_metric_summary_rows(raw_metric, capability_allowed=capability_allowed)
        combined_sample = _normalize_combined_sample(
            raw_metric.get("pooled_descriptive_stats"), raw_metric.get("pooled_fit_risk"),
        )
        pairwise_rows = _format_group_analysis_pairwise_rows(raw_metric.get("pairwise_rows"))
        hide_pair_counts = not descriptors and all(
            row.get("n_a") is None and row.get("n_b") is None for row in pairwise_rows
        )

        metrics.append(
            {
                "id": f"group-metric-{metric_index:03d}",
                "metric": metric_name,
                "reference": str(raw_metric.get("reference") or ""),
                "group_count": int(raw_metric.get("group_count") or 0),
                "summary_rows": summary_rows,
                "takeaways": dashboard_key_takeaway_rows(
                    primary_insight=raw_metric.get("primary_insight"),
                    structured_insights=raw_metric.get("structured_insights"),
                    legacy_insights=raw_metric.get("insights"),
                    summary_rows=summary_rows,
                    clean_copy=clean_copy,
                    hide_copy=hide_copy,
                ),
                "cautions": _normalize_group_analysis_cautions(
                    raw_metric.get("warnings"), clean_copy=clean_copy, hide_copy=hide_copy,
                ),
                "descriptive_stats": _normalize_rows_table(
                    _format_group_analysis_descriptive_rows(
                        raw_metric.get("descriptive_stats"),
                        capability_allowed=capability_allowed,
                    ),
                    preferred_columns=[
                        "group",
                        "n",
                        "mean",
                        "std",
                        "median",
                        "iqr",
                        "min",
                        "max",
                        "cp",
                        "capability",
                        "capability_type",
                        "capability_limits",
                        "best_fit_model",
                        "fit_quality",
                        "flags",
                    ],
                    hidden_columns=[
                        "capability_ci",
                        "lower_ci",
                        "upper_ci",
                    ] + (["group_id"] if descriptors else []),
                ),
                **({"combined_sample": combined_sample} if combined_sample else {}),
                "pairwise_rows": _normalize_rows_table(
                    pairwise_rows,
                    preferred_columns=[
                        "group_a",
                        "group_b",
                        "n_a",
                        "n_b",
                        "group_a_id",
                        "group_b_id",
                        "delta_mean",
                        "adjusted_p_value",
                        "effect_size",
                        "effect_size_ci",
                        "difference",
                        "comment",
                        "takeaway",
                        "test_rationale",
                    ],
                    hidden_columns=["effect_size_ci_level", "effect_size_ci_method"]
                    + (["n_a", "n_b"] if hide_pair_counts else []),
                ),
                "distribution_difference": distribution_rows,
                "distribution_pairwise_rows": _normalize_rows_table(raw_metric.get("distribution_pairwise_rows")),
                "plot_eligibility": _normalize_group_analysis_plot_eligibility(raw_metric.get("plot_eligibility")),
                "plots": plots,
            }
        )

    reason_counts = histogram_skip_summary.get("reason_counts") if isinstance(histogram_skip_summary.get("reason_counts"), dict) else {}
    return {
        **group_definitions,
        "status": str(payload.get("status") or ""),
        "analysis_level": _humanize_field_label(str(payload.get("analysis_level") or "")).lower(),
        "effective_scope": str(payload.get("effective_scope") or "").replace("_", " "),
        "skip_reason_message": clean_copy(skip_reason.get("message") or ""),
        "summary_rows": _normalize_summary_rows(
            [
                ("Status", payload.get("status")),
                ("Analysis level", str(payload.get("analysis_level") or "").replace("_", " ")),
                ("Scope", str(payload.get("effective_scope") or "").replace("_", " ")),
                ("Metrics", diagnostics.get("metric_count", len(metrics))),
                ("Groups", diagnostics.get("group_count")),
                ("References", diagnostics.get("reference_count")),
                ("Warnings", warning_summary.get("count")),
            ]
        ),
        "warning_messages": [
            cleaned
            for item in (warning_summary.get("messages") or [])
            if (cleaned := clean_copy(item)) and not hide_copy(item)
        ],
        "warning_details": _normalize_rows_table(group_warning_rows(warning_summary)),
        "histogram_skip_summary": {
            "applies": bool(histogram_skip_summary.get("applies")),
            "count": int(histogram_skip_summary.get("count") or 0),
            "reason_rows": _normalize_summary_rows(
                [
                    (humanize_dashboard_reason_code(key), value)
                    for key, value in sorted(reason_counts.items())
                ]
            ),
        },
        "metrics": metrics,
        "plot_count": plot_count,
    }


def _normalize_rows_table(
    rows: Any,
    *,
    preferred_columns: list[str] | None = None,
    hidden_columns: list[str] | None = None,
) -> dict[str, Any]:
    hidden_keys = {
        str(column).strip().lower().replace(" ", "_")
        for column in (hidden_columns or [])
        if str(column).strip()
    }
    normalized_rows = [
        {
            key: value
            for key, value in dict(row).items()
            if str(key).strip().lower().replace(" ", "_") not in hidden_keys
        }
        for row in (rows or [])
        if isinstance(row, dict)
    ]
    normalized_rows = [row for row in normalized_rows if row]
    if not normalized_rows:
        return {"columns": [], "rows": []}

    column_order: list[str] = []
    preferred = list(preferred_columns or [])
    for key in preferred:
        if any(key in row for row in normalized_rows) and key not in column_order:
            column_order.append(key)
    for row in normalized_rows:
        for key in row:
            if key not in column_order:
                column_order.append(key)

    column_labels: dict[str, str] = {}
    if "capability" in column_order and "capability_type" in column_order:
        capability_types = {
            str(row.get("capability_type")).strip()
            for row in normalized_rows
            if str(row.get("capability_type") or "").strip()
        }
        if len(capability_types) == 1:
            capability_label = next(iter(capability_types))
            column_labels["capability"] = capability_label
            column_order = [key for key in column_order if key != "capability_type"]

    return {
        "columns": [
            {"key": key, "label": column_labels.get(key) or _humanize_field_label(str(key))}
            for key in column_order
        ],
        "rows": [
            {
                key: _format_capability_ci_value(row.get(key))
                if key == "capability_ci"
                else _format_display_value(row.get(key))
                for key in column_order
            }
            for row in normalized_rows
        ],
    }


def _normalize_group_analysis_plot_eligibility(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, dict):
        return []
    rows = []
    for plot_key in ("violin", "histogram"):
        plot_meta = value.get(plot_key) if isinstance(value.get(plot_key), dict) else {}
        if not plot_meta:
            continue
        status = "Eligible" if bool(plot_meta.get("eligible")) else "Skipped"
        reason = humanize_dashboard_reason_code(plot_meta.get("skip_reason"))
        rows.append(
            {
                "label": _humanize_field_label(plot_key),
                "value": status if not reason else f"{status}: {reason}",
            }
        )
    return rows


def _build_debug_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        return {}

    debug_manifest = json.loads(json.dumps(manifest, ensure_ascii=False))
    for section in debug_manifest.get("sections") or []:
        for chart in section.get("charts") or []:
            chart.pop("plotly_spec", None)
    group_analysis = debug_manifest.get("group_analysis") or {}
    for metric in group_analysis.get("metrics") or []:
        for chart in metric.get("plots") or []:
            chart.pop("plotly_spec", None)
    return debug_manifest


def _count_plotly_specs(sections: list[dict[str, Any]], group_analysis: dict[str, Any]) -> int:
    count = 0
    for section in sections:
        for chart in section.get("charts") or []:
            if isinstance(chart.get("plotly_spec"), dict) and chart.get("plotly_spec"):
                count += 1
    for metric in (group_analysis or {}).get("metrics") or []:
        for chart in metric.get("plots") or []:
            if isinstance(chart.get("plotly_spec"), dict) and chart.get("plotly_spec"):
                count += 1
    return count


def _iter_plotly_specs(sections: list[dict[str, Any]], group_analysis: dict[str, Any]):
    for section in sections:
        for chart in section.get("charts") or []:
            plotly_spec = chart.get("plotly_spec")
            if isinstance(plotly_spec, dict) and plotly_spec:
                yield plotly_spec
    for metric in (group_analysis or {}).get("metrics") or []:
        for chart in metric.get("plots") or []:
            plotly_spec = chart.get("plotly_spec")
            if isinstance(plotly_spec, dict) and plotly_spec:
                yield plotly_spec


def _measure_plotly_specs_json_bytes(sections: list[dict[str, Any]], group_analysis: dict[str, Any]) -> int:
    total = 0
    for plotly_spec in _iter_plotly_specs(sections, group_analysis):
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


def _iter_plotly_chart_containers(
    sections: list[dict[str, Any]],
    group_analysis: dict[str, Any],
):
    for section in sections:
        for chart in section.get("charts") or []:
            if isinstance(chart.get("plotly_spec"), dict) and chart.get("plotly_spec"):
                yield chart
    for metric in (group_analysis or {}).get("metrics") or []:
        for chart in metric.get("plots") or []:
            if isinstance(chart.get("plotly_spec"), dict) and chart.get("plotly_spec"):
                yield chart


def _drop_plotly_specs_over_budget(
    sections: list[dict[str, Any]],
    group_analysis: dict[str, Any],
    *,
    count_budget: int | None,
    json_bytes_budget: int | None,
) -> None:
    candidates: list[tuple[int, int, dict[str, Any]]] = []
    for index, chart in enumerate(_iter_plotly_chart_containers(sections, group_analysis)):
        plotly_spec = chart.get("plotly_spec")
        if isinstance(plotly_spec, dict) and plotly_spec:
            candidates.append((_measure_plotly_spec_json_bytes(plotly_spec), index, chart))
    kept_ids: set[int] = set()
    current_count = 0
    current_bytes = 0
    for spec_size, _index, chart in sorted(candidates, key=lambda item: (item[0], item[1])):
        if count_budget is not None and current_count >= count_budget:
            continue
        if json_bytes_budget is not None and current_bytes + spec_size > json_bytes_budget:
            continue
        kept_ids.add(id(chart))
        current_count += 1
        current_bytes += spec_size
    for _spec_size, _index, chart in candidates:
        if id(chart) not in kept_ids:
            chart.pop("plotly_spec", None)


def _drop_plotly_specs(sections: list[dict[str, Any]], group_analysis: dict[str, Any]) -> None:
    for section in sections:
        for chart in section.get("charts") or []:
            chart.pop("plotly_spec", None)
    for metric in (group_analysis or {}).get("metrics") or []:
        for chart in metric.get("plots") or []:
            chart.pop("plotly_spec", None)


def _dashboard_visual_preview_labels_from_manifest(
    sections: list[dict[str, Any]],
    group_analysis: dict[str, Any],
) -> tuple[str, ...]:
    labels: list[str] = []
    seen: set[str] = set()
    for section in sections:
        for chart in section.get("charts") or []:
            if not isinstance(chart, dict):
                continue
            payload_summary = chart.get("payload_summary")
            if not isinstance(payload_summary, dict):
                continue
            for label in payload_summary.get("label_preview") or []:
                key = _strip_group_count_suffix(str(label or "")).casefold()
                if not key or key in seen:
                    continue
                seen.add(key)
                labels.append(str(label))
    for spec in _iter_plotly_specs(sections, group_analysis):
        for variant in _plotly_spec_variants(spec):
            for label in _series_labels_from_plotly_spec(variant):
                key = _strip_group_count_suffix(label).casefold()
                if not key or key in seen:
                    continue
                seen.add(key)
                labels.append(label)
    return dashboard_visual_preview_labels(labels)


def _render_dashboard_html(
    manifest: dict[str, Any],
    *,
    dashboard_visual_settings: dict[str, Any] | None = None,
) -> str:
    sections = manifest.get("sections") or []
    group_analysis = manifest.get("group_analysis") or {}
    dashboard_mode = str(manifest.get("dashboard_mode") or "workbook_sidecar")
    source_label = str(
        manifest.get("source_label") or manifest.get("excel_file") or "Metroliza dashboard"
    )
    if dashboard_mode == "html_only":
        lede_text = "Review measurement charts and group comparisons in the saved dashboard."
    else:
        lede_text = ""
    generated_at = str(manifest.get("generated_at") or "").strip()
    data_through = str(manifest.get("data_through") or "").strip()
    if not data_through:
        data_through = latest_dashboard_timestamp(
            section.get("data_through") for section in sections if isinstance(section, dict)
        )
    freshness = resolve_dashboard_freshness(
        generated_at=generated_at,
        data_through=data_through,
        live=False,
    )
    metadata_markup = render_dashboard_snapshot_metadata(
        generated_at=generated_at,
        data_through=data_through,
        freshness=freshness,
    )
    lede_markup = (
        (f'<p class="lede">{html.escape(lede_text)}</p>' if lede_text else "")
        + metadata_markup
    )
    nav_items = [
        {"id": str(section["id"]), "label": str(section["header"] or section["id"])}
        for section in sections
    ]
    if group_analysis:
        nav_items.append({"id": "group-analysis", "label": "Group comparison"})
    section_blocks = "".join(_render_section(section) for section in sections)
    if not section_blocks and not group_analysis:
        section_blocks = (
            '<section class="empty-state"><h2>No extended summary charts were generated.</h2>'
            '<p>Enable Extended plots or HTML dashboard export for chart-backed dashboard content.</p></section>'
        )
    group_analysis_block = _render_group_analysis(group_analysis)
    report_scope_markup = _render_report_scope(manifest)
    baseline_comparison_markup = _render_baseline_comparison(manifest.get("baseline_comparison_rows") or ())
    if baseline_comparison_markup:
        nav_items.append({"id": "baseline-comparison", "label": "Baseline comparison"})
    overview_cards = _render_overview_cards(manifest)
    nav_markup = render_section_nav(nav_items)
    plotly_js_path = str(manifest.get("plotly_js_path") or "").strip()
    interactive_plotly_available = bool(plotly_js_path)
    dashboard_controls_markup = render_dashboard_control_bar(
        include_visuals=interactive_plotly_available
    )
    dashboard_controls_css = render_dashboard_controls_css(include_visuals=interactive_plotly_available)
    dashboard_semantic_css = render_dashboard_semantic_css()
    visual_preview_labels = _dashboard_visual_preview_labels_from_manifest(
        sections,
        group_analysis,
    )
    visual_dialog_markup = (
        render_dashboard_visual_dialog(preview_labels=visual_preview_labels)
        if interactive_plotly_available
        else ""
    )
    visual_runtime_js = (
        render_dashboard_visual_runtime_js(
            snapshot_id=dashboard_snapshot_id(
                {key: manifest.get(key) for key in ("source_label", "generated_at", "data_through", "report_scope")},
                (chart for container in (*sections, *(group_analysis.get("metrics") or ()))
                 for chart in (container.get("charts") or container.get("plots") or ())),
            ),
            initial_settings=dashboard_visual_settings,
            preview_labels=visual_preview_labels,
        )
        if interactive_plotly_available
        else render_dashboard_component_keys_js()
    )
    theme_bootstrap_script = render_dashboard_theme_bootstrap_script()
    theme_runtime_helpers = render_dashboard_theme_runtime_helpers(
        storage_key_var="themeStorageKey",
        indent="      ",
    )
    plotly_runtime_fallback_helpers = render_plotly_runtime_fallback_helpers(indent="      ")
    plotly_theme_tokens_json = json.dumps(
        {
            "light": _build_plotly_theme_tokens("light"),
            "dark": _build_plotly_theme_tokens("dark"),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    plotly_script_tag = (
        f'  <script src="{html.escape(plotly_js_path)}" defer></script>\n'
        if plotly_js_path
        else ""
    )
    plotly_status_notice = ""
    if str(manifest.get("plotly_runtime_status") or "") in {"snapshot_only", "budget_snapshot_only"}:
        plotly_status_notice = (
            '<p class="runtime-note">Interactive charts are unavailable in this export. '
            'Use the available image snapshots and tables.</p>'
        )
    elif (
        isinstance(manifest.get("plotly_budget"), dict)
        and str(manifest["plotly_budget"].get("status") or "") == "over_budget"
    ):
        budget = manifest["plotly_budget"]
        total_specs = int(budget.get("plotly_spec_count") or 0)
        embedded_specs = int(budget.get("embedded_plotly_spec_count") or 0)
        replaced_specs = max(0, total_specs - embedded_specs)
        budget_mb = (int(budget.get("serialized_json_bytes_budget") or 0) / 1_000_000.0)
        replaced_noun = "chart" if replaced_specs == 1 else "charts"
        replaced_verb = "was" if replaced_specs == 1 else "were"
        embedded_noun = "chart" if embedded_specs == 1 else "charts"
        plotly_status_notice = (
            '<p class="runtime-note">'
            f'{html.escape(str(replaced_specs))} interactive {replaced_noun} {replaced_verb} '
            'replaced with image snapshots '
            f'to keep the saved export within the {budget_mb:.0f} MB Plotly data budget. '
            f'The export includes interactive data for {html.escape(str(embedded_specs))} {embedded_noun}.</p>'
        )
    hero_markup = render_dashboard_hero(
        eyebrow="Metroliza Export Dashboard",
        headline=source_label,
        lede_markup=lede_markup,
        controls_markup=dashboard_controls_markup,
        notice_markup=plotly_status_notice + render_dashboard_noscript_notice(),
        overview_markup=overview_cards,
        nav_markup=nav_markup,
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>Metroliza Dashboard</title>
{theme_bootstrap_script}
{plotly_script_tag}  <style>
    :root {{
      color-scheme: light;
      --paper: #f6f7f8;
      --paper-strong: #ffffff;
      --ink: #162330;
      --muted: #556270;
      --accent: #d66e2f;
      --accent-soft: rgba(214, 110, 47, 0.12);
      --accent-border: rgba(214, 110, 47, 0.22);
      --teal: #245a5a;
      --teal-soft: rgba(36, 90, 90, 0.10);
      --teal-border: rgba(36, 90, 90, 0.18);
      --panel: rgba(255, 255, 255, 0.82);
      --panel-strong: rgba(255, 255, 255, 0.92);
      --card-bg: rgba(255,255,255,0.88);
      --card-soft: rgba(255,255,255,0.70);
      --detail-panel-bg: rgba(22, 35, 48, 0.035);
      --detail-card-bg: rgba(255, 255, 255, 0.68);
      --table-shell-bg: rgba(255,255,255,0.78);
      --table-head-bg: rgba(22, 35, 48, 0.04);
      --plot-shell-bg: rgba(255,255,255,0.92);
      --line: rgba(22, 35, 48, 0.12);
      --shadow: none;
      --hero-bg: var(--panel-strong);
      --bg-base: #f6f7f8;
      --runtime-note-bg: rgba(214, 110, 47, 0.10);
      --pre-bg: #121a22;
      --pre-ink: #eef4f8;
      --overlay-bg: rgba(10, 16, 24, 0.9);
      --focus-ring: rgba(214, 110, 47, 0.45);
      --plot-paper: rgba(255,255,255,0);
      --plot-bg: rgba(255,255,255,0.88);
      --plot-font: #162330;
      --plot-grid: rgba(22,35,48,0.08);
      --plot-zero: rgba(22,35,48,0.12);
      --plot-axis: rgba(22,35,48,0.18);
      --plot-legend-bg: rgba(255,255,255,0.72);
      --plot-legend-border: rgba(22,35,48,0.08);
      --plot-hover-bg: #162330;
      --plot-hover-font: #f8fafc;
      --plot-annotation-bg: rgba(255,255,255,0.84);
      --plot-annotation-font: #162330;
    }}
    :root[data-theme="dark"] {{
      color-scheme: dark;
      --paper: #0f151b;
      --paper-strong: #151d26;
      --ink: #e6edf3;
      --muted: #9aabbb;
      --accent: #f19a5b;
      --accent-soft: rgba(241, 154, 91, 0.16);
      --accent-border: rgba(241, 154, 91, 0.28);
      --teal: #79c6be;
      --teal-soft: rgba(121, 198, 190, 0.16);
      --teal-border: rgba(121, 198, 190, 0.26);
      --panel: rgba(20, 27, 35, 0.86);
      --panel-strong: rgba(21, 29, 38, 0.94);
      --card-bg: rgba(21, 29, 38, 0.94);
      --card-soft: rgba(25, 34, 44, 0.92);
      --detail-panel-bg: rgba(255, 255, 255, 0.04);
      --detail-card-bg: rgba(255, 255, 255, 0.03);
      --table-shell-bg: rgba(17, 24, 32, 0.84);
      --table-head-bg: rgba(255, 255, 255, 0.06);
      --plot-shell-bg: rgba(18, 25, 33, 0.96);
      --line: rgba(230, 237, 243, 0.12);
      --shadow: none;
      --hero-bg: var(--panel-strong);
      --bg-base: #0f151b;
      --runtime-note-bg: rgba(241, 154, 91, 0.12);
      --pre-bg: #081018;
      --pre-ink: #eef4f8;
      --overlay-bg: rgba(4, 8, 12, 0.92);
      --focus-ring: rgba(121, 198, 190, 0.45);
      --plot-paper: rgba(0,0,0,0);
      --plot-bg: rgba(20,27,35,0.96);
      --plot-font: #e6edf3;
      --plot-grid: rgba(230,237,243,0.10);
      --plot-zero: rgba(230,237,243,0.16);
      --plot-axis: rgba(230,237,243,0.22);
      --plot-legend-bg: rgba(11,17,23,0.82);
      --plot-legend-border: rgba(230,237,243,0.14);
      --plot-hover-bg: #0b1117;
      --plot-hover-font: #f5f8fb;
      --plot-annotation-bg: rgba(11,17,23,0.88);
      --plot-annotation-font: #e6edf3;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Aptos, "Segoe UI", "Helvetica Neue", sans-serif;
      color: var(--ink);
      background: var(--bg-base);
    }}
    body,
    .hero,
    .metric-card,
    .measurement-section,
    .empty-state,
    .chart-card,
    .metric-block,
    .detail-panel,
    .detail-card,
    .table-shell,
    .plotly-chart,
    .theme-switch,
    .theme-options,
    .theme-option {{
      transition: background-color 160ms ease, border-color 160ms ease, color 160ms ease, box-shadow 160ms ease;
    }}
    .shell {{
      width: min(1480px, calc(100vw - 32px));
      margin: 0 auto;
      padding: 28px 0 52px;
    }}
    .hero {{
      background: var(--hero-bg);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
      padding: 20px 22px 18px;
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
      margin: 0 0 7px;
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.18em;
      color: var(--teal);
      font-weight: 700;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(26px, 3vw, 38px);
      line-height: 1.1;
    }}
    .lede {{
      margin: 12px 0 0;
      max-width: 780px;
      color: var(--muted);
      line-height: 1.5;
    }}
    .theme-switch {{
      display: inline-flex;
      align-items: center;
      gap: 12px;
      padding: 10px 12px;
      border-radius: 18px;
      border: 1px solid var(--line);
      background: var(--panel-strong);
    }}
    .theme-switch-label {{
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      font-weight: 700;
    }}
    .theme-options {{
      display: inline-flex;
      gap: 6px;
      padding: 4px;
      border-radius: 999px;
      background: var(--detail-panel-bg);
      border: 1px solid var(--line);
    }}
    .theme-option {{
      appearance: none;
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      border-radius: 999px;
      padding: 8px 12px;
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
      transition: color 120ms ease, background-color 120ms ease, border-color 120ms ease;
    }}
    .theme-option:hover {{
      color: var(--ink);
    }}
    .theme-option[data-active="1"] {{
      color: var(--ink);
      background: var(--accent-soft);
      border-color: var(--accent-border);
    }}
    .theme-option:focus-visible,
    .section-chip:focus-visible,
    .lightbox-close:focus-visible {{
      outline: 3px solid var(--focus-ring);
      outline-offset: 2px;
    }}
{dashboard_semantic_css}
{dashboard_controls_css}
    .chart-image-trigger[hidden] {{
      display: none;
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
    .overview-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-top: 16px;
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
      font-size: 28px;
      font-weight: 700;
    }}
    .metric-value-line {{
      display: block;
      line-height: 1.15;
    }}
{render_section_navigation_css()}
    .measurement-section, .empty-state {{
      margin-top: 18px;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      box-shadow: var(--shadow);
      padding: 22px;
    }}
    .measurement-section h2 {{
      margin: 0;
      font-size: 24px;
    }}
    .section-top {{
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: flex-start;
      flex-wrap: wrap;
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
      gap: 10px;
    }}
    .pill-row {{
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }}
    .pill {{
      border-radius: 999px;
      padding: 8px 12px;
      background: var(--teal-soft);
      border: 1px solid var(--teal-border);
      color: var(--teal);
      font-size: 13px;
      font-weight: 600;
    }}
    .summary-table {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 18px;
      font-size: 14px;
    }}
    .summary-table td {{
      padding: 9px 10px;
      border-top: 1px solid var(--line);
      vertical-align: top;
    }}
    .summary-table td:first-child {{
      width: 34%;
      color: var(--muted);
      font-weight: 600;
    }}
    .chart-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 16px;
      margin-top: 20px;
    }}
    .chart-card {{
      background: var(--card-bg);
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
    }}
    .chart-card header {{
      padding: 16px 18px 0;
    }}
    .chart-meta-row {{
      display: flex;
      justify-content: space-between;
      gap: 12px;
      align-items: center;
      flex-wrap: wrap;
      color: var(--muted);
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      font-weight: 700;
    }}
    .chart-card h3 {{
      margin: 12px 0 0;
      font-size: 18px;
      line-height: 1.25;
    }}
    .chart-note {{
      margin: 10px 0 0;
      color: var(--muted);
      line-height: 1.5;
    }}
    .plotly-shell {{
      margin: 14px 18px 0;
      border-top: 1px solid var(--line);
      padding-top: 14px;
    }}
    .plotly-shell-header {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      align-items: flex-start;
      margin-bottom: 10px;
      flex-wrap: wrap;
    }}
    .plotly-shell-copy {{
      display: grid;
      gap: 6px;
      min-width: min(100%, 420px);
      flex: 1 1 420px;
    }}
    .plotly-kicker {{
      color: var(--teal);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      font-weight: 700;
    }}
    .plotly-shell-note {{
      color: var(--muted);
      font-size: 12px;
      line-height: 1.45;
    }}
    .plotly-actions {{
      display: inline-flex;
      gap: 8px;
      align-items: center;
    }}
    .plotly-expand-trigger {{
      appearance: none;
      border: 1px solid var(--accent-border);
      border-radius: 999px;
      background: var(--accent-soft);
      color: var(--ink);
      padding: 8px 12px;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      white-space: nowrap;
    }}
    .plotly-expand-trigger:hover {{
      border-color: var(--accent);
      background: var(--accent-soft);
    }}
    .plotly-chart {{
      width: 100%;
      min-height: 360px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--plot-shell-bg);
      overflow: hidden;
    }}
    .chart-fallback-shell {{
      margin-top: 14px;
      border-top: 1px solid var(--line);
      padding-top: 14px;
    }}
    .chart-fallback-note {{
      margin: 8px 18px 0;
      color: var(--muted);
      font-size: 12px;
    }}
    .chart-card img {{
      display: block;
      width: 100%;
      height: auto;
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
      background: var(--paper-strong);
      margin-top: 14px;
    }}
    .chart-image-trigger {{
      display: block;
      width: 100%;
      border: 0;
      padding: 0;
      margin: 0;
      background: transparent;
      cursor: zoom-in;
      text-align: left;
    }}
    .lightbox {{
      position: fixed;
      inset: 0;
      z-index: 900;
      border: 0;
      margin: 0;
      padding: 0;
      max-width: 100vw;
      max-height: 100vh;
      width: 100vw;
      height: 100vh;
      background: var(--overlay-bg);
    }}
    .lightbox::backdrop {{
      background: var(--overlay-bg);
    }}
    .lightbox-shell {{
      position: relative;
      width: min(1600px, calc(100vw - 24px));
      height: min(96vh, calc(100vh - 24px));
      margin: 12px auto;
      display: grid;
      grid-template-rows: auto 1fr auto;
      gap: 8px;
    }}
    .lightbox-close {{
      justify-self: end;
      border: 1px solid rgba(255, 255, 255, 0.35);
      border-radius: 999px;
      background: rgba(255, 255, 255, 0.12);
      color: #fff;
      padding: 8px 14px;
      font-weight: 600;
      cursor: pointer;
    }}
    .lightbox-body {{
      min-height: 0;
      display: grid;
    }}
    .lightbox-pane[hidden] {{
      display: none !important;
    }}
    .lightbox-image-shell {{
      margin: 0;
      min-height: 0;
      display: grid;
      justify-items: center;
      align-content: center;
    }}
    .lightbox-image-shell img {{
      width: auto;
      max-width: 100%;
      max-height: calc(100vh - 188px);
      border-radius: 10px;
      background: var(--paper-strong);
    }}
    .lightbox-plotly-shell {{
      min-height: 0;
      display: grid;
      grid-template-rows: auto 1fr;
      gap: 10px;
    }}
    .lightbox-plotly-note {{
      color: #f3f7fb;
      font-size: 13px;
      line-height: 1.45;
      max-width: 840px;
    }}
    .lightbox-plotly-chart {{
      width: 100%;
      height: 100%;
      min-height: 0;
      border-radius: 18px;
      border: 1px solid rgba(255, 255, 255, 0.14);
      background: var(--plot-shell-bg);
      overflow: hidden;
    }}
    .lightbox-caption {{
      margin: 0;
      color: #f3f7fb;
      font-size: 15px;
      text-align: center;
    }}
    .detail-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 12px;
      padding: 16px 18px 0;
    }}
    .detail-panel {{
      background: var(--detail-panel-bg);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px 14px;
    }}
    .detail-panel h4 {{
      margin: 0 0 10px;
      font-size: 12px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      color: var(--muted);
    }}
    .detail-cards {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
      gap: 10px;
    }}
    .detail-card {{
      background: var(--detail-card-bg);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 10px 12px;
      min-width: 0;
    }}
    .detail-card-label {{
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.10em;
      font-weight: 700;
      margin-bottom: 6px;
    }}
    .detail-card-value {{
      color: var(--ink);
      font-size: 14px;
      line-height: 1.35;
      font-weight: 600;
      overflow-wrap: anywhere;
    }}
    .detail-table,
    .data-table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }}
    .detail-table td,
    .data-table td,
    .data-table th {{
      padding: 8px 9px;
      border-top: 1px solid var(--line);
      vertical-align: top;
      text-align: left;
      overflow-wrap: anywhere;
      word-break: break-word;
    }}
    .detail-table td:first-child {{
      width: 42%;
      color: var(--muted);
      font-weight: 600;
    }}
    .data-table th {{
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.10em;
      background: var(--table-head-bg);
    }}
    .detail-list {{
      margin: 0;
      padding-left: 18px;
    }}
    .table-shell {{
      margin-top: 16px;
      overflow-x: auto;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--table-shell-bg);
    }}
    .subsection-title {{
      margin: 20px 0 8px;
      font-size: 15px;
      color: var(--teal);
    }}
    .metric-stack {{
      display: grid;
      gap: 16px;
      margin-top: 20px;
    }}
    .metric-block {{
      background: var(--card-soft);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 18px;
    }}
    .metric-block h3 {{
      margin: 0;
      font-size: 20px;
    }}
    .metric-summary-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 12px;
      margin-top: 16px;
    }}
    .insight-list {{
      margin: 14px 0 0;
    }}
    details {{
      padding: 14px 18px 18px;
    }}
    summary {{
      cursor: pointer;
      font-weight: 600;
    }}
    pre {{
      margin: 12px 0 0;
      background: var(--pre-bg);
      color: var(--pre-ink);
      border-radius: 14px;
      padding: 14px;
      overflow: auto;
      font-size: 12px;
      line-height: 1.45;
    }}
    ul {{
      margin: 12px 0 0;
      padding-left: 18px;
      color: var(--muted);
      line-height: 1.55;
    }}
{render_dashboard_compact_hero_css()}
    .report-scope h2 {{ margin: 0 0 8px; font-size: 1.15rem; }}
    .report-scope dl {{ display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 4px 12px; }}
    .report-scope dt {{ font-weight: 600; }}
    .report-scope dd {{ margin: 0; white-space: pre-line; overflow-wrap: anywhere; }}
    .report-scope summary {{ cursor: pointer; }}
    @media (max-width: 780px) {{
      .shell {{ width: min(100vw - 18px, 1480px); padding-top: 12px; }}
      .hero, .measurement-section, .empty-state {{ padding: 18px; border-radius: 8px; }}
      .chart-grid {{ grid-template-columns: 1fr; }}
      .theme-switch {{ justify-content: space-between; }}
      .theme-options {{ flex-wrap: wrap; justify-content: flex-end; }}
      .section-actions {{ align-items: flex-start; }}
    }}
  </style>
{render_dashboard_noscript_styles()}
</head>
<body>
  <a class="skip-link" href="#dashboard-content">Skip to dashboard content</a>
  <div class="shell">
    {hero_markup}
    <main id="dashboard-content" tabindex="-1">
      {report_scope_markup}
      {section_blocks}
      {group_analysis_block}
      {baseline_comparison_markup}
    </main>
  </div>
  <dialog id="chart-lightbox" class="lightbox" aria-modal="true" aria-label="Enlarged chart" data-dashboard-key-component tabindex="-1">
    <div class="lightbox-shell">
      <button type="button" class="lightbox-close" id="chart-lightbox-close">Close (Esc; Q in viewer)</button>
      <div class="lightbox-body">
        <figure class="lightbox-image-shell lightbox-pane" id="chart-lightbox-image-shell">
          <img id="chart-lightbox-image" src="" alt="">
        </figure>
        <div class="lightbox-plotly-shell lightbox-pane" id="chart-lightbox-plotly-shell" hidden>
          <div class="lightbox-plotly-note">Interactive chart view</div>
          <div id="chart-lightbox-plotly" class="lightbox-plotly-chart" aria-label="Enlarged interactive chart"></div>
          <p id="chart-lightbox-plotly-fallback" class="plotly-runtime-fallback"
             role="status" aria-live="polite" hidden>
            The enlarged interactive view could not be rendered. Close this view to return to the dashboard.
            <span class="lightbox-snapshot-guidance" hidden>Use the image snapshot in the dashboard.</span>
          </p>
        </div>
      </div>
      <p id="chart-lightbox-caption" class="lightbox-caption"></p>
    </div>
  </dialog>
  {visual_dialog_markup}
  <script>
    (() => {{
      const themeStorageKey = {json.dumps(_DASHBOARD_THEME_STORAGE_KEY)};
      const plotlyThemeTokens = {plotly_theme_tokens_json};
{theme_runtime_helpers}
{plotly_runtime_fallback_helpers}

      const readCssVar = (name, fallback) => {{
        const value = window.getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        return value || fallback;
      }};

      const buildPlotlyTheme = () => ({{
        ...plotlyThemeTokens[document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'],
        paperBgcolor: readCssVar('--plot-paper', 'rgba(0,0,0,0)'),
        plotBgcolor: readCssVar('--plot-bg', 'rgba(255,255,255,0.88)'),
        fontColor: readCssVar('--plot-font', '#162330'),
        gridColor: readCssVar('--plot-grid', 'rgba(22,35,48,0.08)'),
        zeroLineColor: readCssVar('--plot-zero', 'rgba(22,35,48,0.12)'),
        axisLineColor: readCssVar('--plot-axis', 'rgba(22,35,48,0.18)'),
        legendBgcolor: readCssVar('--plot-legend-bg', 'rgba(255,255,255,0.72)'),
        legendBorderColor: readCssVar('--plot-legend-border', 'rgba(22,35,48,0.08)'),
        hoverBgcolor: readCssVar('--plot-hover-bg', '#162330'),
        hoverFontColor: readCssVar('--plot-hover-font', '#f8fafc'),
        annotationBgcolor: readCssVar('--plot-annotation-bg', 'rgba(255,255,255,0.84)'),
        annotationFontColor: readCssVar('--plot-annotation-font', '#162330'),
      }});

      const buildPlotlyColorRemap = (theme) => {{
        const colorway = Array.isArray(theme.colorway) ? theme.colorway : [];
        return {{
          '#245a5a': theme.mean_line,
          '#d66e2f': theme.trend_marker,
          '#476f95': colorway[2] || '#476f95',
          '#7a8f3d': colorway[3] || '#7a8f3d',
          '#b2503c': colorway[4] || '#b2503c',
          '#6a5f85': colorway[5] || '#6a5f85',
          '#b45309': theme.reference_limit,
          '#0f766e': theme.reference_nominal,
          '#162330': theme.fontColor,
          '#ffffff': theme.bar_outline,
        }};
      }};

      const remapPlotlyColor = (value, colorRemap) => {{
        if (typeof value !== 'string') {{
          return value;
        }}
        const normalized = value.trim().toLowerCase();
        return colorRemap[normalized] || value;
      }};

      const remapPlotlyTrace = (trace, colorRemap) => {{
        if (!trace || typeof trace !== 'object') {{
          return trace;
        }}

        const nextTrace = Object.assign({{}}, trace);
        const meta = (nextTrace.meta && typeof nextTrace.meta === 'object') ? nextTrace.meta : {{}};
        const preserveColor = Boolean(meta.dashboard_visual_preserve_color);
        if (nextTrace.line && typeof nextTrace.line === 'object') {{
          nextTrace.line = Object.assign({{}}, nextTrace.line, {{
            color: preserveColor
              ? nextTrace.line.color
              : remapPlotlyColor(nextTrace.line.color, colorRemap),
          }});
        }}
        if (nextTrace.marker && typeof nextTrace.marker === 'object') {{
          nextTrace.marker = Object.assign({{}}, nextTrace.marker);
          if (typeof nextTrace.marker.color === 'string' && !preserveColor) {{
            nextTrace.marker.color = remapPlotlyColor(nextTrace.marker.color, colorRemap);
          }}
          if (nextTrace.marker.line && typeof nextTrace.marker.line === 'object') {{
            nextTrace.marker.line = Object.assign({{}}, nextTrace.marker.line, {{
              color: preserveColor
                ? nextTrace.marker.line.color
                : remapPlotlyColor(nextTrace.marker.line.color, colorRemap),
            }});
          }}
        }}
        if (typeof nextTrace.fillcolor === 'string' && !preserveColor) {{
          nextTrace.fillcolor = remapPlotlyColor(nextTrace.fillcolor, colorRemap);
        }}
        return nextTrace;
      }};

      const applyThemeToPlotlySpec = (rawSpec) => {{
        const spec = JSON.parse(JSON.stringify(rawSpec));
        const layout = (spec.layout && typeof spec.layout === 'object') ? spec.layout : {{}};
        const theme = buildPlotlyTheme();
        const colorRemap = buildPlotlyColorRemap(theme);

        layout.paper_bgcolor = theme.paperBgcolor;
        layout.plot_bgcolor = theme.plotBgcolor;
        const layoutMeta = (layout.meta && typeof layout.meta === 'object') ? layout.meta : {{}};
        if (!layoutMeta.dashboard_visual_preserve_colorway) {{
          layout.colorway = Array.isArray(theme.colorway) ? theme.colorway.slice() : layout.colorway;
        }}
        layout.font = Object.assign({{}}, layout.font || {{}}, {{ color: theme.fontColor }});
        layout.title = Object.assign({{}}, layout.title || {{}}, {{
          font: Object.assign({{}}, ((layout.title || {{}}).font || {{}}), {{ color: theme.fontColor }}),
        }});
        layout.hoverlabel = Object.assign({{}}, layout.hoverlabel || {{}}, {{
          bgcolor: theme.hoverBgcolor,
          font: Object.assign({{}}, ((layout.hoverlabel || {{}}).font || {{}}), {{ color: theme.hoverFontColor }}),
        }});
        layout.legend = Object.assign({{}}, layout.legend || {{}}, {{
          bgcolor: theme.legendBgcolor,
          bordercolor: theme.legendBorderColor,
          font: Object.assign({{}}, ((layout.legend || {{}}).font || {{}}), {{ color: theme.fontColor }}),
        }});

        ['xaxis', 'yaxis'].forEach((axisKey) => {{
          const axis = layout[axisKey];
          if (!axis || typeof axis !== 'object') {{
            return;
          }}
          layout[axisKey] = Object.assign({{}}, axis, {{
            gridcolor: theme.gridColor,
            zerolinecolor: theme.zeroLineColor,
            linecolor: theme.axisLineColor,
            color: theme.fontColor,
            title: Object.assign({{}}, axis.title || {{}}, {{
              font: Object.assign({{}}, ((axis.title || {{}}).font || {{}}), {{ color: theme.fontColor }}),
            }}),
          }});
        }});

        if (Array.isArray(layout.annotations)) {{
          layout.annotations = layout.annotations.map((annotation) => {{
            if (!annotation || typeof annotation !== 'object') {{
              return annotation;
            }}
            const annotationBgcolor = Object.prototype.hasOwnProperty.call(annotation, 'bgcolor')
              ? annotation.bgcolor
              : theme.annotationBgcolor;
            return Object.assign({{}}, annotation, {{
              bgcolor: annotationBgcolor,
              font: Object.assign({{}}, annotation.font || {{}}, {{
                color: remapPlotlyColor(
                  (annotation.font && annotation.font.color) || theme.annotationFontColor,
                  colorRemap,
                ),
              }}),
            }});
          }});
        }}

        if (Array.isArray(layout.shapes)) {{
          layout.shapes = layout.shapes.map((shape) => {{
            if (!shape || typeof shape !== 'object' || !shape.line || typeof shape.line !== 'object') {{
              return shape;
            }}
            return Object.assign({{}}, shape, {{
              line: Object.assign({{}}, shape.line, {{
                color: remapPlotlyColor(shape.line.color, colorRemap),
              }}),
            }});
          }});
        }}

        if (Array.isArray(spec.data)) {{
          spec.data = spec.data.map((trace) => remapPlotlyTrace(trace, colorRemap));
        }}
        spec.layout = layout;
        return spec;
      }};
{visual_runtime_js}

      const parsePlotlySpec = (container) => {{
        const currentTheme = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
        const rawSpec = (
          container.getAttribute(`data-plotly-spec-${{currentTheme}}`)
          || container.getAttribute('data-plotly-spec-light')
          || container.getAttribute('data-plotly-spec')
          || ''
        );
        if (!rawSpec) {{
          return null;
        }}
        try {{
          const spec = JSON.parse(rawSpec);
          return spec && Array.isArray(spec.data) && spec.layout ? spec : null;
        }} catch (_error) {{
          return null;
        }}
      }};

      const renderPlotlyContainer = (container, {{ force = false }} = {{}}) => {{
        if (!window.Plotly) {{
          return false;
        }}
        const baseSpec = parsePlotlySpec(container);
        if (!baseSpec) {{
          showPlotlyRuntimeFallback(container, 'invalid-spec');
          return false;
        }}
        const visualSpec = typeof applyDashboardVisualsToPlotlySpec === 'function'
          ? applyDashboardVisualsToPlotlySpec(baseSpec)
          : baseSpec;
        const chartKey = typeof dashboardChartKeyForContainer === 'function'
          ? dashboardChartKeyForContainer(container)
          : '';
        const markedSpec = typeof applyDashboardPointMarksToPlotlySpec === 'function'
          ? applyDashboardPointMarksToPlotlySpec(visualSpec, chartKey)
          : visualSpec;
        const spec = applyThemeToPlotlySpec(markedSpec);
        const config = Object.assign({{ responsive: true }}, spec.config || {{}});
        try {{
          const ready = container.dataset.plotlyReady === '1';
          if (ready && !force) {{
            return true;
          }}
          const lightboxRender = container === lightboxPlotly ? Symbol() : null;
          if (lightboxRender) lightboxPlotlyRender = lightboxRender;
          const renderResult = ready
            ? window.Plotly.react(container, spec.data, spec.layout, config)
            : window.Plotly.newPlot(container, spec.data, spec.layout, config);
          container.dataset.plotlyReady = '1';
          clearPlotlyRuntimeFallback(container);
          if (renderResult && typeof renderResult.catch === 'function') {{
            renderResult.catch(() => {{
              if (!lightboxRender || lightboxPlotlyRender === lightboxRender) {{
                showPlotlyRuntimeFallback(container, 'render-error');
              }}
            }});
          }}
          if (typeof window.metrolizaInstallVisualSelectionHandlers === 'function') {{
            window.metrolizaInstallVisualSelectionHandlers(container);
          }}
          return true;
        }} catch (_error) {{
          showPlotlyRuntimeFallback(container, 'render-error');
          return false;
        }}
      }};

      const initializePlotlyCharts = () => {{
        if (!window.Plotly) {{
          return false;
        }}
        document.querySelectorAll('.plotly-chart').forEach((container) => {{
          if (container.dataset.plotlyReady === '1') {{
            return;
          }}
          renderPlotlyContainer(container);
        }});
        return true;
      }};

      const refreshPlotlyCharts = () => {{
        if (!window.Plotly) {{
          return;
        }}
        document.querySelectorAll('.plotly-chart[data-plotly-ready="1"]').forEach((container) => {{
          renderPlotlyContainer(container, {{ force: true }});
        }});
      }};
      const refreshOpenLightboxPlotly = () => {{
        if (lightbox && lightbox.open && lightbox.dataset.mode === 'plotly' && lightboxPlotly) {{
          renderPlotlyContainer(lightboxPlotly, {{ force: true }});
          scheduleLightboxPlotlyResize();
        }}
      }};

      const updateThemeControls = () => {{
        const choice = currentThemeChoice();
        document.querySelectorAll('.theme-option').forEach((button) => {{
          const active = button.getAttribute('data-theme-choice') === choice;
          button.setAttribute('aria-pressed', active ? 'true' : 'false');
          button.dataset.active = active ? '1' : '0';
        }});
      }};

      const applyThemeChoice = (choice, {{ persist = false, rerender = true }} = {{}}) => {{
        const normalizedChoice = sanitizeThemeChoice(choice);
        document.documentElement.dataset.themeChoice = normalizedChoice;
        document.documentElement.dataset.theme = resolveTheme(normalizedChoice);
        if (persist) {{
          persistThemeChoice(normalizedChoice);
        }}
        updateThemeControls();
        if (rerender) {{
          refreshPlotlyCharts();
          refreshOpenLightboxPlotly();
        }}
      }};

      const lightbox = document.getElementById('chart-lightbox');
      const lightboxImageShell = document.getElementById('chart-lightbox-image-shell');
      const lightboxImage = document.getElementById('chart-lightbox-image');
      const lightboxPlotlyShell = document.getElementById('chart-lightbox-plotly-shell');
      const lightboxPlotly = document.getElementById('chart-lightbox-plotly');
      const lightboxSnapshotGuidance = document.querySelector('#chart-lightbox-plotly-fallback .lightbox-snapshot-guidance');
      const lightboxCaption = document.getElementById('chart-lightbox-caption');
      const closeButton = document.getElementById('chart-lightbox-close');
      let lightboxPlotlyRender = null;
      let lightboxPlotlyReturnStatus = null;
      let plotlyAttempts = 0;
      const tryInitPlotly = () => {{
        if (initializePlotlyCharts()) {{
          return;
        }}
        if (plotlyAttempts >= 16) {{
          showPlotlyRuntimeUnavailable();
          return;
        }}
        plotlyAttempts += 1;
        window.setTimeout(tryInitPlotly, 250);
      }};
      const setLightboxMode = (mode) => {{
        const plotlyMode = mode === 'plotly';
        if (lightbox) {{
          lightbox.dataset.mode = plotlyMode ? 'plotly' : 'image';
        }}
        if (lightboxImageShell) {{
          lightboxImageShell.hidden = plotlyMode;
        }}
        if (lightboxPlotlyShell) {{
          lightboxPlotlyShell.hidden = !plotlyMode;
        }}
      }};
      const copyPlotlySpecAttributes = (source, destination) => {{
        if (!source || !destination) {{
          return;
        }}
        ['data-plotly-spec-light', 'data-plotly-spec-dark', 'data-plotly-spec', 'data-dashboard-chart-key'].forEach((attribute) => {{
          const value = source.getAttribute(attribute);
          if (value) {{
            destination.setAttribute(attribute, value);
          }} else {{
            destination.removeAttribute(attribute);
          }}
        }});
      }};
      const clearPlotlyInteractionArtifacts = () => {{
        document.querySelectorAll('.dragcover').forEach((overlay) => {{
          overlay.remove();
        }});
        [document.body, document.documentElement].forEach((node) => {{
          if (!node || !node.style) {{
            return;
          }}
          node.style.removeProperty('cursor');
          node.style.removeProperty('user-select');
        }});
      }};
      const clearLightboxPlotly = () => {{
        lightboxPlotlyRender = null;
        if (!lightboxPlotly) {{
          clearPlotlyInteractionArtifacts();
          return;
        }}
        if (window.Plotly && lightboxPlotly.dataset.plotlyReady === '1') {{
          try {{
            window.Plotly.purge(lightboxPlotly);
          }} catch (_error) {{
            // Ignore purge failures during teardown.
          }}
        }}
        clearPlotlyRuntimeFallback(lightboxPlotly);
        lightboxPlotly.dataset.plotlyReady = '0';
        lightboxPlotly.removeAttribute('data-plotly-spec-light');
        lightboxPlotly.removeAttribute('data-plotly-spec-dark');
        lightboxPlotly.removeAttribute('data-plotly-spec');
        delete lightboxPlotly.__metrolizaVisualSelectionHandlers;
        lightboxPlotly.textContent = '';
        clearPlotlyInteractionArtifacts();
      }};
      const resizeLightboxPlotly = () => {{
        if (!window.Plotly || !lightbox || !lightbox.open || lightbox.dataset.mode !== 'plotly'
            || lightboxPlotly?.dataset.plotlyReady !== '1') {{
          return;
        }}
        try {{
          window.Plotly.Plots.resize(lightboxPlotly);
        }} catch (_error) {{
          // Ignore resize failures when the dialog is transitioning.
        }}
      }};
      const scheduleLightboxPlotlyResize = () => {{
        window.requestAnimationFrame(() => {{
          resizeLightboxPlotly();
          window.setTimeout(resizeLightboxPlotly, 90);
        }});
      }};
      const openImageLightbox = (source, caption, trigger) => {{
        if (!lightbox || !lightboxImage) {{
          return;
        }}
        clearPlotlyInteractionArtifacts();
        clearLightboxPlotly();
        setLightboxMode('image');
        lightboxImage.setAttribute('src', source);
        lightboxImage.setAttribute('alt', caption || 'Enlarged chart');
        lightboxCaption.textContent = caption;
        openDashboardDialog(lightbox, trigger);
      }};
      const openPlotlyLightbox = (sourceContainer, caption, trigger) => {{
        if (!lightbox || !lightboxPlotly || !sourceContainer || !parsePlotlySpec(sourceContainer)) {{
          return false;
        }}
        clearPlotlyInteractionArtifacts();
        copyPlotlySpecAttributes(sourceContainer, lightboxPlotly);
        lightboxPlotlyReturnStatus = sourceContainer.closest('.plotly-shell')
          ?.querySelector('.plotly-runtime-fallback') || null;
        const snapshot = sourceContainer.closest('.chart-card')?.querySelector('.chart-image-trigger img');
        lightboxSnapshotGuidance.hidden = !snapshot?.naturalWidth;
        lightboxImage.setAttribute('src', '');
        lightboxImage.setAttribute('alt', '');
        setLightboxMode('plotly');
        lightboxCaption.textContent = caption;
        openDashboardDialog(lightbox, trigger);
        window.requestAnimationFrame(() => {{
          renderPlotlyContainer(lightboxPlotly, {{ force: true }});
          scheduleLightboxPlotlyResize();
        }});
        return true;
      }};
      if (typeof initializeDashboardVisualControls === 'function') {{
        initializeDashboardVisualControls();
      }}
      applyThemeChoice(readStoredThemeChoice(), {{ rerender: false }});
      document.querySelectorAll('.theme-option').forEach((button) => {{
        button.addEventListener('click', () => {{
          applyThemeChoice(button.getAttribute('data-theme-choice') || 'auto', {{ persist: true }});
        }});
      }});
      if (themeMedia) {{
        const onSystemThemeChange = () => {{
          if (currentThemeChoice() === 'auto') {{
            applyThemeChoice('auto');
          }}
        }};
        if (typeof themeMedia.addEventListener === 'function') {{
          themeMedia.addEventListener('change', onSystemThemeChange);
        }} else if (typeof themeMedia.addListener === 'function') {{
          themeMedia.addListener(onSystemThemeChange);
        }}
      }}
      tryInitPlotly();

      if (!lightbox || !lightboxImage || !lightboxCaption || !closeButton) return;

      const resetLightboxState = () => {{
        lightboxCaption.textContent = '';
        lightboxImage.setAttribute('src', '');
        lightboxImage.setAttribute('alt', '');
        clearLightboxPlotly();
        setLightboxMode('image');
        const active = document.activeElement;
        if (lightboxPlotlyReturnStatus && !lightboxPlotlyReturnStatus.hidden
            && (active === document.body || lightbox.contains(active))) {{
          lightboxPlotlyReturnStatus.tabIndex = -1;
          lightboxPlotlyReturnStatus.focus();
        }}
        lightboxPlotlyReturnStatus = null;
      }};

      const closeLightbox = () => {{
        clearPlotlyInteractionArtifacts();
        if (lightbox.open) {{
          closeDashboardDialog(lightbox);
          return;
        }}
        resetLightboxState();
      }};

      document.querySelectorAll('.chart-image-trigger[data-lightbox-route="image"]').forEach((trigger) => {{
        const image = trigger.querySelector('img');
        const snapshot = trigger.closest('.chart-snapshot');
        const showMissingSnapshot = () => {{
          trigger.hidden = true;
          snapshot.querySelector('.chart-snapshot-error').hidden = false;
          const note = snapshot.querySelector('.chart-fallback-note');
          if (note) note.hidden = true;
        }};
        image.addEventListener('error', showMissingSnapshot);
        if (image.complete && !image.naturalWidth) showMissingSnapshot();
        trigger.addEventListener('click', (event) => {{
          const source = trigger.getAttribute('data-image-src') || '';
          const caption = trigger.getAttribute('data-image-caption') || '';
          if (!source || typeof lightbox.showModal !== 'function' || !image.naturalWidth
              || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
          event.preventDefault();
          openImageLightbox(source, caption, trigger);
        }});
        trigger.addEventListener('keydown', (event) => {{
          if (event.key === ' ' && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey
              && typeof lightbox.showModal === 'function' && image.naturalWidth) {{
            event.preventDefault();
            trigger.click();
          }}
        }});
      }});

      document.querySelectorAll('.plotly-expand-trigger[data-lightbox-route="plotly"]').forEach((trigger) => {{
        trigger.addEventListener('click', () => {{
          const plotlyShell = trigger.closest('.plotly-shell');
          const plotlySource = plotlyShell ? plotlyShell.querySelector('.plotly-chart') : null;
          const caption = trigger.getAttribute('data-image-caption') || '';
          if (!plotlySource || !window.Plotly) {{
            return;
          }}
          openPlotlyLightbox(plotlySource, caption, trigger);
        }});
      }});

      closeButton.addEventListener('click', closeLightbox);
      bindDashboardComponentKeys(lightbox, {{ close: closeButton }});
      lightbox.addEventListener('close', resetLightboxState);
      lightbox.addEventListener('click', (event) => {{
        if (event.target === lightbox) closeLightbox();
      }});
      window.addEventListener('resize', () => {{
        if (!window.Plotly) return;
        document.querySelectorAll('.plotly-chart[data-plotly-ready="1"]').forEach((container) => {{
          window.Plotly.Plots.resize(container);
        }});
        scheduleLightboxPlotlyResize();
      }});
    }})();
  </script>
</body>
</html>
"""


def _report_scope_manifest(report_scope, warnings):
    return {"report_scope": report_scope, "report_warnings": warnings} if report_scope else {}


def _render_baseline_comparison(rows: Sequence[tuple[str, str | int | float]]) -> str:
    if not rows:
        return ""
    markup = "".join(f"<tr><td>{html.escape(label)}</td><td>{html.escape(str(value))}</td></tr>" for label, value in rows)
    return (
        '<section id="baseline-comparison" class="measurement-section" aria-labelledby="baseline-comparison-title">'
        '<h2 id="baseline-comparison-title">Baseline comparison</h2>'
        f'<table class="summary-table">{markup}</table></section>'
    )


def _render_report_scope(manifest: dict[str, Any]) -> str:
    scope = manifest.get("report_scope")
    if not scope:
        return ""
    main_labels = ("Source database", "Report scope", "Filters", "Grouping")

    def field(label, value):
        display = ("Yes" if value else "No") if isinstance(value, bool) else str(value)
        return f"<dt>{html.escape(label)}</dt><dd>{html.escape(display)}</dd>"

    overview = "".join(field(label, scope[label]) for label in main_labels if label in scope)
    settings = "".join(field(label, value) for label, value in scope.items() if label not in main_labels)
    warnings = manifest.get("report_warnings") or ()
    warning_markup = ""
    if warnings:
        warning_items = "".join(f"<li>{html.escape(str(warning))}</li>" for warning in warnings)
        warning_markup = f'<p class="runtime-note"><strong>Warnings</strong></p><ul>{warning_items}</ul>'
    if not manifest.get("chart_count"):
        warning_markup += '<p class="runtime-note">No charts were generated for the selected scope.</p>'
    return (
        '<section class="measurement-section report-scope" aria-labelledby="report-scope-title">'
        f'<h2 id="report-scope-title">Report scope</h2><dl>{overview}</dl>{warning_markup}'
        f'<details><summary>Analysis settings</summary><dl>{settings}</dl></details></section>'
    )


def _render_overview_cards(manifest: dict[str, Any]) -> str:
    group_analysis = manifest.get("group_analysis") or {}
    cards = [
        ("Sections", str(manifest.get("section_count") or 0), False),
        ("Charts", str(manifest.get("chart_count") or 0), False),
    ]
    metrics = group_analysis.get("metrics") or []
    if metrics:
        cards.append(("Group metrics", str(len(metrics)), False))
    return '<div class="overview-grid">' + "".join(
        f'<div class="metric-card"><div class="metric-label">{html.escape(label)}</div><div class="metric-value">{value if is_markup else html.escape(value)}</div></div>'
        for label, value, is_markup in cards
    ) + '</div>'


def _format_generated_card_value(generated_at: Any) -> str:
    text = str(generated_at or "n/a").strip() or "n/a"
    if text == "n/a":
        escaped = html.escape(text)
        return f'<span class="metric-value-line">{escaped}</span>'

    if "T" in text:
        date_part, time_part = text.split("T", 1)
    elif " " in text:
        date_part, time_part = text.split(" ", 1)
    else:
        escaped = html.escape(text)
        return f'<span class="metric-value-line">{escaped}</span>'

    date_markup = html.escape(date_part.strip() or "n/a")
    normalized_time_part = re.sub(r"(Z|[+-]\d{2}:\d{2})$", "", time_part.strip()).strip() or "n/a"
    time_markup = html.escape(normalized_time_part)
    return (
        f'<span class="metric-value-line">{date_markup}</span>'
        f'<span class="metric-value-line">{time_markup}</span>'
    )


def _render_diagnostics(lines: list[str]) -> str:
    return ""


def _render_section(section: dict[str, Any]) -> str:
    pills = [
        f"Sample size: {int(section.get('sample_size') or 0)}",
        f"Grouping: {'on' if section.get('grouping_applied') else 'off'}",
    ]
    limits = section.get("limits") or {}
    for label, key in (("Nominal", "nominal"), ("LSL", "lsl"), ("USL", "usl")):
        value = limits.get(key)
        if value is not None:
            pills.append(f"{label}: {value}")
    if section.get("reference"):
        pills.append(f"Reference: {section['reference']}")
    if section.get("axis"):
        pills.append(f"Axis: {section['axis']}")
    pill_markup = "".join(f'<span class="pill">{html.escape(str(pill))}</span>' for pill in pills)
    back_button = render_back_to_dashboard_start()
    metadata_rows = section.get("metadata_rows") or []
    metadata_panel = ""
    if metadata_rows:
        metadata_panel = (
            '<div class="detail-grid section-detail-grid">'
            f'{_render_detail_panel("Report metadata", _render_detail_cards(metadata_rows))}'
            '</div>'
        )
    summary_rows = section.get("summary_rows") or []
    summary_table = ""
    if summary_rows:
        rows_markup = "".join(
            f"<tr><td>{html.escape(clean_dashboard_copy(row['label']))}</td>"
            f"<td>{html.escape(clean_dashboard_copy(row['value']))}</td></tr>"
            for row in summary_rows
        )
        summary_table = f'<table class="summary-table">{rows_markup}</table>'
    chart_blocks = "".join(_render_chart_card(chart) for chart in (section.get("charts") or []))
    section_header = render_section_header(
        section.get("header") or section["id"],
        section.get("subtitle") or "Extended summary output",
        actions=f'<div class="pill-row">{pill_markup}</div>{back_button}',
    )
    return (
        f'<section id="{html.escape(section["id"])}" class="measurement-section">'
        f'{section_header}'
        f'{metadata_panel}'
        f'{summary_table}'
        f'<div class="chart-grid">{chart_blocks}</div>'
        f'</section>'
    )


def _render_plotly_shell(chart: dict[str, Any]) -> str:
    plotly_spec = chart.get("plotly_spec")
    if not isinstance(plotly_spec, dict) or not plotly_spec:
        return ""

    light_spec = plotly_spec.get("light") if isinstance(plotly_spec.get("light"), dict) else None
    dark_spec = plotly_spec.get("dark") if isinstance(plotly_spec.get("dark"), dict) else None
    if light_spec is None and "data" in plotly_spec and "layout" in plotly_spec:
        light_spec = plotly_spec
        dark_spec = plotly_spec
    if light_spec is None:
        return ""
    if dark_spec is None:
        dark_spec = light_spec

    spec_json_light = html.escape(json.dumps(light_spec, ensure_ascii=False, separators=(",", ":")))
    spec_json_dark = html.escape(json.dumps(dark_spec, ensure_ascii=False, separators=(",", ":")))
    title = str(chart.get("title") or chart.get("chart_type") or "chart")
    chart_key = str(
        chart.get("plotly_chart_key")
        or chart.get("id")
        or f"{chart.get('chart_type') or 'chart'}:{title}"
    )
    return (
        '<div class="plotly-shell">'
        '<div class="plotly-shell-header">'
        '<div class="plotly-shell-copy">'
        '<span class="plotly-kicker">Interactive chart</span>'
        '<span class="plotly-shell-note">Zoom, pan, and inspect values in this saved dashboard.</span>'
        '</div>'
        '<div class="plotly-actions">'
        f'<button type="button" class="plotly-expand-trigger" data-lightbox-route="plotly" aria-haspopup="dialog" aria-controls="chart-lightbox" aria-label="Open larger view: {html.escape(title)}" data-image-caption="{html.escape(title)}">Open large view</button>'
        '</div>'
        '</div>'
        f'<div class="plotly-chart" role="group" '
        f'aria-label="Interactive chart: {html.escape(title)}" '
        f'data-dashboard-chart-key="{html.escape(chart_key)}" '
        f'data-plotly-spec-light="{spec_json_light}" data-plotly-spec-dark="{spec_json_dark}"></div>'
        '<p class="plotly-runtime-fallback" role="status" aria-live="polite" hidden>'
        'The interactive chart could not be loaded in this saved dashboard.</p>'
        '</div>'
    )


def _render_chart_snapshot(chart: dict[str, Any], *, interactive_available: bool) -> str:
    image_path = str(chart.get("image_path") or "").strip()
    if not image_path:
        return ""

    title = str(chart.get("title") or chart.get("chart_type") or "chart")
    fallback_note = (
        '<p class="chart-fallback-note">Image snapshot.</p>'
        if interactive_available
        else ""
    )
    wrapper_class = "chart-snapshot chart-fallback-shell" if interactive_available else "chart-snapshot"
    return (
        f'<div class="{wrapper_class}">'
        f'<a href="{html.escape(image_path)}" class="chart-image-trigger" aria-label="Open larger view: {html.escape(title)}" '
        'data-lightbox-route="image" aria-haspopup="dialog" aria-controls="chart-lightbox" '
        f'data-image-src="{html.escape(image_path)}" '
        f'data-image-caption="{html.escape(title)}">'
        f'<img src="{html.escape(image_path)}" alt="{html.escape(title)}">'
        '</a>'
        f'{fallback_note}'
        '<p class="chart-snapshot-error runtime-note" role="status" hidden>'
        'This image snapshot could not load. Check that the dashboard assets folder is available.</p>'
        '</div>'
    )


def _render_chart_card(chart: dict[str, Any], *, clean_copy=clean_dashboard_copy) -> str:
    chart_note = clean_copy(chart.get("note"))
    note_markup = (
        f'<p class="chart-note">{html.escape(chart_note)}</p>'
        if chart_note
        else ""
    )
    chart_type = str(chart.get("chart_type") or "").strip().lower()
    detail_markup = ""
    if chart_type != "histogram":
        detail_markup = _render_chart_payload_details(chart.get("payload_details") or {})
    plotly_markup = _render_plotly_shell(chart)
    snapshot_markup = _render_chart_snapshot(chart, interactive_available=bool(plotly_markup))
    return (
        '<article class="chart-card">'
        '<header>'
        f'<div class="chart-meta-row"><span>{html.escape(str(chart.get("chart_type") or "chart"))}</span></div>'
        f'<h3>{html.escape(str(chart.get("title") or ""))}</h3>'
        f'{note_markup}'
        '</header>'
        f'{plotly_markup}'
        f'{snapshot_markup}'
        f'{detail_markup}'
        '</article>'
    )


def _render_chart_payload_details(details: dict[str, Any]) -> str:
    if not isinstance(details, dict) or not details:
        return ""

    panels = []
    summary_rows = details.get("summary_stats_table") if isinstance(details.get("summary_stats_table"), dict) else {}
    rendered_summary_rows = _normalize_summary_rows(summary_rows.get("rows"))
    if rendered_summary_rows:
        panels.append(
            _render_detail_panel(
                summary_rows.get("title") or "Statistics",
                _render_detail_cards(rendered_summary_rows),
            )
        )

    annotations = _normalize_summary_rows(details.get("annotations"))
    if annotations:
        panels.append(_render_detail_panel("Annotations", _render_detail_cards(annotations)))

    spec_lines = _normalize_summary_rows(details.get("specification_lines"))
    if spec_lines:
        panels.append(_render_detail_panel("Specification Lines", _render_detail_cards(spec_lines)))

    overlay_meta = details.get("modeled_overlays") if isinstance(details.get("modeled_overlays"), dict) else {}
    overlay_rows = [str(item) for item in (overlay_meta.get("rows") or []) if str(item).strip()]
    if overlay_rows:
        panels.append(_render_detail_panel("Modeled Overlays", _render_text_list(overlay_rows)))

    context_rows = _normalize_summary_rows(
        [
            ("Samples", details.get("sample_count")),
            ("Bins", details.get("bin_count")),
            ("Axis X", ((details.get("axis_labels") or {}).get("x") if isinstance(details.get("axis_labels"), dict) else "")),
            ("Axis Y", ((details.get("axis_labels") or {}).get("y") if isinstance(details.get("axis_labels"), dict) else "")),
            ("LSL", ((details.get("limits") or {}).get("lsl") if isinstance(details.get("limits"), dict) else None)),
            ("Nominal", ((details.get("limits") or {}).get("nominal") if isinstance(details.get("limits"), dict) else None)),
            ("USL", ((details.get("limits") or {}).get("usl") if isinstance(details.get("limits"), dict) else None)),
        ]
    )
    if context_rows:
        panels.append(_render_detail_panel("Context", _render_detail_cards(context_rows)))

    return f'<div class="detail-grid">{"".join(panels)}</div>' if panels else ""


def _render_detail_panel(title: str, content: str) -> str:
    return f'<section class="detail-panel"><h4>{html.escape(clean_dashboard_copy(title))}</h4>{content}</section>'


def _render_detail_cards(rows: list[dict[str, str]], *, clean_copy=clean_dashboard_copy) -> str:
    if not rows:
        return ""
    cards = "".join(
        f'<div class="detail-card"><div class="detail-card-label">{html.escape(clean_dashboard_copy(row["label"]))}</div>'
        f'<div class="detail-card-value">{html.escape(clean_copy(row["value"]))}</div></div>'
        for row in rows
    )
    return f'<div class="detail-cards">{cards}</div>'


def _render_summary_table(rows: list[dict[str, str]], *, clean_copy=clean_dashboard_copy) -> str:
    if not rows:
        return ""
    rows_markup = "".join(
        f"<tr><td>{html.escape(clean_dashboard_copy(row['label']))}</td>"
        f"<td>{html.escape(clean_copy(row['value']))}</td></tr>"
        for row in rows
    )
    return f'<table class="detail-table">{rows_markup}</table>'


def _render_text_list(items: list[str], *, clean_copy=clean_dashboard_copy,
                      hide_copy=should_hide_dashboard_debug_text) -> str:
    if not items:
        return ""
    rows = "".join(
        f"<li>{html.escape(cleaned)}</li>"
        for item in items
        if (cleaned := clean_copy(item)) and not hide_copy(item)
    )
    return f'<ul class="detail-list">{rows}</ul>' if rows else ""


def _render_group_warning_panel(group_analysis, *, clean_copy, hide_copy):
    details = _render_data_table(
        group_analysis.get("warning_details") or {},
        literal_columns=("Warning", "Characteristic", "Group", "Group ID"),
    )
    if details:
        return _render_detail_panel("Warning details", details)
    messages = _render_text_list(
        [str(item) for item in (group_analysis.get("warning_messages") or []) if str(item).strip()],
        clean_copy=clean_copy, hide_copy=hide_copy,
    )
    return _render_detail_panel("Warnings", messages) if messages else ""


def _render_group_analysis(group_analysis: dict[str, Any]) -> str:
    if not isinstance(group_analysis, dict) or not group_analysis:
        return ""

    pills = []
    if group_analysis.get("analysis_level"):
        pills.append(f"Level: {group_analysis['analysis_level']}")
    if group_analysis.get("effective_scope"):
        pills.append(f"Scope: {group_analysis['effective_scope']}")
    metrics = group_analysis.get("metrics") or []
    pills.append(f"Metrics: {len(metrics)}")
    pill_markup = "".join(f'<span class="pill">{html.escape(item)}</span>' for item in pills)

    definitions = group_analysis.get("group_definitions")
    clean_copy, hide_copy = _group_analysis_copy_functions(
        row["Group"] for row in (definitions or {}).get("rows") or ()
    )
    summary_table = _render_summary_table(group_analysis.get("summary_rows") or [], clean_copy=clean_copy)
    definition_panel = _render_detail_panel(
        "Group definitions",
        _render_data_table(definitions, literal_columns=("Group", "Group ID", "Role", "Color")),
    ) if definitions else ""
    warning_panel = _render_group_warning_panel(group_analysis, clean_copy=clean_copy, hide_copy=hide_copy)

    histogram_skip = group_analysis.get("histogram_skip_summary") if isinstance(group_analysis.get("histogram_skip_summary"), dict) else {}
    histogram_block = ""
    if histogram_skip.get("applies"):
        histogram_rows = _normalize_summary_rows(
            [("Skipped histograms", histogram_skip.get("count"))] + [
                (row.get("label"), row.get("value"))
                for row in (histogram_skip.get("reason_rows") or [])
            ]
        )
        histogram_block = _render_detail_panel("Histogram coverage", _render_summary_table(histogram_rows))

    skip_message = ""
    if group_analysis.get("skip_reason_message"):
        skip_message = f'<p class="chart-note">{html.escape(group_analysis["skip_reason_message"])}</p>'

    metric_nav = ""
    if metrics:
        metric_nav = render_section_nav(
            [
                {"id": str(metric.get("id") or ""), "label": str(metric.get("metric") or "Metric")}
                for metric in metrics
            ]
        )

    metrics_markup = "".join(
        _render_group_analysis_metric(metric, clean_copy=clean_copy, hide_copy=hide_copy)
        for metric in metrics
    )
    details_row = ""
    if warning_panel or histogram_block:
        details_row = f'<div class="detail-grid">{warning_panel}{histogram_block}</div>'

    return (
        '<section id="group-analysis" class="measurement-section">'
        '<div class="section-top"><div><h2>Group comparison</h2>'
        '<div class="section-meta">Compare grouped measurements by metric. Start with the '
        'summary and recommended action, then open detailed tables when needed.</div></div>'
        f'<div class="pill-row">{pill_markup}</div></div>'
        f'{GROUP_COMPARISON_SCOPE}'
        f'{skip_message}'
        f'{summary_table}'
        f'{definition_panel}'
        f'{details_row}'
        f'{metric_nav}'
        f'<div class="metric-stack">{metrics_markup}</div>'
        '</section>'
    )


def _render_group_analysis_metric(metric: dict[str, Any], *,
                                  clean_copy=clean_dashboard_copy,
                                  hide_copy=should_hide_dashboard_debug_text) -> str:
    summary_rows = metric.get("summary_rows") or []
    takeaways = metric.get("takeaways") or []
    descriptive_stats = metric.get("descriptive_stats") or {}
    combined_sample = metric.get("combined_sample") or {}
    pairwise_rows = metric.get("pairwise_rows") or {}
    distribution_difference = metric.get("distribution_difference") or []
    distribution_pairwise_rows = metric.get("distribution_pairwise_rows") or {}
    plots = metric.get("plots") or []

    pills = [f"Groups: {int(metric.get('group_count') or 0)}"]
    if metric.get("reference"):
        pills.append(f"Reference: {metric['reference']}")
    pill_markup = "".join(f'<span class="pill">{html.escape(item)}</span>' for item in pills)
    back_button = render_back_to_section("group-analysis", "Back to group comparison")

    cautions_markup = _render_text_list(
        metric.get("cautions") or [], clean_copy=clean_copy, hide_copy=hide_copy,
    )
    summary_panels = [
        _render_detail_panel(title, content)
        for title, content in (
            ("Key takeaways", _render_detail_cards(takeaways, clean_copy=clean_copy)),
            ("Metric summary", _render_summary_table(summary_rows, clean_copy=clean_copy)),
            ("Cautions", cautions_markup),
        )
        if content
    ]
    summary_grid_markup = (
        f'<div class="metric-summary-grid detail-grid">{"".join(summary_panels)}</div>'
        if summary_panels
        else ""
    )

    raw_table_sections = []
    group_columns = (
        "metric", "Metric", "group", "group_a", "group_b", "Group A", "Group B", "group_a_id", "group_b_id"
    )
    for title, table in (
        ("Descriptive stats", descriptive_stats),
        ("Combined sample", combined_sample),
        ("Pairwise comparisons", pairwise_rows),
    ):
        if table.get("rows"):
            raw_table_sections.append(
                f'<div class="subsection-title">{title}</div>'
                + _render_data_table(table, literal_columns=group_columns, clean_copy=clean_copy)
            )
    if distribution_difference:
        raw_table_sections.append(
            '<div class="subsection-title">Distribution difference</div>'
            + _render_summary_table(distribution_difference, clean_copy=clean_copy)
        )
    if distribution_pairwise_rows.get("rows"):
        raw_table_sections.append(
            '<div class="subsection-title">Distribution pairwise comparison</div>'
            + _render_data_table(distribution_pairwise_rows, literal_columns=group_columns, clean_copy=clean_copy)
        )

    plot_markup = ""
    if plots:
        plot_markup = '<div class="subsection-title">Plots</div><div class="chart-grid">' + "".join(
            _render_chart_card(chart, clean_copy=clean_copy) for chart in plots
        ) + "</div>"

    raw_tables_markup = ""
    if raw_table_sections:
        raw_tables_markup = (
            '<details class="metric-details">'
            '<summary>Detailed tables</summary>'
            f'{"".join(raw_table_sections)}'
            '</details>'
        )

    return (
        f'<article id="{html.escape(metric.get("id") or "")}" class="metric-block">'
        f'<div class="section-top"><div><h3>{html.escape(str(metric.get("metric") or "Metric"))}</h3></div>'
        f'<div class="section-actions"><div class="pill-row">{pill_markup}</div>{back_button}</div></div>'
        f'{summary_grid_markup}'
        f'{plot_markup}'
        f'{raw_tables_markup}'
        '</article>'
    )


def _render_data_table(table_meta: dict[str, Any], *, literal_columns: tuple[str, ...] = (),
                       clean_copy=clean_dashboard_copy) -> str:
    columns = table_meta.get("columns") or []
    rows = table_meta.get("rows") or []
    if not columns or not rows:
        return ""
    header_markup = "".join(
        f"<th>{html.escape(clean_dashboard_copy(column.get('label') or ''))}</th>"
        for column in columns
    )

    cell_titles = table_meta.get("cell_titles") or []

    def display_cell(index, row, key):
        value = row.get(key) or ''
        content = html.escape(str(value) if key in literal_columns else clean_copy(value))
        title = cell_titles[index].get(key) if index < len(cell_titles) else None
        hint = f' title="{html.escape(title)}"' if title else ""
        return f"<td{hint}>{content}</td>"

    row_markup = "".join(
        "<tr>" + "".join(
            display_cell(index, row, column.get('key'))
            for column in columns
        ) + "</tr>"
        for index, row in enumerate(rows)
    )
    return f'<div class="table-shell"><table class="data-table"><thead><tr>{header_markup}</tr></thead><tbody>{row_markup}</tbody></table></div>'
