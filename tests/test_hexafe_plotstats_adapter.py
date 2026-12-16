from __future__ import annotations

from dataclasses import dataclass
import sys
from types import ModuleType, SimpleNamespace

import pytest

from metroliza.charts.hexafe_plotstats_adapter import (
    PLOTSTATS_EXPORT_CHARTS_ENV_VAR,
    _fallback_dashboard_plotly_spec,
    _is_histogram_plotly_spec,
    build_chart_artifact,
    build_dashboard_plotly_spec,
    build_histogram_stats_table,
    build_plotstats_dashboard_spec,
    metroliza_dashboard_plotstats_theme,
    normalize_distribution_stat_legend,
    plotstats_export_charts_enabled,
    render_chart_artifact_png,
    render_histogram_png,
)


def test_metroliza_dashboard_plotstats_theme_includes_visual_settings() -> None:
    theme = metroliza_dashboard_plotstats_theme()

    assert theme["colors"]["colorway"]
    assert theme["visual"]["series"]["palette"] == theme["colors"]["colorway"]
    assert "opacity" not in theme["visual"]["series"]
    assert "marker_symbols" in theme["visual"]["series"]
    assert "patterns" in theme["visual"]["series"]


def test_histogram_stats_table_uses_export_style_rows() -> None:
    table = build_histogram_stats_table([1.0, 2.0, 3.0], title="Cycle Time")

    assert table is not None
    assert table.title == "Cycle Time"
    rows = dict(table.rows)
    assert rows["Mean"] == "2.000"
    assert rows["Samples"] == "3"


def test_render_histogram_png_uses_hexafe_plotstats_when_available(monkeypatch) -> None:
    calls: dict[str, object] = {}

    class FakeHistogramConfig:
        def __init__(self, *, bins, density, include_fit):
            calls["config"] = {
                "bins": bins,
                "density": density,
                "include_fit": include_fit,
            }

    @dataclass(frozen=True)
    class FakeSpecLimits:
        lsl: float | None = None
        nominal: float | None = None
        usl: float | None = None

    @dataclass(frozen=True)
    class FakePayload:
        table_rows: tuple = ()

    @dataclass(frozen=True)
    class FakeTableRow:
        label: str
        value: str
        kind: str

    def fake_build_histogram_payload(values, *, spec_limits=None, config, metadata):
        calls["values"] = tuple(values)
        calls["spec_limits"] = spec_limits
        calls["metadata"] = metadata
        return FakePayload()

    def fake_render_histogram(payload, *, backend):
        import matplotlib.pyplot as plt

        calls["backend"] = backend
        calls["table_rows"] = payload.table_rows
        fig, ax = plt.subplots()
        ax.hist([1.0, 2.0, 3.0])
        return SimpleNamespace(fig=fig, ax=ax)

    package = ModuleType("hexafe_plotstats")
    package.HistogramConfig = FakeHistogramConfig
    package.build_histogram_payload = fake_build_histogram_payload
    package.render_histogram = fake_render_histogram
    models = ModuleType("hexafe_plotstats.models")
    payloads = ModuleType("hexafe_plotstats.models.payloads")
    common = ModuleType("hexafe_plotstats.models.common")
    payloads.TableRow = FakeTableRow
    common.SpecLimits = FakeSpecLimits
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.models", models)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.models.payloads", payloads)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.models.common", common)

    result = render_histogram_png(
        [1.0, 2.0, 3.0],
        title="Cycle Time distribution",
        metric_label="Cycle Time",
        bin_count=4,
    )

    assert result is not None
    assert result.backend == "hexafe-plotstats"
    assert result.png_bytes.startswith(b"\x89PNG")
    assert calls["backend"] == "matplotlib"
    assert calls["config"] == {"bins": 4, "density": False, "include_fit": True}
    assert calls["spec_limits"] == FakeSpecLimits()
    assert calls["metadata"]["axis_labels"] == {"x": "Cycle Time", "y": "Count"}
    assert any(row.label == "Mean" and row.value == "2.000" for row in calls["table_rows"])


def test_build_dashboard_plotly_spec_uses_plotstats_metroliza_adapter(monkeypatch) -> None:
    calls: dict[str, object] = {}

    def fake_plotly_spec(payload, *, title, theme, static):
        calls["payload"] = payload
        calls["title"] = title
        calls["theme"] = theme
        calls["static"] = static
        return {
            "data": [{"type": "bar", "x": [1], "y": [2]}],
            "layout": {"title": {"text": title}},
            "config": {"staticPlot": True},
            "metadata": {"backend": "plotstats"},
            "resolved": {"large": "not included in Metroliza manifest"},
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.plotly_spec_from_metroliza_dashboard_payload = fake_plotly_spec
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_dashboard_plotly_spec(
        {"type": "histogram", "values": [1.0, 2.0]},
        title="Cycle Time",
        theme="compact_report",
        static=True,
    )

    assert spec["data"][0]["type"] == "bar"
    assert spec["data"][0]["y"] == [1.0]
    assert spec["layout"]["title"]["text"] == "Cycle Time"
    assert spec["layout"]["yaxis"]["title"]["text"] == "Frequency (%)"
    assert spec["layout"]["yaxis"]["tickformat"] == ".0%"
    assert spec["config"] == {"staticPlot": True}
    assert spec["metadata"] == {
        "backend": "plotstats",
        "kind": "histogram",
        "histogram_y_mode": "percent",
        "mean_precision": 1,
    }
    assert "resolved" not in spec
    assert calls["payload"] == {"type": "histogram", "values": [1.0, 2.0], "bin_count": 3}
    assert calls["title"] == "Cycle Time"
    assert calls["theme"] == "compact_report"
    assert calls["static"] is True


def test_plotstats_export_charts_enabled_defaults_on_with_opt_out(monkeypatch) -> None:
    monkeypatch.delenv(PLOTSTATS_EXPORT_CHARTS_ENV_VAR, raising=False)
    assert plotstats_export_charts_enabled() is True

    for enabled_value in ("1", "true", "yes", "on", "all", "*"):
        monkeypatch.setenv(PLOTSTATS_EXPORT_CHARTS_ENV_VAR, enabled_value)
        assert plotstats_export_charts_enabled() is True

    for disabled_value in ("0", "false", "no", "off", "disabled", "metroliza", "legacy"):
        monkeypatch.setenv(PLOTSTATS_EXPORT_CHARTS_ENV_VAR, disabled_value)
        assert plotstats_export_charts_enabled() is False


def test_build_chart_artifact_uses_plotstats_metroliza_artifact_adapter(monkeypatch) -> None:
    calls: dict[str, object] = {}

    def fake_artifact(payload, *, target, theme, backend, include_plotly, include_png, static):
        calls["payload"] = payload
        calls["target"] = target
        calls["theme"] = theme
        calls["backend"] = backend
        calls["include_plotly"] = include_plotly
        calls["include_png"] = include_png
        calls["static"] = static
        return {
            "plotly_spec": {
                "data": [{"type": "bar", "x": [1], "y": [2]}],
                "layout": {},
                "config": {},
                "metadata": {"backend": "plotstats"},
            },
            "png_bytes": b"png",
            "backend": "hexafe-plotstats:matplotlib",
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    artifact = build_chart_artifact(
        {"type": "trend", "x": [1], "y": [2]},
        target="html_dashboard",
        title="Trend",
        theme="dark",
        include_plotly=True,
        include_png=True,
        static=False,
    )

    assert artifact is not None
    assert artifact["backend"] == "hexafe-plotstats:matplotlib"
    assert calls["payload"] == {"type": "trend", "x": [1], "y": [2], "title": "Trend"}
    assert calls["target"] == "html_dashboard"
    assert calls["theme"] == "dark"
    assert calls["include_png"] is True
    assert calls["static"] is False


def test_build_chart_artifact_sends_one_sided_gdt_limits_as_active_upper_only(monkeypatch) -> None:
    calls: dict[str, object] = {}

    def fake_artifact(payload, *, target, theme, backend, include_plotly, include_png, static):
        calls["payload"] = payload
        return {
            "plotly_spec": {"data": [], "layout": {}, "config": {}, "metadata": {}},
            "backend": "hexafe-plotstats:matplotlib",
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    artifact = build_chart_artifact(
        {
            "type": "histogram",
            "values": [0.01, 0.02, 0.04],
            "limits": {"lsl": 0.0, "nominal": 0.0, "usl": 0.1},
        },
        target="html_dashboard",
    )

    assert artifact is not None
    assert calls["payload"]["limits"] == {
        "lsl": None,
        "nominal": 0.0,
        "usl": 0.1,
        "physical_lower_bound": 0.0,
        "spec_type": "one_sided_upper",
    }


def test_plotstats_dashboard_spec_normalizes_histogram_plotly_semantics(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {
                        "type": "bar",
                        "name": "A",
                        "x": ["123 - 5.97e+03", "5.97e+03 - 1.18e+04"],
                        "y": [0.4, 0.6],
                        "customdata": [[4], [6]],
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "LSL",
                        "x": [123.0, 123.0],
                        "y": [0.0, 60.0],
                        "line": {"color": "#dc2626"},
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Mean",
                        "x": [124.0, 124.0],
                        "y": [0.0, 60.0],
                        "line": {"color": "#111827"},
                    },
                ],
                "layout": {
                    "yaxis": {
                        "title": {"text": "Density"},
                        "tickvals": [0.0, 0.5, 1.0],
                        "ticktext": ["0", "0.5", "1"],
                        "nticks": 3,
                    },
                    "xaxis": {"title": {"text": "Bins"}},
                    "annotations": [{"text": "legacy", "bgcolor": "rgba(255,255,255,0.4)"}],
                },
                "config": {"responsive": True},
                "metadata": {"kind": "histogram", "histogram_y_mode": "relative_percent"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "histogram", "values": [1.0, 2.0]},
        title="Histogram",
        static=False,
    )

    assert spec is not None
    yaxis = spec["layout"]["yaxis"]
    assert yaxis["title"]["text"] == "Frequency (%)"
    assert yaxis["tickformat"] == ".0%"
    assert yaxis["range"] == [0.0, 0.648]
    assert "tickvals" not in yaxis
    assert spec["layout"]["xaxis"]["tickformat"] == ".4~g"
    bar_trace = spec["data"][0]
    assert bar_trace["x"] == [3046.5, 8885.0]
    assert bar_trace["width"] == [5847.0, 5830.0]
    assert bar_trace["customdata"][0] == [123.0, 5970.0, 4, "123 - 5.97e+03"]
    assert spec["data"][1]["name"] == "LSL=123"
    assert spec["data"][1].get("visible") != "legendonly"
    assert spec["data"][1]["y"] == [0.0, 0.6]
    assert spec["data"][2]["name"] == "Mean=124.0"
    assert spec["data"][2].get("visible") != "legendonly"
    assert spec["data"][2]["y"] == [0.0, 0.6]
    assert "shapes" not in spec["layout"]
    annotations_by_text = {annotation["text"]: annotation for annotation in spec["layout"]["annotations"]}
    assert set(annotations_by_text) == {"legacy"}
    assert all(annotation["bgcolor"] == "#ffffff" for annotation in spec["layout"]["annotations"])
    assert all(annotation["bordercolor"] == "#cbd5e1" for annotation in spec["layout"]["annotations"])
    assert all(annotation["borderwidth"] >= 1 for annotation in spec["layout"]["annotations"])
    assert all(annotation["opacity"] == 1.0 for annotation in spec["layout"]["annotations"])


def test_plotstats_dashboard_spec_marks_multi_group_histograms(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [{"type": "bar", "name": "A", "x": [1.0], "y": [1.0]}],
                "layout": {"yaxis": {"range": [0.0, 1.0]}},
                "config": {"responsive": True},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "histogram",
            "groups": [
                {"group": "A", "values": [1.0, 2.0]},
                {"group": "B", "values": [2.0, 3.0]},
            ],
        },
        title="Grouped histogram",
        static=False,
    )

    assert spec is not None
    assert spec["metadata"]["kind"] == "grouped_histogram"


def test_histogram_spec_detection_accepts_grouped_histogram_metadata() -> None:
    assert _is_histogram_plotly_spec({"data": [], "metadata": {"kind": "grouped_histogram"}})


def test_plotstats_dashboard_spec_promotes_valued_histogram_reference_traces(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "bar", "x": [1.0, 2.0], "y": [0.25, 0.75], "width": [0.5, 0.5]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "LSL=1.5",
                        "x": [1.5, 1.5],
                        "y": [0.0, 8.0],
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "USL = 3.500",
                        "x": [3.5, 3.5],
                        "y": [0.0, 8.0],
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Mean=2",
                        "x": [2.0, 2.0],
                        "y": [0.0, 8.0],
                    },
                ],
                "layout": {"yaxis": {"range": [0.0, 8.0]}},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "histogram", "values": [1.0, 2.0], "limits": {"lsl": 1.5, "usl": 3.5}},
        title="Histogram",
        static=False,
    )

    names = [trace.get("name") for trace in spec["data"]]
    assert names.count("LSL=1.5") == 1
    assert names.count("USL=3.5") == 1
    assert names.count("Mean=2.0") == 1
    assert all(trace.get("visible") != "legendonly" for trace in spec["data"][1:])
    assert all(trace["y"] == [0.0, 0.75] for trace in spec["data"][1:])
    assert spec["layout"]["yaxis"]["range"] == [0.0, 0.81]
    assert "shapes" not in spec["layout"]


def test_dashboard_plotly_fallback_builds_percent_histogram_with_reference_values() -> None:
    spec = _fallback_dashboard_plotly_spec(
        {
            "type": "histogram",
            "values": [1.0, 2.0, 3.0, 4.0],
            "limits": {"lsl": 1.5, "usl": 3.5},
            "style": {"axis_label_x": "Length"},
        },
        title="Length distribution",
        static=False,
    )

    assert spec is not None
    assert spec["layout"]["yaxis"]["title"]["text"] == "Frequency (%)"
    assert spec["layout"]["yaxis"]["range"] == [0.0, 0.54]
    assert spec["layout"]["xaxis"]["title"]["text"] == "Length"
    assert spec["config"]["staticPlot"] is False
    histogram_trace = spec["data"][0]
    assert histogram_trace["type"] == "bar"
    assert all(isinstance(value, float) for value in histogram_trace["x"])
    assert histogram_trace["hovertemplate"].startswith("bin=%{customdata[0]:.4g}")
    trace_names = {trace["name"] for trace in spec["data"][1:]}
    assert {
        "Min=1.000",
        "Q1=1.750",
        "Median=2.500",
        "Mean=2.5",
        "Q3=3.250",
        "Max=4.000",
        "LSL=1.5",
        "USL=3.5",
    }.issubset(trace_names)
    visible_default_prefixes = ("Mean=", "LSL=", "Nominal=", "USL=")
    assert all(
        trace.get("visible") != "legendonly"
        for trace in spec["data"][1:]
        if str(trace["name"]).startswith(visible_default_prefixes)
    )
    assert all(
        trace.get("visible") == "legendonly"
        for trace in spec["data"][1:]
        if not str(trace["name"]).startswith(visible_default_prefixes)
    )
    assert all(trace["y"] == [0.0, 0.5] for trace in spec["data"][1:])
    assert "annotations" not in spec["layout"]
    assert "shapes" not in spec["layout"]


def test_dashboard_plotly_fallback_accepts_scalar_histogram_values() -> None:
    for payload in (
        {"type": "histogram", "values": 1.0},
        {"type": "histogram", "values": 0.0},
        {"type": "histogram", "groups": [{"group": "A", "values": 1.0}]},
    ):
        spec = _fallback_dashboard_plotly_spec(payload, title="Scalar histogram", static=False)

        assert spec is not None
        assert spec["metadata"]["histogram_y_mode"] == "percent"
        assert spec["data"][0]["type"] == "bar"
        assert sum(spec["data"][0]["y"]) == 1.0
        assert spec["data"][0]["y"].count(1.0) == 1


def test_dashboard_plotly_fallback_marks_multi_group_histograms() -> None:
    spec = _fallback_dashboard_plotly_spec(
        {
            "type": "histogram",
            "groups": [
                {"group": "A", "values": [1.0, 2.0, 3.0]},
                {"group": "B", "values": [2.0, 3.0, 4.0]},
            ],
        },
        title="Grouped histogram",
        static=False,
    )

    assert spec is not None
    assert spec["metadata"]["kind"] == "grouped_histogram"


def test_dashboard_plotly_fallback_builds_distribution_and_iqr_with_full_width_legend_lines() -> None:
    payload = {
        "labels": ["A", "B"],
        "series": [[6.469, 6.495, 6.501, 6.687], [7.0, 7.2, 7.4, 7.8]],
        "limits": {"lsl": 6.2, "nominal": 6.5, "usl": 6.8},
        "x_label": "Groups",
        "y_label": "Length",
    }

    for payload_type, trace_type in (("distribution", "violin"), ("iqr", "box")):
        spec = _fallback_dashboard_plotly_spec(
            {"type": payload_type, **payload},
            title="Length grouped",
            static=False,
        )

        assert spec is not None
        assert spec["config"]["staticPlot"] is False
        assert spec["layout"]["xaxis"]["range"] == [0.5, 2.5]
        assert spec["layout"]["xaxis"]["ticktext"] == ["A", "B"]
        assert "shapes" not in spec["layout"]
        assert spec["data"][0]["type"] == trace_type
        assert spec["data"][0]["x"] == [1, 1, 1, 1]
        assert "(A) Mean=6.5380" in {trace["name"] for trace in spec["data"]}
        stat_trace = next(trace for trace in spec["data"] if trace["name"] == "(A) Mean=6.5380")
        assert stat_trace["visible"] == "legendonly"
        assert stat_trace["x"] == [0.5, 2.5]
        lsl_trace = next(trace for trace in spec["data"] if trace["name"] == "LSL=6.2")
        assert lsl_trace.get("visible") != "legendonly"
        assert lsl_trace["x"] == [0.5, 2.5]


def test_plotstats_dashboard_spec_normalizes_generic_histogram_overlays(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "bar", "x": [1.0, 2.0], "y": [4, 6], "width": [0.5, 0.5]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "overlay 1",
                        "x": [1.0, 1.5, 2.0],
                        "y": [0.2, 3.0, 0.2],
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "overlay 2",
                        "x": [1.0, 1.5, 2.0],
                        "y": [0.1, 2.0, 0.1],
                        "line": {"dash": "dash"},
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Limit 1",
                        "x": [1.25, 1.25],
                        "y": [0.0, 1.0],
                    },
                ],
                "layout": {"yaxis": {"range": [0.0, 1.0]}},
                "config": {"responsive": True},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "histogram", "values": [1.0, 2.0], "limits": {"lsl": 1.25}},
        title="Histogram",
        static=False,
    )

    assert spec is not None
    trace_names = [trace.get("name") for trace in spec["data"]]
    assert "overlay 1" not in trace_names
    assert "overlay 2" not in trace_names
    assert "Selected model curve" in trace_names
    assert "KDE reference" in trace_names
    assert "LSL=1.25" in trace_names
    assert spec["layout"]["yaxis"]["range"] == [0.0, 0.648]
    assert spec["data"][0]["y"] == [0.4, 0.6]
    selected = next(trace for trace in spec["data"] if trace.get("name") == "Selected model curve")
    kde = next(trace for trace in spec["data"] if trace.get("name") == "KDE reference")
    assert selected["y"] == [0.1, 1.5, 0.1]
    assert kde["y"] == [0.05, 1.0, 0.05]


def test_plotstats_dashboard_spec_scales_low_raw_density_overlays_by_bin_width(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "bar", "x": [1.0, 2.0], "y": [0.5, 0.5], "width": [0.25, 0.25]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "overlay 1",
                        "x": [1.0, 1.5, 2.0],
                        "y": [0.2, 0.8, 0.2],
                    },
                ],
                "layout": {"yaxis": {"range": [0.0, 1.0]}},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "histogram", "values": [1.0, 2.0]},
        title="Histogram",
        static=False,
    )

    curve = next(trace for trace in spec["data"] if trace.get("name") == "Selected model curve")
    assert curve["y"] == [0.05, 0.2, 0.05]
    assert spec["layout"]["yaxis"]["range"] == [0.0, 0.54]


def test_plotstats_dashboard_spec_keeps_probability_scaled_resolved_overlays(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "bar", "x": [1.0, 2.0], "y": [0.5, 0.5], "width": [0.25, 0.25]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Selected model curve",
                        "x": [1.0, 1.5, 2.0],
                        "y": [0.2, 0.8, 0.2],
                        "meta": {"data_policy": "resolved_curve"},
                    },
                ],
                "layout": {"yaxis": {"range": [0.0, 1.0]}},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "histogram", "values": [1.0, 2.0]},
        title="Histogram",
        static=False,
    )

    curve = next(trace for trace in spec["data"] if trace.get("name") == "Selected model curve")
    assert curve["y"] == [0.2, 0.8, 0.2]
    assert spec["layout"]["yaxis"]["range"] == [0.0, 0.54]


def test_plotstats_dashboard_spec_prefers_payload_plotly_overlay_coordinates(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "bar", "x": [1.0, 2.0], "y": [0.5, 0.5], "width": [0.25, 0.25]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Selected model curve",
                        "x": [10.0, 15.0, 20.0],
                        "y": [4.0, 8.0, 4.0],
                        "meta": {"data_policy": "resolved_curve"},
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "KDE reference",
                        "x": [10.0, 15.0, 20.0],
                        "y": [2.0, 6.0, 2.0],
                        "line": {"dash": "dash"},
                        "meta": {"data_policy": "resolved_curve"},
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Tail shading",
                        "x": [10.0, 20.0],
                        "y": [3.0, 3.0],
                        "fill": "tozeroy",
                        "meta": {"data_policy": "resolved_curve"},
                    },
                ],
                "layout": {"yaxis": {"range": [0.0, 1.0]}},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "histogram",
            "values": [1.0, 2.0],
            "visual_metadata": {
                "modeled_overlays": {
                    "rows": [
                        {
                            "kind": "curve",
                            "label": "Selected model curve",
                            "x": [1.0, 1.25, 1.5],
                            "y": [4.0, 8.0, 4.0],
                            "plotly_y": [0.1, 0.2, 0.1],
                        },
                        {
                            "kind": "curve",
                            "label": "KDE reference",
                            "x": [1.0, 1.25, 1.5],
                            "y": [2.0, 6.0, 2.0],
                            "plotly_y": [0.05, 0.15, 0.05],
                            "dash": [5, 4],
                        },
                        {
                            "kind": "curve",
                            "label": "Tail shading",
                            "x": [1.25, 1.5],
                            "y": [8.0, 4.0],
                            "plotly_y": [0.2, 0.1],
                            "fill_to_baseline": True,
                        },
                    ]
                }
            },
        },
        title="Histogram",
        static=False,
    )

    selected = next(trace for trace in spec["data"] if trace.get("name") == "Selected model curve")
    kde = next(trace for trace in spec["data"] if trace.get("name") == "KDE reference")
    tail = next(trace for trace in spec["data"] if trace.get("name") == "Tail shading")
    assert selected["x"] == [1.0, 1.25, 1.5]
    assert selected["y"] == [0.1, 0.2, 0.1]
    assert kde["x"] == [1.0, 1.25, 1.5]
    assert kde["y"] == [0.05, 0.15, 0.05]
    assert tail["x"] == [1.25, 1.5]
    assert tail["y"] == [0.2, 0.1]
    assert spec["layout"]["yaxis"]["range"] == [0.0, 0.54]


def test_histogram_mean_precision_is_capped_at_four_decimal_places(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "bar", "x": [1.2345], "y": [1.0], "width": [0.1]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Mean=1.23450",
                        "x": [1.2345, 1.2345],
                        "y": [0.0, 1.0],
                    },
                ],
                "layout": {"yaxis": {"range": [0.0, 1.0]}},
                "metadata": {"kind": "histogram", "mean_precision": 8},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "histogram", "values": [1.2345, 1.2345, 1.2345]},
        title="Histogram",
        static=False,
    )

    trace_names = {trace.get("name") for trace in spec["data"]}
    assert "Mean=1.2345" in trace_names
    assert "Mean=1.23450" not in trace_names


def test_plotstats_dashboard_spec_adds_group_mean_lines_with_matching_colors(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {
                        "type": "bar",
                        "name": "A",
                        "x": [1.0, 2.0],
                        "y": [2, 2],
                        "width": [0.5, 0.5],
                        "marker": {"color": "#0072B2"},
                    },
                    {
                        "type": "bar",
                        "name": "B",
                        "x": [1.0, 2.0],
                        "y": [1, 3],
                        "width": [0.5, 0.5],
                        "marker": {"color": "#D55E00"},
                    },
                ],
                "layout": {"annotations": []},
                "metadata": {"kind": "histogram"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "histogram",
            "groups": [
                {"group": "A", "values": [1.0, 2.0]},
                {"group": "B", "values": [1.0, 2.0]},
            ],
        },
        title="Grouped histogram",
        static=False,
    )

    mean_traces = [
        trace for trace in spec["data"]
        if str(trace.get("name") or "").startswith(("(A) Mean=", "(B) Mean="))
    ]
    by_name = {trace["name"]: trace for trace in mean_traces}
    assert by_name["(A) Mean=1.5"]["line"]["color"] == "#0072B2"
    assert by_name["(B) Mean=1.5"]["line"]["color"] == "#D55E00"
    assert by_name["(A) Mean=1.5"]["y"] == [0.0, 0.75]
    assert by_name["(B) Mean=1.5"]["y"] == [0.0, 0.75]
    assert "annotations" not in spec["layout"]
    assert "shapes" not in spec["layout"]
    assert [trace["name"] for trace in spec["data"] if trace["type"] == "bar"] == ["A", "B"]


def test_plotstats_dashboard_spec_adds_distribution_group_stats_to_legend(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "violin", "name": "A", "y": [1.0, 2.0, 3.0]},
                    {"type": "violin", "name": "B", "y": [10.0, 12.0, 16.0]},
                    {"type": "scatter", "mode": "markers", "name": "Mean", "y": [2.0, 12.6667]},
                ],
                "layout": {},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "distribution",
            "labels": ["A", "B"],
            "values": [[1.0, 2.0, 3.0], [10.0, 12.0, 16.0]],
        },
        title="Violin",
        static=False,
    )

    assert spec["data"][0]["name"] == "A (n=3)"
    assert spec["data"][1]["name"] == "B (n=3)"
    trace_names = {trace["name"] for trace in spec["data"]}
    assert {"(A) Mean=2.0", "(A) Q1=1.500", "(B) Mean=12.7", "(B) Max=16.000"}.issubset(
        trace_names
    )
    assert spec["data"][2]["name"] == "Mean"
    assert spec["data"][2]["showlegend"] is False
    assert all(
        trace["visible"] == "legendonly"
        for trace in spec["data"][3:]
        if trace["name"].startswith(("(A) ", "(B) "))
    )
    stat_trace = next(trace for trace in spec["data"] if trace["name"] == "(A) Mean=2.0")
    assert stat_trace["x"] == [0.5, 2.5]
    assert stat_trace["line"]["color"] == "#0072B2"


def test_plotstats_dashboard_spec_values_existing_distribution_semantic_legend_items(
    monkeypatch,
) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "violin", "name": "A", "y": [6.469, 6.495, 6.501, 6.687]},
                    {"type": "scatter", "mode": "markers", "name": "Q1", "y": [6.495]},
                    {"type": "scatter", "mode": "markers", "name": "Median", "y": [6.501]},
                    {"type": "scatter", "mode": "markers", "name": "Mean", "y": [6.538]},
                    {"type": "scatter", "mode": "markers", "name": "Q3", "y": [6.594]},
                ],
                "layout": {},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "distribution",
            "labels": ["A"],
            "values": [[6.469, 6.495, 6.501, 6.687]],
        },
        title="Violin",
        static=False,
    )

    trace_names = {trace["name"] for trace in spec["data"]}
    assert "A (n=4)" in trace_names
    assert "Q1=6.489" in trace_names
    assert "Median=6.498" in trace_names
    assert "Mean=6.5380" in trace_names
    assert "Q3=6.548" in trace_names
    assert {"Q1", "Median", "Mean", "Q3"}.isdisjoint(trace_names)


def test_plotstats_dashboard_spec_adds_iqr_group_stats_to_legend(monkeypatch) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "box", "name": "A", "y": [1.0, 2.0, 3.0]},
                    {"type": "box", "name": "B", "y": [10.0, 12.0, 16.0]},
                    {"type": "scatter", "mode": "markers", "name": "Minimum", "y": [1.0, 10.0]},
                    {"type": "scatter", "mode": "markers", "name": "Mean", "y": [2.0, 12.6667]},
                    {"type": "scatter", "mode": "markers", "name": "Maximum", "y": [3.0, 16.0]},
                ],
                "layout": {},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "iqr",
            "labels": ["A", "B"],
            "series": [[1.0, 2.0, 3.0], [10.0, 12.0, 16.0]],
        },
        title="IQR",
        static=False,
    )

    assert spec["data"][0]["name"] == "A (n=3)"
    assert spec["data"][1]["name"] == "B (n=3)"
    trace_names = {trace["name"] for trace in spec["data"]}
    assert {"(A) Median=2.000", "(A) Mean=2.0", "(B) Q3=14.000", "(B) Max=16.000"}.issubset(
        trace_names
    )
    visible_legend_names = {
        trace["name"]
        for trace in spec["data"]
        if trace.get("showlegend", True) is not False
    }
    assert {"Minimum", "Mean", "Maximum"}.isdisjoint(visible_legend_names)


def test_plotstats_dashboard_spec_values_existing_single_group_semantic_legend_items(
    monkeypatch,
) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "box", "name": "A", "y": [6.469, 6.495, 6.501, 6.687]},
                    {"type": "scatter", "mode": "markers", "name": "Minimum", "y": [6.469]},
                    {"type": "scatter", "mode": "markers", "name": "Maximum", "y": [6.687]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Nominal",
                        "x": [0.0, 1.0],
                        "y": [6.5, 6.5],
                    },
                ],
                "layout": {},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "iqr",
            "labels": ["A"],
            "series": [[6.469, 6.495, 6.501, 6.687]],
            "limits": {"nominal": 6.5},
        },
        title="IQR",
        static=False,
    )

    trace_names = {trace["name"] for trace in spec["data"]}
    visible_trace_names = [
        trace["name"]
        for trace in spec["data"]
        if trace.get("showlegend", True) is not False
    ]
    assert "A (n=4)" in trace_names
    assert "Min=6.469" in trace_names
    assert "Mean=6.5380" in trace_names
    assert "Max=6.687" in trace_names
    assert "Nominal=6.5" in trace_names
    assert visible_trace_names.count("Nominal=6.5") == 1
    assert "Minimum" not in trace_names
    assert "Maximum" not in trace_names


def test_plotstats_dashboard_spec_normalizes_valued_stat_labels_and_hides_duplicates(
    monkeypatch,
) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "violin", "name": "A", "y": [1.2345, 1.2345, 1.2345]},
                    {"type": "scatter", "mode": "markers", "name": "Mean=1.2345", "y": [1.2345]},
                    {"type": "scatter", "mode": "markers", "name": "Mean=1.2345", "y": [1.2345]},
                    {"type": "scatter", "mode": "markers", "name": "Minimum=1.234", "y": [1.2345]},
                ],
                "layout": {},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "distribution",
            "labels": ["A"],
            "values": [[1.2345, 1.2345, 1.2345]],
        },
        title="Violin",
        static=False,
    )

    visible_trace_names = [
        trace["name"]
        for trace in spec["data"]
        if trace.get("showlegend", True) is not False
    ]
    assert visible_trace_names.count("Mean=1.23450") == 1
    assert visible_trace_names.count("Min=1.235") == 1
    assert "Minimum=1.234" not in visible_trace_names


def test_normalize_distribution_stat_legend_dedupes_limit_values_with_mixed_rounding() -> None:
    spec = {
        "data": [
            {"type": "violin", "name": "A", "y": [0.1, 0.2, 0.3]},
            {
                "type": "scatter",
                "mode": "lines",
                "name": "USL=0.2",
                "y": [0.2, 0.2],
                "showlegend": True,
            },
            {
                "type": "scatter",
                "mode": "lines",
                "name": "USL=0.200",
                "y": [0.2, 0.2],
                "showlegend": True,
            },
        ],
        "layout": {},
    }

    normalized = normalize_distribution_stat_legend(
        spec,
        {"type": "distribution", "values": [[0.1, 0.2, 0.3]], "limits": {"usl": 0.2}},
    )

    visible_trace_names = [
        trace["name"]
        for trace in normalized["data"]
        if trace.get("showlegend", True) is not False
    ]
    assert visible_trace_names.count("USL=0.2") == 1
    assert "USL=0.200" not in visible_trace_names
    assert "annotations" not in normalized["layout"]


def test_dashboard_plotly_spec_renames_generic_limit_traces(monkeypatch) -> None:
    def fake_spec(_payload, *, title, theme, static):
        return {
            "data": [
                {"type": "bar", "x": [1.0], "y": [1.0]},
                {
                    "type": "scatter",
                    "mode": "lines",
                    "name": "Limit 1",
                    "x": [1.5, 1.5],
                    "y": [0.0, 1.0],
                },
                {
                    "type": "scatter",
                    "mode": "lines",
                    "name": "Limit 2",
                    "x": [3.5, 3.5],
                    "y": [0.0, 1.0],
                },
            ],
            "layout": {},
            "config": {"staticPlot": static},
            "metadata": {"kind": "histogram"},
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.plotly_spec_from_metroliza_dashboard_payload = fake_spec
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_dashboard_plotly_spec(
        {"type": "histogram", "values": [1.0, 2.0], "limits": {"lsl": 1.5, "usl": 3.5}},
        title="Histogram",
        static=False,
    )

    assert spec is not None
    assert {trace["name"] for trace in spec["data"][1:]} == {"LSL=1.5", "USL=3.5"}
    assert all(trace.get("visible") != "legendonly" for trace in spec["data"][1:])
    assert all(trace["y"] == [0.0, 1.0] for trace in spec["data"][1:])
    assert "annotations" not in spec["layout"]
    assert "shapes" not in spec["layout"]


def test_plotstats_dashboard_spec_preserves_trend_axis_limits_and_legend_references(
    monkeypatch,
) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {
                        "type": "scattergl",
                        "mode": "markers",
                        "name": "Measurements",
                        "x": [0.0, 1.0, 2.0, 3.0],
                        "y": [10.0, 10.2, 10.4, 10.3],
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "LSL=9.5",
                        "x": [0.0, 3.0],
                        "y": [9.5, 9.5],
                        "showlegend": False,
                        "meta": {"kind": "reference_lsl"},
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Nominal",
                        "x": [0.0, 3.0],
                        "y": [10.0, 10.0],
                        "meta": {"kind": "reference_nominal"},
                    },
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Trend",
                        "x": [0.0, 3.0],
                        "y": [9.9, 10.4],
                        "meta": {"kind": "trend"},
                    },
                ],
                "layout": {
                    "xaxis": {"range": [-0.18, 3.18]},
                    "yaxis": {"range": [9.0, 11.0]},
                    "annotations": [
                        {"xref": "paper", "yref": "y", "x": 1.0, "y": 9.5, "text": "LSL=9.5"},
                        {
                            "xref": "paper",
                            "yref": "y",
                            "x": 1.0,
                            "y": 10.0,
                            "text": "Nominal=10.0",
                        },
                        {"xref": "paper", "yref": "paper", "x": 0.5, "y": 1.1, "text": "keep"},
                    ],
                    "shapes": [
                        {
                            "type": "line",
                            "xref": "paper",
                            "x0": 0,
                            "x1": 1,
                            "yref": "y",
                            "y0": 9.5,
                            "y1": 9.5,
                        },
                        {
                            "type": "line",
                            "xref": "x",
                            "x0": 1.0,
                            "x1": 1.0,
                            "yref": "paper",
                            "y0": 0,
                            "y1": 1,
                        },
                    ],
                },
                "metadata": {"kind": "scatter"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "trend",
            "x_values": [0.0, 1.0, 2.0, 3.0],
            "y_values": [10.0, 10.2, 10.4, 10.3],
            "limits": {"lsl": 9.5, "nominal": 10.0, "usl": 10.5},
            "x_limits": {"min": -0.25, "max": 3.25},
            "y_limits": {"min": 9.0, "max": 11.0},
        },
        title="Trend",
        static=False,
    )

    assert spec is not None
    assert spec["layout"]["xaxis"]["range"] == [-0.25, 3.25]
    assert spec["layout"]["yaxis"]["range"] == [9.0, 11.0]
    lsl_trace = next(trace for trace in spec["data"] if trace.get("name") == "LSL=9.5")
    nominal_trace = next(trace for trace in spec["data"] if trace.get("name") == "Nominal=10")
    assert lsl_trace["x"] == [-0.25, 3.25]
    assert nominal_trace["x"] == [-0.25, 3.25]
    assert lsl_trace["showlegend"] is True
    assert nominal_trace["showlegend"] is True
    assert [annotation["text"] for annotation in spec["layout"]["annotations"]] == ["keep"]
    assert spec["layout"]["shapes"] == [
        {
            "type": "line",
            "xref": "x",
            "x0": 1.0,
            "x1": 1.0,
            "yref": "paper",
            "y0": 0,
            "y1": 1,
        }
    ]


def test_plotstats_dashboard_spec_uses_scatter_layout_range_for_horizontal_limits(
    monkeypatch,
) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "scattergl", "mode": "markers", "x": [0.0, 1.0, 2.0], "y": [1, 2, 3]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "Limit 1",
                        "x": [0.0, 2.0],
                        "y": [2.5, 2.5],
                        "showlegend": False,
                        "meta": {"kind": "reference_limit_1"},
                    },
                ],
                "layout": {
                    "xaxis": {"range": [-1.0, 4.0]},
                    "annotations": [{"xref": "paper", "yref": "y", "y": 2.5, "text": "Limit 1"}],
                    "shapes": [
                        {
                            "type": "line",
                            "xref": "paper",
                            "x0": 0,
                            "x1": 1,
                            "yref": "y",
                            "y0": 2.5,
                            "y1": 2.5,
                        }
                    ],
                },
                "metadata": {"kind": "scatter"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {"type": "scatter", "x": [0.0, 1.0, 2.0], "y": [1, 2, 3], "horizontal_limits": [2.5]},
        title="Scatter",
        static=False,
    )

    assert spec is not None
    limit_trace = next(trace for trace in spec["data"] if trace.get("name") == "Limit 1")
    assert limit_trace["x"] == [-1.0, 4.0]
    assert limit_trace["y"] == [2.5, 2.5]
    assert limit_trace["showlegend"] is True
    assert "annotations" not in spec["layout"]
    assert "shapes" not in spec["layout"]


def test_plotstats_dashboard_spec_normalizes_distribution_scatter_references(
    monkeypatch,
) -> None:
    def fake_artifact(_payload, **_kwargs):
        return {
            "plotly_spec": {
                "data": [
                    {"type": "scattergl", "mode": "markers", "x": [1.0, 2.0, 3.0], "y": [10, 11, 12]},
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "LSL=9.5",
                        "x": [1.0, 3.0],
                        "y": [9.5, 9.5],
                        "meta": {"kind": "reference_lsl"},
                    },
                ],
                "layout": {
                    "annotations": [{"xref": "paper", "yref": "y", "y": 9.5, "text": "LSL=9.5"}],
                    "shapes": [
                        {
                            "type": "line",
                            "xref": "paper",
                            "x0": 0,
                            "x1": 1,
                            "yref": "y",
                            "y0": 9.5,
                            "y1": 9.5,
                        }
                    ],
                },
                "metadata": {"kind": "scatter"},
            }
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    spec = build_plotstats_dashboard_spec(
        {
            "type": "distribution",
            "render_mode": "scatter",
            "x_values": [1.0, 2.0, 3.0],
            "y_values": [10, 11, 12],
            "limits": {"lsl": 9.5},
            "x_domain": {"min": 0.5, "max": 3.5},
        },
        title="Scatter distribution",
        static=False,
    )

    assert spec is not None
    lsl_trace = next(trace for trace in spec["data"] if trace.get("name") == "LSL=9.5")
    assert spec["layout"]["xaxis"]["range"] == [0.5, 3.5]
    assert lsl_trace["x"] == [0.5, 3.5]
    assert lsl_trace["showlegend"] is True
    assert "annotations" not in spec["layout"]
    assert "shapes" not in spec["layout"]


def test_render_chart_artifact_png_returns_bytes(monkeypatch) -> None:
    def fake_artifact(payload, **_kwargs):
        return {
            "png_bytes": b"\x89PNG\r\n",
            "backend": "hexafe-plotstats:matplotlib",
            "payload_summary": {"type": payload.get("type")},
        }

    package = ModuleType("hexafe_plotstats")
    adapters = ModuleType("hexafe_plotstats.adapters")
    adapters.chart_artifact_from_metroliza_payload = fake_artifact
    monkeypatch.setitem(sys.modules, "hexafe_plotstats", package)
    monkeypatch.setitem(sys.modules, "hexafe_plotstats.adapters", adapters)

    result = render_chart_artifact_png({"type": "histogram", "values": [1.0, 2.0]})

    assert result is not None
    assert result.png_bytes.startswith(b"\x89PNG")
    assert result.backend == "hexafe-plotstats:matplotlib"


def test_render_chart_artifact_png_closes_figures_created_by_real_plotstats() -> None:
    pytest.importorskip("hexafe_plotstats.adapters")
    from io import BytesIO

    import matplotlib.pyplot as plt
    from PIL import Image

    existing_figure_numbers = set(plt.get_fignums())
    try:
        result = render_chart_artifact_png(
            {
                "type": "histogram",
                "values": [9.8, 9.9, 10.0, 10.1, 10.2],
                "title": "Figure ownership regression",
                "limits": {"lsl": 9.5, "nominal": 10.0, "usl": 10.5},
            }
        )

        assert result is not None
        assert result.backend == "hexafe-plotstats:matplotlib"
        with Image.open(BytesIO(result.png_bytes)) as image:
            assert image.format == "PNG"
            assert image.size == (1350, 780)
            image.verify()
        assert set(plt.get_fignums()) == existing_figure_numbers
    finally:
        for figure_number in set(plt.get_fignums()) - existing_figure_numbers:
            plt.close(figure_number)


@pytest.mark.parametrize("values,expected", [
    ([], {"bin_count": 3, "method": "minimum", "sample_size": 0}),
    ([2.0] * 5, {"bin_count": 3, "method": "fallback_sqrt", "sample_size": 5}),
    (list(range(100)), {"bin_count": 5, "method": "freedman_diaconis", "sample_size": 100}),
    ([None, "-0", "2", float("inf")], {"bin_count": 3, "method": "freedman_diaconis", "sample_size": 2}),
])
def test_histogram_bin_resolution_literal_contract(values, expected):
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    assert adapter._resolve_histogram_bin_count(values) == expected


@pytest.mark.parametrize("name,x,y,expected", [
    ("Samples", [1.0, 1.0], [0.0, 1.0], None),
    ("Mean", [1.0, 1.0], [0.0, 1.0], ("Mean", 1.0)),
    ("Mean", [0.0, 1.0], [2.0, 2.0], ("Mean", 2.0)),
    ("Mean", [0.0, 1.0], [2.0, 3.0], ("Mean", None)),
    ("USL=0.200", [], [], ("USL", 0.2)),
    ("(A) Mean", [-0.0, -0.0], [1.0, 2.0], ("(A) Mean", -0.0)),
])
def test_legend_key_literal_geometry_contract(name, x, y, expected):
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    assert adapter._canonical_legend_key({"name": name, "x": x, "y": y}) == expected


def test_nonsemantic_legend_retains_user_conversion_callbacks():
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    events = []

    class Value:
        def __float__(self):
            events.append("float")
            return 1.0

    assert adapter._canonical_legend_key({"name": "Samples", "x": [Value(), Value()], "y": []}) is None
    assert events == ["float", "float"]


def test_histogram_resolution_does_not_cache_mutable_payload():
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    payload = {"type": "histogram", "values": [1.0, 2.0], "bin_count": 29}
    first = adapter._payload_with_resolved_histogram_bin_count(payload)
    assert first["bin_count"] == 3
    assert payload["bin_count"] == 29
    payload["values"][:] = list(range(100))
    second = adapter._payload_with_resolved_histogram_bin_count(payload)
    assert second["bin_count"] == 5
    assert first["bin_count"] == 3


def _preview_histogram_payload():
    from metroliza.charts.dashboard_visual_options import _preview_payload

    return _preview_payload("histogram", labels=["A", "B"])


@pytest.mark.parametrize("api", ["dashboard", "plotstats", "artifact"])
def test_full_analytics_defaults_retain_distribution_fits(monkeypatch, api):
    import hexafe_plotstats.adapters.metroliza as dependency
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    payload = _preview_histogram_payload()
    calls = []
    original = dependency.build_histogram_payload

    def build(*args, **kwargs):
        calls.append(kwargs["config"].include_fit)
        return original(*args, **kwargs)

    monkeypatch.setattr(dependency, "build_histogram_payload", build)
    if api == "dashboard":
        result = adapter.build_dashboard_plotly_spec(payload, title="Analytics", static=False)
    elif api == "plotstats":
        result = adapter.build_plotstats_dashboard_spec(payload, title="Analytics", static=False)
    else:
        result = adapter.build_chart_artifact(payload, target="html_dashboard", title="Analytics")
    assert result
    assert calls == [True] * len(payload["groups"])


def test_actual_preview_discards_fits_and_preserves_full_plotly_result(monkeypatch):
    import hexafe_plotstats.adapters.metroliza as dependency
    from metroliza.charts import dashboard_visual_options as preview
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    original_builder = adapter.build_dashboard_plotly_spec

    def full_artifact(*args, **kwargs):
        kwargs["preview_only"] = False
        return original_builder(*args, **kwargs)

    with monkeypatch.context() as full:
        full.setattr(adapter, "build_dashboard_plotly_spec", full_artifact)
        expected = preview.build_dashboard_visual_preview_spec({}, chart_type="histogram")
    calls = []
    original = dependency.build_histogram_payload

    def build(*args, **kwargs):
        calls.append(kwargs["config"].include_fit)
        return original(*args, **kwargs)

    monkeypatch.setattr(dependency, "build_histogram_payload", build)
    actual = preview.build_dashboard_visual_preview_spec({}, chart_type="histogram")
    assert actual == expected
    assert preview.build_dashboard_visual_preview_html(actual) == preview.build_dashboard_visual_preview_html(expected)
    assert not calls


@pytest.mark.parametrize("failure", ["missing", "noncallable", "error"])
def test_preview_dependency_capability_failure_keeps_general_path(monkeypatch, failure):
    import hexafe_plotstats.adapters.metroliza as dependency
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    payload = _preview_histogram_payload()
    original = dependency._grouped_histogram_plotly_spec
    if failure in {"missing", "noncallable"}:
        if failure == "missing":
            monkeypatch.delattr(dependency, "_grouped_histogram_plotly_spec")
        else:
            monkeypatch.setattr(dependency, "_grouped_histogram_plotly_spec", None)
        expected = adapter.build_dashboard_plotly_spec(payload, title="Preview", static=False)
    else:
        calls = []

        def fail_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("unsupported projection")
            return original(*args, **kwargs)

        monkeypatch.setattr(dependency, "_grouped_histogram_plotly_spec", fail_once)
        expected = adapter.build_dashboard_plotly_spec(payload, title="Preview", static=False)
        calls.clear()
    actual = adapter.build_dashboard_plotly_spec(payload, title="Preview", static=False, preview_only=True)
    assert actual == expected


def test_preview_projection_error_preserves_general_warning_and_call_counts(monkeypatch):
    import warnings
    import hexafe_plotstats.adapters.metroliza as dependency
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    calls = []

    def fail(*args, **kwargs):
        calls.append("projection")
        warnings.warn("projection failed", UserWarning)
        raise RuntimeError("unsupported projection")

    monkeypatch.setattr(dependency, "_grouped_histogram_plotly_spec", fail)
    observations = []
    for preview_only in (False, True):
        calls.clear()
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            spec = adapter.build_dashboard_plotly_spec(
                _preview_histogram_payload(), title="Preview", static=False, preview_only=preview_only,
            )
        observations.append((spec, calls[:], [(type(w.message), str(w.message)) for w in captured]))
    assert observations[0] == observations[1]
    assert calls == ["projection", "projection"]


def test_preview_unsupported_numeric_objects_keep_conversion_callbacks():
    import warnings
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    events = []

    class Value:
        def __float__(self):
            events.append("float")
            warnings.warn("numeric callback", UserWarning)
            return 6.5

    payload = _preview_histogram_payload()
    payload["groups"][0]["values"][0] = Value()
    observations = []
    for preview_only in (False, True):
        events.clear()
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            spec = adapter.build_dashboard_plotly_spec(
                payload, title="Preview", static=False, preview_only=preview_only,
            )
        observations.append((spec, events[:], [(type(w.message), str(w.message)) for w in captured]))
    assert observations[0] == observations[1]
    assert events


@pytest.mark.parametrize("api", ["dashboard", "plotstats"])
@pytest.mark.parametrize("case", [
    "plain", "invalid", "stateful_title", "invalid_title", "title_subclass", "title_none", "title_absent",
    "top_object", "top_subclass", "top_bool", "top_string", "top_none", "top_nan", "top_inf",
    "top_int", "top_float", "nested_wins", "nested_none_top_object",
])
def test_preview_raw_metadata_and_invalid_returns_preserve_observations(monkeypatch, api, case):
    import warnings
    import hexafe_plotstats.adapters.metroliza as dependency
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    events, fits = [], []

    class Title:
        def __str__(self):
            events.append("title")
            warnings.warn("title callback", UserWarning)
            return f"T{len(events)}"

    class TitleSubclass(str):
        __str__ = Title.__str__

    class Value:
        def __float__(self):
            events.append("limit")
            warnings.warn("limit callback", UserWarning)
            return float(len(events) % 3) + 0.5

    class ValueSubclass(float):
        __float__ = Value.__float__

    def payload():
        result = _preview_histogram_payload()
        if case in {"stateful_title", "invalid_title", "title_subclass"}:
            result["title"] = TitleSubclass("Title") if case == "title_subclass" else Title()
        elif case == "title_none":
            result["title"] = None
        elif case == "title_absent":
            result.pop("title", None)
        elif case.startswith("top_"):
            result.pop("limits", None)
            result.pop("spec_limits", None)
            result.update(lsl=0.0, nominal=2.0, usl=4.0)
            result["lsl"] = {
                "top_object": Value(), "top_subclass": ValueSubclass(0.0), "top_bool": True,
                "top_string": "0.5", "top_none": None, "top_nan": float("nan"),
                "top_inf": float("inf"), "top_int": 0, "top_float": 0.5,
            }[case]
        elif case in {"nested_wins", "nested_none_top_object"}:
            result["lsl"] = Value()
            if case == "nested_none_top_object":
                result["limits"] = None
        return result

    original = dependency._grouped_histogram_plotly_spec

    def plotly(*args, **kwargs):
        events.append("plotly")
        if case in {"invalid", "invalid_title"}:
            warnings.warn("invalid grouped return", UserWarning)
            return {"data": [], "layout": {}, "config": {}, "metadata": {}}
        return original(*args, **kwargs)

    def histogram(*args, **kwargs):
        fits.append(kwargs["config"].include_fit)
        return SimpleNamespace(table_rows=())

    monkeypatch.setattr(dependency, "_grouped_histogram_plotly_spec", plotly)
    monkeypatch.setattr(dependency, "build_histogram_payload", histogram)
    monkeypatch.setattr(adapter, "plotstats_export_charts_enabled", lambda: True)
    observations, fit_counts = [], []
    for preview_only in (False, True):
        events.clear()
        fits.clear()
        builder = adapter.build_dashboard_plotly_spec if api == "dashboard" else adapter.build_plotstats_dashboard_spec
        option = "preview_only" if api == "dashboard" else "_preview_only"
        with warnings.catch_warnings(record=True) as captured:
            warnings.simplefilter("always")
            spec = builder(payload(), title="Preview", static=False, **{option: preview_only})
        observations.append((spec, events[:], [(type(item.message), str(item.message)) for item in captured]))
        fit_counts.append(len(fits))
    assert observations[0] == observations[1]
    if case in {"plain", "title_none", "title_absent", "top_none", "top_int", "top_float", "nested_wins"}:
        assert fit_counts[0] > 0
        assert fit_counts[1] == 0
    elif case not in {"invalid"}:
        assert fit_counts[0] == fit_counts[1] > 0


@pytest.mark.parametrize("location", ["payload", "group", "limits", "spec_limits"])
def test_histogram_eligibility_checks_key_types_before_lookups(location):
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    class Key(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            raise AssertionError("eligibility called a custom key")

    payload = {"type": "histogram", "groups": [{"group": "A", "values": [1.0, 2.0]}]}
    if location == "payload":
        payload[Key("type")] = payload.pop("type")
    elif location == "group":
        payload["groups"][0][Key("group")] = payload["groups"][0].pop("group")
    else:
        payload[location] = {Key("unused"): 1.0}
    assert adapter._plain_histogram_payload(payload) is False


@pytest.mark.parametrize("axis", ["x", "y"])
def test_nonsemantic_legend_custom_keys_keep_original_lookup_count(axis):
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    events = []

    class Key(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            events.append(str(other))
            return str.__eq__(self, other)

    trace = {"name": "Samples", "x": [1.0, 2.0], "y": [3.0, 4.0]}
    trace[Key(axis)] = trace.pop(axis)
    events.clear()
    assert adapter._canonical_legend_key(trace) is None
    assert events == [axis]


def test_grouped_histogram_default_path_adds_exact_shared_limits_only_when_active():
    pytest.importorskip("hexafe_plotstats.adapters.metroliza")
    exact = {"LSL": 9.0004, "Nominal": 10.12345, "USL": 11.2504}

    def build(limits):
        payload = _preview_histogram_payload()
        for key in ("spec_limits", "lsl", "nominal", "usl"):
            payload.pop(key, None)
        payload["limits"] = limits
        spec = build_plotstats_dashboard_spec(payload, title="Grouped", static=True)
        named = {label: [t for t in spec["data"] if str(t.get("name") or "").startswith(f"{label}=")] for label in exact}
        return spec, named

    def bars_and_means(spec):
        return [t for t in spec["data"] if t.get("type") == "bar" or "Mean=" in str(t.get("name"))]

    spec, named = build({"lsl": 9.0004, "nominal": 10.12345, "usl": 11.2504})
    for label, value in exact.items():
        (trace,) = named[label]
        assert trace["x"] == [value, value]
        assert trace["y"][0] == 0.0 and trace["y"][1] > 0.0
        assert str(value) not in trace["name"]
        assert trace.get("showlegend") is True and trace.get("visible") != "legendonly"
    baseline, baseline_named = build({"lsl": None, "nominal": None, "usl": None})
    assert not any(baseline_named.values())
    assert bars_and_means(spec) == bars_and_means(baseline)
    assert sum(t.get("type") == "bar" for t in spec["data"]) >= 2


def test_grouped_histogram_package_and_local_fallback_share_values_and_limits(monkeypatch):
    package_adapters = pytest.importorskip("hexafe_plotstats.adapters")
    monkeypatch.setenv(PLOTSTATS_EXPORT_CHARTS_ENV_VAR, "1")
    payload = {
        "type": "histogram",
        "groups": [
            {"group": "A", "values": [9.8, 9.9, 10.0, 10.1, 10.2]},
            {"group": "B", "values": [9.9, 10.1, 10.2, 10.3, 10.4]},
        ],
        "limits": {"lsl": 9.5, "nominal": 10.0, "usl": 10.5},
        "bin_count": 3,
    }

    def build():
        return build_dashboard_plotly_spec(payload, title="Grouped measurements", static=False)

    def unavailable(*args, **kwargs):
        raise RuntimeError("Simulated chart package failure")

    monkeypatch.setattr(package_adapters, "plotly_spec_from_metroliza_dashboard_payload", unavailable)
    primary = build()
    assert primary["metadata"]["backend"] == "plotly"

    monkeypatch.setattr(package_adapters, "chart_artifact_from_metroliza_payload", unavailable)
    fallback = build()
    assert "backend" not in fallback["metadata"]
    assert build() == fallback

    for spec in (primary, fallback):
        bars = [trace for trace in spec["data"] if trace["type"] == "bar"]
        assert [trace["name"] for trace in bars] == ["A", "B"]
        for trace, frequencies in zip(bars, ([0.4, 0.6, 0.0], [0.2, 0.4, 0.4]), strict=True):
            assert trace["x"] == pytest.approx([9.9, 10.1, 10.3])
            assert trace["y"] == pytest.approx(frequencies)
        assert spec["layout"]["yaxis"]["range"] == pytest.approx([0.0, 0.648])
        for name, value in (("LSL", 9.5), ("Nominal", 10.0), ("USL", 10.5)):
            (line,) = [trace for trace in spec["data"] if trace["name"].startswith(f"{name}=")]
            assert line["x"] == [value, value]
            assert line["y"] == pytest.approx([0.0, 0.6])
