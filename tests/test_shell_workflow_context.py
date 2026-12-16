"""Shell ownership, task presentation and action semantics (#945)."""

from types import SimpleNamespace

import pandas as pd
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QMessageBox

from metroliza.industrial.industrial_workers import IndustrialAnalyticsThread
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.tabular.tabular_analytics_service import load_tabular_analytics_file
from metroliza.ui import export_dialog
from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog
from metroliza.ui.modify_db import ModifyDB
from metroliza.ui.ui_tasks import UiTaskController, UiTaskState
from metroliza.ui.window_coordinator import WindowContextPolicy
from metroliza.ui.workspace_context import WorkspaceField
from tests.test_export_dialog_behavior import _build_dialog
from tests.test_filter_dialog_behavior import _build_dialog as build_filter
from tests.test_output_request_presentation import _ExportThread
from tests.test_report_workspace_shell import (
    app as app, prepare_review, reports as reports, wait_until, window as window, workspace_idle,
)


def test_reports_task_carries_reviewed_source_to_completion(app, window, reports):
    host, source, database = prepare_review(app, window, reports)
    assert host.directory_text_label.accessibleName() == "Source (directory or archive): [Ctrl+Shift+D] – report path"
    assert host.database_text_label.accessibleName() == "Database: [Ctrl+D] – report destination path"
    host.parse_button.click()
    wait_until(app, workspace_idle(host))
    text = host.report_planner.outcome.toPlainText()
    assert f"Source: {source}" in text and f"Database: {database}" in text
    assert isinstance(host.workflow_task, UiTaskController)
    assert host.workflow_task.state is UiTaskState.SUCCEEDED
    assert host.workflow_task.outcome.message in text


def test_export_single_terminal_and_request_identity(app, tmp_path, monkeypatch):
    database = str(tmp_path / "accepted.db")
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=database)
    thread = _ExportThread()
    notices = []
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: thread)
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kw: notices.append(args))
    try:
        dialog.excel_file = tmp_path / "result.xlsx"
        dialog.show_loading_screen()
        thread.update_progress.emit(41)
        assert dialog.loading_bar.value() == 41
        thread.canceled.emit()
        thread.completed.emit(None)
        assert len(notices) == 1
        assert dialog.workflow_task.state is UiTaskState.CANCELLED
        assert notices[0][3] == dialog.workflow_task.outcome.message
        assert dialog.workflow_task.progress == 41
        thread.update_progress.emit(89)
        assert dialog.workflow_task.progress == 41
        thread.finished.emit()
        assert dialog._update_database_context(str(tmp_path / "later.db"))
        assert "Database: accepted.db" in dialog.last_result_row.summary.text()
        assert database in dialog.last_result_row.summary.toolTip()
    finally:
        if dialog.export_thread is not None:
            thread.finished.emit()
        dialog.close()


def test_sheet_belongs_to_submitted_result_and_duplicate_signal_is_ignored(app, tmp_path, monkeypatch):
    source = tmp_path / "measurements.xlsx"
    pd.DataFrame({"Length mm": [2, 4]}).to_excel(source, sheet_name="Line B", index=False)
    loaded = load_tabular_analytics_file(source, sheet_name="Line B")
    dialog = IndustrialAnalyticsDialog(source_kind="tabular_file", input_file=str(source), tabular_load_result=loaded)
    monkeypatch.setattr(IndustrialAnalyticsThread, "start", lambda self: None)
    notices = []
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: notices.append(args))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: notices.append(args))
    try:
        dialog.output_dashboard_file = str(tmp_path / "out.html")
        dialog.show_loading_screen()
        worker = dialog.analytics_thread
        assert "Sheet: Line B" in dialog.request_summary_label.text()
        worker.update_label.emit("Preparing dashboard")
        assert dialog.loading_label.text() == dialog.workflow_task.progress_text == "Preparing dashboard"
        output = tmp_path / "out.html"
        output.touch()
        worker.result_ready.emit(SimpleNamespace(
            html_dashboard_path=str(output), workbook_path="", row_count=2, metric_count=1,
            html_dashboard_chart_count=1, diagnostics=(SimpleNamespace(severity="warning"),),
        ))
        worker.error_occurred.emit("late error")
        worker.finished.emit()
        assert len(notices) == 1
        task = dialog.workflow_task
        assert task.state is UiTaskState.SUCCEEDED and task.outcome.issues
        assert task.outcome.artifacts[0].path == output
        assert task.outcome.message == notices[0][3]
        assert "completed with warnings" in dialog.last_result_row.summary.text()
        assert "measurements.xlsx" in dialog.last_result_row.summary.text()
        assert "Sheet: Line B" in dialog.last_result_row.summary.text()
        assert str(source) in dialog.last_result_row.summary.accessibleDescription()
    finally:
        if dialog.analytics_thread is not None:
            dialog.analytics_thread.finished.emit()
        dialog.close()


def test_csv_launcher_shows_own_sheet_across_reports_changes(window, tmp_path):
    csv = window.launch_csv_summary_dialog()
    csv.input_file = str(tmp_path / "line.xlsx")
    csv.input_files = (csv.input_file,)
    csv.input_file_field.setText(csv.input_file)
    csv.sheet_name_combo.addItem("Second", "Second")
    csv.sheet_name_combo.setCurrentIndex(1)
    label = window._module_context_labels["csv_summary"]
    assert "Sheet: Second" in label.text()
    assert window.set_db_file(str(tmp_path / "different.db"))
    assert "Sheet: Second" in label.text() and "different.db" not in label.text()
    assert label.textFormat() is Qt.TextFormat.PlainText


@pytest.mark.parametrize("reject", [True, False])
def test_database_switch_reports_actual_window_disposition(window, tmp_path, reject):
    previous, current = (str(tmp_path / name) for name in ("before.db", "after.db"))
    assert window.set_db_file(previous)
    class Owner(QDialog):
        db_file = previous
        block_close = False

        def update_db_file(self, path):
            self.db_file = path
            return True

        def closeEvent(self, event):
            if self.block_close:
                event.ignore()
            else:
                super().closeEvent(event)

    for name in ("export", "modify_database", "industrial_data", "csv_summary"):
        widget = window._open_coordinated_window(
            name, lambda snapshot: Owner(window),
            context_policy={"modify_database": WindowContextPolicy.CLOSE,
                            "industrial_data": WindowContextPolicy.UPDATE}.get(name, WindowContextPolicy.KEEP),
            context_fields=frozenset() if name == "csv_summary" else frozenset({WorkspaceField.DATABASE_FILE}),
            context_updater=lambda dialog, snapshot: setattr(dialog, "db_file", snapshot.database_file),
        )
        if name == "modify_database":
            editor = widget
            editor.block_close = reject
    assert window.set_db_file(current)
    notice = window.database_change_label
    assert notice.isVisible()
    assert "Export: previous database" in notice.text()
    assert "Industrial Data: updated" in notice.text()
    assert "CSV Summary: independent" in notice.text()
    assert ("Modify Database: close pending" if reject else "Modify Database: closed") in notice.text()
    assert editor.isVisible() == reject
    if reject:
        editor.block_close = False


def test_realtime_storage_identifies_actual_database_after_rebind(window, tmp_path):
    first, second = (str(tmp_path / name) for name in ("first.db", "second.db"))
    for path in (first, second):
        ensure_report_schema(path)
    assert window.set_db_file(first)
    window.launch_realtime_industrial_monitoring_dialog()
    monitor = window.realtime_monitoring_dialog
    assert "first.db" in monitor.storage_lifecycle_label.text()
    assert window.set_db_file(second)
    assert "second.db" in monitor.storage_lifecycle_label.text()
    assert second in monitor.storage_lifecycle_label.toolTip()
    assert monitor.windowTitle() == "Realtime Monitor"
    assert monitor.windowTitle() in window.realtime_monitoring_action.statusTip()


def test_footer_roles_distinguish_draft_write_close_and_stop(app, tmp_path, monkeypatch):
    draft, editor, export = build_filter(monkeypatch), ModifyDB(), _build_dialog(monkeypatch, tmp_path)
    try:
        assert draft.apply_button.property("workflowAction") == "apply-draft"
        assert editor.apply_button.property("workflowAction") == "save"
        assert "Save" in editor.apply_button.text().replace("&", "")
        assert editor.cancel_button.property("workflowAction") == "close"
        assert export.close_button.property("workflowAction") == "close"
        assert export.stop_export_button.property("workflowAction") == "stop"
        assert not export.stop_export_button.isDefault()
        assert "Database" in export.database_text_label.accessibleDescription()
        assert "Output workbook" in export.excel_file_text_label.accessibleDescription()
        export.preset_combobox.setCurrentText("HTML dashboard only")
        export.apply_preset_button.click()
        assert "Dashboard" in export.excel_file_text_label.accessibleDescription()
    finally:
        for dialog in (draft, editor, export):
            dialog.close()


def test_cache_heading_and_launcher_follow_local_cache_without_changing_reports(window, tmp_path, monkeypatch):
    from metroliza.ui.industrial_data_dialog import IndustrialDataDialog

    monkeypatch.setattr(IndustrialDataDialog, "_start_oznak_status_check", lambda self: None)
    database = str(tmp_path / "reports.sqlite")
    ensure_report_schema(database)
    assert window.set_db_file(database)
    window.launch_industrial_data_dialog()
    dialog = window.industrial_data_dialog
    try:
        dialog.use_temporary_cache()
        assert window.db_file == database and dialog.db_file != database
        label = window._module_context_labels["industrial_data"]
        assert dialog.db_file in label.text()
        assert dialog.db_file in dialog.cache_context_label.toolTip()
        assert not dialog.content_scroll.isAncestorOf(dialog.cache_context_label)
    finally:
        dialog.close()


def test_missing_terminal_is_unknown_and_next_run_owns_its_progress(app, monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "input.db"))
    first, second = _ExportThread(), _ExportThread()
    workers = iter((first, second))
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: next(workers))
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: None)
    try:
        dialog.excel_file = tmp_path / "result.xlsx"
        dialog.show_loading_screen()
        first.finished.emit()
        assert "failed" in dialog.last_result_row.summary.text()
        assert "No completion evidence" in dialog.last_result_row.summary.text()
        assert dialog.workflow_task.state is UiTaskState.FAILED
        dialog.show_loading_screen()
        second.update_progress.emit(10)
        first.update_progress.emit(90)
        first.canceled.emit()
        assert dialog.workflow_task.progress == 10 and dialog.workflow_task.is_active
        second.canceled.emit()
        assert dialog.workflow_task.state is UiTaskState.CANCELLED
    finally:
        if dialog.export_thread is not None:
            dialog.export_thread.finished.emit()
        dialog.close()


def test_import_launch_failure_finishes_its_own_task(app, window, reports, monkeypatch):
    from metroliza.ui.parsing_dialog import ParseReportsThread

    host, source, database = prepare_review(app, window, reports)
    errors = []

    def refuse_start(_worker):
        raise RuntimeError("synthetic start failure")

    monkeypatch.setattr(host, "log_and_exit", errors.append)
    monkeypatch.setattr(ParseReportsThread, "start", refuse_start)
    host.parse_button.click()
    assert errors and host.parse_thread is None
    assert host.workflow_task.state is UiTaskState.FAILED
    text = host.report_planner.outcome.toPlainText()
    assert str(source) in text and str(database) in text and "could not start" in text
    assert "synthetic start failure" not in text


def test_export_launch_failure_preserves_context_without_claiming_output(app, monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "input.db"))
    worker = _ExportThread()
    errors = []

    def refuse_start():
        raise RuntimeError("synthetic start failure")

    monkeypatch.setattr(dialog, "log_and_exit", errors.append)
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: worker)
    monkeypatch.setattr(worker, "start", refuse_start)
    try:
        dialog.excel_file = tmp_path / "result.xlsx"
        dialog.show_loading_screen()
        assert errors and dialog.export_thread is None
        assert dialog.workflow_task.state is UiTaskState.FAILED
        assert dialog.workflow_task.outcome.paths == ()
        assert "input.db" in dialog.last_result_row.summary.text()
        assert "could not start" in dialog.last_result_row.summary.text()
    finally:
        dialog.close()


def test_cleanup_error_does_not_follow_the_next_export(app, monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "input.db"))
    first, second = _ExportThread(), _ExportThread()
    workers = iter((first, second))
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: next(workers))
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: None)
    try:
        dialog.excel_file = tmp_path / "result.xlsx"
        dialog.show_loading_screen()
        first.canceled.emit()
        first.error_occurred.emit("cleanup after first export")
        assert dialog.export_error_message == "cleanup after first export"
        first.finished.emit()
        dialog.show_loading_screen()
        assert dialog.export_thread is second
        assert dialog.export_error_message is None
        second.canceled.emit()
    finally:
        if dialog.export_thread is not None:
            dialog.export_thread.finished.emit()
        dialog.close()
