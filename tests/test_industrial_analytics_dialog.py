from __future__ import annotations

from pathlib import Path
import pytest

import sys
import time
import types

import pandas as pd

from metroliza.analytics.row_table import RowTable
from metroliza.ui.shortcuts import plain_text
from tests.industrial_analytics_fixtures import seed_production_analytics_cache
from modules.contracts import DashboardInteractivityOptions

try:
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent, QThread
    from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
    from modules.industrial_analytics_dialog import (
        build_analytics_completion_message,
        DashboardInteractivityOptionsDialog,
        DashboardPopulationLayerOptionsDialog,
        IndustrialAnalyticsDialog,
        MetricSelectionDialog,
        SOURCE_PRODUCTION_CACHE,
        SOURCE_TABULAR_FILE,
    )
    from modules.industrial_analytics_filter_dialog import IndustrialAnalyticsFilterDialog
    from modules.industrial_analytics_state import ProductionFilterState, ProductionMetricSelection
    from modules.industrial_workers import IndustrialAnalyticsThread
    from modules.tabular_analytics_service import (
        TabularColumnFilter,
        cleanup_tabular_load_result,
        load_tabular_analytics_file,
        load_tabular_analytics_files,
    )
except ImportError as exc:  # pragma: no cover - environment/order dependent
    build_analytics_completion_message = None
    QApplication = None
    cleanup_tabular_load_result = None
    DashboardInteractivityOptionsDialog = None
    DashboardPopulationLayerOptionsDialog = None
    QDialog = None
    QMessageBox = None
    QCoreApplication = None
    QEvent = None
    QThread = None
    sip = None
    IndustrialAnalyticsDialog = None
    IndustrialAnalyticsFilterDialog = None
    IndustrialAnalyticsThread = None
    load_tabular_analytics_files = None
    MetricSelectionDialog = None
    ProductionFilterState = None
    ProductionMetricSelection = None
    TabularColumnFilter = None
    SOURCE_PRODUCTION_CACHE = "production_cache"
    SOURCE_TABULAR_FILE = "tabular_file"
    PYQT_IMPORT_ERROR = exc
else:
    PYQT_IMPORT_ERROR = None

_APP = None
_WORKER_JOIN_MS = 5_000


def _app():
    if PYQT_IMPORT_ERROR is not None:
        import pytest

        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")
    global _APP
    _APP = QApplication.instance() or _APP or QApplication([])
    return _APP


def _dispose_dialog(dialog) -> None:
    """Cancel an actual running worker before bounded Qt owner disposal."""

    if dialog is None or sip.isdeleted(dialog):
        return
    for attribute in ("tabular_load_thread", "analytics_thread"):
        worker = getattr(dialog, attribute, None)
        if not isinstance(worker, QThread) or not worker.isRunning():
            continue
        cancel = getattr(worker, "cancel", None)
        assert callable(cancel), f"running {attribute} has no cancellation method"
        cancel()
        assert worker.wait(_WORKER_JOIN_MS), f"running {attribute} did not join"
    assert dialog.close(), "dialog rejected close after running workers joined"
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(dialog, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(dialog), "dialog C++ object remained after DeferredDelete"


def _wait_for_tabular_load(dialog, *, timeout_seconds: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    app = _app()
    while dialog.tabular_load_thread is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert dialog.tabular_load_thread is None


def test_production_analytics_dialog_loads_cached_metric_candidates(tmp_path) -> None:
    _app()
    db_path = str(tmp_path / "production_only.db")
    seed_production_analytics_cache(db_path)

    dialog = IndustrialAnalyticsDialog(db_file=db_path, source_kind=SOURCE_PRODUCTION_CACHE)
    try:
        dialog.load_metrics()

        metric_labels = [
            dialog.metrics_list.item(index).text()
            for index in range(dialog.metrics_list.count())
        ]
        group_values = [
            dialog.group_field_combo.itemData(index)
            for index in range(dialog.group_field_combo.count())
        ]
        assert "Cycle Time S" in metric_labels
        assert "line" in group_values
        assert not dialog.workbook_checkbox.isChecked()
        assert not dialog.workbook_button.isEnabled()
        assert not dialog.parameter_sheets_checkbox.isEnabled()
        assert dialog.start_button.isEnabled()
    finally:
        _dispose_dialog(dialog)


def test_reference_cohort_labels_describe_pasted_reference_action(tmp_path) -> None:
    _app()
    db_path = str(tmp_path / "production_only.db")
    seed_production_analytics_cache(db_path)

    dialog = IndustrialAnalyticsDialog(db_file=db_path, source_kind=SOURCE_PRODUCTION_CACHE)
    try:
        group_selected_index = dialog.reference_mode_combo.findData("group_selected")

        assert dialog.reference_mode_combo.itemText(group_selected_index) == "Group pasted references"
        assert "analysis-only cohort" in dialog.reference_mode_combo.toolTip()
        assert "comma, semicolon, space, or new line" in dialog.references_edit.placeholderText()
        assert "only this analytics run" in dialog.reference_mode_hint_label.text()
    finally:
        _dispose_dialog(dialog)


def test_production_analytics_dialog_passes_filter_state_to_worker(tmp_path) -> None:
    _app()
    db_path = str(tmp_path / "production_only.db")
    seed_production_analytics_cache(db_path)

    dialog = IndustrialAnalyticsDialog(db_file=db_path, source_kind=SOURCE_PRODUCTION_CACHE)
    try:
        dialog.filter_state = ProductionFilterState(references=("REF-100",), stations=("S1",))
        dialog.load_metrics()

        assert "Reference: REF-100" in dialog.filter_summary_label.text()
        thread = dialog.create_analytics_thread()
        assert thread.filter_state.references == ("REF-100",)
        assert thread.filter_state.stations == ("S1",)
    finally:
        _dispose_dialog(dialog)


def test_production_filter_dialog_builds_fixed_and_dynamic_filters() -> None:
    _app()
    dialog = IndustrialAnalyticsFilterDialog()
    try:
        dialog.source_profile_ids_field.setText("1, 2")
        dialog.time_start_field.setText("2026-05-10T00:00:00Z")
        dialog.time_end_field.setText("2026-05-11T00:00:00Z")
        dialog.text_fields["stations"].setText("S1; S2")
        dialog.text_fields["references"].setText("REF-100 REF-200")
        dialog.dynamic_filters_edit.setPlainText(
            "cycle_time_s gt 40\nfixture_text_code contains alpha\ncavity in 1,2"
        )

        state = dialog.current_state()

        assert state.source_profile_ids == (1, 2)
        assert state.time_start == "2026-05-10T00:00:00Z"
        assert state.time_end == "2026-05-11T00:00:00Z"
        assert state.stations == ("S1", "S2")
        assert state.references == ("REF-100", "REF-200")
        assert [dynamic_filter.field_name for dynamic_filter in state.dynamic_filters] == [
            "cycle_time_s",
            "fixture_text_code",
            "cavity",
        ]
        assert state.dynamic_filters[0].operator == "gt"
        assert state.dynamic_filters[2].values == ("1", "2")
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_loads_csv_metrics_and_group_columns(tmp_path) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "Reference ID": ["R1", "R1", "R2", "R2"],
            "Line": ["L1", "L2", "L1", "L2"],
            "Length mm": [10.0, 10.2, 10.1, 10.4],
            "Width mm": [5.0, 5.2, 5.1, 5.4],
        }
    ).to_csv(input_file, index=False)

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.output_dashboard_file = str(tmp_path / "table_analytics.html")
        dialog.output_workbook_file = str(tmp_path / "table_analytics.xlsx")
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)

        metric_labels = [
            dialog.metrics_list.item(index).text()
            for index in range(dialog.metrics_list.count())
        ]
        group_values = [
            dialog.group_field_combo.itemData(index)
            for index in range(dialog.group_field_combo.count())
        ]
        assert {"Length Mm", "Width Mm"}.issubset(metric_labels)
        assert "line" in group_values
        assert dialog.timestamp_column_combo.currentData() == "time_stamp"
        assert dialog.reference_column_combo.currentData() == "reference_id"
        source_status = dialog.tabular_source_status_label.text()
        assert not dialog.tabular_source_status_label.isHidden()
        assert "Detected source: 4 rows from table.csv" in source_status
        assert "2 metrics" in source_status
        assert "time column Time Stamp (time_stamp)" in source_status
        assert "part / ID column Reference ID (reference_id)" in source_status
        assert not dialog.workbook_checkbox.isChecked()
        assert not dialog.workbook_button.isEnabled()
        assert not dialog.parameter_sheets_checkbox.isEnabled()
        assert dialog.start_button.isEnabled()
        thread = dialog.create_analytics_thread()
        assert thread.output_workbook_file == ""
        assert thread.timestamp_column == "time_stamp"
        assert thread.reference_column == "reference_id"
    finally:
        _dispose_dialog(dialog)


def test_tabular_reload_with_ambiguous_csv_preserves_last_complete_analysis(tmp_path, monkeypatch):
    from pathlib import Path

    _app()
    source = tmp_path / "private-source.csv"
    source.write_text("Part;Length mm\nA;10.0\nB;10.2\n", encoding="utf-8")
    dashboard = tmp_path / "existing.html"
    dashboard.write_bytes(b"<html><body>Last complete analysis</body></html>")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, message: warnings.append(message))

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(source)
        dialog.output_dashboard_file = str(dashboard)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        previous_load = dialog.tabular_load_result
        store_path = Path(previous_load.sqlite_store.path)
        assert previous_load.row_table["length_mm"].tolist() == [10.0, 10.2]
        assert dialog.start_button.isEnabled()

        source.write_text("Part;Length mm\nA;1.234\nB;2.345\n", encoding="utf-8")
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)

        assert len(warnings) == 1
        assert "Ambiguous CSV number separators" in warnings[0]
        assert "Excel worksheet with numeric cells" in warnings[0]
        assert "private-source.csv" not in warnings[0] and "1.234" not in warnings[0]
        assert dialog.tabular_load_result is previous_load
        assert store_path.is_file()
        assert previous_load.row_table["length_mm"].tolist() == [10.0, 10.2]
        assert not dialog.start_button.isEnabled()
        assert dashboard.read_bytes() == b"<html><body>Last complete analysis</body></html>"
    finally:
        _dispose_dialog(dialog)
    assert not store_path.exists()


def test_tabular_load_thread_stop_joins_and_schedules_cleanup(tmp_path, monkeypatch) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)
    thread_type = IndustrialAnalyticsDialog.show_tabular_load_screen.__globals__[
        "TabularAnalyticsLoadThread"
    ]
    original_wait = thread_type.wait
    original_delete_later = thread_type.deleteLater
    wait_receipts = []
    delete_later_receipts = []

    def tracked_wait(thread, *args):
        completed = original_wait(thread, *args)
        wait_receipts.append((thread, completed, thread.isRunning()))
        return completed

    def tracked_delete_later(thread):
        delete_later_receipts.append(thread)
        return original_delete_later(thread)

    monkeypatch.setattr(thread_type, "wait", tracked_wait)
    monkeypatch.setattr(thread_type, "deleteLater", tracked_delete_later)

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.load_metrics()
        thread = dialog.tabular_load_thread
        assert thread is not None

        _wait_for_tabular_load(dialog)

        assert wait_receipts == [(thread, True, False)]
        assert delete_later_receipts == [thread]
        assert dialog.tabular_load_thread is None
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_uses_workbook_path_only_when_opted_in(tmp_path) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    workbook_file = tmp_path / "table_analytics.xlsx"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=4, freq="h"),
            "Reference ID": ["R1", "R1", "R2", "R2"],
            "Line": ["L1", "L2", "L1", "L2"],
            "Length mm": [10.0, 10.2, 10.1, 10.4],
        }
    ).to_csv(input_file, index=False)

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.output_dashboard_file = str(tmp_path / "table_analytics.html")
        dialog.output_workbook_file = str(workbook_file)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)

        disabled_thread = dialog.create_analytics_thread()
        assert disabled_thread.output_workbook_file == ""
        assert disabled_thread.separate_parameter_sheets is False

        dialog.workbook_checkbox.setChecked(True)
        dialog._sync_ui_state()

        assert dialog.workbook_button.isEnabled()
        assert dialog.parameter_sheets_checkbox.isEnabled()
        enabled_thread = dialog.create_analytics_thread()
        assert enabled_thread.output_workbook_file == str(workbook_file)
        assert enabled_thread.separate_parameter_sheets is True
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_uses_part_id_wording_and_hides_reference_cohort() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.references_edit.setPlainText("R1,R2; R3\nR4")

        assert dialog.reference_column_row_label.text() == "Part / ID column"
        assert dialog.reference_mode_combo.isHidden()
        assert dialog.references_edit.isHidden()
        assert dialog.reference_mode_hint_label.isHidden()
        assert dialog._cohort_state().references == ()
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_uses_full_dashboard_detail_without_selector() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        assert not hasattr(dialog, "dashboard_detail_mode_combo")
        request = dialog._build_analytics_request()

        assert request.dashboard_detail_mode == "full"
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_interactivity_controls_are_visible_and_in_request() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        assert dialog.advanced_options_container.isHidden()
        assert dialog.advanced_options_container.layout().indexOf(
            dialog.dashboard_interactivity_row_label
        ) >= 0
        assert not dialog.dashboard_interactivity_button.isHidden()
        assert (
            dialog.dashboard_interactivity_summary_label.text()
            == "Auto, 50,000 interactive random sample limit; 24 MB dashboard size limit"
        )
        assert not dialog.population_layer_button.isHidden()
        assert dialog.population_layer_summary_label.text() == "Auto"
        assert dialog.dashboard_interactivity_row_label.text() == "Dashboard interactivity"
        assert dialog.dashboard_visuals_button.parent() == dialog.advanced_options_container
        assert "chart interactivity" in dialog.dashboard_interactivity_button.toolTip()
        assert "random sample" in dialog.dashboard_interactivity_button.toolTip()

        dialog.dashboard_interactivity_options = DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="static",
            size_limit_mode="custom",
            size_limit_mb=128,
        )
        dialog._sync_dashboard_interactivity_controls()
        assert (
            dialog.dashboard_interactivity_summary_label.text()
            == "Interactive random sample, 75,000 interactive random sample limit; "
            "128 MB dashboard size limit"
        )
        dialog._sync_population_layer_controls()
        assert dialog.population_layer_summary_label.text() == "Static image"
        assert "random sampling limit" in dialog.dashboard_interactivity_summary_label.toolTip()
        request = dialog._build_analytics_request()

        assert request.dashboard_interactivity_options == DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="static",
            size_limit_mode="custom",
            size_limit_mb=128,
        )
        thread = dialog.create_analytics_thread()
        assert thread.dashboard_interactivity_options == DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="static",
            size_limit_mode="custom",
            size_limit_mb=128,
        )
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_advanced_section_hides_tuning_but_keeps_outputs_visible() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        assert dialog.input_file_field.accessibleName() == "CSV or Excel input file"
        assert dialog.dashboard_path_field.accessibleName() == "CSV Summary dashboard output path"
        assert dialog.workbook_path_field.accessibleName() == "CSV Summary workbook output path"
        assert plain_text(dialog.advanced_toggle_button.text()) == "Show advanced options"
        assert dialog.advanced_options_container.isHidden()
        assert dialog.time_series_checkbox.parent() == dialog.advanced_options_container
        assert dialog.groupstats_checkbox.parent() == dialog.advanced_options_container
        assert not dialog.advanced_options_container.isAncestorOf(dialog.workbook_path_field)
        assert dialog.dashboard_visuals_row_label.parent() == dialog.advanced_options_container

        request = dialog._build_analytics_request()

        assert request.chart_selection.time_series is True
        assert request.chart_selection.histogram is True
        assert request.chart_selection.violin is True
        assert request.chart_selection.box is True
        assert request.output_workbook_file == ""
        assert request.separate_parameter_sheets is False
        assert request.dashboard_interactivity_options == DashboardInteractivityOptions()

        dialog.advanced_toggle_button.setChecked(True)

        assert plain_text(dialog.advanced_toggle_button.text()) == "Hide advanced options"
        assert not dialog.advanced_options_container.isHidden()
    finally:
        _dispose_dialog(dialog)


def test_dashboard_interactivity_dialog_keeps_population_layer_separate() -> None:
    _app()
    dialog = DashboardInteractivityOptionsDialog(
        options=DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="interactive",
        )
    )
    try:
        assert not hasattr(dialog, "population_layer_combo")
        assert dialog.size_limit_combo.currentData() == "default"
        assert dialog.size_limit_spin.value() == 24

        assert dialog.interactivity_options() == DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="interactive",
        )

        dialog.size_limit_combo.setCurrentIndex(dialog.size_limit_combo.findData("unlimited"))
        assert not dialog.size_limit_spin.isEnabled()
        assert dialog.interactivity_options() == DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="interactive",
            size_limit_mode="unlimited",
            size_limit_mb=24,
        )
    finally:
        _dispose_dialog(dialog)


def test_population_layer_dialog_updates_only_population_layer_mode() -> None:
    _app()
    dialog = DashboardPopulationLayerOptionsDialog(
        options=DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="interactive",
        )
    )
    try:
        assert dialog.population_layer_combo.currentData() == "interactive"
        assert dialog.population_layer_combo.itemText(
            dialog.population_layer_combo.findData("static")
        ) == "Static image"
        assert dialog.population_layer_combo.itemText(
            dialog.population_layer_combo.findData("interactive")
        ) == "Interactive points"
        assert "large CSV Summary groups" in dialog.population_layer_combo.toolTip()

        dialog.population_layer_combo.setCurrentIndex(
            dialog.population_layer_combo.findData("static")
        )

        assert dialog.interactivity_options() == DashboardInteractivityOptions(
            mode="sampled",
            sample_size=75000,
            population_layer_mode="static",
        )
    finally:
        _dispose_dialog(dialog)


def test_production_analytics_dialog_hides_interactivity_controls() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_PRODUCTION_CACHE)
    try:
        assert dialog.dashboard_interactivity_row_label.isHidden()
        assert dialog.dashboard_interactivity_summary_label.isHidden()
        assert dialog.dashboard_interactivity_button.isHidden()
        assert dialog.population_layer_row_label.isHidden()
        assert dialog.population_layer_summary_label.isHidden()
        assert dialog.population_layer_button.isHidden()
    finally:
        _dispose_dialog(dialog)


def test_preloaded_industrial_cache_uses_csv_summary_without_file_controls() -> None:
    _app()

    class MetricCandidate:
        field_name = "length_mm"

        def to_selection(self):
            return ProductionMetricSelection("length_mm", display_label="Length mm")

    loaded = types.SimpleNamespace(
        dataframe=pd.DataFrame(
            {
                "source_row_number": [1],
                "source": ["Assembly MES"],
                "reference": ["REF-1"],
                "length_mm": [12.5],
            }
        ),
        metric_candidates=(MetricCandidate(),),
        column_mapping={
            "source_row_number": "source_row_number",
            "source": "source",
            "reference": "reference",
            "length_mm": "length_mm",
        },
        timestamp_column=None,
        reference_column="reference",
        source_files=("industrial.db",),
        sqlite_store=None,
        row_count=1,
        csv_config={"source": "industrial_cache", "storage": "sqlite"},
    )

    dialog = IndustrialAnalyticsDialog(
        db_file="industrial.db",
        source_kind=SOURCE_TABULAR_FILE,
        tabular_load_result=loaded,
        input_file="industrial.db",
        source_label_override="Industrial cache for CSV Summary: 1 row",
        presentation_mode="industrial_cache",
    )
    try:
        assert dialog.is_preloaded_tabular_source
        assert dialog.is_industrial_cache_presentation
        assert dialog.windowTitle() == "Industrial cache CSV Summary"
        assert dialog.source_label.text() == "Industrial cache for CSV Summary: 1 row"
        assert not dialog.database_row_label.isHidden()
        assert dialog.input_file_row_label.isHidden()
        assert dialog.browse_input_button.isHidden()
        assert dialog.sheet_name_row_label.isHidden()
        assert dialog.timestamp_column_row_label.isHidden()
        assert dialog.reference_column_row_label.isHidden()
        assert plain_text(dialog.filters_button.text()) == "Filter cached rows... [Ctrl+Shift+F]"
        assert not dialog.dashboard_interactivity_button.isHidden()
        assert not dialog.filters_button.isHidden()
        assert not dialog.edit_groups_button.isHidden()
        assert plain_text(dialog.load_metrics_button.text()) == "Refresh cached CSV Summary metrics [Ctrl+R]"
        assert not dialog.tabular_source_status_label.isHidden()
        assert "Detected source: 1 row from industrial.db" in dialog.tabular_source_status_label.text()
        assert "part / ID column reference" in dialog.tabular_source_status_label.text()
        assert dialog.start_button.isEnabled()
    finally:
        dialog.tabular_load_result = None
        _dispose_dialog(dialog)


def test_tabular_analytics_interactivity_button_launches_dialog(monkeypatch) -> None:
    _app()
    calls = {}

    class FakeDashboardInteractivityOptionsDialog:
        def __init__(self, parent=None, *, options=None):
            calls["parent"] = parent
            calls["options"] = options

        def exec(self):
            calls["exec_called"] = True
            return QDialog.DialogCode.Accepted

        def interactivity_options(self):
            return DashboardInteractivityOptions(mode="static", sample_size=50000)

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_dashboard_interactivity_options.__globals__,
        "DashboardInteractivityOptionsDialog",
        FakeDashboardInteractivityOptionsDialog,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.open_dashboard_interactivity_options()

        assert calls["parent"] is dialog
        assert calls["options"] == DashboardInteractivityOptions(mode="auto", sample_size=50000)
        assert calls["exec_called"] is True
        assert dialog.dashboard_interactivity_options == DashboardInteractivityOptions(
            mode="static",
            sample_size=50000,
        )
        assert (
            dialog.dashboard_interactivity_summary_label.text()
            == "Snapshots only; 24 MB dashboard size limit"
        )
        assert dialog.population_layer_summary_label.text() == "Auto"
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_population_layer_button_launches_dialog(monkeypatch) -> None:
    _app()
    calls = {}

    class FakeDashboardPopulationLayerOptionsDialog:
        def __init__(self, parent=None, *, options=None):
            calls["parent"] = parent
            calls["options"] = options

        def exec(self):
            calls["exec_called"] = True
            return QDialog.DialogCode.Accepted

        def interactivity_options(self):
            return DashboardInteractivityOptions(
                mode="auto",
                sample_size=50000,
                population_layer_mode="static",
            )

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_population_layer_options.__globals__,
        "DashboardPopulationLayerOptionsDialog",
        FakeDashboardPopulationLayerOptionsDialog,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.open_population_layer_options()

        assert calls["parent"] is dialog
        assert calls["options"] == DashboardInteractivityOptions(mode="auto", sample_size=50000)
        assert calls["exec_called"] is True
        assert dialog.dashboard_interactivity_options == DashboardInteractivityOptions(
            mode="auto",
            sample_size=50000,
            population_layer_mode="static",
        )
        assert dialog.dashboard_interactivity_summary_label.text() == (
            "Auto, 50,000 interactive random sample limit; 24 MB dashboard size limit"
        )
        assert dialog.population_layer_summary_label.text() == "Static image"
    finally:
        _dispose_dialog(dialog)


def test_large_tabular_dashboard_auto_mode_starts_without_interactivity_prompt(monkeypatch) -> None:
    _app()
    calls = {}

    class FakeDashboardInteractivityOptionsDialog:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError("Create analytics must not open the interactivity dialog")

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_dashboard_interactivity_options.__globals__,
        "DashboardInteractivityOptionsDialog",
        FakeDashboardInteractivityOptionsDialog,
    )
    monkeypatch.setattr(
        IndustrialAnalyticsDialog,
        "_tabular_filtered_row_count",
        lambda _self: 350000,
    )
    monkeypatch.setattr(
        IndustrialAnalyticsDialog,
        "show_loading_screen",
        lambda self: calls.setdefault("show_loading_screen", self),
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = "table.csv"
        dialog.output_dashboard_file = "table_analytics.html"
        dialog.tabular_load_result = types.SimpleNamespace(row_count=350000, sqlite_store=None)
        dialog.metric_candidates = (
            ProductionMetricSelection("length_mm", display_label="Length mm"),
        )
        dialog._populate_metrics()

        dialog.handle_start_button()

        assert calls["show_loading_screen"] is dialog
        assert dialog.dashboard_interactivity_options == DashboardInteractivityOptions()
    finally:
        dialog.tabular_load_result = None
        _dispose_dialog(dialog)


def test_analytics_dashboard_visuals_button_is_visible_for_production_and_tabular(monkeypatch) -> None:
    app = _app()
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.load_dashboard_visual_settings",
        lambda: {"preset": "auto"},
    )
    production_dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_PRODUCTION_CACHE)
    tabular_dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    dialogs = [production_dialog, tabular_dialog]
    try:
        for dialog in dialogs:
            dialog.show()
        app.processEvents()

        assert production_dialog.dashboard_visuals_button.isVisible()
        assert not tabular_dialog.dashboard_visuals_button.isVisible()
        tabular_dialog.advanced_toggle_button.setChecked(True)
        app.processEvents()
        assert tabular_dialog.dashboard_visuals_button.isVisible()

        for dialog in dialogs:
            assert dialog.dashboard_visuals_button.isVisible()
            assert dialog.dashboard_visuals_button.isEnabled()
            assert dialog.dashboard_visuals_button.text() == "Change..."
            assert dialog.dashboard_visuals_summary_label.text() == "Metroliza default"
            assert "Adjust dashboard style" in dialog.dashboard_visuals_button.toolTip()
    finally:
        for dialog in dialogs:
            _dispose_dialog(dialog)


def test_analytics_dashboard_visuals_button_launches_dialog(monkeypatch) -> None:
    _app()
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.load_dashboard_visual_settings",
        lambda: {"preset": "auto"},
    )
    calls = {}

    class FakeDashboardVisualOptionsDialog:
        def __init__(self, parent=None, *, settings=None, **_kwargs):
            calls["parent"] = parent
            calls["settings"] = settings

        def exec(self):
            calls["exec_called"] = True
            return QDialog.DialogCode.Accepted

        def visual_settings(self):
            return {"preset": "distinct"}

    monkeypatch.setitem(
        sys.modules,
        "modules.dashboard_visual_options_dialog",
        types.SimpleNamespace(DashboardVisualOptionsDialog=FakeDashboardVisualOptionsDialog),
    )
    monkeypatch.setitem(
        sys.modules,
        "metroliza.ui.dashboard_visual_options_dialog",
        types.SimpleNamespace(DashboardVisualOptionsDialog=FakeDashboardVisualOptionsDialog),
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        assert dialog.dashboard_visuals_button.isEnabled()

        dialog.open_dashboard_visual_options()

        assert calls["parent"] is dialog
        assert calls["settings"]["preset"] == "auto"
        assert calls["exec_called"] is True
        assert dialog.dashboard_visual_settings["preset"] == "distinct"
        assert dialog.dashboard_visuals_summary_label.text() == "Distinct groups"
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_auto_loads_metrics_after_file_selection(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=3, freq="h"),
            "Reference ID": ["R1", "R2", "R3"],
            "Length mm": [10.0, 10.2, 10.4],
            "Width mm": [5.0, 5.2, 5.4],
        }
    ).to_csv(input_file, index=False)
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
        lambda *_args, **_kwargs: ([str(input_file)], "CSV (*.csv)"),
    )
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QMessageBox.question",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("single-file CSV Summary load must not prompt for file groups")
        ),
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.select_input_file()
        _wait_for_tabular_load(dialog)

        assert dialog.input_file == str(input_file)
        assert dialog.metrics_list.count() == 2
        assert dialog.metrics_summary_label.text() == "2 of 2 metrics selected"
        assert dialog.choose_metrics_button.isEnabled()
        assert plain_text(dialog.load_metrics_button.text()) == "Reload CSV/Excel data and refresh metrics [Ctrl+R]"
        assert not dialog.filter_row_label.isHidden()
        assert not dialog.filter_summary_label.isHidden()
        assert not dialog.filters_button.isHidden()
        assert dialog.start_button.isEnabled()

        dialog.timestamp_column_combo.setCurrentIndex(0)

        assert dialog.metric_candidates == ()
        assert dialog.metrics_list.count() == 0
        assert plain_text(dialog.load_metrics_button.text()) == "Reload CSV/Excel data and refresh metrics [Ctrl+R]"
        assert dialog.filter_row_label.isHidden()
        assert dialog.filter_summary_label.isHidden()
        assert dialog.filters_button.isHidden()
        assert not dialog.start_button.isEnabled()
    finally:
        _dispose_dialog(dialog)


def test_reload_keeps_metric_selection_limits_and_identifies_moved_group_members(tmp_path) -> None:
    _app()
    source = tmp_path / "measurements.csv"
    columns = "Reference ID,Line,Length mm,Width mm\n"
    rows = ["R01,L1,10,2\n", "R02,L2,11,3\n", "R03,L1,12,4\n"]
    source.write_text(columns + "".join(rows))
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(source)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        dialog._apply_metric_selection((ProductionMetricSelection("length_mm"),))
        dialog.metric_spec_limits = {"length_mm": (9, 13), "width_mm": (None, 6)}
        dialog.group_field_combo.setCurrentIndex(dialog.group_field_combo.findData("line"))
        dialog.set_df_for_grouping(pd.DataFrame({"REPORT_ID": [2], "GROUP": ["Linia L2"]}))
        dialog.set_grouping_applied(True)

        dialog.handle_load_metrics_clicked()
        _wait_for_tabular_load(dialog)
        assert dialog.metrics_summary_label.text() == "1 of 2 metrics selected"
        assert dialog.group_field_combo.currentData() == "line"
        assert list(dialog.df_for_grouping["REPORT_ID"]) == [2]
        assert dialog.metric_spec_limits == {"length_mm": (9, 13), "width_mm": (None, 6)}
        assert "zachowano ustawienia" in dialog.readiness_label.text()

        source.write_text(columns + rows[1] + rows[0] + rows[2])
        dialog.handle_load_metrics_clicked()
        _wait_for_tabular_load(dialog)
        assert list(dialog.df_for_grouping["REPORT_ID"]) == [1]
        assert list(dialog.df_for_grouping["GROUP"]) == ["Linia L2"]

        # Drop the unused metric and grouping field. The reference and metric
        # value still identify the assigned row even after the schema changed.
        source.write_text("Reference ID,Length mm\nR02,11\nR01,10\nR03,12\n")
        dialog.handle_load_metrics_clicked()
        _wait_for_tabular_load(dialog)
        assert list(dialog.df_for_grouping["REPORT_ID"]) == [1]
        assert dialog.metrics_summary_label.text() == "1 of 1 metrics selected"
        assert "width_mm" in dialog.readiness_label.text() and "line" in dialog.readiness_label.text()
        assert dialog.metric_spec_limits == {"length_mm": (9, 13)}
    finally:
        _dispose_dialog(dialog)


def test_role_change_names_lost_metric_and_limit_before_applying(tmp_path, monkeypatch) -> None:
    _app()
    source = tmp_path / "measurements.csv"
    source.write_text("Reference ID,Length mm,Width mm\nR01,10,2\nR02,11,3\nR03,12,4\n")
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    prompts = []

    def answer(_parent, title, text, *_args):
        prompts.append((title, text))
        return answers.pop(0)

    monkeypatch.setattr(QMessageBox, "question", answer)
    try:
        dialog.input_file = str(source)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        dialog.metric_spec_limits = {"length_mm": (9, 13), "width_mm": (1, 6)}
        dialog.set_df_for_grouping(pd.DataFrame({"REPORT_ID": [2], "GROUP": ["Linia L2"]}))
        dialog.set_grouping_applied(True)

        def change_role():
            combo = dialog.reference_column_combo
            combo.setCurrentIndex(combo.findData("length_mm"))
            assert not dialog.start_button.isEnabled()
            dialog.handle_load_metrics_clicked()
            _wait_for_tabular_load(dialog)

        change_role()
        assert "Length Mm" in prompts[0][1] and "Limity" in prompts[0][1]
        assert dialog.reference_column_combo.currentData() == "reference_id"
        assert dialog.metric_spec_limits == {"length_mm": (9, 13), "width_mm": (1, 6)}

        change_role()
        assert dialog.reference_column_combo.currentData() == "length_mm"
        assert dialog.metric_spec_limits == {"width_mm": (1, 6)}
        assert [item.field_name for item in dialog._selected_metrics()] == ["width_mm"]
        assert list(dialog.df_for_grouping["REPORT_ID"]) == [2]
        assert not answers
    finally:
        _dispose_dialog(dialog)


def test_column_type_dialog_keyboard_preview_applies_native_conversion(tmp_path, monkeypatch) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from metroliza.ui.industrial_analytics_dialog import ColumnTypesDialog

    _app()
    source = tmp_path / "sample.csv"
    source.write_text("Batch code,Reading\n00123,3.4\n123,bad\n891,5.6\n")
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(source)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        assert dialog.column_types_button.isEnabled()

        def choose(picker):
            assert picker.columns.currentText() == "Batch code"
            QTest.keyClick(picker.kinds, Qt.Key.Key_Down)
            assert "00123 → 00123" in picker.examples.text()
            QTest.keyClick(picker.columns, Qt.Key.Key_Down)
            QTest.keyClick(picker.kinds, Qt.Key.Key_Down)
            QTest.keyClick(picker.kinds, Qt.Key.Key_Down)
            assert picker.kinds.currentData() == "number"
            assert "bad → brak poprawnej liczby" in picker.examples.text()
            assert picker.examples.text().endswith("— 1")
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(ColumnTypesDialog, "exec", choose)
        dialog.open_column_types()
        _wait_for_tabular_load(dialog)
        assert dialog.tabular_load_result.column_types == {("Batch code", 1): "text", ("Reading", 1): "number"}
        assert [item.field_name for item in dialog.metric_candidates] == ["reading"]
        assert "1 wartości bez poprawnej liczby" in dialog.readiness_label.text()
    finally:
        _dispose_dialog(dialog)


def test_tabular_group_rule_is_visible_and_in_the_recipe_request(tmp_path) -> None:
    _app()
    source = tmp_path / "measurements.csv"
    source.write_text("Line,Reading\nA,2\nB,3\nB,4\n")
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(source)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        assert not dialog.group_field_combo.isHidden()
        index = dialog.group_field_combo.findData("line")
        assert index > 0 and dialog.group_field_combo.isEnabled()
        dialog.group_field_combo.setCurrentIndex(index)
        dialog.group_field_combo.activated.emit(index)
        assert dialog.grouping_summary_label.text() == "Grupy według kolumny Line"
        assert not dialog.edit_groups_button.isEnabled()
        request = dialog._build_analytics_request(require_runnable=True)
        assert request.aggregation_state.group_fields == ("line",)
        assert request.grouping_df is None
        assert dialog.groupstats_checkbox.isEnabled()
    finally:
        _dispose_dialog(dialog)


def test_analysis_receipt_uses_source_stamp_captured_before_work_started(tmp_path) -> None:
    from metroliza.app.analysis_history import capture_source_stamp

    _app()
    source = tmp_path / "table.csv"
    source.write_text("Measurement\n3\n4\n")
    output = tmp_path / "dashboard.html"
    output.write_text("<html><body>dashboard</body></html>")
    assets = tmp_path / "dashboard_assets.generation-native"
    assets.mkdir()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(source)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        request = dialog._build_analytics_request(require_runnable=True)
        dialog._capture_analysis_source(request)
        original = capture_source_stamp(source)
        source.write_text("Measurement\n30000\n40000\n")

        receipts = []
        dialog.analysis_completed.connect(receipts.append)
        dialog.analytics_thread = types.SimpleNamespace(request=request)
        try:
            dialog._emit_analysis_completion((output,), assets)
        finally:
            dialog.analytics_thread = None
        assert receipts[0]["source_stamp"] == original
        assert receipts[0]["source_stamp"] != capture_source_stamp(source)
        assert receipts[0]["artifacts"] == [str(output)]
        assert receipts[0]["assets"] == [str(assets)]
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_loads_multiple_csv_files(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    first_file = tmp_path / "line_a.csv"
    second_file = tmp_path / "line_b.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=2, freq="h"),
            "Line": ["A", "B"],
            "Length mm": [10.0, 10.2],
        }
    ).to_csv(first_file, index=False)
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-11 08:00", periods=2, freq="h"),
            "Line": ["A", "B"],
            "Length mm": [10.4, 10.6],
        }
    ).to_csv(second_file, index=False)
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
        lambda *_args, **_kwargs: ([str(first_file), str(second_file)], "CSV (*.csv)"),
    )
    question_calls = []
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QMessageBox.question",
        lambda *args, **_kwargs: question_calls.append(args)
        or QMessageBox.StandardButton.Yes,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.select_input_file()
        _wait_for_tabular_load(dialog)

        assert dialog.input_file == str(first_file)
        assert dialog.input_files == (str(first_file), str(second_file))
        assert dialog.tabular_load_result.storage_mode == "sqlite"
        assert dialog.source_label.text() == "2 CSV files: 4 rows"
        assert "Detected source: 4 rows from 2 CSV files" in dialog.tabular_source_status_label.text()
        assert "large-file row store" in dialog.tabular_source_status_label.text()
        assert dialog.filter_summary_label.text() == "All rows (4)"
        assert dialog.sheet_name_combo.itemText(0) == "CSV files"
        assert not dialog.sheet_name_combo.isEnabled()
        assert dialog.metrics_list.count() == 1
        assert dialog.input_file_field.text().startswith("2 CSV files:")
        assert question_calls
        assert "line_a" in question_calls[0][2]
        assert "line_b" in question_calls[0][2]
        assert dialog.grouping_applied is True
        assert set(dialog.df_for_grouping["GROUP"]) == {"line_a", "line_b"}
        assert dialog.grouping_summary_label.text() == "Groups: 2 custom"
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_can_decline_multi_file_auto_groups(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    first_file = tmp_path / "dataset1.csv"
    second_file = tmp_path / "supplier1.csv"
    for path, offset in ((first_file, 0), (second_file, 2)):
        pd.DataFrame(
            {
                "Time Stamp": pd.date_range("2026-05-10 08:00", periods=2, freq="h"),
                "Length mm": [10.0 + offset, 10.2 + offset],
            }
        ).to_csv(path, index=False)
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
        lambda *_args, **_kwargs: ([str(first_file), str(second_file)], "CSV (*.csv)"),
    )
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QMessageBox.question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.select_input_file()
        _wait_for_tabular_load(dialog)

        assert dialog.input_files == (str(first_file), str(second_file))
        assert dialog.grouping_applied is False
        assert dialog.df_for_grouping is None
        assert dialog.grouping_summary_label.text() == "Groups: not applied"
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_loads_mixed_files_using_first_sheet_and_auto_groups(
    tmp_path,
    monkeypatch,
    qapplication_session,
) -> None:
    csv_file = tmp_path / "dataset.csv"
    excel_file = tmp_path / "dataset.xlsx"
    pd.DataFrame({"TraceCode": ["A", "B"], "Length mm": [10.0, 10.2]}).to_csv(csv_file, index=False)
    with pd.ExcelWriter(excel_file) as writer:
        pd.DataFrame({"Length mm": [10.4, 10.6]}).to_excel(writer, sheet_name="Overview", index=False)
        pd.DataFrame({"Length mm": [99, 100]}).to_excel(writer, sheet_name="Data", index=False)
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
        lambda *_args, **_kwargs: ([str(csv_file), str(excel_file)], "All files (*)"),
    )
    prompts = []
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QMessageBox.question",
        lambda *_args, **_kwargs: prompts.append(_args[2]) or QMessageBox.StandardButton.Yes,
    )
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.select_input_file()
        _wait_for_tabular_load(dialog)
        assert dialog.input_files == (str(csv_file), str(excel_file))
        assert dialog.source_label.text() == "2 CSV/Excel files: 4 rows"
        assert dialog.input_file_field.text() == "2 CSV/Excel files: dataset.csv, dataset.xlsx"
        assert "first sheet of each workbook" in prompts[0]
        assert dialog.sheet_name_combo.currentText() == "First sheet of each workbook"
        assert not dialog.sheet_name_combo.isEnabled() and dialog._selected_sheet_name() is None
        assert dialog.tabular_load_result.source_snapshots[1].sheet_name == "Overview"
        assert dialog.tabular_load_result.dataframe["length_mm"].tolist() == pytest.approx([10, 10.2, 10.4, 10.6])
        assert dialog.grouping_applied and dialog.df_for_grouping["GROUP"].tolist() == [
            "dataset", "dataset", "dataset 2", "dataset 2",
        ]

        old_store = Path(dialog.tabular_load_result.sqlite_store.path)
        dialog.set_df_for_grouping(pd.DataFrame({"REPORT_ID": [4], "GROUP": ["Old worksheet group"]}))
        dialog.set_grouping_applied(True)
        with pd.ExcelWriter(excel_file) as writer:
            pd.DataFrame({"Length mm": [10.4, 10.6]}).to_excel(writer, sheet_name="Data", index=False)
            pd.DataFrame({"Length mm": [99, 100]}).to_excel(writer, sheet_name="Overview", index=False)
        dialog.handle_load_metrics_clicked()
        _wait_for_tabular_load(dialog)
        assert dialog.tabular_load_result.source_snapshots[1].sheet_name == "Data"
        assert not old_store.exists()
        assert dialog.df_for_grouping["GROUP"].tolist() == ["dataset", "dataset", "dataset 2", "dataset 2"]
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_rejects_unsupported_selection_without_discarding_loaded_data(
    tmp_path, monkeypatch, qapplication_session,
) -> None:
    csv_file = tmp_path / "dataset.csv"
    second = tmp_path / "another.csv"
    unsupported = tmp_path / "readme.txt"
    for path in (csv_file, second, unsupported):
        path.write_text("Length mm\n10\n12\n", encoding="utf-8")
    selections = iter(((csv_file, second), (csv_file, unsupported)))
    prompts, warnings = [], []
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
        lambda *_args, **_kwargs: (list(map(str, next(selections))), "All files (*)"),
    )
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QMessageBox.question",
        lambda *_args, **_kwargs: prompts.append(_args[2]) or QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QMessageBox.warning",
        lambda *_args, **_kwargs: warnings.append(_args[2]),
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.select_input_file()
        _wait_for_tabular_load(dialog)
        loaded = dialog.tabular_load_result
        previous_groups = dialog.df_for_grouping
        dialog.select_input_file()

        assert dialog.input_files == (str(csv_file), str(second))
        assert dialog.input_file == str(csv_file)
        assert dialog.tabular_load_result is loaded and Path(loaded.sqlite_store.path).is_file()
        assert dialog.df_for_grouping is previous_groups and dialog._auto_group_selected_files
        assert len(prompts) == 1
        assert warnings == ["Select only CSV (.csv) or Excel (.xlsx, .xls) files."]
    finally:
        _dispose_dialog(dialog)


def test_tabular_grouping_dialog_uses_sqlite_store_without_materializing_rows(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    first_file = tmp_path / "line_a.csv"
    second_file = tmp_path / "line_b.csv"
    pd.DataFrame(
        {
            "Line": ["A", "B"],
            "Length mm": [10.0, 10.2],
        }
    ).to_csv(first_file, index=False)
    pd.DataFrame(
        {
            "Line": ["A", "B"],
            "Length mm": [10.4, 10.6],
        }
    ).to_csv(second_file, index=False)
    loaded = load_tabular_analytics_files((first_file, second_file))
    calls = {}

    class FakeGroupingDialog:
        def __init__(
            self,
            parent,
            *,
            dataframe,
            column_mapping,
            grouping_dataframe,
            sqlite_store,
            filter_columns,
            selected_filter_keys,
            column_filters,
        ):
            calls["parent"] = parent
            calls["rows"] = len(dataframe.index)
            calls["column_mapping"] = column_mapping
            calls["grouping_dataframe"] = grouping_dataframe
            calls["sqlite_store"] = sqlite_store
            calls["filter_columns"] = filter_columns
            calls["selected_filter_keys"] = selected_filter_keys
            calls["column_filters"] = column_filters

        def exec(self):
            calls["executed"] = True
            return 0

    def fail_materialize(*_args, **_kwargs):
        raise AssertionError("SQLite-backed grouping should not materialize all tabular rows")

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_grouping_dialog.__globals__,
        "TabularAnalyticsGroupingDialog",
        FakeGroupingDialog,
    )
    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_grouping_dialog.__globals__,
        "materialize_tabular_dataframe",
        fail_materialize,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.tabular_load_result = loaded
        dialog.tabular_column_filters = (TabularColumnFilter("line", selected_values=("A",)),)

        dialog.open_grouping_dialog()

        assert calls["parent"] is dialog
        assert calls["rows"] == len(loaded.dataframe.index)
        assert calls["column_mapping"]["Line"] == "line"
        assert calls["grouping_dataframe"] is None
        assert calls["sqlite_store"] is loaded.sqlite_store
        assert calls["filter_columns"] == ()
        assert calls["selected_filter_keys"] == ()
        assert calls["column_filters"] == (TabularColumnFilter("line", selected_values=("A",)),)
        assert calls["executed"] is True
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_tabular_analytics_dialog_lists_excel_sheets_after_file_selection(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "table.xlsx"
    with pd.ExcelWriter(input_file) as writer:
        pd.DataFrame({"Length mm": [10.0, 10.2]}).to_excel(
            writer,
            index=False,
            sheet_name="FirstLine",
        )
        pd.DataFrame({"Width mm": [5.0, 5.2]}).to_excel(
            writer,
            index=False,
            sheet_name="SecondLine",
        )
    monkeypatch.setattr(
        "modules.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
        lambda *_args, **_kwargs: ([str(input_file)], "Excel (*.xlsx)"),
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.select_input_file()
        _wait_for_tabular_load(dialog)

        sheet_names = [
            dialog.sheet_name_combo.itemText(index)
            for index in range(dialog.sheet_name_combo.count())
        ]
        assert sheet_names == ["FirstLine", "SecondLine"]
        assert dialog.sheet_name_combo.isEnabled()
        assert dialog.metrics_list.count() == 1
        assert dialog.metrics_list.item(0).text() == "Length Mm"

        dialog.sheet_name_combo.setCurrentIndex(1)
        assert dialog.metric_candidates == ()
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)

        assert dialog.metrics_list.count() == 1
        assert dialog.metrics_list.item(0).text() == "Width Mm"
    finally:
        _dispose_dialog(dialog)


def test_tabular_row_filter_is_summarized_passed_to_worker_and_used_for_grouping(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Batch": ["B1", "B2", "B1"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)
    calls = {}

    class FakeGroupingDialog:
        def __init__(self, parent, *, dataframe, column_mapping, grouping_dataframe):
            calls["parent"] = parent
            calls["rows"] = len(dataframe.index)
            calls["tracecodes"] = tuple(dataframe["tracecode"])
            calls["column_mapping"] = column_mapping
            calls["grouping_dataframe"] = grouping_dataframe

        def exec(self):
            calls["executed"] = True
            return 0

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_grouping_dialog.__globals__,
        "TabularAnalyticsGroupingDialog",
        FakeGroupingDialog,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        dialog.tabular_filter_columns = ("tracecode",)
        dialog.tabular_filter_keys = (("TC-001",), ("TC-003",))
        dialog.tabular_column_filters = (TabularColumnFilter("tracecode", selected_values=("TC-001", "TC-003")),)
        dialog._sync_ui_state()

        assert dialog.filter_summary_label.text() == "TraceCode (2 value(s)): 1 filter(s), 2 rows"
        assert dialog.start_button.isEnabled()

        thread = dialog.create_analytics_thread()
        assert thread.tabular_filter_columns == ("tracecode",)
        assert thread.tabular_filter_keys == (("TC-001",), ("TC-003",))
        assert thread.tabular_column_filters == (
            TabularColumnFilter("tracecode", selected_values=("TC-001", "TC-003")),
        )
        assert thread.tabular_load_result is dialog.tabular_load_result

        dialog.open_grouping_dialog()

        assert calls["rows"] == 2
        assert calls["tracecodes"] == ("TC-001", "TC-003")
        assert calls["column_mapping"]["TraceCode"] == "tracecode"
        assert calls["executed"] is True
    finally:
        _dispose_dialog(dialog)


def test_tabular_filter_dialog_accept_uses_column_filters_without_legacy_keys(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "Time Stamp": pd.date_range("2026-05-10 08:00", periods=3, freq="h"),
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)

    class FakeFilterDialog:
        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def get_column_filters(self):
            return (TabularColumnFilter("tracecode", selected_values=("TC-001",)),)

        def get_filter_expression(self):
            return "length_mm > 10"

        def get_filter(self):
            raise AssertionError("legacy filter keys should not be built on accept")

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_tabular_filter_dialog.__globals__,
        "TabularAnalyticsFilterDialog",
        FakeFilterDialog,
    )
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        dialog.open_tabular_filter_dialog()

        assert dialog.tabular_column_filters == (
            TabularColumnFilter("tracecode", selected_values=("TC-001",)),
        )
        assert dialog.tabular_filter_expression == "length_mm > 10"
        assert dialog.tabular_filter_columns == ()
        assert dialog.tabular_filter_keys == ()
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_starts_with_load_before_row_filter() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        assert plain_text(dialog.load_metrics_button.text()) == "Load CSV/Excel data and detect metrics [Ctrl+R]"
        assert dialog.tabular_source_status_label.isHidden()
        assert dialog.filter_row_label.isHidden()
        assert dialog.filter_summary_label.isHidden()
        assert dialog.filters_button.isHidden()
        assert dialog.clear_filter_button.isHidden()
    finally:
        _dispose_dialog(dialog)


def test_tabular_analytics_dialog_uses_manual_groups_for_aggregation_state() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        grouping_df = pd.DataFrame(
            {
                "REPORT_ID": [1, 2, 3],
                "GROUP": ["Selected", "POPULATION", "POPULATION"],
            }
        )
        dialog.metric_candidates = (
            ProductionMetricSelection("length_mm", "Length Mm"),
        )
        dialog._populate_metrics()
        dialog.set_df_for_grouping(grouping_df)
        dialog.set_grouping_applied(True)

        thread = dialog.create_analytics_thread()

        assert thread.grouping_df is not grouping_df
        from metroliza.tabular.contracts import validate_grouping_df
        assert thread.grouping_df == validate_grouping_df(grouping_df)
        assert thread.aggregation_state.group_fields == ("GROUP",)
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
    finally:
        _dispose_dialog(dialog)


def test_tabular_groupstats_is_disabled_until_manual_groups_are_available() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.metric_candidates = (ProductionMetricSelection("length_mm", "Length Mm"),)
        dialog._populate_metrics()
        dialog._sync_ui_state()

        assert not dialog.groupstats_checkbox.isEnabled()
        assert not dialog.groupstats_checkbox.isChecked()
        assert "manual CSV/Excel groups" in dialog.groupstats_checkbox.toolTip()
        assert not dialog.groupstats_reason_label.isHidden()
        assert "manual CSV/Excel groups" in dialog.groupstats_reason_label.text()

        grouping_df = pd.DataFrame(
            {
                "REPORT_ID": [1, 2],
                "GROUP": ["Fixture A", "POPULATION"],
            }
        )
        dialog.set_df_for_grouping(grouping_df)
        dialog.set_grouping_applied(True)
        dialog._sync_ui_state()

        assert dialog.groupstats_checkbox.isEnabled()
        assert dialog.groupstats_checkbox.isChecked()
        assert dialog.groupstats_checkbox.toolTip() == ""
        assert dialog.groupstats_reason_label.isHidden()

        population_only_grouping = pd.DataFrame(
            {
                "REPORT_ID": [1, 2],
                "GROUP": ["POPULATION", "POPULATION"],
            }
        )
        dialog.set_df_for_grouping(population_only_grouping)
        dialog.set_grouping_applied(True)
        dialog._sync_ui_state()

        assert not dialog.groupstats_checkbox.isEnabled()
        assert not dialog.groupstats_checkbox.isChecked()
        assert "at least 2 non-empty manual groups" in dialog.groupstats_checkbox.toolTip()
    finally:
        _dispose_dialog(dialog)


def test_tabular_groupstats_toggle_does_not_start_analysis_worker(monkeypatch) -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.metric_candidates = (ProductionMetricSelection("length_mm", "Length Mm"),)
        dialog._populate_metrics()
        grouping_df = pd.DataFrame(
            {
                "REPORT_ID": [1, 2],
                "GROUP": ["Fixture A", "POPULATION"],
            }
        )
        dialog.set_df_for_grouping(grouping_df)
        dialog.set_grouping_applied(True)

        def _unexpected_worker(*_args, **_kwargs):
            raise AssertionError("Toggling groupstats should not create an analytics worker")

        monkeypatch.setitem(
            IndustrialAnalyticsDialog.create_analytics_thread.__globals__,
            "IndustrialAnalyticsThread",
            _unexpected_worker,
        )

        dialog.groupstats_checkbox.setChecked(False)
        dialog._sync_ui_state()
        assert not dialog.groupstats_checkbox.isChecked()
        dialog.groupstats_checkbox.setChecked(True)
        dialog._sync_ui_state()

        assert dialog.groupstats_checkbox.isEnabled()
        assert dialog.analytics_thread is None
    finally:
        _dispose_dialog(dialog)


def test_tabular_grouping_summary_and_groupstats_do_not_require_population_group() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.metric_candidates = (ProductionMetricSelection("length_mm", "Length Mm"),)
        dialog._populate_metrics()
        grouping_df = pd.DataFrame(
            {
                "REPORT_ID": [1, 2, 3, 4],
                "GROUP": ["Fixture A", "Fixture A", "Fixture B", "Fixture B"],
            }
        )

        dialog.set_df_for_grouping(grouping_df)
        dialog.set_grouping_applied(True)
        dialog._sync_ui_state()

        assert dialog.grouping_summary_label.text() == "Groups: 2 custom"
        assert dialog.groupstats_checkbox.isEnabled()
        assert dialog.groupstats_reason_label.isHidden()
    finally:
        _dispose_dialog(dialog)


def test_sqlite_grouping_summary_accepts_sparse_row_table_assignments(tmp_path) -> None:
    _app()
    input_file = tmp_path / "sqlite_grouping_summary.csv"
    pd.DataFrame(
        {
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Length mm": [10.0, 10.1, 10.2],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.tabular_load_result = loaded
        dialog.set_df_for_grouping(
            RowTable(
                rows=((1, "Fixture A"), (2, "Fixture A")),
                columns=("REPORT_ID", "GROUP"),
            )
        )
        dialog.set_grouping_applied(True)
        dialog._sync_ui_state()

        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_tabular_clear_filter_keeps_groups_and_assigns_visible_rows_to_population(tmp_path) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "TraceCode": ["TC-001", "TC-002"],
            "Length mm": [10.0, 10.2],
        }
    ).to_csv(input_file, index=False)

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        grouping_df = pd.DataFrame(
            {
                "REPORT_ID": [1],
                "GROUP": ["Fixture A"],
                "COLOR": ["#204080"],
            }
        )
        dialog.tabular_column_filters = (TabularColumnFilter("tracecode", selected_values=("TC-001",)),)
        dialog.set_df_for_grouping(grouping_df)
        dialog.set_grouping_applied(True)
        dialog._sync_ui_state()

        assert dialog.clear_filter_button.isEnabled()
        assert dialog.clear_groups_button.isEnabled()
        assert not dialog.groupstats_checkbox.isEnabled()

        dialog.clear_filter_button.click()

        assert dialog.tabular_column_filters == ()
        assert dialog.tabular_filter_columns == ()
        assert dialog.tabular_filter_keys == ()
        assert dialog.tabular_filter_expression == ""
        assert dialog.grouping_applied is True
        assert dialog.df_for_grouping.to_dict("records") == grouping_df.to_dict("records")
        assert not dialog.clear_filter_button.isEnabled()
        assert dialog.clear_groups_button.isEnabled()
        assert dialog.groupstats_checkbox.isEnabled()
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
        assert dialog.filter_summary_label.text() == "All rows (2)"

        from metroliza.tabular.tabular_analytics_service import TABULAR_GROUP_COLUMN, apply_tabular_grouping

        grouped = apply_tabular_grouping(dialog._filtered_tabular_dataframe(), dialog.df_for_grouping)
        assert list(grouped.dataframe[TABULAR_GROUP_COLUMN]) == ["Fixture A", "POPULATION"]

        dialog.clear_groups_button.click()
        assert dialog.df_for_grouping is None
        assert not dialog.grouping_applied
        assert not dialog.clear_groups_button.isEnabled()
        assert not dialog.groupstats_checkbox.isChecked()
    finally:
        _dispose_dialog(dialog)


def _finish_analytics(dialog) -> None:
    deadline = time.monotonic() + 15
    while dialog.analytics_thread is not None and time.monotonic() < deadline:
        _app().processEvents()
        time.sleep(0.01)
    assert dialog.analytics_thread is None


def _choose_analytics_collision(dialog, choice, expected_copy, *, shown_existing=(), before_choice=None) -> None:
    from PyQt6.QtCore import QTimer

    observed = []

    def choose():
        prompt = _app().activeModalWidget()
        if not isinstance(prompt, QMessageBox) or prompt.parentWidget() is not dialog:
            return
        observed.append((prompt.defaultButton().text(), prompt.text()))
        if before_choice is not None:
            before_choice()
        if choice == "copy":
            next(button for button in prompt.buttons() if button.text() == "Zapisz kopię").click()
        elif choice == "cancel":
            prompt.defaultButton().click()
        else:
            next(button for button in prompt.buttons() if button.text() == "Zastąp").click()

    QTimer.singleShot(0, choose)
    dialog.start_button.click()
    assert len(observed) == 1
    assert observed[0][0] == "Anuluj"
    assert all(str(path) in observed[0][1] for path in (*expected_copy, *shown_existing))


def test_tabular_generate_again_defaults_to_cancel_and_scopes_replace_to_one_run(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from metroliza.ui import export_dialog

    source = tmp_path / "measurements.csv"
    source.write_text("id,diameter\nA,10\nB,12\nC,13\n", encoding="utf-8")
    loaded = load_tabular_analytics_file(source, force_sqlite=True)
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE, input_file=str(source), tabular_load_result=loaded)
    notices, errors = [], []
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: notices.append(kwargs["artifacts"]))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    dashboard = tmp_path / "analysis.html"
    workbook_folder = tmp_path / "Excel"
    workbook_folder.mkdir()
    workbook = workbook_folder / "table.xlsx"
    try:
        dialog.output_dashboard_file = str(dashboard)
        dialog.output_workbook_file = str(workbook)
        dialog.workbook_checkbox.setChecked(True)
        dialog._sync_ui_state()
        dialog.start_button.click()
        _finish_analytics(dialog)
        assert not errors
        assert notices[-1] == (workbook, dashboard)
        original = (dashboard.read_bytes(), workbook.read_bytes())
        original_asset_dirs = sorted(tmp_path.glob("*assets*"))
        assert original_asset_dirs
        original_assets = {asset: asset.read_bytes() for directory in original_asset_dirs for asset in directory.iterdir()}
        assert original_assets

        # A workbook-only conflict makes both copied names skip the same ordinal.
        occupied = workbook_folder / "table (2).xlsx"
        occupied.write_bytes(b"unrelated workbook")
        copied_dashboard = tmp_path / "analysis (3).html"
        copied_workbook = workbook_folder / "table (3).xlsx"
        dialog.box_checkbox.setChecked(not dialog.box_checkbox.isChecked())
        _choose_analytics_collision(dialog, "copy", (copied_dashboard, copied_workbook))
        _finish_analytics(dialog)
        assert not errors
        assert notices[-1] == (copied_workbook, copied_dashboard)
        assert (dashboard.read_bytes(), workbook.read_bytes()) == original
        assert all(path.read_bytes() == content for path, content in original_assets.items())
        assert occupied.read_bytes() == b"unrelated workbook"
        copied = (copied_dashboard.read_bytes(), copied_workbook.read_bytes())
        assert copied[0] != original[0]
        copied_assets = next(directory for directory in tmp_path.glob("*generation-*") if directory not in original_asset_dirs)
        assert f'{copied_assets.name}/' in copied[0].decode("utf-8")
        readback = load_workbook(copied_workbook, read_only=True)
        try:
            assert readback.sheetnames
        finally:
            readback.close()

        next_copy = (tmp_path / "analysis (4).html", workbook_folder / "table (4).xlsx")
        _choose_analytics_collision(dialog, "cancel", next_copy)
        assert dialog.analytics_thread is None
        assert not any(path.exists() for path in next_copy)
        assert (dashboard.read_bytes(), workbook.read_bytes()) == original
        assert len(notices) == 2

        # An unrelated folder sharing the old asset name is never a retirement target.
        legacy_assets = tmp_path / "analysis_assets"
        legacy_assets.mkdir()
        unrelated = legacy_assets / "keep.csv"
        unrelated.write_bytes(b"unrelated data")
        _choose_analytics_collision(dialog, "replace", next_copy)
        _finish_analytics(dialog)
        assert not errors
        assert notices[-1] == (workbook, dashboard)
        assert dashboard.read_bytes() != original[0]
        assert all(not path.exists() for path in original_asset_dirs)
        assert (copied_dashboard.read_bytes(), copied_workbook.read_bytes()) == copied
        assert copied_assets.exists()
        assert unrelated.read_bytes() == b"unrelated data"

        _choose_analytics_collision(dialog, "cancel", next_copy)
        assert dialog.analytics_thread is None
        assert len(notices) == 3
        assert not list(tmp_path.glob(".mza-*"))
        assert not list(workbook_folder.glob(".mza-*"))
    finally:
        _dispose_dialog(dialog)


def test_tabular_collision_shows_all_replace_targets_before_asset_generations(tmp_path, monkeypatch):
    from metroliza.industrial.tabular_output_publication import TabularOutputFiles

    source = tmp_path / "measurements.csv"
    source.write_text("id,diameter\nA,10\nB,12\nC,13\n", encoding="utf-8")
    _app()
    loaded = load_tabular_analytics_file(source)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE, input_file=str(source), tabular_load_result=loaded)
    dashboard, workbook = tmp_path / "analysis.html", tmp_path / "analysis.xlsx"
    dashboard.write_bytes(b"existing dashboard")
    for number in range(12):
        (tmp_path / f"analysis_assets.generation-{number}").mkdir()

    capture = TabularOutputFiles.replacement_consents

    def add_workbook_then_capture(outputs):
        workbook.write_bytes(b"late workbook")
        return capture(outputs)

    monkeypatch.setattr(TabularOutputFiles, "replacement_consents", add_workbook_then_capture)
    try:
        dialog.output_dashboard_file = str(dashboard)
        dialog.output_workbook_file = str(workbook)
        dialog.workbook_checkbox.setChecked(True)
        dialog._sync_ui_state()
        _choose_analytics_collision(dialog, "cancel", (tmp_path / "analysis (2).html", tmp_path / "analysis (2).xlsx"),
                                    shown_existing=(dashboard, workbook))
        assert dialog.analytics_thread is None
        assert workbook.read_bytes() == b"late workbook"
    finally:
        _dispose_dialog(dialog)


@pytest.mark.parametrize("alias", ["same", "hardlink", "symlink"])
def test_tabular_generate_rejects_workbook_alias_of_excel_input(tmp_path, monkeypatch, alias):
    source = tmp_path / "measurements.xlsx"
    pd.DataFrame({"Part": ["A", "B", "C"], "Value": [1, 2, 3]}).to_excel(source, index=False)
    target = source if alias == "same" else tmp_path / "output.xlsx"
    if alias != "same":
        try:
            (target.hardlink_to if alias == "hardlink" else target.symlink_to)(source)
        except OSError as exc:
            pytest.skip(f"Cannot make a {alias} on this system: {type(exc).__name__}")
    loaded = load_tabular_analytics_file(source, force_sqlite=True)
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE, input_file=str(source), tabular_load_result=loaded)
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    before = source.read_bytes()
    dashboard = tmp_path / "dashboard.html"
    try:
        dialog.output_dashboard_file = str(dashboard)
        dialog.output_workbook_file = str(target)
        dialog.workbook_checkbox.setChecked(True)
        dialog._sync_ui_state()
        dialog.start_button.click()
        assert dialog.analytics_thread is None
        assert errors and "matches a source file" in errors[0]
        assert before == source.read_bytes() == target.read_bytes()
        assert not dashboard.exists()
    finally:
        _dispose_dialog(dialog)


def test_metric_limits_dialog_applies_absolute_one_sided_limits_to_worker_metric() -> None:
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = "table.csv"
        dialog.output_dashboard_file = "table_analytics.html"
        dialog.metric_candidates = (ProductionMetricSelection("length_mm", "Length Mm"),)
        dialog._populate_metrics()
        dialog.metric_spec_limits = {"length_mm": (9.5, None)}

        thread = dialog.create_analytics_thread()

        assert thread.metric_selection[0].lsl == 9.5
        assert thread.metric_selection[0].usl is None
    finally:
        _dispose_dialog(dialog)


def test_tabular_grouping_dialog_reopens_with_existing_groups_and_column_labels(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "table.csv"
    pd.DataFrame(
        {
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Batch": ["B1", "B1", "B2"],
            "Length mm": [10.0, 10.2, 10.4],
        }
    ).to_csv(input_file, index=False)
    calls = {}

    class FakeGroupingDialog:
        def __init__(self, parent, *, dataframe, column_mapping, grouping_dataframe):
            calls["parent"] = parent
            calls["columns"] = tuple(dataframe.columns)
            calls["column_mapping"] = column_mapping
            calls["grouping_dataframe"] = grouping_dataframe

        def exec(self):
            calls["executed"] = True
            return 0

    monkeypatch.setitem(
        IndustrialAnalyticsDialog.open_grouping_dialog.__globals__,
        "TabularAnalyticsGroupingDialog",
        FakeGroupingDialog,
    )

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.input_file = str(input_file)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        existing_grouping = pd.DataFrame(
            {
                "REPORT_ID": [1, 3],
                "GROUP": ["Fixture A", "Fixture B"],
            }
        )
        dialog.set_df_for_grouping(existing_grouping)
        dialog.set_grouping_applied(True)

        dialog.open_grouping_dialog()

        assert calls["parent"] is dialog
        assert "tracecode" in calls["columns"]
        assert calls["column_mapping"]["TraceCode"] == "tracecode"
        assert calls["grouping_dataframe"] is existing_grouping
        assert calls["executed"] is True
    finally:
        _dispose_dialog(dialog)


def test_metric_selection_dialog_select_all_and_clear_are_in_large_dialog() -> None:
    _app()
    metrics = (
        ProductionMetricSelection("length_mm", "Length Mm"),
        ProductionMetricSelection("width_mm", "Width Mm"),
    )

    dialog = MetricSelectionDialog(metrics=metrics, selected_fields={"length_mm"})
    try:
        assert [metric.field_name for metric in dialog.selected_metrics()] == ["length_mm"]

        dialog.clear_button.click()
        assert dialog.selected_metrics() == ()
        assert dialog.summary_label.text() == "Zaznaczono 0 z 2 metryk"

        dialog.select_all_button.click()
        assert [metric.field_name for metric in dialog.selected_metrics()] == [
            "length_mm",
            "width_mm",
        ]
        assert dialog.summary_label.text() == "Zaznaczono 2 z 2 metryk"
    finally:
        _dispose_dialog(dialog)


def test_metric_selection_dialog_filters_visible_metrics_without_losing_selection() -> None:
    _app()
    metrics = (
        ProductionMetricSelection("length_mm", "Length Mm"),
        ProductionMetricSelection("width_mm", "Width Mm"),
        ProductionMetricSelection("cycle_time_s", "Cycle Time S"),
    )

    dialog = MetricSelectionDialog(metrics=metrics, selected_fields={"length_mm", "cycle_time_s"})
    try:
        dialog.search_field.setText("cycle")

        visible = [
            dialog.metrics_list.item(index).text()
            for index in range(dialog.metrics_list.count())
            if not dialog.metrics_list.item(index).isHidden()
        ]
        assert visible == ["Cycle Time S"]
        assert [metric.field_name for metric in dialog.selected_metrics()] == [
            "length_mm",
            "cycle_time_s",
        ]
        assert "Widoczne 1" in dialog.summary_label.text()
        assert "poza wynikami 1" in dialog.summary_label.text()
        dialog.clear_button.click()
        assert [metric.field_name for metric in dialog.selected_metrics()] == ["length_mm"]
        dialog.select_all_button.click()
        assert [metric.field_name for metric in dialog.selected_metrics()] == ["length_mm", "cycle_time_s"]
        dialog.search_field.clear()
        assert dialog.summary_label.text() == "Zaznaczono 2 z 3 metryk"
    finally:
        _dispose_dialog(dialog)


def test_analytics_completion_message_uses_export_style_file_links(tmp_path, monkeypatch) -> None:
    _app()
    dashboard_file = tmp_path / "analytics.html"
    workbook_file = tmp_path / "analytics.xlsx"

    class AnalyticsResult:
        html_dashboard_path = str(dashboard_file)
        workbook_path = str(workbook_file)
        html_dashboard_chart_count = 7
        row_count = 42

    level, title, message, reveal_path = build_analytics_completion_message(AnalyticsResult)
    assert level == "info"
    assert title == "Analytics successful"
    assert f"HTML dashboard: {dashboard_file.resolve().as_uri()}" in message
    assert f"Workbook: {workbook_file.resolve().as_uri()}" in message
    from metroliza.ui.export_dialog import format_message_with_clickable_links
    linked = format_message_with_clickable_links(message)
    assert ">analytics.html</a>" in linked
    assert ">analytics.xlsx</a>" in linked
    assert "Charts: 7" in message
    assert "Rows analyzed: 42" in message
    assert reveal_path == str(workbook_file)

    calls = []
    fake_export_dialog = types.SimpleNamespace(
        show_export_result_message=lambda parent, level, title, message, excel_file=None, **kwargs: calls.append(
            (parent, level, title, message, excel_file)
        )
    )
    monkeypatch.setitem(sys.modules, "modules.export_dialog", fake_export_dialog)
    monkeypatch.setitem(sys.modules, "metroliza.ui.export_dialog", fake_export_dialog)

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.on_analytics_finished(AnalyticsResult)

        assert len(calls) == 1
        assert calls[0][0] is dialog
        assert calls[0][1] == "info"
        assert calls[0][2] == "Analytics successful"
        assert f"HTML dashboard: {dashboard_file.resolve().as_uri()}" in calls[0][3]
        assert f"Workbook: {workbook_file.resolve().as_uri()}" in calls[0][3]
        assert calls[0][4] == str(workbook_file)
    finally:
        _dispose_dialog(dialog)


def test_analytics_completion_message_opens_dashboard_normally_when_workbook_disabled(
    tmp_path, monkeypatch
) -> None:
    _app()
    dashboard_file = tmp_path / "analytics.html"

    class AnalyticsResult:
        html_dashboard_path = str(dashboard_file)
        workbook_path = ""
        html_dashboard_chart_count = 4
        row_count = 12

    level, title, message, reveal_path = build_analytics_completion_message(AnalyticsResult)

    assert level == "info"
    assert title == "Analytics successful"
    assert f"HTML dashboard: {dashboard_file.resolve().as_uri()}" in message
    assert "Workbook:" not in message
    assert reveal_path == ""

    calls = []
    fake_export_dialog = types.SimpleNamespace(
        show_export_result_message=lambda parent, level, title, message, excel_file=None, **kwargs: calls.append(
            (parent, level, title, message, excel_file)
        )
    )
    monkeypatch.setitem(sys.modules, "modules.export_dialog", fake_export_dialog)
    monkeypatch.setitem(sys.modules, "metroliza.ui.export_dialog", fake_export_dialog)

    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.on_analytics_finished(AnalyticsResult)

        assert len(calls) == 1
        assert calls[0][0] is dialog
        assert f"HTML dashboard: {dashboard_file.resolve().as_uri()}" in calls[0][3]
        assert calls[0][4] == ""
    finally:
        _dispose_dialog(dialog)


def test_analytics_dialog_wires_cancellable_worker_without_running_job(tmp_path) -> None:
    _app()

    class NonStartingAnalyticsThread(IndustrialAnalyticsThread):
        def __init__(self) -> None:
            super().__init__(
                source_kind=SOURCE_PRODUCTION_CACHE,
                output_dashboard_file=str(tmp_path / "analytics.html"),
            )
            self.started = False
            self.cancel_called = False

        def start(self) -> None:
            self.started = True

        def cancel(self) -> None:
            self.cancel_called = True

    thread = NonStartingAnalyticsThread()
    dialog = IndustrialAnalyticsDialog(
        db_file=str(tmp_path / "production.db"),
        source_kind=SOURCE_PRODUCTION_CACHE,
    )
    try:
        dialog.create_analytics_thread = lambda: thread
        dialog.last_result_row.set_result("completed")
        dialog._sync_ui_state()
        assert not dialog.last_result_row.isHidden()

        dialog.show_loading_screen()
        assert dialog.last_result_row.isHidden()

        assert dialog.analytics_thread is thread
        assert thread.started
        status_text = "Writing dashboard...\nRendering HTML dashboard (5/6)\n0:04 elapsed, ETA 0:01"
        thread.update_label.emit(status_text)
        assert dialog.loading_label.text() == status_text

        dialog.cancel_analytics()
        assert thread.cancel_called
        assert dialog.loading_label.text() == (
            "Canceling analytics...\n"
            "Waiting for the current analytics step to stop\n"
            "ETA --"
        )

        thread.finished.emit()
        assert dialog.analytics_thread is None
    finally:
        if hasattr(dialog, "loading_dialog"):
            dialog.loading_dialog.close()
        _dispose_dialog(dialog)


def test_csv_result_is_applied_before_progress_is_dismissed(monkeypatch):
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    events = []
    monkeypatch.setattr(dialog, "_apply_tabular_load_result", lambda loaded: events.append(("apply", loaded)))
    monkeypatch.setattr(dialog, "_close_worker_progress", lambda: events.append(("dismiss", None)))
    try:
        dialog.on_tabular_load_finished("result")
        assert events == [("apply", "result"), ("dismiss", None)]
        events.clear()

        def fail(_loaded):
            events.append(("apply", None))
            raise ValueError("synthetic application failure")

        monkeypatch.setattr(dialog, "_apply_tabular_load_result", fail)
        with pytest.raises(ValueError, match="synthetic application failure"):
            dialog.on_tabular_load_finished(None)
        assert events == [("apply", None), ("dismiss", None)]
    finally:
        _dispose_dialog(dialog)


def test_loading_action_validates_grouping_once_and_revokes_on_replace(monkeypatch, tmp_path):
    from metroliza.tabular import contracts
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    source = pd.DataFrame({'REPORT_ID': [1], 'GROUP': ['A']})
    calls = []
    original = contracts._validate_grouping_assignments
    def validate(value, provenance=None):
        calls.append(value)
        return original(value, provenance)
    monkeypatch.setattr(contracts, '_validate_grouping_assignments', validate)
    monkeypatch.setattr(IndustrialAnalyticsThread, 'start', lambda self: None)
    dialog.input_file = 'table.csv'
    dialog.output_dashboard_file = str(tmp_path / 'result.html')
    dialog.set_df_for_grouping(source)
    dialog.set_grouping_applied(True)
    try:
        dialog.show_loading_screen()
        thread = dialog.analytics_thread
        snapshot = thread.request._grouping_snapshot
        assert len(calls) == 1
        assert snapshot.source_id == id(source)
        assert thread.grouping_df is snapshot.assignments
        source.loc[0, 'GROUP'] = 'changed'
        assert snapshot.resolve(thread.grouping_df)[0].group == 'A'
        dialog.show_loading_screen()  # double-click cannot replace the worker
        assert dialog.analytics_thread is thread
        assert len(calls) == 1
        dialog.cancel_analytics()
        assert thread._is_cancelled()
        dialog.set_df_for_grouping(source.copy())
        with pytest.raises(ValueError, match='stale'):
            snapshot.resolve(thread.grouping_df)
        thread.finished.emit()
        assert dialog.analytics_thread is None
        dialog.show_loading_screen()
        assert len(calls) == 2
        assert dialog.analytics_thread.grouping_df[0].group == 'changed'
        dialog.analytics_thread.finished.emit()
    finally:
        _dispose_dialog(dialog)


def test_stale_grouping_handoff_closes_progress_and_reports_error(monkeypatch, tmp_path):
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    dialog.input_file = 'table.csv'
    dialog.output_dashboard_file = str(tmp_path / 'result.html')
    source = pd.DataFrame({'REPORT_ID': [1], 'GROUP': ['A']})
    dialog.set_df_for_grouping(source)
    dialog.set_grouping_applied(True)
    create = dialog.create_analytics_thread
    def replace_source():
        dialog.set_df_for_grouping(source.copy())
        return create()
    warnings = []
    monkeypatch.setattr(dialog, 'create_analytics_thread', replace_source)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[-1]))
    try:
        dialog.show_loading_screen()
        assert dialog.analytics_thread is None
        assert dialog._pending_grouping_snapshot is None
        assert not dialog.loading_dialog.isVisible()
        assert len(warnings) == 1 and 'stale' in warnings[0]
    finally:
        _dispose_dialog(dialog)


@pytest.mark.parametrize('callback', ['reference', 'label'])
def test_declined_snapshot_keeps_actual_raw_thread_workflow_handoff(monkeypatch, callback):
    from metroliza.industrial import industrial_analytics_workflow as workflow
    _app()
    events, observed = [], []
    source = pd.DataFrame({'REPORT_ID': [1], 'GROUP': ['A']})
    class Value:
        def __str__(self):
            events.append(callback)
            if callback == 'reference':
                source.loc[0, 'GROUP'] = 'B'
                return 'reference'
            return f'Rest{len(events)}'
    if callback == 'reference':
        source['REFERENCE'] = [Value()]
    else:
        source.attrs['default_group_label'] = Value()
    real_thread, validate = IndustrialAnalyticsThread, workflow.validate_industrial_analytics_request
    def create(**kwargs):
        assert kwargs['grouping_df'] is source
        assert 'grouping_default_group_label' not in kwargs
        return real_thread(**kwargs)
    class Boundary(BaseException):
        pass
    def capture(*args, **kwargs):
        request = validate(*args, **kwargs)
        observed.append((request.grouping_df[0].group, request.grouping_default_group_label))
        raise Boundary()
    monkeypatch.setitem(IndustrialAnalyticsDialog.create_analytics_thread.__globals__, 'IndustrialAnalyticsThread', create)
    monkeypatch.setattr(workflow, 'validate_industrial_analytics_request', capture)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE, input_file='table.csv')
    thread = None
    try:
        dialog.set_df_for_grouping(source)
        dialog.set_grouping_applied(True)
        thread = dialog.create_analytics_thread()
        with pytest.raises(Boundary):
            thread.run()
        assert observed == [('B', 'POPULATION') if callback == 'reference' else ('A', 'Rest2')]
        assert events == [callback] * 3
    finally:
        if thread is not None:
            thread.deleteLater()
            QCoreApplication.sendPostedEvents(thread, QEvent.Type.DeferredDelete)
        _dispose_dialog(dialog)


def test_t23a_literal_population_filter_and_mutation_oracle(tmp_path):
    _app()
    path = tmp_path / "population.csv"
    pd.DataFrame({"Part": ["A", "B", "C"], "Value": [1, 2, 3]}).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    grouping = RowTable(rows=((1, "Żółć"), (2, "Żółć")), columns=("REPORT_ID", "GROUP"))
    try:
        dialog.tabular_load_result = loaded
        dialog.set_df_for_grouping(grouping)
        dialog.set_grouping_applied(True)
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
        assert dialog._tabular_manual_group_count() == 2
        grouping.rows = ((1, "Żółć"), (2, "Żółć"), (3, "Żółć"))
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom"
        assert dialog._tabular_manual_group_count() == 1
        dialog.tabular_column_filters = (TabularColumnFilter("part", selected_values=("A",)),)
        assert dialog._tabular_filtered_row_count() == 1
        grouping.rows = ((2, "Other"),)
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_t23a_population_cache_reuses_only_native_unchanged_scope(tmp_path, monkeypatch):
    from metroliza.tabular.tabular_analytics_service import TabularSqliteStore
    from metroliza.reports.db import sqlite_connection_scope
    _app()
    path = tmp_path / "revision.csv"
    pd.DataFrame({"Part": ["A", "B", "C"], "Value": [1, 2, 3]}).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    original = TabularSqliteStore.count_source_row_numbers
    calls = []
    def traced(self, *args, **kwargs):
        calls.append(tuple(args[0]))
        return original(self, *args, **kwargs)
    monkeypatch.setattr(TabularSqliteStore, "count_source_row_numbers", traced)
    grouping = RowTable(rows=((1, "A"), (2, "A")), columns=("REPORT_ID", "GROUP"))
    try:
        dialog.tabular_load_result = loaded
        dialog.set_df_for_grouping(grouping)
        dialog.set_grouping_applied(True)
        dialog._sync_grouping_summary()
        before = len(calls)
        dialog._sync_grouping_summary()
        assert dialog._tabular_manual_group_count() == 2
        assert len(calls) == before
        grouping.rows += ((3, "B"),)
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: 2 custom"
        assert len(calls) == before + 1
        dialog.tabular_filter_expression = "part = A"
        assert dialog._tabular_filtered_row_count() == 1
        dialog.tabular_filter_expression = "part = absent"
        assert dialog._tabular_filtered_row_count() == 0
        dialog.tabular_filter_expression = ""
        assert dialog._tabular_filtered_row_count() == 3
        with sqlite_connection_scope(loaded.sqlite_store.path) as connection:
            with connection:
                connection.execute('DELETE FROM tabular_rows WHERE source_row_number = 3')
        assert dialog._tabular_filtered_row_count() == 2
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: 2 custom"
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_t23a_custom_group_cells_keep_observed_conversion_calls():
    import metroliza.ui.industrial_analytics_dialog as module
    calls = []
    class Observed(str):
        def __str__(self):
            calls.append("str")
            return "Observed"
        def __eq__(self, other):
            raise AssertionError("cache compared a raw custom cell")
        __hash__ = str.__hash__
    grouping = RowTable(rows=((1, Observed("A")),), columns=("REPORT_ID", "GROUP"))
    assert module._native_grouping_revision(grouping) is None
    assert calls == []
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.df_for_grouping = grouping
        dialog.grouping_applied = True
        for _ in range(2):
            dialog._sync_grouping_summary()
            assert dialog.grouping_summary_label.text() == "Groups: 1 custom"
        assert calls == ["str"] * 4
        mutable = pd.DataFrame({"REPORT_ID": [1], "GROUP": ["A"]})
        dialog.df_for_grouping = mutable
        dialog._sync_grouping_summary()
        mutable.loc[0, "GROUP"] = "POPULATION"
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: POPULATION only"
    finally:
        _dispose_dialog(dialog)


def test_t23a_cache_guard_does_not_hash_or_compare_raw_custom_keys():
    import metroliza.ui.industrial_analytics_dialog as module
    calls = []
    class Observed(str):
        def __hash__(self):
            calls.append("hash")
            return super().__hash__()
        def __eq__(self, other):
            calls.append("equal")
            return super().__eq__(other)
    raw = {Observed("REPORT_ID"): 1}
    calls.clear()
    assert module._literal_cache_token(raw) is None
    assert calls == []


def test_t23a_inherited_dialog_does_not_dispatch_new_helper_collisions(tmp_path):
    _app()
    class CustomDialog(IndustrialAnalyticsDialog):
        def _tabular_scope_revision(self):
            raise AssertionError("old subclass helper")
        def _tabular_group_values(self):
            raise AssertionError("old subclass helper")
    path = tmp_path / "subclass.csv"
    pd.DataFrame({"Part": ["A", "B", "C"], "Value": [1, 2, 3]}).to_csv(path, index=False)
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    dialog = CustomDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.tabular_load_result = loaded
        dialog.set_df_for_grouping(RowTable(rows=((1, "A"),), columns=("REPORT_ID", "GROUP")))
        dialog.set_grouping_applied(True)
        assert dialog._tabular_filtered_row_count() == 3
        assert dialog._tabular_manual_group_count() == 2
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("before, after", [
    (((1, 1), (2, True)), ((1, 1), (2, 1))),
    (((1, 0.0), (2, -0.0)), ((1, 0.0), (2, 0.0))),
])
def test_t23a_group_cache_tracks_replaced_typed_payload(tmp_path, before, after):
    _app()
    path = tmp_path / "typed_groups.csv"
    path.write_text("Part,Value\nA,1\nB,2\nC,3\n")
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    grouping = RowTable(rows=before, columns=("REPORT_ID", "GROUP"))
    try:
        dialog.tabular_load_result = loaded
        dialog.set_df_for_grouping(grouping)
        dialog.set_grouping_applied(True)
        assert dialog.grouping_summary_label.text() == "Groups: 2 custom + POPULATION"
        assert dialog._tabular_manual_group_count() == 3
        grouping.rows = after
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
        assert dialog._tabular_manual_group_count() == 2
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_t23a_signed_zero_filter_refreshes_population_with_original_row_memo(tmp_path):
    _app()
    path = tmp_path / "signed_filter.csv"
    path.write_text("Tag,Value\n-0.0,1\n0.0,2\n-0.0,3\n")
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    negative = (TabularColumnFilter("tag", selected_values=(-0.0,)),)
    positive = (TabularColumnFilter("tag", selected_values=(0.0,)),)
    for filters in (negative, positive):
        loaded.sqlite_store.count_rows(column_filters=filters)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.tabular_load_result = loaded
        dialog.tabular_column_filters = negative
        dialog.set_df_for_grouping(RowTable(rows=((2, "Assigned"),), columns=("REPORT_ID", "GROUP")))
        dialog.set_grouping_applied(True)
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom + POPULATION"
        assert dialog._tabular_filtered_row_count() == 2
        dialog.tabular_column_filters = positive
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == "Groups: 1 custom"
        assert dialog._tabular_manual_group_count() == 1
        assert dialog._tabular_grouping_has_population() is False
        assert loaded.sqlite_store.count_rows(column_filters=positive) == 1
        # Preserve the separately recorded original row-count memo limitation.
        assert dialog._tabular_filtered_row_count() == 2
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize('custom', [False, True])
def test_t23a_f1_filter_container_preserves_original_iteration(tmp_path, custom):
    _app()
    path = tmp_path / 'filters.csv'
    path.write_text('Part,Value\nA,1\nB,2\nC,3\n')
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    events = []
    class Filters(list):
        def __iter__(self):
            events.append('iter')
            return super().__iter__()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.tabular_load_result = loaded
        dialog.tabular_column_filters = Filters([TabularColumnFilter('part', selected_values=('A', 'B'))]) if custom else None
        dialog.df_for_grouping = RowTable(((1, 'A'),), ('REPORT_ID', 'GROUP'))
        assert [dialog._tabular_filtered_row_count() for _ in range(2)] == [2 if custom else 3] * 2
        assert [dialog._tabular_grouping_has_population() for _ in range(2)] == [True, True]
        assert events == (['iter'] * 7 if custom else [])
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize('mode', ['observe', 'raise', 'permissive'])
@pytest.mark.parametrize('where', ['cell', 'literal'])
def test_t23a_f1_metaclass_equality_keeps_public_fallback(tmp_path, mode, where):
    _app()
    path = tmp_path / 'metadata.csv'
    path.write_text('Part,Value\nA,1\nB,2\nC,3\n')
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    events = []
    class Meta(type):
        def __eq__(cls, other):
            events.append('equal')
            if mode == 'raise':
                raise RuntimeError('metaclass equality')
            return mode == 'permissive'
        __hash__ = type.__hash__
    class Cell(metaclass=Meta):
        def __str__(self):
            events.append('str')
            return 'A'
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.df_for_grouping = RowTable(((1, Cell() if where == 'cell' else 'A'),), ('REPORT_ID', 'GROUP'))
        dialog.grouping_applied = True
        if where == 'cell':
            for _ in range(2):
                dialog._sync_grouping_summary()
                assert dialog.grouping_summary_label.text() == 'Groups: 1 custom'
            assert events == ['str'] * 4
        else:
            dialog.tabular_load_result = loaded
            class Literal(str, metaclass=Meta):
                pass
            loaded.column_mapping['unused'] = Literal('part')
            assert dialog._tabular_filtered_row_count() == 3
            assert dialog._tabular_grouping_has_population() is True
            assert events == []
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize('instance', [False, True])
@pytest.mark.parametrize('raises', [False, True])
def test_t23a_f1_custom_get_keeps_refresh_and_exception(monkeypatch, instance, raises):
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    grouping = RowTable(((1, 'A'),), ('REPORT_ID', 'GROUP'))
    state, events = [1], []
    def get(*args):
        events.append('get')
        if raises and state[0] == 2:
            raise RuntimeError('original producer')
        return ['A'] if state[0] == 1 else ['A', 'B']
    monkeypatch.setattr(grouping if instance else RowTable, 'get', get)
    try:
        dialog.set_df_for_grouping(grouping)
        dialog.grouping_applied = True
        dialog._sync_grouping_summary()
        assert dialog.grouping_summary_label.text() == 'Groups: 1 custom'
        state[0] = 2
        if raises:
            with pytest.raises(RuntimeError, match='original producer'):
                dialog._sync_grouping_summary()
        else:
            dialog._sync_grouping_summary()
            assert dialog.grouping_summary_label.text() == 'Groups: 2 custom'
        assert events == ['get'] * 2
    finally:
        _dispose_dialog(dialog)


@pytest.mark.parametrize('producer', ['__getitem__', 'iter_rows', 'row_mapping'])
def test_t23a_f1_population_cache_keeps_custom_producers(tmp_path, monkeypatch, producer):
    _app()
    path = tmp_path / 'producers.csv'
    path.write_text('Part,Value\nA,1\nB,2\nC,3\n')
    loaded = load_tabular_analytics_file(path, force_sqlite=True)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    native, state, events = RowTable.__getitem__, [1], []
    def getitem(table, key):
        if type(key) is list:
            events.append(producer)
            return RowTable(tuple((n, 'A') for n in range(1, state[0] + 1)), ('REPORT_ID', 'GROUP'))
        return native(table, key)
    def iter_rows(table, *, as_dict=False):
        events.append(producer)
        return iter([{'REPORT_ID': n, 'GROUP': 'A'} for n in range(1, state[0] + 1)])
    def row_mapping(table, index):
        events.append(producer)
        return {'REPORT_ID': 1, 'GROUP': 'A' if state[0] == 1 else 'POPULATION'}
    monkeypatch.setattr(RowTable, producer, {'__getitem__': getitem, 'iter_rows': iter_rows, 'row_mapping': row_mapping}[producer])
    try:
        dialog.tabular_load_result = loaded
        rows = ((1, 'A'), (2, 'A'), (3, 'A')) if producer == 'row_mapping' else ((1, 'A'),)
        dialog.df_for_grouping = RowTable(rows, ('REPORT_ID', 'GROUP'))
        assert dialog._tabular_grouping_has_population() is True
        state[0] = 3
        assert dialog._tabular_grouping_has_population() is (producer == 'row_mapping')
        assert events == [producer] * (6 if producer == 'row_mapping' else 2)
    finally:
        _dispose_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_t23a_f1_native_group_cache_reuses_qualified_payload():
    _app()
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        dialog.df_for_grouping = RowTable(((1, 'A'),), ('REPORT_ID', 'GROUP'))
        first = dialog._tabular_group_values()
        assert first == ('A',)
        assert dialog._tabular_group_values() is first
    finally:
        _dispose_dialog(dialog)


@pytest.mark.parametrize("outcome", ["completed", "completed with warnings", "cancelled", "failed"])
def test_w1_csv_last_run_survives_completion(monkeypatch, tmp_path, outcome):
    _app()
    import metroliza.ui.export_dialog as export_ui
    path = tmp_path / "summary.html"
    path.touch()
    completion_calls, opened, revealed = [], [], []
    monkeypatch.setattr(export_ui, "show_export_result_message", lambda *a, **kw: completion_calls.append(kw))
    monkeypatch.setattr(export_ui.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr(export_ui, "reveal_file_in_explorer", lambda file: revealed.append(file))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: warnings.append(a[1]))
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    try:
        result = types.SimpleNamespace(html_dashboard_path=str(path), workbook_path="",
                                       html_dashboard_chart_count=3, row_count=42, metric_count=2)
        if outcome.startswith("completed"):
            result.diagnostics = (types.SimpleNamespace(severity="warning"),) if "warnings" in outcome else ()
            dialog.on_analytics_finished(result)
        elif outcome == "cancelled":
            dialog.on_analytics_cancelled("Cancelled")
        else:
            dialog.on_analytics_error("Failed")
        row = dialog.last_result_row
        assert not row.isHidden()
        assert f"Last run · {outcome}" in row.summary.text()
        if outcome.startswith("completed"):
            assert "Rows analyzed: 42" in row.summary.text()
            assert "Metrics: 2" in row.summary.text()
            assert path.name in row.summary.text()
            assert completion_calls[-1]["artifacts"] == (path,)
            buttons = {button.text(): button for button in row.findChildren(export_ui.QPushButton)}
            assert set(buttons) == {"Open dashboard", "Show in folder", "Copy paths"}
            for button in buttons.values():
                button.click()
            assert [url.toLocalFile() for url in opened] == [str(path)]
            assert revealed == [path]
            assert QApplication.clipboard().text() == str(path.absolute())
            replacement = tmp_path / "replacement.html"
            replacement.write_text("replacement", encoding="utf-8")
            replacement.replace(path)
            QApplication.clipboard().setText("previous")
            buttons["Copy paths"].click()
            assert QApplication.clipboard().text() == "previous"
            assert warnings == ["Output changed"]
        else:
            assert not row.findChildren(export_ui.QPushButton)
    finally:
        _dispose_dialog(dialog)


@pytest.mark.parametrize(
    ("source_kind", "manual"),
    [(SOURCE_TABULAR_FILE, "csv_summary"), (SOURCE_PRODUCTION_CACHE, "production_analysis")],
)
def test_analytics_f1_opens_its_own_manual(monkeypatch, source_kind, manual) -> None:
    """F1 must not open the Export manual that is listed first in the Help menu."""
    from PyQt6.QtGui import QKeySequence

    _app()
    opened = []
    # Patch the help_menu copy this dialog module actually uses: earlier stub-heavy suites can
    # leave a different module object under metroliza.ui.help_menu (a real call would block).
    dialog_module = sys.modules[IndustrialAnalyticsDialog.__module__]
    help_globals = dialog_module.attach_help_menu_to_layout.__globals__
    monkeypatch.setitem(help_globals, "open_manual", lambda _owner, key: opened.append(key) or True)
    dialog = IndustrialAnalyticsDialog(source_kind=source_kind)
    try:
        f1_actions = [
            action for action in dialog.actions()
            if action.shortcut() == QKeySequence("F1")
        ]
        assert len(f1_actions) == 1
        f1_actions[0].trigger()
        assert opened == [manual]
        menu_keys = [action.text() for action in dialog.help_menu.actions()]
        assert menu_keys[0] == "Export manual"  # menu order unchanged
    finally:
        _dispose_dialog(dialog)


@pytest.mark.parametrize("group_before_filter", [True, False], ids=["group-first-workbook", "filter-first-html"])
def test_csv_filters_groups_typed_preview_and_exports_the_same_rows(tmp_path, monkeypatch, group_before_filter):
    import json

    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtTest import QTest

    from metroliza.shared.typed_filter import FilterPreview
    from metroliza.ui import export_dialog, tabular_analytics_filter_dialog as filters

    app = _app()
    source = tmp_path / "readings.csv"
    source.write_text(
        "Part;Measured Date;Line;Station;Size mm;Size mm;Size!mm\n"
        "A;2026-02-15;LineNorth;Bench A;10,2;2,5;90,1\n"
        "B;2026-02-16;EXCLUDED_CATEGORY_123;Bench B;10,3;9,5;90,2\n"
        "C;2026-02-17;LineSouth;Bench C;10,4;3,5;90,3\n",
        encoding="utf-8",
    )
    messages, receipts, failures = [], [], []
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: messages.append(text))
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)

    def enter_typed_filter(typed):
        preview_key = Qt.Key.Key_Return if group_before_filter else Qt.Key.Key_Enter
        acceptances = []
        typed.accepted.connect(lambda: acceptances.append(True))
        assert not typed.apply_button.isEnabled()
        for index in range(typed.field_combo.count()):
            if "Size mm (occurrence 2)" in typed.field_combo.itemText(index):
                typed.field_combo.setCurrentIndex(index)
                break
        else:
            pytest.fail("Duplicate source occurrence missing from typed filter catalog")
        rule = typed.field_combo.currentData() + " < 4"
        typed.expression_input.setText(typed.field_combo.currentData() + ' = "invalid number"')
        QTest.keyClick(typed.expression_input, preview_key)
        assert typed.result_preview is None
        assert not typed.apply_button.isEnabled()
        assert not acceptances
        typed.expression_input.setText(rule)
        QTest.keyClick(typed.expression_input, preview_key)
        assert typed.isVisible()
        assert not acceptances
        receipts.append(typed.result_preview)
        assert typed.apply_button.isEnabled()
        typed.expression_input.setText(rule + " and > 3")
        assert not typed.apply_button.isEnabled()
        typed.expression_input.setText(rule)
        QTest.keyClick(typed.expression_input, preview_key)
        assert typed.isVisible()
        typed.apply_button.click()
        assert acceptances == [True]

    def drive_typed_filter():
        typed = app.activeModalWidget()
        try:
            assert isinstance(typed, filters.TabularTypedFilterDialog)
            enter_typed_filter(typed)
        except BaseException as exc:
            failures.append(exc)
            if typed is not None:
                typed.reject()

    def open_typed_filter():
        legacy = app.activeModalWidget()
        try:
            assert isinstance(legacy, filters.TabularAnalyticsFilterDialog)
            assert legacy.typed_filter_button.isEnabled()
            QTimer.singleShot(0, drive_typed_filter)
            legacy.typed_filter_button.click()
        except BaseException as exc:
            failures.append(exc)
            if legacy is not None:
                legacy.reject()

    def select_group(field):
        index = dialog.group_field_combo.findData(field)
        assert index > 0
        dialog.group_field_combo.setCurrentIndex(index)
        dialog.group_field_combo.activated.emit(index)

    try:
        dialog.input_file = str(source)
        dashboard = tmp_path / "typed.html"
        workbook = tmp_path / "typed.xlsx"
        dialog.output_dashboard_file = str(dashboard)
        dialog.output_workbook_file = str(workbook)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        dialog.workbook_checkbox.setChecked(group_before_filter)
        dialog.time_series_checkbox.setChecked(True)
        if group_before_filter:
            select_group("line")
        QTimer.singleShot(0, open_typed_filter)
        dialog.filters_button.click()
        assert not failures, failures
        assert receipts == [FilterPreview(2, (1, 3))]
        assert dialog._tabular_filtered_row_count() == 2
        assert not dialog.save_recipe_button.isEnabled()
        assert not dialog.edit_groups_button.isEnabled()
        assert dialog.group_field_combo.isEnabled()
        if not group_before_filter:
            select_group("line")
            assert dialog._tabular_filtered_row_count() == 2
        assert dialog._build_analytics_request().aggregation_state.group_fields == ("line",)
        assert not dialog.column_types_button.isEnabled()
        assert dialog.start_button.isEnabled()
        dialog.start_button.click()
        _finish_analytics(dialog)
        assert not messages
        assert dashboard.is_file()
        contents = dashboard.read_text(encoding="utf-8")
        assert "Applied the typed CSV/Excel row filter." in contents
        assert "all 2 rows rendered" in contents
        assert all(category in contents for category in ("LineNorth", "LineSouth"))
        assert "EXCLUDED_CATEGORY_123" not in contents
        charts_payload = contents.split('<script id="production-dashboard-charts" type="application/json">', 1)[1]
        charts = json.loads(charts_payload.split("</script>", 1)[0])
        plot = next(chart["plotly_spec"] for chart in charts if chart["id"] == "time-series-size_mm_2")
        assert {trace["name"]: (trace["x"], trace["y"]) for trace in plot["data"]} == {
            "LineNorth": (["2026-02-15T00:00:00+00:00"], [2.5]),
            "LineSouth": (["2026-02-17T00:00:00+00:00"], [3.5]),
        }
        if group_before_filter:
            with pd.ExcelFile(workbook) as result:
                table = pd.read_excel(result, sheet_name="Table Data")
                assert table["source_row_number"].tolist() == [1, 3]
                assert table["size_mm_2"].tolist() == [2.5, 3.5]
                assert table["line"].tolist() == ["LineNorth", "LineSouth"]
                aggregates = pd.read_excel(result, sheet_name="Aggregates")
                assert set(aggregates["line"]) == {"LineNorth", "LineSouth"}
            original = (dashboard.read_bytes(), workbook.read_bytes())
            _choose_analytics_collision(
                dialog, "replace", (), before_choice=lambda: select_group("station"),
            )
            assert dialog.analytics_thread is None
            assert messages == ["Settings changed while choosing outputs. Review the scope and generate again."]
            assert (dashboard.read_bytes(), workbook.read_bytes()) == original
            select_group("line")
        else:
            assert not workbook.exists()
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        assert not dialog.start_button.isEnabled()
        assert "new preview" in dialog.readiness_label.text()
        dialog.clear_filter_button.click()
        assert dialog.start_button.isEnabled()
    finally:
        _dispose_dialog(dialog)


def test_mixed_inputs_offer_path_free_file_grouping_and_keep_manual_groups_exclusive(tmp_path):
    from PyQt6.QtCore import QTimer

    from metroliza.ui.tabular_analytics_filter_dialog import TabularAnalyticsFilterDialog

    app = _app()
    paths = []
    for directory, rows in (("private-a", "A,1.5\nB,2.5\n"), ("private-b", "C,3.5\nD,4.5\n")):
        folder = tmp_path / directory
        folder.mkdir()
        source = folder / "readings.csv"
        source.write_text("Part,Reading\n" + rows, encoding="utf-8")
        paths.append(str(source))
    dialog = IndustrialAnalyticsDialog(source_kind=SOURCE_TABULAR_FILE)
    observed = []

    def inspect_filter_dialog():
        modal = app.activeModalWidget()
        if not isinstance(modal, TabularAnalyticsFilterDialog):
            return
        observed.append((modal.typed_filter_button.isEnabled(), modal.typed_filter_button.toolTip()))
        modal.reject()

    try:
        dialog.input_file = paths[0]
        dialog.input_files = tuple(paths)
        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        combo = dialog.group_field_combo
        index = combo.findData("source_file")
        assert index > 0
        assert combo.currentData() == ""
        assert not dialog.grouping_applied
        assert dialog.tabular_load_result.row_table["source_file"].tolist() == [
            "readings.csv", "readings.csv", "readings (2).csv", "readings (2).csv",
        ]

        dialog.set_df_for_grouping(pd.DataFrame({"REPORT_ID": [1], "GROUP": ["Manually selected"]}))
        dialog.set_grouping_applied(True)
        dialog._sync_ui_state()
        assert not combo.isEnabled()
        QTimer.singleShot(0, inspect_filter_dialog)
        dialog.filters_button.click()
        assert observed and not observed[0][0] and "manual groups" in observed[0][1]
        assert dialog.grouping_applied

        dialog.clear_groups_button.click()
        assert combo.isEnabled()
        combo.setCurrentIndex(index)
        combo.activated.emit(index)
        assert not dialog.grouping_applied
        assert dialog._build_analytics_request().aggregation_state.group_fields == ("source_file",)

        dialog.load_metrics()
        _wait_for_tabular_load(dialog)
        assert combo.currentData() == "source_file"
        assert not dialog.grouping_applied
    finally:
        _dispose_dialog(dialog)
