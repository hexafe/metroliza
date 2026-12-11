from matplotlib.axes import Axes
from matplotlib.colors import to_hex
import pandas as pd
import pytest

from metroliza.industrial.industrial_analytics_dashboard import build_production_dashboard_manifest
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
)


def _dashboard_charts(*, other_group_without_values, manual_group_colors, visual_settings=None,
                      include_plotly_specs=True):
    groups = ["Painted", "Painted", "Painted"]
    values = [10.0, 12.0, 11.0]
    if other_group_without_values:
        groups.append("Other")
        values.append(float("nan"))
    frame = pd.DataFrame({
        "GROUP": groups,
        "length_mm": values,
        "process_datetime": pd.date_range("2026-03-01", periods=len(groups), freq="h"),
    })
    manifest = build_production_dashboard_manifest(
        frame=frame,
        metric_selection=(ProductionMetricSelection("length_mm"),),
        aggregation_state=ProductionAggregationState(group_fields=("GROUP",)),
        chart_selection=ProductionChartSelection(violin=True, box=True),
        manual_group_colors=manual_group_colors,
        plotly_visual_settings=visual_settings,
        include_plotly_specs=include_plotly_specs,
    )
    return manifest["charts"]


@pytest.mark.parametrize("other_group_without_values", [False, True], ids=["only-group", "only-group-with-values"])
def test_single_manual_group_keeps_label_and_color(other_group_without_values):
    charts = _dashboard_charts(
        other_group_without_values=other_group_without_values,
        manual_group_colors={"Painted": "#123456", "Other": "#654321"},
    )

    assert {chart["chart_type"] for chart in charts} == {"time_series", "histogram", "violin", "box"}
    for chart in charts:
        series = [
            (trace["meta"]["metroliza_legend_label"], trace["marker"]["color"])
            for trace in chart["plotly_spec"]["data"]
            if trace["meta"].get("metroliza_role", "series") == "series"
        ]
        assert series == [("Painted", "#123456")], chart["id"]


def test_static_histogram_legend_keeps_manual_group(monkeypatch):
    entries = []
    original_legend = Axes.legend

    def record_legend(ax, *args, **kwargs):
        legend = original_legend(ax, *args, **kwargs)
        entries.extend(
            (label.get_text(), to_hex(handle.get_facecolor()))
            for label, handle in zip(legend.get_texts(), legend.legend_handles, strict=True)
        )
        return legend

    monkeypatch.setattr(Axes, "legend", record_legend)
    charts = _dashboard_charts(
        other_group_without_values=False,
        manual_group_colors={"Painted": "#123456"},
        include_plotly_specs=False,
    )

    histogram = next(chart for chart in charts if chart["chart_type"] == "histogram")
    assert histogram["image"]["mime_type"] == "image/png"
    assert histogram["group_labels"] == ["Painted"]
    assert entries == [("Painted", "#123456")]


@pytest.mark.parametrize(
    ("manual_group_colors", "visual_settings"),
    [
        ({}, None),
        ({"Other": "#654321"}, None),
        ({"Painted": "#123456"}, {"preset": "distinct"}),
    ],
    ids=["automatic", "only-missing-group-colored", "explicit-preset"],
)
def test_single_group_without_effective_manual_color_collapses(manual_group_colors, visual_settings):
    charts = _dashboard_charts(
        other_group_without_values=True,
        manual_group_colors=manual_group_colors,
        visual_settings=visual_settings,
    )

    time_series = next(chart for chart in charts if chart["chart_type"] == "time_series")
    (trace,) = time_series["plotly_spec"]["data"]
    assert trace["name"] == "Length Mm"
    assert trace["marker"]["color"] != "#123456"
