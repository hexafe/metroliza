"""CSV Summary analysis must use all selected rows or stop before publication."""

from pathlib import Path
import statistics

import pytest

from metroliza.industrial.industrial_analytics_state import ProductionChartSelection, ProductionMetricSelection
from metroliza.industrial.industrial_analytics_workflow import AnalyticsCancelled, run_tabular_file_analytics
from metroliza.tabular import tabular_analytics_service as tabular
from metroliza.tabular.tabular_typed_filter import prepare_tabular_typed_filter


@pytest.fixture
def selection(tmp_path, monkeypatch):
    source = tmp_path / "readings.csv"
    source.write_text("Line,Reading\nA,1\nB,2\nA,3\nB,4\nA,5\n", encoding="utf-8")
    monkeypatch.setattr(tabular, "TABULAR_SQLITE_CHUNK_ROWS", 2)
    return dict(
        input_file=str(source),
        output_dashboard_file=str(tmp_path / "dashboard.html"),
        metric_selection=(ProductionMetricSelection("reading"),),
        chart_selection=ProductionChartSelection(time_series=False, groupstats=False),
    )


def test_direct_import_exposes_chunk_progress_and_cancels(selection):
    messages = []
    with pytest.raises(AnalyticsCancelled):
        run_tabular_file_analytics(
            **selection, progress_callback=messages.append,
            cancel_check=lambda: any("Imported 2 rows" in message for message in messages),
        )
    assert not Path(selection["output_dashboard_file"]).exists()


@pytest.mark.parametrize("typed", [False, True])
def test_filtered_batches_cancel_before_analysis(selection, typed):
    loaded = tabular.load_tabular_analytics_file(selection["input_file"])
    try:
        filters = (
            {"tabular_typed_filter": prepare_tabular_typed_filter(loaded, 'Line = "A"')}
            if typed else {"tabular_column_filters": (tabular.TabularColumnFilter("line", selected_values=("A",)),)}
        )
        messages = []
        with pytest.raises(AnalyticsCancelled):
            run_tabular_file_analytics(
                **selection, **filters, tabular_load_result=loaded, progress_callback=messages.append,
                cancel_check=lambda: any("Read 2 selected rows" in message for message in messages),
            )
        assert not Path(selection["output_dashboard_file"]).exists()
        assert Path(loaded.sqlite_store.path).is_file()
    finally:
        tabular.cleanup_tabular_load_result(loaded)


def test_over_budget_selection_preserves_previous_outputs(selection, tmp_path, monkeypatch):
    monkeypatch.setattr(tabular, "TABULAR_ANALYSIS_MAX_ROWS", 4, raising=False)
    dashboard = Path(selection["output_dashboard_file"])
    workbook = tmp_path / "analysis.xlsx"
    for path in (dashboard, workbook):
        path.write_bytes(b"previous")
    with pytest.raises(ValueError, match="Filter"):
        run_tabular_file_analytics(**selection, output_workbook_file=str(workbook))
    assert dashboard.read_bytes() == workbook.read_bytes() == b"previous"


def _workbook_reading_summary(loaded, line=None):
    """Read the real filtered workbook projection, including the numeric shadow."""
    filters = () if line is None else (tabular.TabularColumnFilter("line", selected_values=(line,)),)
    frame = tabular.materialize_tabular_dataframe(loaded, column_filters=filters).dataframe
    if line is not None:
        assert frame["line"].unique().tolist() == [line]
    metric = ProductionMetricSelection("reading")
    row = tabular._metric_summary_dataframe(frame, (metric,)).iloc[0]
    return {
        "line": frame["line"].iloc[0] if line is not None else None,
        "metric": row["field_name"], "n": row["n"], "mean": row["mean"],
        "stddev": row["std"], "min": row["min"], "max": row["max"],
    }


def test_sqlite_summary_preserves_small_sample_spread_at_large_offset(tmp_path):
    source = tmp_path / "gauges.csv"
    values = [1_000_000_001.0, 1_000_000_002.0, 1_000_000_003.0]
    source.write_text("Line,Reading\n" + "".join(f"A,{v}\n" for v in values) + "B,5\n", encoding="utf-8")
    loaded = tabular.load_tabular_analytics_file(source)
    try:
        first, single = (_workbook_reading_summary(loaded, line) for line in ("A", "B"))
        assert first["min"] == min(values) and first["max"] == max(values)
        assert single["mean"] == 5
        assert first["line"] == "A" and first["n"] == 3
        assert first["mean"] == statistics.mean(values)
        assert first["stddev"] == statistics.stdev(values)
        assert single["n"] == 1 and single["stddev"] is None
    finally:
        tabular.cleanup_tabular_load_result(loaded)


def test_group_comparison_budget_stops_before_pairwise_work(selection, monkeypatch):
    from metroliza.industrial import industrial_analytics_workflow as workflow
    from metroliza.industrial.industrial_analytics_state import ProductionAggregationState

    monkeypatch.setattr(workflow, "TABULAR_MAX_GROUP_PAIRS", 0, raising=False)
    selection["chart_selection"] = ProductionChartSelection(groupstats=True)
    with pytest.raises(ValueError, match="group comparisons"):
        run_tabular_file_analytics(**selection, aggregation_state=ProductionAggregationState(group_fields=("line",)))
    assert not Path(selection["output_dashboard_file"]).exists()


@pytest.mark.parametrize("reader", [tabular.materialize_tabular_dataframe, tabular.materialize_tabular_rows])
@pytest.mark.parametrize(("budget", "limit"), [
    ("TABULAR_ANALYSIS_MAX_CELLS", 9),
    ("TABULAR_ANALYSIS_MAX_TEXT_BYTES", 4),
])
def test_projection_and_text_budgets_are_enforced(selection, monkeypatch, reader, budget, limit):
    loaded = tabular.load_tabular_analytics_file(selection["input_file"])
    try:
        monkeypatch.setattr(tabular, budget, limit, raising=False)
        with pytest.raises(ValueError, match="Filter"):
            reader(loaded, required_columns=("line", "reading"))
    finally:
        tabular.cleanup_tabular_load_result(loaded)


def test_sqlite_summary_bounds_returned_groups(selection, monkeypatch):
    loaded = tabular.load_tabular_analytics_file(selection["input_file"])
    try:
        monkeypatch.setattr(tabular, "TABULAR_ANALYSIS_MAX_ROWS", 1, raising=False)
        with pytest.raises(ValueError, match="Filter"):
            loaded.sqlite_store.aggregate_numeric_columns(("reading",), group_columns=("line",))
    finally:
        tabular.cleanup_tabular_load_result(loaded)


def test_metrics_sheet_uses_shared_sample_spread_for_tiny_values(tmp_path):
    from openpyxl import load_workbook

    source = tmp_path / "small.csv"
    source.write_text("Reading\n1e-200\n2e-200\n3e-200\n", encoding="utf-8")
    loaded = tabular.load_tabular_analytics_file(source)
    try:
        table = tabular.materialize_tabular_dataframe(loaded).dataframe
        assert table["reading"].tolist() == [1e-200, 2e-200, 3e-200]
        output = tmp_path / "tiny.xlsx"
        tabular.export_tabular_analytics_workbook(
            dataframe=table, metric_candidates=loaded.metric_candidates, output_file=output,
            chart_selection=ProductionChartSelection(time_series=False, histogram=False),
        )
        workbook = load_workbook(output, read_only=True)
        try:
            headers, data = list(workbook["Metrics"].values)
            assert data[headers.index("std")] == pytest.approx(statistics.stdev(table["reading"]), rel=1e-14, abs=0)
        finally:
            workbook.close()
    finally:
        tabular.cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("values", [
    [1e-200, 2e-200, 3e-200],
    [-1e200, 1e200],
    [1e308, 1e308],
    [1e200, 0.125, -1e200, 0.25],
    [0.1, 0.1, 0.1],
])
def test_sqlite_summary_matches_finite_sample_contract(tmp_path, values):
    source = tmp_path / "scales.csv"
    source.write_text("Reading\n" + "".join(f"{v}\n" for v in values) + "bad\ninf\n", encoding="utf-8")
    loaded = tabular.load_tabular_analytics_file(source, column_types={("Reading", 1): "number"})
    try:
        summary = _workbook_reading_summary(loaded)
        assert summary["n"] == len(values)
        assert summary["mean"] == statistics.mean(values)
        assert summary["stddev"] == pytest.approx(statistics.stdev(values), rel=1e-14, abs=0)
        assert (summary["min"], summary["max"]) == (min(values), max(values))
    finally:
        tabular.cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("limits", [(5.0, 15.0), (None, 15.0), (None, None)])
def test_filtered_excel_groupstats_match_shared_adapter_at_budget(tmp_path, monkeypatch, limits):
    from openpyxl import Workbook, load_workbook

    from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric
    from metroliza.industrial.industrial_analytics_state import ProductionAggregationState

    source = tmp_path / "readings.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Line", "Reading", "Include"])
    groups = {"A": [9, 10, 11, 10, 12, 9], "B": [10, 10, 11, 12, 13, 10]}
    for label, values in groups.items():
        for value in values:
            sheet.append([label, value, "yes"])
        sheet.append([label, 999, "no"])
    workbook.save(source)
    workbook.close()
    monkeypatch.setattr(tabular, "TABULAR_SQLITE_CHUNK_ROWS", 5)
    monkeypatch.setattr(tabular, "TABULAR_ANALYSIS_MAX_ROWS", 12)
    lsl, usl = limits
    metric = ProductionMetricSelection("reading", "Reading", lsl=lsl, usl=usl)
    specs = [{"lsl": lsl, "nominal": 10.0 if lsl else None, "usl": usl}] if usl else []
    expected = analyze_group_metric("Reading", groups, spec_records=specs)
    output = tmp_path / "report.xlsx"
    loaded = tabular.load_tabular_analytics_file(source)
    messages = []
    try:
        result = run_tabular_file_analytics(
            input_file=str(source), tabular_load_result=loaded, metric_selection=(metric,),
            output_dashboard_file=str(tmp_path / "report.html"), output_workbook_file=str(output),
            tabular_typed_filter=prepare_tabular_typed_filter(loaded, 'Include = "yes"'),
            aggregation_state=ProductionAggregationState(group_fields=("line",)),
            chart_selection=ProductionChartSelection(time_series=False, histogram=False, groupstats=True),
            progress_callback=messages.append,
        )
        assert (result.row_count, result.groupstats_metric_count) == (12, 1)
        for count in (5, 10, 12):
            assert any(f"Read {count} selected rows" in message for message in messages)
        assert all("ETA" in message for message in messages)
        exported = load_workbook(output, read_only=True)
        try:
            rows = exported["Groupstats"].values
            headers = next(rows)
            actual = [dict(zip(headers, row, strict=True)) for row in rows]
            descriptive = {row["group"]: row for row in actual if row["row_type"] == "descriptive"}
            assert set(descriptive) == set(groups)
            for reference in expected["descriptive_stats"]:
                for key in ("n", "mean", "std", "min", "max", "cp", "capability"):
                    value = descriptive[reference["group"]][key]
                    if reference[key] is None:
                        assert value is None
                    else:
                        assert value == pytest.approx(reference[key])
        finally:
            exported.close()
    finally:
        tabular.cleanup_tabular_load_result(loaded)


def test_real_batch_boundary_keeps_every_matching_row_and_reports_progress(tmp_path, monkeypatch):
    source = tmp_path / "long.csv"
    source.write_text("Line,Reading\n" + "".join(f"{i % 2},{i}\n" for i in range(10_002)), encoding="utf-8")
    loaded = tabular.load_tabular_analytics_file(source)
    events = []
    try:
        # A partial preview must never stand in for the selected population.
        assert len(loaded.row_table) == 5_000
        monkeypatch.setattr(tabular, "TABULAR_ANALYSIS_MAX_ROWS", 5_001)
        result = tabular.materialize_tabular_dataframe(
            loaded, column_filters=(tabular.TabularColumnFilter("line", selected_values=("1",)),),
            required_columns=("source_row_number", "reading"), progress_callback=events.append,
        )
        assert (result.input_row_count, result.output_row_count) == (10_002, 5_001)
        assert events == [
            {"stage": "counting"},
            {"stage": "selected", "rows_loaded": 4_096},
            {"stage": "selected", "rows_loaded": 5_001},
        ]
        assert result.dataframe["source_row_number"].tolist() == list(range(2, 10_003, 2))
        assert result.dataframe["reading"].tolist() == list(range(1, 10_002, 2))
    finally:
        tabular.cleanup_tabular_load_result(loaded)


def test_empty_and_unrepresentable_samples_never_report_zero_spread(tmp_path):
    source = tmp_path / "overflow.csv"
    source.write_text("Line,Reading\nA,1.7e308\nA,-1.7e308\nB,bad\nB,inf\n", encoding="utf-8")
    loaded = tabular.load_tabular_analytics_file(source, column_types={("Reading", 1): "number"})
    try:
        wide, empty = (_workbook_reading_summary(loaded, line) for line in ("A", "B"))
        assert (wide["n"], wide["mean"], wide["stddev"]) == (2, 0, None)
        assert empty == {"line": "B", "metric": "reading", "n": 0, "mean": None,
                         "stddev": None, "min": None, "max": None}
    finally:
        tabular.cleanup_tabular_load_result(loaded)
