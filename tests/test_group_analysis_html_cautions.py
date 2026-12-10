import json

from metroliza.charts.export_html_dashboard import (
    _normalize_group_analysis_manifest,
    resolve_html_dashboard_assets_dir,
    write_export_html_dashboard,
)


def test_manifest_translates_and_filters_cautions_without_changing_warning_summary(tmp_path):
    payload = {
        "metric_rows": [
            {
                "metric": "Diameter",
                "warnings": [
                    "small_n",
                    "constant_values",
                    "small_n",
                    "constant_distribution",
                    "Plotly payload was incomplete.",
                    "interactive chart data was incomplete.",
                    "test_error: backend diagnostics",
                    "",
                    None,
                ],
            },
            {"metric": "Length"},
        ],
        "diagnostics": {
            "warning_summary": {"count": 1, "messages": ["Check the selected groups."]},
        },
    }

    manifest = _normalize_group_analysis_manifest(payload, None, asset_directory=tmp_path)

    assert manifest["metrics"][0]["cautions"] == [
        "A group has a small sample: treat its results as indicative only.",
        "A group has identical values, so its distribution and group test are not meaningful.",
        "interactive chart data was incomplete.",
    ]
    assert manifest["metrics"][1]["cautions"] == []
    assert {"label": "Warnings", "value": "1"} in manifest["summary_rows"]
    assert manifest["warning_messages"] == ["Check the selected groups."]
    serialized = json.dumps(manifest)
    for code in ("small_n", "constant_values", "constant_distribution", "test_error"):
        assert code not in serialized


def test_dashboard_renders_escaped_cautions_only_in_the_affected_metric(tmp_path):
    dashboard = tmp_path / "report.html"
    write_export_html_dashboard(
        output_path=dashboard,
        assets_dir=resolve_html_dashboard_assets_dir(dashboard),
        sections=[],
        dashboard_mode="html_only",
        group_analysis_payload={
            "status": "ready",
            "metric_rows": [
                {
                    "metric": "Diameter",
                    "warnings": [
                        "ci_unavailable_n_lt_25",
                        "Engine note contains <script>alert(934)</script>.",
                    ],
                },
                {"metric": "Length", "warnings": []},
            ],
            "diagnostics": {"warning_summary": {"count": 0, "messages": []}},
        },
    )

    output = dashboard.read_text(encoding="utf-8")
    diameter = output.split('<article id="group-metric-001"', 1)[1].split("</article>", 1)[0]
    length = output.split('<article id="group-metric-002"', 1)[1].split("</article>", 1)[0]
    assert "<h4>Cautions</h4>" in diameter
    assert "<li>Capability confidence interval not shown: a group has fewer than 25 values.</li>" in diameter
    assert "<li>Engine note contains &lt;script&gt;alert(934)&lt;/script&gt;.</li>" in diameter
    assert output.count("<h4>Cautions</h4>") == 1
    assert "<h4>Cautions</h4>" not in length
    assert "<script>alert(934)</script>" not in output
    assert "ci_unavailable_n_lt_25" not in output
    assert "<tr><td>Warnings</td><td>0</td></tr>" in output
    assert "<h4>Warnings</h4>" not in output


def test_translated_cautions_survive_a_second_clean_and_hidden_ones_leave_no_panel(tmp_path):
    from metroliza.analytics.group_analysis_service import _ENGINE_WARNING_TEXT, describe_engine_warning
    from metroliza.charts.export_html_dashboard import clean_dashboard_copy

    for code in _ENGINE_WARNING_TEXT:
        once = clean_dashboard_copy(describe_engine_warning(code))
        assert once and clean_dashboard_copy(once) == once

    dashboard = tmp_path / "hidden.html"
    write_export_html_dashboard(
        output_path=dashboard,
        assets_dir=resolve_html_dashboard_assets_dir(dashboard),
        sections=[],
        dashboard_mode="html_only",
        group_analysis_payload={
            "status": "ready",
            "metric_rows": [{"metric": "Diameter", "warnings": ["test_error: backend diagnostics"]}],
            "diagnostics": {"warning_summary": {"count": 0, "messages": []}},
        },
    )

    assert "<h4>Cautions</h4>" not in dashboard.read_text(encoding="utf-8")
