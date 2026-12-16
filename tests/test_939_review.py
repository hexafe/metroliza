"""Issue #939 review regressions for pair preflight and workbook statistics."""

from contextlib import contextmanager
import math
import statistics

import pandas as pd
import pytest

from metroliza.industrial import industrial_analytics_service as service
from metroliza.industrial import industrial_analytics_workbook as industrial
from metroliza.industrial import industrial_analytics_workflow as workflow
from metroliza.industrial.industrial_analytics_state import (
    ProductionAggregationState,
    ProductionChartSelection,
    ProductionMetricSelection,
)
from metroliza.tabular import tabular_analytics_service as tabular


@pytest.fixture
def engine_calls(monkeypatch):
    calls = []

    def spy(name, grouped_values, **kwargs):
        calls.append((name, len(grouped_values)))
        return {}

    monkeypatch.setattr(service, "analyze_group_metric", spy)
    return calls


def test_default_pair_budget_counts_all_metrics_before_first_analysis(tmp_path, engine_calls):
    # C(141,2) + C(16,2) + C(5,2) = 9,870 + 120 + 10 = 10,000.
    assert workflow.TABULAR_MAX_GROUP_PAIRS == 10_000
    source = tmp_path / "pairs.csv"
    sizes = {"first": 141, "second": 16, "third": 5, "extra": 2}
    frame = pd.DataFrame({"line": [f"L{i}" for i in range(141)]})
    for field, count in sizes.items():
        frame[field] = [i if i < count else None for i in range(141)]
    frame.to_csv(source, index=False)
    metrics = tuple(ProductionMetricSelection(name, name) for name in sizes)
    options = dict(
        input_file=str(source), output_dashboard_file=str(tmp_path / "groups.html"),
        aggregation_state=ProductionAggregationState(group_fields=("line",)),
        chart_selection=ProductionChartSelection(time_series=False, histogram=False, groupstats=True),
    )
    result = workflow.run_tabular_file_analytics(**options, metric_selection=metrics[:3])
    assert result.groupstats_metric_count == 3
    assert engine_calls == list(sizes.items())[:3]
    engine_calls.clear()
    previous = (tmp_path / "groups.html").read_bytes()
    with pytest.raises(ValueError, match="10,000 group comparisons"):
        workflow.run_tabular_file_analytics(**options, metric_selection=metrics)
    assert engine_calls == []
    assert (tmp_path / "groups.html").read_bytes() == previous


def test_two_metrics_four_finite_groups_each_cost_twelve_pairs(engine_calls):
    frame = pd.DataFrame({
        "line": list("ABCDEFF"),
        "length": [1, 2, 3, 4, math.nan, math.inf, -math.inf],
        "width": [1, 2, math.inf, 4, 5, -math.inf, math.nan],
    })
    metrics = (ProductionMetricSelection("length"), ProductionMetricSelection("width"))
    service.analyze_production_groupstats(frame, metrics, group_fields=("line",), max_group_pairs=12)
    assert engine_calls == [("Length", 4), ("Width", 4)]
    engine_calls.clear()
    with pytest.raises(ValueError, match="11 group comparisons"):
        service.analyze_production_groupstats(frame, metrics, group_fields=("line",), max_group_pairs=11)
    assert engine_calls == []


def test_sqlite_benchmark_aggregate_stays_native(tmp_path, monkeypatch):
    source = tmp_path / "native.csv"
    source.write_text("Reading\n2\n4\n6\n", encoding="utf-8")
    loaded = tabular.load_tabular_analytics_file(source)
    original_scope = tabular.sqlite_connection_scope

    @contextmanager
    def native_only(*args, **kwargs):
        with original_scope(*args, **kwargs) as connection:
            class NativeOnly:
                execute = connection.execute

                def create_aggregate(self, *args):
                    pytest.fail("Benchmark aggregate registered a per-row Python callback")

            yield NativeOnly()

    try:
        monkeypatch.setattr(tabular, "sqlite_connection_scope", native_only)
        summary, = loaded.sqlite_store.aggregate_numeric_columns(("reading",))
        assert summary == {"metric": "reading", "n": 3, "mean": 4.0, "min": 2.0, "max": 6.0, "stddev": 2.0}
    finally:
        tabular.cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("values", [
    [1e-200, 2e-200, 3e-200],
    [1e200, 0.125, -1e200, 0.25],
    [math.inf, -math.inf, math.nan, 2.0, 3.0, 4.0],
    [1e308, 1e308],
    [1e16, 1e16 + 2.0],
    [0.1] * 5,
    [math.inf, -math.inf, math.nan],
    [1.0, math.nan],
])
def test_both_metrics_sheets_use_finite_sample_values(values):
    frame = pd.DataFrame({"reading": values})
    metric = ProductionMetricSelection("reading")
    finite = [v for v in values if math.isfinite(v)]
    for module in (tabular, industrial):
        row = module._metric_summary_dataframe(frame, (metric,)).iloc[0]
        assert row["n"] == len(finite)
        if finite:
            assert row["mean"] == pytest.approx(statistics.mean(finite), rel=1e-14, abs=0)
            assert row["min"] == min(finite)
            assert row["max"] == max(finite)
            assert math.isfinite(row["median"])
        else:
            assert all(pd.isna(row[key]) for key in ("mean", "median", "min", "max"))
        if len(finite) < 2:
            assert pd.isna(row["std"])
        else:
            assert row["std"] == pytest.approx(statistics.stdev(finite), rel=1e-14, abs=0)
