"""Issue 947: exercise the style gate with exported Reports and CSV charts."""

from copy import deepcopy
from html.parser import HTMLParser
import json
import os
import shutil

import pandas as pd
import pytest

from metroliza.charts import dashboard_visual_options as visuals
from metroliza.charts import export_html_dashboard as reports
from metroliza.charts.dashboard_plotly_visuals import apply_dashboard_visual_settings
from metroliza.industrial import industrial_analytics_dashboard as csv
from metroliza.industrial.industrial_analytics_service import aggregate_production_frame
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
)
from tests.dashboard_runtime import _page, _recipe, _runtime, require_node


_VALUES = [9.7, 9.9, 10.0, 10.1, 10.2, 10.3]
_LIMITS = {"lsl": 9.5, "nominal": 10, "usl": 10.5}
_RECIPES = [name for name in visuals.DASHBOARD_VISUAL_RECIPES if name != "auto"]


def _reports(settings):
    curve = {"kind": "curve", "label": "KDE curve", "x": _VALUES, "y": [0, 0.1, 0.2, 0.3, 0.2, 0]}
    samples = dict(x_values=list(range(6)), y_values=_VALUES, labels=["same"] * 6)
    groups = dict(labels=["A", "B"], series=[_VALUES, _VALUES[::-1]])
    payloads = {
        "histogram": dict(
            type="histogram",
            values=_VALUES,
            visual_metadata={"modeled_overlays": {"rows": [curve]}},
        ),
        "violin": dict(type="distribution", render_mode="violin", **groups),
        "box": dict(type="iqr", render_mode="iqr", **groups),
        "trend": dict(type="trend", **samples),
        "distribution": dict(type="distribution", render_mode="scatter", **samples),
    }
    return {
        name: reports._build_plotly_chart_spec_bundle(
            dict(payload, limits=_LIMITS), title="Width", plotly_visual_settings=settings
        )
        for name, payload in payloads.items()
    }


def _csv(settings):
    frame = pd.DataFrame(
        {
            "GROUP": ["A", "B"] * 6,
            "width": _VALUES * 2,
            "process_datetime": pd.date_range("2026-03-01", periods=12, freq="6h"),
        }
    )
    metrics = (ProductionMetricSelection("width", lsl=9.5, usl=10.5),)
    aggregation = ProductionAggregationState(time_bucket="day", group_fields=("GROUP",))
    manifest = csv.build_production_dashboard_manifest(
        frame=frame,
        metric_selection=metrics,
        aggregation_state=aggregation,
        aggregation_result=aggregate_production_frame(frame, aggregation, metrics),
        chart_selection=ProductionChartSelection(violin=True, box=True),
        plotly_visual_settings=settings,
    )
    charts = {chart["chart_type"]: chart["plotly_spec"] for chart in manifest["charts"]}
    assert set(charts) == {"time_series", "time_series_raw_aggregate", "histogram", "violin", "box"}
    return charts


@pytest.fixture(scope="module")
def exports():
    # Only skip PNG generation. Keep the actual adapters, specs and metadata.
    charts = _reports(None)
    assert any(t["type"] == "scattergl" for t in charts["distribution"]["light"]["data"])
    assert any(t["name"] == "KDE curve" for t in charts["histogram"]["light"]["data"])
    with pytest.MonkeyPatch.context() as legacy:
        legacy.setattr(reports, "plotstats_export_charts_enabled", lambda: False)
        histogram = _reports(None)["histogram"]
    traces = histogram["light"]["data"]
    assert {"LSL=9.5", "USL=10.5", "KDE curve"} <= {t["name"] for t in traces}
    charts["legacy_histogram"] = histogram
    # A model curve normally lives inside a histogram. Exercise the exported
    # line alone with both explicit kinds and the browser's untagged default.
    curve = next(trace for trace in traces if trace["name"] == "KDE curve")
    extra = {}
    for kind in ("model_curve", "default", ""):
        spec = deepcopy(histogram["light"])
        spec["data"] = [deepcopy(curve)]
        if kind:
            spec["metadata"] = {"kind": kind}
        extra[kind or "untagged"] = spec
    with pytest.MonkeyPatch.context() as images:
        images.setattr(csv, "_render_distribution_image", lambda *args, **kwargs: None)
        csv_charts = _csv(None)
    for collection in (csv_charts, {name: pair["light"] for name, pair in charts.items()}):
        for kind in ("box", "violin"):
            assert any(t["type"] == kind for t in collection[kind]["data"])
    return {
        theme: {
            **{f"reports-{key}": pair[theme] for key, pair in charts.items()},
            **{f"csv-{key}": spec for key, spec in csv_charts.items()},
            **extra,
        }
        for theme in ("light", "dark")
    }


@pytest.fixture(scope="module")
def printed():
    return _reports(_recipe("print"))["violin"]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_default_preserves_exported_chart_python(printed, theme):
    chart = deepcopy(printed[theme])
    before = deepcopy(chart)
    settings = visuals.dashboard_visual_settings_to_plotly_settings(
        visuals.default_dashboard_visual_settings()
    )
    assert settings == {}
    assert apply_dashboard_visual_settings(chart, visual_settings=settings, theme=theme) == before
    assert chart == before


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_default_preserves_exported_chart_browser(printed, theme):
    chart = printed[theme]
    result = _runtime(
        """
        initializeDashboardVisualControls();
        const chart = CHART, before = JSON.stringify(chart);
        const view = applyDashboardVisualsToPlotlySpec(chart);
        output({preset:dashboardVisualState.preset, unchanged:JSON.stringify(view) === before,
                settings:lowLevelVisualSettings(dashboardVisualState)});
    """.replace("CHART", json.dumps(chart)),
        page=_page("reports", chart),
        theme=theme,
    )
    assert result["preset"] == "auto"
    assert result["unchanged"]
    assert result["settings"] == {}


def test_python_builders_apply_all_recipes(monkeypatch):
    monkeypatch.setattr(csv, "_render_distribution_image", lambda *args, **kwargs: None)
    for recipe in _RECIPES:
        settings = _recipe(recipe)
        charts = _csv(settings)
        for name, bundle in _reports(settings).items():
            for theme in ("light", "dark"):
                charts[f"reports-{name}-{theme}"] = bundle[theme]
        for name, spec in charts.items():
            metadata = spec["metadata"]
            assert "dashboard_visual_fallback" not in metadata, (name, recipe, metadata)
            assert metadata["dashboard_visual_settings_applied"], (name, recipe)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_python_export_compatibility_and_repeat_application(exports, theme):
    for name, spec in exports[theme].items():
        for recipe in visuals.DASHBOARD_VISUAL_RECIPES:
            settings = _recipe(recipe)
            original = deepcopy(settings)
            view = apply_dashboard_visual_settings(
                deepcopy(spec), visual_settings=settings, theme=theme
            )
            if recipe == "auto":
                assert view == spec
            else:
                metadata = view["metadata"]
                assert "dashboard_visual_fallback" not in metadata, (name, recipe, metadata)
                assert metadata["dashboard_visual_settings_applied"], (name, recipe)
            once = deepcopy(view)
            assert (
                apply_dashboard_visual_settings(view, visual_settings=settings, theme=theme) == once
            ), (name, recipe)
            assert settings == original


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_browser_export_compatibility_and_repeat_application(exports, theme):
    result = _runtime(
        """
        const failures = [];
        for (const [name, spec] of Object.entries(CHARTS)) {
          for (const recipe of dashboardVisualConfig.recipeIds) {
            const state = applyVisualRecipe(recipe), original = JSON.stringify(state);
            const view = applyDashboardVisualsToPlotlySpec(clonePlotlySpec(spec), state);
            const once = JSON.stringify(view);
            const meta = view.metadata || {};
            if (recipe === 'auto' ? once !== JSON.stringify(spec)
                : meta.dashboard_visual_fallback || !meta.dashboard_visual_settings_applied) {
              failures.push([name, recipe, meta.dashboard_visual_fallback || 'wrong application']);
            }
            if (JSON.stringify(applyDashboardVisualsToPlotlySpec(view, state)) !== once ||
                JSON.stringify(state) !== original) failures.push([name, recipe, 'unstable']);
          }
        }
        output({failures, recipes:dashboardVisualConfig.recipeIds});
    """.replace("CHARTS", json.dumps(exports[theme])),
        theme=theme,
    )
    assert result["recipes"] == list(visuals.DASHBOARD_VISUAL_RECIPES)
    assert not result["failures"], result["failures"]


@pytest.mark.parametrize("defect", ["family", "trace"])
def test_unsupported_export_keeps_original_data_and_layout(exports, defect):
    spec = deepcopy(exports["light"]["reports-trend"])
    if defect == "family":
        spec["metadata"]["kind"] = "heatmap"
    else:
        spec["data"][0]["type"] = "pie"
    browser = _runtime(
        """
        const chart = CHART;
        output({original:applyDashboardVisualsToPlotlySpec(clonePlotlySpec(chart), applyVisualRecipe('auto')),
                views:RECIPE_IDS.map(id => applyDashboardVisualsToPlotlySpec(
                  clonePlotlySpec(chart), applyVisualRecipe(id)))});
    """.replace("CHART", json.dumps(spec)).replace("RECIPE_IDS", json.dumps(_RECIPES))
    )
    assert browser["original"] == spec
    for recipe, view in zip(_RECIPES, browser["views"], strict=True):
        python = apply_dashboard_visual_settings(deepcopy(spec), visual_settings=_recipe(recipe))
        for result in (python, view):
            assert result["data"] == spec["data"] and result["layout"] == spec["layout"]
            assert "unsupported" in result["metadata"]["dashboard_visual_fallback"]
            assert not result["metadata"].get("dashboard_visual_settings_applied")


@pytest.mark.parametrize("name", ["model_curve", "default", "untagged"])
def test_exported_fit_line_is_styleable_without_its_histogram(exports, name):
    spec = exports["light"][name]
    python = apply_dashboard_visual_settings(deepcopy(spec), visual_settings=_recipe("print"))
    browser = _runtime(
        """
        output(applyDashboardVisualsToPlotlySpec(CHART, applyVisualRecipe('print')));
    """.replace("CHART", json.dumps(spec))
    )
    for view in (python, browser):
        assert "dashboard_visual_fallback" not in view["metadata"]
        assert view["data"][0]["meta"]["metroliza_role"] == "model_curve"


def test_custom_recipe_is_active_when_selected_from_auto():
    assert _runtime("output(applyVisualRecipe('custom').preset);") == "custom"


def test_node_missing_is_a_failure_in_ci_only(monkeypatch):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="Node.js"):
        require_node()
    monkeypatch.delenv("CI")
    with pytest.raises(pytest.skip.Exception, match="Node.js"):
        require_node()


class _VisualInputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sliders = []
        self.swatches = []

    def handle_starttag(self, tag, attrs):
        if tag != "input":
            return
        fields = dict(attrs)
        if fields.get("type") == "range":
            self.sliders.append((fields["id"], fields["aria-label"]))
        if "data-visual-palette-index" in fields:
            assert fields["type"] == "color"
            self.swatches.append((fields["data-visual-palette-index"], fields["aria-label"]))


@pytest.fixture(params=["reports", "csv"])
def dashboard_html(exports, request):
    kind = request.param
    return _page(kind, exports["light"][f"{kind}-violin"])


def test_generated_dashboard_names_sliders_and_swatches(dashboard_html):
    inputs = _VisualInputs()
    inputs.feed(dashboard_html)
    inputs.close()
    assert inputs.sliders == [
        ("dashboard-visual-marker-size", "Default marker size"),
        ("dashboard-visual-stat-width", "Stat width"),
        ("dashboard-visual-element-opacity", "Element opacity"),
        ("dashboard-visual-element-width", "Line width"),
        ("dashboard-visual-element-marker-size", "Marker size"),
        ("dashboard-visual-element-outline-width", "Border width"),
    ]
    assert inputs.swatches == [(str(i), f"Series color {i + 1}") for i in range(6)]


def test_chromium_keyboard_access_to_visual_controls(dashboard_html, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chromium = shutil.which("chromium")
    if not chromium:
        pytest.skip("A local Chromium executable is required")
    assets = tmp_path / "assets"
    assets.mkdir()
    script = "plotly.js" if 'src="assets/plotly.js"' in dashboard_html else csv.PLOTLY_ASSET_NAME
    shutil.copyfile(reports._resolve_bundled_plotly_js_path(), assets / script)
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text(dashboard_html, encoding="utf-8")
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=chromium,
            headless=True,
            chromium_sandbox=True,
            env={
                **os.environ,
                "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_CACHE_HOME": str(tmp_path / "cache"),
            },
        )
        try:
            page = browser.new_page(offline=True)
            page.set_default_timeout(5000)
            page.goto(dashboard.as_uri())
            page.locator("#dashboard-visuals-open").press("Enter")
            dialog = page.get_by_role("dialog", name="Plot visual settings")
            dialog.locator("#dashboard-visual-preset").select_option("custom")
            dialog.get_by_role("button", name="Customize...").press("Space")
            for index in range(1, 7):
                swatch = dialog.get_by_label(f"Series color {index}", exact=True)
                playwright.expect(swatch).to_be_enabled()
                playwright.expect(swatch).to_have_accessible_name(f"Series color {index}")
                if index == 1:
                    swatch.focus()
                playwright.expect(swatch).to_be_focused()
                page.keyboard.press("Tab")
            slider = dialog.get_by_role("slider", name="Default marker size", exact=True)
            playwright.expect(slider).to_be_focused()
            before = float(slider.input_value())
            page.keyboard.press("ArrowRight")
            assert float(slider.input_value()) == before + 0.5
            page.keyboard.press("Escape")
            playwright.expect(dialog).not_to_be_visible()
            playwright.expect(page.locator("#dashboard-visuals-open")).to_be_focused()
        finally:
            browser.close()
