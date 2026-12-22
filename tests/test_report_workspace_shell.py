"""The production MainWindow owns one real report workflow across navigation."""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import os
import shutil
import sqlite3
import subprocess
import sys
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QObject, QSettings, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QKeySequence, QPalette, QShortcut
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton, QVBoxLayout

from metroliza.shared.file_identity import volume_and_file
from metroliza.ui.main_window import MainWindow
from metroliza.ui.shortcuts import plain_text
from metroliza.ui.ui_preferences import UiPreferences
from metroliza.ui import help_menu, ui_theme_tokens
from metroliza.ui.ui_foundation import apply_metroliza_application_theme
from tests.test_report_planner_integration import reports as reports, wait_until


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    preferences = UiPreferences(QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat))
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    window = MainWindow("synthetic", None, ui_preferences=preferences)
    window.show()
    app.processEvents()
    yield window
    host = window.reports_workspace
    workers = tuple(worker for worker in (host.preflight_thread, host.parse_thread) if worker is not None)
    host._request_active_worker_cancellation()
    for worker in workers:
        assert worker.wait(20000)
    for worker in tuple(host._metadata_threads):  # the automatic metadata read (#1100)
        assert worker.wait(20000)
    app.processEvents()
    window.industrial_data_dialog = None
    window.close()
    window.deleteLater()
    for worker in workers:
        worker.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(window)


def workspace_idle(host):
    """No report worker is active, including the automatic metadata read of a review (#1100)."""

    return lambda: host.can_change_workspace() and host.metadata_thread is None


def prepare_review(app, window, reports):
    source, database = reports
    assert window.set_directory(str(source))
    assert window.set_db_file(str(database))
    host = window.launch_parsing_dialog()
    host.scan_button.click()
    wait_until(app, workspace_idle(host))
    assert host.report_planner.model.counts["ready"] == 5
    assert all(row.state != "pending" for row in host.report_planner.model.selected_metadata_rows())
    assert not database.exists()
    return host, source, database


def assert_reports_theme(app, window, host, *, dark_mode):
    palette = ui_theme_tokens.theme_tokens(dark_mode=dark_mode)
    role = QPalette.ColorRole

    def color(widget, color_role, group=QPalette.ColorGroup.Active):
        return widget.palette().color(group, color_role).name().upper()

    assert host.styleSheet() == "", "Embedded Reports must inherit the current application theme"
    assert color(window.reports_page, role.Window) == palette["WINDOW_BACKGROUND"]
    assert color(host, role.Window) == palette["WINDOW_BACKGROUND"]
    assert color(host.directory_label, role.WindowText) == palette["TEXT_PRIMARY"]
    assert color(host.mode_guidance_label, role.WindowText) == palette["TEXT_SECONDARY"]
    assert color(host.readiness_label, role.WindowText) == palette["STATUS_COLORS"]["warning"][0]
    assert color(host.readiness_label, role.Window) == palette["STATUS_COLORS"]["warning"][1]

    planner = host.report_planner
    for control in (host.directory_button, planner.select_ready):
        assert color(control, role.Button) == palette["SURFACE_BACKGROUND"]
        assert color(control, role.ButtonText) == palette["TEXT_PRIMARY"]
    for control in (planner.search, planner.status_filter, planner.table):
        assert color(control, role.Base) == palette["SURFACE_BACKGROUND"]
        assert color(control, role.Text) == palette["TEXT_PRIMARY"]
    assert color(planner.table.horizontalHeader(), role.WindowText) == palette["TEXT_PRIMARY"]
    assert color(planner.table, role.Highlight) == ui_theme_tokens.SELECTED_ROW_BACKGROUND_FALLBACK
    assert ui_theme_tokens.contrast_ratio(
        color(planner.table, role.HighlightedText), color(planner.table, role.Highlight)
    ) >= 4.5
    for pane in (planner.details, planner.outcome, host.directory_text_label):
        assert pane.isReadOnly()
        assert color(pane, role.Base) == palette["SURFACE_MUTED_BACKGROUND"]
        assert color(pane, role.Text) == palette["TEXT_SECONDARY"]
        assert ui_theme_tokens.contrast_ratio(color(pane, role.Text), color(pane, role.Base)) >= 4.5
    assert not host.parse_button.isEnabled()
    assert color(host.parse_button, role.ButtonText, QPalette.ColorGroup.Disabled) == (
        palette["DISABLED_TEXT"]
    )
    assert palette["TEXT_PRIMARY"] in app.styleSheet()
    assert palette["SURFACE_MUTED_BACKGROUND"] in app.styleSheet()
    assert palette["BORDER_SUBTLE"] in app.styleSheet()


@pytest.mark.parametrize("initial,target", [("light", "dark"), ("dark", "light")])
def test_existing_reports_inherits_runtime_theme(app, window, initial, target):
    window._set_theme_mode(initial)
    host = window.launch_parsing_dialog()
    app.processEvents()

    window._set_theme_mode(target)
    app.processEvents()

    assert_reports_theme(app, window, host, dark_mode=target == "dark")


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_reports_created_after_theme_switch_inherits_theme(app, window, mode):
    assert window._reports_workspace is None
    window._set_theme_mode(mode)
    host = window.launch_parsing_dialog()
    app.processEvents()
    assert_reports_theme(app, window, host, dark_mode=mode == "dark")


def test_persisted_dark_theme_precedes_lazy_reports_creation(app, tmp_path):
    preferences = UiPreferences(QSettings(str(tmp_path / "persisted.ini"), QSettings.Format.IniFormat))
    preferences.set("theme/mode", "dark")
    window = MainWindow("synthetic", None, ui_preferences=preferences)
    try:
        assert window._reports_workspace is None
        window.show()
        app.processEvents()
        host = window.launch_parsing_dialog()
        app.processEvents()
        assert_reports_theme(app, window, host, dark_mode=True)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        apply_metroliza_application_theme(app, mode="system")


def test_embedded_reports_restores_system_high_contrast_and_system_theme(app, window):
    host = window.launch_parsing_dialog()
    window._set_theme_mode("dark")
    app.processEvents()
    assert_reports_theme(app, window, host, dark_mode=True)

    window._set_theme_mode("high_contrast")
    app.processEvents()
    assert host.styleSheet() == ""
    assert window.styleSheet() == ""
    assert host.palette().color(QPalette.ColorRole.Window) == app.palette().color(
        QPalette.ColorRole.Window
    )
    assert host.report_planner.search.palette().color(QPalette.ColorRole.Text) == app.palette().color(
        QPalette.ColorRole.Text
    )

    window._set_theme_mode("system")
    app.processEvents()
    assert host.styleSheet() == ""
    system_dark = ui_theme_tokens.is_dark_mode_base(
        app._metroliza_system_palette.color(QPalette.ColorRole.Window).name()
    )
    assert_reports_theme(app, window, host, dark_mode=system_dark)


@pytest.mark.parametrize("saved_page", ["home", "reports"])
def test_report_stack_initializes_after_first_paint_or_user_entry(tmp_path, saved_page):
    code = '''
import sys
from PyQt6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QSettings
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from metroliza.ui.main_window import MainWindow
from metroliza.ui.ui_preferences import UiPreferences
app = QApplication([])
preferences = UiPreferences(QSettings(sys.argv[1], QSettings.Format.IniFormat))
preferences.set("presentation/navigation/page", sys.argv[2])
class ObservedWindow(MainWindow):
    first_paint_seen = False
    report_stack_present_at_first_paint = None

    def paintEvent(self, event):
        if not self.first_paint_seen:
            self.report_stack_present_at_first_paint = "metroliza.ui.parsing_dialog" in sys.modules
            self.first_paint_seen = True
        super().paintEvent(event)

window = ObservedWindow("synthetic", None, ui_preferences=preferences)
try:
    assert "metroliza.ui.parsing_dialog" not in sys.modules, "Reports loaded before first paint"
    window.show()
    elapsed = QElapsedTimer()
    elapsed.start()
    while elapsed.elapsed() < 5000:
        QTest.qWait(10)
        if window.first_paint_seen and (sys.argv[2] == "home" or window._reports_workspace is not None):
            break
    assert window.first_paint_seen, "The window never painted"
    assert window.report_stack_present_at_first_paint is False, "Reports loaded before first paint"
    if sys.argv[2] == "home":
        assert "metroliza.ui.parsing_dialog" not in sys.modules
    else:
        assert window._reports_workspace is not None
    host = window.launch_parsing_dialog()
    assert window.launch_parsing_dialog() is host
    assert window.parsing_dialog is host
finally:
    window.close()
    window.deleteLater()
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
'''
    completed = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "startup.ini"), saved_page],
        env=os.environ.copy(), capture_output=True, text=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_home_has_one_recommended_action_and_reports_has_one_owner(window):
    host = window.reports_workspace
    assert window.parsing_dialog is host
    assert window.window_coordinator.get("parsing") is None
    assert [button for button in window.home_page.findChildren(QPushButton)
            if not button.isHidden() and not window.recipe_home.isAncestorOf(button)] == [
        window.home_next_action,
        window.home_archive_action,
        *(window._module_launch_buttons[page][0][0] for page in (
            "reports", "csv_summary", "industrial_data", "realtime_monitor", "parser_profiles", "tools"
        )),
    ]
    assert len([button for button in window.recipe_home.findChildren(QPushButton) if not button.isHidden()]) == 3
    for button in (window.modifydb_button, window.export_button, window.map_characteristics_button):
        assert window.reports_page.isAncestorOf(button)
        assert not window.home_page.isAncestorOf(button)
    for page in ("reports", "home", "tools", "reports"):
        window._show_workspace_page(page)
        assert window.reports_workspace is host
    assert window.launch_parsing_dialog() is host
    assert window.window_coordinator.get("parsing") is None
    assert window.home_next_action.toolTip() == "Choose a report folder, then continue in Reports. (Ctrl+Shift+D)"


def test_real_selected_import_survives_navigation_and_preserves_outcome(app, window, reports):
    host, _source, database = prepare_review(app, window, reports)
    planner = host.report_planner
    model = planner.model
    model.clear_selection()
    for row in (1, 3):
        model.setData(model.index(row, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    selected = model.selected_ids
    planner.search.setText("report-1")
    assert planner.proxy.rowCount() == 1
    for page in ("home", "tools", "reports"):
        window._show_workspace_page(page)
        assert window.reports_workspace.report_planner.model is model
        assert model.selected_ids == selected
        assert planner.search.text() == "report-1"
    host.parse_button.click()
    worker = host.parse_thread
    window._show_workspace_page("home")
    wait_until(app, workspace_idle(host))
    assert worker.last_parse_result.imported_files == 2
    with closing(sqlite3.connect(database)) as connection:
        assert set(connection.execute("SELECT file_name FROM source_file_locations")) == {
            ("report-1.pdf",), ("report-3.pdf",),
        }
        assert connection.execute("SELECT COUNT(*) FROM report_measurements").fetchone()[0] > 0
    outcome = planner.outcome.toPlainText()
    assert "Saved: 2 report files" in outcome
    assert not window.home_report_result.isHidden()
    window._show_workspace_page("tools")
    window.launch_parsing_dialog()
    assert planner.outcome.toPlainText() == outcome
    assert window.reports_workspace is host


def test_accepted_and_rejected_context_changes_keep_one_authority(app, window, reports, monkeypatch):
    host, source, database = prepare_review(app, window, reports)
    host.report_planner.show_outcome("Import outcome\nSaved: 2 report files")
    previous = window.workspace_context.snapshot
    rejected = database.with_name("rejected.db")
    window.industrial_data_dialog = SimpleNamespace(isVisible=lambda: True, update_db_file=lambda _path: False)
    monkeypatch.setattr("metroliza.ui.parsing_dialog.QFileDialog.getSaveFileName", lambda *_args: (str(rejected), ""))
    host.select_database()
    assert str(rejected) not in window.recent_locations.paths("databases")
    assert window.workspace_context.snapshot is previous
    assert window.db_file == host.db_file == str(database)
    assert host.report_planner.model.selected_count == 5
    window.industrial_data_dialog = None
    assert window.set_db_file(str(rejected))
    # Not created yet: recorded only once the file exists (after a successful import).
    assert str(rejected) not in window.recent_locations.paths("databases")
    assert window.db_file == host.db_file == str(rejected)
    assert host.directory == str(source)
    assert not host.report_planner.model.valid
    assert host.report_planner.model.selected_count == 0
    assert host.report_planner.outcome.toPlainText() == ""
    assert str(rejected) == window.database_path_field.text()


@pytest.mark.parametrize("stage", ["review", "import"])
def test_busy_owner_rejects_duplicate_context_and_defers_main_close(app, window, reports, monkeypatch, stage):
    from metroliza.parsing.preflight import ParsePreflightService
    from metroliza.reports.report_repository import ReportRepository

    entered, release = Event(), Event()
    if stage == "import":
        host, source, database = prepare_review(app, window, reports)
        target, name = ReportRepository, "import_report_if_absent"
    else:
        source, database = reports
        window.set_directory(str(source))
        window.set_db_file(str(database))
        host = window.launch_parsing_dialog()
        target, name = ParsePreflightService, "scan_source"
    original = getattr(target, name)

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, gated)
    try:
        (host.parse_button if stage == "import" else host.scan_button).click()
        wait_until(app, entered.is_set)
        worker = host.parse_thread if stage == "import" else host.preflight_thread
        progress = host.loading_dialog if stage == "import" else host.scan_loading_dialog
        assert progress.windowModality() == Qt.WindowModality.NonModal
        assert QApplication.activeModalWidget() is None
        snapshot = window.workspace_context.snapshot
        # Exercise real keyboard navigation while the operation is blocked.
        window.activateWindow()
        navigation = window.navigation_combo if window.navigation_combo.isVisible() else window.navigation_list
        navigation.setFocus()
        QTest.keyClick(navigation, Qt.Key.Key_Home)
        app.processEvents()
        assert window.workspace_stack.currentWidget() is window.home_page
        assert not window.home_cancel_report.isHidden()
        assert not window.enrich_metadata_action.isEnabled()
        window.on_metadata_enrichment_finished()
        assert not window.enrich_metadata_action.isEnabled()
        assert all(not button.isEnabled() for button in window._database_workflow_buttons)
        window.enrich_metadata_action.trigger()
        for button in window._database_workflow_buttons:
            button.click()
        for launch in (window.launch_metadata_enrichment, window.launch_modifydb_dialog,
                       window.launch_export_dialog, window.launch_characteristic_mapping_dialog,
                       window.launch_industrial_data_dialog, window.launch_realtime_industrial_monitoring_dialog):
            launch()
        assert window.metadata_enrichment_thread is None
        assert window.window_coordinator.open_window_ids == ()
        assert window.launch_parsing_dialog() is host
        host.scan_reports()
        host._import_reviewed_reports()
        assert (host.parse_thread if stage == "import" else host.preflight_thread) is worker
        assert window.set_directory(str(source / "other")) is False
        assert window.set_db_file(str(database.with_name("other.db"))) is False
        assert window.workspace_context.snapshot is snapshot
        window.file_menu.actions()[-1].trigger()
        assert window.isVisible()
        assert host.is_close_deferred()
        release.set()
        wait_until(app, lambda: host.can_change_workspace() and not window.isVisible())
        assert not worker.isRunning()
        assert window.enrich_metadata_action.isEnabled()
        assert all(button.isEnabled() for button in window._database_workflow_buttons)
    finally:
        release.set()


def test_existing_database_window_blocks_report_start_without_losing_its_work(app, window, reports):
    host, _source, database = prepare_review(app, window, reports)
    writer = QDialog(window)
    writer.db_file = str(database)
    button = QPushButton("Existing database action", writer)
    clicks = []
    button.clicked.connect(lambda: clicks.append(True))
    window.export_dialog = writer
    writer.show()
    app.processEvents()
    try:
        selected = host.report_planner.model.selected_ids
        host.scan_button.click()
        host.parse_button.click()
        assert host.can_change_workspace()
        assert host.report_planner.model.selected_ids == selected
        assert not database.exists()
        assert writer.isVisible() and button.isEnabled()
        assert clicks == []
        assert "Finish or close Export" in window.workspace_notice_label.text()
        writer.close()
        host.parse_button.click()
        wait_until(app, workspace_idle(host))
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
    finally:
        window.export_dialog = None
        writer.close()
        writer.deleteLater()


@pytest.mark.parametrize("workflow", ["export", "modifydb"])
@pytest.mark.parametrize("stage", ["review", "import"])
def test_preserved_window_cannot_switch_onto_active_report_database(app, window, reports, monkeypatch, workflow, stage):
    from metroliza.parsing.preflight import ParsePreflightService
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.ui import export_dialog

    source, database = reports
    database = database.with_suffix(".db")
    previous = database.with_name("previous.db")
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda _self: {})
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel)
    window.set_directory(str(source))
    window.set_db_file(str(previous))
    getattr(window, f"launch_{workflow}_dialog")()
    writer = getattr(window, f"{workflow}_dialog")
    assert writer.windowModality() == Qt.WindowModality.NonModal
    assert QApplication.activeModalWidget() is None
    if workflow == "modifydb":
        writer.populate_table(writer.reference_table, [("original", 1)])
        writer.reference_table.item(0, 1).setText("retained draft")
    else:
        writer.filter_query = "WHERE 1 = 0"
    assert window.set_db_file(str(database))
    assert writer.isVisible() and writer.db_file == str(previous)
    host = window.launch_parsing_dialog()
    if stage == "import":
        host.scan_button.click()
        wait_until(app, workspace_idle(host))
        assert host.report_planner.model.counts["ready"] == 5
    target, name = ((ReportRepository, "import_report_if_absent") if stage == "import"
                    else (ParsePreflightService, "scan_source"))
    original = getattr(target, name)
    entered, release = Event(), Event()

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, gated)
    monkeypatch.setattr("PyQt6.QtWidgets.QFileDialog.getOpenFileName", lambda *_args: (str(database), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
    try:
        (host.parse_button if stage == "import" else host.scan_button).click()
        wait_until(app, entered.is_set)
        snapshot = window.workspace_context.snapshot
        window.activateWindow()
        navigation = window.navigation_combo if window.navigation_combo.isVisible() else window.navigation_list
        navigation.setFocus()
        QTest.keyClick(navigation, Qt.Key.Key_Home)
        app.processEvents()
        assert window.workspace_stack.currentWidget() is window.home_page
        assert QApplication.activeModalWidget() is None
        writer.select_db_file()
        assert writer.db_file == str(previous)
        assert writer.isVisible() and writer.isEnabled()
        assert window.workspace_context.snapshot is snapshot
        if workflow == "modifydb":
            assert writer.reference_table.item(0, 1).text() == "retained draft"
            assert writer.has_pending_changes()
        else:
            assert writer.filter_query == "WHERE 1 = 0"
            assert writer._update_database_context(str(database)) is False
            assert writer.filter_query == "WHERE 1 = 0"
        release.set()
        wait_until(app, workspace_idle(host))
        if stage == "review":
            host.parse_button.click()
            wait_until(app, workspace_idle(host))
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
        writer.select_db_file()
        assert writer.db_file == str(database)
    finally:
        release.set()
        wait_until(app, workspace_idle(host))
        writer.close()


@pytest.mark.parametrize("stage", ["review", "import"])
def test_temporary_industrial_cache_cannot_rebind_to_active_report_database(app, window, reports, monkeypatch, stage):
    from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
    from metroliza.parsing.preflight import ParsePreflightService
    from metroliza.reports.report_repository import ReportRepository

    source, database = reports
    window.set_directory(str(source))
    window.set_db_file(str(database))
    window.launch_industrial_data_dialog()
    industrial = window.industrial_data_dialog
    industrial.use_temporary_cache()
    temporary = industrial.cache_target
    assert temporary.is_temporary and industrial.report_db_file is None
    assert window.db_file == industrial._workspace_db_file == str(database)
    repository = IndustrialDataRepository(temporary.cache_db_file)
    repository.upsert_source_profile(
        profile_key="synthetic", profile_name="Synthetic", source_db_alias="synthetic",
        database_type="sqlite", source_object_name="events",
    )
    host = window.launch_parsing_dialog()
    if stage == "import":
        host.scan_button.click()
        wait_until(app, workspace_idle(host))
        assert host.report_planner.model.counts["ready"] == 5
    target, name = ((ReportRepository, "import_report_if_absent") if stage == "import"
                    else (ParsePreflightService, "scan_source"))
    original = getattr(target, name)
    entered, release = Event(), Event()

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, gated)
    monkeypatch.setattr("PyQt6.QtWidgets.QFileDialog.getOpenFileName", lambda *_args: (str(database), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
    try:
        (host.parse_button if stage == "import" else host.scan_button).click()
        wait_until(app, entered.is_set)
        snapshot = window.workspace_context.snapshot
        # Selecting the already active database must not rebind a separate cache either.
        assert window.set_db_file(str(database)) is False
        assert industrial.cache_target is temporary
        industrial.select_database_file()
        assert industrial.cache_target is temporary
        assert industrial.db_file == temporary.cache_db_file and industrial.report_db_file is None
        assert window.workspace_context.snapshot is snapshot
        assert len(repository.list_source_profiles(include_disabled=True)) == 1
        release.set()
        wait_until(app, workspace_idle(host))
        if stage == "review":
            host.parse_button.click()
            wait_until(app, workspace_idle(host))
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
        industrial.select_database_file()
        assert industrial.db_file == str(database) and industrial.report_db_file == str(database)
    finally:
        release.set()
        wait_until(app, workspace_idle(host))
        industrial.close()



@pytest.mark.parametrize("workflow", ["industrial", "export", "modifydb"])
@pytest.mark.parametrize("stage", ["review", "import"])
@pytest.mark.parametrize("nested_entry", ["picker", "discard"])
def test_database_picker_rechecks_reports_started_in_nested_event_loop(app, window, reports, monkeypatch, workflow, stage, nested_entry):
    from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
    from metroliza.parsing.preflight import ParsePreflightService
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.ui import export_dialog, industrial_data_dialog

    source, database = reports
    database = database.with_suffix(".db")
    previous = database.with_name("previous.db")
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda _self: {})
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel)
    window.set_directory(str(source))
    window.set_db_file(str(database if workflow == "industrial" else previous))
    if workflow == "industrial":
        window.launch_industrial_data_dialog()
        writer = window.industrial_data_dialog
        writer.use_temporary_cache()
        previous_target = writer.cache_target
        previous_db = writer.db_file
        IndustrialDataRepository(previous_db).upsert_source_profile(
            profile_key="synthetic", profile_name="Synthetic", source_db_alias="synthetic",
            database_type="sqlite", source_object_name="events",
        )
    else:
        getattr(window, f"launch_{workflow}_dialog")()
        writer = getattr(window, f"{workflow}_dialog")
        previous_db = writer.db_file
        if workflow == "modifydb":
            writer.populate_table(writer.reference_table, [("original", 1)])
            writer.reference_table.item(0, 1).setText("retained draft")
        assert window.set_db_file(str(database))
    assert writer.isVisible() and writer.db_file == previous_db
    host = window.launch_parsing_dialog()
    if stage == "import":
        host.scan_button.click()
        wait_until(app, workspace_idle(host))
        assert host.report_planner.model.counts["ready"] == 5
    target, name = ((ReportRepository, "import_report_if_absent") if stage == "import"
                    else (ParsePreflightService, "scan_source"))
    original = getattr(target, name)
    entered, release = Event(), Event()
    picker_calls, nested_calls = [], []

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    def start_in_nested_loop():
        nested_calls.append(True)
        assert host.can_change_workspace()
        (host.parse_button if stage == "import" else host.scan_button).click()
        if workflow == "export" and nested_entry == "discard":
            assert host.can_change_workspace()
            assert not entered.is_set()
            assert window.statusBar().currentMessage() == "Report start was blocked during Export database selection."
        else:
            wait_until(app, entered.is_set)

    def picker(*_args):
        picker_calls.append(True)
        if nested_entry == "picker":
            start_in_nested_loop()
        return str(database), ""

    def discard(*_args):
        if nested_entry == "discard":
            start_in_nested_loop()
        return QMessageBox.StandardButton.Discard

    if workflow == "export" and nested_entry == "discard":
        class DraftWindow(QDialog):
            def closeEvent(self, event):
                start_in_nested_loop()
                event.accept()

        writer.filter_window = DraftWindow(writer)
        writer.filter_window.show()

    monkeypatch.setattr(target, name, gated)
    monkeypatch.setattr("PyQt6.QtWidgets.QFileDialog.getOpenFileName", picker)
    monkeypatch.setattr(QMessageBox, "question", discard)
    snapshot = window.workspace_context.snapshot
    try:
        if workflow == "industrial":
            writer.select_database_file()
            assert writer.cache_target is previous_target
            created = []
            create_target = industrial_data_dialog.create_temporary_industrial_cache_target

            def tracked_target():
                target = create_target()
                created.append(target)
                return target

            monkeypatch.setattr(industrial_data_dialog, "create_temporary_industrial_cache_target", tracked_target)
            assert writer.update_db_file(None) is False
            assert len(created) == 1
            assert not os.path.exists(created[0].cache_db_file)
            assert os.path.exists(previous_target.cache_db_file)
            assert writer.cache_target is previous_target
        else:
            writer.select_db_file()
        assert picker_calls == [True]
        assert nested_calls == [True]
        if workflow == "export" and nested_entry == "discard":
            assert host.can_change_workspace()
            assert writer.db_file == str(database)
            assert not writer.database_context_transition_active
            writer.close()
            release.set()
            (host.parse_button if stage == "import" else host.scan_button).click()
        else:
            assert not host.can_change_workspace()
            assert writer.db_file == previous_db
        assert window.workspace_context.snapshot is snapshot
        release.set()
        wait_until(app, workspace_idle(host))
        if stage == "review":
            host.parse_button.click()
            wait_until(app, workspace_idle(host))
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
        monkeypatch.setattr("PyQt6.QtWidgets.QFileDialog.getOpenFileName", lambda *_args: (str(database), ""))
        monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
        if workflow == "industrial":
            writer.select_database_file()
        elif not (workflow == "export" and nested_entry == "discard"):
            writer.select_db_file()
        assert writer.db_file == str(database)
    finally:
        release.set()
        wait_until(app, workspace_idle(host))
        monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
        if not sip.isdeleted(writer):
            writer.close()



@pytest.mark.parametrize("child_kind", ["filter", "grouping"])
@pytest.mark.parametrize("discard", [False, True])
@pytest.mark.parametrize("stage", ["review", "import"])
def test_export_context_transition_protects_real_child_drafts(app, window, reports, monkeypatch, child_kind, discard, stage):
    from metroliza.parsing.preflight import ParsePreflightService
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.ui import export_dialog

    source, database = reports
    previous = database.with_name("previous.db")
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda _self: {})
    window.set_directory(str(source))
    window.set_db_file(str(previous))
    window.launch_export_dialog()
    writer = window.export_dialog
    window.set_db_file(str(database))
    host = window.launch_parsing_dialog()
    if stage == "import":
        host.scan_button.click()
        wait_until(app, workspace_idle(host))
    getattr(writer, f"open_{child_kind}_window")()
    child = getattr(writer, f"{child_kind}_window")
    assert child.isVisible()
    if child_kind == "filter":
        child.expression_input.setText("MEAS > 1")
        assert child._is_dirty()
    else:
        # Export opens Grouping with a background load; its controls are enabled once loaded.
        wait_until(app, lambda: not child.is_loading_grouping())
        child.default_group = "RETAINED GROUP"
        assert child._is_grouping_dirty()
    target, name = ((ReportRepository, "import_report_if_absent") if stage == "import"
                    else (ParsePreflightService, "scan_source"))
    original = getattr(target, name)
    entered, release = Event(), Event()
    observations = []

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    def confirm(*_args):
        (host.parse_button if stage == "import" else host.scan_button).click()
        observations.append((host.can_change_workspace(), host.preflight_thread, host.parse_thread))
        return QMessageBox.StandardButton.Yes if discard else QMessageBox.StandardButton.No

    monkeypatch.setattr(target, name, gated)
    monkeypatch.setattr(QMessageBox, "question", confirm)
    selected = host.report_planner.model.selected_ids
    snapshot = window.workspace_context.snapshot
    notice = (window.workspace_notice_label.text(), window.workspace_notice_label.isVisible())
    try:
        accepted = writer._update_database_context(str(database))
        assert observations == [(True, None, None)]
        assert not entered.is_set()
        assert host.report_planner.model.selected_ids == selected
        assert window.workspace_context.snapshot is snapshot
        assert accepted is discard
        assert not writer.database_context_transition_active
        assert (window.workspace_notice_label.text(), window.workspace_notice_label.isVisible()) == notice
        assert window.statusBar().currentMessage() == "Report start was blocked during Export database selection."
        if discard:
            assert writer.db_file == str(database)
            assert getattr(writer, f"{child_kind}_window") is None
            writer.close()
        else:
            assert writer.db_file == str(previous)
            assert getattr(writer, f"{child_kind}_window") is child and child.isVisible()
            if child_kind == "filter":
                assert child.expression_input.text() == "MEAS > 1" and child._is_dirty()
            else:
                assert child.default_group == "RETAINED GROUP" and child._is_grouping_dirty()
        assert window._report_start_allowed()
        release.set()
        (host.parse_button if stage == "import" else host.scan_button).click()
        try:
            wait_until(app, workspace_idle(host))
        except AssertionError as error:
            worker = host.parse_thread if stage == "import" else host.preflight_thread
            raise AssertionError(
                "report_worker_terminal_timeout: "
                f"stage={stage} target_entered={entered.is_set()} "
                f"worker_present={worker is not None} "
                f"worker_running={worker.isRunning() if worker is not None else False} "
                f"parse_error={bool(host.parse_error_message)} "
                f"cancelled={host.parsing_canceled}"
            ) from error
        if stage == "review":
            host.parse_button.click()
            wait_until(app, workspace_idle(host))
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
    finally:
        active_failure = sys.exc_info()[0] is not None
        release.set()
        try:
            wait_until(app, workspace_idle(host))
        except AssertionError:
            if not active_failure:
                raise
        finally:
            monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
            if not sip.isdeleted(writer):
                writer.close()


def test_enrichment_on_another_database_serializes_real_report_import(app, window, reports, monkeypatch):
    from metroliza.parsing import metadata_enrichment_thread

    source, database = reports
    other = database.with_name("metadata.sqlite")
    entered, release = Event(), Event()
    original = metadata_enrichment_thread.discover_metadata_enrichment_work

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(metadata_enrichment_thread, "discover_metadata_enrichment_work", gated)
    window.set_directory(str(source))
    window.set_db_file(str(other))
    window.launch_metadata_enrichment()
    worker = window.metadata_enrichment_thread
    try:
        wait_until(app, entered.is_set)
        assert worker.db_file == str(other)
        assert window._report_start_allowed() is False
        assert window.set_db_file(str(database))
        host = window.launch_parsing_dialog()
        host.scan_button.click()
        assert host.preflight_thread is None
        assert not window._report_start_allowed()
        assert worker.isRunning() and worker.db_file == str(other)
        release.set()
        wait_until(app, lambda: window.metadata_enrichment_thread is None)
        host.scan_button.click()
        wait_until(app, workspace_idle(host))
        assert host.report_planner.model.counts["ready"] == 5
        host.parse_button.click()
        wait_until(app, workspace_idle(host))
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
        assert not worker.isRunning()
    finally:
        release.set()
        wait_until(app, lambda: window.metadata_enrichment_thread is None)
        assert worker.wait(20000)
        worker.deleteLater()


def _install_pdf_probe_for_test(monkeypatch, reports):
    """Hold real QThreads at open_report without entering PyMuPDF concurrently."""
    from metroliza.parsing.cmm_report_parser import CMMReportParser
    from metroliza.parsing.metadata_enrichment_thread import MetadataEnrichmentThread
    from tests.metadata_review_fakes import make_selection

    entered = {owner: Event() for owner in ("review", "enrichment")}
    release = {owner: Event() for owner in entered}
    active, overlaps = set(), []
    lock = Lock()

    def open_report(parser):
        owner = getattr(parser, "probe_owner", "review")
        with lock:
            if active:
                overlaps.append((owner, tuple(active)))
            active.add(owner)
        entered[owner].set()
        try:
            if not release[owner].wait(20):
                overlaps.append((owner, "probe timeout"))
        finally:
            with lock:
                active.discard(owner)

    def enrich(worker):
        parser = CMMReportParser(str(next(reports[0].glob("*.pdf"))), worker.db_file)
        parser.probe_owner = "enrichment"
        parser.open_report()

    monkeypatch.setattr(CMMReportParser, "open_report", open_report)
    monkeypatch.setattr(CMMReportParser, "extract_metadata", lambda _: make_selection({"reference": "SYNTHETIC"}))
    monkeypatch.setattr(MetadataEnrichmentThread, "run", enrich)
    return SimpleNamespace(entered=entered, release=release, overlaps=overlaps)


def _release_pdf_probe(app, window, probe):
    for gate in probe.release.values():
        gate.set()
    wait_until(app, lambda: not window.reports_workspace._metadata_workers_running())
    wait_until(app, lambda: window.metadata_enrichment_thread is None)


def _request_review_read(host, mode, review):
    if mode == "light":
        host.on_preflight_completed(review)  # automatic fast read after Review
    else:
        host.start_metadata_ocr()  # the planner's Read with OCR action
    return host.metadata_thread is not None


@pytest.mark.parametrize("mode", ["light", "complete"])
@pytest.mark.parametrize("retired", [False, True])
def test_shell_enrichment_waits_for_review_pdf_work(app, window, reports, monkeypatch, mode, retired):
    host, _source, _database = prepare_review(app, window, reports)
    review = host._preflight_result
    # Install only after preflight: its real PDF inspection is already complete.
    probe = _install_pdf_probe_for_test(monkeypatch, reports)
    try:
        monkeypatch.setattr(host, "_ocr_unavailable_reason", lambda: "")
        assert _request_review_read(host, mode, review)
        wait_until(app, probe.entered["review"].is_set)
        if retired:
            host._invalidate_preflight()
            assert host.metadata_thread is None and host._metadata_workers_running()
        window.launch_metadata_enrichment()
        assert window.metadata_enrichment_thread is None
        assert not window.enrich_metadata_action.isEnabled()
    finally:
        _release_pdf_probe(app, window, probe)
    window.launch_metadata_enrichment()
    wait_until(app, probe.entered["enrichment"].is_set)
    wait_until(app, lambda: window.metadata_enrichment_thread is None)
    assert not probe.overlaps


@pytest.mark.parametrize("mode", ["light", "complete"])
def test_shell_review_waits_for_enrichment_pdf_work(app, window, reports, monkeypatch, mode):
    host, _source, database = prepare_review(app, window, reports)
    review = host._preflight_result
    probe = _install_pdf_probe_for_test(monkeypatch, reports)
    try:
        monkeypatch.setattr(host, "_ocr_unavailable_reason", lambda: "")
        # Enrichment keeps running even after the selected database changes.
        window.launch_metadata_enrichment()
        wait_until(app, probe.entered["enrichment"].is_set)
        assert window.set_db_file(str(database.with_name("another.sqlite3")))
        review = replace(review, database_path=host.db_file)
        window.stop_metadata_enrichment()
        window.metadata_enrichment_thread.enrichment_finished.emit()
        assert not window.enrich_metadata_action.isEnabled()
        # An accepted review completion must also use the shell admission guard.
        host.on_preflight_completed(review)
        assert not _request_review_read(host, mode, review)
        assert host.metadata_thread is None
    finally:
        _release_pdf_probe(app, window, probe)
    assert _request_review_read(host, mode, review)
    wait_until(app, probe.entered["review"].is_set)
    wait_until(app, lambda: not host._metadata_workers_running())
    assert not probe.overlaps


def test_tools_shortcuts_open_named_workflows(window, monkeypatch):
    from metroliza.ui import industrial_analytics_dialog, industrial_data_dialog, parser_plugin_wizard

    calls = []
    class Tool(QDialog):
        def __init__(self, *_args, **_kwargs):
            super().__init__(window)
            calls.append(self)
        def exec(self):
            calls.append("csv")
            return 0
    for module, name in ((industrial_analytics_dialog, "IndustrialAnalyticsDialog"),
                         (industrial_data_dialog, "IndustrialDataDialog"),
                         (parser_plugin_wizard, "ParserPluginWizardDialog")):
        monkeypatch.setattr(module, name, Tool)
    window.csv_summary_action.trigger()
    assert "csv" not in calls
    assert window.window_coordinator.get("csv_summary").isVisible()
    for action, key in ((window.industrial_data_action, "industrial_data"),
                        (window.parser_profiles_action, "parser_profiles")):
        action.trigger()
        opened = window.window_coordinator.get(key)
        assert opened is not None and opened.isVisible()
        action.trigger()
        assert window.window_coordinator.get(key) is opened
        opened.close()
    calls.clear()
    monkeypatch.setattr(window, "launch_realtime_industrial_monitoring_dialog", lambda: calls.append("realtime"))
    window.realtime_monitoring_action.trigger()
    assert calls == ["realtime"]
    assert window.navigation_combo.findData("csv_summary") >= 0
    assert window.navigation_combo.findText("CSV Analytics") == -1


def test_optional_incident_action_is_normal_lazy_menu_binding(window, monkeypatch):
    from metroliza.ui import main_window

    action = window.diagnostic_incidents_action
    assert action in window.help_menu.actions()
    assert action.text() == "Diagnostic incidents…"
    monkeypatch.setattr(main_window.importlib.util, "find_spec", lambda _name: None)
    window._refresh_incident_action()
    assert not action.isEnabled()
    assert "unavailable" in action.toolTip()
    calls = []
    monkeypatch.setattr(main_window.importlib.util, "find_spec", lambda _name: object())

    def import_viewer(name):
        calls.append(name)
        return SimpleNamespace(open_incident_viewer=lambda parent: calls.append(parent))

    monkeypatch.setattr(main_window.importlib, "import_module", import_viewer)
    window._refresh_incident_action()
    assert action.isEnabled() and calls == []
    action.trigger()
    assert calls == ["metroliza.ui.incident_dialog", window]


@pytest.mark.parametrize("failure", [ImportError("private diagnostic text"), SyntaxError("private diagnostic text")])
def test_installed_broken_incident_feature_is_reported_not_absent(window, monkeypatch, failure):
    from metroliza.ui import main_window

    messages = []
    monkeypatch.setattr(main_window.importlib.util, "find_spec", lambda _name: object())
    window._refresh_incident_action()

    def broken(_name):
        raise failure

    monkeypatch.setattr(main_window.importlib, "import_module", broken)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args[2]))
    window.diagnostic_incidents_action.trigger()
    assert window.diagnostic_incidents_action.isEnabled()
    assert messages == ["The installed diagnostic feature could not be loaded."]


def test_file_menu_recent_acceptance_guards_and_clear(window, tmp_path, monkeypatch):
    menus = [action.text() for action in window.menuBar().actions()]
    assert menus == ["&File", "&Tools", "&View", "&Help"]
    assert [action.text() for action in window.file_menu.actions()] == [
        "Open database…", "Back up Reports database…", "Restore database copy…", "Choose report folder…",
        "Save workspace…", "Open workspace…",
        "Analysis history…", "Verify results bundle…", "Record analysis history",
        "Recent workspaces", "Recent databases", "Recent report folders",
        "Clear recent lists", "", "Exit",
    ]
    database = tmp_path / "accepted.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE parsed_reports (id INTEGER)")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr("metroliza.ui.main_window.QFileDialog.getOpenFileName", lambda *_: (str(database), ""))
    window.open_database_action.trigger()
    assert window.db_file == str(database)
    assert window.recent_locations.paths("databases") == [str(database)]
    assert window.recent_database_menu.actions()[0].toolTip() == str(database)
    assert window.recent_database_menu.actions()[0].statusTip() == str(database)
    assert window.recent_database_menu.actions()[0].text() == database.name
    host = window.reports_workspace
    monkeypatch.setattr(host, "can_change_workspace", lambda: False)
    window.choose_report_folder_action.trigger()
    assert window.directory is None
    assert window.recent_locations.paths("folders") == []
    monkeypatch.setattr(host, "can_change_workspace", lambda: True)
    monkeypatch.setattr("metroliza.ui.main_window.QFileDialog.getExistingDirectory", lambda *_: str(tmp_path))
    window.choose_report_folder_action.trigger()
    assert window.recent_locations.paths("folders") == [str(tmp_path)]
    database.unlink()
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args[2]))
    window.recent_database_menu.actions()[0].trigger()
    assert "Open database" in messages[-1]
    assert window.recent_locations.paths("databases") == []
    assert not database.exists()
    window.clear_recent_action.trigger()
    assert window.recent_locations.paths("folders") == []


def test_file_menu_history_choice_preserves_stale_output_tracking(window, tmp_path, monkeypatch):
    from metroliza.app.analysis_history_policy import history_recording_enabled

    class AnalysisSource(QObject):
        analysis_completed = pyqtSignal(dict)

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    action = window.record_analysis_history_action
    window.file_menu.aboutToShow.emit()
    assert action.isChecked()
    action.trigger()
    assert not action.isChecked()
    assert history_recording_enabled() is False

    source = AnalysisSource(window)
    stale = []
    source.last_result_row = SimpleNamespace(mark_source_changed=lambda: stale.append(True))
    window.export_dialog = source
    window._connect_analysis_history(source)
    database = tmp_path / "reports.sqlite"
    output = tmp_path / "result.html"
    output.write_text("<h1>Synthetic analysis</h1>", encoding="utf-8")
    receipt = {"kind": "reports", "source": str(database), "artifacts": [output]}
    source.analysis_completed.emit(receipt)
    assert source.last_analysis_source == str(database)
    window._after_database_edit(database)
    assert stale == [True]
    root = tmp_path / "metroliza"
    assert not (root / "analysis-history").exists()

    action.trigger()
    assert action.isChecked()
    assert history_recording_enabled() is True
    source.analysis_completed.emit(receipt)
    assert len(list((root / "analysis-history").glob("*.json"))) == 1
    window.export_dialog = None


def test_file_menu_restores_saved_history_choice_after_failed_write(window, tmp_path, monkeypatch):
    from metroliza.app import analysis_history_policy as policy

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    policy.set_history_recording_enabled(False)
    settings_root = tmp_path / "metroliza"
    before = {path.name: path.read_bytes() for path in settings_root.iterdir()}
    action = window.record_analysis_history_action
    window.file_menu.aboutToShow.emit()
    assert not action.isChecked()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))

    def refuse_replace(*args):
        raise PermissionError("private error details")

    monkeypatch.setattr(policy.os, "replace", refuse_replace)
    action.trigger()
    assert not action.isChecked()
    assert policy.history_recording_enabled() is False
    assert warnings == ["Could not save the analysis history setting."]
    assert {path.name: path.read_bytes() for path in settings_root.iterdir()} == before


def test_rejected_database_is_not_recorded(window, tmp_path):
    invalid = tmp_path / "invalid.sqlite"
    invalid.write_text("not SQLite")
    assert window.set_db_file(str(invalid)) is False
    assert window.db_file is None
    assert window.recent_locations.paths("databases") == []
    window.industrial_data_dialog = SimpleNamespace(isVisible=lambda: True, update_db_file=lambda _: False)
    assert window.set_db_file(str(tmp_path / "new.db")) is False
    assert window.recent_locations.paths("databases") == []


def test_workspace_menu_relinks_moved_files_in_one_snapshot(window, app, tmp_path, monkeypatch):
    from metroliza.ui import workspace_files

    source = tmp_path / "source"
    source.mkdir()
    (source / "sample.pdf").write_bytes(b"synthetic report")
    database = tmp_path / "workspace.db"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE reports (id INTEGER)")
    assert window.set_directory(str(source))
    assert window.set_db_file(str(database))
    window._show_workspace_page("reports")

    saved = tmp_path / "session.metroliza-workspace"
    monkeypatch.setattr(workspace_files.QFileDialog, "getSaveFileName", lambda *a, **kw: (str(saved), ""))
    window.save_workspace_action.trigger()
    commands = window._workspace_files()
    wait_until(app, lambda: commands.task is None)
    assert saved.is_file()

    moved_source = source.rename(tmp_path / "moved-reports")
    moved_database = database.rename(tmp_path / "moved.db")
    window.workspace_context.clear()
    window._show_workspace_page("home")
    snapshots = []
    window.workspace_context.snapshot_changed.connect(lambda snapshot, previous: snapshots.append(snapshot))
    files = iter((saved, moved_database))
    monkeypatch.setattr(workspace_files.QFileDialog, "getOpenFileName", lambda *_: (str(next(files)), ""))
    monkeypatch.setattr(workspace_files.QFileDialog, "getExistingDirectory", lambda *_: str(moved_source))
    window.open_workspace_action.trigger()
    wait_until(app, lambda: commands.task is None)

    assert len(snapshots) == 1
    assert snapshots[0].source_directory == str(moved_source)
    assert snapshots[0].database_file == str(moved_database)
    assert window.navigation_combo.currentData() == "reports"


def _create_workspace_reports(tmp_path, name, references):
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.reports.report_schema import ensure_report_schema
    from tests.test_1089_acceptance_analytics import _persist_report

    path = tmp_path / name
    ensure_report_schema(str(path))
    repository = ReportRepository(str(path))
    for number, reference in enumerate(references, start=1):
        _persist_report(repository, tmp_path, number=number, reference=reference, header="Width")
    return path


def _click_rule_button(editor, label):
    button = next(button for button in editor.findChildren(QPushButton) if button.text() == label)
    button.click()
    if label == "Preview":
        wait_until(QApplication.instance(), button.isEnabled)


def _edit_workspace_grouping(app, export, action):
    from metroliza.ui.report_grouping_rules_dialog import ReportGroupingRulesDialog

    export.group_button.click()
    grouping = export.grouping_window
    wait_until(app, lambda: not grouping.is_loading_grouping())
    errors = []

    def drive_modal():
        editor = grouping.findChild(ReportGroupingRulesDialog)
        try:
            assert isinstance(editor, ReportGroupingRulesDialog) and app.activeModalWidget() is editor
            action(editor)
        except BaseException as exc:
            errors.append(exc)
        finally:
            if isinstance(editor, ReportGroupingRulesDialog) and editor.isVisible():
                editor.reject()

    QTimer.singleShot(0, drive_modal)
    grouping.grouping_rules_button.click()
    if grouping.isVisible():
        grouping.cancel_button.click()
    if errors:
        raise errors[0]


def _save_workspace_menu(window, app, monkeypatch, path):
    from metroliza.ui import workspace_files

    monkeypatch.setattr(workspace_files.QFileDialog, "getSaveFileName", lambda *a, **kw: (str(path), ""))
    window.save_workspace_action.trigger()
    wait_until(app, lambda: window._workspace_files().task is None)
    assert path.is_file()


def _open_workspace_menu(window, app, monkeypatch, *paths):
    from metroliza.ui import workspace_files

    paths = iter(paths)
    unexpected = []

    def choose(_parent, title, *_args):
        path = next(paths, None)
        if path is None:
            unexpected.append(title)
            return "", ""
        return str(path), ""

    monkeypatch.setattr(workspace_files.QFileDialog, "getOpenFileName", choose)
    window.open_workspace_action.trigger()
    wait_until(app, lambda: window._workspace_files().task is None)
    assert not unexpected


def _keep_workspace_draft(editor):
    editor.name_input.setText("Supplier groups")
    editor.rules_table.item(0, 0).setText("Leading zero")
    editor.rules_table.item(0, 1).setText("#aAbBcC")
    editor.rules_table.item(0, 2).setText('Reference = "001"')
    _click_rule_button(editor, "Keep draft")


def test_recent_workspace_reuses_verified_open_and_session_dirty_state(window, app, tmp_path, monkeypatch):
    from metroliza.app import workspace_file
    from metroliza.app.recent_locations import RecentLocations
    from metroliza.app.workspace_session import WorkspaceSession
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui import workspace_files

    database = _create_workspace_reports(tmp_path, "axis.sqlite", ("A", "B"))
    assert window.set_db_file(str(database))
    window.launch_export_dialog(whole_database=True)
    export = window.export_dialog
    selection = FilterState(ax_values=("X",))
    export.set_filter_query(workspace_file.workspace_filter_query(selection))
    export.set_filter_state(selection)
    export.export_type_combobox.setCurrentText("Scatter")
    export.summary_plot_scale.setText("4")
    saved = tmp_path / "axis.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)
    commands = window._workspace_files()
    assert isinstance(commands.session, WorkspaceSession)
    assert isinstance(window.recent_locations, RecentLocations)
    assert not commands.dirty
    assert window.recent_locations.paths("workspaces") == [str(saved)]
    assert window.recent_workspace_menu.actions()[0].toolTip() == str(saved)

    export.export_type_combobox.setCurrentText("Line")
    assert commands.dirty
    export.clear_filters()
    export.summary_plot_scale.setText("0")
    opened = []
    read = workspace_file.read_workspace

    def observe_read(path):
        opened.append(Path(path))
        return read(path)

    monkeypatch.setattr(workspace_file, "read_workspace", observe_read)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    window.recent_workspace_menu.actions()[0].trigger()
    assert not opened and commands.task is None and commands.dirty
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    window.recent_workspace_menu.actions()[0].trigger()
    wait_until(app, lambda: commands.task is None)
    assert opened == [saved]
    assert export.filter_state == selection
    assert export.export_type_combobox.currentText() == "Scatter"
    assert export.summary_plot_scale.text() == "4"
    assert not commands.dirty
    with monkeypatch.context() as patch:
        patch.setattr(WorkspaceSession, "is_dirty", lambda *_: True)
        assert commands.dirty

    database.rename(tmp_path / "moved.sqlite")
    prompts = []

    def cancel_relink(_parent, title, *_args):
        prompts.append(title)
        return "", ""

    monkeypatch.setattr(workspace_files.QFileDialog, "getOpenFileName", cancel_relink)
    previous = commands.session
    window.recent_workspace_menu.actions()[0].trigger()
    wait_until(app, lambda: commands.task is None)
    assert opened == [saved, saved] and prompts == ["Locate axis.sqlite"]
    assert commands.session is previous and not database.exists()
    window.clear_recent_action.trigger()
    assert not window.recent_locations.paths("workspaces")
    assert not window.recent_workspace_menu.isEnabled()


@pytest.mark.parametrize("with_options", [True, False])
def test_restoring_rule_preview_preserves_analysis_intent_until_apply(
    window, app, tmp_path, monkeypatch, with_options,
):
    from metroliza.app.workspace_file import read_workspace, write_workspace
    from metroliza.exporting.contracts import ExportOptions, validate_export_options
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_grouping_rules import ReportGroupRule, ReportGroupingPreset
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui.workspace_context import WorkspaceSnapshot

    database = _create_workspace_reports(tmp_path, "axis.sqlite", ("A", "B"))
    saved = tmp_path / "rule.metroliza-workspace"
    draft = ReportGroupingPreset("Groups", (
        ReportGroupRule("1" * 32, "Batch A", "#336699", 'Reference = "A"'),
        ReportGroupRule("2" * 32, "Batch B", "#995522", 'Reference = "B"'),
    ))
    options = validate_export_options(ExportOptions(
        group_analysis_level="standard", generate_html_dashboard=True, export_type="scatter",
    )) if with_options else None
    write_workspace(
        saved, WorkspaceSnapshot(1, None, str(database)), "reports",
        report_grouping_draft=draft, database_binding=SQLiteFileBinding.capture(database),
        report_filter=FilterState(ax_values=("X",)), export_options=options,
    )
    _open_workspace_menu(window, app, monkeypatch, saved)
    export = window.export_dialog
    assert export.get_report_grouping_draft() == draft and export.df_for_grouping is None
    assert not window._workspace_files().dirty
    copy = tmp_path / "copy.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, copy)
    assert read_workspace(copy).export_options == options
    assert not window._workspace_files().dirty


@pytest.mark.parametrize("close_export", (False, True), ids=("existing_export", "fresh_export"))
def test_workspace_menu_reopens_the_only_nok_measurement_filter(window, app, tmp_path, monkeypatch, close_export):
    from metroliza.exporting.export_query_service import execute_export_query
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.shared.filter_state import FilterState

    database = _create_workspace_reports(tmp_path, "status.sqlite", ("OK", "NOK"))
    ReportRepository(str(database)).update_measurement_fields(2, {"outtol": 0.2})
    assert window.set_db_file(str(database))
    window.launch_export_dialog(whole_database=True)
    export = window.export_dialog
    export.open_filter_window()
    filters = export.filter_window
    wait_until(app, lambda: not filters._values_loading)
    filters.measurement_nok_button.click()
    filters.apply_button.click()
    assert export.filter_state == FilterState(status_code_values=("nok",))

    def selected_references():
        rows, columns = execute_export_query(str(database), export.get_filter_query())
        return [row[columns.index("REFERENCE")] for row in rows]

    assert selected_references() == ["NOK"]
    saved = tmp_path / "status.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)
    export.clear_filters()
    assert set(selected_references()) == {"OK", "NOK"}
    if close_export:
        assert export.close()
        wait_until(app, lambda: window.export_dialog is None)

    _open_workspace_menu(window, app, monkeypatch, saved)
    export = window.export_dialog
    assert selected_references() == ["NOK"]
    wire = json.loads(saved.read_bytes())
    assert wire["version"] == 4
    assert wire["state"]["report_analysis"] == {"filter": {"status_code_values": ["nok"]}}


def test_workspace_filter_requires_reopening_after_closing_a_different_export(window, app, tmp_path, monkeypatch):
    from metroliza.shared.filter_state import FilterState

    database = _create_workspace_reports(tmp_path, "status.sqlite", ("NOK",))
    other = _create_workspace_reports(tmp_path, "other.sqlite", ("Other",))
    saved = _saved_nok_workspace(tmp_path, database)
    assert window.set_db_file(str(other))
    window.export_button.click()
    export = window.export_dialog
    original_query = export.get_filter_query()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    snapshot = window.workspace_context.snapshot

    _open_workspace_menu(window, app, monkeypatch, saved)
    assert window.workspace_context.snapshot is snapshot
    assert window.export_dialog is export
    assert export.db_file == str(other)
    assert export.get_filter_query() == original_query
    assert export.filter_state is None
    assert any("Close Export for the other database" in warning for warning in warnings)

    assert export.close()
    wait_until(app, lambda: window.export_dialog is None)
    _open_workspace_menu(window, app, monkeypatch, saved)
    assert window.export_dialog.db_file == str(database)
    assert window.export_dialog.filter_state == FilterState(status_code_values=("nok",))


def _saved_nok_workspace(tmp_path, database):
    from metroliza.app.workspace_file import write_workspace
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui.workspace_context import WorkspaceSnapshot

    saved = tmp_path / "status.metroliza-workspace"
    write_workspace(saved, WorkspaceSnapshot(1, None, str(database)), "reports",
                    database_binding=SQLiteFileBinding.capture(database),
                    report_filter=FilterState(status_code_values=("nok",)))
    return saved


def test_workspace_filter_cannot_override_a_filter_edited_after_export_browse(window, app, tmp_path, monkeypatch):
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui import export_dialog

    original = _create_workspace_reports(tmp_path, "pinned.sqlite", ("Other",))
    saved_database = _create_workspace_reports(tmp_path, "saved.sqlite", ("NOK",))
    saved = _saved_nok_workspace(tmp_path, saved_database)
    assert window.set_db_file(str(original))
    window.export_button.click()
    export = window.export_dialog
    _open_workspace_menu(window, app, monkeypatch, saved)

    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName", lambda *_: (str(saved_database), ""))
    export.select_db_file()
    assert export.db_file == window.db_file == str(saved_database)
    export.open_filter_window()
    filters = export.filter_window
    wait_until(app, lambda: not filters._values_loading)
    filters.ax_list.findItems("X", Qt.MatchFlag.MatchExactly)[0].setSelected(True)
    filters.apply_button.click()
    assert export.filter_state == FilterState(ax_values=("X",))

    window.export_button.click()
    assert export.filter_state == FilterState(ax_values=("X",))


def test_open_workspace_accepts_the_verified_same_path_database_replacement(window, app, tmp_path, monkeypatch):
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.shared.filter_state import FilterState

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("NOK",))
    saved = _saved_nok_workspace(tmp_path, database)
    assert window.set_db_file(str(database))
    replacement = tmp_path / "replacement.sqlite"
    shutil.copyfile(database, replacement)
    replacement.replace(database)
    current = SQLiteFileBinding.capture(database)
    assert window._database_source_binding(str(database)) != current

    _open_workspace_menu(window, app, monkeypatch, saved)
    assert window._database_source_binding(str(database)) == current
    window.export_button.click()
    assert window.export_dialog.filter_state == FilterState(status_code_values=("nok",))
    assert window.export_dialog._allow_export_start()


def test_open_workspace_rechecks_filter_content_after_preparation(window, app, tmp_path, monkeypatch):
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.ui import workspace_files

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("NOK",))
    other = _create_workspace_reports(tmp_path, "different.sqlite", ("Other",))
    saved = _saved_nok_workspace(tmp_path, database)
    assert window.set_db_file(str(other))
    snapshot = window.workspace_context.snapshot
    prepare = workspace_files._prepare_workspace
    warnings = []

    def prepare_then_edit(path):
        prepared = prepare(path)
        ReportRepository(str(database)).update_measurement_fields(1, {"meas": 9.0})
        return prepared

    monkeypatch.setattr(workspace_files, "_prepare_workspace", prepare_then_edit)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    _open_workspace_menu(window, app, monkeypatch, saved)
    assert window.workspace_context.snapshot is snapshot
    assert window.export_dialog is None
    assert any("database changed" in warning for warning in warnings)


def test_restored_filter_refuses_export_after_pinned_database_is_replaced(window, app, tmp_path, monkeypatch):
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui import export_dialog

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("NOK",))
    other = _create_workspace_reports(tmp_path, "different.sqlite", ("Other",))
    saved = _saved_nok_workspace(tmp_path, database)
    _open_workspace_menu(window, app, monkeypatch, saved)
    window.export_button.click()
    export = window.export_dialog
    assert export.filter_state == FilterState(status_code_values=("nok",))
    assert window.set_db_file(str(other))
    assert export.db_file == str(database)
    replacement = tmp_path / "replacement.sqlite"
    shutil.copyfile(database, replacement)
    replacement.replace(database)
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *_: (str(tmp_path / "unpublished.xlsx"), ""))
    export.select_excel_file()
    monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *_: None)
    submissions = []
    monkeypatch.setattr(export, "_start_export_worker", lambda *args: submissions.append(args))
    assert export.export_button.isEnabled()
    export.export_button.click()
    assert submissions == []
    assert not (tmp_path / "unpublished.xlsx").exists()


@pytest.mark.parametrize("change_before_snapshot", (False, True), ids=("verified_read", "content_race"))
def test_workspace_filter_guards_the_actual_export_worker_read(
    window, app, tmp_path, monkeypatch, change_before_snapshot,
):
    from openpyxl import load_workbook
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.ui import export_dialog

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("OK", "NOK"))
    repository = ReportRepository(str(database))
    repository.update_measurement_fields(2, {"outtol": 0.2})
    saved = _saved_nok_workspace(tmp_path, database)
    _open_workspace_menu(window, app, monkeypatch, saved)
    export = window.export_dialog
    output = tmp_path / "guarded.xlsx"
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    export.select_excel_file()
    monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *_: None)
    submissions = []
    monkeypatch.setattr(export, "_start_export_worker", lambda request, _started: submissions.append(request))
    assert export.export_button.isEnabled()
    export.export_button.click()
    request, = submissions
    assert request.workspace_filter_source is export.workspace_filter_source
    worker = export_dialog.create_export_data_thread(request)
    errors = []
    worker.error_occurred.connect(errors.append)
    if change_before_snapshot:
        prepare = worker._prepare_export_snapshot

        def edit_then_read():
            repository.update_measurement_fields(2, {"meas": 9.0})
            prepare()

        monkeypatch.setattr(worker, "_prepare_export_snapshot", edit_then_read)
    worker.run()

    if change_before_snapshot:
        assert any("saved filter's database changed" in message for message in errors)
        assert not output.exists()
        return
    assert errors == []
    with closing(load_workbook(output, read_only=True)) as workbook:
        headers, *rows = tuple(workbook["MEASUREMENTS"].values)
    assert [row[headers.index("REFERENCE")] for row in rows] == ["NOK"]
    export.open_filter_window()
    filters = export.filter_window
    wait_until(app, lambda: not filters._values_loading)
    filters.apply_button.click()
    assert export.workspace_filter_source is None


def _submit_workspace_export(export, output, monkeypatch):
    from metroliza.ui import export_dialog

    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    export.select_excel_file()
    monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *_: None)
    monkeypatch.setattr(export, "_choose_output_collision", lambda *_: "replace")
    submissions = []
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(export, "_start_export_worker", lambda request, _started: submissions.append(request))
    assert export.export_button.isEnabled()
    export.export_button.click()
    assert len(submissions) == 1, (warnings, export.path_readiness_label.text(), export.parent().statusBar().currentMessage())
    request, = submissions
    assert request.workspace_filter_source is export.workspace_filter_source
    return export_dialog.create_export_data_thread(request)


def _link_test_database(alias, database):
    import errno

    try:
        alias.symlink_to(database)
    except OSError as error:
        if error.errno in {errno.EACCES, errno.EPERM, errno.ENOSYS, errno.ENOTSUP} or getattr(error, "winerror", None) == 1314:
            pytest.skip("This host does not allow creation of database symlinks")
        raise


def test_workspace_filter_cancel_preserves_only_nok_export(window, app, tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui.filter_values_loader import _RUNNING_LOADERS

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("OK", "NOK"))
    ReportRepository(str(database)).update_measurement_fields(2, {"outtol": 0.2})
    _open_workspace_menu(window, app, monkeypatch, _saved_nok_workspace(tmp_path, database))
    export = window.export_dialog
    source = export.workspace_filter_source
    source.require(database)

    export.open_filter_window()
    filters = export.filter_window
    wait_until(app, lambda: not filters._values_loading)
    assert not filters._values_error
    assert [filters.reference_list.item(index).text() for index in range(filters.reference_list.count())] == [
        "SELECT ALL", "NOK",
    ]
    filters.cancel_button.click()
    wait_until(app, lambda: not filters.isVisible() and not _RUNNING_LOADERS)
    assert export.filter_state == FilterState(status_code_values=("nok",))
    assert export.workspace_filter_source is source
    source.require(database)

    output = tmp_path / "after-cancel.xlsx"
    worker = _submit_workspace_export(export, output, monkeypatch)
    errors = []
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert errors == []
    with closing(load_workbook(output, read_only=True)) as workbook:
        headers, *rows = tuple(workbook["MEASUREMENTS"].values)
    assert [row[headers.index("REFERENCE")] for row in rows] == ["NOK"]


@pytest.mark.parametrize("failure", ("stale_workspace", "unrelated_error", "unbound_source_changed"))
def test_workspace_filter_choice_failure_shows_recovery(
    window, app, tmp_path, monkeypatch, caplog, failure,
):
    from metroliza.reports.db import DatabaseSourceChanged
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui import filter_values_loader

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("OK", "NOK"))
    ReportRepository(str(database)).update_measurement_fields(2, {"outtol": 0.2})
    saved = _saved_nok_workspace(tmp_path, database)
    _open_workspace_menu(window, app, monkeypatch, saved)
    export = window.export_dialog
    assert export.filter_state == FilterState(status_code_values=("nok",))
    assert export.workspace_filter_source is not None
    export.workspace_filter_source.require(database)
    if failure == "unbound_source_changed":
        export.clear_filters()
        assert export.workspace_filter_source is None
    source = export.workspace_filter_source
    query = export.get_filter_query()
    state = export.filter_state

    if failure == "stale_workspace":
        replacement = tmp_path / "replacement.sqlite"
        shutil.copyfile(database, replacement)
        replacement.replace(database)
        expected = "The saved filter's database changed. Reopen the workspace to retry."
    else:
        error = DatabaseSourceChanged if failure == "unbound_source_changed" else RuntimeError

        def fail(*_args, **_kwargs):
            raise error(f"Synthetic choice load failure for {database}")

        monkeypatch.setattr(filter_values_loader, "load_filter_values", fail)
        expected = "Unable to load filter values. Reopen the dialog to retry."

    export.open_filter_window()
    filters = export.filter_window
    wait_until(app, lambda: not filters._values_loading and not filter_values_loader._RUNNING_LOADERS)
    message = filters.filter_summary_label.text()
    assert not filters.apply_button.isEnabled()
    assert "saved.sqlite" not in message
    assert any(record.name == "metroliza.ui.filter_dialog" for record in caplog.records)
    filters.cancel_button.click()
    assert not filters.isVisible()
    assert export.get_filter_query() == query
    assert export.filter_state == state
    assert export.workspace_filter_source is source
    assert message == expected

    if failure == "stale_workspace":
        _open_workspace_menu(window, app, monkeypatch, saved)
        export = window.export_dialog
        recovered_source = export.workspace_filter_source
        assert recovered_source is not None and recovered_source is not source
        recovered_source.require(database)
        export.open_filter_window()
        filters = export.filter_window
        wait_until(app, lambda: not filters._values_loading and not filter_values_loader._RUNNING_LOADERS)
        assert filters.apply_button.isEnabled()
        assert filters.reference_list.findItems("NOK", Qt.MatchFlag.MatchExactly)
        filters.cancel_button.click()


@pytest.mark.parametrize("alias_mode", ("saved_absolute", "picked_alias", "retarget_pinned"))
def test_workspace_bound_worker_resolves_verified_database_alias(window, app, tmp_path, monkeypatch, alias_mode):
    from openpyxl import load_workbook
    from metroliza.reports.report_repository import ReportRepository

    documents = tmp_path / "documents"
    documents.mkdir()
    original = _create_workspace_reports(tmp_path, "saved.sqlite", ("OK", "NOK"))
    other = _create_workspace_reports(tmp_path, "other.sqlite", ("Other",))
    ReportRepository(str(original)).update_measurement_fields(2, {"outtol": 0.2})
    saved = _saved_nok_workspace(documents, original)
    relocated = original.rename(tmp_path / "relocated.sqlite")
    alias = tmp_path / "picked.sqlite" if alias_mode == "picked_alias" else original
    _link_test_database(alias, relocated)
    choices = (saved, alias) if alias_mode == "picked_alias" else (saved,)
    _open_workspace_menu(window, app, monkeypatch, *choices)
    export = window.export_dialog
    assert export.db_file == str(alias)
    assert export.workspace_filter_source.path == relocated.resolve()

    output = tmp_path / "alias.xlsx"
    if alias_mode == "retarget_pinned":
        assert window.set_db_file(str(other))
        assert export.db_file == str(alias)
    worker = _submit_workspace_export(export, output, monkeypatch)
    errors = []
    worker.error_occurred.connect(errors.append)
    if alias_mode == "retarget_pinned":
        alias.unlink()
        _link_test_database(alias, other)
    worker.run()

    if alias_mode == "retarget_pinned":
        assert any("saved filter's database changed" in message for message in errors)
        assert not output.exists()
        return
    assert errors == []
    with closing(load_workbook(output, read_only=True)) as workbook:
        headers, *rows = tuple(workbook["MEASUREMENTS"].values)
    assert [row[headers.index("REFERENCE")] for row in rows] == ["NOK"]


@pytest.mark.parametrize("change", ("wal_commit", "replacement", "html_wal_commit"))
def test_workspace_group_analysis_rejects_alias_revision_after_snapshot(window, app, tmp_path, monkeypatch, change):
    from openpyxl import load_workbook
    from metroliza.analytics import group_analysis_service
    from metroliza.reports.characteristic_alias_service import upsert_characteristic_alias
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.ui.export_dialog import ExportDialog

    load_dialog_config = ExportDialog._load_dialog_config

    def load_private_dialog_config(dialog):
        dialog.config_path = tmp_path / "export-dialog.json"
        return load_dialog_config(dialog)

    monkeypatch.setattr(ExportDialog, "_load_dialog_config", load_private_dialog_config)

    database = _create_workspace_reports(tmp_path, "saved.sqlite", ("REF", "REF"))
    repository = ReportRepository(str(database))
    for measurement_id in (1, 2):
        repository.update_measurement_fields(measurement_id, {"outtol": 0.2})
    upsert_characteristic_alias(str(database), "Width - X", "Original gauge", "global")
    saved = _saved_nok_workspace(tmp_path, database)
    _open_workspace_menu(window, app, monkeypatch, saved)
    export = window.export_dialog

    def apply_grouping(editor):
        editor.name_input.setText("Synthetic grouped scope")
        editor.rules_table.item(0, 0).setText("First part")
        editor.rules_table.item(0, 1).setText("#AABBCC")
        editor.rules_table.item(0, 2).setText('Part = "Part 1"')
        editor.default_checkbox.setChecked(True)
        _click_rule_button(editor, "Preview")
        assert editor.apply_button.isEnabled()
        _click_rule_button(editor, "Use rule grouping")

    _edit_workspace_grouping(app, export, apply_grouping)
    dashboard = tmp_path / "grouped_dashboard.html"
    html_only = change == "html_wal_commit"
    if html_only:
        export.preset_combobox.setCurrentIndex(export.preset_combobox.findData("html_dashboard_only"))
        export.apply_preset_button.click()
    assert export._selected_group_analysis_level() == "standard"
    assert export.workspace_filter_source is not None
    output = dashboard if html_only else tmp_path / "grouped.xlsx"
    worker = _submit_workspace_export(export, output, monkeypatch)
    assert worker.export_target == ("html_dashboard" if html_only else "excel_xlsx")
    worker.run()
    assets = tuple(sorted(tmp_path.glob("grouped_dashboard_assets.generation-*/*")))
    previous_outputs = {path: path.read_bytes() for path in (output, dashboard, *assets) if path.is_file()}
    assert b"Original gauge" in previous_outputs[dashboard]
    if not html_only:
        with closing(load_workbook(output, read_only=True)) as workbook:
            assert any("Original gauge" == value for row in workbook["Group Analysis"].values for value in row)

    worker = _submit_workspace_export(export, output, monkeypatch)
    errors = []
    worker.error_occurred.connect(errors.append)
    if change != "replacement":
        resolve = group_analysis_service.resolve_characteristic_aliases_bulk
        changed = []

        with closing(sqlite3.connect(database)) as writer:
            assert writer.execute("PRAGMA journal_mode").fetchone() == ("wal",)

            def resolve_then_commit(*args, **kwargs):
                result = resolve(*args, **kwargs)
                if not changed:
                    upsert_characteristic_alias(str(database), "Width - X", "Changed gauge", "global", connection=writer)
                    assert database.with_name(f"{database.name}-wal").stat().st_size > 0
                    changed.append(True)
                return result

            monkeypatch.setattr(group_analysis_service, "resolve_characteristic_aliases_bulk", resolve_then_commit)
            worker.run()
        assert changed
    else:
        replacement = tmp_path / "replacement.sqlite"
        shutil.copyfile(database, replacement)
        upsert_characteristic_alias(str(replacement), "Width - X", "Changed gauge", "global")
        write_groups = worker._write_group_analysis_outputs

        def replace_then_write(*args):
            try:
                replacement.replace(database)
            except PermissionError:
                if os.name != "nt":
                    raise
                upsert_characteristic_alias(str(database), "Width - X", "Changed gauge", "global")
            return write_groups(*args)

        monkeypatch.setattr(worker, "_write_group_analysis_outputs", replace_then_write)
        worker.run()

    current_outputs = {path: path.read_bytes() for path in previous_outputs}
    assert current_outputs == previous_outputs, {"changed_alias_published": b"Changed gauge" in current_outputs[dashboard]}
    assert tuple(sorted(tmp_path.glob("grouped_dashboard_assets.generation-*/*"))) == assets
    assert any("saved filter's database changed" in message for message in errors)


def test_workspace_menu_opens_copied_folder_without_relink(window, app, tmp_path, monkeypatch):
    from metroliza.reports.report_grouping_rules import ReportGroupRule, ReportGroupingPreset
    from metroliza.ui import workspace_files

    original = tmp_path / "original"
    source = original / "inputs"
    source.mkdir(parents=True)
    (source / "sample.pdf").write_bytes(b"synthetic report")
    database = _create_workspace_reports(original, "reports.sqlite", ("001", "1"))
    assert window.set_directory(str(source))
    assert window.set_db_file(str(database))
    draft = ReportGroupingPreset("Portable", (
        ReportGroupRule("3" * 32, "Leading zero", "#aAbBcC", 'Reference = "001"'),
    ))
    window.keep_report_grouping_draft(str(database), draft)
    window._show_workspace_page("reports")
    saved = original / "reports.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)
    wire = json.loads(saved.read_bytes())
    assert wire["version"] == 3
    assert wire["state"]["source"]["relative_path"] == "inputs"
    assert wire["state"]["database"]["relative_path"] == "reports.sqlite"

    copied = shutil.copytree(original, tmp_path / "copy")
    copied_file = copied / saved.name
    copied_database = copied / database.name
    assert copied_file.read_bytes() == saved.read_bytes()
    copied_database_bytes = copied_database.read_bytes()
    window._show_workspace_page("home")
    snapshots = []
    window.workspace_context.snapshot_changed.connect(lambda snapshot, previous: snapshots.append(snapshot))
    open_prompts = []
    folder_prompts = []
    warnings = []

    def choose_workspace(_parent, title, *_args):
        open_prompts.append(title)
        return (str(copied_file), "") if title == "Open workspace" else ("", "")

    def unexpected_folder(_parent, title, *_args):
        folder_prompts.append(title)
        return ""

    monkeypatch.setattr(workspace_files.QFileDialog, "getOpenFileName", choose_workspace)
    monkeypatch.setattr(workspace_files.QFileDialog, "getExistingDirectory", unexpected_folder)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    window.open_workspace_action.trigger()
    wait_until(app, lambda: window._workspace_files().task is None)

    assert open_prompts == ["Open workspace"]
    assert not folder_prompts
    assert not warnings
    assert len(snapshots) == 1
    assert snapshots[0].source_directory == str((copied / source.name).resolve())
    assert snapshots[0].database_file == str(copied_database.resolve())
    assert window.report_grouping_draft == draft
    assert window.navigation_combo.currentData() == "reports"

    first_open_bytes = copied_database.read_bytes()
    assert window.set_db_file(str(database))
    window._recovered_realtime_db_paths.clear()
    window._show_workspace_page("home")
    snapshots.clear()
    window.open_workspace_action.trigger()
    wait_until(app, lambda: window._workspace_files().task is None)

    assert open_prompts == ["Open workspace", "Open workspace"]
    assert not folder_prompts
    assert not warnings
    assert len(snapshots) == 1
    assert snapshots[0].database_file == str(copied_database.resolve())
    assert window.report_grouping_draft == draft
    assert window.navigation_combo.currentData() == "reports"
    assert first_open_bytes == copied_database_bytes == copied_database.read_bytes()


def test_workspace_menu_rejects_an_edited_absolute_database(window, app, tmp_path, monkeypatch):
    monkeypatch.setattr(window._workspace_files(), "_changed_input_choice", lambda _issue: "locate")
    database = _create_workspace_reports(tmp_path, "original.sqlite", ("Original",))
    other = _create_workspace_reports(tmp_path, "current.sqlite", ("Current",))
    documents = tmp_path / "documents"
    documents.mkdir()
    document = documents / "saved.metroliza-workspace"
    assert window.set_db_file(str(database))
    window._show_workspace_page("reports")
    _save_workspace_menu(window, app, monkeypatch, document)
    saved_location = json.loads(document.read_bytes())["state"]["database"]
    assert saved_location["path"] == str(database.resolve())

    assert window.set_db_file(str(other))
    window._show_workspace_page("home")
    current = window.workspace_context.snapshot
    inode = database.stat().st_ino
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE report_metadata SET reference = ?", ("Edited",))
    assert database.stat().st_ino == inode
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    _open_workspace_menu(window, app, monkeypatch, document, database)

    assert warnings == [
        "The selected location did not match the saved database. Choose the original or an unchanged copy."
    ]
    assert window.workspace_context.snapshot == current
    assert window.navigation_combo.currentData() == "home"


def test_workspace_menu_relinks_foreign_absolute_database_in_a_copied_folder(window, app, tmp_path, monkeypatch):
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_grouping_rules import ReportGroupRule, ReportGroupingPreset
    from metroliza.ui import workspace_files

    original = tmp_path / "original"
    source = original / "inputs"
    source.mkdir(parents=True)
    (source / "Z.pdf").write_bytes(b"synthetic report Z")
    (source / "a.pdf").write_bytes(b"synthetic report A")
    database = _create_workspace_reports(tmp_path, "original.sqlite", ("001", "1"))
    different = _create_workspace_reports(tmp_path, "different.sqlite", ("different",))
    assert window.set_directory(str(source))
    assert window.set_db_file(str(database))
    draft = ReportGroupingPreset("Portable", (
        ReportGroupRule("3" * 32, "Leading zero", "#aAbBcC", 'Reference = "001"'),
    ))
    window.keep_report_grouping_draft(str(database), draft)
    window._show_workspace_page("reports")
    document = original / "reports.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, document)

    copied = shutil.copytree(original, tmp_path / "copy")
    copied_document = copied / document.name
    copied_database = copied / "relinked.sqlite"
    shutil.copyfile(database, copied_database)
    copied_database_bytes = copied_database.read_bytes()
    wire = json.loads(copied_document.read_bytes())
    foreign_path = "/foreign/original.sqlite" if os.name == "nt" else r"C:\foreign\original.sqlite"
    assert not Path(foreign_path).is_absolute()
    assert wire["version"] == 3
    assert wire["state"]["source"]["relative_path"] == "inputs"
    saved_database = wire["state"]["database"]
    if os.name != "nt":
        # A naive native resolution would find an unchanged copy in the current directory.
        shutil.copyfile(database, tmp_path / foreign_path)
    monkeypatch.chdir(tmp_path)

    capture = SQLiteFileBinding.capture
    probed_paths = []

    def capture_native(path):
        probed_paths.append(path)
        assert path != foreign_path
        return capture(path)

    monkeypatch.setattr(SQLiteFileBinding, "capture", capture_native)
    window._show_workspace_page("home")
    retained_draft = replace(draft, name="Current draft")
    window.keep_report_grouping_draft(str(database), retained_draft)
    snapshots = []
    window.workspace_context.snapshot_changed.connect(lambda snapshot, previous: snapshots.append(snapshot))
    prompts = []
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(workspace_files.QFileDialog, "getExistingDirectory", lambda *_: pytest.fail("Source did not match"))

    def open_with(selection):
        paths = iter((copied_document, selection))

        def choose(_parent, title, *_args):
            prompts.append(title)
            return str(next(paths)), ""

        monkeypatch.setattr(workspace_files.QFileDialog, "getOpenFileName", choose)
        window.open_workspace_action.trigger()
        wait_until(app, lambda: window._workspace_files().task is None)

    # A native path with the recorded identity still needs its contents checked.
    monkeypatch.setattr(window._workspace_files(), "_changed_input_choice", lambda _issue: "locate")
    different_device, different_inode = volume_and_file(different.stat())
    wire["state"]["database"] = {
        **saved_database, "path": str(different), "device": different_device, "inode": different_inode,
    }
    copied_document.write_text(json.dumps(wire), encoding="utf-8")
    open_with("")
    assert prompts == ["Open workspace", "Locate different.sqlite"]
    assert probed_paths == [str(different)]
    assert not snapshots
    assert not warnings
    assert window.db_file == str(database)
    assert window.report_grouping_draft is retained_draft

    prompts.clear()
    probed_paths.clear()
    wire["state"]["database"] = {**saved_database, "path": foreign_path}
    document.write_text(json.dumps(wire), encoding="utf-8")
    shutil.copyfile(document, copied_document)
    assert copied_document.read_bytes() == document.read_bytes()
    open_with("")
    assert not snapshots
    assert not warnings
    assert not probed_paths
    assert window.db_file == str(database)
    assert window.report_grouping_draft is retained_draft
    open_with(different)
    assert not snapshots
    assert len(warnings) == 1
    assert "did not match the saved database" in warnings[0]
    open_with(copied_database)
    assert len(warnings) == 1
    assert prompts == ["Open workspace", "Locate original.sqlite"] * 3
    assert len(snapshots) == 1
    assert snapshots[0].source_directory == str((copied / source.name).resolve())
    assert snapshots[0].database_file == str(copied_database.resolve())
    assert window.report_grouping_draft == draft
    assert window.navigation_combo.currentData() == "reports"

    first_open_bytes = copied_database.read_bytes()
    assert window.set_db_file(str(database))
    window._recovered_realtime_db_paths.clear()
    window._show_workspace_page("home")
    snapshots.clear()
    prompts.clear()
    open_with(copied_database)

    assert len(warnings) == 1
    assert prompts == ["Open workspace", "Locate original.sqlite"]
    assert len(snapshots) == 1
    assert snapshots[0].database_file == str(copied_database.resolve())
    assert window.report_grouping_draft == draft
    assert window.navigation_combo.currentData() == "reports"
    assert first_open_bytes == copied_database_bytes == copied_database.read_bytes()


def test_workspace_menu_round_trips_rule_draft_without_reusing_applied_assignments(window, app, tmp_path, monkeypatch):
    from metroliza.app.workspace_file import read_workspace, write_workspace
    from metroliza.reports.report_query_service import build_measurement_filter_query
    from metroliza.tabular.contracts import GroupingAssignment

    database = _create_workspace_reports(tmp_path, "grouping.sqlite", ("001", "1"))
    assert window.set_db_file(str(database))
    window._show_workspace_page("reports")
    (tmp_path / "documents").mkdir()

    def open_matching_legacy(name):
        # Manual grouping can refresh the schema. Each v1 fixture must describe
        # the actual file at open time, even when the inode hasn't changed.
        legacy = tmp_path / "documents" / name
        write_workspace(legacy, window.workspace_context.snapshot, "reports")
        legacy_payload = json.loads(legacy.read_bytes())
        legacy_payload["version"] = 1
        legacy.write_text(json.dumps(legacy_payload), encoding="utf-8")
        _open_workspace_menu(window, app, monkeypatch, legacy)

    window.launch_export_dialog(whole_database=True)
    export = window.export_dialog
    _edit_workspace_grouping(app, export, _keep_workspace_draft)
    assert export.df_for_grouping is None
    draft = window.report_grouping_draft

    def apply(editor):
        assert editor.name_input.text() == draft.name
        assert not editor.apply_button.isEnabled()
        assert not editor.default_checkbox.isChecked()
        _click_rule_button(editor, "Preview")
        assert not editor.apply_button.isEnabled()
        editor.default_checkbox.setChecked(True)
        _click_rule_button(editor, "Use rule grouping")

    _edit_workspace_grouping(app, export, apply)
    assert [(row.report_id, row.group) for row in export.df_for_grouping] == [(1, "Leading zero"), (2, "POPULATION")]

    saved = tmp_path / "draft.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)
    assert read_workspace(saved).report_grouping_draft == draft
    _open_workspace_menu(window, app, monkeypatch, saved)
    assert window.export_dialog is export
    assert not export._grouping_is_applied()
    assert export.df_for_grouping is None
    assert export._grouping_rule_source is None
    assert window.report_grouping_draft == draft

    export.set_filter_query(build_measurement_filter_query(reference_values=("1",)))

    def cancel_edit(editor):
        assert editor.rules_table.item(0, 0).data(Qt.ItemDataRole.UserRole) == draft.rules[0].group_id
        assert not editor.apply_button.isEnabled()
        assert editor.preview_output.toPlainText() == ""
        assert not editor.default_checkbox.isChecked()
        editor.rules_table.item(0, 2).setText('Reference = "1"')
        _click_rule_button(editor, "Cancel")

    _edit_workspace_grouping(app, export, cancel_edit)
    assert window.report_grouping_draft == draft
    assert export.df_for_grouping is None

    _edit_workspace_grouping(app, export, apply)
    assert [(row.report_id, row.group) for row in export.df_for_grouping] == [(2, "POPULATION")]

    open_matching_legacy("before-rule-reset.metroliza-workspace")
    assert window.report_grouping_draft is None
    assert not export._grouping_is_applied()
    assert export.df_for_grouping is None

    def check_empty(editor):
        assert editor.name_input.text() == ""
        _click_rule_button(editor, "Cancel")

    _edit_workspace_grouping(app, export, check_empty)
    manual = (GroupingAssignment(report_id=2, group="Manual"),)
    export.set_df_for_grouping(manual)
    export.set_grouping_applied(True)
    open_matching_legacy("before-manual-reset.metroliza-workspace")
    assert export.df_for_grouping is manual


def test_workspace_rule_relink_cancel_and_pinned_export_do_not_consume_restored_draft(window, app, tmp_path, monkeypatch):
    from metroliza.app.workspace_file import write_workspace
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_grouping_rules import ReportGroupRule, ReportGroupingPreset
    from metroliza.ui.workspace_context import WorkspaceSnapshot

    original = _create_workspace_reports(tmp_path, "saved.sqlite", ("001", "1"))
    current = _create_workspace_reports(tmp_path, "current.sqlite", ("another",))
    saved = tmp_path / "other.metroliza-workspace"
    carried = ReportGroupingPreset("Restored", (ReportGroupRule("0" * 32, "Match", "#aAbBcC", 'Reference = "001"'),))
    write_workspace(saved, WorkspaceSnapshot(1, None, str(original)), "reports", report_grouping_draft=carried,
                    database_binding=SQLiteFileBinding.capture(original))
    moved = original.rename(tmp_path / "relocated.sqlite")

    assert window.set_db_file(str(current))
    window.launch_export_dialog(whole_database=True)
    export = window.export_dialog
    _edit_workspace_grouping(app, export, _keep_workspace_draft)
    current_draft = window.report_grouping_draft

    def apply_pinned_grouping(editor):
        _click_rule_button(editor, "Preview")
        editor.default_checkbox.setChecked(True)
        _click_rule_button(editor, "Use rule grouping")

    _edit_workspace_grouping(app, export, apply_pinned_grouping)
    previous_assignments = export.df_for_grouping
    assert [(row.report_id, row.group) for row in previous_assignments] == [(1, "POPULATION")]
    for rejected_location in ("", current):
        _open_workspace_menu(window, app, monkeypatch, saved, rejected_location)
        assert window.db_file == str(current)
        assert window.report_grouping_draft == current_draft
        assert export.df_for_grouping is previous_assignments

    _open_workspace_menu(window, app, monkeypatch, saved, moved)
    assert window.db_file == str(moved)
    assert window.report_grouping_draft == carried
    assert export.db_file == str(current)
    assert export.get_report_grouping_draft() == current_draft
    assert export.df_for_grouping is previous_assignments

    window.launch_export_dialog(whole_database=True)
    assert window.export_dialog is export
    assert export.db_file == str(moved)
    assert export.get_report_grouping_draft() == carried
    assert export.df_for_grouping is None


def test_workspace_open_preserves_grouping_edited_while_reading_the_file(window, app, tmp_path, monkeypatch):
    from metroliza.ui import workspace_files

    database = _create_workspace_reports(tmp_path, "grouping.sqlite", ("001",))
    assert window.set_db_file(str(database))
    window.launch_export_dialog(whole_database=True)
    export = window.export_dialog
    _edit_workspace_grouping(app, export, _keep_workspace_draft)
    saved = tmp_path / "draft.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)

    prepared = Event()
    release = Event()
    warnings = []
    original_prepare = workspace_files._prepare_workspace

    def delayed_prepare(path):
        result = original_prepare(path)
        prepared.set()
        if not release.wait(10):
            raise RuntimeError("The workspace test did not release its file worker.")
        return result

    monkeypatch.setattr(workspace_files, "_prepare_workspace", delayed_prepare)
    monkeypatch.setattr(workspace_files.QFileDialog, "getOpenFileName", lambda *_: (str(saved), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    window.open_workspace_action.trigger()
    old_draft = window.report_grouping_draft
    try:
        wait_until(app, prepared.is_set)
        _edit_workspace_grouping(app, export, _keep_workspace_draft)
        retained = window.report_grouping_draft
        assert retained == old_draft and retained is not old_draft
    finally:
        release.set()
        wait_until(app, lambda: window._workspace_files().task is None)
    assert window.report_grouping_draft is retained
    assert any("workspace changed while this file was opening" in message for message in warnings)


@pytest.mark.parametrize(("when", "settings"), [
    ("before_worker", "grouping"), ("after_capture", "grouping"),
    ("before_publication", "grouping"), ("before_publication", "filter"),
])
def test_workspace_save_keeps_previous_file_if_approved_database_is_replaced(
    window, app, tmp_path, monkeypatch, when, settings,
):
    from metroliza.app import workspace_file
    from metroliza.reports.report_query_service import build_measurement_filter_query
    from metroliza.shared.filter_state import FilterState
    from metroliza.ui import workspace_files

    database = _create_workspace_reports(tmp_path, "grouping.sqlite", ("001",))
    replacement = _create_workspace_reports(tmp_path, "replacement.sqlite", ("changed",))
    assert window.set_db_file(str(database))
    window.launch_export_dialog(whole_database=True)
    export = window.export_dialog
    if settings == "grouping":
        _edit_workspace_grouping(app, export, _keep_workspace_draft)
    else:
        export.set_filter_query(build_measurement_filter_query(status_code_values=("nok",)))
        export.set_filter_state(FilterState(status_code_values=("nok",)))
    target = tmp_path / "draft.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, target)
    previous = target.read_bytes()
    window._show_workspace_page("reports")

    if when == "before_worker":
        write = workspace_files.write_workspace

        def replace_before_write(*args, **kwargs):
            replacement.replace(database)
            return write(*args, **kwargs)

        monkeypatch.setattr(workspace_files, "write_workspace", replace_before_write)
    elif when == "after_capture":
        capture = workspace_file.WorkspaceLocation.capture

        def replace_after_capture(_cls, path, *, portable):
            location = capture(path, portable=portable)
            if path == database.resolve():
                replacement.replace(database)
            return location

        monkeypatch.setattr(workspace_file.WorkspaceLocation, "capture", classmethod(replace_after_capture))
    else:
        publish = workspace_file.publish_output

        def replace_before_publication(*args, **kwargs):
            replacement.replace(database)
            return publish(*args, **kwargs)

        monkeypatch.setattr(workspace_file, "publish_output", replace_before_publication)

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    _save_workspace_menu(window, app, monkeypatch, target)
    assert not replacement.exists()
    assert target.read_bytes() == previous
    assert any("selected database was replaced" in message for message in warnings)


def test_recent_store_bounded_validated_and_windows_dedup(tmp_path):
    from metroliza.ui.recent_locations import RecentLocations

    settings = QSettings(str(tmp_path / "recent.ini"), QSettings.Format.IniFormat)
    store = RecentLocations(settings, windows=True)
    for index in range(10):
        store.record("databases", f"C:/Reports/{index}.db")
    store.record("databases", "c:/reports/9.DB")
    assert len(store.paths("databases")) == 8
    assert store.paths("databases")[0] == "c:/reports/9.DB"
    assert store.paths("databases")[-1] == "C:/Reports/2.db"
    assert RecentLocations(settings, windows=True).paths("databases") == store.paths("databases")
    store.record("workspaces", r"C:\Reports\Project.metroliza-workspace")
    store.record("workspaces", "c:/reports/project.metroliza-workspace")
    assert store.paths("workspaces") == ["c:/reports/project.metroliza-workspace"]
    for bad in (None, 12, {"path": "/private"}, "relative.db", "https://host/file.db"):
        settings.setValue("metroliza_recent/v1/databases", bad)
        assert store.paths("databases") == []
    settings.setValue("metroliza_recent/v1/databases", ["relative", "C:/valid.db", 42])
    assert store.paths("databases") == ["C:/valid.db"]
    settings.setValue("metroliza_recent/_schema_version", 99)
    assert store.paths("databases") == []
    assert store.paths("workspaces") == []


def test_recent_paths_absent_from_incident_export(window, tmp_path):
    import zipfile
    from metroliza.shared.diagnostic_store import IncidentStore, StoreStatus
    from tests.test_diagnostic_store import _incident

    private = tmp_path / "PRIVATE-RECENT-LOCATION"
    private.mkdir()
    assert window.set_directory(str(private))
    assert window.recent_locations.paths("folders") == [str(private)]
    database = private / "private.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE parsed_reports (id INTEGER)")
    assert window.set_db_file(str(database))
    assert window.recent_locations.paths("databases") == [str(database)]
    store = IncidentStore(tmp_path / "diagnostics")
    incident = _incident()
    assert store.publish(incident).status is StoreStatus.SAVED
    bundle = tmp_path / "support.zip"
    assert store.export(incident.report_id, bundle).status is StoreStatus.EXPORTED
    with zipfile.ZipFile(bundle) as archive:
        assert set(archive.namelist()) == {"incident.json", "manifest.json", "summary.json"}
        for member in archive.namelist():
            assert str(private).encode() not in archive.read(member)
            assert b"PRIVATE-RECENT-LOCATION" not in archive.read(member)


@pytest.mark.parametrize("table", ["parsed_reports", "REPORTS"])
def test_home_paths_and_export_readiness(window, tmp_path, monkeypatch, table):
    from PyQt6.QtWidgets import QLineEdit

    assert isinstance(window.source_path_field, QLineEdit)
    assert window.source_path_field.isReadOnly() and window.database_path_field.isReadOnly()
    menu = window.source_path_field.createStandardContextMenu()
    assert not menu.actions()[1].isEnabled()
    menu.deleteLater()
    assert window.set_directory(str(tmp_path))
    menu = window.source_path_field.createStandardContextMenu()
    assert menu.actions()[1].isEnabled()
    assert window.source_path_field.toolTip() == str(tmp_path)
    menu.actions()[1].trigger()
    menu.deleteLater()
    assert QApplication.clipboard().text() == str(tmp_path)
    assert window.set_db_file(str(tmp_path / "not-created.db"))
    assert plain_text(window.home_next_action.text()) != "Export Workbook [Ctrl+E]"
    assert str(tmp_path / "not-created.db") not in window.recent_locations.paths("databases")
    database = tmp_path / "reports.db"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(f"CREATE TABLE {table} (id INTEGER)")
        connection.commit()
        assert window.set_db_file(str(database))
        assert plain_text(window.home_next_action.text()) != "Export Workbook [Ctrl+E]"
        connection.execute(f"INSERT INTO {table} VALUES (1)")
        connection.commit()
    assert window.set_db_file(str(database))
    assert plain_text(window.home_next_action.text()) == "Export Workbook [Ctrl+E]"
    assert window.home_next_action.property("buttonRole") == "primary"
    assert window.home_review_action.property("buttonRole") == "secondary"
    assert not window.home_review_action.isHidden()
    calls = []
    monkeypatch.setattr(window, "launch_export_dialog", lambda: calls.append("export"))
    window.home_next_action.click()
    assert calls == ["export"]
    host = window.reports_workspace
    assert window.export_button.property("buttonRole") == "primary"
    assert host.scan_button.property("buttonRole") == "secondary"
    assert window.set_db_file(str(tmp_path / "another-empty.db"))
    assert plain_text(window.home_next_action.text()) != "Export Workbook [Ctrl+E]"
    assert window.export_button.property("buttonRole") == "secondary"
    assert host.scan_button.property("buttonRole") == "primary"


def test_import_success_promotes_export_and_green_status(app, window, reports):
    host, _, database = prepare_review(app, window, reports)
    assert window._database_source_binding(database).identity is None
    assert plain_text(window.home_next_action.text()) != "Export Workbook [Ctrl+E]"
    host.parse_button.click()
    wait_until(app, workspace_idle(host))
    assert "Import successful" in host.report_planner.outcome.toPlainText()
    assert plain_text(window.home_next_action.text()) == "Export Workbook [Ctrl+E]"
    assert window.recent_locations.paths("databases")[0] == window.db_file
    binding = window._database_source_binding(database)
    assert binding.identity == window._last_report_import.database_identity
    binding.require(database)
    assert window.export_import_batch_button.property("buttonRole") == "primary"
    assert window.export_import_batch_button.text() == "Eksportuj partię (5)"
    assert plain_text(window.export_button.text()) == "Eksportuj całą bazę"
    assert host.scan_button.property("buttonRole") == "secondary"
    assert host.readiness_label.property("statusVariant") == "success"


def test_reports_does_not_import_into_a_file_appearing_after_dispatch(app, window, reports, monkeypatch):
    from metroliza.parsing.parse_reports_thread import ParseReportsThread

    host, _, database = prepare_review(app, window, reports)
    before = []
    real_scope = ParseReportsThread._import_database_scope

    def external_create(worker, append_identity):
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE external_data (id INTEGER PRIMARY KEY)")
            connection.execute("INSERT INTO external_data VALUES (73)")
        before.append(database.read_bytes())
        return real_scope(worker, append_identity)

    monkeypatch.setattr(ParseReportsThread, "_import_database_scope", external_create)
    host.parse_button.click()
    worker = host.parse_thread
    wait_until(app, workspace_idle(host))

    assert [database.read_bytes()] == before
    assert worker.last_import_batch is None
    assert window._database_source_binding(database).identity is None
    assert not window._report_export_start_allowed(str(database))


@pytest.mark.parametrize("approval", ["absent", "conflicting", "no_append_identity"])
def test_import_worker_rejects_foreign_file_seen_by_preflight(window, reports, approval):
    from metroliza.parsing.parse_reports_thread import ParseReportsThread
    from metroliza.parsing.preflight import ImportPlan, ParsePreflightService
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_schema import ensure_report_schema
    from metroliza.shared.parse_contracts import ParseRequest

    source, database = reports
    if approval != "absent":
        ensure_report_schema(str(database))
    assert window.set_db_file(str(database))
    binding = window._database_source_binding(database)
    if approval != "absent":
        database.rename(database.with_name("original.sqlite"))
    ensure_report_schema(str(database))
    foreign = SQLiteFileBinding.capture(database)
    assert foreign.identity != binding.identity
    before = database.read_bytes()
    review = ParsePreflightService().scan_source(
        source_path=source, database_path=database, metadata_parsing_mode="light",
    )
    plan = ImportPlan.from_preflight(
        ParseRequest(source_directory=str(source), db_file=str(database), metadata_parsing_mode="light"),
        review,
        selected_occurrence_ids=[review.ready_files[0].stable_occurrence_id],
        existing_database_identity=foreign.identity if approval != "no_append_identity" else None,
    )
    worker = ParseReportsThread(plan)
    worker.selected_database = binding

    worker.run()

    assert database.read_bytes() == before
    assert worker.last_import_batch is None
    assert window._database_source_binding(database) == binding
    assert not window._report_export_start_allowed(str(database))


@pytest.mark.parametrize("outcome", ["open_failure", "cancelled", "partial"])
def test_reports_retries_the_destination_created_by_its_worker(app, window, reports, monkeypatch, outcome):
    from metroliza.reports import db
    from metroliza.reports.report_repository import ReportRepository

    host, _, database = prepare_review(app, window, reports)
    selected = window._database_source_binding(database)
    streams = _track_database_creation(monkeypatch, database)
    original_connect = db.connect_sqlite
    original_import = ReportRepository.import_report_if_absent

    def fail_first_open(path, *args, **kwargs):
        if str(path) == str(database) and kwargs.get("existing_identity") is not None:
            raise sqlite3.OperationalError("synthetic open failure after exclusive creation")
        return original_connect(path, *args, **kwargs)

    def stop_during_import(repository, **kwargs):
        if outcome == "cancelled":
            repository._ensure_import_schema()
            host.parse_thread.stop_parsing()
            raise ValueError("synthetic cancellation before the first report is persisted")
        disposition = original_import(repository, **kwargs)
        host.parse_thread.stop_parsing()
        return disposition

    with monkeypatch.context() as fault:
        if outcome == "open_failure":
            fault.setattr(db, "connect_sqlite", fail_first_open)
        else:
            fault.setattr(ReportRepository, "import_report_if_absent", stop_during_import)
        host.parse_button.click()
        worker = host.parse_thread
        wait_until(app, workspace_idle(host))

    [created] = streams
    assert created.closed and created.close_calls == 1
    binding = window._database_source_binding(database)
    assert selected.identity is None and binding.identity is not None
    binding.require(database)
    if outcome == "open_failure":
        assert database.stat().st_size == 0
    else:
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM parsed_reports").fetchone() == (
                (1,) if outcome == "partial" else (0,)
            )
    assert (worker.last_import_batch is not None) is (outcome == "partial")
    assert window._export_ready is (outcome == "partial")

    host.scan_button.click()
    wait_until(app, workspace_idle(host))
    assert host.report_planner.model.counts["ready"] == (4 if outcome == "partial" else 5)
    host.parse_button.click()
    wait_until(app, workspace_idle(host))

    assert window._database_source_binding(database) == binding
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM parsed_reports").fetchone() == (5,)


def _track_database_creation(monkeypatch, database):
    streams = []
    original_open = Path.open

    class TrackedCreation:
        def __init__(self, stream):
            self.stream = stream
            self.close_calls = 0

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

        def close(self):
            self.close_calls += 1
            self.stream.close()

    def track(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if path == database and mode == "xb":
            stream = TrackedCreation(stream)
            streams.append(stream)
        return stream

    monkeypatch.setattr(Path, "open", track)
    return streams


def test_reports_creation_handle_stays_open_until_accepted(app, window, reports, monkeypatch):
    from metroliza.reports import db

    host, _, database = prepare_review(app, window, reports)
    streams = _track_database_creation(monkeypatch, database)
    original_connect = db.connect_sqlite
    original_emit = host._emit_import_receipts
    observed = []

    def observe_sqlite_open(path, *args, **kwargs):
        if str(path) == str(database) and streams and kwargs.get("existing_identity") is not None:
            observed.append(("sqlite", streams[0].closed))
        return original_connect(path, *args, **kwargs)

    def observe_terminal(worker):
        observed.append(("terminal", streams[0].closed))
        original_emit(worker)

    monkeypatch.setattr(db, "connect_sqlite", observe_sqlite_open)
    monkeypatch.setattr(host, "_emit_import_receipts", observe_terminal)
    host.parse_button.click()
    wait_until(app, workspace_idle(host))

    assert observed == [("sqlite", False), ("terminal", False)]
    [created] = streams
    assert created.closed and created.close_calls == 1
    assert window._last_report_import is not None and window._export_ready


def test_reports_creation_receipt_never_adopts_a_replacement(app, window, reports, monkeypatch):
    from metroliza.reports.report_schema import ensure_report_schema

    host, _, database = prepare_review(app, window, reports)
    chosen = window._database_source_binding(database)
    replacement = database.with_name("foreign.sqlite")
    ensure_report_schema(str(replacement))
    before = replacement.read_bytes()
    streams = _track_database_creation(monkeypatch, database)
    emit_receipts = host._emit_import_receipts
    observations = []

    def replace_before_completion(worker):
        stream = streams[0]
        observed = {"open": not stream.closed, "replacement": False}
        observations.append(observed)
        if not stream.closed:
            observed["created_inode"] = os.fstat(stream.fileno()).st_ino
        try:
            database.unlink()
        except PermissionError:
            pass  # Some filesystems forbid unlink while the creation handle is open.
        else:
            database.write_bytes(before)
            observed["replacement"] = True
            if not stream.closed:
                observed["pinned_inode"] = os.fstat(stream.fileno()).st_ino
                observed["unlinked"] = os.fstat(stream.fileno()).st_nlink == 0
        emit_receipts(worker)

    with monkeypatch.context() as terminal:
        terminal.setattr(host, "_emit_import_receipts", replace_before_completion)
        host.parse_button.click()
        worker = host.parse_thread
        wait_until(app, workspace_idle(host))

    [observed] = observations
    [created] = streams
    assert observed["open"] and created.closed and created.close_calls == 1
    assert worker.last_import_batch is not None
    assert observed["created_inode"] == worker.last_import_batch.database_identity[1]
    if observed["replacement"]:
        assert observed["unlinked"] and observed["created_inode"] == observed["pinned_inode"]
        assert database.stat().st_ino != observed["created_inode"]
        assert window._database_source_binding(database) == chosen
        assert window._last_report_import is None and not window._export_ready
        assert database.read_bytes() == before
    else:
        assert window._last_report_import is not None
        assert replacement.read_bytes() == before


@pytest.mark.parametrize("cleanup", ["destroy_before_receipt", "destroy_after_worker", "stale_callback"])
def test_reports_releases_undelivered_creation(app, reports, monkeypatch, cleanup):
    from metroliza.parsing.preflight import ImportPlan, ParsePreflightService
    from metroliza.reports import db
    from metroliza.shared.parse_contracts import ParseRequest
    from metroliza.ui.parsing_dialog import ReportsWorkspace

    source, database = reports
    streams = _track_database_creation(monkeypatch, database)
    review = ParsePreflightService().scan_source(
        source_path=source, database_path=database, metadata_parsing_mode="light",
    )
    plan = ImportPlan.from_preflight(
        ParseRequest(source_directory=str(source), db_file=str(database), metadata_parsing_mode="light"),
        review, selected_occurrence_ids=[review.ready_files[0].stable_occurrence_id],
    )
    host = ReportsWorkspace()
    host.db_file = str(database)
    selected = db.SQLiteFileBinding.capture(database)
    host.database_source_binding = lambda _path: selected
    worker = host._create_parse_worker(plan)
    reserve = db._reserve_selected_report_database
    observed = []

    def destroy_owner():
        host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def destroy_before_receipt(path, binding):
        receipt = reserve(path, binding)
        observed.append(not streams[0].closed)
        destroy_owner()
        return receipt

    if cleanup == "destroy_before_receipt":
        monkeypatch.setattr(db, "_reserve_selected_report_database", destroy_before_receipt)
    worker.run()  # Do not connect the GUI completion, so the receipt cannot be delivered.
    if cleanup != "destroy_before_receipt":
        observed.append(not streams[0].closed)
        if cleanup == "stale_callback":
            host._on_parse_thread_stopped(worker)
        destroy_owner()

    [created] = streams
    assert sip.isdeleted(host)
    assert observed == [True] and created.closed and created.close_calls == 1
    assert worker.created_database is None
    assert worker.last_import_batch is not None


def test_home_source_actions_choose_independently_and_cancel_in_place(window, monkeypatch, tmp_path):
    from metroliza.ui.main_window import QFileDialog

    calls = []
    selected_folder = ""

    def choose_folder(owner, *_args):
        calls.append((owner, "folder"))
        return selected_folder

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose_folder)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda owner, *_a: (calls.append((owner, "archive")) or "", ""))
    snapshot = window.workspace_context.snapshot
    assert plain_text(window.home_next_action.text()) == "Wybierz folder raportów… [Ctrl+Shift+D]"
    window.home_next_action.click()
    assert calls == [(window, "folder")]
    window.home_archive_action.click()
    assert calls == [(window, "folder"), (window, "archive")]
    assert window.workspace_context.snapshot is snapshot
    assert window.navigation_combo.currentData() == "home"
    assert window._reports_workspace is None

    selected_folder = str(tmp_path)
    window.home_next_action.click()
    assert window.directory == str(tmp_path)
    assert window.navigation_combo.currentData() == "reports"


def test_new_batch_offers_exact_scope_to_open_export_without_replacing_whole_draft(app, window, reports):
    from metroliza.reports.report_query_service import (
        build_measurement_filter_query, restrict_to_approved_report_sources, sqlite_approved_report_export_scope,
    )

    host, _source, database = prepare_review(app, window, reports)
    planner = host.report_planner
    planner.model.clear_selection()
    planner.search.setText("report-0.pdf")
    planner.select_ready.click()
    host.parse_button.click()
    wait_until(app, workspace_idle(host))
    first = window._last_report_import

    window.launch_export_dialog()
    export = window.export_dialog
    export.excel_file = database.with_suffix(".xlsx")
    query = build_measurement_filter_query(reference_values=("synthetic old draft",))
    export.set_filter_query(query)
    export.violin_plot_min_samplesize.setText("17")
    host.scan_button.click()
    wait_until(app, workspace_idle(host))
    planner.model.clear_selection()
    planner.search.setText("report-1.pdf")
    planner.select_ready.click()
    host.parse_button.click()
    wait_until(app, workspace_idle(host))
    second = window._last_report_import
    assert second is not first and first.reports != second.reports
    assert window.export_dialog is export
    assert export.scope_combobox.currentText() == "Cała baza"
    assert export.filter_query == query
    assert export.violin_plot_min_samplesize.text() == "17"

    window.export_import_batch_button.click()
    assert window.export_dialog is export
    assert export.scope_combobox.currentText() == "Ostatni import (1)"
    assert not export.filter_button.isEnabled() and not export.group_button.isEnabled()
    request = export._build_export_request()
    assert request.existing_database_identity == second.database_identity and request.filter_query is None
    assert tuple(zip(request.approved_report_ids, request.approved_source_digests)) == second.reports
    window._show_workspace_page("home")
    window.home_next_action.click()
    key(app, window.home_next_action, "Ctrl+E")
    assert window.export_dialog is export
    assert export._build_export_request() == request
    exact_query = restrict_to_approved_report_sources(build_measurement_filter_query())
    with sqlite_approved_report_export_scope(
        request.paths.db_file, request.existing_database_identity, request.approved_source_digests,
        request.approved_report_ids,
    ) as connection:
        assert {row[0] for row in connection.execute(f'SELECT DISTINCT "REPORT_ID" FROM ({exact_query})')} == {
            request.approved_report_ids[0]
        }
    with pytest.raises(sqlite3.OperationalError, match="approved report selection changed"):
        with sqlite_approved_report_export_scope(
            request.paths.db_file, request.existing_database_identity, request.approved_source_digests,
            (first.reports[0][0],),
        ):
            pytest.fail("A digest paired with an older report ID was accepted")

    window._on_report_import_batch_finished(first)
    assert export.scope_combobox.currentText() == "Wybierz zakres ponownie"
    assert not export.export_button.isEnabled()
    with pytest.raises(ValueError, match="expired"):
        export._build_export_request()
    window.home_next_action.click()
    key(app, window.home_next_action, "Ctrl+E")
    action_for(window, "Ctrl+E").trigger()  # Tools menu command
    assert window.export_dialog is export
    assert export.scope_combobox.currentText() == "Wybierz zakres ponownie"
    assert not export.export_button.isEnabled()
    window._show_workspace_page("reports")
    window.export_button.click()
    assert export.scope_combobox.currentText() == "Cała baza"
    assert export._build_export_request().filter_query == query


def test_running_report_export_allows_csv_and_blocks_conflicting_work(app, window, reports, monkeypatch):
    from PyQt6.QtCore import QThread, pyqtSignal
    from metroliza.ui import export_dialog

    entered, stop_requested, release = Event(), Event(), Event()
    requests = []

    class HeldExport(QThread):
        update_label = pyqtSignal(str)
        update_progress = pyqtSignal(int)
        error_occurred = pyqtSignal(str)
        completed = pyqtSignal()
        canceled = pyqtSignal()

        def run(self):
            entered.set()
            release.wait(15)
            self.canceled.emit()

        def stop_exporting(self):
            stop_requested.set()

    def create_worker(request):
        requests.append(request)
        return HeldExport()

    monkeypatch.setattr(export_dialog, "create_export_data_thread", create_worker)
    monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *_a: None)
    host, _source, database = prepare_review(app, window, reports)
    window.launch_export_dialog()
    export = window.export_dialog
    export.excel_file = database.with_suffix(".xlsx")
    export.show_loading_screen()
    try:
        wait_until(app, lambda: entered.is_set() and export.loading_dialog.isVisible())
        assert not export.loading_dialog.isModal() and app.activeModalWidget() is None
        assert not export.select_db_button.isEnabled() and not export.export_button.isEnabled()
        assert not window.set_db_file(str(database.with_name("other.sqlite3")))
        window.launch_modifydb_dialog()
        assert window.modifydb_dialog is None
        host.parse_button.click()
        assert host.parse_thread is None

        csv = window.launch_csv_summary_dialog()
        assert csv.isVisible() and not csv.isModal() and export.is_export_active()
        export.stop_export_button.click()
        assert stop_requested.is_set() and export.is_export_active()
        export.show_loading_screen()
        assert len(requests) == 1
    finally:
        release.set()
        wait_until(app, lambda: not export.is_export_active())
    assert export.export_button.isEnabled() and app.activeModalWidget() is None
    assert "cancelled" in export.last_result_row.summary.text()


@pytest.mark.parametrize("kind", ["databases", "folders"])
def test_recent_change_respects_report_draft(app, window, reports, monkeypatch, tmp_path, kind):
    host, _, database = prepare_review(app, window, reports)
    row = next(iter(host.report_planner.model.metadata_rows.values()))
    row.cells["reference"].user_set = True
    row.cells["reference"].user_value = "unsaved correction"
    target = tmp_path if kind == "folders" else database.with_name("other.db")
    if kind == "databases":
        with closing(sqlite3.connect(target)) as connection:
            connection.execute("CREATE TABLE parsed_reports (id INTEGER)")
    snapshot = window.workspace_context.snapshot
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    window._open_recent_location(kind, str(target))
    assert window.workspace_context.snapshot is snapshot
    assert str(target) not in window.recent_locations.paths(kind)
    assert row.cells["reference"].user_value == "unsaved correction"


@pytest.mark.parametrize("warning", [True, False])
def test_import_completion_variant_requires_per_report_evidence(window, monkeypatch, warning):
    host = window.reports_workspace
    monkeypatch.setattr("metroliza.ui.parsing_dialog._build_parse_completion_summary",
                        lambda *_args, **_kwargs: ("warning" if warning else "info", "Outcome", "Details"))
    host.parse_thread = SimpleNamespace(last_parse_result=SimpleNamespace(imported_files=1),
                                        last_enrichment_result=None)
    host.parse_error_message = None
    host.parsing_canceled = False
    host._pending_modeless_metadata_enrichment = False
    host.on_parse_finished()
    host.parse_thread = None
    host._sync_readiness_state()
    # Aggregate-only evidence, with no reviewed occurrence receipts, proves no row succeeded.
    assert host.import_succeeded is False
    assert host.readiness_label.property("statusVariant") == "warning"
    # A later review run must also keep the old outcome from turning green.
    monkeypatch.setattr(host, "_defer_until_metadata_idle", lambda *_args, **_kwargs: True)
    host.scan_reports()
    host._sync_readiness_state()
    assert host.import_succeeded is False
    assert host.readiness_label.property("statusVariant") == "warning"


def test_recent_single_entry_survives_reload_from_ini(tmp_path):
    from metroliza.ui.recent_locations import RecentLocations

    path = str(tmp_path / "recent.ini")
    RecentLocations(QSettings(path, QSettings.Format.IniFormat), windows=False).record("databases", "/data/a.db")
    # A fresh QSettings reads a one-item list back from INI as a plain string.
    reloaded = RecentLocations(QSettings(path, QSettings.Format.IniFormat), windows=False)
    assert reloaded.paths("databases") == ["/data/a.db"]


def test_database_inspection_uses_read_only_path_and_keeps_active_database_when_busy(window, tmp_path, monkeypatch):
    database = tmp_path / "reports.db"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE parsed_reports (id INTEGER)")
        connection.execute("INSERT INTO parsed_reports VALUES (1)")
        connection.commit()
    warnings, calls = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    from metroliza.reports.db import sqlite_readonly_connection_scope

    real_scope = sqlite_readonly_connection_scope

    def recording_scope(*args, **kwargs):
        calls.append((args, kwargs))
        return real_scope(*args, **kwargs)

    monkeypatch.setattr("metroliza.ui.main_window.sqlite_readonly_connection_scope", recording_scope)
    assert window.set_db_file(str(database))
    # Retain the requested drive path in the read-only SQLite URI.
    assert calls and calls[0] == ((str(database),), {"resolve_path": False, "timeout_s": 0.1})
    assert plain_text(window.home_next_action.text()) == "Export Workbook [Ctrl+E]"

    monkeypatch.setattr("metroliza.ui.main_window.sqlite_readonly_connection_scope", real_scope)
    other = tmp_path / "busy.db"
    other.write_bytes(database.read_bytes())
    # An unreadable selection must not reach the startup writers.
    def busy_scope(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("metroliza.ui.main_window.sqlite_readonly_connection_scope", busy_scope)
    assert not window.set_db_file(str(other))
    assert window.db_file == str(database)
    assert len(warnings) == 1 and "Try again when it is available" in warnings[0][2]
    warnings.clear()
    monkeypatch.setattr("metroliza.ui.main_window.sqlite_readonly_connection_scope", real_scope)
    assert window._inspect_database(str(other)) is True

    broken = tmp_path / "not-sqlite.db"
    broken.write_bytes(b"not a database" * 100)
    assert window.set_db_file(str(broken)) is False
    assert window.db_file == str(database) and len(warnings) == 1


def test_open_future_reports_schema_retains_the_active_database(window, tmp_path, monkeypatch):
    active = tmp_path / "active.db"
    with closing(sqlite3.connect(active)) as connection, connection:
        connection.execute("CREATE TABLE REPORTS (ID INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO REPORTS VALUES (1)")
    assert window.set_db_file(str(active))
    future = tmp_path / "future.db"
    with closing(sqlite3.connect(future)) as connection, connection:
        connection.execute("CREATE TABLE parsed_reports (id INTEGER)")
        connection.execute("INSERT INTO parsed_reports VALUES (1)")
        connection.execute("CREATE TABLE app_schema (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO app_schema VALUES ('schema_version', 'future')")
    before = future.read_bytes()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _owner, title, text: warnings.append((title, text)))
    assert not window.set_db_file(str(future))
    assert window.db_file == str(active)
    assert len(warnings) == 1 and "Unsupported report database schema version" in warnings[0][1]
    assert future.read_bytes() == before


# Wave 1 P5a keyboard and shared path-menu regressions.
def key(app, widget, sequence):
    widget.window().activateWindow()
    widget.setFocus()
    app.processEvents()
    combination = QKeySequence(sequence)[0]
    QTest.keyClick(widget, combination.key(), combination.keyboardModifiers())
    app.processEvents()


def action_for(window, sequence):
    matches = [action for action in window.findChildren(QAction)
               if action.shortcut().toString() == sequence]
    assert len(matches) == 1, (sequence, matches)
    return matches[0]


def test_global_navigation_and_menu_shortcuts(app, window, monkeypatch):
    assert window._reports_workspace is None
    for name in ("launch_csv_summary_dialog", "launch_industrial_data_dialog",
                 "launch_realtime_industrial_monitoring_dialog", "launch_parser_plugin_wizard"):
        monkeypatch.setattr(window, name, lambda: None)
    for index in range(5):
        key(app, window.navigation_list, f"Ctrl+{index + 1}")
        assert window.navigation_list.currentRow() == index
    for width in (640, 1200):
        window.resize(width, 800)
        key(app, window.navigation_combo, "Ctrl+1")
        assert window.navigation_combo.currentIndex() == 0
    page_action = action_for(window, "Ctrl+2")
    page_action.setEnabled(False)
    key(app, window.navigation_list, "Ctrl+2")
    page_action.trigger()
    assert window.navigation_list.currentRow() == 0
    page_action.setEnabled(True)
    calls = []
    monkeypatch.setattr("metroliza.ui.main_window.QFileDialog.getOpenFileName",
                        lambda *_: (calls.append("open") or "", ""))
    key(app, window.navigation_list, "Ctrl+O")
    assert calls == ["open"]
    assert window.open_database_action.shortcut().toString() == "Ctrl+O"
    window.open_database_action.setEnabled(False)
    key(app, window.navigation_list, "Ctrl+O")
    window.open_database_action.trigger()
    assert calls == ["open"]


@pytest.mark.parametrize("sequence,button", [("Ctrl+R", "scan_button"), ("Ctrl+S", "parse_button")])
def test_reports_shortcut_uses_enabled_button(app, window, monkeypatch, sequence, button):
    host = window.reports_workspace
    control = getattr(host, button)
    control.clicked.disconnect()
    calls = []
    control.clicked.connect(lambda: calls.append(button))
    for enabled in (False, True, False):
        control.setEnabled(enabled)
        window._sync_workflow_next_step()
        action = action_for(window, sequence)
        assert action.isEnabled() == enabled
        window._show_workspace_page("home")
        before = len(calls)
        key(app, window.home_next_action, sequence)
        action.trigger()
        assert len(calls) == before + (2 if enabled else 0)
        if enabled:
            assert window.navigation_combo.currentData() == "reports"
        assert sequence in control.toolTip()


def test_review_shortcut_creates_lazy_workspace(app, window, monkeypatch, tmp_path):
    from metroliza.ui.parsing_dialog import ReportsWorkspace

    calls = []
    monkeypatch.setattr(ReportsWorkspace, "scan_reports", lambda self: calls.append(self))
    window.set_directory(str(tmp_path))
    window.set_db_file(str(tmp_path / "new.db"))
    assert window._reports_workspace is None
    key(app, window.home_next_action, "Ctrl+R")
    assert calls == [window._reports_workspace]
    assert window.navigation_combo.currentData() == "reports"


def test_export_shortcut_follows_readiness(app, window, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(window, "launch_export_dialog", lambda: calls.append("export"))
    for enabled in (False, True, False):
        window.db_file = str(tmp_path / "test.db") if enabled else None
        window._sync_workflow_next_step()
        action = action_for(window, "Ctrl+E")
        assert action.isEnabled() == enabled
        before = len(calls)
        key(app, window.home_next_action, "Ctrl+E")
        action.trigger()
        assert len(calls) == before + (2 if enabled else 0)
    assert "Ctrl+E" in window.export_button.toolTip()


def test_f1_main_including_embedded_reports(app, window, monkeypatch):
    opened = []
    # Patch the help_menu module object MainWindow actually uses (stub-heavy suites can leave a
    # different copy importable under the same name; a real open_manual would block on a dialog).
    window_help_globals = sys.modules[type(window).__module__].build_help_menu.__globals__
    monkeypatch.setitem(window_help_globals, "open_manual", lambda owner, name: opened.append((owner, name)))
    host = window.reports_workspace
    for control in (window.home_next_action, host.scan_button):
        window._show_workspace_page("reports" if control is host.scan_button else "home")
        key(app, control, "F1")
    assert opened == [(window, "main_window"), (window, "parsing")]
    action = action_for(window, "F1")
    assert action in window.help_menu.actions()
    action.setEnabled(False)
    key(app, host.scan_button, "F1")
    action.trigger()
    assert opened == [(window, "main_window"), (window, "parsing")]


@pytest.mark.parametrize("manual", help_menu.MANUAL_RELATIVE_PATHS)
@pytest.mark.parametrize("modal", [False, True])
def test_dialog_f1_and_main_shortcut_isolation(app, window, monkeypatch, manual, modal):
    opened, calls = [], []
    monkeypatch.setattr(help_menu, "open_manual", lambda owner, name: opened.append((owner, name)))
    monkeypatch.setattr("metroliza.ui.main_window.QFileDialog.getOpenFileName",
                        lambda *_: (calls.append("open") or "", ""))
    dialog = QDialog(window)
    layout = QVBoxLayout(dialog)
    _, menu = help_menu.attach_help_menu_to_layout(layout, dialog, [("Window manual", manual),
                                                                 ("Other manual", "main_window")])
    button = QPushButton("Focus", dialog)
    layout.addWidget(button)
    dialog.setModal(modal)
    dialog.show()
    try:
        for sequence in ("Ctrl+2", "Ctrl+O", "Ctrl+R", "Ctrl+I", "Ctrl+E"):
            key(app, button, sequence)
        assert window.navigation_list.currentRow() == 0 and calls == []
        key(app, button, "F1")
        assert opened == [(dialog, manual)]
        assert menu.actions()[0].shortcut().toString() == "F1"
        assert menu.actions()[1].shortcut().isEmpty()
        menu.actions()[0].setEnabled(False)
        key(app, button, "F1")
        menu.actions()[0].trigger()
        assert opened == [(dialog, manual)]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_main_shortcut_and_mnemonic_inventory(window):
    window.reports_workspace
    sequences = [shortcut.toString() for action in window.findChildren(QAction)
                 for shortcut in action.shortcuts() if not shortcut.isEmpty()]
    sequences.extend(shortcut.key().toString() for shortcut in window.findChildren(QShortcut))
    assert len(sequences) == len(set(sequences))
    expected = {"Ctrl+O", "Ctrl+D", "Ctrl+Shift+D", "Ctrl+R", "Ctrl+S", "Ctrl+I", "Ctrl+E", "Ctrl+F", "Ctrl+Shift+F", "Ctrl+Shift+T", "Ctrl+Shift+S", "F1"}
    expected.update(f"Ctrl+{index + 1}" for index in range(min(5, window.navigation_list.count())))
    assert set(sequences) == expected
    reserved = {f"Ctrl+{letter}" for letter in "CVXZY A".replace(" ", "")}
    reserved.update(("Tab", "Return", "Enter", "Space", "Delete", "Backspace", "Left", "Right",
                     "Up", "Down", "Home", "End", "PgUp", "PgDown"))
    assert not set(sequences) & reserved
    assert all(action.shortcutContext() == Qt.ShortcutContext.WindowShortcut
               for action in window.findChildren(QAction) if not action.shortcut().isEmpty())
    controls = [window.home_next_action, window.home_review_action, window.home_cancel_report,
                window.modifydb_button, window.map_characteristics_button, window.export_button,
                window.reports_workspace.scan_button, window.reports_workspace.parse_button]
    labels = [action.text() for action in window.menuBar().actions()] + [button.text() for button in controls]
    mnemonics = [text[text.index("&") + 1].lower() for text in labels if "&" in text]
    assert len(mnemonics) == len(labels) == len(set(mnemonics))
    button_keys = [button.shortcut().toString() for button in window.findChildren(QPushButton)
                   if not button.shortcut().isEmpty()]
    assert len(button_keys) == len(set(button_keys))
    assert all("&" not in button.accessibleName() for button in controls)


def test_definitions_match_manual_and_actions(window):
    from metroliza.ui.shortcuts import MAIN_SHORTCUTS, PAGE_SHORTCUTS

    manual = Path("docs/user_manual/main_window.md").read_text(encoding="utf-8")
    for sequence, description in MAIN_SHORTCUTS.values():
        assert f"| {sequence} | {description} |" in manual
        action_for(window, sequence)
    for sequence in PAGE_SHORTCUTS[:window.navigation_list.count()]:
        assert sequence in manual
        action_for(window, sequence)


@pytest.mark.parametrize("name", ["source_path_field", "database_path_field"])
def test_home_shared_context_menu(window, tmp_path, name):
    field = getattr(window, name)
    assert field.contextMenuPolicy() == Qt.ContextMenuPolicy.DefaultContextMenu
    assert field.actions() == []
    menu = field.createStandardContextMenu()
    try:
        assert not menu.actions()[1].isEnabled()
    finally:
        menu.deleteLater()
    value = str(tmp_path) if name == "source_path_field" else str(tmp_path / "new.db")
    (window.set_directory if name == "source_path_field" else window.set_db_file)(value)
    menu = field.createStandardContextMenu()
    try:
        menu.actions()[1].trigger()
        assert QApplication.clipboard().text() == value
        assert field.text() == value
        assert field.toolTip() == value
    finally:
        menu.deleteLater()


def test_set_mnemonic_tolerates_missing_letter_and_literal_ampersand(app):
    from PyQt6.QtWidgets import QPushButton
    from metroliza.ui.shortcuts import plain_text, set_mnemonic

    button = QPushButton("Review reports")
    set_mnemonic(button, "z")  # letter absent: no mnemonic, no exception
    assert button.text() == "Review reports"
    button.setText("R&&D export")
    set_mnemonic(button, "e")
    assert button.text() == "R&&D &export"
    assert plain_text(button.text()) == "R&D export"


def test_csv_session_is_nonmodal_reused_and_independent(app, window, tmp_path, monkeypatch):
    """The real CSV owner survives all shell entry points and report-context changes."""
    from metroliza.ui.industrial_analytics_dialog import SOURCE_TABULAR_FILE

    csv = window.launch_csv_summary_dialog()
    assert csv is window.csv_summary_dialog
    assert csv.source_kind == SOURCE_TABULAR_FILE
    assert csv.windowModality() == Qt.WindowModality.NonModal
    assert not csv.isModal()
    from metroliza.analytics.row_table import RowTable
    from metroliza.tabular.tabular_analytics_service import TabularColumnFilter

    source = tmp_path / "synthetic.csv"
    source.write_text("Part,Line,Length mm,Width mm\nA,L1,10.1,5.1\nB,L2,10.2,5.2\nC,L1,10.3,5.3\nD,L2,10.4,5.4\n")
    monkeypatch.setattr("metroliza.ui.industrial_analytics_dialog.QFileDialog.getOpenFileNames",
                        lambda *_args: ([str(source)], ""))
    thread_type = csv.show_tabular_load_screen.__globals__["TabularAnalyticsLoadThread"]
    run = thread_type.run
    entered, release = Event(), Event()

    def held_load(worker):
        entered.set()
        assert release.wait(10)
        run(worker)

    monkeypatch.setattr(thread_type, "run", held_load)
    csv.browse_input_button.click()
    worker = csv.tabular_load_thread
    try:
        wait_until(app, entered.is_set)
        assert csv.close() is False
        window._show_workspace_page("reports")
        assert window.set_db_file(str(tmp_path / "while-loading.db"))
        window.csv_summary_action.trigger()
        assert window.csv_summary_dialog is csv and csv.tabular_load_thread is worker
    finally:
        release.set()
        assert worker.wait(20000)
        app.processEvents()
    wait_until(app, lambda: csv.tabular_load_thread is None)
    assert csv.tabular_load_result is not None and csv.metrics_list.count() == 2
    loaded = csv.tabular_load_result
    csv.output_dashboard_file = str(tmp_path / "retained.html")
    csv.output_workbook_file = str(tmp_path / "retained.xlsx")
    csv.metric_spec_limits = {"length_mm": (9.5, None)}
    csv.tabular_column_filters = (TabularColumnFilter("line", selected_values=("L1",)),)
    csv.set_df_for_grouping(RowTable(((1, "First"), (3, "Second")), ("REPORT_ID", "GROUP")))
    csv.set_grouping_applied(True)
    csv.metrics_list.item(1).setCheckState(Qt.CheckState.Unchecked)
    csv._sync_ui_state()
    groups = csv.df_for_grouping
    assert str(source) in window._module_context_labels["csv_summary"].text()
    window._show_workspace_page("home")
    window.csv_summary_action.trigger()
    assert window.csv_summary_dialog is csv
    window._show_workspace_page("reports")
    host = window.reports_workspace
    assert window.set_db_file(str(tmp_path / "report.db"))
    assert host.db_file == str(tmp_path / "report.db")
    assert csv.db_file == ""
    assert csv.metric_spec_limits == {"length_mm": (9.5, None)}
    assert csv.tabular_load_result is loaded and csv.df_for_grouping is groups
    assert csv.grouping_applied and csv.metrics_list.item(1).checkState() == Qt.CheckState.Unchecked
    assert csv.tabular_column_filters == (TabularColumnFilter("line", selected_values=("L1",)),)
    request = csv.create_analytics_thread()
    assert request.metric_selection[0].lsl == 9.5 and request.metric_selection[0].usl is None
    assert request.tabular_column_filters == csv.tabular_column_filters
    assert csv.output_dashboard_file == str(tmp_path / "retained.html")
    window._show_workspace_page("home")
    key(app, window.home_next_action, "Ctrl+3")
    assert window.csv_summary_dialog is csv
    csv.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert window.csv_summary_dialog is None
    reopened = window.launch_csv_summary_dialog()
    assert reopened is not csv
    reopened.close()


@pytest.mark.parametrize("owner", ["tabular_load_thread", "analytics_thread", "scope"])
def test_csv_active_owner_blocks_child_and_main_close(app, window, owner):
    csv = window.launch_csv_summary_dialog()
    if owner == "scope":
        csv._scope_query_running = True
    else:
        setattr(csv, owner, SimpleNamespace(isRunning=lambda: True))
    try:
        assert csv.close() is False
        assert window.close() is False
        assert window.csv_summary_dialog is csv
        assert window.window_coordinator.get("csv_summary") is csv
        assert csv.isVisible() and window.isVisible()
        window.csv_summary_action.trigger()
        assert window.csv_summary_dialog is csv
    finally:
        if owner == "scope":
            csv._scope_query_running = False
        else:
            setattr(csv, owner, None)
        csv.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


@pytest.mark.parametrize("stage", ["empty", "ready", "reviewed", "imported"])
def test_reports_composed_tab_order_real_keys(app, window, reports, stage):
    """Late insertion must connect navigation to source, rather than downstream actions."""
    window._show_workspace_page("reports")
    host = window.reports_workspace
    if stage in ("reviewed", "imported"):
        host, _source, _database = prepare_review(app, window, reports)
    elif stage == "ready":
        source, database = reports
        window.set_directory(str(source))
        window.set_db_file(str(database))
    if stage == "imported":
        host.parse_button.click()
        wait_until(app, workspace_idle(host))
        assert host.import_succeeded
    for width in (1200, 800):
        window.resize(width, 800)
        app.processEvents()
        navigation = window.navigation_list if window.navigation_list.isVisible() else window.navigation_combo
        window.activateWindow()
        # Process the worker progress window's queued activation/close events
        # before placing keyboard focus, as a user's subsequent click would.
        wait_until(app, window.isActiveWindow)
        navigation.setFocus()
        assert navigation.hasFocus()
        planner = host.report_planner
        expected = (host.directory_text_label, host.directory_button, host.archive_button,
                    host.database_text_label, host.database_button, host.metadata_mode_combo,
                    host.scan_button, planner.search, planner.status_filter, planner.parser_filter,
                    planner.attention_filter, planner.select_ready, planner.clear, planner.table,
                    planner.details_button, planner.details, planner.ocr_button, planner.metadata_button,
                    host.parse_button, planner.outcome_button, planner.outcome,
                    window.modifydb_button, window.map_characteristics_button, window.export_import_batch_button,
                    window.export_button)
        expected = tuple(control for control in expected if control.isEnabled() and control.isVisibleTo(window))
        for control in expected:
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
            assert app.focusWidget() is control, (stage, width, control.accessibleName(), app.focusWidget().accessibleName())
        for control in reversed((navigation,) + expected[:-1]):
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Backtab)
            assert app.focusWidget() is control
        window._show_workspace_page("home")
        window._show_workspace_page("reports")


def test_shell_search_and_editing_keep_active_context(app, window):
    host = window.reports_workspace
    window._show_workspace_page("reports")
    host.report_planner.search.setText("synthetic")
    key(app, host.report_planner.search, "Ctrl+A")
    assert host.report_planner.search.selectedText() == "synthetic"
    key(app, host.directory_button, "Ctrl+F")
    assert host.report_planner.search.hasFocus()
    window._show_workspace_page("home")
    key(app, window.home_next_action, "Ctrl+F")
    assert not host.report_planner.search.hasFocus()
    dialog = QDialog(window)
    layout = QVBoxLayout(dialog)
    button = QPushButton("Keep child focus", dialog)
    layout.addWidget(button)
    dialog.show()
    try:
        key(app, button, "Ctrl+3")
        key(app, button, "Ctrl+F")
        assert window.csv_summary_dialog is None
        assert not host.report_planner.search.hasFocus()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_home_module_choices_scroll_in_compact_window(app, window):
    from PyQt6.QtCore import QSize

    window._show_workspace_page("home")
    window.resize(720, 480)
    app.processEvents()
    assert window.size() == QSize(720, 480)
    for page in ("reports", "csv_summary", "industrial_data", "realtime_monitor", "parser_profiles", "tools"):
        button = window._module_launch_buttons[page][0][0]
        window.home_page.ensureWidgetVisible(button)
        app.processEvents()
        assert button.isVisibleTo(window)
        assert "[Ctrl+" in button.text()
        assert window.size() == QSize(720, 480)


def test_compact_navigation_previews_until_explicit_confirmation(app, window, monkeypatch):
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent

    calls = []
    for name in ("csv_summary", "industrial_data", "realtime_industrial_monitoring"):
        monkeypatch.setattr(window, f"launch_{name}_dialog", lambda name=name: calls.append(name))
    window.resize(800, 800)
    window._show_workspace_page("home")
    combo = window.navigation_combo
    window.activateWindow()
    wait_until(app, window.isActiveWindow)
    combo.setFocus()
    for pressed in (Qt.Key.Key_Down, Qt.Key.Key_Down, Qt.Key.Key_I):
        QTest.keyClick(combo, pressed)
        app.processEvents()
        assert combo.hasFocus() and calls == []
    wheel = QWheelEvent(QPointF(8, 8), QPointF(combo.mapToGlobal(QPoint(8, 8))), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(combo, wheel)
    app.processEvents()
    assert combo.hasFocus() and calls == []
    combo.setCurrentIndex(2)
    QTest.keyClick(combo, Qt.Key.Key_Return)
    assert calls == ["csv_summary"]
    calls.clear()
    combo.showPopup()
    app.processEvents()
    index = combo.model().index(3, 0)
    QTest.mouseClick(combo.view().viewport(), Qt.MouseButton.LeftButton,
                     pos=combo.view().visualRect(index).center())
    app.processEvents()
    assert calls == ["industrial_data"]
    calls.clear()
    combo.showPopup()
    app.processEvents()
    QTest.keyClick(combo.view(), Qt.Key.Key_Down)
    assert calls == []
    QTest.keyClick(combo.view(), Qt.Key.Key_Return)
    app.processEvents()
    assert calls == ["realtime_industrial_monitoring"]


def test_sidebar_double_click_does_not_duplicate_activation(app, window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "launch_csv_summary_dialog", lambda: calls.append("csv"))
    window.resize(1200, 800)
    app.processEvents()
    viewport = window.navigation_list.viewport()
    target = window.navigation_list.visualItemRect(window.navigation_list.item(2)).center()
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=target)
    QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=target)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=target)
    app.processEvents()
    assert calls == ["csv"]


def test_context_database_and_source_shortcuts_invoke_actual_choosers(app, window, monkeypatch, tmp_path):
    opened, saved, folders, archives = [], [], [], []

    def choose_existing(_owner, title, *_args):
        (archives if title == "Select archive" else opened).append(True)
        return "", ""

    monkeypatch.setattr("metroliza.ui.main_window.QFileDialog.getOpenFileName", choose_existing)
    monkeypatch.setattr("metroliza.ui.parsing_dialog.QFileDialog.getSaveFileName",
                        lambda *_args: (saved.append(True) or "", ""))
    monkeypatch.setattr("metroliza.ui.parsing_dialog.QFileDialog.getExistingDirectory",
                        lambda *_args, **_kwargs: folders.append(True) or "")
    window._show_workspace_page("home")
    key(app, window.home_next_action, "Ctrl+D")
    assert opened == [True] and saved == []
    window._show_workspace_page("reports")
    host = window.reports_workspace
    assert not host.database_button.isEnabled() and not action_for(window, "Ctrl+D").isEnabled()
    key(app, host.directory_button, "Ctrl+D")
    assert saved == []
    window.set_directory(str(tmp_path))
    key(app, host.directory_button, "Ctrl+D")
    host.database_button.click()
    assert saved == [True, True] and opened == [True]
    key(app, host.database_button, "Ctrl+Shift+D")
    host.directory_button.click()
    assert folders == [True, True] and not archives
    host.archive_button.click()
    assert archives == [True]


def test_dynamic_tooltips_preserve_current_reason_and_single_key(app, window, reports):
    host, _source, _database = prepare_review(app, window, reports)
    planner = host.report_planner
    assert plain_text(host.parse_button.text()) == "Import 5 selected reports"
    assert "Import exactly 5" in host.parse_button.toolTip()
    assert host.parse_button.toolTip().count("(Ctrl+S)") == 1
    planner.model.clear_selection()
    disabled = host.parse_button.toolTip()
    assert "Select ready reports" in disabled and disabled.count("(Ctrl+S)") == 1
    planner.model.setData(planner.model.index(0, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    assert "Import exactly 1" in host.parse_button.toolTip()
    assert host.parse_button.toolTip().count("(Ctrl+S)") == 1
    assert host.scan_button.toolTip().count("(Ctrl+R)") == 1
    window._export_ready = True
    window._sync_workflow_next_step()
    assert window.home_next_action.toolTip() == "Open Export Workbook. (Ctrl+E)"
    window._export_ready = False
    window._sync_workflow_next_step()
    assert window.home_next_action.toolTip() == "Open Reports and focus the next available report action. (Ctrl+2)"
    for button, _title in window._module_launch_buttons["csv_summary"]:
        assert "[Ctrl+3]" not in button.toolTip() and button.toolTip().count("(Ctrl+3)") == 1


def test_busy_reports_tab_and_home_cancel_use_actual_enabled_context(app, window):
    host = window.reports_workspace
    cancelled = []
    host.preflight_thread = SimpleNamespace(isRunning=lambda: True, stop_scan=lambda: cancelled.append(True))
    try:
        host._sync_readiness_state()
        for page in ("industrial_data", "realtime_monitor"):
            assert not window._module_launch_buttons[page][0][0].isEnabled()
            assert not window.workspace_actions[page].isEnabled()
        assert not action_for(window, "Ctrl+Shift+D").isEnabled()
        window._show_workspace_page("reports")
        assert not action_for(window, "Ctrl+D").isEnabled()
        for page in ("home", "reports", "tools", "reports"):
            window._show_workspace_page(page)
        planner = host.report_planner
        navigation = window.navigation_list if window.navigation_list.isVisible() else window.navigation_combo
        window.activateWindow()
        wait_until(app, window.isActiveWindow)
        navigation.setFocus()
        for control in (host.directory_text_label, host.database_text_label, planner.search,
                        planner.status_filter, planner.parser_filter, planner.attention_filter,
                        planner.details_button):
            QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
            assert app.focusWidget() is control and control.isEnabled() and control.isVisibleTo(window)
        window._show_workspace_page("home")
        key(app, window.home_cancel_report, "Ctrl+Shift+S")
        assert cancelled == [True]
    finally:
        host.preflight_thread = None
        host._sync_readiness_state()
