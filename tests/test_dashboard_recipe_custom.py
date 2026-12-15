"""A Custom edit starts from the active offline dashboard's visible recipe."""

import json

import pytest

from tests.dashboard_runtime import _page, _runtime


def _chart():
    points = [
        {
            "name": label, "type": "scatter", "mode": "markers",
            "x": [1, 2], "y": [index, index + 1], "customdata": ["row1", "row2"],
            "marker": {"opacity": 0.3},
        }
        for index, label in enumerate(("POPULATION", "A", "B"))
    ]
    lines = [
        {
            "name": name, "type": "scatter", "mode": "lines",
            "x": [1, 2], "y": [value, value], "opacity": 0.15,
            "line": {"color": "#eeeeee"},
        }
        for name, value in (("Mean=2", 2), ("LSL=1", 1), ("Nominal=3", 3))
    ]
    return {"metadata": {"kind": "scatter"}, "data": points + lines}


@pytest.mark.parametrize("kind", ["csv", "reports"])
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("edit", ["custom", "marker-size", "stat-width", "element-marker-size"])
def test_custom_keeps_visible_recipe_except_for_the_edit(kind, theme, edit):
    chart = _chart()
    result = _runtime(
        """
        const chart = CHART, edit = EDIT;
        const controls = Object.fromEntries([
          'palette-preset', 'palette-mode', 'distinguish', 'marker-size', 'stat-width',
          'element-color', 'element-opacity', 'element-marker-size'
        ].map(key => ['dashboard-visual-' + key, {closest: () => null}]));
        // The HTML slider rounds recipe widths like 2.15 to the closest 0.25.
        controls['dashboard-visual-stat-width'] = {
          set value(width) { this.rounded = String(Math.round(width * 4) / 4); },
          get value() { return this.rounded; }
        };
        document.getElementById = id => controls[id] || null;
        const view = state => applyDashboardVisualsToPlotlySpec(clonePlotlySpec(chart), state);
        const recipes = ['colorblind_distinct', ...recipeConfig.recipeIds.filter(
          id => !['auto', 'custom', 'colorblind_distinct'].includes(id))];
        const cases = {};
        for (const id of recipes) {
          dashboardVisualSelectedTarget = null;
          const original = applyVisualRecipe(id);
          setDashboardVisualState(original);
          const before = view(original);
          const selected = before.data.find(t => t.name === 'B');
          if (edit === 'custom') {
            setDashboardVisualState(applyVisualRecipe('custom'));
          } else if (edit === 'marker-size' || edit === 'stat-width') {
            controls['dashboard-visual-' + edit].value = edit === 'marker-size' ? '13' : '4';
            setDashboardVisualState(collectVisualStateFromControls());
          } else {
            applySelectedVisualTargetToControls(selectedTargetFromTrace(selected, 2));
            const input = controls['dashboard-visual-element-marker-size'];
            input.value = '13';
            applySelectedElementStyle({target: input});
          }
          const state = readStoredVisualState();
          const after = view(state);
          const twice = applyDashboardVisualsToPlotlySpec(clonePlotlySpec(after), state);
          cases[id] = {before, after, state, repeat: JSON.stringify(twice) === JSON.stringify(after)};
        }
        output(cases);
        """.replace("CHART", json.dumps(chart)).replace("EDIT", json.dumps(edit)),
        page=_page(kind, chart),
        theme=theme,
    )
    for recipe, case in result.items():
        state, before, after = case["state"], case["before"], case["after"]
        assert state["recipe"] == state["preset"] == "custom"
        assert before["metadata"]["dashboard_visual_settings_applied"]
        assert after["layout"]["colorway"] == before["layout"]["colorway"], recipe
        assert state["palette"] == before["layout"]["colorway"]
        assert state["distinguish"] == "always"
        assert state["population_baseline"]["color"] == before["data"][0]["marker"]["color"]
        if edit == "marker-size":
            assert state["marker_size"] == 13
        for source, trace in zip(chart["data"], before["data"], strict=True):
            for key in ("name", "x", "y", "customdata"):
                assert trace.get(key) == source.get(key)
            if edit == "element-marker-size" and trace["name"] == "B":
                trace["marker"]["size"] = 13
            if edit == "stat-width" and trace["name"] == "Mean=2":
                trace["line"]["width"] = 4
        assert after == before, recipe
        assert case["repeat"], recipe


@pytest.mark.parametrize("kind", ["csv", "reports"])
def test_custom_uses_theme_at_edit_time_and_keeps_later_individual_edits(kind):
    chart = _chart()
    result = _runtime(
        """
        const chart = CHART;
        const size = {}, opacity = {};
        document.getElementById = id => ({
          'dashboard-visual-element-marker-size': size,
          'dashboard-visual-element-opacity': opacity
        }[id] || null);
        const view = state => applyDashboardVisualsToPlotlySpec(clonePlotlySpec(chart), state);
        const original = applyVisualRecipe('colorblind_distinct');
        setDashboardVisualState(original);
        const light = view(original);
        document.documentElement.dataset.theme = 'dark';
        const dark = view(original);
        document.querySelectorAll = selector => selector === '.plotly-chart' ? [dark] : [];
        applySelectedVisualTargetToControls(selectedTargetFromTrace(dark.data[1], 1));
        size.value = '14';
        applySelectedElementStyle({target: size});
        opacity.value = '0.55';
        applySelectedElementStyle({target: opacity});
        document.documentElement.dataset.theme = 'light';
        output({light, dark, custom: view(readStoredVisualState()), restored: view(original)});
        """.replace("CHART", json.dumps(chart)),
        page=_page(kind, chart),
    )
    assert result["light"] != result["dark"]
    assert result["restored"] == result["light"]
    expected = result["dark"]
    expected["data"][1]["marker"]["size"] = 14
    expected["data"][1]["opacity"] = 0.55
    assert result["custom"] == expected


@pytest.mark.parametrize("kind", ["csv", "reports"])
@pytest.mark.parametrize("recipe, focus_size", [("colorblind_distinct", 9), ("custom", 8.5)])
def test_base_marker_edit_preserves_comparison_focus(kind, recipe, focus_size):
    chart = _chart()
    result = _runtime(
        """
        const chart = CHART, slider = {};
        document.getElementById = id => id === 'dashboard-visual-marker-size' ? slider : null;
        const focusSize = state => applyDashboardVisualsToPlotlySpec(clonePlotlySpec(chart), state)
          .data.find(trace => trace.name === 'A').marker.size;
        setDashboardVisualState(applyVisualRecipe(RECIPE));
        const before = focusSize(dashboardVisualState);
        slider.value = '5';
        setDashboardVisualState(collectVisualStateFromControls());
        const savedState = readStoredVisualState();
        output({before, base: savedState.marker_size, focus: savedState.comparison_focus.marker_size,
                after: focusSize(savedState)});
        """.replace("CHART", json.dumps(chart)).replace("RECIPE", json.dumps(recipe)),
        page=_page(kind, chart),
    )
    assert result["base"] == 5
    assert result["before"] == focus_size
    assert result["after"] == result["focus"] == focus_size


@pytest.mark.parametrize("kind", ["csv", "reports"])
@pytest.mark.parametrize("control, field, value", [
    ("anchor", "anchor_color", "#2468ac"),
    ("gradient-spread", "gradient_spread", "wide"),
])
def test_gradient_edit_keeps_highlight_mode(kind, control, field, value):
    state = _runtime(
        """
        const input = {closest: () => null};
        document.getElementById = id => id === 'dashboard-visual-' + CONTROL ? input : null;
        setDashboardVisualState(applyVisualRecipe('highlight_gradient'));
        input.value = VALUE;
        setDashboardVisualState(collectVisualStateFromControls());
        output(readStoredVisualState());
        """.replace("CONTROL", json.dumps(control)).replace("VALUE", json.dumps(value)),
        page=_page(kind, _chart()),
    )
    assert state["recipe"] == "custom"
    assert state["palette_mode"] == "highlight_gradient"
    assert state[field] == value
