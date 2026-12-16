"""Shared fixtures and Node harness for offline dashboard tests."""

import json
import os
import shutil
import subprocess

import pytest

from metroliza.charts import dashboard_html_controls as controls
from metroliza.charts import dashboard_visual_options as visuals
from metroliza.charts.export_html_dashboard import _render_dashboard_html as reports_html
from metroliza.industrial import industrial_analytics_dashboard as csv


def require_node():
    node = shutil.which("node")
    if node:
        return node
    if "CI" in os.environ:
        pytest.fail("Offline dashboard JavaScript tests require Node.js on PATH in CI")
    pytest.skip("Offline dashboard JavaScript tests require Node.js")


def _recipe(name="colorblind_distinct"):
    return visuals.dashboard_visual_settings_to_plotly_settings(
        visuals.dashboard_visual_recipe_settings(name)
    )


def _page(kind, spec, *, scope="station 1", groups=None, generated_at="", visual_settings=None):
    chart = {"id": "metric", "title": "Width", "plotly_spec": spec}
    if kind == "csv":
        return csv._render_dashboard_html(
            {
                "summary": {
                    "generated_at": generated_at,
                    "dashboard_context": {"filter_label": scope},
                },
                "charts": [chart],
                "groupstats": groups or {},
            },
            asset_directory_name="assets",
            dashboard_visual_settings=visual_settings,
        )
    return reports_html(
        {
            "generated_at": generated_at,
            "sections": [{"id": "width", "header": "Width", "charts": [chart]}],
            "group_analysis": groups or {},
            "plotly_js_path": "assets/plotly.js",
            "report_scope": {"Filters": scope},
        },
        dashboard_visual_settings=visual_settings,
    )


def _config(page):
    return json.JSONDecoder().raw_decode(page.split("const dashboardVisualConfig = ", 1)[1])[0]


def _runtime(body, *, page=None, theme="light"):
    node = require_node()
    source = controls.render_dashboard_visual_runtime_js()
    if page:
        source = source.replace(
            controls.dashboard_visual_runtime_config_json(), json.dumps(_config(page)), 1
        )
    script = """
        const saved = new Map(), status = {};
        const window = {setTimeout() {}, localStorage: {
          getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value)
        }};
        const document = {
          title: 'Same dashboard', documentElement: {getAttribute: () => '', dataset: {theme: THEME}},
          getElementById: id => id === 'dashboard-visual-status' ? status : null,
          querySelector: () => null, querySelectorAll: () => []
        };
        const output = value => process.stdout.write(JSON.stringify(value));
    """.replace("THEME", json.dumps(theme))
    result = subprocess.run(
        [node, "-"],
        input=script + source + body,
        timeout=15,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)
