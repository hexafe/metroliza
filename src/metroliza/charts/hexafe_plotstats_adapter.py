"""Narrow adapter for histogram rendering through hexafe-plotstats."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field, replace
from io import BytesIO
import math
import re
from threading import Lock
from typing import Any

import numpy as np

from metroliza.shared.env_utils import FALSE_VALUES, TRUE_VALUES, env_bool
from metroliza.charts.chart_numeric_helpers import finite_array as _finite_array
from metroliza.charts.chart_numeric_helpers import finite_float_list as _finite_float_list
from metroliza.charts.dashboard_plotly_visuals import apply_dashboard_visual_settings
from metroliza.charts.distribution_iqr_plotly_specs import build_distribution_iqr_plotly_spec
from metroliza.charts.export_chart_payload_helpers import build_histogram_table_data
from metroliza.charts.matplotlib_runtime import serialize_matplotlib_render
from metroliza.charts.plotly_stat_helpers import (
    format_group_statistics_trace_name as _format_group_statistics_trace_name,
    legend_only_reference_trace as _legend_only_reference_trace,
    payload_distribution_series as _payload_distribution_series,
    stat_legend_prefix as _stat_legend_prefix,
    strip_group_count_suffix as _strip_group_count_suffix,
)
from metroliza.charts.summary_plot_palette import SUMMARY_PLOT_PALETTE
from metroliza.charts.value_formatting import format_metrology_legend_value as _shared_format_metrology_legend_value

PLOTSTATS_EXPORT_CHARTS_ENV_VAR = "METROLIZA_PLOTSTATS_EXPORT_CHARTS"
_PLOTSTATS_DISABLED_VALUES = {"0", "false", "no", "off", "disabled", "metroliza", "legacy"}
_PLOTSTATS_ENABLED_VALUES = TRUE_VALUES | frozenset({"all", "*"})
_HISTOGRAM_TABLE_CACHE_MAX_ENTRIES = 64
_HISTOGRAM_TABLE_CACHE_MAX_BYTES = 8 * 1024 * 1024
_PLOTLY_GROUP_COLORWAY = (
    SUMMARY_PLOT_PALETTE["distribution_foreground"],
    "#D55E00",
    "#009E73",
    SUMMARY_PLOT_PALETTE["outlier"],
    SUMMARY_PLOT_PALETTE["central_tendency"],
    SUMMARY_PLOT_PALETTE["distribution_base"],
)


@dataclass(frozen=True)
class HistogramStatsTable:
    """Display-ready histogram statistics rows."""

    title: str
    rows: tuple[tuple[str, str], ...]
    backend: str = "metroliza"

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "backend": self.backend,
            "rows": [{"label": label, "value": value} for label, value in self.rows],
        }


@dataclass
class _HistogramTableCache:
    rows: dict[tuple[bytes, str | None, str | None], tuple[tuple[str, str], ...]]
    fits: dict[tuple[Any, ...], Any] = field(default_factory=dict)
    payload_bytes: int = 0
    lock: Any = field(default_factory=Lock)


_histogram_table_cache: ContextVar[_HistogramTableCache | None] = ContextVar(
    "histogram_table_cache", default=None
)


@contextmanager
def histogram_stats_request():
    """Reuse table rows and distribution fits only within one analytics request.

    Each nested request owns a separate cache: bounded table rows and compact
    fit results without source populations. Reset and clear on every exit,
    including cancellation; source validation remains outside this helper.
    """
    cache = _HistogramTableCache(rows={})
    token = _histogram_table_cache.set(cache)
    try:
        yield
    finally:
        _histogram_table_cache.reset(token)
        cache.rows.clear()
        cache.fits.clear()
        cache.payload_bytes = 0


def _request_histogram_table_rows(
    values: np.ndarray, *, lsl: float | None, usl: float | None,
) -> tuple[tuple[str, str], ...]:
    cache = _histogram_table_cache.get()
    if cache is None or values.nbytes > _HISTOGRAM_TABLE_CACHE_MAX_BYTES:
        return _histogram_table_rows_from_plotstats(values, lsl=lsl, usl=usl)
    # _finite_values supplies one-dimensional float64 data. The complete byte
    # snapshot preserves values and order independently of mutable caller state.
    # The underlying helper has a fixed full-fit configuration; only limits vary.
    key = (
        values.tobytes(),
        None if lsl is None else float(lsl).hex(),
        None if usl is None else float(usl).hex(),
    )
    with cache.lock:
        if key in cache.rows:
            return cache.rows[key]
    rows = _histogram_table_rows_from_plotstats(values, lsl=lsl, usl=usl)
    payload_bytes = len(key[0]) + sum(len(text.encode("utf-8")) for row in rows for text in row)
    with cache.lock:
        if (rows and key not in cache.rows and len(cache.rows) < _HISTOGRAM_TABLE_CACHE_MAX_ENTRIES
                and cache.payload_bytes + payload_bytes <= _HISTOGRAM_TABLE_CACHE_MAX_BYTES):
            cache.rows[key] = rows
            cache.payload_bytes += payload_bytes
    return rows


@dataclass(frozen=True)
class HistogramRenderResult:
    """Rendered histogram image and the stats table embedded in it."""

    png_bytes: bytes
    backend: str
    stats_table: HistogramStatsTable


@dataclass(frozen=True)
class ChartArtifactPngResult:
    """Rendered chart image generated by the plotstats artifact adapter."""

    png_bytes: bytes
    backend: str
    artifact: Mapping[str, Any]


def plotstats_export_charts_enabled() -> bool:
    """Return whether Metroliza should route export chart artifacts through plotstats.

    Plotstats is the default export/dashboard chart path. Operators can set
    ``METROLIZA_PLOTSTATS_EXPORT_CHARTS=0`` or another disabled value to force
    the legacy Metroliza/native renderer path for diagnostics or rollback.
    """

    return env_bool(
        PLOTSTATS_EXPORT_CHARTS_ENV_VAR,
        default=True,
        true_values=_PLOTSTATS_ENABLED_VALUES,
        false_values=FALSE_VALUES | frozenset(_PLOTSTATS_DISABLED_VALUES),
    )


def metroliza_dashboard_plotstats_theme() -> dict[str, Any]:
    """Return serializable plotstats theme tokens aligned to Metroliza dashboards."""

    return {
        "name": "metroliza_dashboard",
        "font_family": 'Aptos, "Segoe UI", "Helvetica Neue", sans-serif',
        "font_size": 12,
        "colors": {
            "background": "#ffffff",
            "plot_background": "#ffffff",
            "text": "#1f2933",
            "muted_text": "#687385",
            "grid": SUMMARY_PLOT_PALETTE["grid"],
            "axis": SUMMARY_PLOT_PALETTE["axis_spine"],
            "bar": SUMMARY_PLOT_PALETTE["distribution_base"],
            "bar_outline": SUMMARY_PLOT_PALETTE["distribution_foreground"],
            "fit": SUMMARY_PLOT_PALETTE["central_tendency"],
            "spec_limit": SUMMARY_PLOT_PALETTE["spec_limit"],
            "nominal": SUMMARY_PLOT_PALETTE["central_tendency"],
            "colorway": list(_PLOTLY_GROUP_COLORWAY),
        },
        "visual": {
            "series": {
                "palette": list(_PLOTLY_GROUP_COLORWAY),
                "marker_symbols": [],
                "patterns": [],
                "auto_distinguish": False,
            },
            "stat_lines": {
                "accent_by_stat": False,
            },
        },
    }


def build_dashboard_plotly_spec(
    payload: Mapping[str, Any],
    *,
    title: str,
    theme: str | Mapping[str, Any] | None = None,
    static: bool = True,
    preview_only: bool = False,
) -> dict[str, Any] | None:
    """Build a bounded Plotly spec through hexafe-plotstats dashboard adapters.

    The package dependency is optional at import time for development and tests.
    Callers keep their existing static-image fallback when this returns ``None``.
    Only settings previews opt into discarding unused artifact fit tables.
    """

    preview_only = preview_only and _plain_preview_histogram_inputs(payload, title=title)
    payload = _payload_with_active_statistical_limits(payload)
    payload = _payload_with_resolved_histogram_bin_count(payload)
    payload_type = str(payload.get("type") or "").strip().casefold()
    if payload_type in {"distribution", "iqr"}:
        spec = build_distribution_iqr_plotly_spec(
            payload,
            title=title,
            chart_type=payload_type,
            static=static,
            theme=theme,
        )
        if spec:
            normalized = _normalize_dashboard_plotly_spec(spec)
            apply_dashboard_visual_settings(normalized, payload=payload, theme=theme)
            return normalized

    if plotstats_export_charts_enabled():
        spec = build_plotstats_dashboard_spec(
            payload,
            title=title,
            theme="light" if isinstance(theme, Mapping) else str(theme or "light"),
            static=static,
            _histogram_bins_resolved=_plain_histogram_payload(payload),
            _preview_only=preview_only,
        )
        if spec:
            return spec

    try:
        from hexafe_plotstats.adapters import plotly_spec_from_metroliza_dashboard_payload
    except Exception:
        return _fallback_dashboard_plotly_spec(payload, title=title, static=static)

    try:
        spec = plotly_spec_from_metroliza_dashboard_payload(
            payload,
            title=title,
            theme=theme or metroliza_dashboard_plotstats_theme(),
            static=static,
        )
    except Exception:
        return _fallback_dashboard_plotly_spec(payload, title=title, static=static)
    if not isinstance(spec, dict):
        return _fallback_dashboard_plotly_spec(payload, title=title, static=static)
    data = spec.get("data")
    if not isinstance(data, list) or not data:
        return _fallback_dashboard_plotly_spec(payload, title=title, static=static)
    layout = spec.get("layout") if isinstance(spec.get("layout"), dict) else {}
    config = spec.get("config") if isinstance(spec.get("config"), dict) else {}
    raw_spec = {
        "data": data,
        "layout": layout,
        "config": config,
        "metadata": spec.get("metadata") if isinstance(spec.get("metadata"), dict) else {},
    }
    _normalize_payload_limit_trace_labels(raw_spec, payload)
    _apply_payload_histogram_bins_to_spec(raw_spec, payload)
    _normalize_payload_group_stat_trace_names(raw_spec, payload)
    _ensure_group_histogram_mean_annotations(raw_spec, payload)
    normalized = _normalize_dashboard_plotly_spec(raw_spec)
    _normalize_scatter_trend_dashboard_spec(normalized, payload)
    apply_dashboard_visual_settings(normalized, payload=payload, theme=theme)
    return normalized


def _fallback_dashboard_plotly_spec(
    payload: Mapping[str, Any],
    *,
    title: str,
    static: bool,
) -> dict[str, Any] | None:
    payload_type = str(payload.get("type") or "").strip().casefold()
    if payload_type == "histogram":
        return _fallback_histogram_plotly_spec(payload, title=title, static=static)
    if payload_type in {"distribution", "iqr"}:
        spec = build_distribution_iqr_plotly_spec(
            payload,
            title=title,
            chart_type=payload_type,
            static=static,
            theme=metroliza_dashboard_plotstats_theme(),
        )
        return _normalize_dashboard_plotly_spec(spec) if spec else None
    return None


def _fallback_histogram_plotly_spec(
    payload: Mapping[str, Any],
    *,
    title: str,
    static: bool,
) -> dict[str, Any] | None:
    groups = _histogram_payload_groups(payload)
    all_values = np.concatenate([values for _label, values in groups]) if groups else np.asarray([])
    all_values = all_values[np.isfinite(all_values)]
    if not groups or all_values.size == 0:
        return None

    bin_count = _resolved_bin_count(all_values, bin_count=_payload_int(payload.get("bin_count")))
    _counts, bin_edges = np.histogram(all_values, bins=max(1, bin_count))
    centers = ((bin_edges[:-1] + bin_edges[1:]) / 2.0).tolist()
    widths = np.diff(bin_edges).tolist()
    traces: list[dict[str, Any]] = []
    for index, (label, values) in enumerate(groups):
        counts, _edges = np.histogram(values, bins=bin_edges)
        denominator = max(int(values.size), 1)
        y_values = (counts / denominator).astype(float).tolist()
        customdata = [
            [float(start), float(end), int(count), f"{start:.4g}..{end:.4g}"]
            for start, end, count in zip(bin_edges[:-1], bin_edges[1:], counts, strict=False)
        ]
        traces.append(
            {
                "type": "bar",
                "name": str(label),
                "x": centers,
                "y": y_values,
                "width": widths,
                "opacity": 0.72 if len(groups) > 1 else 0.9,
                "marker": {"color": _PLOTLY_GROUP_COLORWAY[index % len(_PLOTLY_GROUP_COLORWAY)]},
                "customdata": customdata,
                "hovertemplate": (
                    "bin=%{customdata[0]:.4g}..%{customdata[1]:.4g}<br>"
                    "frequency=%{y:.2%}<br>"
                    "count=%{customdata[2]}<extra></extra>"
                ),
            }
        )
    mean_precision = _mean_precision_from_payload(payload)
    traces.extend(
        _histogram_reference_traces(
            all_values,
            limits=payload.get("limits"),
            mean_precision=mean_precision,
        )
    )

    style = payload.get("style") if isinstance(payload.get("style"), Mapping) else {}
    x_label = str(style.get("axis_label_x") or payload.get("x_label") or "Value")
    histogram_kind = "grouped_histogram" if len(groups) > 1 else "histogram"
    spec = {
        "data": traces,
        "layout": {
            "title": {"text": title},
            "barmode": "overlay" if len(groups) > 1 else "relative",
            "xaxis": {"title": {"text": x_label}},
            "yaxis": {"title": {"text": "Frequency (%)"}},
            "legend": {"orientation": "h"},
        },
        "config": {"responsive": True, "displaylogo": False, "staticPlot": bool(static)},
        "metadata": {
            "kind": histogram_kind,
            "histogram_y_mode": "percent",
            "mean_precision": mean_precision,
        },
    }
    _ensure_group_histogram_mean_annotations(spec, payload)
    return _normalize_dashboard_plotly_spec(spec)


def _histogram_payload_groups(payload: Mapping[str, Any]) -> list[tuple[str, np.ndarray]]:
    raw_groups = payload.get("groups")
    groups: list[tuple[str, np.ndarray]] = []
    if isinstance(raw_groups, list):
        for index, item in enumerate(raw_groups, start=1):
            if not isinstance(item, Mapping):
                continue
            values = _finite_values(item.get("values"))
            if values.size:
                groups.append((str(item.get("group") or f"Group {index}"), values))
        return groups
    values = _finite_values(payload.get("values"))
    return [("Frequency", values)] if values.size else []


def _histogram_reference_traces(
    values: np.ndarray,
    *,
    limits: Any,
    mean_precision: int | None = None,
) -> list[dict[str, Any]]:
    reference_values: list[tuple[str, float | None, str]] = [
        ("Min", float(np.min(values)), "#7c3aed"),
        ("Q1", float(np.quantile(values, 0.25)), "#7c3aed"),
        ("Median", float(np.median(values)), "#0f766e"),
        ("Mean", float(np.mean(values)), "#2563eb"),
        ("Q3", float(np.quantile(values, 0.75)), "#7c3aed"),
        ("Max", float(np.max(values)), "#7c3aed"),
        *_histogram_limit_reference_values(limits),
    ]
    return _histogram_reference_traces_from_values(reference_values, mean_precision=mean_precision)


def _histogram_limit_reference_values(limits: Any) -> list[tuple[str, float | None, str]]:
    limits_mapping = limits if isinstance(limits, Mapping) else {}
    return [
        ("LSL", _optional_float(limits_mapping.get("lsl")), "#b91c1c"),
        ("Nominal", _optional_float(limits_mapping.get("nominal")), "#0f766e"),
        ("USL", _optional_float(limits_mapping.get("usl")), "#b91c1c"),
    ]


def _histogram_reference_traces_from_values(
    reference_values: list[tuple[str, float | None, str]],
    *,
    mean_precision: int | None,
) -> list[dict[str, Any]]:
    traces: list[dict[str, Any]] = []
    for label, value, color in reference_values:
        if value is None or not math.isfinite(value):
            continue
        formatted = _format_metrology_legend_value(label, value, mean_precision=mean_precision)
        trace = {
            "type": "scatter",
            "mode": "lines",
            "name": f"{label}={formatted}",
            "x": [value, value],
            "y": [0.0, 0.0],
            "line": {
                "color": color,
                "width": 1.5,
                "dash": "solid" if label == "Nominal" else _STAT_DASH_BY_LABEL.get(label, "dash"),
            },
            "hovertemplate": f"{label}={formatted}<extra></extra>",
            "showlegend": True,
        }
        if label not in _HISTOGRAM_VISIBLE_REFERENCE_LABELS:
            trace["visible"] = "legendonly"
        traces.append(trace)
    return traces


def _append_absent_histogram_reference_traces(
    data: list[Any], values: np.ndarray, *, limits: Any, mean_precision: int,
) -> None:
    """Supply the overall references omitted by grouped Plotstats artifacts."""
    present = {
        _histogram_reference_trace_label_and_value(trace)[0]
        for trace in data
        if isinstance(trace, Mapping)
        and not _is_group_prefixed_legend_label(_semantic_trace_label_base(trace.get("name")))
    }
    data.extend(
        trace for trace in _histogram_reference_traces(values, limits=limits, mean_precision=mean_precision)
        if _histogram_reference_trace_label_and_value(trace)[0] not in present
    )


def _payload_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _optional_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _one_sided_zero_bound_limits_mode(limits: Mapping[str, Any]) -> str | None:
    nominal = _optional_float(limits.get("nominal"))
    lsl = _optional_float(limits.get("lsl"))
    usl = _optional_float(limits.get("usl"))
    if nominal is None:
        return None
    if (
        abs(nominal) <= 1e-12
        and lsl is not None
        and abs(lsl) <= 1e-12
        and usl is not None
        and usl > 0
    ):
        return "one_sided_upper"
    if (
        abs(nominal) <= 1e-12
        and usl is not None
        and abs(usl) <= 1e-12
        and lsl is not None
        and lsl < 0
    ):
        return "one_sided_lower"
    return None


def _payload_with_active_statistical_limits(payload: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    for limits_key in ("limits", "spec_limits"):
        limits = payload.get(limits_key)
        if not isinstance(limits, Mapping):
            continue

        mode = _one_sided_zero_bound_limits_mode(limits)
        if mode is None:
            continue

        normalized_limits = dict(limits)
        if mode == "one_sided_upper":
            normalized_limits.setdefault("physical_lower_bound", normalized_limits.get("lsl"))
            normalized_limits["lsl"] = None
        elif mode == "one_sided_lower":
            normalized_limits.setdefault("physical_upper_bound", normalized_limits.get("usl"))
            normalized_limits["usl"] = None
        normalized_limits["spec_type"] = mode
        normalized[limits_key] = normalized_limits
    return normalized


def _normalize_payload_limit_trace_labels(spec: Mapping[str, Any], payload: Mapping[str, Any]) -> None:
    limits = payload.get("limits") if isinstance(payload.get("limits"), Mapping) else {}
    if not limits:
        return
    limit_values = {
        "LSL": _optional_float(limits.get("lsl")),
        "USL": _optional_float(limits.get("usl")),
    }
    data = spec.get("data")
    if not isinstance(data, list):
        return
    for trace in data:
        if not isinstance(trace, dict):
            continue
        label = str(trace.get("name") or "").strip()
        label_key = label.casefold().replace("_", " ")
        if not label_key.startswith("limit"):
            continue
        _axis, value = _constant_line_axis_and_value(trace)
        matched_label = _matching_limit_label(value, limit_values)
        if matched_label is None:
            if "1" in label_key and limit_values.get("LSL") is not None:
                matched_label = "LSL"
            elif "2" in label_key and limit_values.get("USL") is not None:
                matched_label = "USL"
        if matched_label is not None:
            trace["name"] = matched_label


def _matching_limit_label(
    value: float | None,
    limit_values: Mapping[str, float | None],
) -> str | None:
    if value is None:
        return None
    for label, limit_value in limit_values.items():
        if limit_value is not None and math.isclose(value, limit_value, rel_tol=1e-9, abs_tol=1e-9):
            return label
    return None


def build_chart_artifact(
    payload: Mapping[str, Any],
    *,
    target: str,
    title: str | None = None,
    theme: str | Mapping[str, Any] | None = None,
    backend: str = "auto",
    include_plotly: bool = True,
    include_png: bool = False,
    static: bool | None = None,
) -> dict[str, Any] | None:
    """Build a plotstats chart artifact when the installed package supports it."""

    try:
        from hexafe_plotstats.adapters import chart_artifact_from_metroliza_payload
    except Exception:
        return None

    payload_mapping = _payload_with_active_statistical_limits(payload)
    if title is not None and not payload_mapping.get("title"):
        payload_mapping["title"] = title
    try:
        artifact = chart_artifact_from_metroliza_payload(
            payload_mapping,
            target=target,
            theme=theme or metroliza_dashboard_plotstats_theme(),
            backend=backend,
            include_plotly=include_plotly,
            include_png=include_png,
            static=static,
        )
    except Exception:
        return None
    return artifact if isinstance(artifact, dict) else None


def build_plotstats_dashboard_spec(
    payload: Mapping[str, Any],
    *,
    title: str,
    theme: str = "light",
    static: bool = True,
    _histogram_bins_resolved: bool = False,
    _preview_only: bool = False,
) -> dict[str, Any] | None:
    """Build an HTML-dashboard Plotly spec through the new artifact contract."""

    _preview_only = _preview_only and _plain_preview_histogram_inputs(payload, title=title)
    payload = _payload_with_active_statistical_limits(payload)
    if not _histogram_bins_resolved:
        payload = _payload_with_resolved_histogram_bin_count(payload)
    dashboard_theme = metroliza_dashboard_plotstats_theme()
    dashboard_theme["dashboard_theme"] = str(theme or "light")
    artifact = _preview_histogram_artifact(
        payload, title=title, theme=dashboard_theme, static=static,
    ) if _preview_only else None
    if artifact is None:
        artifact = build_chart_artifact(
            payload,
            target="html_dashboard",
            title=title,
            theme=dashboard_theme,
            include_plotly=True,
            include_png=False,
            static=static,
        )
    if not artifact:
        return None
    spec = artifact.get("plotly_spec")
    if not _valid_plotly_spec(spec):
        return None
    _normalize_payload_limit_trace_labels(spec, payload)
    _apply_payload_histogram_bins_to_spec(spec, payload)
    _normalize_payload_group_stat_trace_names(spec, payload)
    _ensure_group_histogram_mean_annotations(spec, payload, include_references=True)
    normalized = _trim_plotly_spec(spec)
    if not _is_histogram_plotly_spec(normalized):
        _normalize_reference_trace_names_and_annotations(
            normalized,
            add_missing_annotations=False,
            include_mean=False,
        )
    _dedupe_visible_stat_legend_items(normalized)
    _apply_payload_kind_metadata(normalized, payload)
    _apply_payload_histogram_overlay_plotly_y(normalized, payload)
    _normalize_scatter_trend_dashboard_spec(normalized, payload)
    apply_dashboard_visual_settings(normalized, payload=payload, theme=dashboard_theme)
    return normalized


def normalize_distribution_stat_legend(
    spec: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Ensure distribution/IQR Plotly legends expose values for semantic stat items."""

    normalized = dict(spec)
    _normalize_reference_trace_names_and_annotations(
        normalized,
        add_missing_annotations=False,
        include_mean=False,
    )
    _normalize_payload_group_stat_trace_names(normalized, payload)
    _dedupe_visible_stat_legend_items(normalized)
    return normalized


@serialize_matplotlib_render
def render_chart_artifact_png(
    payload: Mapping[str, Any],
    *,
    target: str = "workbook_image",
    backend: str = "auto",
    theme: str | Mapping[str, Any] | None = None,
) -> ChartArtifactPngResult | None:
    """Render a chart PNG and release figures owned by the artifact call.

    The artifact contract returns bytes rather than a live Matplotlib figure, so
    any figure manager created while satisfying this call belongs to this
    boundary.  Some plotstats versions clear their internal figure without
    closing its pyplot manager; tracking the delta prevents repeated extended
    exports from accumulating those managers while preserving caller-owned
    figures that were already open.
    """

    pyplot = None
    existing_figure_numbers: set[int] = set()
    try:
        import matplotlib.pyplot as pyplot

        existing_figure_numbers = set(pyplot.get_fignums())
    except Exception:
        pyplot = None

    try:
        artifact = build_chart_artifact(
            payload,
            target=target,
            theme=theme,
            backend=backend,
            include_plotly=False,
            include_png=True,
            static=True,
        )
    finally:
        if pyplot is not None:
            created_figure_numbers = set(pyplot.get_fignums()) - existing_figure_numbers
            for figure_number in created_figure_numbers:
                pyplot.close(figure_number)
    if not artifact:
        return None
    png_bytes = artifact.get("png_bytes")
    if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
        return None
    backend_name = str(artifact.get("backend") or "hexafe-plotstats")
    return ChartArtifactPngResult(
        png_bytes=bytes(png_bytes),
        backend=backend_name,
        artifact=artifact,
    )


def build_histogram_stats_table(
    values: Iterable[Any],
    *,
    title: str = "Parameter",
    backend: str = "metroliza",
    lsl: float | None = None,
    usl: float | None = None,
) -> HistogramStatsTable | None:
    array = _finite_values(values)
    if array.size == 0:
        return None
    package_rows = _request_histogram_table_rows(array, lsl=lsl, usl=usl)
    if package_rows:
        rows = _normalize_histogram_capability_rows(package_rows, lsl=lsl, usl=usl)
        resolved_backend = "hexafe-plotstats"
    else:
        table_payload = build_histogram_table_data(_summary_stats(array, lsl=lsl, usl=usl))
        rows = _normalize_histogram_capability_rows(
            tuple((str(label), str(value)) for label, value in table_payload.get("rows", ())),
            lsl=lsl,
            usl=usl,
        )
        resolved_backend = backend
    return HistogramStatsTable(title=str(title or "Parameter"), rows=rows, backend=resolved_backend)


class _HistogramThreadsUnavailable(Exception):
    pass


def _bounded_histogram_tables(pool, build, groups):
    tables = []
    for start in range(0, len(groups), 3):
        batch = groups[start:start + 3]
        try:
            futures = [pool.submit(copy_context().run, build, group) for group in batch]
        except (OSError, RuntimeError) as exc:
            raise _HistogramThreadsUnavailable from exc
        tables.extend(table for future in futures if (table := future.result()) is not None)
    return tables


def build_histogram_stats_tables(
    groups, *, backend="metroliza", lsl=None, usl=None,
) -> list[HistogramStatsTable]:
    """Compute full-data tables with at most three joined threads/pending jobs.

    Input and result order stay unchanged. Request-local cache state is copied
    explicitly; its byte/entry accounting is locked and released by the caller's
    existing request context. No renderer or pyplot state runs in these threads.
    """
    def build(group):
        label, values = group
        return build_histogram_stats_table(values, title=label, backend=backend, lsl=lsl, usl=usl)

    groups = list(groups)
    if len(groups) < 2 or sum(len(values) for _label, values in groups) < 5_000:
        tables = map(build, groups)
        return [table for table in tables if table is not None]
    with ThreadPoolExecutor(max_workers=min(3, len(groups)), thread_name_prefix="histogram-stats") as pool:
        try:
            return _bounded_histogram_tables(pool, build, groups)
        except _HistogramThreadsUnavailable:
            # Join any started workers before falling back on thread exhaustion.
            pass
    return [table for group in groups if (table := build(group)) is not None]


def render_histogram_png(
    values: Iterable[Any],
    *,
    title: str,
    metric_label: str,
    bin_count: int | None = None,
    lsl: float | None = None,
    usl: float | None = None,
) -> HistogramRenderResult | None:
    """Render a histogram PNG through hexafe-plotstats, falling back to local Matplotlib."""

    array = _finite_values(values)
    if array.size == 0:
        return None
    resolved_bin_count = _resolved_bin_count(array, bin_count=bin_count)
    stats_table = build_histogram_stats_table(
        array,
        title="Parameter",
        backend="hexafe-plotstats",
        lsl=lsl,
        usl=usl,
    )
    if stats_table is None:
        return None

    result = _render_with_hexafe_plotstats(
        array,
        title=title,
        metric_label=metric_label,
        bin_count=resolved_bin_count,
        stats_table=stats_table,
        lsl=lsl,
        usl=usl,
    )
    if result is not None:
        return result
    return _render_with_metroliza_fallback(
        array,
        title=title,
        metric_label=metric_label,
        bin_count=resolved_bin_count,
        stats_table=replace(stats_table, backend="metroliza-fallback"),
    )


@serialize_matplotlib_render
def _render_with_hexafe_plotstats(
    values: np.ndarray,
    *,
    title: str,
    metric_label: str,
    bin_count: int,
    stats_table: HistogramStatsTable,
    lsl: float | None = None,
    usl: float | None = None,
) -> HistogramRenderResult | None:
    from metroliza.charts.matplotlib_runtime import configure_headless_matplotlib

    configure_headless_matplotlib()
    try:
        from hexafe_plotstats import HistogramConfig, render_histogram
        from hexafe_plotstats.models.common import SpecLimits
        from hexafe_plotstats.models.payloads import TableRow
    except Exception:
        return None

    try:
        spec_limits = SpecLimits(lsl=lsl, nominal=_nominal_from_limits(lsl, usl), usl=usl)
        payload = _request_histogram_payload(
            values,
            spec_limits=spec_limits,
            config=HistogramConfig(bins=bin_count, density=False, include_fit=True),
            metadata={
                "title": title,
                "axis_labels": {"x": metric_label, "y": "Count"},
            },
        )
        payload = replace(
            payload,
            table_rows=tuple(
                TableRow(label=label, value=value, kind="summary_metric")
                for label, value in stats_table.rows
            ),
        )
        render_result = render_histogram(payload, backend="matplotlib")
        png_bytes = _figure_png_bytes(render_result.fig)
        return HistogramRenderResult(
            png_bytes=png_bytes,
            backend="hexafe-plotstats",
            stats_table=stats_table,
        )
    except Exception:
        return None
    finally:
        _close_plotstats_figure(locals().get("render_result"))


@serialize_matplotlib_render
def _render_with_metroliza_fallback(
    values: np.ndarray,
    *,
    title: str,
    metric_label: str,
    bin_count: int,
    stats_table: HistogramStatsTable,
) -> HistogramRenderResult:
    from metroliza.charts.matplotlib_runtime import configure_headless_matplotlib

    configure_headless_matplotlib()
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(7.4, 3.7))
    try:
        grid = fig.add_gridspec(1, 2, width_ratios=(3.0, 1.35), wspace=0.25)
        ax = fig.add_subplot(grid[0, 0])
        table_ax = fig.add_subplot(grid[0, 1])
        ax.hist(
            values,
            bins=bin_count,
            color=SUMMARY_PLOT_PALETTE["distribution_base"],
            edgecolor=SUMMARY_PLOT_PALETTE["distribution_foreground"],
            alpha=0.82,
        )
        ax.set_title(title, color=SUMMARY_PLOT_PALETTE["annotation_text"])
        ax.set_xlabel(metric_label, color=SUMMARY_PLOT_PALETTE["axis_text"])
        ax.set_ylabel("Count", color=SUMMARY_PLOT_PALETTE["axis_text"])
        ax.grid(
            True,
            axis="y",
            color=SUMMARY_PLOT_PALETTE["grid"],
            linewidth=0.5,
            alpha=0.45,
        )
        for spine in ax.spines.values():
            spine.set_color(SUMMARY_PLOT_PALETTE["axis_spine"])
        ax.tick_params(axis="both", colors=SUMMARY_PLOT_PALETTE["axis_text"])
        _draw_stats_table(table_ax, stats_table)
        fig.subplots_adjust(left=0.08, right=0.98, bottom=0.16, top=0.88, wspace=0.28)
        png_bytes = _figure_png_bytes(fig)
    finally:
        plt.close(fig)
    return HistogramRenderResult(
        png_bytes=png_bytes,
        backend=stats_table.backend,
        stats_table=stats_table,
    )


def _request_histogram_payload(values, *, spec_limits, config, metadata=None):
    """Share the fixed default distribution fit, independently of histogram bins.

    Fingerprint the complete ordered float64 population and all limits. Full and
    sampled populations therefore never alias. Only compact fit/table results are
    retained, not raw populations; their lifetime is one analytics request. The
    adapter always uses plotstats' default DistributionConfig without overrides.
    Histogram bins/density do not enter that fit configuration.
    """
    from concurrent.futures import Future
    from hashlib import sha256

    from hexafe_plotstats import build_histogram_payload

    cache = _histogram_table_cache.get()
    if cache is None or not config.include_fit:
        return build_histogram_payload(values, spec_limits=spec_limits, config=config, metadata=metadata)
    key = (
        sha256(values.tobytes()).digest(), values.shape, values.dtype.str,
        tuple(None if value is None else float(value).hex()
              for value in (spec_limits.lsl, spec_limits.nominal, spec_limits.usl)),
        config.include_kde_reference,
    )
    with cache.lock:
        pending = cache.fits.get(key)
        owner = pending is None
        if owner:
            pending = Future()
            cache.fits[key] = pending
    if owner:
        try:
            payload = build_histogram_payload(values, spec_limits=spec_limits, config=config, metadata=metadata)
            pending.set_result((payload.fit, payload.table_rows, payload.warnings))
            return payload
        except BaseException as exc:
            # Wake existing waiters and allow a later attempt after a failed build.
            pending.set_exception(exc)
            with cache.lock:
                cache.fits.pop(key, None)
            raise
    fit, table_rows, warnings = pending.result()
    payload = build_histogram_payload(
        values, spec_limits=spec_limits, config=replace(config, include_fit=False), metadata=metadata,
    )
    return replace(payload, fit=fit, table_rows=table_rows, warnings=warnings)


def _histogram_table_rows_from_plotstats(
    values: np.ndarray,
    *,
    lsl: float | None = None,
    usl: float | None = None,
) -> tuple[tuple[str, str], ...]:
    try:
        from hexafe_plotstats import HistogramConfig
        from hexafe_plotstats.models.common import SpecLimits
    except Exception:
        return ()
    try:
        payload = _request_histogram_payload(
            values,
            spec_limits=SpecLimits(lsl=lsl, nominal=_nominal_from_limits(lsl, usl), usl=usl),
            config=HistogramConfig(density=False, include_fit=True),
        )
    except Exception:
        return ()
    rows = []
    for row in getattr(payload, "table_rows", ()) or ():
        label = str(getattr(row, "label", "") or "").strip()
        value = str(getattr(row, "value", "") or "").strip()
        if label:
            rows.append((label, value))
    return tuple(rows)


def _nominal_from_limits(lsl: float | None, usl: float | None) -> float | None:
    if lsl is not None and usl is not None and lsl <= usl:
        return (float(lsl) + float(usl)) / 2.0
    return None


def _normalize_histogram_capability_rows(
    rows: tuple[tuple[str, str], ...],
    *,
    lsl: float | None,
    usl: float | None,
) -> tuple[tuple[str, str], ...]:
    has_lsl = lsl is not None
    has_usl = usl is not None
    has_any_limit = has_lsl or has_usl
    has_two_sided_limits = has_lsl and has_usl
    normalized: list[tuple[str, str]] = []
    seen_labels: set[str] = set()

    for raw_label, raw_value in rows:
        label = str(raw_label or "").strip()
        value = str(raw_value or "").strip()
        label_key = label.casefold().replace(" ", "")
        if label_key == "cp":
            label = "Cp"
            if not has_two_sided_limits:
                value = "N/A"
        elif label_key in {"cpk", "cpu", "cpl"}:
            label = "Cpk"
            if not has_any_limit:
                value = "N/A"
        elif label_key == "nok":
            label = "NOK"
            if not has_any_limit:
                value = "N/A"
        elif label_key in {"nok%", "nokpct"}:
            label = "NOK %"
            if not has_any_limit:
                value = "N/A"
        if label:
            seen_labels.add(label.casefold())
        normalized.append((label, value))

    required_rows: list[tuple[str, str]] = []
    if "cp" not in seen_labels:
        required_rows.append(("Cp", "N/A" if not has_two_sided_limits else ""))
    if "cpk" not in seen_labels:
        required_rows.append(("Cpk", "N/A" if not has_any_limit else ""))
    if not has_any_limit:
        if "nok" not in seen_labels:
            required_rows.append(("NOK", "N/A"))
        if "nok %" not in seen_labels:
            required_rows.append(("NOK %", "N/A"))

    for label, value in required_rows:
        normalized = _insert_histogram_row_before_samples(normalized, (label, value))
    return tuple(normalized)


def _insert_histogram_row_before_samples(
    rows: list[tuple[str, str]],
    row: tuple[str, str],
) -> list[tuple[str, str]]:
    for index, (label, _value) in enumerate(rows):
        if str(label).strip().casefold() == "samples":
            return rows[:index] + [row] + rows[index:]
    return [*rows, row]


def _draw_stats_table(table_ax, stats_table: HistogramStatsTable) -> None:
    table_ax.axis("off")
    cell_text = [[label, value] for label, value in stats_table.rows]
    table = table_ax.table(
        cellText=cell_text,
        colLabels=["Parameter", "Value"],
        cellLoc="left",
        colLoc="left",
        loc="center",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(8.4)
    table.scale(1.0, 1.12)
    for (row, _col), cell in table.get_celld().items():
        cell.set_edgecolor("#d1d5db")
        cell.set_linewidth(0.55)
        if row == 0:
            cell.set_facecolor("#eef2f7")
            cell.set_text_props(weight="bold", color="#111827")
        else:
            cell.set_facecolor("#ffffff")
            cell.set_text_props(color="#1f2933")
    table_ax.set_title(stats_table.title, fontsize=10, fontweight="bold", color="#111827")


def _figure_png_bytes(fig) -> bytes:
    image = BytesIO()
    fig.savefig(image, format="png", dpi=150, bbox_inches="tight", pil_kwargs={"compress_level": 4})
    image.seek(0)
    return image.getvalue()


def _close_plotstats_figure(render_result) -> None:
    if render_result is None or not hasattr(render_result, "fig"):
        return
    try:
        import matplotlib.pyplot as plt

        plt.close(render_result.fig)
    except Exception:
        return


def _finite_values(values: Iterable[Any] | Any) -> np.ndarray:
    return _finite_array(values)


def _coerce_float(value: Any) -> float:
    if value is None:
        return np.nan
    try:
        if value != value:
            return np.nan
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return np.nan
    try:
        return float(value)
    except (TypeError, ValueError):
        return np.nan


def _resolve_histogram_bin_count(values: Iterable[Any], *, min_bins: int = 3, max_bins: int = 48) -> dict[str, int | str]:
    numeric_values = _finite_values(values)
    n = int(numeric_values.size)
    if n == 0:
        return {"bin_count": int(min_bins), "method": "minimum", "sample_size": 0}

    data_min = float(np.min(numeric_values))
    data_max = float(np.max(numeric_values))
    data_range = max(0.0, data_max - data_min)

    chosen_bins = None
    chosen_method = "fallback_sqrt"

    if n >= 2 and data_range > 0:
        q1, q3 = np.percentile(numeric_values, [25, 75])
        iqr = float(q3 - q1)
        std = float(np.std(numeric_values, ddof=1)) if n > 1 else 0.0

        if iqr > 0:
            fd_width = 2.0 * iqr * (n ** (-1.0 / 3.0))
            if np.isfinite(fd_width) and fd_width > 0:
                fd_bins = int(np.ceil(data_range / fd_width))
                if fd_bins > 0:
                    chosen_bins = fd_bins
                    chosen_method = "freedman_diaconis"

        if chosen_bins is None and std > 0:
            scott_width = 3.5 * std * (n ** (-1.0 / 3.0))
            if np.isfinite(scott_width) and scott_width > 0:
                scott_bins = int(np.ceil(data_range / scott_width))
                if scott_bins > 0:
                    chosen_bins = scott_bins
                    chosen_method = "scott"

    if chosen_bins is None:
        chosen_bins = int(np.ceil(np.sqrt(n)))

    low_n_upper_bound = 8 if n <= 10 else 12 if n <= 20 else max_bins
    bounded_upper = min(int(max_bins), int(low_n_upper_bound))
    bounded_bins = int(np.clip(chosen_bins, int(min_bins), max(int(min_bins), bounded_upper)))

    return {
        "bin_count": bounded_bins,
        "method": chosen_method,
        "sample_size": n,
    }


def _summary_stats(
    values: np.ndarray,
    *,
    lsl: float | None = None,
    usl: float | None = None,
) -> dict[str, Any]:
    sample_size = int(values.size)
    sigma = float(np.std(values, ddof=1)) if sample_size > 1 else None
    average = float(np.mean(values))
    below_lsl = int(np.sum(values < lsl)) if lsl is not None else 0
    above_usl = int(np.sum(values > usl)) if usl is not None else 0
    nok_count = below_lsl + above_usl
    cp: float | str = "N/A"
    cpk: float | str = "N/A"
    if sigma is not None and sigma > 0:
        if lsl is not None and usl is not None and lsl < usl:
            cp = (usl - lsl) / (6 * sigma)
            cpk = min((usl - average) / (3 * sigma), (average - lsl) / (3 * sigma))
        elif usl is not None:
            cpk = (usl - average) / (3 * sigma)
        elif lsl is not None:
            cpk = (average - lsl) / (3 * sigma)
    return {
        "minimum": float(np.min(values)),
        "maximum": float(np.max(values)),
        "average": average,
        "median": float(np.median(values)),
        "sigma": sigma,
        "cp": cp,
        "cpk": cpk,
        "lsl": lsl,
        "usl": usl,
        "capability_ci": {},
        "sample_size": sample_size,
        "nok_count": nok_count,
        "nok_pct": (nok_count / sample_size) if sample_size else 0.0,
        "observed_nok_count": nok_count,
        "observed_nok_below_lsl_count": below_lsl,
        "observed_nok_above_usl_count": above_usl,
        "observed_nok_pct": (nok_count / sample_size) if sample_size else 0.0,
        "estimated_nok_pct": None,
        "estimated_nok_ppm": None,
        "estimated_yield_pct": None,
    }


def _resolved_bin_count(values: np.ndarray, *, bin_count: int | None = None) -> int:
    if bin_count is not None and int(bin_count) > 0:
        return int(bin_count)
    return max(1, int(_resolve_histogram_bin_count(values).get("bin_count") or 1))


def _valid_plotly_spec(spec: Any) -> bool:
    if not isinstance(spec, dict):
        return False
    data = spec.get("data")
    return isinstance(data, list) and bool(data)


def _trim_plotly_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    trimmed = {
        "data": spec.get("data") if isinstance(spec.get("data"), list) else [],
        "layout": spec.get("layout") if isinstance(spec.get("layout"), dict) else {},
        "config": spec.get("config") if isinstance(spec.get("config"), dict) else {},
        "metadata": spec.get("metadata") if isinstance(spec.get("metadata"), dict) else {},
    }
    return _normalize_dashboard_plotly_spec(trimmed)


_REFERENCE_LEGEND_LABELS = {
    "lsl",
    "nom",
    "nominal",
    "usl",
    "mean",
    "median",
    "q1",
    "q3",
    "min",
    "minimum",
    "max",
    "maximum",
}
_REFERENCE_LEGEND_DISPLAY_LABELS = {
    "lsl": "LSL",
    "nom": "Nominal",
    "nominal": "Nominal",
    "usl": "USL",
    "mean": "Mean",
    "median": "Median",
    "q1": "Q1",
    "q3": "Q3",
    "min": "Min",
    "minimum": "Min",
    "max": "Max",
    "maximum": "Max",
}
_BIN_RANGE_PATTERN = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s+-\s+"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*$",
    re.IGNORECASE,
)
_VALUED_LEGEND_LABEL_PATTERN = re.compile(
    r"^\s*(?P<label>[^=]+?)\s*=\s*(?P<value>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*$",
    re.IGNORECASE,
)
_STAT_DASH_BY_LABEL = {
    "Min": "dot",
    "Q1": "dash",
    "Median": "solid",
    "Mean": "dashdot",
    "Q3": "dash",
    "Max": "dot",
}
_HISTOGRAM_VISIBLE_REFERENCE_LABELS = {"Mean", "LSL", "Nominal", "USL"}
_SCATTER_TREND_PAYLOAD_TYPES = {"scatter", "trend"}


def _normalize_dashboard_plotly_spec(spec: dict[str, Any]) -> dict[str, Any]:
    data = [dict(trace) if isinstance(trace, Mapping) else trace for trace in spec.get("data", [])]
    layout = dict(spec.get("layout") or {})
    config = dict(spec.get("config") or {})
    metadata = dict(spec.get("metadata") or {})
    spec = {"data": data, "layout": layout, "config": config, "metadata": metadata}

    if _is_histogram_plotly_spec(spec):
        _normalize_histogram_plotly_axes(spec)
        _normalize_histogram_bar_trace_y_values(spec)
        _normalize_grouped_histogram_bins(spec)
        _normalize_histogram_overlay_traces(spec)
    _normalize_reference_trace_names_and_annotations(spec)
    _dedupe_visible_stat_legend_items(spec)
    if _is_histogram_plotly_spec(spec):
        _drop_histogram_reference_shapes_and_annotations(spec)
    _normalize_plotly_annotation_boxes(spec)
    if _is_histogram_plotly_spec(spec):
        _stagger_histogram_x_annotations(spec)
        _apply_histogram_y_range_from_bar_heights(spec)
        _normalize_histogram_reference_line_heights(spec)
    return spec


def _normalize_scatter_trend_dashboard_spec(
    spec: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> None:
    payload_type = str(payload.get("type") or payload.get("chart_type") or "").strip().casefold()
    if payload_type == "distribution":
        render_mode = str(payload.get("render_mode") or "").strip().casefold()
        if render_mode != "scatter":
            return
    elif payload_type not in _SCATTER_TREND_PAYLOAD_TYPES:
        return
    layout = spec.get("layout")
    data = spec.get("data")
    if not isinstance(layout, dict) or not isinstance(data, list):
        return

    x_range = _payload_axis_limits(payload, "x")
    y_range = _payload_axis_limits(payload, "y")
    if x_range is not None:
        _set_layout_axis_range(layout, "xaxis", x_range)
    if y_range is not None:
        _set_layout_axis_range(layout, "yaxis", y_range)

    displayed_x_range = _layout_axis_range(layout, "xaxis") or _scatter_trace_x_range(data)
    if displayed_x_range is not None:
        _normalize_horizontal_reference_trace_extents(data, displayed_x_range)
    reference_y_values = _scatter_reference_y_values(payload, data)
    _drop_scatter_trend_reference_shapes_and_annotations(layout, reference_y_values)


def _payload_axis_limits(payload: Mapping[str, Any], axis: str) -> tuple[float, float] | None:
    axes = payload.get("axes") if isinstance(payload.get("axes"), Mapping) else {}
    candidates = (
        payload.get(f"{axis}_limits"),
        payload.get(f"{axis}_domain"),
        payload.get(f"{axis}_range"),
        axes.get(f"{axis}_limits") if isinstance(axes, Mapping) else None,
        axes.get(f"{axis}_domain") if isinstance(axes, Mapping) else None,
        axes.get(f"{axis}_range") if isinstance(axes, Mapping) else None,
    )
    for candidate in candidates:
        axis_range = _axis_range_from_value(candidate)
        if axis_range is not None:
            return axis_range
    return None


def _axis_range_from_value(value: Any) -> tuple[float, float] | None:
    if isinstance(value, Mapping):
        start = _optional_float(value.get("min", value.get("minimum")))
        end = _optional_float(value.get("max", value.get("maximum")))
    elif isinstance(value, list | tuple) and len(value) >= 2:
        start = _optional_float(value[0])
        end = _optional_float(value[1])
    else:
        return None
    if start is None or end is None or end <= start:
        return None
    return float(start), float(end)


def _set_layout_axis_range(
    layout: dict[str, Any],
    axis_name: str,
    axis_range: tuple[float, float],
) -> None:
    axis = layout.get(axis_name)
    if not isinstance(axis, dict):
        axis = {}
        layout[axis_name] = axis
    axis["range"] = [float(axis_range[0]), float(axis_range[1])]


def _layout_axis_range(layout: Mapping[str, Any], axis_name: str) -> tuple[float, float] | None:
    axis = layout.get(axis_name)
    if not isinstance(axis, Mapping):
        return None
    return _axis_range_from_value(axis.get("range"))


def _scatter_trace_x_range(data: list[Any]) -> tuple[float, float] | None:
    values: list[float] = []
    for trace in data:
        if not isinstance(trace, Mapping) or _horizontal_reference_trace_value(trace) is not None:
            continue
        values.extend(_finite_trace_values(trace.get("x")))
    if not values:
        return None
    start = min(values)
    end = max(values)
    return (start, end) if end > start else None


def _normalize_horizontal_reference_trace_extents(
    data: list[Any],
    x_range: tuple[float, float],
) -> None:
    for trace in data:
        if not isinstance(trace, dict):
            continue
        value = _horizontal_reference_trace_value(trace)
        if value is None:
            continue
        trace["type"] = "scatter"
        trace["mode"] = "lines"
        trace["x"] = [float(x_range[0]), float(x_range[1])]
        trace["y"] = [float(value), float(value)]
        trace["showlegend"] = True
        if trace.get("visible") is False:
            trace["visible"] = "legendonly"
        if not trace.get("hovertemplate"):
            trace["hovertemplate"] = f"{trace.get('name') or 'Reference'}<extra></extra>"


def _horizontal_reference_trace_value(trace: Mapping[str, Any]) -> float | None:
    if str(trace.get("type") or "").strip().casefold() not in {"scatter", "scattergl"}:
        return None
    mode = str(trace.get("mode") or "").strip().casefold()
    if "lines" not in mode:
        return None
    axis, value = _constant_line_axis_and_value(trace)
    if axis != "y" or value is None:
        return None
    if _is_reference_trace(trace):
        return float(value)
    return None


def _is_reference_trace(trace: Mapping[str, Any]) -> bool:
    meta = trace.get("meta") if isinstance(trace.get("meta"), Mapping) else {}
    kind = str(meta.get("kind") or "").strip().casefold()
    if kind.startswith("reference"):
        return True
    name = str(trace.get("name") or "").strip()
    if _parse_valued_legend_label(name) is not None:
        return True
    return _canonical_legend_label(_semantic_trace_label_base(name)) is not None


def _scatter_reference_y_values(payload: Mapping[str, Any], data: list[Any]) -> list[float]:
    values: list[float] = []
    limits = payload.get("limits") if isinstance(payload.get("limits"), Mapping) else payload
    if isinstance(limits, Mapping):
        for key in ("lsl", "nominal", "usl"):
            value = _optional_float(limits.get(key))
            if value is not None:
                values.append(value)
    mean_line = payload.get("mean_line")
    if isinstance(mean_line, Mapping):
        value = _optional_float(mean_line.get("value", mean_line.get("y")))
        if value is not None:
            values.append(value)
    horizontal_limits = payload.get("horizontal_limits")
    if isinstance(horizontal_limits, Iterable) and not isinstance(horizontal_limits, str | bytes):
        horizontal_values = horizontal_limits
    else:
        horizontal_values = ()
    for value in horizontal_values:
        numeric = _optional_float(value)
        if numeric is not None:
            values.append(numeric)
    for trace in data:
        if not isinstance(trace, Mapping):
            continue
        value = _horizontal_reference_trace_value(trace)
        if value is not None:
            values.append(value)
    return values


def _drop_scatter_trend_reference_shapes_and_annotations(
    layout: dict[str, Any],
    reference_y_values: list[float],
) -> None:
    shapes = layout.get("shapes")
    if isinstance(shapes, list):
        kept_shapes = [
            shape
            for shape in shapes
            if not _is_horizontal_reference_shape(shape, reference_y_values)
        ]
        if kept_shapes:
            layout["shapes"] = kept_shapes
        else:
            layout.pop("shapes", None)

    annotations = layout.get("annotations")
    if isinstance(annotations, list):
        kept_annotations = [
            annotation
            for annotation in annotations
            if not _is_horizontal_reference_annotation(annotation, reference_y_values)
        ]
        if kept_annotations:
            layout["annotations"] = kept_annotations
        else:
            layout.pop("annotations", None)


def _is_horizontal_reference_shape(shape: Any, reference_y_values: list[float]) -> bool:
    if not isinstance(shape, Mapping):
        return False
    if str(shape.get("type") or "").strip().casefold() != "line":
        return False
    yref = str(shape.get("yref") or "y").strip().casefold()
    if yref != "y":
        return False
    y0 = _optional_float(shape.get("y0"))
    y1 = _optional_float(shape.get("y1"))
    if y0 is None or y1 is None or not math.isclose(y0, y1, rel_tol=1e-9, abs_tol=1e-12):
        return False
    return _matches_reference_value(y0, reference_y_values)


def _is_horizontal_reference_annotation(
    annotation: Any,
    reference_y_values: list[float],
) -> bool:
    if not isinstance(annotation, Mapping):
        return False
    if str(annotation.get("xref") or "").strip().casefold() != "paper":
        return False
    if str(annotation.get("yref") or "").strip().casefold() != "y":
        return False
    text = str(annotation.get("text") or "").strip()
    if _parse_valued_legend_label(text) is not None:
        return True
    y_value = _optional_float(annotation.get("y"))
    return y_value is not None and _matches_reference_value(y_value, reference_y_values)


def _matches_reference_value(value: float, reference_values: list[float]) -> bool:
    return any(
        math.isclose(float(value), float(reference), rel_tol=1e-9, abs_tol=1e-12)
        for reference in reference_values
    )


def _plain_string_key_dict(value: Any) -> bool:
    return type(value) is dict and all(type(key) is str for key in value)


def _plain_preview_histogram_inputs(payload: Mapping[str, Any], *, title: Any) -> bool:
    """Keep raw callback provenance before limit normalization copies mappings.

    Population eligibility is checked later, without another population pass.
    Only metadata consumed by the discarded grouped statistics is checked here.
    """
    if not _plain_string_key_dict(payload) or type(title) is not str:
        return False
    if payload.get("title") is not None and type(payload["title"]) is not str:
        return False
    values = []
    for key in ("limits", "spec_limits"):
        limits = payload.get(key)
        if limits is None:
            continue
        if not _plain_string_key_dict(limits):
            return False
        values.extend(value for name, value in limits.items() if not (name == "spec_type" and type(value) is str))
    if payload.get("limits") is None:
        values.extend(payload.get(key) for key in ("lsl", "nominal", "usl"))
    return all(_plain_preview_histogram_limit(value) for value in values)


def _plain_preview_histogram_limit(value: Any) -> bool:
    """Recognize one callback-free limit without converting unsupported values."""
    if value is None:
        return True
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _plain_histogram_payload(payload: Mapping[str, Any]) -> bool:
    """Recognize callback-free populations before bypassing repeated work."""
    if not _plain_string_key_dict(payload) or type(payload.get("type")) is not str:
        return False
    if payload["type"].strip().casefold() != "histogram":
        return False
    groups = payload.get("groups")
    if groups is None:
        populations = [payload.get("values")]
    elif type(groups) is list and groups and all(
        _plain_string_key_dict(group) and type(group.get("group")) is str for group in groups
    ):
        populations = [group.get("values") for group in groups]
    else:
        return False
    for values in populations:
        if type(values) is not list or not values or not all(
            type(value) is float and math.isfinite(value) for value in values
        ):
            return False
    for key in ("limits", "spec_limits"):
        limits = payload.get(key)
        if limits is not None and (not _plain_string_key_dict(limits) or not all(
            (name == "spec_type" and type(value) is str) or value is None
            or (type(value) is float and math.isfinite(value))
            for name, value in limits.items()
        )):
            return False
    return True


def _preview_histogram_artifact(payload, *, title, theme, static):
    """Project only the grouped Plotly result explicitly consumed by previews.

    These optional dependency helpers are the artifact builder's exact rendering
    pipeline. Older/incompatible packages and unsupported inputs keep the full
    artifact path; analytics callers never opt into this projection.
    """
    if not _plain_histogram_payload(payload) or not payload.get("groups"):
        return None
    try:
        from hexafe_plotstats.adapters.metroliza import (
            _groups_from_histogram_payload,
            _grouped_histogram_excel_data,
            _grouped_histogram_plotly_spec,
        )
    except Exception:
        return None
    if not all(callable(helper) for helper in (
        _groups_from_histogram_payload, _grouped_histogram_excel_data, _grouped_histogram_plotly_spec,
    )):
        return None
    try:
        normalized = _payload_with_active_statistical_limits(payload)
        if not normalized.get("title"):
            normalized["title"] = title
        groups = _groups_from_histogram_payload(normalized)
        excel_data = _grouped_histogram_excel_data(normalized, groups)
        spec = _grouped_histogram_plotly_spec(
            normalized, groups, excel_data=excel_data, theme=theme, static=static,
        )
        return {"plotly_spec": spec} if _valid_plotly_spec(spec) else {}
    except Exception:
        # Match a failed artifact attempt: the outer wrapper now reaches its
        # existing general adapter/fallback, without retrying this helper here.
        return {}


def _payload_with_resolved_histogram_bin_count(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    if str(payload.get("type") or "").strip().casefold() != "histogram":
        return payload
    groups = _histogram_payload_groups(payload)
    all_values = np.concatenate([values for _label, values in groups]) if groups else np.asarray([])
    all_values = all_values[np.isfinite(all_values)]
    if all_values.size == 0:
        return payload
    resolved = max(1, int(_resolve_histogram_bin_count(all_values).get("bin_count") or 1))
    next_payload = dict(payload)
    next_payload["bin_count"] = resolved
    return next_payload


def _payload_dashboard_kind(payload: Mapping[str, Any]) -> str:
    payload_type = str(payload.get("type") or payload.get("chart_type") or "").strip().casefold()
    if payload_type == "histogram":
        groups = _histogram_payload_groups(payload)
        return "grouped_histogram" if len(groups) > 1 else "histogram"
    return payload_type


def _apply_payload_kind_metadata(spec: Mapping[str, Any], payload: Mapping[str, Any]) -> None:
    if not isinstance(spec, dict):
        return
    kind = _payload_dashboard_kind(payload)
    if not kind:
        return
    metadata = spec.setdefault("metadata", {})
    if isinstance(metadata, dict):
        metadata["kind"] = kind


def _apply_payload_histogram_bins_to_spec(spec: Mapping[str, Any], payload: Mapping[str, Any]) -> None:
    if str(payload.get("type") or "").strip().casefold() != "histogram":
        return
    groups = _histogram_payload_groups(payload)
    if isinstance(spec, dict):
        metadata = spec.setdefault("metadata", {})
        if isinstance(metadata, dict):
            metadata["kind"] = "grouped_histogram" if len(groups) > 1 else "histogram"
            metadata["histogram_y_mode"] = "percent"
            metadata["mean_precision"] = _mean_precision_from_payload(payload)
    all_values = np.concatenate([values for _label, values in groups]) if groups else np.asarray([])
    all_values = all_values[np.isfinite(all_values)]
    if all_values.size == 0:
        return
    data_min = float(np.min(all_values))
    data_max = float(np.max(all_values))
    if math.isclose(data_min, data_max, rel_tol=1e-9, abs_tol=1e-9):
        padding = max(abs(data_min) * 0.01, 0.5)
        data_min -= padding
        data_max += padding
    bin_count = _resolved_bin_count(all_values, bin_count=_payload_int(payload.get("bin_count")))
    bin_size = (data_max - data_min) / max(bin_count, 1)
    if not math.isfinite(bin_size) or bin_size <= 0:
        return
    for trace in spec.get("data") or []:
        if not isinstance(trace, dict) or str(trace.get("type") or "").strip().casefold() != "histogram":
            continue
        trace["histnorm"] = "probability"
        trace["xbins"] = {"start": data_min, "end": data_max, "size": bin_size}


def _normalize_payload_group_stat_trace_names(spec: Mapping[str, Any], payload: Mapping[str, Any]) -> None:
    payload_type = str(payload.get("type") or "").strip().casefold()
    if payload_type not in {"distribution", "iqr"}:
        return
    if isinstance(spec, dict):
        metadata = spec.setdefault("metadata", {})
        if isinstance(metadata, dict):
            metadata["mean_precision"] = _mean_precision_from_payload(payload)
    labels = [str(item) for item in (payload.get("labels") or [])]
    series_list = _payload_distribution_series(payload)
    stat_names: list[str] = []
    for index, (label, series) in enumerate(zip(labels, series_list), start=1):
        values = _finite_trace_values(series)
        if not values:
            stat_names.append(label or f"Group {index}")
            continue
        stat_names.append(_format_group_statistics_trace_name(label or f"Group {index}", values))
    group_count = len([series for series in series_list if _finite_trace_values(series)])
    for trace, stat_name in zip(spec.get("data") or [], stat_names, strict=False):
        if (
            isinstance(trace, dict)
            and str(trace.get("type") or "").strip().casefold() in {"violin", "box"}
            and not _is_aggregate_box_trace(trace, group_count=group_count)
        ):
            trace["name"] = stat_name
    _ensure_payload_distribution_stat_legend_traces(spec, payload)


def _ensure_payload_distribution_stat_legend_traces(
    spec: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> None:
    data = spec.get("data")
    if not isinstance(data, list):
        return
    labels = [str(item) for item in (payload.get("labels") or [])]
    series_list = _payload_distribution_series(payload)
    existing_names = {str(trace.get("name") or "") for trace in data if isinstance(trace, Mapping)}
    existing_keys = {
        key
        for trace in data
        if isinstance(trace, Mapping)
        for key in [_canonical_legend_key(trace)]
        if key is not None
    }
    populated_count = sum(1 for series in series_list if _finite_trace_values(series))
    traces: list[dict[str, Any]] = []
    single_group_stats: dict[str, float] = {}
    group_stats: dict[str, dict[str, float]] = {}
    category_labels = [_strip_group_count_suffix(label or f"Group {index}") for index, label in enumerate(labels, start=1)]
    group_colors = _group_trace_colors(data, category_labels)
    legend_x = _distribution_axis_line_x_values(spec, category_labels)
    mean_precision = _mean_precision_from_payload(payload)
    for label, series in zip(labels, series_list, strict=False):
        values = sorted(_finite_trace_values(series))
        if not values:
            continue
        group_label = label or f"Group {len(group_stats) + 1}"
        stat_group_label = _strip_group_count_suffix(group_label)
        prefix = _stat_legend_prefix(stat_group_label, populated_count=populated_count)
        stats = {
            "Min": min(values),
            "Q1": _percentile_sorted(values, 0.25),
            "Median": _percentile_sorted(values, 0.5),
            "Mean": sum(values) / len(values),
            "Q3": _percentile_sorted(values, 0.75),
            "Max": max(values),
        }
        group_stats[group_label] = dict(stats)
        if populated_count == 1:
            single_group_stats = dict(stats)
        for stat_label, value in stats.items():
            name = (
                f"{prefix}{stat_label}="
                f"{_format_metrology_legend_value(stat_label, value, mean_precision=mean_precision)}"
            )
            key = _canonical_legend_key_from_parts(name, stat_label, value)
            if name in existing_names or key in existing_keys:
                continue
            traces.append(
                _legend_only_reference_trace(
                    name=name,
                    value=value,
                    color=group_colors.get(stat_group_label, "#2563eb"),
                    dash=_STAT_DASH_BY_LABEL.get(stat_label, "dot"),
                    x_values=legend_x,
                )
            )
            existing_names.add(name)
            existing_keys.add(key)
    limits = payload.get("limits") if isinstance(payload.get("limits"), Mapping) else payload
    for label, key, color, dash in (
        ("LSL", "lsl", "#b91c1c", "dash"),
        ("Nominal", "nominal", "#0f766e", "solid"),
        ("USL", "usl", "#b91c1c", "dash"),
    ):
        value = _optional_float(limits.get(key)) if isinstance(limits, Mapping) else None
        if value is None:
            continue
        name = f"{label}={_format_metrology_legend_value(label, value, mean_precision=mean_precision)}"
        legend_key = _canonical_legend_key_from_parts(name, label, value)
        if name in existing_names or legend_key in existing_keys:
            continue
        traces.append(
            _legend_only_reference_trace(
                name=name,
                value=value,
                color=color,
                dash=dash,
                x_values=legend_x,
            )
        )
        existing_names.add(name)
        existing_keys.add(legend_key)
    _normalize_existing_semantic_stat_traces(
        data,
        stats=single_group_stats,
        group_stats=group_stats,
        existing_names=existing_names,
        existing_keys=existing_keys,
        populated_count=populated_count,
        mean_precision=mean_precision,
    )
    data.extend(traces)


def _normalize_existing_semantic_stat_traces(
    data: list[Any],
    *,
    stats: Mapping[str, float],
    group_stats: Mapping[str, Mapping[str, float]] | None = None,
    existing_names: set[str],
    existing_keys: set[tuple[str, float | None]],
    populated_count: int,
    mean_precision: int | None,
) -> None:
    group_stats = group_stats or {}
    if not stats and not group_stats:
        return
    label_to_stat = {
        "min": "Min",
        "minimum": "Min",
        "min marker": "Min",
        "max": "Max",
        "maximum": "Max",
        "max marker": "Max",
        "mean": "Mean",
        "mean marker": "Mean",
        "median": "Median",
        "q1": "Q1",
        "q3": "Q3",
    }
    visible_names: set[str] = set()
    for trace in data:
        if not isinstance(trace, dict):
            continue
        label = str(trace.get("name") or "").strip()
        stat_label, value, prefix = _semantic_stat_trace_value(
            label,
            stats=stats,
            group_stats=group_stats,
            label_to_stat=label_to_stat,
            populated_count=populated_count,
        )
        if stat_label is None:
            if _is_semantic_stat_trace_label(label, label_to_stat):
                trace["showlegend"] = False
            continue
        if value is None:
            if _is_semantic_stat_trace_label(label, label_to_stat):
                trace["showlegend"] = False
            continue
        name = (
            f"{prefix}{stat_label}="
            f"{_format_metrology_legend_value(stat_label, value, mean_precision=mean_precision)}"
        )
        legend_key = _canonical_legend_key_from_parts(name, stat_label, value)
        if name in visible_names:
            trace["name"] = name
            trace["showlegend"] = False
            continue
        if name in existing_names and name != label:
            trace["name"] = name
            trace["showlegend"] = False
            continue
        trace["name"] = name
        existing_names.add(name)
        existing_keys.add(legend_key)
        if trace.get("showlegend", True) is not False:
            visible_names.add(name)


def _semantic_stat_trace_value(
    label: str,
    *,
    stats: Mapping[str, float],
    group_stats: Mapping[str, Mapping[str, float]],
    label_to_stat: Mapping[str, str],
    populated_count: int,
) -> tuple[str | None, float | None, str]:
    label_base = _semantic_trace_label_base(label)
    label_key = label_base.casefold()
    stat_label = label_to_stat.get(label_key)
    if stat_label is not None:
        return stat_label, stats.get(stat_label), ""

    for group_label, values in group_stats.items():
        stripped_group_label = _strip_group_count_suffix(group_label)
        group_prefix = _stat_legend_prefix(stripped_group_label, populated_count=populated_count)
        group_key = str(group_label).strip().casefold()
        stripped_group_key = stripped_group_label.casefold()
        for raw_label, canonical_label in label_to_stat.items():
            candidate_keys = {
                f"{group_key} {raw_label}",
                f"{group_key} {raw_label} marker",
                f"{stripped_group_key} {raw_label}",
                f"{stripped_group_key} {raw_label} marker",
                f"({stripped_group_key}) {raw_label}",
                f"({stripped_group_key}) {raw_label} marker",
            }
            if label_key in candidate_keys:
                return canonical_label, values.get(canonical_label), group_prefix
    return None, None, ""


def _is_semantic_stat_trace_label(label: str, label_to_stat: Mapping[str, str]) -> bool:
    label_key = _semantic_trace_label_base(label).casefold()
    if label_key in label_to_stat:
        return True
    return any(
        label_key.endswith(f" {raw_label}") or label_key.endswith(f" {raw_label} marker")
        for raw_label in label_to_stat
    )


def _semantic_trace_label_base(label: str) -> str:
    return str(label or "").split("=", 1)[0].strip()


def _ensure_group_histogram_mean_annotations(
    spec: Mapping[str, Any], payload: Mapping[str, Any], *, include_references: bool = False,
) -> None:
    if str(payload.get("type") or "").strip().casefold() != "histogram":
        return
    groups = _histogram_payload_groups(payload)
    if len(groups) <= 1:
        return
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    data = spec.get("data")
    if not isinstance(data, list):
        return
    existing_names = {str(trace.get("name") or "") for trace in data if isinstance(trace, Mapping)}
    for index, (label, values) in enumerate(groups):
        finite_values = values[np.isfinite(values)]
        if finite_values.size == 0:
            continue
        mean_value = float(np.mean(finite_values))
        color = _ensure_histogram_group_trace_color(spec, str(label), index)
        name = (
            f"{_stat_legend_prefix(str(label), populated_count=len(groups))}Mean="
            f"{_format_metrology_legend_value('Mean', mean_value, mean_precision=_mean_precision_from_payload(payload))}"
        )
        if name in existing_names:
            continue
        data.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": name,
                "x": [mean_value, mean_value],
                "y": [0.0, 0.0],
                "line": {"color": color, "width": 2, "dash": "dashdot"},
                "hovertemplate": f"{name}<extra></extra>",
                "showlegend": True,
            }
        )
        existing_names.add(name)
    if include_references:
        _append_absent_histogram_reference_traces(
            data,
            np.concatenate([values for _label, values in groups]),
            limits=payload.get("limits"),
            mean_precision=_mean_precision_from_payload(payload),
        )


def _ensure_histogram_group_trace_color(spec: Mapping[str, Any], label: str, index: int) -> str:
    fallback_color = _PLOTLY_GROUP_COLORWAY[index % len(_PLOTLY_GROUP_COLORWAY)]
    for trace in spec.get("data") or []:
        if not isinstance(trace, dict):
            continue
        if str(trace.get("type") or "").strip().casefold() not in {"bar", "histogram"}:
            continue
        if str(trace.get("name") or "").strip() != label:
            continue
        marker = trace.get("marker") if isinstance(trace.get("marker"), dict) else {}
        color = marker.get("color")
        if isinstance(color, list):
            color = color[0] if color else None
        if color:
            return str(color)
        line = trace.get("line") if isinstance(trace.get("line"), Mapping) else {}
        line_color = line.get("color")
        if line_color:
            return str(line_color)
        marker = trace.setdefault("marker", {})
        if isinstance(marker, dict):
            marker["color"] = fallback_color
        return fallback_color
    trace_colors = _histogram_trace_colors(spec)
    return trace_colors[index] if index < len(trace_colors) else fallback_color


def _histogram_trace_colors_by_name(spec: Mapping[str, Any]) -> dict[str, str]:
    colors: dict[str, str] = {}
    for trace in spec.get("data") or []:
        if not isinstance(trace, Mapping):
            continue
        marker = trace.get("marker") if isinstance(trace.get("marker"), Mapping) else {}
        color = marker.get("color")
        if isinstance(color, list):
            color = color[0] if color else None
        if color is None:
            line = trace.get("line") if isinstance(trace.get("line"), Mapping) else {}
            color = line.get("color")
        name = str(trace.get("name") or "").strip()
        if name and color:
            colors[name] = str(color)
    return colors


def _histogram_trace_colors(spec: Mapping[str, Any]) -> list[str]:
    colors: list[str] = []
    for trace in spec.get("data") or []:
        if not isinstance(trace, Mapping):
            continue
        if str(trace.get("type") or "").strip().casefold() not in {"bar", "histogram"}:
            continue
        marker = trace.get("marker") if isinstance(trace.get("marker"), Mapping) else {}
        color = marker.get("color")
        if isinstance(color, list):
            color = color[0] if color else None
        if color is None:
            line = trace.get("line") if isinstance(trace.get("line"), Mapping) else {}
            color = line.get("color")
        if color:
            colors.append(str(color))
    return colors


def _stagger_histogram_mean_annotations(
    layout: dict[str, Any],
    mean_annotations: list[tuple[dict[str, Any], float]],
    *,
    bin_width: float | None = None,
) -> None:
    if len(mean_annotations) <= 1:
        return
    sorted_annotations = sorted(
        mean_annotations,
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


def _stagger_histogram_x_annotations(spec: Mapping[str, Any]) -> None:
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    raw_annotations = layout.get("annotations")
    if not isinstance(raw_annotations, list):
        return
    annotations: list[tuple[dict[str, Any], float]] = []
    for annotation in raw_annotations:
        if not isinstance(annotation, dict):
            continue
        if str(annotation.get("xref") or "").strip().casefold() != "x":
            continue
        if str(annotation.get("yref") or "").strip().casefold() != "paper":
            continue
        x_value = _optional_float(annotation.get("x"))
        if x_value is None:
            continue
        annotations.append((annotation, x_value))
    if not annotations:
        return
    data = spec.get("data")
    bin_width = _representative_histogram_bin_width(data) if isinstance(data, list) else None
    _stagger_histogram_mean_annotations(layout, annotations, bin_width=bin_width)


def _is_histogram_plotly_spec(spec: Mapping[str, Any]) -> bool:
    metadata = spec.get("metadata") if isinstance(spec.get("metadata"), Mapping) else {}
    if str(metadata.get("kind") or "").strip().casefold() in {"histogram", "grouped_histogram"}:
        return True
    if str(metadata.get("histogram_y_mode") or "").strip():
        return True
    for trace in spec.get("data") or []:
        if isinstance(trace, Mapping) and str(trace.get("type") or "").strip().casefold() == "histogram":
            return True
    return False


def _normalize_histogram_plotly_axes(spec: Mapping[str, Any]) -> None:
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    yaxis = layout.setdefault("yaxis", {})
    if isinstance(yaxis, dict):
        yaxis["title"] = {"text": "Frequency (%)"}
        yaxis["tickformat"] = ".0%"
        for key in ("range", "tickmode", "tickvals", "ticktext", "nticks"):
            yaxis.pop(key, None)
    xaxis = layout.setdefault("xaxis", {})
    if isinstance(xaxis, dict):
        xaxis["tickformat"] = ".4~g"
        xaxis["automargin"] = True
        title = xaxis.get("title")
        if isinstance(title, dict):
            title["standoff"] = max(int(title.get("standoff") or 0), 20)
        elif title:
            xaxis["title"] = {"text": str(title), "standoff": 20}
    margin = layout.setdefault("margin", {})
    if isinstance(margin, dict):
        margin["b"] = max(int(margin.get("b") or 0), 92)


def _normalize_grouped_histogram_bins(spec: Mapping[str, Any]) -> None:
    for trace in spec.get("data") or []:
        if not isinstance(trace, dict) or str(trace.get("type") or "").casefold() != "bar":
            continue
        x_values = trace.get("x")
        if not isinstance(x_values, list) or not x_values:
            continue
        parsed = [_parse_bin_range_label(value) for value in x_values]
        if not all(item is not None for item in parsed):
            continue
        ranges = [(float(start), float(end), str(label)) for start, end, label in parsed if start is not None and end is not None]
        trace["x"] = [(start + end) / 2.0 for start, end, _label in ranges]
        trace["width"] = [max(end - start, 0.0) for start, end, _label in ranges]
        old_customdata = trace.get("customdata") if isinstance(trace.get("customdata"), list) else []
        customdata = []
        for index, (start, end, label) in enumerate(ranges):
            count = None
            if index < len(old_customdata) and isinstance(old_customdata[index], list) and old_customdata[index]:
                count = old_customdata[index][0]
            customdata.append([start, end, count, label])
        trace["customdata"] = customdata
        trace["hovertemplate"] = (
            "bin=%{customdata[0]:.4g}..%{customdata[1]:.4g}<br>"
            "frequency=%{y:.2%}<br>"
            "count=%{customdata[2]}<extra></extra>"
        )


def _normalize_histogram_bar_trace_y_values(spec: Mapping[str, Any]) -> None:
    for trace in spec.get("data") or []:
        if not isinstance(trace, dict):
            continue
        trace_type = str(trace.get("type") or "").strip().casefold()
        if trace_type == "histogram":
            trace["histnorm"] = "probability"
        if trace_type not in {"bar", "histogram"}:
            continue
        y_values = _finite_trace_values(trace.get("y"))
        if not y_values:
            continue
        total = float(sum(value for value in y_values if value > 0.0))
        max_value = float(max(y_values))
        if total > 1.0 + 1e-9 or max_value > 1.0 + 1e-9:
            denominator = total if total > 0.0 else max_value
            normalized = [float(max(value, 0.0) / denominator) for value in y_values]
        else:
            normalized = [float(max(value, 0.0)) for value in y_values]
        trace["y"] = [float(min(value, 1.0)) for value in normalized]
        trace["hovertemplate"] = str(
            trace.get("hovertemplate")
            or "bin=%{x}<br>frequency=%{y:.2%}<extra></extra>"
        )


_GENERIC_OVERLAY_NAME_PATTERN = re.compile(r"^(?:curve\s+)?overlay\s*\d*$", re.IGNORECASE)


def _normalize_histogram_overlay_traces(spec: Mapping[str, Any]) -> None:
    data = spec.get("data")
    if not isinstance(data, list):
        return
    bin_width = _representative_histogram_bin_width(data)
    overlay_index = 0
    for trace in data:
        if not isinstance(trace, dict) or not _is_histogram_overlay_trace(trace):
            continue
        overlay_index += 1
        trace["name"] = _histogram_overlay_trace_name(trace, overlay_index)
        if bin_width is not None and not _histogram_overlay_trace_is_probability_scaled(trace):
            _scale_overlay_trace_to_probability(trace, bin_width)


def _representative_histogram_bin_width(data: list[Any]) -> float | None:
    widths: list[float] = []
    for trace in data:
        if not isinstance(trace, Mapping):
            continue
        trace_type = str(trace.get("type") or "").strip().casefold()
        if trace_type == "bar":
            raw_width = trace.get("width")
            if isinstance(raw_width, list):
                widths.extend(_finite_positive_values(raw_width))
            else:
                width = _optional_float(raw_width)
                if width is not None and width > 0:
                    widths.append(width)
        elif trace_type == "histogram":
            xbins = trace.get("xbins") if isinstance(trace.get("xbins"), Mapping) else {}
            width = _optional_float(xbins.get("size"))
            if width is not None and width > 0:
                widths.append(width)
    if not widths:
        return None
    return float(np.median(np.asarray(widths, dtype=float)))


def _finite_positive_values(values: Any) -> list[float]:
    output: list[float] = []
    if not isinstance(values, list):
        return output
    for value in values:
        numeric = _optional_float(value)
        if numeric is not None and numeric > 0:
            output.append(numeric)
    return output


def _is_histogram_overlay_trace(trace: Mapping[str, Any]) -> bool:
    if str(trace.get("type") or "").strip().casefold() != "scatter":
        return False
    fill = str(trace.get("fill") or "").strip().casefold()
    if fill and fill != "none":
        return True
    axis, value = _constant_line_axis_and_value(trace)
    if axis and value is not None:
        return False
    name = str(trace.get("name") or "").strip()
    name_key = name.casefold()
    return bool(
        _GENERIC_OVERLAY_NAME_PATTERN.match(name)
        or "selected model" in name_key
        or "kde reference" in name_key
        or "best fit" in name_key
        or "tail" in name_key
    )


def _histogram_overlay_trace_name(trace: Mapping[str, Any], overlay_index: int) -> str:
    current_name = str(trace.get("name") or "").strip().casefold()
    if "tail" in current_name:
        return "Tail shading"
    if "kde" in current_name:
        return "KDE reference"
    if "selected model" in current_name or "best fit" in current_name:
        return "Selected model curve"
    line = trace.get("line") if isinstance(trace.get("line"), Mapping) else {}
    dash = str(line.get("dash") or trace.get("dash") or "").strip().casefold()
    fill = str(trace.get("fill") or "").strip().casefold()
    if fill and fill != "none":
        return "Tail shading"
    if dash and dash not in {"solid", "none"}:
        return "KDE reference"
    return "Selected model curve" if overlay_index == 1 else f"Model curve {overlay_index}"


def _histogram_overlay_trace_is_probability_scaled(trace: Mapping[str, Any]) -> bool:
    meta = trace.get("meta") if isinstance(trace.get("meta"), Mapping) else {}
    if str(meta.get("data_policy") or "").strip().casefold() == "resolved_curve":
        return True
    if str(meta.get("y_unit") or "").strip().casefold() in {"probability", "relative_percent", "percent"}:
        return True
    return str(trace.get("y_unit") or "").strip().casefold() in {
        "probability",
        "relative_percent",
        "percent",
    }


def _scale_overlay_trace_to_probability(trace: dict[str, Any], bin_width: float) -> None:
    y_values = _finite_trace_values(trace.get("y"))
    if not y_values:
        return
    y_array = np.asarray(y_values, dtype=float)
    if y_array.size == 0:
        return
    scaled = y_array * float(bin_width)
    trace["y"] = [float(max(value, 0.0)) for value in scaled.tolist()]
    trace["hovertemplate"] = str(trace.get("hovertemplate") or "%{x}<br>%{y:.2%}<extra></extra>")


def _apply_payload_histogram_overlay_plotly_y(
    spec: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> None:
    """Prefer dashboard-scaled overlay curves supplied by Metroliza visual metadata.

    Static histogram metadata carries curve ``y`` values in Matplotlib's rendered
    coordinate space. The companion ``plotly_y`` values are already normalized to
    the interactive histogram's probability scale and must win after generic
    package normalization.
    """

    if str(payload.get("type") or "").strip().casefold() != "histogram":
        return
    data = spec.get("data")
    if not isinstance(data, list):
        return
    overlay_rows = _histogram_plotly_overlay_rows(payload)
    if not overlay_rows:
        return
    used: set[int] = set()
    overlay_index = 0
    for trace in data:
        if not isinstance(trace, dict) or not _is_histogram_overlay_trace(trace):
            continue
        overlay_index += 1
        trace_label = _histogram_overlay_trace_name(trace, overlay_index)
        row_index = _matching_histogram_overlay_row_index(trace_label, overlay_rows, used)
        if row_index is None:
            row_index = _next_unused_histogram_overlay_row_index(overlay_rows, used)
        if row_index is None:
            continue
        used.add(row_index)
        _row_label, row_x_values, y_values = overlay_rows[row_index]
        trace_x_values = _finite_trace_values(trace.get("x"))
        if row_x_values and len(y_values) != len(row_x_values):
            continue
        if not row_x_values and trace_x_values and len(y_values) != len(trace_x_values):
            continue
        if row_x_values:
            trace["x"] = list(row_x_values)
        trace["y"] = list(y_values)
        trace["hovertemplate"] = str(trace.get("hovertemplate") or "%{x}<br>%{y:.2%}<extra></extra>")


def _histogram_plotly_overlay_rows(payload: Mapping[str, Any]) -> list[tuple[str, list[float], list[float]]]:
    rows = _histogram_modeled_overlay_rows(payload)
    output: list[tuple[str, list[float], list[float]]] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind") or "").strip().casefold()
        if kind and kind != "curve":
            continue
        y_values = _finite_trace_values(row.get("plotly_y"))
        if len(y_values) < 2:
            continue
        x_values = _finite_trace_values(row.get("x"))
        if x_values and len(x_values) != len(y_values):
            continue
        output.append((_histogram_overlay_row_label(row, index=index), x_values, y_values))
    return output


def _histogram_modeled_overlay_rows(payload: Mapping[str, Any]) -> list[Any]:
    visual_metadata = payload.get("visual_metadata") if isinstance(payload.get("visual_metadata"), Mapping) else {}
    modeled_overlays = (
        visual_metadata.get("modeled_overlays")
        if isinstance(visual_metadata.get("modeled_overlays"), Mapping)
        else {}
    )
    rows = modeled_overlays.get("rows") if isinstance(modeled_overlays, Mapping) else None
    if isinstance(rows, list):
        return rows
    rows = payload.get("modeled_overlay_rows")
    return rows if isinstance(rows, list) else []


def _histogram_overlay_row_label(row: Mapping[str, Any], *, index: int) -> str:
    explicit = str(row.get("label") or row.get("text") or "").strip()
    if explicit:
        return explicit
    if row.get("fill_to_baseline"):
        return "Tail shading"
    dash = row.get("dash")
    if isinstance(dash, list | tuple) and dash:
        return "KDE reference"
    return "Selected model curve" if index == 1 else f"Model curve {index}"


def _matching_histogram_overlay_row_index(
    trace_label: str,
    overlay_rows: list[tuple[str, list[float], list[float]]],
    used: set[int],
) -> int | None:
    normalized_trace_label = _normalized_histogram_overlay_label(trace_label)
    for index, (row_label, _x_values, _y_values) in enumerate(overlay_rows):
        if index in used:
            continue
        if _normalized_histogram_overlay_label(row_label) == normalized_trace_label:
            return index
    return None


def _next_unused_histogram_overlay_row_index(
    overlay_rows: list[tuple[str, list[float], list[float]]],
    used: set[int],
) -> int | None:
    for index, _row in enumerate(overlay_rows):
        if index not in used:
            return index
    return None


def _normalized_histogram_overlay_label(label: str) -> str:
    text = str(label or "").strip().casefold()
    if "kde" in text:
        return "kde reference"
    if "tail" in text:
        return "tail shading"
    if "selected model" in text or "best fit" in text or "model curve" in text:
        return "selected model curve"
    return text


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


def _dedupe_visible_stat_legend_items(spec: Mapping[str, Any]) -> None:
    data = spec.get("data")
    if not isinstance(data, list):
        return
    seen: set[tuple[str, float | None]] = set()
    for trace in data:
        if not isinstance(trace, dict):
            continue
        if trace.get("showlegend", True) is False:
            continue
        key = _canonical_legend_key(trace)
        if key is None:
            continue
        if key in seen:
            trace["showlegend"] = False
            continue
        seen.add(key)


def _is_canonical_stat_legend_item_name(name: str) -> bool:
    left, separator, value = str(name or "").partition("=")
    if not separator or not value.strip():
        return False
    label = left.strip().split(" ")[-1].casefold()
    return label in _REFERENCE_LEGEND_LABELS


def _legend_line_x_values(category_labels: list[str]) -> list[Any]:
    if category_labels:
        return [0.5, len(category_labels) + 0.5]
    return [None, None]


def _distribution_axis_line_x_values(spec: Mapping[str, Any], category_labels: list[str]) -> list[Any]:
    layout = spec.get("layout")
    if isinstance(layout, Mapping):
        xaxis = layout.get("xaxis")
        if isinstance(xaxis, Mapping):
            axis_range = xaxis.get("range")
            if isinstance(axis_range, list | tuple) and len(axis_range) >= 2:
                start = _optional_float(axis_range[0])
                end = _optional_float(axis_range[1])
                if start is not None and end is not None and end > start:
                    return [start, end]
            tickvals = xaxis.get("tickvals")
            if isinstance(tickvals, list | tuple):
                numeric_ticks = [
                    value
                    for raw_tick in tickvals
                    if (value := _optional_float(raw_tick)) is not None
                ]
                if numeric_ticks:
                    return [min(numeric_ticks) - 0.5, max(numeric_ticks) + 0.5]
    return _legend_line_x_values(category_labels)


def _is_aggregate_box_trace(trace: Mapping[str, Any], *, group_count: int) -> bool:
    if group_count <= 1 or str(trace.get("type") or "").strip().casefold() != "box":
        return False
    for key in ("q1", "median", "q3", "lowerfence", "upperfence", "mean"):
        values = trace.get(key)
        if isinstance(values, list | tuple) and len(values) > 1:
            return True
    return False


def _trace_primary_color(trace: Mapping[str, Any]) -> str | None:
    marker = trace.get("marker") if isinstance(trace.get("marker"), Mapping) else {}
    line = trace.get("line") if isinstance(trace.get("line"), Mapping) else {}
    for raw_color in (marker.get("color"), line.get("color"), trace.get("fillcolor")):
        if isinstance(raw_color, str) and raw_color.strip():
            return raw_color.strip()
    return None


def _group_trace_colors(data: list[Any], category_labels: list[str]) -> dict[str, str]:
    colors: dict[str, str] = {}
    for index, group_label in enumerate(category_labels):
        fallback = _PLOTLY_GROUP_COLORWAY[index % len(_PLOTLY_GROUP_COLORWAY)]
        colors[group_label] = fallback
    for index, trace in enumerate(data):
        if not isinstance(trace, Mapping):
            continue
        trace_type = str(trace.get("type") or "").strip().casefold()
        if trace_type not in {"violin", "box"}:
            continue
        raw_name = str(trace.get("name") or "").strip()
        group_label = _strip_group_count_suffix(raw_name)
        if not group_label and index < len(category_labels):
            group_label = category_labels[index]
        color = _trace_primary_color(trace)
        if group_label and color:
            colors[_strip_group_count_suffix(group_label)] = color
    return colors


def _infer_decimal_places(values: list[float], *, max_decimals: int = 6) -> int | None:
    if not values:
        return None
    for decimals in range(max_decimals + 1):
        tolerance = max(1e-12, 10.0 ** (-(decimals + 3)))
        if all(math.isclose(value, round(value, decimals), rel_tol=0.0, abs_tol=tolerance) for value in values):
            return decimals
    return max_decimals


def _mean_precision_from_payload(payload: Mapping[str, Any]) -> int:
    payload_type = str(payload.get("type") or "").strip().casefold()
    values: list[float] = []
    max_precision = 8
    if payload_type in {"distribution", "iqr"}:
        for series in _payload_distribution_series(payload):
            values.extend(_finite_trace_values(series))
    elif payload_type == "histogram":
        max_precision = 4
        groups = _histogram_payload_groups(payload)
        for _label, series in groups:
            values.extend(float(value) for value in series.tolist())
    else:
        values.extend(_finite_trace_values(payload.get("values")))
    decimals = _infer_decimal_places(values)
    if decimals is None:
        return min(4, max_precision)
    return max(0, min(decimals + 1, max_precision))


def _parse_valued_legend_label(name: str) -> tuple[str, float] | None:
    match = _VALUED_LEGEND_LABEL_PATTERN.match(str(name or "").strip())
    if match is None:
        return None
    value = _optional_float(match.group("value"))
    if value is None:
        return None
    label = match.group("label").strip()
    canonical_label = _canonical_legend_label(label)
    if canonical_label is None:
        return None
    return canonical_label, value


def _canonical_legend_label(label: str) -> str | None:
    label_base = str(label or "").strip()
    if label_base.startswith("(") and ")" in label_base:
        label_base = label_base.rsplit(")", 1)[-1].strip()
    label_key = label_base.split()[-1].casefold() if label_base.split() else ""
    display = _REFERENCE_LEGEND_DISPLAY_LABELS.get(label_key)
    if display is not None:
        return display
    mapped = {
        "minimum": "Min",
        "maximum": "Max",
    }.get(label_key)
    return mapped


def _is_group_prefixed_legend_label(label: str) -> bool:
    text = str(label or "").strip()
    if text.startswith("(") and ")" in text:
        return True
    parts = text.split()
    if len(parts) <= 1:
        return False
    return _canonical_legend_label(parts[-1]) is not None


def _canonical_legend_key_from_parts(
    name: str,
    label: str,
    value: float | None,
) -> tuple[str, float | None]:
    canonical_label = _canonical_legend_label(label) or str(label or "").strip()
    numeric = None if value is None else round(float(value), 12)
    group_prefix = ""
    left = str(name or "").partition("=")[0].strip()
    if left.startswith("(") and ")" in left:
        group_prefix = left.split(")", 1)[0].strip() + ")"
    return (f"{group_prefix} {canonical_label}".strip(), numeric)


def _canonical_legend_key(trace: Mapping[str, Any]) -> tuple[str, float | None] | None:
    name = str(trace.get("name") or "").strip()
    parsed = _parse_valued_legend_label(name)
    if parsed is not None:
        label, parsed_value = parsed
        return _canonical_legend_key_from_parts(name, label, parsed_value)
    label = _canonical_legend_label(_semantic_trace_label_base(name))
    if label is None and _plain_string_key_dict(trace) and all(
        trace.get(axis) is None or (
            type(trace.get(axis)) in (list, tuple)
            and all(type(value) is float for value in trace[axis])
        ) for axis in ("x", "y")
    ):
        return None
    axis, value = _constant_line_axis_and_value(trace)
    if axis is None and value is None:
        return None
    if label is None:
        return None
    return _canonical_legend_key_from_parts(name, label, value)


def _apply_histogram_y_range_from_bar_heights(spec: Mapping[str, Any]) -> None:
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    max_height = _histogram_bar_max_height(spec.get("data") or [])
    if max_height is None:
        return
    yaxis = layout.setdefault("yaxis", {})
    if not isinstance(yaxis, dict):
        return
    upper = max(float(max_height) * 1.08, 1e-9)
    yaxis["range"] = [0.0, upper]


def _histogram_bar_max_height(data: Any) -> float | None:
    maxima: list[float] = []
    for trace in data:
        if not isinstance(trace, Mapping):
            continue
        trace_type = str(trace.get("type") or "").strip().casefold()
        if trace_type == "bar":
            y_values = _finite_trace_values(trace.get("y"))
            if y_values:
                maxima.append(max(y_values))
        elif trace_type == "histogram":
            maximum = _histogram_trace_probability_max(trace)
            if maximum is not None:
                maxima.append(maximum)
    if not maxima:
        return None
    return max(maxima)


def _histogram_trace_probability_max(trace: Mapping[str, Any]) -> float | None:
    values = _finite_trace_values(trace.get("x"))
    if not values:
        return None
    xbins = trace.get("xbins") if isinstance(trace.get("xbins"), Mapping) else {}
    start = _optional_float(xbins.get("start"))
    end = _optional_float(xbins.get("end"))
    size = _optional_float(xbins.get("size"))
    if start is not None and end is not None and size is not None and size > 0 and end > start:
        bins = max(1, int(math.ceil((end - start) / size)))
        counts, _edges = np.histogram(values, bins=bins, range=(start, end))
    else:
        counts, _edges = np.histogram(values, bins=max(1, int(math.sqrt(len(values)))))
    denominator = max(len(values), 1)
    return float(np.max(counts) / denominator) if counts.size else None


def _spec_mean_precision(spec: Mapping[str, Any]) -> int | None:
    metadata = spec.get("metadata") if isinstance(spec.get("metadata"), Mapping) else {}
    raw_precision = metadata.get("mean_precision")
    try:
        precision = int(raw_precision)
    except (TypeError, ValueError):
        return None
    max_precision = 4 if _is_histogram_plotly_spec(spec) else 8
    return max(0, min(precision, max_precision))


def _percentile_sorted(values: list[float], fraction: float) -> float:
    if not values:
        return float("nan")
    if len(values) == 1:
        return float(values[0])
    position = (len(values) - 1) * fraction
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return float(values[lower])
    weight = position - lower
    return float(values[lower] * (1.0 - weight) + values[upper] * weight)


def _parse_bin_range_label(value: Any) -> tuple[float, float, str] | None:
    text = str(value or "").strip()
    match = _BIN_RANGE_PATTERN.match(text)
    if match is None:
        return None
    try:
        start = float(match.group(1))
        end = float(match.group(2))
    except ValueError:
        return None
    if not (math.isfinite(start) and math.isfinite(end) and end > start):
        return None
    return start, end, text


def _normalize_reference_trace_names_and_annotations(
    spec: Mapping[str, Any],
    *,
    add_missing_annotations: bool = True,
    include_mean: bool = True,
) -> None:
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    is_histogram = _is_histogram_plotly_spec(spec)
    mean_precision = _spec_mean_precision(spec)
    existing_annotations = layout.get("annotations")
    annotations_valid = isinstance(existing_annotations, list)
    annotations = existing_annotations if annotations_valid else []
    existing_text = {
        str(annotation.get("text") or "")
        for annotation in annotations
        if isinstance(annotation, Mapping)
    }
    for trace in spec.get("data") or []:
        if not isinstance(trace, dict):
            continue
        label = str(trace.get("name") or "").strip()
        parsed_label = _parse_valued_legend_label(label)
        parsed_value = None
        if parsed_label is not None:
            label_left = label.partition("=")[0].strip()
            if _is_group_prefixed_legend_label(label_left):
                continue
            display_label, parsed_value = parsed_label
        else:
            label_key = label.casefold()
            display_label = _REFERENCE_LEGEND_DISPLAY_LABELS.get(label_key)
        if display_label is None:
            continue
        if not include_mean and display_label.casefold() == "mean":
            continue
        axis, value = _constant_line_axis_and_value(trace)
        if value is None:
            value = parsed_value
        if value is None:
            continue
        display = (
            f"{display_label}="
            f"{_format_metrology_legend_value(display_label, value, mean_precision=mean_precision)}"
        )
        trace["name"] = display
        if is_histogram and axis == "x":
            _normalize_histogram_reference_trace(trace, value=value, label=display_label, display=display)
            continue
        if display in existing_text or not add_missing_annotations:
            continue
        annotation = _reference_annotation(axis=axis, value=value, text=display, color=_trace_line_color(trace))
        if annotation is not None:
            if not annotations_valid:
                layout["annotations"] = annotations
                annotations_valid = True
            annotations.append(annotation)
            existing_text.add(display)


def _normalize_histogram_reference_trace(
    trace: dict[str, Any],
    *,
    value: float,
    label: str,
    display: str,
) -> None:
    trace["type"] = "scatter"
    trace["mode"] = "lines"
    trace["name"] = display
    trace["x"] = [value, value]
    trace["y"] = [0.0, 0.0]
    trace["showlegend"] = True
    trace["hovertemplate"] = f"{display}<extra></extra>"
    if label in _HISTOGRAM_VISIBLE_REFERENCE_LABELS:
        trace.pop("visible", None)
    else:
        trace["visible"] = "legendonly"


def _drop_histogram_reference_shapes_and_annotations(spec: Mapping[str, Any]) -> None:
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    shapes = layout.get("shapes")
    if isinstance(shapes, list):
        kept_shapes = [shape for shape in shapes if not _is_histogram_vertical_line_shape(shape)]
        if kept_shapes:
            layout["shapes"] = kept_shapes
        else:
            layout.pop("shapes", None)
    annotations = layout.get("annotations")
    if isinstance(annotations, list):
        kept_annotations = [
            annotation
            for annotation in annotations
            if not _is_histogram_reference_annotation(annotation)
        ]
        if kept_annotations:
            layout["annotations"] = kept_annotations
        else:
            layout.pop("annotations", None)


def _is_histogram_vertical_line_shape(shape: Any) -> bool:
    if not isinstance(shape, Mapping):
        return False
    if str(shape.get("type") or "").strip().casefold() != "line":
        return False
    if str(shape.get("xref") or "").strip().casefold() != "x":
        return False
    if str(shape.get("yref") or "").strip().casefold() != "paper":
        return False
    x0 = _optional_float(shape.get("x0"))
    x1 = _optional_float(shape.get("x1"))
    return x0 is not None and x1 is not None and math.isclose(x0, x1, rel_tol=1e-9, abs_tol=1e-12)


def _is_histogram_reference_annotation(annotation: Any) -> bool:
    if not isinstance(annotation, Mapping):
        return False
    if str(annotation.get("xref") or "").strip().casefold() != "x":
        return False
    if str(annotation.get("yref") or "").strip().casefold() != "paper":
        return False
    text = str(annotation.get("text") or "").strip()
    parsed = _parse_valued_legend_label(text)
    return parsed is not None


def _normalize_histogram_reference_line_heights(spec: Mapping[str, Any]) -> None:
    max_height = _histogram_bar_max_height(spec.get("data") or [])
    height = float(max_height) if max_height is not None and math.isfinite(float(max_height)) else 0.0
    data = spec.get("data")
    if not isinstance(data, list):
        return
    for trace in data:
        if not isinstance(trace, dict):
            continue
        label, value = _histogram_reference_trace_label_and_value(trace)
        if label is None or value is None:
            continue
        trace["type"] = "scatter"
        trace["mode"] = "lines"
        trace["x"] = [value, value]
        trace["y"] = [0.0, height]
        trace["showlegend"] = True
        if not trace.get("hovertemplate"):
            trace["hovertemplate"] = f"{trace.get('name') or label}<extra></extra>"
        if label in _HISTOGRAM_VISIBLE_REFERENCE_LABELS:
            trace.pop("visible", None)
        else:
            trace["visible"] = "legendonly"


def _histogram_reference_trace_label_and_value(trace: Mapping[str, Any]) -> tuple[str | None, float | None]:
    if str(trace.get("type") or "").strip().casefold() != "scatter":
        return None, None
    mode = str(trace.get("mode") or "").strip().casefold()
    if "lines" not in mode:
        return None, None
    name = str(trace.get("name") or "").strip()
    parsed = _parse_valued_legend_label(name)
    parsed_label: str | None = None
    parsed_value: float | None = None
    if parsed is not None:
        parsed_label, parsed_value = parsed
    axis, axis_value = _constant_line_axis_and_value(trace)
    if axis and axis != "x":
        return None, None
    label = parsed_label or _canonical_legend_label(_semantic_trace_label_base(name))
    value = axis_value if axis_value is not None else parsed_value
    if label is None or value is None:
        return None, None
    return label, value


def _constant_line_axis_and_value(trace: Mapping[str, Any]) -> tuple[str, float | None]:
    x_values = _finite_trace_values(trace.get("x"))
    y_values = _finite_trace_values(trace.get("y"))
    if len(x_values) >= 2 and all(math.isclose(value, x_values[0]) for value in x_values):
        return "x", x_values[0]
    if len(y_values) >= 2 and all(math.isclose(value, y_values[0]) for value in y_values):
        return "y", y_values[0]
    return "", None


def _finite_trace_values(values: Any) -> list[float]:
    return _finite_float_list(values)


def _reference_annotation(*, axis: str, value: float, text: str, color: str) -> dict[str, Any] | None:
    annotation: dict[str, Any] = {
        "text": text,
        "showarrow": False,
        "font": {"size": 11, "color": color},
        "bgcolor": "#ffffff",
        "bordercolor": "#cbd5e1",
        "borderwidth": 1,
        "borderpad": 3,
        "opacity": 1.0,
    }
    if axis == "x":
        annotation.update({"xref": "x", "yref": "paper", "x": value, "y": 1.04, "yanchor": "bottom"})
        return annotation
    if axis == "y":
        annotation.update(
            {
                "xref": "paper",
                "yref": "y",
                "x": 1.0,
                "y": value,
                "xanchor": "right",
                "yanchor": "top",
                "yshift": -4,
            }
        )
        return annotation
    return None


def _trace_line_color(trace: Mapping[str, Any]) -> str:
    line = trace.get("line") if isinstance(trace.get("line"), Mapping) else {}
    return str(line.get("color") or "#111827")


def _format_plotly_value(value: float) -> str:
    magnitude = abs(value)
    if magnitude >= 10_000 or (0.0 < magnitude < 0.001):
        return f"{value:.4g}"
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _normalize_plotly_annotation_boxes(spec: Mapping[str, Any]) -> None:
    layout = spec.get("layout")
    if not isinstance(layout, dict):
        return
    annotations = layout.get("annotations")
    if not isinstance(annotations, list):
        return
    for annotation in annotations:
        if not isinstance(annotation, dict):
            continue
        annotation["bgcolor"] = "#ffffff"
        annotation["bordercolor"] = annotation.get("bordercolor") or "#cbd5e1"
        annotation["borderwidth"] = max(int(annotation.get("borderwidth") or 0), 1)
        annotation["borderpad"] = max(int(annotation.get("borderpad") or 0), 3)
        annotation["opacity"] = 1.0


__all__ = [
    "ChartArtifactPngResult",
    "HistogramRenderResult",
    "HistogramStatsTable",
    "PLOTSTATS_EXPORT_CHARTS_ENV_VAR",
    "build_chart_artifact",
    "build_dashboard_plotly_spec",
    "build_histogram_stats_table",
    "build_histogram_stats_tables",
    "build_plotstats_dashboard_spec",
    "metroliza_dashboard_plotstats_theme",
    "normalize_distribution_stat_legend",
    "plotstats_export_charts_enabled",
    "render_chart_artifact_png",
    "render_histogram_png",
]
