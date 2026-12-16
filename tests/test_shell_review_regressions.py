"""Review regressions for workspace transitions and export evidence (#945)."""

import ast
from pathlib import Path
import re
from time import monotonic
from zipfile import is_zipfile

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox

from metroliza.exporting import export_data_thread
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_outcomes import ExportRunStatus
from metroliza.exporting.google_drive_export import GoogleDriveExportError
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.ui import export_dialog
from metroliza.ui.industrial_data_dialog import IndustrialDataDialog
from metroliza.ui.ui_tasks import UiTaskController, UiTaskState
from metroliza.ui.window_coordinator import WindowContextPolicy, WindowCoordinator
from metroliza.ui.workspace_context import WorkspaceContext, WorkspaceField
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture
from tests.test_export_dialog_behavior import _build_dialog
from tests.test_industrial_cache_lifecycle import _populate_cache
from tests.test_output_request_presentation import _ExportThread
from tests.test_report_workspace_shell import app as app, window as window


def test_retired_ui_and_manual_terms():
    root = Path(__file__).resolve().parents[1]
    retired = re.compile(
        r"\bIndustrial data\b|\bParser profiles\b|\bReal-?time [Ii]ndustrial [Mm]onitoring\b"
        r"|\bRealtime monitor(?:ing)?\b|\btemporary session DB\b|\bExport output path\b"
        r"|\bApply includes all pending changes\b|\bapplying changes\b|\bApplying changes\b"
        r"|\b[Uu]napplied (?:database|table) changes\b"
    )
    files = [*(root / "src/metroliza/ui").rglob("*.py"),
             root / "src/metroliza/industrial/realtime/realtime_dashboard_service.py"]
    violations = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and retired.search(node.value):
                violations.append((path.name, node.lineno, retired.search(node.value).group()))
    for path in (root / "docs/user_manual").rglob("*.md"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if match := retired.search(line):
                violations.append((path.name, number, match.group()))
    assert not violations, violations


def test_tools_captions_match_launchers_and_dialog(window):
    for action, name in ((window.industrial_data_action, "Industrial Data"),
                         (window.realtime_monitoring_action, "Realtime Monitor"),
                         (window.parser_profiles_action, "Parser Profiles")):
        assert action.text() == name + "..."
        assert action.iconText() == name and name in action.statusTip()


@pytest.mark.parametrize("google", [False, True], ids=["local", "google-fallback"])
@pytest.mark.parametrize("when", ["finalize", "cleanup"])
def test_real_export_late_stop_retains_published_workbook(app, tmp_path, monkeypatch, google, when):
    database, _ = build_headless_report_analysis_fixture(tmp_path)
    output = tmp_path / "survivor.xlsx"
    request = ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(output)),
        options=ExportOptions(export_target="google_sheets_drive_convert" if google else "excel_xlsx"),
    )
    worker = export_data_thread.ExportDataThread(request)
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=database)
    dialog.excel_file = output
    events, notices, uploads = [], [], []
    emit_stage = worker._emit_stage_progress
    cleanup = worker._cleanup_export_resources

    def stop_after_publication():
        assert is_zipfile(output)
        events.append("stop")
        worker.stop_exporting()

    def stage(name, fraction=1.0):
        emit_stage(name, fraction)
        if name == "finalize" and fraction == 1.0 and when == "finalize":
            stop_after_publication()

    def cleanup_and_stop():
        result = cleanup()
        if when == "cleanup":
            stop_after_publication()
        return result

    def offline_fallback(*args, **kwargs):
        uploads.append(True)
        raise GoogleDriveExportError("synthetic conversion failure")

    monkeypatch.setattr(export_data_thread, "upload_and_convert_workbook", offline_fallback)
    monkeypatch.setattr(worker, "_emit_stage_progress", stage)
    monkeypatch.setattr(worker, "_cleanup_export_resources", cleanup_and_stop)
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda _: worker)
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kw: notices.append(kw))
    worker.canceled.connect(lambda: events.append("cancelled"))
    worker.completed.connect(lambda: events.append("completed"))
    worker.error_occurred.connect(lambda _: events.append("error"))
    # Execute the real worker synchronously. QThread normally emits finished after run returns.
    monkeypatch.setattr(worker, "start", lambda: None)
    try:
        dialog._start_export_worker(request, monotonic())
        worker.run()
        worker.finished.emit()
        assert uploads == ([True] if google else [])
        assert events == ["stop", "cancelled"]
        assert worker.export_run_result.status is ExportRunStatus.CANCELLED
        assert dialog.workflow_task.state is UiTaskState.CANCELLED
        assert dialog.workflow_task.outcome.paths == (output,)
        assert len(notices) == 1 and notices[0]["artifacts"] == (output,)
        assert output.name in dialog.last_result_row.summary.text()
        assert is_zipfile(output)
    finally:
        dialog.close()


def test_stopping_task_forwards_progress_until_actual_terminal(app):
    task = UiTaskController()
    progress, texts = [], []
    task.progress_changed.connect(progress.append)
    task.text_changed.connect(texts.append)
    task.start()
    task.report_progress(7)
    assert task.request_cancel()
    task.report_progress(55)
    task.report_text("Closing workbook")
    assert progress == [7, 55]
    assert "Stopping" in texts[-1] and "Closing workbook" in texts[-1]
    assert task.cancel()
    task.report_text("stale")
    task.report_progress(99)
    assert progress == [7, 55] and task.progress_text == texts[-1] and "stale" not in texts


def test_export_retirement_poll_is_owned_by_dialog(app, tmp_path, monkeypatch):
    dialog = _build_dialog(monkeypatch, tmp_path)
    worker = _ExportThread()
    dialog.export_thread = worker
    monkeypatch.setattr(export_dialog, "native_thread_done_now", lambda thread: False)
    try:
        dialog._retire_export_worker(worker)
        timers = [t for t in dialog.children() if isinstance(t, QTimer) and t.interval() == 10 and t.isActive()]
        assert len(timers) == 1 and timers[0].isSingleShot()
    finally:
        dialog.export_thread = None
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(timers[0])


def test_nested_source_change_does_not_skip_database_owners(app):
    context = WorkspaceContext()
    coordinator = WindowCoordinator(context)
    seen, changes = [], []
    coordinator.database_switch_finished.connect(lambda snap, result: changes.append((snap, result)))

    def nested(widget, snapshot):
        context.set_source_directory("nested")

    for name, update in (("first", nested), ("next", lambda widget, snap: seen.append(snap))):
        coordinator.open_modeless(name, lambda snapshot: QDialog(), context_policy=WindowContextPolicy.UPDATE,
                                   context_fields=frozenset({WorkspaceField.DATABASE_FILE}), context_updater=update)
    try:
        context.set_database_file("selected.db")
        assert seen == [context.snapshot]
        assert changes == [(context.snapshot, {"first": "updated", "next": "updated"})]
    finally:
        coordinator.close_all()


def test_reports_disposition_tracks_actual_owner(window, tmp_path, monkeypatch):
    reports = window.launch_parsing_dialog()
    monkeypatch.setattr(reports, "apply_workspace_snapshot", lambda snapshot: None)
    window.launch_csv_summary_dialog()
    assert window.set_db_file(str(tmp_path / "next.db"))
    assert reports.db_file != window.db_file
    assert "Reports: previous database" in window.database_change_label.text()


def test_clearing_selection_keeps_realtime_store_without_resolution_warning(window, tmp_path):
    db = str(tmp_path / "durable.db")
    ensure_report_schema(db)
    assert window.set_db_file(db)
    window.launch_realtime_industrial_monitoring_dialog()
    assert window.set_db_file(None)
    assert window.realtime_monitoring_dialog.db_file == db
    assert "Realtime Monitor: kept current database" in window.database_change_label.text()
    assert "resolve" not in window.database_change_label.text()


@pytest.mark.parametrize("industrial", [True, False], ids=["industrial", "realtime"])
def test_real_window_refuses_switch_without_losing_temporary_data(window, tmp_path, monkeypatch, industrial):
    destination = str(tmp_path / "new.db")
    ensure_report_schema(destination)
    monkeypatch.setattr(IndustrialDataDialog, "_start_oznak_status_check", lambda self: None)
    if industrial:
        window.launch_industrial_data_dialog()
        owner = window.industrial_data_dialog
    else:
        window.launch_realtime_industrial_monitoring_dialog()
        owner = window.realtime_monitoring_dialog
    original = owner.db_file
    _populate_cache(original)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Cancel)
    try:
        changed = window.set_db_file(destination)
        assert owner.db_file == original and Path(original).exists()
        if industrial:
            assert not changed and window.db_file is None
            assert "Industrial Data" in window.workspace_notice_label.text()
            assert "cancelled" in window.workspace_notice_label.text()
        else:
            assert changed and window.db_file == destination
            assert "Realtime Monitor: previous database" in window.database_change_label.text()
            assert "Reports: updated" not in window.database_change_label.text()
    finally:
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Discard)
        window.close()


def test_accessible_paths_match_visible_roles(app, tmp_path, monkeypatch):
    from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog

    export = _build_dialog(monkeypatch, tmp_path)
    csv = IndustrialAnalyticsDialog(source_kind="tabular_file")
    try:
        assert export.database_text_label.accessibleName() == "Export source database"
        assert export.excel_file_text_label.accessibleName() == "Output workbook – export path"
        export.preset_combobox.setCurrentText("HTML dashboard only")
        export.apply_preset_button.click()
        assert export.excel_file_text_label.accessibleName() == "Dashboard – export path"
        assert csv.input_file_field.accessibleName() == "Source (CSV or Excel)"
        assert csv.dashboard_path_field.accessibleName() == "Dashboard"
        assert csv.workbook_path_field.accessibleName() == "Output workbook"
    finally:
        export.close()
        csv.close()


def test_grouping_footer_distinguishes_draft_actions(app, tmp_path):
    from metroliza.ui.data_grouping import DataGrouping

    database, _ = build_headless_report_analysis_fixture(tmp_path)
    grouping = DataGrouping(db_file=database)
    try:
        assert grouping.cancel_button.property("workflowAction") == "cancel-draft"
        assert grouping.use_grouping_button.property("workflowAction") == "apply-draft"
    finally:
        grouping.close()


def test_progress_cancel_names_the_task_and_requests_stop(app):
    from PyQt6.QtWidgets import QPushButton
    from metroliza.ui.worker_progress_dialog import create_worker_progress_dialog, dismiss_worker_progress_dialog

    requests = []
    progress, *_ = create_worker_progress_dialog(
        None, window_title="Import reports", initial_status_text="Reading", on_cancel=lambda: requests.append(True),
    )
    try:
        cancel = progress.findChild(QPushButton)
        assert cancel.accessibleName() == "Cancel Import reports"
        assert cancel.property("workflowAction") == "stop"
        assert not cancel.isDefault() and not cancel.autoDefault()
        cancel.click()
        assert requests == [True]
    finally:
        dismiss_worker_progress_dialog(progress)


def test_stopping_export_keeps_live_progress_in_dialog(app, tmp_path, monkeypatch):
    worker = _ExportThread()
    monkeypatch.setattr(worker, "isRunning", lambda: True)
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: worker)
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: None)
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "input.db"))
    try:
        dialog.excel_file = tmp_path / "out.xlsx"
        dialog.show_loading_screen()
        dialog.stop_exporting()
        assert worker.stopped
        worker.update_label.emit("Flushing output")
        worker.update_progress.emit(87)
        assert dialog.loading_bar.value() == 87
        assert dialog.loading_label.text() == dialog.workflow_task.progress_text
        assert "Stopping" in dialog.loading_label.text() and "Flushing output" in dialog.loading_label.text()
    finally:
        worker.canceled.emit()
        worker.finished.emit()
        dialog.close()
