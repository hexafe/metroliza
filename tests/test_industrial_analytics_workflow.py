from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
    ReferenceCohortState,
)
import metroliza.industrial.industrial_analytics_workflow as workflow_module
from metroliza.industrial.industrial_analytics_workflow import (
    AnalyticsCancelled,
    default_dashboard_path,
    default_workbook_path,
    run_production_cache_analytics,
    run_tabular_file_analytics,
)
from metroliza.tabular.tabular_analytics_service import (
    TabularColumnFilter,
    build_tabular_file_grouping_dataframe,
    cleanup_tabular_load_result,
    load_tabular_analytics_file,
    load_tabular_analytics_files,
)
from metroliza.shared import safe_bugreport
from metroliza.shared.output_verification import OutputVerificationError
from metroliza.shared.safe_bugreport_context import TemporaryResourceSize
from tests.industrial_analytics_fixtures import seed_production_analytics_cache


def test_run_production_cache_analytics_writes_dashboard_and_workbook(tmp_path) -> None:
    db_path = str(tmp_path / "production_only.db")
    seed_production_analytics_cache(db_path)
    dashboard_file = tmp_path / "production_analytics.html"
    workbook_file = tmp_path / "production_analytics.xlsx"
    progress_messages: list[str] = []

    result = run_production_cache_analytics(
        db_file=db_path,
        output_dashboard_file=str(dashboard_file),
        output_workbook_file=str(workbook_file),
        metric_selection=(ProductionMetricSelection("cycle_time_s"),),
        aggregation_state=ProductionAggregationState(
            time_bucket="day",
            aggregation_methods=("mean",),
            group_fields=("line",),
        ),
        cohort_state=ReferenceCohortState.from_text("REF-100", mode="compare_rest"),
        chart_selection=ProductionChartSelection(
            time_series=True,
            histogram=True,
            violin=True,
            box=True,
            groupstats=True,
        ),
        separate_parameter_sheets=True,
        progress_callback=progress_messages.append,
    )

    assert Path(result.html_dashboard_path).exists()
    assert Path(result.workbook_path).exists()
    assert result.html_dashboard_html_bytes > 0
    assert result.html_dashboard_plotly_spec_count >= result.html_dashboard_embedded_plotly_spec_count
    assert result.html_dashboard_plotly_serialized_json_bytes >= (
        result.html_dashboard_embedded_plotly_serialized_json_bytes
    )
    assert result.html_dashboard_plotly_budget_status == "within_budget"
    assert result.row_count == 16
    assert result.metric_count == 1
    assert result.groupstats_metric_count == 1
    assert result.parameter_sheet_count == 1
    assert {"Production Data", "Aggregates", "Metrics", "Groupstats", "Diagnostics"}.issubset(
        result.workbook_sheet_names
    )
    assert "Charts" in result.workbook_sheet_names
    with zipfile.ZipFile(workbook_file) as workbook_zip:
        names = set(workbook_zip.namelist())
    assert any(name.startswith("xl/charts/chart") for name in names)
    assert any(name.startswith("xl/media/image") for name in names)
    production_columns = pd.read_excel(workbook_file, sheet_name="Production Data").columns
    assert "raw_record_json" not in production_columns
    assert progress_messages
    assert progress_messages[0].startswith("Loading production data...")
    assert any(message.startswith("Writing dashboard...") for message in progress_messages)
    assert progress_messages[-1].startswith("Analytics complete")
    assert all("ETA" in message for message in progress_messages)


def test_default_analytics_paths_add_collision_suffixes(tmp_path) -> None:
    source_file = tmp_path / "table.csv"
    source_file.write_text("x\n1\n", encoding="utf-8")
    (tmp_path / "table_analytics.html").write_text("old", encoding="utf-8")
    (tmp_path / "table_analytics_1.html").write_text("old", encoding="utf-8")
    (tmp_path / "table_analytics.xlsx").write_text("old", encoding="utf-8")

    assert default_dashboard_path(source_file) == str(tmp_path / "table_analytics_2.html")
    assert default_workbook_path(source_file) == str(tmp_path / "table_analytics_1.xlsx")


def test_workflow_import_defers_workbook_and_matplotlib_modules() -> None:
    project_root = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment["PYTHONPATH"] = "src:."
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "import metroliza.industrial.industrial_analytics_workflow; "
                "assert 'matplotlib' not in sys.modules; "
                "assert 'metroliza.industrial.industrial_analytics_workbook' not in sys.modules; "
                "assert 'metroliza.industrial.industrial_analytics_workbook_charts' "
                "not in sys.modules"
            ),
        ],
        cwd=project_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_internal_sqlite_tabular_load_is_cleaned_after_success(tmp_path, monkeypatch) -> None:
    input_file = tmp_path / "owned.csv"
    dashboard_file = tmp_path / "owned.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-07-11 08:00", periods=4, freq="h"),
            "Reference ID": ["R1", "R2", "R3", "R4"],
            "Length mm": [10.0, 10.1, 10.2, 10.3],
        }
    ).to_csv(input_file, index=False)
    owned_results = []
    original_loader = workflow_module.load_tabular_analytics_file

    def force_sqlite_loader(*args, **kwargs):
        loaded = original_loader(*args, **kwargs, force_sqlite=True)
        owned_results.append(loaded)
        return loaded

    monkeypatch.setattr(workflow_module, "load_tabular_analytics_file", force_sqlite_loader)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(histogram=False),
    )

    sqlite_path = Path(owned_results[0].sqlite_store.path)
    assert result.row_count == 4
    assert dashboard_file.exists()
    assert not sqlite_path.exists()


def test_internal_sqlite_tabular_load_is_cleaned_after_failure(tmp_path, monkeypatch) -> None:
    input_file = tmp_path / "owned_failure.csv"
    pd.DataFrame(
        {
            "Reference ID": ["R1", "R2"],
            "Length mm": [10.0, 10.1],
        }
    ).to_csv(input_file, index=False)
    owned_results = []
    original_loader = workflow_module.load_tabular_analytics_file

    def force_sqlite_loader(*args, **kwargs):
        loaded = original_loader(*args, **kwargs, force_sqlite=True)
        owned_results.append(loaded)
        return loaded

    def fail_materialization(*_args, **_kwargs):
        raise RuntimeError("materialization failed")

    monkeypatch.setattr(workflow_module, "load_tabular_analytics_file", force_sqlite_loader)
    monkeypatch.setattr(workflow_module, "materialize_tabular_dataframe", fail_materialization)

    with pytest.raises(RuntimeError, match="materialization failed"):
        run_tabular_file_analytics(
            input_file=str(input_file),
            output_dashboard_file=str(tmp_path / "failure.html"),
            metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
            chart_selection=ProductionChartSelection(histogram=False),
        )

    assert not Path(owned_results[0].sqlite_store.path).exists()


def test_groupstats_workflow_boundary_forwards_progress_and_cancel(monkeypatch) -> None:
    frame = pd.DataFrame({"length_mm": [1.0, 2.0], "GROUP": ["A", "B"]})
    metrics = (ProductionMetricSelection("length_mm", "Length"),)
    progress_messages: list[str] = []

    def never_cancel() -> bool:
        return False

    def fake_analyze(dataframe, metric_selection, **kwargs):
        assert dataframe is frame
        assert metric_selection == metrics
        assert kwargs["cancel_check"] is never_cancel
        kwargs["progress_callback"]("Analyzing metric 1/1: Length")
        return workflow_module.ProductionGroupstatsResult(metrics=({"metric": "Length"},))

    monkeypatch.setattr(workflow_module, "analyze_production_groupstats", fake_analyze)

    result = workflow_module._analyze_groupstats_if_enabled(
        frame,
        metrics,
        aggregation_state=ProductionAggregationState(group_fields=("GROUP",)),
        cohort_state=ReferenceCohortState(),
        chart_selection=ProductionChartSelection(groupstats=True),
        cancel_check=never_cancel,
        progress_callback=progress_messages.append,
        start_time=0.0,
        step=4,
        total_steps=5,
    )

    assert result.analyzed_metric_count == 1
    assert any("Analyzing metric 1/1: Length" in message for message in progress_messages)
    assert all("ETA" in message for message in progress_messages)


def test_groupstats_workflow_boundary_maps_groupstats_cancel(monkeypatch) -> None:
    frame = pd.DataFrame({"length_mm": [1.0, 2.0], "GROUP": ["A", "B"]})

    def fake_analyze(*_args, **_kwargs):
        raise workflow_module.ProductionGroupstatsCancelled("stop")

    monkeypatch.setattr(workflow_module, "analyze_production_groupstats", fake_analyze)

    with pytest.raises(AnalyticsCancelled):
        workflow_module._analyze_groupstats_if_enabled(
            frame,
            (ProductionMetricSelection("length_mm", "Length"),),
            aggregation_state=ProductionAggregationState(group_fields=("GROUP",)),
            cohort_state=ReferenceCohortState(),
            chart_selection=ProductionChartSelection(groupstats=True),
        )


def test_run_tabular_file_analytics_reuses_shared_dashboard_and_parameter_workbook(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    dashboard_file = tmp_path / "table_analytics.html"
    workbook_file = tmp_path / "table_analytics.xlsx"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=6, freq="12h"),
            "Reference ID": ["R1", "R1", "R2", "R2", "R3", "R3"],
            "Line": ["L1", "L1", "L2", "L2", "L1", "L2"],
            "Length mm": [10.0, 10.1, 10.2, 10.4, 10.3, 10.5],
            "Width mm": [5.0, 5.1, 5.2, 5.4, 5.3, 5.5],
        }
    ).to_csv(input_file, index=False)
    progress_messages: list[str] = []

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        output_workbook_file=str(workbook_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        aggregation_state=ProductionAggregationState(
            time_bucket="day",
            aggregation_methods=("mean",),
            group_fields=("line",),
        ),
        chart_selection=ProductionChartSelection(groupstats=True),
        separate_parameter_sheets=True,
        progress_callback=progress_messages.append,
    )

    assert Path(result.html_dashboard_path).exists()
    assert Path(result.workbook_path).exists()
    html_text = dashboard_file.read_text(encoding="utf-8")
    hero = html_text.split('<header class="hero"', 1)[1].split('</header>', 1)[0]
    run_notes = html_text.split('<details id="run-notes"', 1)[1].split('</details>', 1)[0]
    assert "<title>Metroliza CSV Summary Dashboard</title>" in html_text
    assert '<header class="hero" id="dashboard-start">' in html_text
    assert '<p class="eyebrow">Metroliza CSV Summary Dashboard</p>' in hero
    assert "<h1>table.csv</h1>" in hero
    assert '<section class="overview-grid">' in hero
    assert '<div class="metric-label">Rows rendered</div>' in hero
    assert 'Dashboard interactivity' not in hero
    assert 'Large group layers' not in hero
    assert '<li>Dashboard interactivity: All rows</li>' not in run_notes
    assert '<li>Dashboard interactivity: All rows; 24 MB dashboard size limit</li>' in run_notes
    assert '<li>Large group layers: Auto</li>' in run_notes
    assert "Metroliza CSV Summary Dashboard" in html_text
    assert "Cached production data dashboard" not in html_text
    assert result.source_kind == "tabular_file"
    assert result.html_dashboard_html_bytes > 0
    assert result.html_dashboard_plotly_budget_status == "within_budget"
    assert result.metric_count == 1
    assert result.groupstats_metric_count == 1
    assert result.parameter_sheet_count == 1
    assert "Length Mm" in result.workbook_sheet_names
    assert "Charts" in result.workbook_sheet_names
    with zipfile.ZipFile(workbook_file) as workbook_zip:
        names = set(workbook_zip.namelist())
    assert any(name.startswith("xl/charts/chart") for name in names)
    assert progress_messages
    assert progress_messages[0].startswith("Loading CSV/Excel data...")
    assert any(message.startswith("Writing dashboard...") for message in progress_messages)
    assert progress_messages[-1].startswith("Analytics complete")
    assert all("ETA" in message for message in progress_messages)


def test_run_tabular_file_analytics_preserves_groupstats_for_reference_cohort(tmp_path) -> None:
    input_file = tmp_path / "reference_cohort_table.csv"
    dashboard_file = tmp_path / "reference_cohort_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=8, freq="h"),
            "Reference ID": ["R1", "R1", "R1", "R1", "R2", "R2", "R3", "R3"],
            "Length mm": [10.0, 10.1, 10.2, 10.3, 10.8, 10.9, 11.0, 11.1],
        }
    ).to_csv(input_file, index=False)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        aggregation_state=ProductionAggregationState(
            time_bucket="none",
            aggregation_methods=("mean",),
        ),
        cohort_state=ReferenceCohortState.from_text("R1", mode="compare_rest"),
        chart_selection=ProductionChartSelection(groupstats=True),
        separate_parameter_sheets=False,
    )

    assert result.groupstats_metric_count == 1
    assert "Group comparison" in dashboard_file.read_text(encoding="utf-8")


def test_run_tabular_file_analytics_uses_loaded_snapshot_without_reloading(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "snapshot_table.csv"
    dashboard_file = tmp_path / "snapshot_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=3, freq="h"),
            "Reference ID": ["R1", "R2", "R3"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)

    def fail_reload(*args, **kwargs):
        raise AssertionError("loaded tabular analytics snapshot should be reused")

    monkeypatch.setattr(workflow_module, "load_tabular_analytics_file", fail_reload)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        tabular_load_result=loaded,
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True),
    )

    assert result.row_count == 3
    assert Path(result.html_dashboard_path).exists()


def test_mixed_sources_export_origin_rows_and_reject_a_stale_workbook(tmp_path, monkeypatch):
    csv_file = tmp_path / "batch.csv"
    excel = tmp_path / "batch.xlsx"
    columns = ["Time Stamp", "Length mm"]
    pd.DataFrame([["2026-05-10 08:00", 10], ["2026-05-10 09:00", 11]], columns=columns).to_csv(csv_file, index=False)
    with pd.ExcelWriter(excel) as writer:
        pd.DataFrame([["2026-05-11 08:00", 12], ["2026-05-11 09:00", 13]], columns=columns).to_excel(
            writer, sheet_name="Overview", index=False,
        )
        pd.DataFrame([["2026-05-11 08:00", 999]], columns=columns).to_excel(writer, sheet_name="Data", index=False)
    dashboard, workbook = tmp_path / "mixed.html", tmp_path / "mixed.xlsx"
    loaded = load_tabular_analytics_files((csv_file, excel))

    def fail_reload(*args, **kwargs):
        raise AssertionError("the mixed snapshot must be reused rather than reloading the first input")

    monkeypatch.setattr(workflow_module, "load_tabular_analytics_file", fail_reload)
    args = dict(
        input_file=str(csv_file), tabular_load_result=loaded,
        grouping_df=build_tabular_file_grouping_dataframe(source_snapshots=loaded.source_snapshots),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True, groupstats=True),
    )
    try:
        result = run_tabular_file_analytics(output_dashboard_file=str(dashboard),
                                            output_workbook_file=str(workbook), **args)
        assert result.row_count == 4 and result.groupstats_metric_count == 1
        assert dashboard.is_file() and workbook.is_file()
        assert "2 CSV/Excel files" in dashboard.read_text(encoding="utf-8")
        table = pd.read_excel(workbook, sheet_name="Table Data")
        assert table["source_file"].tolist() == ["batch.csv", "batch.csv", "batch.xlsx", "batch.xlsx"]
        assert table["source_sheet"].fillna("").tolist() == ["", "", "Overview", "Overview"]
        assert table["length_mm"].tolist() == [10, 11, 12, 13]
        assert table["GROUP"].tolist() == ["batch", "batch", "batch 2", "batch 2"]

        pd.DataFrame({"Length mm": [20, 21, 22]}).to_excel(excel, index=False)
        stale_dashboard = tmp_path / "stale.html"
        with pytest.raises(ValueError, match="Reload CSV/Excel data before export"):
            run_tabular_file_analytics(output_dashboard_file=str(stale_dashboard), **args)
        assert not stale_dashboard.exists()
    finally:
        cleanup_tabular_load_result(loaded)


def test_run_tabular_file_analytics_interactivity_auto_samples_dashboard_frame(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "detail_table.csv"
    dashboard_file = tmp_path / "detail_table_analytics.html"
    row_count = 5001
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="s"),
            "Reference ID": [f"R{index}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 100) * 0.01 for index in range(row_count)],
        }
    ).to_csv(input_file, index=False)
    captured_lengths: list[int] = []

    def capture_dashboard(**kwargs):
        captured_lengths.append(len(kwargs["frame"].index))
        return {
            "html_dashboard_path": str(dashboard_file),
            "html_dashboard_assets_path": str(tmp_path / "detail_table_analytics_assets"),
            "html_dashboard_chart_count": 1,
        }

    monkeypatch.setattr(workflow_module, "_write_dashboard", capture_dashboard)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True),
        dashboard_interactivity_options={"mode": "auto", "sample_size": 5000},
    )

    assert result.row_count == row_count
    assert captured_lengths == [5000]
    assert any(
        diagnostic.code == "tabular_dashboard_fast_sample"
        and diagnostic.context["input_row_count"] == row_count
        and diagnostic.context["dashboard_row_count"] == 5000
        for diagnostic in result.diagnostics
    )


def test_run_tabular_file_analytics_sampled_dashboard_renders_sampling_copy(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "sampled_dashboard_table.csv"
    dashboard_file = tmp_path / "sampled_dashboard_table_analytics.html"
    row_count = 5001
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="s"),
            "Reference ID": [f"R{index}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 100) * 0.01 for index in range(row_count)],
        }
    ).to_csv(input_file, index=False)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True),
        dashboard_interactivity_options={"mode": "auto", "sample_size": 5000},
    )

    sampling_note = (
        "Interactive dashboard charts use a reproducible random sample of 5,000 rows from 5,001; "
        "aggregate tables, group comparison, and workbook output use all selected rows."
    )
    html_text = dashboard_file.read_text(encoding="utf-8")
    hero = html_text.split('<header class="hero"', 1)[1].split('</header>', 1)[0]
    run_notes = html_text.split('<details id="run-notes"', 1)[1].split('</details>', 1)[0]

    assert result.row_count == row_count
    assert f'<li>{sampling_note}</li>' in run_notes
    assert any(
        diagnostic.code == "tabular_dashboard_fast_sample"
        and diagnostic.message == sampling_note
        and diagnostic.context["dashboard_interactivity_mode"] == "auto"
        for diagnostic in result.diagnostics
    )
    assert (
        '<div class="metric-label">Rows rendered</div><div class="metric-value">'
        '<span class="metric-value-line">5000</span></div>'
        in hero
    )
    assert (
        '<div class="metric-label">Source rows</div><div class="metric-value">'
        '<span class="metric-value-line">5001</span></div>'
        in hero
    )
    assert (
        '<li>Dashboard interactivity: Auto, 5,000 interactive random sample limit; '
        '24 MB dashboard size limit</li>'
        in run_notes
    )
    assert 'Dashboard interactivity' not in hero
    assert (
        '<div class="metric-label">Large group layers</div><div class="metric-value">'
        '<span class="metric-value-line">Static image in 1 chart(s)</span></div>'
        in hero
    )
    assert (
        "Interactive charts use a reproducible random sample of up to 5,000 rows; "
        "aggregate tables and group comparison use all selected rows."
        not in html_text
    )
    assert "<title>Metroliza CSV Summary Dashboard</title>" in html_text
    assert '<p class="eyebrow">Metroliza CSV Summary Dashboard</p>' in hero
    assert "<h1>sampled_dashboard_table.csv</h1>" in hero
    assert "Cached production data dashboard" not in html_text


def _embedded_dashboard_charts(html_text: str) -> list[dict[str, object]]:
    match = re.search(
        r'<script id="production-dashboard-charts" type="application/json">(.*?)</script>',
        html_text,
        re.DOTALL,
    )
    assert match is not None
    return json.loads(match.group(1))


def test_run_tabular_file_analytics_static_population_for_small_dataset_uses_all_rows(
    tmp_path,
) -> None:
    input_file = tmp_path / "population_table.csv"
    dashboard_file = tmp_path / "population_table_analytics.html"
    row_count = 5_000
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="s"),
            "Reference ID": [f"R{index}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 100) * 0.01 for index in range(row_count)],
        }
    ).to_csv(input_file, index=False)
    grouping_df = pd.DataFrame(
        {
            "REPORT_ID": list(range(1, row_count + 1)),
            "GROUP": ["POPULATION"] * row_count,
        }
    )

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        grouping_df=grouping_df,
        aggregation_state=ProductionAggregationState(
            time_bucket="none",
            aggregation_methods=("mean",),
            group_fields=("GROUP",),
        ),
        chart_selection=ProductionChartSelection(
            time_series=True,
            histogram=False,
            violin=False,
            box=False,
            groupstats=False,
        ),
        dashboard_interactivity_options={
            "mode": "sampled",
            "sample_size": 50_000,
            "population_layer_mode": "static",
        },
    )

    html_text = dashboard_file.read_text(encoding="utf-8")
    hero = html_text.split('<header class="hero"', 1)[1].split('</header>', 1)[0]
    run_notes = html_text.split('<details id="run-notes"', 1)[1].split('</details>', 1)[0]
    chart = _embedded_dashboard_charts(html_text)[0]
    spec = chart["plotly_spec"]

    assert result.row_count == row_count
    assert [trace["name"] for trace in spec["data"]] == ["POPULATION static layer"]
    assert spec["layout"]["images"][0]["metroliza_static_population_layer_label"] == "POPULATION"
    assert (
        '<li>Dashboard interactivity: Interactive random sample, all 5,000 rows rendered; '
        '24 MB dashboard size limit</li>'
        in run_notes
    )
    assert 'Dashboard interactivity' not in hero
    assert (
        '<div class="metric-label">Large group layers</div><div class="metric-value">'
        '<span class="metric-value-line">Static image in 1 chart(s)</span></div>'
        in hero
    )
    assert "Interactive charts use all selected rows; random sampling was not needed." not in html_text


def test_run_tabular_file_analytics_fast_detail_preserves_middle_population_group(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "grouped_detail_table.csv"
    dashboard_file = tmp_path / "grouped_detail_table_analytics.html"
    row_count = 12
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="h"),
            "Reference ID": [f"R{index}" for index in range(row_count)],
            "Length mm": [10.0 + index * 0.1 for index in range(row_count)],
        }
    ).to_csv(input_file, index=False)
    grouping_df = pd.DataFrame(
        {
            "REPORT_ID": list(range(1, row_count + 1)),
            "GROUP": ["A"] * 5 + ["POPULATION"] * 2 + ["B"] * 5,
        }
    )
    captured_frames: list[pd.DataFrame] = []
    monkeypatch.setattr(workflow_module, "TABULAR_FAST_DASHBOARD_ROW_LIMIT", 4)

    def capture_dashboard(**kwargs):
        captured_frames.append(kwargs["frame"].copy())
        return {
            "html_dashboard_path": str(dashboard_file),
            "html_dashboard_assets_path": str(tmp_path / "grouped_detail_table_analytics_assets"),
            "html_dashboard_chart_count": 1,
        }

    monkeypatch.setattr(workflow_module, "_write_dashboard", capture_dashboard)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        grouping_df=grouping_df,
        aggregation_state=ProductionAggregationState(time_bucket="none", aggregation_methods=("mean",)),
        chart_selection=ProductionChartSelection(violin=True, box=True, groupstats=False),
        dashboard_detail_mode="fast",
    )

    assert result.row_count == row_count
    assert captured_frames
    assert len(captured_frames[0].index) <= 4
    assert set(captured_frames[0]["GROUP"]) == {"A", "POPULATION", "B"}
    assert captured_frames[0].loc[captured_frames[0]["GROUP"] == "POPULATION", "length_mm"].notna().any()


def test_run_tabular_file_analytics_full_detail_uses_full_dashboard_frame(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "full_detail_table.csv"
    dashboard_file = tmp_path / "full_detail_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=6, freq="h"),
            "Reference ID": [f"R{index}" for index in range(6)],
            "Length mm": [10.0, 10.2, 10.4, 10.6, 10.8, 11.0],
        }
    ).to_csv(input_file, index=False)
    captured_lengths: list[int] = []
    monkeypatch.setattr(workflow_module, "TABULAR_FAST_DASHBOARD_ROW_LIMIT", 3)

    def capture_dashboard(**kwargs):
        captured_lengths.append(len(kwargs["frame"].index))
        return {
            "html_dashboard_path": str(dashboard_file),
            "html_dashboard_assets_path": str(tmp_path / "full_detail_table_analytics_assets"),
            "html_dashboard_chart_count": 1,
        }

    monkeypatch.setattr(workflow_module, "_write_dashboard", capture_dashboard)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True),
        dashboard_detail_mode="full",
    )

    assert result.row_count == 6
    assert captured_lengths == [6]
    assert not any(diagnostic.code == "tabular_dashboard_fast_sample" for diagnostic in result.diagnostics)


def test_run_tabular_file_analytics_sampled_interactivity_uses_sample_size(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "sampled_detail_table.csv"
    dashboard_file = tmp_path / "sampled_detail_table_analytics.html"
    row_count = 5001
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="s"),
            "Reference ID": [f"R{index}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 100) * 0.01 for index in range(row_count)],
        }
    ).to_csv(input_file, index=False)
    captured: dict[str, object] = {}

    def capture_dashboard(**kwargs):
        captured.update(kwargs)
        return {
            "html_dashboard_path": str(dashboard_file),
            "html_dashboard_assets_path": str(tmp_path / "sampled_detail_table_analytics_assets"),
            "html_dashboard_chart_count": 1,
        }

    monkeypatch.setattr(workflow_module, "_write_dashboard", capture_dashboard)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True),
        dashboard_detail_mode="full",
        dashboard_interactivity_options={"mode": "sampled", "sample_size": 5000},
    )

    assert result.row_count == row_count
    assert len(captured["frame"].index) == 5000
    assert captured["dashboard_interactivity_options"] == {
        "mode": "sampled",
        "sample_size": 5000,
        "population_layer_mode": "auto",
        "large_group_layer_mode": "auto",
        "large_group_static_threshold": 5000,
        "large_group_total_static_threshold": 50000,
        "size_limit_mode": "default",
        "size_limit_mb": 24,
    }
    assert any(
        diagnostic.code == "tabular_dashboard_fast_sample"
        and diagnostic.context["dashboard_interactivity_mode"] == "sampled"
        and diagnostic.context["sample_size"] == 5000
        for diagnostic in result.diagnostics
    )


def test_run_tabular_file_analytics_static_interactivity_uses_sample_size(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "static_detail_table.csv"
    dashboard_file = tmp_path / "static_detail_table_analytics.html"
    row_count = 5001
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="s"),
            "Reference ID": [f"R{index}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 100) * 0.01 for index in range(row_count)],
        }
    ).to_csv(input_file, index=False)
    captured: dict[str, object] = {}

    def capture_dashboard(**kwargs):
        captured.update(kwargs)
        return {
            "html_dashboard_path": str(dashboard_file),
            "html_dashboard_assets_path": str(tmp_path / "static_detail_table_analytics_assets"),
            "html_dashboard_chart_count": 1,
        }

    monkeypatch.setattr(workflow_module, "_write_dashboard", capture_dashboard)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        chart_selection=ProductionChartSelection(time_series=True),
        dashboard_detail_mode="full",
        dashboard_interactivity_options={"mode": "static", "sample_size": 5000},
    )

    assert result.row_count == row_count
    assert len(captured["frame"].index) == 5000
    assert captured["dashboard_interactivity_options"] == {
        "mode": "static",
        "sample_size": 5000,
        "population_layer_mode": "auto",
        "large_group_layer_mode": "auto",
        "large_group_static_threshold": 5000,
        "large_group_total_static_threshold": 50000,
        "size_limit_mode": "default",
        "size_limit_mb": 24,
    }
    assert any(
        diagnostic.code == "tabular_dashboard_fast_sample"
        and diagnostic.context["dashboard_interactivity_mode"] == "static"
        and diagnostic.context["sample_size"] == 5000
        for diagnostic in result.diagnostics
    )


def test_run_tabular_file_analytics_uses_sqlite_backed_loaded_snapshot(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "sqlite_snapshot_table.csv"
    dashboard_file = tmp_path / "sqlite_snapshot_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "Line": ["A", "B", "A", "B"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)

    def fail_reload(*args, **kwargs):
        raise AssertionError("sqlite-backed tabular analytics snapshot should be reused")

    monkeypatch.setattr(workflow_module, "load_tabular_analytics_file", fail_reload)
    try:
        result = run_tabular_file_analytics(
            input_file=str(input_file),
            output_dashboard_file=str(dashboard_file),
            tabular_load_result=loaded,
            metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
            tabular_column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
            chart_selection=ProductionChartSelection(time_series=True),
        )
    finally:
        cleanup_tabular_load_result(loaded)

    assert result.row_count == 2


def test_run_tabular_file_analytics_reports_sqlite_column_pruning_for_large_projection(
    tmp_path,
) -> None:
    input_file = tmp_path / "wide_large_table.csv"
    row_count = 25000
    dataframe = pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=row_count, freq="min"),
            "Reference ID": [f"R{index % 200}" for index in range(row_count)],
            "Line": [f"L{index % 8}" for index in range(row_count)],
            "Length mm": [10.0 + (index % 11) * 0.01 for index in range(row_count)],
            "Width mm": [5.0 + (index % 7) * 0.01 for index in range(row_count)],
            "Meta A": [f"A{index % 50}" for index in range(row_count)],
            "Meta B": [f"B{index % 30}" for index in range(row_count)],
            "Meta C": [f"C{index % 20}" for index in range(row_count)],
            "Meta D": [f"D{index % 10}" for index in range(row_count)],
            "Meta E": [f"E{index % 15}" for index in range(row_count)],
        }
    )
    dataframe.to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    try:
        result = run_tabular_file_analytics(
            input_file=str(input_file),
            output_dashboard_file=str(tmp_path / "wide_large_table_analytics.html"),
            tabular_load_result=loaded,
            metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
            chart_selection=ProductionChartSelection(time_series=True, groupstats=False),
            tabular_column_filters=(TabularColumnFilter("line", selected_values=("L1", "L2")),),
        )
    finally:
        cleanup_tabular_load_result(loaded)

    pruning_diagnostic = next(
        (item for item in result.diagnostics if item.code == "tabular_sqlite_column_pruning"),
        None,
    )
    assert pruning_diagnostic is not None
    assert pruning_diagnostic.context["projected_column_count"] < pruning_diagnostic.context[
        "available_column_count"
    ]
    assert "length_mm" in pruning_diagnostic.context["projected_columns"]
    assert "line" in pruning_diagnostic.context["projected_columns"]
    assert Path(result.html_dashboard_path).exists()


def test_run_tabular_file_analytics_prunes_columns_for_dashboard_only_path(
    tmp_path,
    monkeypatch,
) -> None:
    input_file = tmp_path / "projected_table.csv"
    dashboard_file = tmp_path / "projected_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "Line": ["A", "B", "A", "B"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
            "Unused Text": ["alpha", "beta", "gamma", "delta"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    captured_required_columns = []
    original_materialize = workflow_module.materialize_tabular_dataframe

    def capture_materialize(*args, **kwargs):
        captured_required_columns.append(tuple(kwargs.get("required_columns") or ()))
        return original_materialize(*args, **kwargs)

    monkeypatch.setattr(workflow_module, "materialize_tabular_dataframe", capture_materialize)
    try:
        result = run_tabular_file_analytics(
            input_file=str(input_file),
            output_dashboard_file=str(dashboard_file),
            tabular_load_result=loaded,
            metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
            tabular_column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
            chart_selection=ProductionChartSelection(time_series=True),
        )
    finally:
        cleanup_tabular_load_result(loaded)

    assert result.row_count == 2
    assert captured_required_columns
    assert "length_mm" in captured_required_columns[0]
    assert "line" in captured_required_columns[0]
    assert "unused_text" not in captured_required_columns[0]


def test_run_tabular_file_analytics_rejects_stale_loaded_snapshot(tmp_path) -> None:
    input_file = tmp_path / "stale_table.csv"
    dashboard_file = tmp_path / "stale_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=3, freq="h"),
            "Reference ID": ["R1", "R2", "R3"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file)
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "Reference ID": ["R1", "R2", "R3", "R4"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
        }
    ).to_csv(input_file, index=False)

    with pytest.raises(ValueError, match="Reload CSV/Excel data before export"):
        run_tabular_file_analytics(
            input_file=str(input_file),
            output_dashboard_file=str(dashboard_file),
            tabular_load_result=loaded,
            metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
            chart_selection=ProductionChartSelection(time_series=True),
        )

    assert not dashboard_file.exists()


def test_run_tabular_file_analytics_uses_manual_population_grouping(tmp_path) -> None:
    input_file = tmp_path / "table.csv"
    dashboard_file = tmp_path / "grouped_table_analytics.html"
    workbook_file = tmp_path / "grouped_table_analytics.xlsx"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=6, freq="12h"),
            "Reference ID": ["R1", "R1", "R2", "R2", "R3", "R3"],
            "Length mm": [10.0, 10.1, 10.2, 10.4, 10.3, 10.5],
        }
    ).to_csv(input_file, index=False)
    grouping_df = pd.DataFrame(
        {
            "REPORT_ID": [1, 2, 3, 4, 5, 6],
            "GROUP": ["Selected", "Selected", "POPULATION", "POPULATION", "POPULATION", ""],
        }
    )

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        output_workbook_file=str(workbook_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        grouping_df=grouping_df,
        aggregation_state=ProductionAggregationState(
            time_bucket="none",
            aggregation_methods=("mean",),
        ),
        chart_selection=ProductionChartSelection(groupstats=True),
        separate_parameter_sheets=False,
    )

    assert result.metric_count == 1
    assert result.groupstats_metric_count == 1
    table_data = pd.read_excel(workbook_file, sheet_name="Table Data")
    assert set(table_data["GROUP"]) == {"POPULATION", "Selected"}
    aggregates = pd.read_excel(workbook_file, sheet_name="Aggregates")
    assert set(aggregates["GROUP"]) == {"POPULATION", "Selected"}
    assert "tabular_grouping_applied" in {diagnostic.code for diagnostic in result.diagnostics}


def test_csv_grouping_outputs_describe_the_filtered_cohort_membership(tmp_path) -> None:
    from metroliza.tabular.contracts import _GroupingSnapshotOwner

    input_file = tmp_path / "table.csv"
    dashboard = tmp_path / "report.html"
    workbook = tmp_path / "report.xlsx"
    pd.DataFrame({
        "Reference ID": ["R1", "R2", "R1", "R1", "R2", "R1"],
        "Selection": ["Keep", "Keep", "Exclude", "Keep", "Exclude", "Keep"],
        "Length mm": [10, 20, 30, 40, 50, 60],
    }).to_csv(input_file, index=False)
    choices = pd.DataFrame({
        "REPORT_ID": [1, 2, 3, 4],
        "GROUP": ["Selected", "Outside cohort", "Outside filter", "Rest"],
    })
    choices.attrs["default_group_label"] = "Rest"
    owner = _GroupingSnapshotOwner()
    assignments, snapshot = owner.capture(choices)
    assert snapshot is not None and len(assignments) == 4

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard),
        output_workbook_file=str(workbook),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        grouping_df=assignments,
        _grouping_snapshot=snapshot,
        tabular_column_filters=(TabularColumnFilter("selection", selected_values=("Keep",)),),
        cohort_state=ReferenceCohortState.from_text("R1", mode="filter_selected"),
        chart_selection=ProductionChartSelection(
            time_series=False, histogram=False, violin=False, box=False, groupstats=False,
        ),
        separate_parameter_sheets=False,
    )

    assert result.row_count == 3
    table = pd.read_excel(workbook, sheet_name="Table Data")
    assert table["source_row_number"].tolist() == [1, 4, 6]
    assert table["GROUP"].tolist() == ["Selected", "Rest", "Rest"]
    assert table["length_mm"].tolist() == [10, 40, 60]
    diagnostic = next(item for item in result.diagnostics if item.code == "tabular_grouping_applied")
    assert diagnostic.context == {
        "group_count": 2,
        "custom_group_count": 1,
        "default_group": "Rest",
        "default_group_present": True,
        "selected_row_count": 3,
        "custom_group_row_count": 1,
        "default_group_row_count": 2,
    }
    summary = "Selected rows include 1 in custom groups and 2 in Rest (3 total)."
    diagnostics_sheet = pd.read_excel(workbook, sheet_name="Diagnostics")
    diagnostic_row = diagnostics_sheet.loc[diagnostics_sheet["code"] == diagnostic.code].iloc[0]
    assert diagnostic_row["message"] == diagnostic.message
    assert diagnostic_row["context"] == str(diagnostic.context)
    assert summary in diagnostic.message
    html = dashboard.read_text(encoding="utf-8")
    run_notes = html.split('id="run-notes"', 1)[1].split("</details>", 1)[0]
    assert summary in run_notes
    assert "Outside cohort" not in html and "Outside filter" not in html
    assert owner.snapshot is snapshot and snapshot.assignments is assignments


def test_run_tabular_file_analytics_applies_visual_row_filter_before_outputs(tmp_path) -> None:
    input_file = tmp_path / "filtered_table.csv"
    dashboard_file = tmp_path / "filtered_table_analytics.html"
    workbook_file = tmp_path / "filtered_table_analytics.xlsx"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
            "Line": ["L1", "L2", "L1", "L2"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
        }
    ).to_csv(input_file, index=False)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        output_workbook_file=str(workbook_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        tabular_filter_columns=("tracecode",),
        tabular_filter_keys=(("TC-001",), ("TC-003",)),
        aggregation_state=ProductionAggregationState(
            time_bucket="none",
            aggregation_methods=("mean",),
            group_fields=("line",),
        ),
        chart_selection=ProductionChartSelection(groupstats=False),
        separate_parameter_sheets=False,
    )

    table_data = pd.read_excel(workbook_file, sheet_name="Table Data")
    assert result.row_count == 2
    assert table_data["tracecode"].tolist() == ["TC-001", "TC-003"]
    assert "tabular_filters_applied" in {diagnostic.code for diagnostic in result.diagnostics}


def test_run_tabular_file_analytics_applies_column_scoped_row_filters(tmp_path) -> None:
    input_file = tmp_path / "column_filtered_table.csv"
    dashboard_file = tmp_path / "column_filtered_table_analytics.html"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=5, freq="D"),
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
            "Line": ["L1", "L2", "L1", "L1", "L2"],
            "Length mm": [10.0, 10.2, 10.4, 10.6, 10.8],
        }
    ).to_csv(input_file, index=False)

    result = run_tabular_file_analytics(
        input_file=str(input_file),
        output_dashboard_file=str(dashboard_file),
        metric_selection=(ProductionMetricSelection("length_mm", display_label="Length mm"),),
        tabular_column_filters=(
            TabularColumnFilter("line", selected_values=("L1",)),
            TabularColumnFilter(
                "time_stamp",
                date_mode="between",
                date_from="2026-05-11",
                date_to="2026-05-12",
            ),
        ),
        aggregation_state=ProductionAggregationState(time_bucket="none", aggregation_methods=("mean",)),
        chart_selection=ProductionChartSelection(groupstats=False),
    )

    assert result.row_count == 1
    assert "tabular_filters_applied" in {diagnostic.code for diagnostic in result.diagnostics}


def test_run_production_cache_analytics_cancel_removes_temp_outputs(tmp_path) -> None:
    db_path = str(tmp_path / "production_only.db")
    seed_production_analytics_cache(db_path)
    dashboard_file = tmp_path / "production_analytics.html"
    workbook_file = tmp_path / "production_analytics.xlsx"
    calls = {"count": 0}

    def cancel_after_dashboard_write() -> bool:
        calls["count"] += 1
        return calls["count"] >= 7

    with pytest.raises(AnalyticsCancelled):
        run_production_cache_analytics(
            db_file=db_path,
            output_dashboard_file=str(dashboard_file),
            output_workbook_file=str(workbook_file),
            metric_selection=(ProductionMetricSelection("cycle_time_s"),),
            chart_selection=ProductionChartSelection(time_series=True, histogram=False),
            cancel_check=cancel_after_dashboard_write,
        )

    assert not dashboard_file.exists()
    assert not workbook_file.exists()
    assert not list(tmp_path.glob(".metroliza-analytics-*.tmp.html"))
    assert not list(tmp_path.glob(".metroliza-analytics-*.tmp.xlsx"))


def test_grouping_snapshot_survives_load_recursion_with_same_rows(monkeypatch, tmp_path):
    from metroliza.industrial import contracts
    from metroliza.tabular.contracts import _GroupingSnapshotOwner
    input_file = tmp_path / 'table.csv'
    input_file.write_text('Length mm\n10\n20\n', encoding='utf-8')
    source = pd.DataFrame({'REPORT_ID': [1, 1], 'GROUP': ['A', 'B']})
    source.attrs['default_group_label'] = 'Rest'
    owner = _GroupingSnapshotOwner()
    values, snapshot = owner.capture(source)
    def unexpected(*args):
        raise AssertionError('immutable grouping was revalidated')
    monkeypatch.setattr(contracts, 'validate_grouping_df', unexpected)
    source.loc[:, 'GROUP'] = 'changed'
    workbook = tmp_path / 'result.xlsx'
    result = run_tabular_file_analytics(
        input_file=str(input_file), output_dashboard_file=str(tmp_path / 'result.html'),
        output_workbook_file=str(workbook),
        metric_selection=(ProductionMetricSelection('length_mm'),),
        chart_selection=ProductionChartSelection(time_series=False, histogram=False,
                                                violin=False, box=False, groupstats=False),
        grouping_df=values, _grouping_snapshot=snapshot,
    )
    assert result.row_count == 2
    assert result.metric_count == 1
    data = pd.read_excel(workbook, sheet_name='Table Data')
    assert list(data['GROUP']) == ['B', 'Rest']
    assert list(data['length_mm']) == [10, 20]
    assert Path(result.html_dashboard_path).stat().st_size > 0


@pytest.mark.parametrize("stage", ["manifest", "writer"])
def test_dashboard_cancellation_is_forwarded_and_translated(monkeypatch, tmp_path, stage):
    from metroliza.industrial.industrial_analytics_dashboard import DashboardCancelled
    entered = []
    def never_cancel():
        return False
    def build(**kwargs):
        assert kwargs["cancel_check"] is never_cancel
        entered.append("manifest")
        if stage == "manifest":
            raise DashboardCancelled("manifest stopped")
        return {}
    def write(*args, **kwargs):
        assert kwargs["cancel_check"] is never_cancel
        entered.append("writer")
        Path(args[1]).write_text("partial")
        raise DashboardCancelled("writer stopped")
    monkeypatch.setattr(workflow_module, "build_production_dashboard_manifest", build)
    monkeypatch.setattr(workflow_module, "write_production_dashboard", write)
    with pytest.raises(AnalyticsCancelled, match="stopped"):
        workflow_module._write_dashboard(
            frame=pd.DataFrame({"v": [1.]}), metrics=(),
            aggregation=ProductionAggregationState(), aggregated=None,
            groupstats=workflow_module.ProductionGroupstatsResult(),
            charts=ProductionChartSelection(), cohort=ReferenceCohortState(), diagnostics=(),
            output_dashboard_file=str(tmp_path / "result.html"),
            dashboard_title="Title", dashboard_subtitle="Subtitle", cancel_check=never_cancel)
    assert entered == (["manifest"] if stage == "manifest" else ["manifest", "writer"])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('stem', ['a' * 250, '測' * 83 + 'x'], ids=['ascii-bytes', 'unicode-bytes'])
@pytest.mark.parametrize('long_workbook', [False, True])
def test_long_analytics_outputs_use_bounded_owned_components(tmp_path, stem, long_workbook):
    source = tmp_path / 'table.csv'
    pd.DataFrame({'reference': ['A', 'A', 'B', 'B'], 'value': [10.0, 10.1, 10.2, 10.3]}).to_csv(source, index=False)
    dashboard = tmp_path / ('dashboard.html' if long_workbook else stem + '.html')
    workbook = tmp_path / (stem + '.xlsx' if long_workbook else 'report.xlsx')
    dashboard.write_bytes(b'previous complete dashboard')
    workbook.write_bytes(b'previous complete workbook')
    result = run_tabular_file_analytics(
        input_file=str(source), output_dashboard_file=str(dashboard), output_workbook_file=str(workbook),
        metric_selection=(ProductionMetricSelection('value'),),
        chart_selection=ProductionChartSelection(time_series=True, histogram=True, violin=False, box=False, groupstats=False),
    )
    assert Path(result.html_dashboard_path) == dashboard
    assert Path(result.workbook_path) == workbook
    assets = Path(result.html_dashboard_assets_path)
    assert assets == workflow_module._dashboard_assets_dir(dashboard)
    assert len(assets.name.encode()) <= 180
    content = dashboard.read_text(encoding='utf-8')
    assert 'table.csv' in content
    references = re.findall(r'(?:src|href)="([^"]+)"', content)
    for reference in references:
        if not reference or reference.startswith(('#', 'data:image/png;base64,')):
            continue
        assert not re.match(r'^[A-Za-z]+:', reference)
        assert (dashboard.parent / reference).is_file()
    with zipfile.ZipFile(workbook) as package:
        assert package.testzip() is None
    assert not list(tmp_path.glob('.metroliza-analytics-*.tmp.*'))


def _temporary_resources(trace):
    return [
        event.temporary_resource
        for event in trace.context_snapshot().events
        if event.temporary_resource is not None
    ]


def test_analytics_cancel_after_staged_html_preserves_existing_long_output(tmp_path, monkeypatch):
    trace = safe_bugreport.SafeBugReportRecorder()
    monkeypatch.setattr(safe_bugreport, "recorder", trace)
    source = tmp_path / 'table.csv'
    pd.DataFrame({'reference': ['A', 'A'], 'value': [10.0, 10.1]}).to_csv(source, index=False)
    target = tmp_path / ('h' * 250 + '.html')
    target.write_bytes(b'previous complete dashboard')
    with pytest.raises(AnalyticsCancelled):
        run_tabular_file_analytics(input_file=str(source), output_dashboard_file=str(target),
            metric_selection=(ProductionMetricSelection('value'),),
            chart_selection=ProductionChartSelection(time_series=False, histogram=False, violin=False, box=False, groupstats=False),
            cancel_check=lambda: bool(list(tmp_path.glob('.metroliza-analytics-*.tmp.html'))))
    assert target.read_bytes() == b'previous complete dashboard'
    assert not list(tmp_path.glob('.metroliza-analytics-*.tmp.*'))
    created, removed = _temporary_resources(trace)
    assert (created.phase.value, removed.phase.value) == ("created", "removed")
    assert created.resource_id == removed.resource_id
    assert removed.operation_id is None
    assert removed.size is TemporaryResourceSize.UNDER_1_MIB


@pytest.mark.parametrize(("failure", "phases", "size"), [
    ("before_write", (), None),
    ("empty_output", ("created", "removed"), TemporaryResourceSize.EMPTY),
    ("partial_output", ("created", "removed"), TemporaryResourceSize.UNDER_1_MIB),
    ("metadata_error", ("created", "removed"), TemporaryResourceSize.UNKNOWN),
    ("cleanup_error", ("created",), None),
])
def test_failed_analytics_records_only_observed_staging_lifecycle(
    tmp_path, monkeypatch, failure, phases, size,
):
    trace = safe_bugreport.SafeBugReportRecorder()
    monkeypatch.setattr(safe_bugreport, "recorder", trace)
    source = tmp_path / "source.csv"
    source.write_text("value\n10\n20\n", encoding="utf-8")
    target = tmp_path / "dashboard.html"
    target.write_bytes(b"previous complete dashboard")
    stage = None

    def write(_manifest, path, **_kwargs):
        nonlocal stage
        stage = path
        if failure == "empty_output":
            path.touch()
            return {"html_dashboard_path": str(path)}
        if failure != "before_write":
            path.write_bytes(b"synthetic partial output")
        raise RuntimeError("synthetic write failure")

    unlink = Path.unlink
    lstat = Path.lstat

    def fail_cleanup(path, *args, **kwargs):
        if path == stage:
            raise PermissionError("synthetic cleanup failure")
        return unlink(path, *args, **kwargs)

    def fail_metadata(path, *args, **kwargs):
        if path == stage:
            raise PermissionError("synthetic metadata failure")
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(workflow_module, "write_production_dashboard", write)
    if failure == "cleanup_error":
        monkeypatch.setattr(Path, "unlink", fail_cleanup)
    if failure == "metadata_error":
        monkeypatch.setattr(Path, "lstat", fail_metadata)

    error_type = {
        "empty_output": OutputVerificationError,
        "cleanup_error": PermissionError,
    }.get(failure, RuntimeError)
    with pytest.raises(error_type):
        run_tabular_file_analytics(
            input_file=str(source), output_dashboard_file=str(target),
            chart_selection=ProductionChartSelection(
                time_series=False, histogram=False, violin=False, box=False, groupstats=False,
            ),
        )

    assert stage is not None
    assert stage.exists() is (failure == "cleanup_error")
    assert target.read_bytes() == b"previous complete dashboard"
    resources = _temporary_resources(trace)
    assert tuple(item.phase.value for item in resources) == phases
    if resources:
        assert len({item.resource_id for item in resources}) == 1
        assert resources[-1].size is size


def test_analytics_diagnostic_recorder_failure_does_not_block_publication(tmp_path, monkeypatch):
    trace = safe_bugreport.SafeBugReportRecorder()
    monkeypatch.setattr(safe_bugreport, "recorder", trace)
    source = tmp_path / "source.csv"
    source.write_text("value\n10\n20\n", encoding="utf-8")
    target = tmp_path / "dashboard.html"
    target.write_bytes(b"previous complete dashboard")
    seen = []

    def fail_recording(resource):
        seen.append(resource.phase.value)
        raise RuntimeError("synthetic recorder failure")

    monkeypatch.setattr(trace, "record_temporary_resource", fail_recording)
    result = run_tabular_file_analytics(
        input_file=str(source), output_dashboard_file=str(target),
        chart_selection=ProductionChartSelection(
            time_series=False, histogram=False, violin=False, box=False, groupstats=False,
        ),
    )
    assert Path(result.html_dashboard_path) == target
    assert "Metroliza CSV Summary Dashboard" in target.read_text(encoding="utf-8")
    assert seen == ["created", "transferred"]
    assert not list(tmp_path.glob(".metroliza-analytics-*.tmp.*"))


@pytest.mark.parametrize("choice", ["copy", "replace"])
def test_tabular_publication_handles_late_dashboard_conflict_without_clobbering_workbook(tmp_path, monkeypatch, choice):
    from functools import partial
    from metroliza.industrial import tabular_output_publication as publication

    source = tmp_path / "table.csv"
    source.write_text("part,value\nA,10\nB,12\n", encoding="utf-8")
    dashboard, workbook = tmp_path / "report.html", tmp_path / "report.xlsx"
    dashboard.write_bytes(b"original dashboard")
    workbook.write_bytes(b"original workbook")
    files = publication.TabularOutputFiles(dashboard, workbook)
    sources = (source,)
    if choice == "copy":
        plan = publication.TabularOutputPublication(files.free_copy(sources), sources, copy_from=files)
    else:
        plan = publication.TabularOutputPublication(files, sources, replace_outputs=files.replacement_consents())
    late = plan.outputs.dashboard
    existing_assets = tmp_path / "report_assets"
    existing_assets.mkdir()
    (existing_assets / "retained").write_bytes(b"assets")
    real_publish = publication.publish_output
    hits = []

    def with_race(temporary, target, **kwargs):
        if target == late and not hits:
            hits.append(target)
            # Arrive after the staged workbook was published and before the HTML commit.
            assert plan.outputs.workbook.read_bytes().startswith(b"PK")
            late.write_bytes(b"other writer's dashboard")
        return real_publish(temporary, target, **kwargs)

    monkeypatch.setattr(publication, "publish_output", with_race)
    render = partial(run_tabular_file_analytics, input_file=str(source))
    if choice == "replace":
        with pytest.raises(FileExistsError, match="changed after confirmation"):
            publication.publish_tabular_analysis(render, plan, should_cancel=lambda: False)
        assert not list(tmp_path.glob("*generation-*"))
    else:
        result = publication.publish_tabular_analysis(render, plan, should_cancel=lambda: False)
        assert result.html_dashboard_path == str(tmp_path / "report (3).html")
        assert result.workbook_path == str(tmp_path / "report (3).xlsx")
        assert Path(result.workbook_path).read_bytes().startswith(b"PK")
        assert not plan.outputs.workbook.exists()
        assert dashboard.read_bytes() == b"original dashboard"
        assert list(tmp_path.glob("*generation-*")) == [Path(result.html_dashboard_assets_path)]
    assert hits == [late]
    assert late.read_bytes() == b"other writer's dashboard"
    assert workbook.read_bytes() == b"original workbook"
    assert (existing_assets / "retained").read_bytes() == b"assets"
    assert not list(tmp_path.glob(".mza-*"))
    assert not list(tmp_path.glob(".metroliza-previous-*"))


def test_tabular_publication_acquires_case_alias_sidecars_in_the_same_order(tmp_path, monkeypatch):
    from functools import partial

    from metroliza.charts import export_html_dashboard
    from metroliza.industrial import tabular_output_publication as publication

    source = tmp_path / "table.csv"
    source.write_text("part,value\nA,10\nB,12\n", encoding="utf-8")
    render = partial(run_tabular_file_analytics, input_file=str(source))
    expected = tuple(tmp_path.resolve() / name for name in (".a.html.publish.lock", ".b.xlsx.publish.lock"))
    acquired = []
    lock = export_html_dashboard._lock_dashboard_publication_file

    def observe_lock(handle, should_cancel):
        lock(handle, should_cancel)
        path = Path(handle.name)
        if path in expected:
            acquired.append(path)

    monkeypatch.setattr(export_html_dashboard, "_lock_dashboard_publication_file", observe_lock)
    for names in (("A.html", "b.xlsx"), ("a.html", "B.xlsx")):
        outputs = publication.TabularOutputFiles(*(tmp_path / name for name in names))
        plan = publication.TabularOutputPublication(outputs, (source,))
        acquired.clear()
        with pytest.raises(publication.OutputPublicationCanceled):
            # Stop after the acquisition sequence, before either family changes a final name.
            publication.publish_tabular_analysis(render, plan, should_cancel=lambda: len(acquired) == 2)
        assert tuple(acquired) == expected
    assert set(tmp_path.resolve().iterdir()) == {source.resolve(), *expected}


def test_tabular_publication_cancel_after_render_keeps_existing_output_family(tmp_path):
    from metroliza.industrial import tabular_output_publication as publication

    source = tmp_path / "table.csv"
    source.write_text("part,value\nA,10\nB,12\n", encoding="utf-8")
    dashboard, workbook = tmp_path / "report.html", tmp_path / "report.xlsx"
    dashboard.write_bytes(b"original dashboard")
    workbook.write_bytes(b"original workbook")
    files = publication.TabularOutputFiles(dashboard, workbook)
    plan = publication.TabularOutputPublication(files, (source,), replace_outputs=files.replacement_consents())
    completed = []

    def render(**kwargs):
        result = run_tabular_file_analytics(input_file=str(source), **kwargs)
        completed.append(Path(result.workbook_path).read_bytes())
        return result

    with pytest.raises(publication.OutputPublicationCanceled):
        publication.publish_tabular_analysis(render, plan, should_cancel=lambda: bool(completed))
    assert completed[0].startswith(b"PK")
    assert dashboard.read_bytes() == b"original dashboard"
    assert workbook.read_bytes() == b"original workbook"
    assert not list(tmp_path.glob("*generation-*"))
    assert not list(tmp_path.glob(".mza-*"))


def test_tabular_publication_html_copy_ignores_unrequested_workbook(tmp_path):
    from functools import partial
    from metroliza.industrial import tabular_output_publication as publication

    source = tmp_path / "table.csv"
    source.write_text("part,value\nA,10\nB,12\n", encoding="utf-8")
    dashboard = tmp_path / "report.html"
    dashboard.write_bytes(b"previous dashboard")
    occupied_workbook = tmp_path / "report (2).xlsx"
    occupied_workbook.write_bytes(b"existing workbook")
    files = publication.TabularOutputFiles(dashboard)
    sources = (source,)
    plan = publication.TabularOutputPublication(files.free_copy(sources), sources, copy_from=files)

    result = publication.publish_tabular_analysis(partial(run_tabular_file_analytics, input_file=str(source)),
                                                  plan, should_cancel=lambda: False)

    assert result.html_dashboard_path == str(tmp_path / "report (2).html")
    assert Path(result.html_dashboard_path).is_file() and Path(result.html_dashboard_assets_path).is_dir()
    assert result.workbook_path == ""
    assert dashboard.read_bytes() == b"previous dashboard"
    assert occupied_workbook.read_bytes() == b"existing workbook"
