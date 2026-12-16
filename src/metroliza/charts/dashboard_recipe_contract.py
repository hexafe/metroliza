"""Presentation contracts shared by Reports, CSV Summary and the offline controls."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import json
from typing import Any


# Only the preview PNG is drawn from the styled preview traces. The report
# image is supplied by the workbook, and CSV PNGs have independent renderers.
_VISUAL_OPTIONS = (
    "palette",
    "opacity",
    "marker_size",
    "marker_symbol",
    "outline",
    "bar_pattern",
    "stat_lines",
    "reference_lines",
    "point_marks",
    "theme_switch",
)
RENDERER_CAPABILITIES = {
    "interactive_html": {**dict.fromkeys(_VISUAL_OPTIONS, "yes"), "point_marks": "local"},
    "static_layers": {**dict.fromkeys(_VISUAL_OPTIONS, "no"), "palette": "export"},
    "csv_png": dict.fromkeys(_VISUAL_OPTIONS, "no"),
    "workbook_snapshot": dict.fromkeys(_VISUAL_OPTIONS, "no"),
    "preview_png": {
        **dict.fromkeys(_VISUAL_OPTIONS, "preview"),
        "point_marks": "no",
        "theme_switch": "no",
    },
}

# The group tables have no per-group axis ranges, filter fingerprints or proof
# of disjoint membership. In particular a reference population may overlap a group.
GROUP_COMPARISON_SCOPE = (
    '<p class="comparison-scope">Scales: unverified across plots. '
    "Filters: unverified across groups. Datasets: different groups may share rows.</p>"
)

# Screen variants of the six recipe slots. Keep the saved swatches portable.
# The categorical sets are tested after compositing and full-severity CVD simulation.
_LIGHT = {
    "auto": ("#095c96", "#ab3101", "#548c58", "#a96592", "#b27202", "#0f8abe"),
    "colorblind_distinct": ("#095c96", "#a02d02", "#548c58", "#b66691", "#838308", "#0f8abe"),
    "high_color_groups": ("#37905e", "#ab3101", "#7270b9", "#ea2a8a", "#5e8c3e", "#b27202"),
    "toned_report": ("#275b58", "#c9631f", "#4b84b7", "#6a874b", "#963c20", "#6a5d85"),
    "soft_pastel_review": ("#5a8a70", "#c96445", "#4a82c1", "#be6198", "#1c7420", "#8d810c"),
    "scientific_gradient": ("#00204c", "#243969", "#3a506f", "#5a626b", "#746f54", "#907b24"),
    "diverging_nominal": ("#851632", "#ae422f", "#aa705a", "#54869a", "#265e94", "#163f72"),
    "highlight_gradient": ("#a23600", "#8b4200", "#875900", "#796b00", "#5f7400", "#378000"),
    "print": ("#111111", "#262626", "#3b3b3b", "#505050", "#656565", "#787878"),
}
_DARK = {
    "auto": ("#709cc5", "#e49055", "#48ae8e", "#e0aac6", "#eeb64a", "#8fd2fc"),
    "colorblind_distinct": ("#6799c3", "#e8975b", "#59bda0", "#f8becf", "#f4eb81", "#97cef1"),
    "high_color_groups": ("#6dc0a1", "#e8975b", "#a09bcb", "#d65b9c", "#a4d787", "#ecc752"),
    "toned_report": ("#70847b", "#e19c74", "#9abadd", "#bad4a2", "#b4735c", "#9d92aa"),
    "soft_pastel_review": ("#94d2bf", "#f8ad91", "#9da3b8", "#efbdec", "#daec93", "#ffe775"),
    "scientific_gradient": ("#728bb5", "#8a9cb6", "#a1abb1", "#bcbca2", "#d9ce82", "#f4eb81"),
    "diverging_nominal": ("#f27e81", "#ffae91", "#ffdcc2", "#b8e3f7", "#86c0ee", "#719cf0"),
    "highlight_gradient": ("#ff915d", "#ffb159", "#ffcc50", "#f5db56", "#c9db63", "#a6db72"),
    "print": ("#959595", "#aaaaaa", "#bfbfbf", "#d4d4d4", "#e9e9e9", "#ffffff"),
}

# A scatter line can also be a statistic, a reference or a fitted curve.
RECIPE_TRACE_TYPES = {
    "histogram": ("histogram", "bar", "scatter"),
    "grouped_histogram": ("histogram", "bar", "scatter"),
    "distribution": ("violin", "box", "scatter", "scattergl"),
    "violin": ("violin", "scatter"),
    "box": ("box", "scatter"),
    "iqr": ("box", "scatter"),
    "scatter": ("scatter", "scattergl"),
    "trend": ("scatter", "scattergl"),
    # A standalone fitted line can lack a chart kind in older exports.
    "model_curve": ("scatter", "scattergl"),
    "default": ("scatter", "scattergl"),
    "time_series": ("scatter", "scattergl"),
    "time_series_raw_aggregate": ("scatter", "scattergl"),
}


def recipe_display_styles(theme: str) -> dict[str, dict[str, Any]]:
    dark = theme == "dark"
    palettes = _DARK if dark else _LIGHT
    palettes = {
        **palettes,
        "professional_contrast": palettes["auto"],
        "distinct": palettes["colorblind_distinct"],
    }
    return {
        name: {
            "palette": list(colors),
            "stat": "#d3dce6" if dark else "#344250",
            "population": "#bcbcbc" if dark else "#505050",
            "limit": "#ffb454" if dark else "#9a3900",
            "nominal": "#5fd6ba" if dark else "#006a58",
            "opacity": 0.9,
            "populationOpacity": 0.8,
        }
        for name, colors in palettes.items()
    }


def recipe_settings_error(settings: Mapping[str, Any]) -> str:
    """Reject partial versioned blocks before applying any presentation overrides."""
    if settings.get("schema") != "metroliza.dashboard_plotly_visuals.v1":
        return "unsupported recipe schema"
    recipe = settings.get("recipe")
    if not isinstance(recipe, str) or recipe not in (
        *_LIGHT,
        "professional_contrast",
        "distinct",
        "custom",
    ):
        return "unsupported recipe"
    series = settings.get("series")
    if not isinstance(series, dict) or not all(
        isinstance(series.get(key), dict) for key in ("comparison_focus", "population_baseline")
    ):
        return "missing series settings"
    palette = series.get("palette")
    if (
        not isinstance(palette, list)
        or not palette
        or not all(isinstance(c, str) and c for c in palette)
    ):
        return "missing series palette"
    return _line_settings_error(settings)


def _line_settings_error(settings: Mapping[str, Any]) -> str:
    lines = settings.get("reference_lines")
    if not isinstance(lines, dict) or set(lines) != {"lsl", "usl", "nominal"}:
        return "missing or unsupported reference lines"
    if not all(isinstance(line, dict) for line in lines.values()):
        return "invalid reference line"
    if not isinstance(settings.get("stat_lines"), dict):
        return "missing statistic lines"
    return ""


def apply_recipe_theme(settings: dict[str, Any], theme: str) -> None:
    """Resolve a private, already merged Plotly settings block for its canvas."""
    style = recipe_display_styles(theme).get(settings.get("recipe"))
    if not style:
        return
    series = settings["series"]
    series.update(palette=style["palette"], always_distinguish=True, marker_opacity=1)
    settings["stat_lines"].update(global_color=style["stat"], opacity=1)
    series["comparison_focus"]["opacity"] = {"default": style["opacity"]}
    series["population_baseline"].update(
        color=style["population"],
        opacity={"default": style["populationOpacity"]},
    )
    for key, line in settings["reference_lines"].items():
        line["color"] = style["nominal" if key == "nominal" else "limit"]


# Include the plotted records and their meaning, never Plotly styling, assets
# or browser-local state. Serialize at most one trace at a time.
_RESULT_FIELDS = (
    "type",
    "name",
    "xaxis",
    "yaxis",
    "x",
    "y",
    "ids",
    "customdata",
    "text",
    "hovertext",
    "xbins",
    "ybins",
    "histfunc",
    "histnorm",
    "q1",
    "median",
    "q3",
    "lowerfence",
    "upperfence",
)


def dashboard_snapshot_id(scope: Mapping[str, Any], charts: Iterable[Mapping[str, Any]]) -> str:
    """Bind browser marks to one exported result, even when a path and positions recur."""
    digest = hashlib.sha256()

    def record_hash(value: Any) -> bytes:
        payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).digest()

    digest.update(record_hash(scope))
    for chart in charts:
        bundle = chart.get("plotly_spec") or {}
        spec = bundle.get("light") or bundle
        digest.update(
            record_hash(
                [
                    chart.get("plotly_chart_key") or chart.get("id"),
                    chart.get("title"),
                    chart.get("chart_type"),
                    chart.get("group_labels"),
                    chart.get("stats_tables"),
                ]
            )
        )
        # Recipes can move a population behind comparison points. Sort the
        # fixed-size hashes, preserving both duplicate series and point order.
        series = sorted(
            record_hash({key: trace[key] for key in _RESULT_FIELDS if key in trace})
            for trace in spec.get("data") or ()
            if isinstance(trace, Mapping)
        )
        digest.update(len(series).to_bytes(8, "big"))
        for item in series:
            digest.update(item)
    return digest.hexdigest()
