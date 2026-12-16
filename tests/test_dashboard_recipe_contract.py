"""Issue 947: exercise the export boundary, shared offline runtime and desktop dialog."""

from copy import deepcopy
from itertools import combinations
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pytest

from metroliza.charts import dashboard_html_controls as controls
from metroliza.charts import dashboard_visual_options as visuals
from metroliza.charts.dashboard_plotly_visuals import apply_dashboard_visual_settings
from metroliza.industrial import industrial_analytics_dashboard as csv
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
)
from tests.dashboard_runtime import _config, _page, _recipe, _runtime


def _scatter(labels=("A", "B")):
    return {
        "metadata": {"kind": "scatter"},
        "layout": {"xaxis": {"range": [0, 3]}, "yaxis": {"range": [0, 12]}},
        "data": [
            {
                "type": "scatter",
                "name": label,
                "mode": "markers",
                "x": [1, 2],
                "y": [i, i + 1],
                "customdata": ["id-1", "id-2"],
                "marker": {"color": "#888888"},
            }
            for i, label in enumerate(labels)
        ],
    }


def test_recipe_cannot_change_groups_measurements_or_statistics(monkeypatch):
    # A single explicitly coloured GROUP used to turn into two station populations.
    frame = pd.DataFrame(
        {
            "GROUP": ["Painted"] * 6,
            "station": ["A", "B"] * 3,
            "width": [1.0, 10.0, 2.0, 11.0, 3.0, 12.0],
            "process_datetime": pd.date_range("2026-03-01", periods=6, freq="h"),
        }
    )
    original = frame.copy(deep=True)
    monkeypatch.setattr(csv, "_render_distribution_image", lambda *args, **kwargs: None)

    def analysis(settings):
        manifest = csv.build_production_dashboard_manifest(
            frame=frame,
            metric_selection=(ProductionMetricSelection("width"),),
            aggregation_state=ProductionAggregationState(group_fields=("GROUP",)),
            chart_selection=ProductionChartSelection(violin=True, box=True),
            manual_group_colors={"Painted": "#123456"},
            plotly_visual_settings=settings,
        )
        pd.testing.assert_frame_equal(frame, original)
        manifest["summary"].pop("generated_at")
        for chart in manifest["charts"]:
            spec = chart.pop("plotly_spec")
            chart["analysis"] = [
                {
                    key: trace[key]
                    for key in (
                        "name",
                        "x",
                        "y",
                        "ids",
                        "customdata",
                        "xbins",
                        "q1",
                        "median",
                        "q3",
                        "lowerfence",
                        "upperfence",
                    )
                    if key in trace
                }
                for trace in spec["data"]
            ]
        return manifest

    baseline = analysis(None)
    assert len(baseline["charts"]) == 4
    histogram = next(c for c in baseline["charts"] if c["chart_type"] == "histogram")
    assert histogram["group_labels"] == ["Painted"] and histogram["stats_tables"]
    assert analysis(_recipe()) == baseline


# Machado et al., full severity, linear sRGB. Compare simulated colours in D65 CIELAB.
_CVD = {
    "deuteranopia": [
        [0.367322, 0.860646, -0.227968],
        [0.280085, 0.672501, 0.047413],
        [-0.011820, 0.042940, 0.968881],
    ],
    "protanopia": [
        [0.152286, 1.052583, -0.204868],
        [0.114503, 0.786281, 0.099216],
        [-0.003882, -0.048116, 1.051998],
    ],
    "tritanopia": [
        [1.255528, -0.076749, -0.178779],
        [-0.078411, 0.930809, 0.147602],
        [0.004733, 0.691367, 0.303900],
    ],
}
_XYZ = np.array(
    [
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ]
)


def _rgb(value):
    return np.array(list(bytes.fromhex(value.removeprefix("#")))) / 255


def _linear(rgb):
    return np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)


def _contrast(a, b):
    luminances = sorted(float(_linear(c) @ [0.2126, 0.7152, 0.0722]) for c in (a, b))
    return (luminances[1] + 0.05) / (luminances[0] + 0.05)


def _lab(rgb, transform):
    simulated = np.clip(transform @ _linear(rgb), 0, 1)
    xyz = (_XYZ @ simulated) / [0.95047, 1, 1.08883]
    x, y, z = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.array([116 * y - 16, 500 * (x - y), 200 * (y - z)])


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_builtins_have_readable_rendered_text_marks_and_categorical_colours(theme):
    spec = _scatter(("A", "B", "C", "D", "E", "F", "POPULATION"))
    spec["data"].append(
        {
            "name": "LSL=2",
            "type": "scatter",
            "mode": "lines",
            "x": [0, 2],
            "y": [2, 2],
            "line": {"color": "#888888"},
        }
    )
    results = _runtime(
        """
        const specs = {};
        for (const id of dashboardVisualConfig.recipeIds.filter(id => !['auto', 'custom'].includes(id))) {
          const state = applyVisualRecipe(id);
          specs[id] = applyDashboardVisualsToPlotlySpec(SPEC, state);
        }
        output(specs);
    """.replace("SPEC", json.dumps(spec)),
        theme=theme,
    )
    page = _page("reports", spec)
    index = int(theme == "dark")
    red, green, blue = re.findall(r"--plot-bg: rgba\((\d+),(\d+),(\d+),", page)[index]
    report_tokens = {
        "plot_bg": bytes(map(int, (red, green, blue))).hex(),
        "font": re.findall(r"--plot-font: (#[0-9a-f]{6})", page)[index],
    }
    # Auto preserves the exported colours. Only explicit styles promise a new palette.
    assert set(results) == set(visuals.DASHBOARD_VISUAL_RECIPES) - {"auto", "custom"}
    for recipe in sorted(results, key=lambda key: key != "colorblind_distinct"):
        rendered = results[recipe]
        for tokens in (csv._production_dashboard_plotly_theme_tokens()[theme], report_tokens):
            background = _rgb(tokens["plot_bg"])
            assert _contrast(_rgb(tokens["font"]), background) >= 4.5
            categories = []
            for trace in rendered["data"]:
                style = trace["marker"] if trace["mode"] == "markers" else trace["line"]
                alpha = trace.get("opacity", 1) * style.get("opacity", 1)
                mark = _rgb(style["color"]) * alpha + background * (1 - alpha)
                assert _contrast(mark, background) >= 3, (recipe, trace["name"], style)
                if trace["name"] in "ABCDEF":
                    categories.append((mark, style.get("symbol")))
            assert len({symbol for _, symbol in categories}) == 6, recipe
            if recipe in {
                "print",
                "scientific_gradient",
                "diverging_nominal",
                "highlight_gradient",
            }:
                continue
            for deficiency, matrix in _CVD.items():
                colours = [_lab(mark, matrix) for mark, _ in categories]
                assert min(np.linalg.norm(a - b) for a, b in combinations(colours, 2)) >= 10, (
                    recipe,
                    deficiency,
                )


@pytest.mark.parametrize("kind", ["csv", "reports"])
def test_offline_marks_are_local_and_bound_to_the_actual_snapshot(kind):
    spec = _scatter()
    original = deepcopy(spec)
    page = _page(kind, spec)
    result = _runtime(
        """
        const spec = SPEC, before = JSON.stringify(spec);
        const point = selectedPointFromPlotlyClick({data:spec.data, dataset:{dashboardChartKey:'metric'}},
                                                   {curveNumber:0, pointNumber:1});
        dashboardVisualSelectedPoint = point;
        markSelectedPoint();
        const raw = saved.get(pointMarkStorageKey), stored = JSON.parse(raw);
        dashboardPointMarkState = null;
        const restored = applyDashboardPointMarksToPlotlySpec(spec, 'metric');
        saved.set(pointMarkStorageKey, JSON.stringify({...stored, snapshotId:'another-result'}));
        dashboardPointMarkState = null;
        const mismatch = applyDashboardPointMarksToPlotlySpec(clonePlotlySpec(spec), 'metric');
        saved.set(pointMarkStorageKey, JSON.stringify({version:1, marks:stored.marks}));
        output({stored, restored:restored.data.length, mismatch:mismatch.data.length,
                legacy:readStoredPointMarks().marks.length, warning:status.textContent,
                sourceUnchanged:before===JSON.stringify(spec), keys:saved.size});
    """.replace("SPEC", json.dumps(spec)),
        page=page,
    )
    assert result["sourceUnchanged"] and result["keys"] == 1 and spec == original
    assert "customdata" not in result["stored"]["marks"][0]
    assert result["restored"] == 3 and result["mismatch"] == 2 and result["legacy"] == 0
    assert "snapshot" in result["warning"].lower()
    snapshot = result["stored"]["snapshotId"]
    assert re.fullmatch(r"[a-f0-9]{64}", snapshot)
    assert snapshot == _config(page)["snapshotId"] == _config(_page(kind, original))["snapshotId"]
    assert snapshot != _config(_page(kind, spec, scope="station 2"))["snapshotId"]
    assert _config(_page(kind, spec, generated_at="2026-03-01T10:00:00Z"))["snapshotId"] != (
        _config(_page(kind, spec, generated_at="2026-03-01T10:01:00Z"))["snapshotId"]
    )
    spec["data"][0]["customdata"][1] = "different record, same coordinates"
    assert snapshot != _config(_page(kind, spec))["snapshotId"]


@pytest.mark.parametrize(
    "defect", ["unrelated family", "missing y", "missing label", "ambiguous label"]
)
def test_incompatible_recipe_preserves_base_and_reports_reason(defect):
    spec = _scatter()
    if defect == "unrelated family":
        spec["metadata"]["kind"] = "heatmap"
    elif defect == "missing y":
        spec["data"][0].pop("y")
    elif defect == "missing label":
        spec["data"][0].pop("name")
    else:
        spec["data"][1]["name"] = "a (n=2)"
    original = deepcopy(spec)
    browser = _runtime(
        """
        const spec = applyDashboardVisualsToPlotlySpec(SPEC, applyVisualRecipe('print'));
        output({spec, warning:status.textContent});
    """.replace("SPEC", json.dumps(spec))
    )
    apply_dashboard_visual_settings(spec, visual_settings=_recipe("print"))
    for candidate in (spec, browser["spec"]):
        assert candidate["data"] == original["data"] and candidate["layout"] == original["layout"]
        assert candidate["metadata"]["dashboard_visual_fallback"]
        assert not candidate["metadata"].get("dashboard_visual_settings_applied")
    assert "original" in browser["warning"].lower()


def test_renderer_capabilities_and_manual_are_exactly_in_sync():
    config = json.loads(controls.dashboard_visual_runtime_config_json())
    capabilities = config.get("rendererCapabilities")
    assert capabilities, "Export a machine-readable table with the offline controls"
    renderers = ["interactive_html", "static_layers", "csv_png", "workbook_snapshot", "preview_png"]
    assert list(capabilities) == renderers
    options = list(capabilities["interactive_html"])
    assert {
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
    } <= set(options)
    assert all(list(capabilities[renderer]) == options for renderer in renderers)
    assert capabilities["interactive_html"]["point_marks"] == "local"
    assert capabilities["static_layers"]["palette"] == "export"
    assert all(capabilities[key]["point_marks"] == "no" for key in renderers[1:])
    text = (Path(__file__).parents[1] / "docs/user_manual/dashboard_visuals.md").read_text("utf-8")
    table = text.split("<!-- renderer-capabilities -->")[1].strip().splitlines()
    rows = [[cell.strip() for cell in row.strip("|").split("|")] for row in table]
    assert rows[0] == ["Option", *renderers]
    assert rows[2:] == [
        [option, *(capabilities[r][option] for r in renderers)] for option in options
    ]


def test_reapplying_recipe_does_not_compound_stat_accents_in_either_renderer():
    spec = _scatter()
    spec["data"].append(
        {
            "name": "Mean=6.25",
            "type": "scatter",
            "mode": "lines",
            "x": [0, 2],
            "y": [6.25, 6.25],
            "line": {"color": "#315173"},
        }
    )
    state = visuals.dashboard_visual_recipe_settings("custom")
    state["stat_lines"]["accent_by_stat"] = True
    settings = visuals.dashboard_visual_settings_to_plotly_settings(state)
    initial = deepcopy(settings)
    browser = _runtime(
        """
        const state = STATE, spec = SPEC;
        const once = clonePlotlySpec(applyDashboardVisualsToPlotlySpec(spec, state));
        const twice = applyDashboardVisualsToPlotlySpec(spec, state);
        output({once, twice, state});
    """.replace("SPEC", json.dumps(spec)).replace("STATE", json.dumps(state))
    )
    apply_dashboard_visual_settings(spec, visual_settings=settings)
    once = deepcopy(spec)
    assert once["metadata"]["dashboard_visual_settings_applied"]
    assert once["data"][-1]["line"]["color"] != "#315173"
    apply_dashboard_visual_settings(spec, visual_settings=settings)
    assert spec == once and settings == initial
    assert browser["once"] == browser["twice"] and browser["state"] == state


@pytest.mark.parametrize("kind", ["csv", "reports"])
def test_comparison_discloses_scale_filter_and_dataset_equivalence(kind):
    groups = {"metrics": [{"id": "width", "metric": "Width", "group_count": 2}]}
    page = _page(kind, _scatter(), groups=groups)
    assert 'id="dashboard-visual-compare"' in page
    assert (
        "Scales: equivalent" in page
        and "Filters: equivalent" in page
        and "Datasets: equivalent" in page
    )
    section = page.split('id="groupstats"' if kind == "csv" else 'id="group-analysis"', 1)[1]
    assert "Scales: unverified" in section and "Filters: unverified" in section
    assert "Datasets: different groups" in section
    result = _runtime(
        """
        let click;
        const btn = {addEventListener: (key, fn) => {if (key === 'click') click = fn;},
                     setAttribute: (name, value) => btn[name] = value};
        const get = document.getElementById;
        document.getElementById = id => id === 'dashboard-visual-compare' ? btn : get(id);
        initializeDashboardVisualControls();
        const input = SPEC, state = applyVisualRecipe('print');
        const view = () => applyDashboardVisualsToPlotlySpec(clonePlotlySpec(input), state);
        const after = view();
        click();
        const before = view(), pressed = btn['aria-pressed'];
        click();
        output({input, before, after, again:view(), writes:saved.size, pressed, released:btn['aria-pressed']});
    """.replace("SPEC", json.dumps(_scatter())),
        page=page,
    )
    assert (result["pressed"], result["released"]) == ("true", "false")
    assert result["after"] != result["input"] and result["before"] == result["input"]
    assert result["again"] == result["after"] and result["writes"] == 0


def test_desktop_visual_controls_have_keyboard_access_and_names(qapplication_session, monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from metroliza.ui import dashboard_visual_options_dialog as ui

    monkeypatch.setattr(ui, "QWebEngineView", None)
    monkeypatch.setattr(
        ui, "load_dashboard_visual_theme_library", visuals.default_dashboard_visual_theme_library
    )
    dialog = ui.DashboardVisualOptionsDialog(
        preview_group_names=["Painted"], persist_on_accept=False
    )
    try:
        dialog.show()
        dialog._preview_timer.stop()
        qapplication_session.processEvents()
        dialog.preset_combo.setFocus()
        QTest.keyClick(dialog.preset_combo, Qt.Key.Key_Down)
        assert dialog.visual_settings()["recipe"] == "professional_contrast"
        QTest.keyClick(dialog.preset_combo, Qt.Key.Key_Tab)
        chip = dialog._preview_color_buttons[0]
        assert chip.hasFocus() and "population" in chip.accessibleName().lower()
        clicked = []
        chip.clicked.connect(lambda: clicked.append(True))
        QTest.keyClick(chip, Qt.Key.Key_Space)
        assert clicked == [True]
        QTest.keyClick(dialog.customize_button, Qt.Key.Key_Space)
        assert dialog.customize_controls_container.isVisible()
        for widget in (
            *dialog._preview_color_buttons,
            *dialog._palette_buttons,
            dialog.anchor_color_button,
            dialog.lsl_color_button,
            dialog.usl_color_button,
            dialog.nominal_color_button,
            dialog.element_color_button,
            dialog.element_outline_color_button,
            dialog.palette_preset_combo,
            dialog.palette_mode_combo,
            dialog.gradient_spread_combo,
            dialog.lsl_dash_combo,
            dialog.usl_dash_combo,
            dialog.nominal_dash_combo,
            dialog.element_opacity_slider,
            dialog.element_opacity_spin,
            dialog.preset_combo,
            dialog.chart_type_combo,
            dialog.element_combo,
        ):
            assert widget.accessibleName() and widget.focusPolicy() & Qt.FocusPolicy.TabFocus
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert not dialog.isVisible()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_html_swatches_are_named_and_keyboard_dispatch_is_local():
    dialog = controls.render_dashboard_visual_dialog()
    inputs = re.findall(r'<input [^>]*data-visual-palette-index="(\d+)"[^>]*>', dialog)
    assert len(inputs) == 6
    for index in inputs:
        tag = re.search(r'<input [^>]*data-visual-palette-index="' + index + '"[^>]*>', dialog)[0]
        assert f'aria-label="Series color {int(index) + 1}"' in tag
    result = _runtime("""
        let listener, clicks = 0;
        const component = {addEventListener: (_, action) => listener = action,
                           contains: () => true, isConnected: true, focus() {}};
        bindDashboardComponentKeys(component, {next:{click: () => clicks++}});
        for (const editable of [true, false]) {
          listener({key:'e', target:{closest: () => editable}, preventDefault() {}});
        }
        output(clicks);
    """)
    assert result == 1


def test_applying_settings_to_adapter_traces_cannot_mutate_the_analysis_payload():
    spec = _scatter(("A", "POPULATION"))
    payload = {"type": "time_series", "traces": spec["data"], "layout": spec["layout"]}
    original = deepcopy(payload)
    apply_dashboard_visual_settings(spec, payload=payload, visual_settings=_recipe())
    assert spec["data"][0]["name"] == "POPULATION"
    assert payload == original


def test_static_layer_colour_binding_survives_population_reordering():
    colors = csv._resolved_static_group_colors(
        labels=["A", "POPULATION"],
        default_colors={"A": "#222222", "POPULATION": "#333333"},
        plotly_visual_settings=visuals.dashboard_visual_settings_to_plotly_settings(
            {
                "preset": "custom",
                "palette": ["#113399"],
                "population_baseline": {"color": "#556677"},
            }
        ),
    )
    assert colors == {"A": "#113399", "POPULATION": "#556677"}


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "scatter", "labels": ["A", None]},
        {"type": "scatter", "labels": ["A", "other"]},
        {"type": "histogram", "groups": [{"group": "A"}, {"group": "B"}]},
    ],
)
def test_mismatched_payload_fields_do_not_rebind_visual_targets_by_position(payload):
    spec = _scatter()
    before = deepcopy(spec)
    apply_dashboard_visual_settings(spec, payload=payload, visual_settings=_recipe())
    assert spec["data"] == before["data"] and spec["layout"] == before["layout"]
    assert spec["metadata"]["dashboard_visual_fallback"]


def test_categorical_colours_stay_distinct_after_full_cvd_simulation():
    spec = _scatter(tuple("ABCDEF"))
    view = _runtime(
        """
        output(applyDashboardVisualsToPlotlySpec(SPEC, applyVisualRecipe('soft_pastel_review')));
    """.replace("SPEC", json.dumps(spec))
    )
    for deficiency, matrix in _CVD.items():
        marks = [_lab(_rgb(trace["marker"]["color"]), matrix) for trace in view["data"]]
        assert min(np.linalg.norm(a - b) for a, b in combinations(marks, 2)) >= 10, deficiency


@pytest.mark.parametrize("kind", ["trend", "distribution"])
def test_report_point_labels_are_not_series_and_both_themed_variants_are_readable(kind):
    from metroliza.charts.export_html_dashboard import _build_plotly_chart_spec_bundle

    payload = {
        "type": kind,
        "render_mode": "scatter",
        "labels": ["same", "same", "last"],
        "x_values": [1, 2, 3],
        "y_values": [0.2, 1.1, 4.7],
    }
    source = deepcopy(payload)
    variants = _build_plotly_chart_spec_bundle(
        payload,
        title="Samples",
        plotly_visual_settings=_recipe("soft_pastel_review"),
    )
    assert payload == source
    for theme, bg in (("dark", "#0a111b"), ("light", "#ffffff")):
        spec = variants[theme]
        series = next(t for t in spec["data"] if "markers" in t.get("mode", ""))
        assert series["x"] == [1, 2, 3] and series["y"] == [0.2, 1.1, 4.7]
        assert series.get("meta", {}).get("metroliza_role") == "series"
        assert not spec["metadata"].get("dashboard_visual_fallback")
        mark = _rgb(series["marker"]["color"])
        background = _rgb(bg)
        assert (
            _contrast(mark * series["opacity"] + background * (1 - series["opacity"]), background)
            >= 3
        )


@pytest.mark.parametrize("missing", ["series", "comparison_focus", "reference_lines"])
def test_missing_recipe_block_falls_back_before_changing_a_trace(missing):
    spec = _scatter()
    before = deepcopy(spec)
    settings = _recipe()
    (settings["series"] if missing == "comparison_focus" else settings).pop(missing)
    apply_dashboard_visual_settings(spec, visual_settings=settings, theme="dark")
    assert spec["data"] == before["data"] and spec["layout"] == before["layout"]
    assert spec["metadata"]["dashboard_visual_fallback"]


def test_reapplying_after_population_draw_order_keeps_trend_style_stable():
    spec = _scatter(("A", "POPULATION"))
    spec["data"].insert(
        1,
        {
            "name": "Trend",
            "type": "scatter",
            "mode": "lines",
            "x": [1, 2],
            "y": [2, 4],
            "line": {"color": "#365246"},
        },
    )
    spec["metadata"]["kind"] = "trend"
    browser = _runtime(
        """
        const state = applyVisualRecipe('print'), spec = SPEC;
        const before = clonePlotlySpec(applyDashboardVisualsToPlotlySpec(spec, state));
        output({before, after:applyDashboardVisualsToPlotlySpec(spec, state)});
    """.replace("SPEC", json.dumps(spec))
    )
    apply_dashboard_visual_settings(spec, visual_settings=_recipe("print"))
    before = deepcopy(spec)
    apply_dashboard_visual_settings(spec, visual_settings=_recipe("print"))
    assert before == spec and before["data"][0]["name"] == "POPULATION"
    assert browser["before"] == browser["after"]


def test_browser_rejects_unbound_overlays_even_with_a_copied_snapshot_id():
    page = _page("csv", _scatter())
    result = _runtime(
        """
        const input = SPEC;
        const stored = {version:2, snapshotId:dashboardVisualConfig.snapshotId, marks:[
          {chartKey:'metric', curveNumber:0, pointNumber:1, x:1, y:999, label:'A'}
        ]};
        saved.set(pointMarkStorageKey, JSON.stringify(stored));
        const outputSpec = applyDashboardPointMarksToPlotlySpec(input, 'metric');
        output({count:outputSpec.data.length, warning:status.textContent});
    """.replace("SPEC", json.dumps(_scatter())),
        page=page,
    )
    assert result["count"] == 2 and "point" in result["warning"].lower()


def test_unavailable_series_chip_cannot_select_a_reference_in_the_browser():
    result = _runtime("""
        document.querySelectorAll = q => q === '.plotly-chart'
            ? [{data:[{type:'scatter',mode:'lines',name:'LSL=2'}]}] : [];
        selectVisualTargetByChipIndex(0);
        output({selected:dashboardVisualSelectedTarget, warning:status.textContent});
    """)
    assert result["selected"] is None and "series" in result["warning"].lower()


def test_unavailable_desktop_series_chip_cannot_edit_the_next_target(
    qapplication_session, monkeypatch
):
    from metroliza.ui import dashboard_visual_options_dialog as ui

    monkeypatch.setattr(ui, "QWebEngineView", None)
    monkeypatch.setattr(
        ui, "load_dashboard_visual_theme_library", visuals.default_dashboard_visual_theme_library
    )
    dialog = ui.DashboardVisualOptionsDialog(
        preview_group_names=["Painted"], persist_on_accept=False
    )
    try:
        dialog._preview_timer.stop()
        dialog._preview_targets = [
            {"target": "reference:lsl", "role": "reference", "label": "LSL=2", "key": "lsl"},
        ]
        dialog._selected_target = None
        dialog._preview_color_buttons[0].click()
        assert dialog._selected_target is None
        assert "series" in dialog.summary_label.text().lower()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_partial_browser_recipe_leaves_the_original_chart_intact():
    result = _runtime(
        """
        const state = applyVisualRecipe('print'), spec = SPEC, original = clonePlotlySpec(spec);
        delete state.comparison_focus;
        const view = applyDashboardVisualsToPlotlySpec(spec, state);
        output({view, original, warning:status.textContent});
    """.replace("SPEC", json.dumps(_scatter()))
    )
    assert result["view"]["data"] == result["original"]["data"]
    assert result["view"]["metadata"]["dashboard_visual_fallback"]
    assert "original" in result["warning"].lower()


def test_themed_recipe_contrast_includes_chart_opacity_and_global_statistics():
    spec = _scatter(tuple("ABCDEF"))
    for trace in spec["data"]:
        trace["marker"]["opacity"] = 0.3
    spec["data"].append(
        {
            "name": "Mean=6.25",
            "type": "scatter",
            "mode": "lines",
            "x": [0, 2],
            "y": [6.25, 6.25],
            "opacity": 0.15,
            "line": {"color": "#eeeeee"},
        }
    )
    for theme in ("light", "dark"):
        background = _rgb(csv._production_dashboard_plotly_theme_tokens()[theme]["plot_bg"])
        browser = _runtime(
            """
            output(applyDashboardVisualsToPlotlySpec(SPEC, applyVisualRecipe('colorblind_distinct')));
        """.replace("SPEC", json.dumps(spec)),
            theme=theme,
        )
        desktop = apply_dashboard_visual_settings(
            deepcopy(spec), visual_settings=_recipe(), theme=theme
        )
        for renderer in (desktop, browser):
            for trace in renderer["data"]:
                style = trace["marker"] if trace["mode"] == "markers" else trace["line"]
                alpha = trace.get("opacity", 1) * style.get("opacity", 1)
                mark = _rgb(style["color"]) * alpha + background * (1 - alpha)
                assert _contrast(mark, background) >= 3, (theme, trace["name"])


def test_same_result_keeps_its_snapshot_when_only_paint_and_draw_order_change():
    spec = _scatter(("A", "POPULATION"))
    before = _config(_page("csv", spec))["snapshotId"]
    apply_dashboard_visual_settings(spec, visual_settings=_recipe(), theme="light")
    assert spec["data"][0]["name"] == "POPULATION"
    assert _config(_page("csv", spec))["snapshotId"] == before


def test_preview_png_keeps_readable_reference_lines_even_without_plotly_traces():
    background = _rgb("#fbfdff")
    for recipe in visuals.DASHBOARD_VISUAL_RECIPES:
        if recipe == "custom":
            continue
        settings = visuals.dashboard_visual_recipe_settings(recipe)
        for traces in ([], [{"name": "Nominal", "line": {"color": "#006a58"}}]):
            lines = visuals._preview_reference_traces_with_settings(traces, settings)
            assert len(lines) == 3
            for trace in lines:
                color = _rgb(visuals._preview_trace_color(trace))
                alpha = visuals._preview_trace_opacity(trace, 1)
                mark = color * alpha + background * (1 - alpha)
                assert _contrast(mark, background) >= 3, (recipe, trace["name"])
