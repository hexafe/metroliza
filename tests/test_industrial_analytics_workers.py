from __future__ import annotations

import pandas as pd
import pytest

try:
    from metroliza.industrial import industrial_workers
    from metroliza.shared.dashboard_interactivity import DashboardInteractivityOptions
    from metroliza.industrial.industrial_analytics_workflow import AnalyticsCancelled
    from metroliza.industrial.industrial_workers import IndustrialAnalyticsThread, TabularAnalyticsLoadThread
    from metroliza.tabular.tabular_analytics_service import (
        TabularAnalyticsLoadResult,
        TabularColumnFilter,
        TabularLoadCancelled,
    )
except ImportError as exc:  # pragma: no cover - environment/order dependent
    industrial_workers = None
    DashboardInteractivityOptions = None
    AnalyticsCancelled = None
    IndustrialAnalyticsThread = None
    TabularAnalyticsLoadThread = None
    TabularAnalyticsLoadResult = None
    TabularColumnFilter = None
    TabularLoadCancelled = None
    PYQT_IMPORT_ERROR = exc
else:
    PYQT_IMPORT_ERROR = None


def _skip_if_pyqt_unavailable() -> None:
    if PYQT_IMPORT_ERROR is not None:
        import pytest

        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")


def _capture_signal(signal, values: list[object]) -> None:
    if hasattr(signal, "connect"):
        signal.connect(values.append)
        return
    signal.emit = values.append


def test_industrial_analytics_thread_rejects_unknown_source_kind(tmp_path) -> None:
    _skip_if_pyqt_unavailable()
    import pytest

    with pytest.raises(ValueError, match="Unsupported analytics source kind"):
        IndustrialAnalyticsThread(
            source_kind="unknown",
            output_dashboard_file=str(tmp_path / "analytics.html"),
        )


def test_industrial_analytics_thread_emits_cancelled_for_cancelled_workflow(
    monkeypatch,
    tmp_path,
) -> None:
    _skip_if_pyqt_unavailable()

    def raise_cancelled(**kwargs):
        cancel_check = kwargs["cancel_check"]
        assert callable(cancel_check)
        raise AnalyticsCancelled("Analytics generation was canceled.")

    monkeypatch.setattr(industrial_workers, "run_production_cache_analytics", raise_cancelled)
    thread = IndustrialAnalyticsThread(
        source_kind="production_cache",
        db_file=str(tmp_path / "production.db"),
        output_dashboard_file=str(tmp_path / "analytics.html"),
    )
    cancelled_messages: list[str] = []
    errors: list[str] = []
    results: list[object] = []
    _capture_signal(thread.cancelled, cancelled_messages)
    _capture_signal(thread.error_occurred, errors)
    _capture_signal(thread.result_ready, results)

    thread.run()

    assert cancelled_messages == ["Analytics generation was canceled."]
    assert errors == []
    assert results == []


def test_industrial_analytics_thread_relays_workflow_status_updates(
    monkeypatch,
    tmp_path,
) -> None:
    _skip_if_pyqt_unavailable()

    result = object()

    def emit_progress(**kwargs):
        progress_callback = kwargs["progress_callback"]
        assert callable(progress_callback)
        progress_callback("Loading production data...\nReading cached rows (1/5)\nETA --")
        return result

    monkeypatch.setattr(industrial_workers, "run_production_cache_analytics", emit_progress)
    thread = IndustrialAnalyticsThread(
        source_kind="production_cache",
        db_file=str(tmp_path / "production.db"),
        output_dashboard_file=str(tmp_path / "analytics.html"),
    )
    labels: list[str] = []
    results: list[object] = []
    errors: list[str] = []
    _capture_signal(thread.update_label, labels)
    _capture_signal(thread.result_ready, results)
    _capture_signal(thread.error_occurred, errors)

    thread.run()

    assert labels == ["Loading production data...\nReading cached rows (1/5)\nETA --"]
    assert results == [result]
    assert errors == []


def test_industrial_analytics_thread_passes_tabular_grouping_to_workflow(
    monkeypatch,
    tmp_path,
) -> None:
    _skip_if_pyqt_unavailable()

    result = object()
    grouping_df = pd.DataFrame({"REPORT_ID": [1], "GROUP": ["POPULATION"]})
    tabular_load_result = TabularAnalyticsLoadResult(
        dataframe=pd.DataFrame({"length_mm": [10.0]}),
        metric_candidates=(),
    )
    captured = {}

    def run_tabular(**kwargs):
        captured.update(kwargs)
        return result

    monkeypatch.setattr(industrial_workers, "run_tabular_file_analytics", run_tabular)
    thread = IndustrialAnalyticsThread(
        source_kind="tabular_file",
        input_file=str(tmp_path / "table.csv"),
        output_dashboard_file=str(tmp_path / "analytics.html"),
        grouping_df=grouping_df,
        tabular_load_result=tabular_load_result,
        tabular_filter_columns=("tracecode",),
        tabular_filter_keys=(("TC-001",),),
        tabular_column_filters=(TabularColumnFilter("line", selected_values=("L1",)),),
        dashboard_detail_mode="full",
        dashboard_interactivity_options={
            "mode": "static",
            "sample_size": 5000,
            "populationLayerMode": "interactive",
        },
        sheet_name="Measurements",
        timestamp_column="time_stamp",
        reference_column="reference_id",
    )
    results: list[object] = []
    errors: list[str] = []
    _capture_signal(thread.result_ready, results)
    _capture_signal(thread.error_occurred, errors)

    thread.run()

    assert results == [result]
    assert errors == []
    assert captured["grouping_df"] is not grouping_df
    assert captured["grouping_df"].equals(grouping_df)
    assert captured["tabular_load_result"] is tabular_load_result
    assert captured["tabular_filter_columns"] == ("tracecode",)
    assert captured["tabular_filter_keys"] == (("TC-001",),)
    assert captured["tabular_column_filters"] == (TabularColumnFilter("line", selected_values=("L1",)),)
    assert captured["dashboard_detail_mode"] == "full"
    assert captured["dashboard_interactivity_options"] == DashboardInteractivityOptions(
        mode="static",
        sample_size=5000,
        population_layer_mode="interactive",
    )
    assert captured["sheet_name"] == "Measurements"
    assert captured["timestamp_column"] == "time_stamp"
    assert captured["reference_column"] == "reference_id"


def test_tabular_analytics_load_thread_passes_progress_and_cancel_hooks(
    monkeypatch,
    tmp_path,
) -> None:
    _skip_if_pyqt_unavailable()

    result = object()
    captured = {}

    def load_files(paths, **kwargs):
        captured["paths"] = paths
        captured.update(kwargs)
        kwargs["progress_callback"]({"stage": "chunk_loaded", "file_name": "table.csv", "rows_loaded": 42})
        assert callable(kwargs["cancel_check"])
        return result

    monkeypatch.setattr(industrial_workers, "load_tabular_analytics_files", load_files)
    thread = TabularAnalyticsLoadThread(
        input_file=str(tmp_path / "table.csv"),
        input_files=(str(tmp_path / "table.csv"),),
        timestamp_column="TimeStamp",
        reference_column="PART",
    )
    labels: list[str] = []
    results: list[object] = []
    errors: list[str] = []
    _capture_signal(thread.update_label, labels)
    _capture_signal(thread.result_ready, results)
    _capture_signal(thread.error_occurred, errors)

    thread.run()

    assert results == [result]
    assert errors == []
    assert captured["timestamp_column"] == "TimeStamp"
    assert captured["reference_column"] == "PART"
    assert any("42 rows loaded" in label for label in labels)


def test_tabular_analytics_load_thread_emits_cancelled_for_service_cancel(
    monkeypatch,
    tmp_path,
) -> None:
    _skip_if_pyqt_unavailable()

    def raise_cancelled(*args, **kwargs):
        raise TabularLoadCancelled("CSV/Excel loading was canceled.")

    monkeypatch.setattr(industrial_workers, "load_tabular_analytics_file", raise_cancelled)
    thread = TabularAnalyticsLoadThread(input_file=str(tmp_path / "table.csv"))
    cancelled: list[str] = []
    results: list[object] = []
    errors: list[str] = []
    _capture_signal(thread.cancelled, cancelled)
    _capture_signal(thread.result_ready, results)
    _capture_signal(thread.error_occurred, errors)

    thread.run()

    assert cancelled == ["CSV/Excel loading was canceled."]
    assert results == []
    assert errors == []


def test_tabular_worker_preserves_default_label_through_request_validation(monkeypatch, tmp_path):
    from metroliza.analytics.row_table import RowTable
    from metroliza.exporting.export_grouping_utils import set_default_group_label
    from metroliza.industrial.contracts import validate_industrial_analytics_request

    _skip_if_pyqt_unavailable()
    grouping = set_default_group_label(RowTable(rows=(), columns=("REPORT_ID", "GROUP")), "Rest")
    thread = IndustrialAnalyticsThread(
        source_kind="tabular_file", input_file=str(tmp_path / "source.csv"),
        output_dashboard_file=str(tmp_path / "dashboard.html"), grouping_df=grouping,
    )
    assert validate_industrial_analytics_request(thread.request).grouping_default_group_label == "Rest"
    calls, errors = [], []
    monkeypatch.setattr(industrial_workers, "run_tabular_file_analytics", lambda **kwargs: calls.append(kwargs))
    _capture_signal(thread.error_occurred, errors)
    thread.run()
    assert not errors
    assert calls[0]["grouping_default_group_label"] == "Rest"
    assert calls[0]["grouping_df"].default_group_label == "Rest"


def test_thread_hands_issued_grouping_to_workflow_without_revalidation(monkeypatch, tmp_path):
    from metroliza.industrial import contracts
    from metroliza.tabular.contracts import _GroupingSnapshotOwner
    owner = _GroupingSnapshotOwner()
    source = pd.DataFrame({'REPORT_ID': [1], 'GROUP': ['A']})
    values, snapshot = owner.capture(source)
    def unexpected(*args):
        raise AssertionError('issued grouping was revalidated')
    monkeypatch.setattr(contracts, 'validate_grouping_df', unexpected)
    captured = {}
    monkeypatch.setattr(industrial_workers, 'run_tabular_file_analytics',
                        lambda **kwargs: captured.update(kwargs))
    thread = IndustrialAnalyticsThread(
        source_kind='tabular_file', input_file='table.csv',
        output_dashboard_file=str(tmp_path / 'result.html'),
        grouping_df=values, _grouping_snapshot=snapshot,
    )
    source.loc[0, 'GROUP'] = 'changed'
    thread.run()
    assert captured['grouping_df'] is values
    assert captured['_grouping_snapshot'] is snapshot
    assert values[0].group == 'A'


@pytest.mark.parametrize("source_kind", ["tabular_file", "production_cache"])
def test_deferred_workflow_import_failure_emits_primary_error_without_retry(monkeypatch, tmp_path, source_kind):
    import builtins

    _skip_if_pyqt_unavailable()
    primary = ImportError("synthetic primary workflow import failure")
    secondary = ImportError("unexpected secondary workflow import retry")
    attempts = []
    original_import = builtins.__import__
    runner_name = f"run_{source_kind}_analytics"
    for name in (runner_name, "AnalyticsCancelled"):
        monkeypatch.delitem(vars(industrial_workers), name, raising=False)

    def fail_workflow_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "metroliza.industrial" and "industrial_analytics_workflow" in fromlist:
            attempts.append(name)
            raise primary if len(attempts) == 1 else secondary
        return original_import(name, globals, locals, fromlist, level)

    thread = IndustrialAnalyticsThread(
        source_kind=source_kind, input_file=str(tmp_path / "synthetic.csv"),
        db_file=str(tmp_path / "synthetic.db"), output_dashboard_file=str(tmp_path / "out.html"),
    )
    errors, cancelled, results = [], [], []
    _capture_signal(thread.error_occurred, errors)
    _capture_signal(thread.cancelled, cancelled)
    _capture_signal(thread.result_ready, results)
    monkeypatch.setattr(builtins, "__import__", fail_workflow_import)
    thread.run()
    assert errors == [str(primary)]
    assert len(attempts) == 1
    assert not cancelled and not results


def test_workflow_cancellation_class_is_resolved_after_runner_callback(monkeypatch, tmp_path):
    _skip_if_pyqt_unavailable()
    order = []

    class CustomCancellation(ImportError):
        pass

    def run_workflow(**kwargs):
        order.append("runner")
        monkeypatch.setattr(industrial_workers, "AnalyticsCancelled", CustomCancellation)
        raise CustomCancellation("synthetic custom cancellation")

    monkeypatch.setattr(industrial_workers, "run_tabular_file_analytics", run_workflow)
    thread = IndustrialAnalyticsThread(
        source_kind="tabular_file", input_file=str(tmp_path / "synthetic.csv"),
        output_dashboard_file=str(tmp_path / "out.html"),
    )
    errors, cancelled = [], []
    _capture_signal(thread.error_occurred, errors)
    _capture_signal(thread.cancelled, cancelled)
    thread.run()
    assert order == ["runner"]
    assert cancelled == ["synthetic custom cancellation"]
    assert not errors
