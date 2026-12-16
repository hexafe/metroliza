"""Desktop edits must start with the presentation shown on the light preview canvas."""

from copy import deepcopy
from html import unescape
import json

import pytest

from metroliza.charts import dashboard_visual_options as visuals
from metroliza.charts.dashboard_plotly_visuals import apply_dashboard_visual_settings
from tests.dashboard_runtime import _page, _runtime


@pytest.fixture
def dialog(qapplication_session, monkeypatch):
    from metroliza.ui import dashboard_visual_options_dialog as ui

    monkeypatch.setattr(ui, "QWebEngineView", None)
    monkeypatch.setattr(ui, "load_dashboard_visual_theme_library", visuals.default_dashboard_visual_theme_library)
    monkeypatch.setattr(ui, "build_dashboard_visual_preview_png", lambda *args, **kwargs: None)
    instance = ui.DashboardVisualOptionsDialog(preview_group_names=["A", "B"], persist_on_accept=False)
    try:
        instance.chart_type_combo.setCurrentIndex(instance.chart_type_combo.findData("scatter"))
        instance.preset_combo.setCurrentIndex(instance.preset_combo.findData("colorblind_distinct"))
        instance._preview_timer.stop()
        instance._refresh_preview()
        yield instance
    finally:
        instance._preview_timer.stop()
        instance.close()
        instance.deleteLater()


def _preview(settings):
    spec = visuals.build_dashboard_visual_preview_spec(
        settings, chart_type="scatter", preview_group_names=["A", "B"]
    )
    return {trace["name"]: trace for trace in spec["data"]}


@pytest.mark.parametrize("edit", ["custom", "element", "second-group", "population", "base"])
def test_desktop_custom_keeps_displayed_recipe(dialog, edit):
    original = dialog.visual_settings()
    before = _preview(original)
    expected_export = _export(original)
    assert original["recipe"] == "colorblind_distinct"
    assert before["A"]["marker"]["color"] == "#095c96"
    assert before["POPULATION"]["opacity"] == 0.8
    assert before["B"]["marker"]["symbol"] == "diamond"

    if edit == "custom":
        dialog.preset_combo.setCurrentIndex(dialog.preset_combo.findData("custom"))
    elif edit == "base":
        dialog.marker_size_spin.setValue(5)
        assert dialog.visual_settings()["marker_size"] == 5
    else:
        label = {"element": "A", "second-group": "B", "population": "POPULATION"}[edit]
        dialog._select_preview_series(label)
        dialog.element_marker_size_spin.setValue(13)
        before[label]["marker"]["size"] = 13
        trace = next(trace for trace in expected_export["data"] if trace["name"] == label)
        trace["marker"]["size"] = 13

    settings = dialog.visual_settings()
    assert settings["recipe"] == "custom"
    after = _preview(settings)
    assert after["A"]["marker"]["color"] == before["A"]["marker"]["color"]
    assert after["POPULATION"]["opacity"] == before["POPULATION"]["opacity"]
    assert after["B"]["marker"]["symbol"] == before["B"]["marker"]["symbol"]
    assert after == before
    assert _export(settings) == expected_export


def _export(settings):
    traces = [
        {"name": name, "type": "scatter", "mode": "markers", "x": [1], "y": [2],
         "marker": {"opacity": 0.3}}
        for name in ("POPULATION", "A", "B")
    ]
    traces.extend(
        {"name": name, "type": "scatter", "mode": "lines", "x": [1, 2], "y": [3, 3],
         "line": {"color": "#eeeeee"}, "opacity": 0.2}
        for name in ("Mean=3", "LSL=3", "Nominal=3")
    )
    return apply_dashboard_visual_settings(
        {"data": traces, "layout": {}, "metadata": {"kind": "scatter"}},
        visual_settings=visuals.dashboard_visual_settings_to_plotly_settings(settings),
        theme="light",
    )


@pytest.mark.parametrize("kind", ["reports", "csv"])
def test_offline_global_stat_accent_keeps_desktop_color(dialog, kind):
    dialog.preset_combo.setCurrentIndex(dialog.preset_combo.findData("custom"))
    dialog.stat_accent_combo.setCurrentIndex(dialog.stat_accent_combo.findData("accent"))
    settings = dialog.visual_settings()
    assert settings["recipe"] == "custom"
    assert settings["stat_lines"]["accent_by_stat"]
    assert settings["stat_lines"]["global_color"] == "#344250"
    chart = _export(settings)
    mean = next(trace for trace in chart["data"] if trace["name"] == "Mean=3")
    assert mean["meta"]["dashboard_stat_base_color"] == "#eeeeee"
    assert mean["line"]["color"] == "#505C68"

    page = _page(kind, chart, visual_settings=settings)
    if kind == "reports":
        embedded = json.loads(unescape(page.split('data-plotly-spec-light="', 1)[1].split('"', 1)[0]))
    else:
        payload = page.split('id="production-dashboard-charts" type="application/json">', 1)[1]
        embedded = json.loads(payload.split("</script>", 1)[0])[0]["plotly_spec"]
    result = _runtime(
        """
        initializeDashboardVisualControls();
        const chart = CHART;
        const meanColor = () => applyDashboardVisualsToPlotlySpec(chart).data
          .find(trace => trace.name === 'Mean=3').line.color;
        const once = meanColor(), twice = meanColor();
        delete dashboardVisualState.stat_lines.global_color;
        const fallback = meanColor();
        output({once, twice, fallback});
        """.replace("CHART", json.dumps(embedded)),
        page=page,
    )
    assert result["fallback"] == "#d1d1d1"
    assert result["once"] != result["fallback"]
    assert result["once"].lower() == mean["line"]["color"].lower()
    assert result["twice"] == result["once"]


def test_reference_width_edit_preserves_resolved_line_colors(dialog):
    dialog.chart_type_combo.setCurrentIndex(dialog.chart_type_combo.findData("histogram"))
    dialog._preview_timer.stop()
    dialog._refresh_preview()
    dialog.element_combo.setCurrentIndex(dialog.element_combo.findData("reference:lsl"))
    expected = _export(dialog.visual_settings())
    limit = next(trace for trace in expected["data"] if trace["name"] == "LSL=3")
    assert limit["line"]["color"] == "#9a3900"
    limit["line"]["width"] = 3
    dialog.element_width_spin.setValue(3)
    assert dialog.visual_settings()["recipe"] == "custom"
    assert _export(dialog.visual_settings()) == expected


def test_custom_preserves_export_and_portable_theme(dialog, tmp_path):
    from metroliza.charts.dashboard_visual_theme_transfer import (
        read_dashboard_visual_theme, write_dashboard_visual_theme,
    )

    before = _export(dialog.visual_settings())
    assert before["metadata"]["dashboard_visual_settings_applied"]
    dialog.preset_combo.setCurrentIndex(dialog.preset_combo.findData("custom"))
    custom = dialog.visual_settings()
    assert _export(custom) == before
    path = tmp_path / "custom.json"
    write_dashboard_visual_theme(path, custom)
    assert _export(read_dashboard_visual_theme(path)) == before


@pytest.mark.parametrize("recipe", [
    key for _, key in visuals.dashboard_visual_recipe_choices() if key not in {"auto", "custom"}
])
def test_recipe_conversion_keeps_light_preview_without_mutating_source(recipe):
    source = visuals.dashboard_visual_recipe_settings(recipe)
    original = deepcopy(source)
    custom = visuals.dashboard_visual_recipe_settings("custom", base=source)
    assert source == original
    assert custom["recipe"] == custom["preset"] == "custom"
    assert custom["palette_mode"] == "fixed"
    assert custom["distinguish"] == "always"
    assert _preview(custom) == _preview(original)
    assert _export(custom) == _export(original)
