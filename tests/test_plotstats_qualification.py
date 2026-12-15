"""#907: a working fallback cannot qualify a broken bundled Plotstats adapter."""
from pathlib import Path

import pytest

from metroliza.app import windows_candidate_main_html as candidate
from metroliza.app import windows_candidate_qualification as core


def test_candidate_rejects_missing_plotstats_despite_functional_fallback(
    tmp_path, monkeypatch, qapplication_session,
):
    from hexafe_plotstats import adapters

    receipt = dict(source_sha="1" * 40, packaged=False)
    fixtures = Path(__file__).parent / "fixtures/windows_candidate/reports"
    core._run_core(tmp_path, fixtures, receipt, qapplication_session)
    child = tmp_path / receipt["relative_artifact_dir"]

    def missing(*args, **kwargs):
        raise ImportError("synthetic missing packaged renderer")

    monkeypatch.setattr(adapters, "chart_artifact_from_metroliza_payload", missing)
    with pytest.raises(core.ScenarioFailure, match="main_html_checks_failed"):
        core._run_main_html_slice(child, receipt)
    assert "main_html" not in receipt["artifacts"]
    assert not any(receipt["facets"].get(key) == "passed" for key in candidate.FACETS)
    assert not (child / "main-html.zip").exists()


@pytest.mark.parametrize("mode", ["default", "unavailable"])
def test_plotstats_probe_runs_inside_candidate_native_control(monkeypatch, mode):
    from metroliza.app import windows_candidate_native_check as control

    monkeypatch.setenv("METROLIZA_STARTUP_SMOKE", "1")
    monkeypatch.setenv("METROLIZA_WINDOWS_CANDIDATE_QUALIFICATION", "1")
    monkeypatch.setenv(control.MODE_ENV, mode)
    observation = control.run_with_native_mode(candidate._require_plotstats_artifacts)
    assert observation["mode"] == mode
    assert observation["forced_unavailable"] == (16 if mode == "unavailable" else 0)
    assert observation["restored"] is True


@pytest.mark.parametrize(("defect", "reason"), [
    ("bins", "main_html_plotstats_bins"),
    ("backend", "main_html_plotstats_workbook"),
    ("missing", "main_html_plotstats_workbook"),
    ("corrupt", None),
    ("dimensions", "main_html_plotstats_dimensions"),
])
def test_candidate_rejects_unusable_artifact(monkeypatch, defect, reason):
    from io import BytesIO

    from hexafe_plotstats import adapters
    from PIL import Image

    real = adapters.chart_artifact_from_metroliza_payload

    def altered(payload, **options):
        artifact = real(payload, **options)
        if options["target"] == "html_dashboard" and defect == "bins":
            bar = next(t for t in artifact["plotly_spec"]["data"] if t["type"] == "bar")
            bar["y"] = [0.2, 0.4, 0.4]
        if options["target"] == "workbook_image":
            if defect == "backend":
                artifact["backend"] = "matplotlib"
            elif defect == "missing":
                artifact["png_bytes"] = None
            elif defect == "corrupt":
                artifact["png_bytes"] = artifact["png_bytes"][:100]
            elif defect == "dimensions":
                buffer = BytesIO()
                Image.new("RGB", (10, 10)).save(buffer, "PNG")
                artifact["png_bytes"] = buffer.getvalue()
        return artifact

    monkeypatch.setattr(adapters, "chart_artifact_from_metroliza_payload", altered)
    with pytest.raises(ValueError if reason else OSError, match=reason):
        candidate._require_plotstats_artifacts()


# Re-measure these observations with each package pin change and update
# “Chart decisions for #907” in the native build guide.
@pytest.mark.parametrize(("kind", "mode", "package_count", "local_count"), [
    ("distribution", "violin", 20, 14),
    ("iqr", None, 16, 14),
    ("distribution", "scatter", 2, 1),
    ("trend", None, 3, 3),
])
def test_summary_chart_boundary_measurements(monkeypatch, kind, mode, package_count, local_count):
    from io import BytesIO

    from PIL import Image

    from metroliza.charts import export_html_dashboard as dashboard
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    payload = {"type": kind}
    if mode:
        payload["render_mode"] = mode
    if mode == "scatter" or kind == "trend":
        payload.update(
            x_values=[0., 1., 2.], y_values=[10.1234, 10.4325, 10.2],
            labels=["S101", "S105", "S106"], x_label="Sample number", y_label="Diameter / X",
        )
    else:
        payload.update(labels=["A", "B"], series=[[1., 2., 3.], [10., 12., 16.]])

    monkeypatch.setenv("METROLIZA_PLOTSTATS_EXPORT_CHARTS", "0")
    local = dashboard._build_plotly_chart_spec(payload, title="Probe")
    package = adapter.build_plotstats_dashboard_spec(payload, title="Probe", static=False)
    assert (len(package["data"]), len(local["data"])) == (package_count, local_count)
    if "x_values" in payload:
        for spec in (package, local):
            assert spec["data"][0]["x"] == payload["x_values"]
            assert spec["data"][0]["y"] == payload["y_values"]
        editable = adapter.build_chart_artifact(payload, target="excel_chart_data", include_plotly=False)
        points, = editable["excel_chart_data"]["series"]
        assert (points["x"], points["y"]) == (payload["x_values"], payload["y_values"])
        assert local["data"][0]["ids"] == payload["labels"]
        assert "ids" not in package["data"][0]
    else:
        for spec in (package, local):
            assert spec["layout"]["xaxis"]["range"] == [0.5, 2.5]
        assert [trace["name"] for trace in local["data"][:2]] == ["A (n=3)", "B (n=3)"]
        assert package["data"][0]["name"] == ("IQR" if kind == "iqr" else "A")
    result = adapter.render_chart_artifact_png(payload)
    assert result.backend == "hexafe-plotstats:matplotlib"
    with Image.open(BytesIO(result.png_bytes)) as image:
        assert image.size == (1140, 720)
        image.verify()


@pytest.mark.parametrize("kind", ["histogram", "time_series", "time_series_raw_aggregate"])
def test_group_and_industrial_chart_targets(kind):
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    traces = [{"type": "scatter", "name": "raw", "x": [0, 1, 2], "y": [1, 2, 3], "mode": "markers"}]
    if kind == "time_series_raw_aggregate":
        traces.append({"type": "scatter", "name": "mean", "x": [1], "y": [2], "mode": "lines"})
    if kind == "histogram":
        payload = {"type": kind, "bin_count": 3, "groups": [
            {"group": "A", "values": [1., 2., 3.]}, {"group": "B", "values": [10., 12., 16.]},
        ]}
    else:
        payload = {"type": kind, "traces": traces}
    spec = adapter.build_plotstats_dashboard_spec(payload, title="Probe", static=False)
    editable = adapter.build_chart_artifact(payload, target="excel_chart_data", include_plotly=False)
    series = editable["excel_chart_data"]["series"]
    if kind == "histogram":
        bars = [trace for trace in spec["data"] if trace["type"] == "bar"]
        assert [trace["name"] for trace in bars] == ["A", "B"]
        assert editable["excel_chart_data"]["total_counts"] == [3, 1, 2]
        for bar, group in zip(bars, series, strict=True):
            assert bar["y"] == pytest.approx([item["share"] for item in group["values"]])
    else:
        for actual in (series, spec["data"]):
            assert [(t["name"], t["x"], t["y"]) for t in actual] == [
                (t["name"], t["x"], t["y"]) for t in traces
            ]
    assert adapter.render_chart_artifact_png(payload) is None


@pytest.mark.parametrize("kind", ["ranked_effects", "effect_vs_p"])
def test_comparison_workbook_data_requires_local_writer(kind):
    from metroliza.charts.hexafe_plotstats_adapter import build_chart_artifact
    from metroliza.exporting.export_group_comparison_writer import _build_group_comparison_chart_payload

    comparison = _build_group_comparison_chart_payload({"pairwise_rows": [
        {"Metric": "X", "Group A": "A", "Group B": "B", "effect size": -1., "adjusted p-value": 0.02},
        {"Metric": "Y", "Group A": "A", "Group B": "B", "effect size": 2., "adjusted p-value": 0.01},
    ]})
    assert len(comparison[kind]) == 2
    artifact = build_chart_artifact({"type": kind, **comparison}, target="excel_chart_data", include_plotly=False)
    assert artifact["excel_chart_data"] == {}
    assert artifact["diagnostics"] == [f"unsupported chart type: {kind}"]
