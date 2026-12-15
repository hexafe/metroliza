from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest

import pytest
from unittest.mock import patch

from metroliza.reports.report_schema import ensure_report_schema
from metroliza.ui.shortcuts import plain_text

try:
    from PyQt6.QtCore import QCoreApplication, QEvent, QSettings, pyqtSignal
    from PyQt6.QtGui import QCloseEvent
    from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton
    from metroliza.ui.main_window import FEATURE_IMPORT_WARMUP_MODULES, MainWindow, warm_feature_imports
    from metroliza.ui.ui_preferences import UiPreferences
except ImportError as exc:  # pragma: no cover - environment-dependent import
    QApplication = None
    QPushButton = None
    QDialog = None
    QMessageBox = None
    MainWindow = None
    FEATURE_IMPORT_WARMUP_MODULES = ()
    warm_feature_imports = None
    PYQT_IMPORT_ERROR = exc
else:
    PYQT_IMPORT_ERROR = None


class TestMainWindowMetadataUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if PYQT_IMPORT_ERROR is not None:
            raise unittest.SkipTest(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._settings_directory = tempfile.TemporaryDirectory()
        settings_path = Path(self._settings_directory.name) / "metroliza-test.ini"
        self._ui_preferences = UiPreferences(
            QSettings(str(settings_path), QSettings.Format.IniFormat)
        )

    def tearDown(self):
        self._settings_directory.cleanup()

    def _main_window(self):
        return MainWindow(
            version_label="test",
            days_until_expiration=None,
            ui_preferences=self._ui_preferences,
        )

    def test_main_window_schedules_feature_imports_after_init(self):
        imported_modules = []
        callback_calls = []
        status_messages = []

        def fake_importer(module_name):
            imported_modules.append(module_name)
            return object()

        window = self._main_window()
        try:
            window._feature_import_warmup_importer = fake_importer
            self.assertEqual(imported_modules, [])
            self.assertFalse(window._feature_import_warmup_completed)
            window.schedule_feature_import_warmup(
                delay_ms=0,
                on_finished=lambda: callback_calls.append("finished"),
                status_callback=status_messages.append,
            )
            _wait_for_filter_shutdown(lambda: window._feature_import_warmup_completed)
            expected_modules = [module_name for _label, module_name in FEATURE_IMPORT_WARMUP_MODULES]
            self.assertEqual(imported_modules, expected_modules)
            self.assertTrue(window._feature_import_warmup_completed)
            self.assertEqual(window._feature_import_warmup_failures, [])
            self.assertEqual(callback_calls, ["finished"])
            self.assertEqual(status_messages[0], "Loading tools...")
            self.assertTrue(status_messages[-1].startswith("Loading "))
        finally:
            window.close()

    def test_metadata_enrichment_is_tools_action_without_launcher_button(self):
        window = self._main_window()
        try:
            button_texts = [button.text() for button in window.findChildren(QPushButton)]
            self.assertNotIn("Enrich Metadata", button_texts)
            self.assertFalse(hasattr(window, "enrich_metadata_button"))

            self.assertEqual(window.tools_menu.title(), "&Tools")
            action_texts = [action.text() for action in window.tools_menu.actions()]
            self.assertIn("Enrich existing database metadata...", action_texts)
        finally:
            window.close()

    def test_csv_summary_is_tools_action_without_launcher_button(self):
        window = self._main_window()
        try:
            button_texts = [button.text() for button in window.findChildren(QPushButton)]
            self.assertNotIn("CSV Summary", button_texts)
            self.assertFalse(hasattr(window, "csv_summary_button"))

            action_texts = [action.text() for action in window.tools_menu.actions()]
            self.assertIn("CSV Summary...", action_texts)
            self.assertNotIn("Legacy CSV Summary...", action_texts)
            self.assertFalse(hasattr(window, "legacy_csv_summary_action"))
        finally:
            window.close()

    def test_industrial_data_is_tools_action_without_launcher_button(self):
        window = self._main_window()
        try:
            button_texts = [button.text() for button in window.findChildren(QPushButton)]
            self.assertNotIn("Industrial Data", button_texts)

            action_texts = [action.text() for action in window.tools_menu.actions()]
            self.assertIn("Industrial data...", action_texts)
        finally:
            window.close()

    def test_realtime_monitoring_is_tools_action_without_launcher_button(self):
        window = self._main_window()
        try:
            button_texts = [button.text() for button in window.findChildren(QPushButton)]
            self.assertNotIn("Real-time Industrial Monitoring", button_texts)

            action_texts = [action.text() for action in window.tools_menu.actions()]
            self.assertIn("Real-time Industrial Monitoring...", action_texts)
        finally:
            window.close()

    def test_realtime_monitoring_dialog_uses_temporary_session_database_when_none_selected(self):
        window = self._main_window()
        session_db_path = None
        try:
            window.launch_realtime_industrial_monitoring_dialog()

            self.assertIsNotNone(window.realtime_monitoring_dialog)
            self.assertTrue(window.realtime_monitoring_dialog.isVisible())
            self.assertIsNotNone(window.last_realtime_dashboard_db_path)
            session_db_path = Path(window.last_realtime_dashboard_db_path)
            self.assertTrue(session_db_path.exists())
            self.assertEqual(session_db_path.suffix, ".sqlite")
            self.assertEqual(window.realtime_monitoring_dialog.db_file, str(session_db_path))
            self.assertIn(
                "Temporary session storage",
                window.realtime_monitoring_dialog.storage_lifecycle_label.text(),
            )
            self.assertIn("temporary session DB", window.statusBar().currentMessage())

            window.close()
            self.assertFalse(session_db_path.exists())
        finally:
            window.close()

    def test_realtime_temp_session_rebind_cancel_keeps_operator_data(self):
        from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

        window = self._main_window()
        with tempfile.TemporaryDirectory() as temp_dir:
            window.launch_realtime_industrial_monitoring_dialog()
            dialog = window.realtime_monitoring_dialog
            session_db = Path(dialog.db_file)
            IndustrialDataRepository(str(session_db)).upsert_source_profile(
                profile_key="line-a",
                profile_name="Line A",
                source_db_alias="line-a",
                database_type="sqlite",
                source_object_name="events",
            )
            durable_db = str(Path(temp_dir) / "durable.db")
            ensure_report_schema(durable_db)

            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Cancel,
            ):
                window.set_db_file(durable_db)

            self.assertTrue(session_db.exists())
            self.assertEqual(dialog.db_file, str(session_db))
            self.assertEqual(
                len(
                    IndustrialDataRepository(str(session_db)).list_source_profiles(
                        include_disabled=True
                    )
                ),
                1,
            )
            self.assertIn("previous database", window.workspace_notice_label.text())

            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Discard,
            ):
                window.close()

    def test_realtime_temp_session_save_preserves_copy_before_rebind(self):
        from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

        window = self._main_window()
        errors = []
        warnings = []

        def capture_error(exception, **_kwargs):
            cause = exception.__cause__
            errors.append({
                "exception_class": type(exception).__name__,
                "cause_class": type(cause).__name__ if cause is not None else None,
                "errno": getattr(cause or exception, "errno", None),
                "winerror": getattr(cause or exception, "winerror", None),
            })

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                window.launch_realtime_industrial_monitoring_dialog()
                dialog = window.realtime_monitoring_dialog
                session_db = Path(dialog.db_file)
                IndustrialDataRepository(str(session_db)).upsert_source_profile(
                    profile_key="line-a",
                    profile_name="Line A",
                    source_db_alias="line-a",
                    database_type="sqlite",
                    source_object_name="events",
                )
                durable_db = str(Path(temp_dir) / "durable.db")
                ensure_report_schema(durable_db)
                saved_copy = Path(temp_dir) / "saved-session.sqlite"

                with (
                    patch(
                        "metroliza.ui.main_window.QMessageBox.question",
                        return_value=QMessageBox.StandardButton.Save,
                    ),
                    patch(
                        "metroliza.ui.main_window.QFileDialog.getSaveFileName",
                        return_value=(str(saved_copy), "SQLite database"),
                    ),
                    patch("metroliza.ui.main_window.CustomLogger", side_effect=capture_error),
                    patch("metroliza.ui.main_window.QMessageBox.warning", side_effect=lambda *_: warnings.append(True)),
                ):
                    window.set_db_file(durable_db)
                    self.assertFalse(errors, f"Unexpected archive error (closed fields only): {errors}")
                    self.assertFalse(warnings, "Unexpected archive warning")

                self.assertFalse(session_db.exists())
                self.assertTrue(saved_copy.exists())
                self.assertEqual(dialog.db_file, durable_db)
                self.assertEqual(
                    len(
                        IndustrialDataRepository(str(saved_copy)).list_source_profiles(
                            include_disabled=True
                        )
                    ),
                    1,
                )
                self.assertIn("Durable storage", dialog.storage_lifecycle_label.text())
        finally:
            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Discard,
            ):
                window.close()

    def test_realtime_temp_session_archive_cannot_replace_active_database(self):
        import sqlite3

        from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

        window = self._main_window()
        with tempfile.TemporaryDirectory() as temp_dir:
            window.launch_realtime_industrial_monitoring_dialog()
            dialog = window.realtime_monitoring_dialog
            session_db = Path(dialog.db_file)
            IndustrialDataRepository(str(session_db)).upsert_source_profile(
                profile_key="line-a",
                profile_name="Line A",
                source_db_alias="line-a",
                database_type="sqlite",
                source_object_name="events",
            )
            active_db = Path(temp_dir) / "active.db"
            with closing(sqlite3.connect(active_db)) as connection, connection:
                connection.execute("CREATE TABLE report_marker (value TEXT NOT NULL)")
                connection.execute("INSERT INTO report_marker VALUES ('keep-me')")

            with (
                patch(
                    "metroliza.ui.main_window.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Save,
                ),
                patch(
                    "metroliza.ui.main_window.QFileDialog.getSaveFileName",
                    return_value=(str(active_db), "SQLite database"),
                ),
                patch("metroliza.ui.main_window.QMessageBox.warning") as warning,
            ):
                window.set_db_file(str(active_db))

            self.assertTrue(session_db.exists())
            self.assertEqual(dialog.db_file, str(session_db))
            with closing(sqlite3.connect(active_db)) as connection:
                marker = connection.execute("SELECT value FROM report_marker").fetchone()[0]
            self.assertEqual(marker, "keep-me")
            self.assertTrue(warning.called)

            close_event = QCloseEvent()
            with (
                patch(
                    "metroliza.ui.main_window.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Save,
                ),
                patch(
                    "metroliza.ui.main_window.QFileDialog.getSaveFileName",
                    return_value=(str(active_db), "SQLite database"),
                ),
                patch("metroliza.ui.main_window.QMessageBox.warning") as close_warning,
            ):
                window.closeEvent(close_event)

            self.assertFalse(close_event.isAccepted())
            self.assertTrue(session_db.exists())
            with closing(sqlite3.connect(active_db)) as connection:
                marker = connection.execute("SELECT value FROM report_marker").fetchone()[0]
            self.assertEqual(marker, "keep-me")
            self.assertTrue(close_warning.called)

            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Discard,
            ):
                window.close()

    def test_realtime_pending_database_rebind_retries_after_monitor_stops(self):
        from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

        window = self._main_window()
        with tempfile.TemporaryDirectory() as temp_dir:
            window.launch_realtime_industrial_monitoring_dialog()
            dialog = window.realtime_monitoring_dialog
            session_db = Path(dialog.db_file)
            IndustrialDataRepository(str(session_db)).upsert_source_profile(
                profile_key="line-a",
                profile_name="Line A",
                source_db_alias="line-a",
                database_type="sqlite",
                source_object_name="events",
            )
            durable_db = str(Path(temp_dir) / "durable.db")
            ensure_report_schema(durable_db)
            dialog.poll_timer.start(60_000)

            window.set_db_file(durable_db)

            self.assertEqual(dialog.db_file, str(session_db))
            self.assertEqual(window._pending_realtime_database, durable_db)

            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Discard,
            ):
                dialog.stop_monitoring()

            self.assertEqual(dialog.db_file, durable_db)
            self.assertIsNone(window._pending_realtime_database)
            self.assertFalse(session_db.exists())
        window.close()

    def test_realtime_pending_database_rebind_waits_for_dashboard_writer(self):
        window = self._main_window()

        class _RunningDashboardThread:
            running = True

            def isRunning(self):
                return self.running

        with tempfile.TemporaryDirectory() as temp_dir:
            original_db = str(Path(temp_dir) / "original.db")
            replacement_db = str(Path(temp_dir) / "replacement.db")
            ensure_report_schema(original_db)
            ensure_report_schema(replacement_db)
            window.set_db_file(original_db)
            window.launch_realtime_industrial_monitoring_dialog()
            dialog = window.realtime_monitoring_dialog
            dashboard_thread = _RunningDashboardThread()
            dialog.dashboard_thread = dashboard_thread
            dialog.poll_timer.start(60_000)

            window.set_db_file(replacement_db)

            self.assertEqual(dialog.db_file, original_db)
            self.assertEqual(window._pending_realtime_database, replacement_db)

            dialog.stop_monitoring()

            self.assertEqual(dialog.db_file, original_db)
            self.assertEqual(window._pending_realtime_database, replacement_db)

            dashboard_thread.running = False
            dialog._on_dashboard_writer_finished()

            self.assertEqual(dialog.db_file, replacement_db)
            self.assertIsNone(window._pending_realtime_database)
        window.close()

    def test_realtime_pending_rebind_waits_for_queued_poll_callbacks(self):
        window = self._main_window()

        class _FinishedButOwnedPollThread:
            def isRunning(self):
                return False

        with tempfile.TemporaryDirectory() as temp_dir:
            original_db = str(Path(temp_dir) / "original.db")
            replacement_db = str(Path(temp_dir) / "replacement.db")
            ensure_report_schema(original_db)
            ensure_report_schema(replacement_db)
            window.set_db_file(original_db)
            window.launch_realtime_industrial_monitoring_dialog()
            dialog = window.realtime_monitoring_dialog
            owned_thread = _FinishedButOwnedPollThread()
            dialog.poll_thread = owned_thread
            dialog.poll_timer.start(60_000)

            window.set_db_file(replacement_db)
            dialog.stop_monitoring()

            self.assertIs(dialog.poll_thread, owned_thread)
            self.assertTrue(dialog.is_monitoring_active())
            self.assertEqual(dialog.db_file, original_db)
            self.assertEqual(window._pending_realtime_database, replacement_db)

            dialog._clear_poll_thread()

            self.assertIsNone(dialog.poll_thread)
            self.assertEqual(dialog.db_file, replacement_db)
            self.assertIsNone(window._pending_realtime_database)
        window.close()

    def test_realtime_monitoring_dialog_uses_selected_database(self):
        window = self._main_window()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                db_path = str(Path(temp_dir) / "monitoring.db")
                ensure_report_schema(db_path)
                window.set_db_file(db_path)

                window.launch_realtime_industrial_monitoring_dashboard()

                self.assertIsNotNone(window.realtime_monitoring_dialog)
                self.assertTrue(window.realtime_monitoring_dialog.isVisible())
                self.assertEqual(window.last_realtime_dashboard_db_path, db_path)
                self.assertEqual(window.realtime_monitoring_dialog.db_file, db_path)
                self.assertIn("monitoring opened", window.statusBar().currentMessage())
                self.assertNotIn("temporary", window.statusBar().currentMessage().lower())
        finally:
            window.close()

    def test_realtime_monitoring_dialog_rebinds_in_place_after_database_change(self):
        window = self._main_window()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                first_db = str(Path(temp_dir) / "first.db")
                second_db = str(Path(temp_dir) / "second.db")
                ensure_report_schema(first_db)
                ensure_report_schema(second_db)
                window.set_db_file(first_db)
                window.launch_realtime_industrial_monitoring_dialog()
                first_dialog = window.realtime_monitoring_dialog

                window.set_db_file(second_db)
                window.launch_realtime_industrial_monitoring_dialog()

                self.assertIs(window.realtime_monitoring_dialog, first_dialog)
                self.assertEqual(window.realtime_monitoring_dialog.db_file, second_db)
                self.assertTrue(first_dialog.isVisible())
                self.assertIn("moved to the active database", window.workspace_notice_label.text())
        finally:
            window.close()

    def test_open_industrial_dialog_tracks_database_selection_changes(self):
        window = self._main_window()
        try:
            class FakeIndustrialDialog:
                def __init__(self):
                    self.updated_paths = []

                def isVisible(self):
                    return True

                def update_db_file(self, db_file):
                    self.updated_paths.append(db_file)

            fake_dialog = FakeIndustrialDialog()
            window.industrial_data_dialog = fake_dialog

            window.set_db_file("/tmp/metroliza-a.db")
            window.set_db_file("/tmp/metroliza-b.db")

            self.assertEqual(
                fake_dialog.updated_paths,
                ["/tmp/metroliza-a.db", "/tmp/metroliza-b.db"],
            )
            self.assertEqual(window.db_file, "/tmp/metroliza-b.db")
        finally:
            window.close()

    def test_database_selection_recovers_abandoned_staging_once(self):
        window = self._main_window()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                db_path = Path(temp_dir) / "monitoring.db"
                db_path.touch()
                with patch(
                    "metroliza.industrial.industrial_data_repository.IndustrialDataRepository"
                ) as repository_type:
                    repository_type.return_value.recover_abandoned_sync_staging_at_startup.return_value = {
                        "runs_failed": 1,
                        "rows_discarded": 7,
                    }

                    window.set_db_file(str(db_path))
                    window.set_db_file(str(db_path))

                repository_type.assert_called_once()
                selected_database, = repository_type.call_args.args
                self.assertTrue(Path(selected_database).samefile(db_path))
                self.assertIsInstance(repository_type.call_args.kwargs["connection"], sqlite3.Connection)
                repository_type.return_value.recover_abandoned_sync_staging_at_startup.assert_called_once_with()
                self.assertIn("1 run(s), 7 row(s)", window.statusBar().currentMessage())
        finally:
            window.close()

    def test_set_directory_updates_context_label_state(self):
        window = self._main_window()
        try:
            window.set_directory("/tmp/metroliza-reports")

            self.assertEqual(window.directory, "/tmp/metroliza-reports")
            self.assertEqual(window.source_status_label.text(), "Source: selected")
            self.assertEqual(window.database_status_label.text(), "Database: not selected")
        finally:
            window.close()

    def test_workflow_next_step_tracks_source_and_database_context(self):
        window = self._main_window()
        try:
            self.assertEqual(plain_text(window.home_next_action.text()), "Wybierz folder raportów… [Ctrl+Shift+D]")
            self.assertIn("Select a source and database", window.workflow_next_step_label.text())
            self.assertEqual(window.workflow_next_step_label.property("statusVariant"), "warning")

            window.set_directory("/tmp/metroliza-reports")
            self.assertEqual(plain_text(window.home_next_action.text()), "Choose database in Reports [Ctrl+2]")
            self.assertIn("Select or create a database", window.workflow_next_step_label.text())
            self.assertEqual(window.workflow_next_step_label.property("statusVariant"), "warning")

            window.set_db_file("/tmp/metroliza.db")
            self.assertEqual(plain_text(window.home_next_action.text()), "Review reports in Reports [Ctrl+2]")
            self.assertIn("Ready to review", window.workflow_next_step_label.text())
            self.assertEqual(window.workflow_next_step_label.property("statusVariant"), "warning")
            self.assertFalse(window.reports_workspace.parse_button.isEnabled())

            window.set_directory("")
            self.assertEqual(plain_text(window.home_next_action.text()), "Wybierz folder raportów… [Ctrl+Shift+D]")
            self.assertTrue(window.export_button.isEnabled())
        finally:
            window.close()

    def test_launch_modifydb_preserves_other_workflows_and_reuses_visible_dialog(self):
        window = self._main_window()

        class VisibleDialog:
            def __init__(self):
                self.close_calls = 0
                self.visible = True

            def isVisible(self):
                return self.visible

            def close(self):
                self.close_calls += 1
                self.visible = False

        class FakeModifyDialog:
            created = []

            def __init__(self, parent, db_file):
                self.parent = parent
                self.db_file = db_file
                self.show_calls = 0
                self.raise_calls = 0
                self.activate_calls = 0
                FakeModifyDialog.created.append(self)

            def isVisible(self):
                return self.show_calls > 0

            def show(self):
                self.show_calls += 1

            def raise_(self):
                self.raise_calls += 1

            def activateWindow(self):
                self.activate_calls += 1

        try:
            window.db_file = "/tmp/metroliza.db"
            window.export_dialog = VisibleDialog()
            window.parsing_dialog = VisibleDialog()
            fake_module = types.SimpleNamespace(ModifyDB=FakeModifyDialog)

            with patch.dict(sys.modules, {"metroliza.ui.modify_db": fake_module}):
                window.launch_modifydb_dialog()
                window.launch_modifydb_dialog()

            self.assertEqual(window.export_dialog.close_calls, 0)
            self.assertEqual(window.parsing_dialog.close_calls, 0)
            self.assertEqual(len(FakeModifyDialog.created), 1)
            self.assertEqual(FakeModifyDialog.created[0].db_file, "/tmp/metroliza.db")
            self.assertEqual(FakeModifyDialog.created[0].show_calls, 1)
            self.assertEqual(FakeModifyDialog.created[0].raise_calls, 2)
            self.assertEqual(FakeModifyDialog.created[0].activate_calls, 2)
        finally:
            window.close()

    def test_database_context_change_identifies_workflows_kept_on_previous_database(self):
        window = self._main_window()

        class OpenWorkflow:
            db_file = "/tmp/previous.db"

            @staticmethod
            def isVisible():
                return True

        try:
            host = window.reports_workspace
            window.export_dialog = OpenWorkflow()

            window.set_db_file("/tmp/current.db")

            self.assertFalse(window.workspace_notice_label.isHidden())
            self.assertIs(window.parsing_dialog, host)
            self.assertEqual(host.db_file, window.workspace_context.snapshot.database_file)
            self.assertNotIn("Report import", window.workspace_notice_label.text())
            self.assertIn("Export", window.workspace_notice_label.text())
            self.assertIn("previously selected database", window.workspace_notice_label.text())
        finally:
            window.export_dialog = None
            window.close()

    def test_workspace_shell_exposes_guided_navigation_without_launcher_button_sprawl(self):
        window = self._main_window()
        try:
            navigation = [
                window.navigation_combo.itemText(index).split(" [")[0]
                for index in range(window.navigation_list.count())
            ]

            self.assertEqual(
                navigation,
                [
                    "Home",
                    "Reports",
                    "CSV Summary",
                    "Industrial Data",
                    "Realtime Monitor",
                    "Parser Profiles",
                    "Tools",
                    "Receptury",
                ],
            )
            self.assertEqual(window.workspace_stack.count(), len(navigation))
            self.assertIsNone(getattr(window, "recipe_workspace", None))
            quick_buttons = [button.text() for button in window.recipe_home.findChildren(QPushButton)]
            self.assertIn("Raporty → Excel Main", quick_buttons)
            self.assertIn("Raporty → Dashboard HTML", quick_buttons)
            window.navigation_list.setCurrentRow(3)
            self.assertEqual(window.workspace_stack.currentIndex(), 3)
            self.assertEqual(
                window.navigation_list.accessibleName(),
                "Metroliza workspace navigation",
            )
        finally:
            window.close()

    def test_workspace_navigation_restores_before_default_state_can_overwrite_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings_file = str(Path(temp_dir) / "ui.ini")
            preferences = UiPreferences(
                QSettings(settings_file, QSettings.Format.IniFormat)
            )
            preferences.set("presentation/navigation/current", 4)

            window = MainWindow(
                version_label="test",
                days_until_expiration=None,
                ui_preferences=preferences,
            )
            try:
                self.assertEqual(window.navigation_list.currentRow(), 4)
                self.assertEqual(window.workspace_stack.currentIndex(), 4)
                window.navigation_list.setCurrentRow(2)
                self.assertEqual(
                    preferences.get(
                        "presentation/navigation/current",
                        -1,
                        expected_type=int,
                    ),
                    2,
                )
            finally:
                window.close()

    def test_workspace_context_versions_real_source_and_database_changes(self):
        window = self._main_window()
        try:
            window.set_directory("/tmp/reports")
            window.set_db_file("/tmp/metroliza.db")
            snapshot = window.workspace_context.snapshot

            self.assertEqual(snapshot.version, 2)
            self.assertEqual(snapshot.source_directory, "/tmp/reports")
            self.assertEqual(snapshot.database_file, "/tmp/metroliza.db")
            self.assertEqual(window.directory, snapshot.source_directory)
            self.assertEqual(window.db_file, snapshot.database_file)

            window.set_db_file("/tmp/metroliza.db")
            self.assertEqual(window.workspace_context.snapshot.version, 2)
        finally:
            window.close()

    def test_metadata_enrichment_finished_reports_result_and_hides_cancel(self):
        window = self._main_window()

        class FakeResult:
            enriched_files = 2
            total_files = 3
            skipped_files = 1

        class FakeThread:
            result = FakeResult()

            def isRunning(self):  # noqa: N802 - Qt API
                return False

        try:
            window.metadata_enrichment_thread = FakeThread()
            window.metadata_enrichment_error_message = None
            window.cancel_metadata_enrichment_button.setVisible(True)
            window.cancel_metadata_enrichment_button.setEnabled(True)
            window.enrich_metadata_action.setEnabled(False)

            window.on_metadata_enrichment_finished()

            self.assertTrue(window.enrich_metadata_action.isEnabled())
            self.assertFalse(window.cancel_metadata_enrichment_button.isEnabled())
            self.assertTrue(window.cancel_metadata_enrichment_button.isHidden())
            self.assertLess(window.metadata_enrichment_progress_bar.value(), 100)
            self.assertIn("Completed with warnings", window.metadata_enrichment_status_label.text())
            self.assertIn("2 updated kept", window.metadata_enrichment_status_label.text())
        finally:
            window.metadata_enrichment_thread = None
            window.close()

    def test_release_and_about_are_under_help_menu(self):
        window = self._main_window()
        try:
            top_level_action_texts = [action.text() for action in window.menuBar().actions()]
            self.assertIn("&Tools", top_level_action_texts)
            self.assertIn("&Help", top_level_action_texts)
            self.assertNotIn("About", top_level_action_texts)
            self.assertNotIn("Release notes", top_level_action_texts)

            help_action_texts = [action.text() for action in window.help_menu.actions()]
            self.assertIn("Main window manual", help_action_texts)
            self.assertIn("Startup, license, and support", help_action_texts)
            self.assertIn("Release notes", help_action_texts)
            self.assertIn("About", help_action_texts)
        finally:
            window.close()

    def test_parsing_enrichment_request_starts_modeless_enrichment(self):
        window = self._main_window()
        calls = []
        try:
            window.launch_metadata_enrichment = lambda: calls.append(window.db_file)
            window.set_db_file("/tmp/metroliza.db")

            window.start_metadata_enrichment_from_parsing("/tmp/metroliza.db")

            self.assertEqual(window.db_file, "/tmp/metroliza.db")
            self.assertEqual(calls, ["/tmp/metroliza.db"])

            window.start_metadata_enrichment_from_parsing("/tmp/previous.db")
            self.assertEqual(window.db_file, "/tmp/metroliza.db")
            self.assertEqual(calls, ["/tmp/metroliza.db"])
            self.assertIn("different database", window.workspace_notice_label.text())
        finally:
            window.close()

    def test_metadata_enrichment_without_database_shows_clear_message(self):
        window = self._main_window()
        try:
            window.launch_metadata_enrichment()

            self.assertFalse(window.metadata_enrichment_status_label.isHidden())
            self.assertIn("Select a database", window.metadata_enrichment_status_label.text())
        finally:
            window.close()

    def test_close_event_cancels_active_metadata_enrichment_and_stays_open(self):
        window = self._main_window()

        class FakeThread:
            def __init__(self):
                self.stop_calls = 0

            def isRunning(self):
                return True

            def stop_enrichment(self):
                self.stop_calls += 1

        class FakeCloseEvent:
            def __init__(self):
                self.ignored = False

            def ignore(self):
                self.ignored = True

        try:
            fake_thread = FakeThread()
            window.metadata_enrichment_thread = fake_thread
            event = FakeCloseEvent()

            window.closeEvent(event)

            self.assertTrue(event.ignored)
            self.assertEqual(fake_thread.stop_calls, 1)
            self.assertIs(window.metadata_enrichment_thread, fake_thread)
            self.assertIn("Canceling metadata enrichment", window.metadata_enrichment_status_label.text())
        finally:
            window.metadata_enrichment_thread = None
            window.close()

    def test_close_event_keeps_realtime_session_db_until_dialog_shutdown_completes(self):
        window = self._main_window()

        class FakeRealtimeDialog:
            def __init__(self):
                self.ready = False
                self.shutdown_calls = 0
                self.close_calls = 0

            def request_shutdown(self):
                self.shutdown_calls += 1
                return self.ready

            def is_close_deferred(self):
                return not self.ready

            def close(self):
                self.close_calls += 1

        with tempfile.TemporaryDirectory() as temp_dir:
            session_db = Path(temp_dir) / "session.sqlite"
            session_db.write_bytes(b"")
            fake_dialog = FakeRealtimeDialog()
            window._realtime_session_db_path = session_db
            window.realtime_monitoring_dialog = fake_dialog

            first_event = QCloseEvent()
            window.closeEvent(first_event)

            self.assertFalse(first_event.isAccepted())
            self.assertTrue(session_db.exists())
            self.assertEqual(fake_dialog.shutdown_calls, 1)
            self.assertEqual(fake_dialog.close_calls, 0)

            fake_dialog.ready = True
            second_event = QCloseEvent()
            window.closeEvent(second_event)

            self.assertTrue(second_event.isAccepted())
            self.assertFalse(session_db.exists())
            self.assertEqual(fake_dialog.close_calls, 1)
        window.realtime_monitoring_dialog = None
        window.close()

    def test_close_event_stays_open_when_managed_dialog_rejects_close(self):
        window = self._main_window()

        class BlockingDialog(QDialog):
            def __init__(self):
                super().__init__()
                self.allow_close = False
                self.setWindowTitle("Unsaved editor")

            def closeEvent(self, event):
                if self.allow_close:
                    event.accept()
                else:
                    event.ignore()

        child = window.window_coordinator.open_modeless("blocking_editor", lambda _snapshot: BlockingDialog())
        try:
            first_event = QCloseEvent()

            window.closeEvent(first_event)

            self.assertFalse(first_event.isAccepted())
            self.assertIs(window.window_coordinator.get("blocking_editor"), child)
            self.assertTrue(child.isVisible())
            self.assertIn("Unsaved editor", window.workspace_notice_label.text())

            child.allow_close = True
            second_event = QCloseEvent()
            window.closeEvent(second_event)

            self.assertTrue(second_event.isAccepted())
        finally:
            child.allow_close = True
            try:
                child.close()
            except RuntimeError:
                pass
            window.close()

    def test_root_close_retries_after_deferred_managed_dialog_finishes(self):
        window = self._main_window()

        class DeferredDialog(QDialog):
            def __init__(self):
                super().__init__()
                self.allow_close = False

            def closeEvent(self, event):
                if self.allow_close:
                    event.accept()
                else:
                    event.ignore()

            def is_close_deferred(self):
                return not self.allow_close

        child = window.window_coordinator.open_modeless(
            "deferred_worker",
            lambda _snapshot: DeferredDialog(),
        )
        window.show()
        try:
            first_event = QCloseEvent()
            window.closeEvent(first_event)
            self.assertFalse(first_event.isAccepted())
            self.assertTrue(window._close_deferred_for_children)
            self.assertTrue(window.isVisible())

            child.allow_close = True
            self.assertTrue(child.close())
            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            self.assertFalse(window._close_deferred_for_children)
            self.assertFalse(window.isVisible())
        finally:
            child.allow_close = True
            try:
                child.close()
            except RuntimeError:
                pass
            window.close()

    def test_root_close_requires_fresh_request_after_non_deferred_blocker_closes(self):
        window = self._main_window()

        class BlockingDialog(QDialog):
            def __init__(self):
                super().__init__()
                self.allow_close = False
                self.close_attempts = 0

            def closeEvent(self, event):
                self.close_attempts += 1
                if self.allow_close:
                    event.accept()
                else:
                    event.ignore()

        window.window_coordinator.open_modeless("clean_child", lambda _snapshot: QDialog())
        blocker = window.window_coordinator.open_modeless(
            "persistent_blocker",
            lambda _snapshot: BlockingDialog(),
        )
        window.show()
        try:
            close_event = QCloseEvent()
            window.closeEvent(close_event)
            self.assertFalse(close_event.isAccepted())
            self.assertEqual(window._deferred_close_blockers, set())
            self.assertFalse(window._close_deferred_for_children)
            self.assertEqual(blocker.close_attempts, 1)

            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            self.assertTrue(window.isVisible())
            self.assertEqual(blocker.close_attempts, 1)

            blocker.allow_close = True
            blocker.close()
            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()
            self.assertTrue(window.isVisible())

            window.close()
            self.assertFalse(window.isVisible())
        finally:
            try:
                blocker.allow_close = True
                blocker.close()
            except RuntimeError:
                pass
            window.close()

    def test_dirty_modifydb_cancel_never_arms_automatic_root_close(self):
        window = self._main_window()
        window.show()
        with tempfile.TemporaryDirectory() as temp_dir:
            window.set_db_file(str(Path(temp_dir) / "report.db"))
            window.launch_modifydb_dialog()
            dialog = window.modifydb_dialog
            dialog.populate_table(dialog.reference_table, [("REF-A", 3)])
            dialog.reference_table.item(0, 1).setText("REF-B")

            with patch(
                "metroliza.ui.modify_db.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Cancel,
            ):
                close_event = QCloseEvent()
                window.closeEvent(close_event)

            self.assertFalse(close_event.isAccepted())
            self.assertTrue(window.isVisible())
            self.assertFalse(window._close_deferred_for_children)
            self.assertEqual(window._deferred_close_blockers, set())

            dialog._changes_committed = True
            dialog.close()
            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            self.assertTrue(window.isVisible())
        window.close()

    def test_child_deferral_cancel_requires_fresh_root_close_request(self):
        window = self._main_window()

        class DeferredDialog(QDialog):
            close_deferral_cancelled = pyqtSignal()

            def __init__(self):
                super().__init__()
                self.allow_close = False

            def closeEvent(self, event):
                if self.allow_close:
                    event.accept()
                else:
                    event.ignore()

            def is_close_deferred(self):
                return not self.allow_close

        child = window.window_coordinator.open_modeless(
            "cancelled_deferral",
            lambda _snapshot: DeferredDialog(),
        )
        window.show()
        try:
            close_event = QCloseEvent()
            window.closeEvent(close_event)
            self.assertFalse(close_event.isAccepted())
            self.assertTrue(window._close_deferred_for_children)

            child.close_deferral_cancelled.emit()
            self.assertFalse(window._close_deferred_for_children)
            self.assertEqual(window._deferred_close_blockers, set())

            child.allow_close = True
            child.close()
            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            self.assertTrue(window.isVisible())
        finally:
            child.allow_close = True
            try:
                child.close()
            except RuntimeError:
                pass
            window.close()

    def test_realtime_retention_cancel_clears_deferred_root_close_intent(self):
        from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

        window = self._main_window()

        class DeferredRealtimeDialog:
            def __init__(self):
                self.ready = False
                self.close_calls = 0

            def request_shutdown(self):
                return self.ready

            def is_close_deferred(self):
                return not self.ready

            def close(self):
                self.close_calls += 1

        with tempfile.TemporaryDirectory() as temp_dir:
            session_db = Path(temp_dir) / "session.sqlite"
            IndustrialDataRepository(str(session_db)).upsert_source_profile(
                profile_key="line-a",
                profile_name="Line A",
                source_db_alias="line-a",
                database_type="sqlite",
                source_object_name="events",
            )
            dialog = DeferredRealtimeDialog()
            window._realtime_session_db_path = session_db
            window.realtime_monitoring_dialog = dialog
            window.show()

            first_event = QCloseEvent()
            window.closeEvent(first_event)
            self.assertFalse(first_event.isAccepted())
            self.assertTrue(window._close_deferred_for_realtime)

            dialog.ready = True
            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Cancel,
            ) as question:
                window._on_realtime_monitoring_shutdown_complete()
                self.app.processEvents()

                self.assertTrue(window.isVisible())
                self.assertTrue(session_db.exists())
                self.assertFalse(window._close_deferred_for_realtime)
                self.assertEqual(question.call_count, 1)

                window._on_realtime_monitoring_shutdown_complete()
                self.app.processEvents()
                self.assertEqual(question.call_count, 1)

            with patch(
                "metroliza.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Discard,
            ):
                window.close()

    def test_metadata_enrichment_thread_is_cleared_after_thread_lifecycle_finishes(self):
        window = self._main_window()
        try:
            marker = object()
            window.metadata_enrichment_thread = marker

            window._clear_metadata_enrichment_thread()

            self.assertIsNone(window.metadata_enrichment_thread)
        finally:
            window.close()

    def test_dirty_realtime_source_cancel_never_arms_automatic_root_close(self):
        window = self._main_window()
        window.show()
        with tempfile.TemporaryDirectory() as temp_dir:
            window.set_db_file(str(Path(temp_dir) / "realtime.db"))
            window.launch_realtime_industrial_monitoring_dialog()
            realtime = window.realtime_monitoring_dialog
            realtime.open_source_profiles_dialog()
            self.app.processEvents()
            source_editor = realtime.source_window
            source_editor.source_name_edit.setText("Unsaved line source")

            with patch(
                "metroliza.ui.industrial_source_profiles_dialog.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ):
                close_event = QCloseEvent()
                window.closeEvent(close_event)

            self.assertFalse(close_event.isAccepted())
            self.assertTrue(window.isVisible())
            self.assertFalse(window._close_deferred_for_realtime)
            self.assertTrue(source_editor.isVisible())
            self.assertIn("unsaved source changes", window.workspace_notice_label.text())
            self.assertNotIn("Private dashboard storage", window.workspace_notice_label.text())

            with patch(
                "metroliza.ui.industrial_source_profiles_dialog.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                source_editor.close()
            self.app.processEvents()

            realtime.shutdown_complete.emit()
            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            self.assertTrue(window.isVisible())
            self.assertFalse(window._close_deferred_for_realtime)
        window.close()

    def test_realtime_private_cleanup_failure_keeps_parent_and_correct_retry_notice(self):
        window = self._main_window()
        window.show()
        with tempfile.TemporaryDirectory() as temp_dir:
            window.set_db_file(str(Path(temp_dir) / "realtime.db"))
            with patch(
                "metroliza.ui.realtime_industrial_monitoring_dialog.default_industrial_source_config_path",
                return_value=Path(temp_dir) / "unused-sources.yaml",
            ):
                window.launch_realtime_industrial_monitoring_dialog()
            realtime = window.realtime_monitoring_dialog
            owned = realtime._dashboard_temp_dir
            directory = Path(owned.name)
            cleanup = owned.cleanup
            attempts = []

            def fail_once():
                attempts.append(True)
                if len(attempts) == 1:
                    raise OSError("synthetic cleanup detail")
                cleanup()

            try:
                with patch.object(owned, "cleanup", side_effect=fail_once):
                    event = QCloseEvent()
                    window.closeEvent(event)
                    self.assertFalse(event.isAccepted())
                    self.assertTrue(window.isVisible())
                    self.assertFalse(window._close_deferred_for_realtime)
                    self.assertIs(realtime._dashboard_temp_dir, owned)
                    self.assertTrue(directory.is_dir())
                    self.assertTrue(realtime.dashboard_cleanup_retry_required())
                    self.assertEqual(
                        window.workspace_notice_label.text(),
                        "Private dashboard storage could not be removed. Close again to retry.",
                    )
                    self.assertNotIn("synthetic", window.workspace_notice_label.text())
                    self.assertTrue(window.close())
                self.assertEqual(len(attempts), 2)
                self.assertFalse(directory.exists())
            finally:
                window.close()

    def test_realtime_deferred_private_cleanup_failure_notifies_parent_and_retries(self):
        import threading
        import time
        from PyQt6 import sip
        from PyQt6.QtTest import QSignalSpy, QTest
        from metroliza.industrial.realtime.realtime_dashboard_service import RealtimeDashboardService

        def wait_until(predicate):
            deadline = time.monotonic() + 3
            while not predicate() and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(5)
            self.assertTrue(predicate())

        window = self._main_window()
        window.show()
        entered = threading.Event()
        release = threading.Event()
        worker = None
        snapshot = RealtimeDashboardService.dashboard_snapshot

        def gated_snapshot(service):
            entered.set()
            assert release.wait(3), "test did not release the real dashboard worker"
            return snapshot(service)

        with tempfile.TemporaryDirectory() as temp_dir:
            database = str(Path(temp_dir) / "realtime.db")
            ensure_report_schema(database)
            window.set_db_file(database)
            with patch(
                "metroliza.ui.realtime_industrial_monitoring_dialog.default_industrial_source_config_path",
                return_value=Path(temp_dir) / "unused-sources.yaml",
            ):
                window.launch_realtime_industrial_monitoring_dialog()
            realtime = window.realtime_monitoring_dialog
            owned = realtime._dashboard_temp_dir
            directory = Path(owned.name)
            output = realtime._default_dashboard_path()
            cleanup = owned.cleanup
            attempts = []
            completions = QSignalSpy(realtime.shutdown_complete)

            class StaleFailureEmitter(QDialog):
                shutdown_cleanup_failed = pyqtSignal()

            stale = StaleFailureEmitter(window)
            stale.shutdown_cleanup_failed.connect(window._on_realtime_shutdown_cleanup_failed)
            notice_before_close = window.workspace_notice_label.text()
            realtime.shutdown_cleanup_failed.emit()
            self.assertEqual(window.workspace_notice_label.text(), notice_before_close)

            def fail_once():
                attempts.append(True)
                if len(attempts) == 1:
                    raise OSError("synthetic cleanup detail")
                cleanup()

            try:
                with patch.object(owned, "cleanup", side_effect=fail_once), patch.object(
                    RealtimeDashboardService, "dashboard_snapshot", gated_snapshot,
                ):
                    realtime._schedule_dashboard_write(open_after=False)
                    wait_until(entered.is_set)
                    worker = realtime.dashboard_thread
                    self.assertTrue(worker.isRunning())
                    event = QCloseEvent()
                    window.closeEvent(event)
                    self.assertFalse(event.isAccepted())
                    self.assertTrue(window._close_deferred_for_realtime)
                    self.assertTrue(realtime.is_close_deferred())
                    self.assertEqual(attempts, [])
                    stale.shutdown_cleanup_failed.emit()
                    self.assertTrue(window._close_deferred_for_realtime)
                    # An earlier child close may already have queued its retry.
                    window._close_deferred_for_children = True
                    window._deferred_child_close_retry_scheduled = True
                    release.set()
                    wait_until(lambda: bool(attempts))
                    self.assertIsNone(realtime.dashboard_thread)
                    self.assertIn("Real-time Industrial Monitoring", output.read_text(encoding="utf-8"))
                    self.assertEqual(len(completions), 0)
                    self.assertTrue(window.isVisible())
                    self.assertFalse(window._close_deferred_for_realtime)
                    self.assertFalse(window._close_deferred_for_children)
                    self.assertFalse(window._deferred_child_close_retry_scheduled)
                    self.assertEqual(window._deferred_close_blockers, set())
                    self.assertFalse(realtime.is_close_deferred())
                    self.assertIs(realtime._dashboard_temp_dir, owned)
                    self.assertTrue(directory.is_dir())
                    self.assertTrue(realtime.dashboard_cleanup_retry_required())
                    self.assertEqual(
                        window.workspace_notice_label.text(),
                        "Private dashboard storage could not be removed. Close again to retry.",
                    )
                    self.assertTrue(window.workspace_notice_label.isVisible())
                    self.assertNotIn("synthetic", window.workspace_notice_label.text())
                    window._retry_deferred_child_close()
                    self.app.processEvents()
                    self.assertTrue(window.isVisible())
                    self.assertEqual(len(attempts), 1)
                    self.assertTrue(window.close())
                self.assertEqual(len(attempts), 2)
                self.assertFalse(directory.exists())
            finally:
                release.set()
                if worker is not None and not sip.isdeleted(worker):
                    self.assertTrue(worker.wait(3000))
                self.app.processEvents()
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.assertTrue(sip.isdeleted(window))
                if worker is not None:
                    self.assertTrue(sip.isdeleted(worker))

    def test_realtime_shutdown_retry_intent_is_consumed_before_other_blocker(self):
        window = self._main_window()

        class _ReadyRealtime:
            def request_shutdown(self):
                return True

            def close(self):
                return True

        class _DirtyChild(QDialog):
            def __init__(self):
                super().__init__()
                self.allow_close = False

            def closeEvent(self, event):
                if self.allow_close:
                    event.accept()
                else:
                    event.ignore()

        blocker = window.window_coordinator.open_modeless(
            "dirty_child_after_realtime",
            lambda _snapshot: _DirtyChild(),
        )
        window.realtime_monitoring_dialog = _ReadyRealtime()
        window._close_deferred_for_realtime = True
        window.show()
        try:
            window._on_realtime_monitoring_shutdown_complete()
            self.app.processEvents()

            self.assertTrue(window.isVisible())
            self.assertFalse(window._close_deferred_for_realtime)

            blocker.allow_close = True
            blocker.close()
            for _ in range(4):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

            window.realtime_monitoring_dialog = _ReadyRealtime()
            window._on_realtime_monitoring_shutdown_complete()
            self.app.processEvents()

            self.assertTrue(window.isVisible())
            self.assertFalse(window._close_deferred_for_realtime)
        finally:
            window.realtime_monitoring_dialog = None
            blocker.allow_close = True
            try:
                blocker.close()
            except RuntimeError:
                pass
            window.close()

    def test_realtime_relaunch_rebinds_after_dirty_source_draft_is_resolved(self):
        window = self._main_window()
        window.show()
        with tempfile.TemporaryDirectory() as temp_dir:
            first_db = str(Path(temp_dir) / "first.db")
            second_db = str(Path(temp_dir) / "second.db")
            ensure_report_schema(first_db)
            ensure_report_schema(second_db)
            window.set_db_file(first_db)
            window.launch_realtime_industrial_monitoring_dialog()
            realtime = window.realtime_monitoring_dialog
            realtime.open_source_profiles_dialog()
            self.app.processEvents()
            source_editor = realtime.source_window
            source_editor.source_name_edit.setText("Unsaved line source")

            with patch(
                "metroliza.ui.industrial_source_profiles_dialog.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ):
                window.set_db_file(second_db)

            self.assertEqual(window.db_file, second_db)
            self.assertEqual(realtime.db_file, first_db)
            self.assertIs(window.realtime_monitoring_dialog, realtime)

            with patch(
                "metroliza.ui.industrial_source_profiles_dialog.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ):
                source_editor.close()
            self.app.processEvents()

            window.launch_realtime_industrial_monitoring_dialog()

            self.assertIs(window.realtime_monitoring_dialog, realtime)
            self.assertIs(window.window_coordinator.get("realtime_monitor"), realtime)
            self.assertEqual(realtime.db_file, second_db)
            self.assertTrue(realtime.isVisible())
        window.close()

    def test_feature_import_warmup_imports_deferred_modules(self):
        imported_modules = []

        def fake_importer(module_name):
            imported_modules.append(module_name)
            return object()

        loaded_modules, failed_modules = warm_feature_imports(importer=fake_importer)

        expected_modules = [module_name for _label, module_name in FEATURE_IMPORT_WARMUP_MODULES]
        self.assertEqual(imported_modules, expected_modules)
        self.assertEqual(loaded_modules, expected_modules)
        self.assertEqual(failed_modules, [])

    def test_feature_import_warmup_keeps_failures_non_fatal(self):
        expected_modules = [module_name for _label, module_name in FEATURE_IMPORT_WARMUP_MODULES]
        failing_module = expected_modules[1]

        def fake_importer(module_name):
            if module_name == failing_module:
                raise RuntimeError("boom")
            return object()

        loaded_modules, failed_modules = warm_feature_imports(importer=fake_importer)

        self.assertNotIn(failing_module, loaded_modules)
        self.assertEqual(len(failed_modules), 1)
        self.assertEqual(failed_modules[0]["module"], failing_module)
        self.assertEqual(failed_modules[0]["error_type"], "RuntimeError")
        self.assertEqual(failed_modules[0]["message"], "boom")


if __name__ == "__main__":
    unittest.main()


def _wait_for_filter_shutdown(predicate):
    import time
    from PyQt6.QtTest import QTest

    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(5)
    assert predicate(), "Filter shutdown did not finish"


@pytest.mark.parametrize(
    ("first_selected", "next_selected"),
    [(True, True), (False, True), (True, False)],
    ids=["database-to-database", "session-to-database", "database-to-session"],
)
def test_realtime_reopen_uses_current_workspace_database(tmp_path, qapplication_session, first_selected, next_selected):
    from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

    settings = QSettings(str(tmp_path / "realtime.ini"), QSettings.Format.IniFormat)
    window = MainWindow("test", None, ui_preferences=UiPreferences(settings))
    first_database = str(tmp_path / "first.sqlite")
    next_database = str(tmp_path / "next.sqlite")
    for database in (first_database, next_database):
        ensure_report_schema(database)

    try:
        if first_selected:
            assert window.set_db_file(first_database)
        window.launch_realtime_industrial_monitoring_dialog()
        first_monitor = window.realtime_monitoring_dialog
        first_path = Path(first_monitor.db_file)
        assert first_monitor.temporary_session is not first_selected
        assert first_monitor.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapplication_session.processEvents()
        assert window.window_coordinator.get("realtime_monitor") is None
        assert "realtime_monitor" in window.window_coordinator.registered_window_ids
        closed_session = first_path.read_bytes() if not first_selected and first_path.exists() else None

        assert window.set_db_file(next_database if next_selected else None)
        assert window.workspace_context.snapshot.database_file == (next_database if next_selected else None)
        window.launch_realtime_industrial_monitoring_dialog()
        monitor = window.realtime_monitoring_dialog
        assert monitor is not first_monitor
        assert monitor.db_file == window.last_realtime_dashboard_db_path
        assert monitor.temporary_session is not next_selected
        assert Path(monitor.db_file) != first_path
        if next_selected:
            assert monitor.db_file == next_database
            assert monitor._database_source_binding is window._database_source_binding(next_database)
            with monitor._database_component(IndustrialDataRepository, standalone=monitor.source_repository) as repository:
                repository.upsert_source_profile(
                    profile_key="reopened", profile_name="Reopened monitor",
                    source_db_alias="fixture", database_type="sqlite", source_object_name="events",
                )
            profiles = IndustrialDataRepository(monitor.db_file).list_source_profiles()
            assert [profile.profile_key for profile in profiles] == ["reopened"]
        else:
            assert monitor._database_source_binding is None
            assert Path(monitor.db_file).is_file()

        if first_selected:
            assert IndustrialDataRepository(first_database).list_source_profiles() == []
        else:
            assert (first_path.read_bytes() if first_path.exists() else None) == closed_session
    finally:
        window.close()


def test_name_matching_preserves_file_created_after_pending_database_selection(tmp_path, qapplication_session):
    settings = QSettings(str(tmp_path / "mapping.ini"), QSettings.Format.IniFormat)
    window = MainWindow("test", None, ui_preferences=UiPreferences(settings))
    database = tmp_path / "pending.sqlite"
    try:
        assert window.set_db_file(str(database))
        assert not database.exists()
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE independent_data (value TEXT)")
            connection.execute("INSERT INTO independent_data VALUES ('owned elsewhere')")
        original = database.read_bytes()

        window.launch_characteristic_mapping_dialog()

        assert window.characteristic_mapping_dialog is None
        assert "selected database" in window.statusBar().currentMessage().lower()
        assert database.read_bytes() == original
    finally:
        window.close()


@pytest.mark.parametrize("blocked_in", ["schema", "sqlite_lock"])
@pytest.mark.parametrize("cancel_dialog", [False, True])
def test_main_close_drains_cancelled_and_replaced_filter_loaders(tmp_path, monkeypatch, blocked_in, cancel_dialog):
    import sqlite3
    import threading

    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    from metroliza.reports import filter_values
    from metroliza.ui.filter_dialog import FilterDialog
    from metroliza.ui.filter_values_loader import _RUNNING_LOADERS

    app = QApplication.instance() or QApplication([])
    qt_errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: qt_errors.append(error))
    preferences = UiPreferences(QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat))
    window = MainWindow(version_label="test", days_until_expiration=None, ui_preferences=preferences)
    database = str(tmp_path / "shutdown.sqlite")
    original_ensure = filter_values.ensure_report_schema
    original_ensure(database)
    release = threading.Event()
    started = []
    writer = sqlite3.connect(database)
    if blocked_in == "sqlite_lock":
        writer.execute("BEGIN IMMEDIATE")

    def blocked_ensure(*args, **kwargs):
        started.append(threading.get_ident())
        if blocked_in == "schema":
            assert release.wait(5)
        return original_ensure(*args, **kwargs)

    monkeypatch.setattr(filter_values, "ensure_report_schema", blocked_ensure)
    dialog = None
    try:
        window.show()
        dialog = FilterDialog(window, db_file=database)
        dialog.show()
        _wait_for_filter_shutdown(lambda: len(started) == 1)
        first = dialog._value_loader
        dialog.populate_list_widgets()  # First loader remains retained after replacement.
        _wait_for_filter_shutdown(lambda: len(started) == 2)
        second = dialog._value_loader
        if cancel_dialog:
            dialog.reject()  # Neither worker remains reachable through the dialog now.
            assert dialog._value_loader is None
        else:
            dialog.hide()
            assert not second.isInterruptionRequested()
        assert {first, second}.issubset(_RUNNING_LOADERS)
        assert first.isRunning() and second.isRunning()

        assert window.close() is False
        assert window.isVisible()
        assert first.isInterruptionRequested() and second.isInterruptionRequested()
        assert "filter" in window.workspace_notice_label.text().lower()
        # The close waits asynchronously: other GUI events run while SQLite is blocked.
        heartbeats = []
        QTimer.singleShot(0, lambda: heartbeats.append(True))
        QTest.qWait(30)
        assert heartbeats == [True]
        assert window.isVisible()

        def unblock():
            writer.rollback()
            release.set()

        QTimer.singleShot(0, unblock)
        _wait_for_filter_shutdown(lambda: not window.isVisible())
        # This assertion precedes any test-owned cleanup: closure itself must drain.
        assert not _RUNNING_LOADERS
    finally:
        writer.rollback()
        release.set()
        if dialog is not None:
            dialog.close()
        _wait_for_filter_shutdown(lambda: not _RUNNING_LOADERS)
        writer.close()
        window.close()
        app.processEvents()
        assert not qt_errors, "Unhandled exception in Qt callback"


def test_filter_load_can_retry_if_another_shutdown_guard_keeps_main_open(tmp_path, monkeypatch):
    import threading

    from PyQt6.QtCore import Qt
    from metroliza.ui import filter_values_loader
    from metroliza.ui.filter_dialog import FilterDialog

    app = QApplication.instance() or QApplication([])
    qt_errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *error: qt_errors.append(error))
    preferences = UiPreferences(QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat))
    window = MainWindow(version_label="test", days_until_expiration=None, ui_preferences=preferences)
    started = threading.Event()
    release = threading.Event()

    def gated_load(*_args, **kwargs):
        started.set()
        assert release.wait(5)
        return {attribute: ("X", "Y") for attribute, _, _ in kwargs["specs"]}

    monkeypatch.setattr(filter_values_loader, "load_filter_values", gated_load)
    monkeypatch.setattr(window, "_resolve_realtime_session_before_discard", lambda **_kwargs: (False, None))
    dialog = None
    try:
        window.show()
        dialog = FilterDialog(window, db_file="synthetic.sqlite")
        _wait_for_filter_shutdown(started.is_set)
        assert window.close() is False
        release.set()
        _wait_for_filter_shutdown(lambda: "Temporary realtime data was kept" in window.workspace_notice_label.text())
        assert window.isVisible()
        assert not filter_values_loader._RUNNING_LOADERS
        assert not dialog._values_loading
        assert not dialog.apply_button.isEnabled()
        dialog.show()
        _wait_for_filter_shutdown(lambda: not dialog._values_loading)
        assert dialog.apply_button.isEnabled()
        assert dialog.ax_list.findItems("Y", Qt.MatchFlag.MatchExactly)
    finally:
        release.set()
        if dialog is not None:
            dialog.close()
        _wait_for_filter_shutdown(lambda: not filter_values_loader._RUNNING_LOADERS)
        monkeypatch.setattr(window, "_resolve_realtime_session_before_discard", lambda **_kwargs: (True, None))
        window.close()
        app.processEvents()
        assert not qt_errors, "Unhandled exception in Qt callback"


def test_feature_warmup_thread_lifecycle_and_failure_reporting(qapplication_session, monkeypatch):
    import threading
    from PyQt6.QtCore import QTimer
    from metroliza.ui import main_window as module

    monkeypatch.delenv(module.WARMUP_IN_THREAD_ENV, raising=False)
    modules = (("first", "synthetic.first"), ("last", "synthetic.last"))
    monkeypatch.setattr(module, "FEATURE_IMPORT_WARMUP_MODULES", modules)
    events, calls, callbacks, ticks = [], [], [], []
    monkeypatch.setattr(module, "record_event", lambda name, **kw: events.append((name, kw)))
    monkeypatch.setattr(module, "CustomLogger", lambda *a, **kw: None)
    entered, release = threading.Event(), threading.Event()
    window = MainWindow("test", None)

    def importer(name):
        calls.append((name, threading.get_ident()))
        if name == "synthetic.first":
            entered.set()
            assert release.wait(5)
            raise ValueError("synthetic failure")

    window._feature_import_warmup_importer = importer
    window.schedule_feature_import_warmup(delay_ms=0, on_finished=lambda: callbacks.append(1))
    try:
        _wait_for_filter_shutdown(entered.is_set)
        assert window._feature_import_warmup_thread.daemon is False
        QTimer.singleShot(0, lambda: ticks.append(1))
        _wait_for_filter_shutdown(lambda: bool(ticks))
        assert not window._feature_import_warmup_completed
        release.set()
        _wait_for_filter_shutdown(lambda: window._feature_import_warmup_completed)
        window._finish_feature_import_warmup()
        assert callbacks == [1]
        assert [name for name, _ in calls] == [name for _, name in modules]
        assert all(ident != threading.get_ident() for _, ident in calls)
        assert window._feature_import_warmup_failures == [
            {"module": "synthetic.first", "error_type": "ValueError", "message": "synthetic failure"}
        ]
        assert [kw["status"] for name, kw in events if name == "feature_warmup_module_done"] == ["failed", "loaded"]
        assert window.statusBar().currentMessage() == "Some tools will finish loading when opened."
    finally:
        release.set()
        window.close()
    assert not any(t.name == "metroliza-feature-warmup" for t in threading.enumerate())


def test_feature_warmup_close_cancels_queue_and_bounds_join(qapplication_session, monkeypatch):
    import threading
    import time
    from metroliza.ui import main_window as module

    monkeypatch.delenv(module.WARMUP_IN_THREAD_ENV, raising=False)
    monkeypatch.setattr(module, "FEATURE_IMPORT_WARMUP_MODULES", (("one", "one"), ("two", "two")))
    entered, release = threading.Event(), threading.Event()
    calls, callbacks = [], []
    window = MainWindow("test", None)

    def importer(name):
        calls.append(name)
        entered.set()
        assert release.wait(5)

    window._feature_import_warmup_importer = importer
    window.schedule_feature_import_warmup(delay_ms=0, on_finished=lambda: callbacks.append(1))
    thread = None
    try:
        _wait_for_filter_shutdown(entered.is_set)
        thread = window._feature_import_warmup_thread
        join_calls = []
        original_join = thread.join

        def join_spy(*args, **kwargs):
            join_calls.append((args, kwargs))
            return original_join(*args, **kwargs)

        monkeypatch.setattr(thread, "join", join_spy)
        started = time.monotonic()
        window.close()
        assert time.monotonic() - started < 5  # Hang guard, not a GUI timing budget.
        assert join_calls == [((), {"timeout": module.FEATURE_WARMUP_JOIN_TIMEOUT_S})]
        assert not release.is_set()
        assert thread.is_alive()
    finally:
        release.set()
        if thread is not None:
            thread.join(5)
        window.close()
    assert not thread.is_alive()
    assert calls == ["one"]
    assert callbacks == []


def test_feature_warmup_diagnostic_opt_out_and_close_before_start(qapplication_session, monkeypatch):
    import threading
    from metroliza.ui import main_window as module

    monkeypatch.setenv(module.WARMUP_IN_THREAD_ENV, "0")
    monkeypatch.setattr(module, "FEATURE_IMPORT_WARMUP_MODULES", (("one", "one"),))
    calls = []
    window = MainWindow("test", None)
    window._feature_import_warmup_importer = lambda name: calls.append(threading.get_ident())
    window.schedule_feature_import_warmup(delay_ms=0)
    _wait_for_filter_shutdown(lambda: window._feature_import_warmup_completed)
    assert calls == [threading.get_ident()]
    window.close()
    window = MainWindow("test", None)
    window._feature_import_warmup_importer = lambda name: calls.append(name)
    window.schedule_feature_import_warmup(delay_ms=0)
    window.close()
    qapplication_session.processEvents()
    assert calls == [threading.get_ident()]
