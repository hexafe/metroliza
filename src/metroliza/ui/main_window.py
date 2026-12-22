import base64
import importlib
import importlib.util
import os
import sqlite3
import sys
from pathlib import Path
import tempfile
import threading
from time import perf_counter
from typing import Callable

from metroliza.ui.control_state import availability_reason, set_available
from metroliza.app.analysis_history_policy import history_recording_enabled, set_history_recording_enabled
from metroliza.app.startup_profile import record_event
from metroliza.reports.db import (
    DatabaseSourceChanged,
    SQLiteFileBinding,
    sqlite_readonly_connection_scope,
    sqlite_selected_reports_connection_scope,
)
from metroliza.resources.app_assets import encoded_icon
from metroliza.shared.custom_logger import CustomLogger
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
from metroliza.ui.help_menu import WORKSPACE_MANUALS, build_help_menu
from metroliza.ui.shortcuts import (
    LEGACY_MAIN_SHORTCUTS, MAIN_SHORTCUTS, WORKSPACE_SHORTCUTS,
    bind_shortcut, set_mnemonic, shortcut_tooltip, visible_shortcut,
)
from PyQt6.QtCore import QByteArray, QEvent, QSettings, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QActionGroup, QIcon, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QGridLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from metroliza.ui.workspace_context import WorkspaceContext
from metroliza.ui.ui_preferences import UiPreferences
from metroliza.app.recent_locations import RecentLocations
from metroliza.shared.path_checks import path_exists, path_is_dir, path_is_file
from metroliza.ui.window_coordinator import (
    WindowContextPolicy,
    WindowCoordinator,
)
from metroliza.ui.workspace_context import WorkspaceField
from metroliza.ui.ui_foundation import (
    workflow_action,
    apply_metroliza_theme,
    apply_metroliza_application_theme,
    configure_accessibility,
    configure_window_size,
    section_label,
    secondary_label,
    set_button_role,
    set_status_variant,
    status_chip,
    path_field,
    update_path_field,
)


WARMUP_IN_THREAD_ENV = "METROLIZA_WARMUP_IN_THREAD"
FEATURE_WARMUP_JOIN_TIMEOUT_S = 0.25

FEATURE_IMPORT_WARMUP_MODULES = (
    ("Parse Reports", "metroliza.ui.parsing_dialog"),
    ("Export Workbook", "metroliza.ui.export_dialog"),
    ("CSV Summary", "metroliza.ui.industrial_analytics_dialog"),
    ("Industrial Data", "metroliza.ui.industrial_data_dialog"),
    ("Metadata Enrichment", "metroliza.parsing.metadata_enrichment_thread"),
    ("Modify Database", "metroliza.ui.modify_db"),
    ("Match Characteristic Names", "metroliza.ui.characteristic_mapping_dialog"),
    ("Parser Profiles", "metroliza.ui.parser_plugin_wizard"),
    ("Realtime Monitor", "metroliza.ui.realtime_industrial_monitoring_dialog"),
    ("Export Pipeline", "metroliza.exporting.export_data_thread"),
)


def warm_feature_imports(importer=importlib.import_module):
    """Preload feature modules so opening them from the main window is immediate."""
    record_event("feature_warmup_start", module_count=len(FEATURE_IMPORT_WARMUP_MODULES))
    warmup_start = perf_counter()
    loaded_modules = []
    failed_modules = []
    for label, module_name in FEATURE_IMPORT_WARMUP_MODULES:
        loaded_module, failed_module = _warm_feature_module(
            label,
            module_name,
            importer=importer,
        )
        if loaded_module is not None:
            loaded_modules.append(loaded_module)
        if failed_module is not None:
            failed_modules.append(failed_module)
    record_event(
        "feature_warmup_done",
        loaded_count=len(loaded_modules),
        failed_count=len(failed_modules),
        elapsed_ms=round((perf_counter() - warmup_start) * 1000, 3),
    )
    return loaded_modules, failed_modules


def _warm_feature_module(label, module_name, *, importer):
    module_start = perf_counter()
    record_event("feature_warmup_module_start", label=label, module=module_name)
    try:
        importer(module_name)
    except Exception as exc:  # pragma: no cover - exercised through tests with fakes
        elapsed_ms = (perf_counter() - module_start) * 1000
        record_event(
            "feature_warmup_module_done",
            label=label,
            module=module_name,
            status="failed",
            elapsed_ms=round(elapsed_ms, 3),
            error_type=type(exc).__name__,
        )
        return None, {
            "module": module_name,
            "error_type": type(exc).__name__,
            "message": str(exc),
        }

    elapsed_ms = (perf_counter() - module_start) * 1000
    record_event(
        "feature_warmup_module_done",
        label=label,
        module=module_name,
        status="loaded",
        elapsed_ms=round(elapsed_ms, 3),
    )
    return module_name, None


class WorkspaceNavigationCombo(QComboBox):
    """Arrow/type-ahead/wheel selection previews; explicit confirmation opens work."""

    confirmed = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self._confirming_popup = False
        self.view().installEventFilter(self)
        self.view().viewport().installEventFilter(self)
        self.activated.connect(self._popup_activated)

    def _popup_activated(self, index):
        if self._confirming_popup:
            self._confirming_popup = False
            self.confirmed.emit(index)

    def _clear_popup_confirmation(self):
        self._confirming_popup = False

    def eventFilter(self, watched, event):
        key_confirmation = (event.type() == QEvent.Type.KeyPress
                            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                            and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier))
        mouse_confirmation = (event.type() == QEvent.Type.MouseButtonRelease
                              and event.button() == Qt.MouseButton.LeftButton)
        if key_confirmation:
            index = self.view().currentIndex().row()
            if index >= 0:
                self.setCurrentIndex(index)
                self.hidePopup()
                self.confirmed.emit(index)
            return True
        if mouse_confirmation:
            self._confirming_popup = True
            QTimer.singleShot(0, self._clear_popup_confirmation)
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if (not self.view().isVisible() and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)):
            self.confirmed.emit(self.currentIndex())
            event.accept()
            return
        super().keyPressEvent(event)


_UNCHANGED_WORKSPACE_SOURCE = object()


class MainWindow(QMainWindow):
    """A main window class that provides the user interface for the Metroliza application."""

    def __init__(self, version_label, days_until_expiration, *, ui_preferences=None):
        """Initialize the main window and its components.

        Args:
            VERSION_DATE (str): The version and date of the application.
        """
        super().__init__()
        self.ui_preferences = ui_preferences or UiPreferences(QSettings("Hexafe", "Metroliza"))

        self.recent_locations = RecentLocations(self.ui_preferences._settings)
        self._export_ready = False

        # Initialize the main window and layout
        if days_until_expiration is None:
            self.setWindowTitle(f"Metroliza [{version_label}]")
        else:
            self.setWindowTitle(f"Metroliza [{version_label}] ({days_until_expiration+1} day{'s' if days_until_expiration+1 > 1 else ''} left)")
        configure_window_size(self, minimum=(720, 480), initial=(1100, 740), screen_margin=32)
        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.layout = QVBoxLayout()
        self.layout.setContentsMargins(8, 8, 8, 8)
        self.layout.setSpacing(4)
        self.central_widget.setLayout(self.layout)
        self.days_until_expiration = days_until_expiration

        # Set the window icon without importing the loading GIF asset bundle.
        self.setWindowIcon(self.decode_icon(encoded_icon))

        # Initialize the dialogs and attributes
        self._skip_navigation_release = False
        self._module_launch_buttons = {}
        self._module_context_labels = {}
        self.parsing_dialog = None
        self.csv_summary_dialog = None
        self.modifydb_dialog = None
        self.characteristic_mapping_dialog = None
        self.export_dialog = None
        self._last_report_import = None
        self.metadata_enrichment_thread = None
        self.metadata_enrichment_error_message = None
        self.industrial_data_dialog = None
        self.realtime_monitoring_dialog = None
        self.last_realtime_dashboard_path = None
        self.last_realtime_dashboard_db_path = None
        self._realtime_session_db_path = None
        self._pending_realtime_database = None
        self._pending_realtime_source = None
        self._recovered_realtime_db_paths: set[SQLiteFileBinding] = set()
        self._accepted_database_source = None
        self._close_deferred_for_realtime = False
        self._close_deferred_for_children = False
        self._close_deferred_for_reports = False
        self._reports_workspace = None
        self._reports_first_paint = False
        self._database_workflow_buttons = []
        self._deferred_close_blockers: set[str] = set()
        self._deferred_child_close_retry_scheduled = False
        self.parser_plugin_wizard_dialog = None
        self.directory = None
        self.db_file = None
        self.report_grouping_draft = None
        self.workspace_context = WorkspaceContext()
        self.workspace_context.snapshot_changed.connect(self._on_workspace_snapshot_changed)
        self.window_coordinator = WindowCoordinator(self.workspace_context, parent=self)
        self.window_coordinator.window_closed.connect(self._on_coordinated_window_closed)
        self.window_coordinator.database_switch_finished.connect(self._show_database_switch)
        self.window_coordinator.window_close_deferral_cancelled.connect(
            self._on_coordinated_close_deferral_cancelled
        )
        self._coordinated_window_attributes = {
            "csv_summary": "csv_summary_dialog",
            "modify_database": "modifydb_dialog",
            "characteristic_mapping": "characteristic_mapping_dialog",
            "export": "export_dialog",
            "industrial_data": "industrial_data_dialog",
            "realtime_monitor": "realtime_monitoring_dialog",
            "parser_profiles": "parser_plugin_wizard_dialog",
        }
        self._feature_import_warmup_completed = False
        self._feature_import_warmup_scheduled = False
        self._feature_import_warmup_failures = []
        self._feature_import_warmup_loaded_modules = []
        self._feature_import_warmup_queue = []
        self._feature_import_warmup_start = None
        self._feature_import_warmup_on_finished = None
        self._feature_import_warmup_status_callback = None
        self._feature_import_warmup_importer = importlib.import_module
        self._feature_import_warmup_thread = None
        self._feature_import_warmup_stop = threading.Event()
        self._feature_import_warmup_closed = False
        self._feature_import_warmup_timer = QTimer(self)
        self._feature_import_warmup_timer.setInterval(25)
        self._feature_import_warmup_timer.timeout.connect(self._poll_feature_import_warmup)
        QApplication.instance().aboutToQuit.connect(self._stop_feature_import_warmup)

        # Initialize and set up command-center widgets
        self.workflow_label = section_label("Workflow")
        self.context_label = section_label("Current context")
        self.source_status_label = status_chip("Source: not selected", "neutral")
        self.database_status_label = status_chip("Database: not selected", "neutral")
        self.source_path_field = path_field()
        self.database_path_field = path_field()
        for field, name in ((self.source_path_field, "Report source path"),
                            (self.database_path_field, "Database path")):
            field.setAccessibleName(name)
            field.setAccessibleDescription("Full path; right-click for Copy path.")
        self.workflow_hint_label = secondary_label("Review and import reports in Reports, then prepare or export the database.")
        self.workflow_next_step_label = status_chip(
            "Next step: choose reports and create or select a database.",
            "warning",
        )
        self.database_change_label = secondary_label("")
        self.database_change_label.setTextFormat(Qt.TextFormat.PlainText)
        self.database_change_label.setAccessibleName("Last database change")
        self.database_change_label.setWordWrap(True)
        self.database_change_label.hide()
        self.workspace_notice_label = status_chip("Workspace ready", "neutral")
        self.workspace_notice_label.setVisible(False)
        self.parse_button = QPushButton("Parse Reports")
        self.home_next_action = self.parse_button
        self.home_archive_action = QPushButton("Wybierz archiwum…")
        self.home_archive_action.setToolTip("Choose an archive of reports to review.")
        set_button_role(self.home_archive_action, "secondary")
        self.home_review_action = QPushButton("Review / import reports")
        self.home_review_action.setToolTip("Open Reports and review or import selected reports.")
        set_button_role(self.home_review_action, "secondary")
        self.home_report_result = secondary_label("")
        self.home_report_progress = secondary_label("")
        self.home_cancel_report = workflow_action(QPushButton("Cancel report operation"), "stop")
        self.modifydb_button = QPushButton("Modify Database")
        self.export_button = QPushButton("Export Workbook")
        self.export_import_batch_button = QPushButton("Export last import")
        self.export_import_batch_button.setToolTip("Export only the reports saved by the last import.")
        self.export_import_batch_button.hide()
        self.map_characteristics_button = QPushButton("Match Characteristic Names")
        self.metadata_enrichment_status_label = status_chip("Metadata enrichment idle", "neutral")
        self.metadata_enrichment_progress_bar = QProgressBar()
        self.cancel_metadata_enrichment_button = QPushButton("Cancel")
        set_button_role(self.parse_button, "primary")
        set_button_role(self.export_button, "secondary")
        set_button_role(self.modifydb_button, "secondary")
        set_button_role(self.map_characteristics_button, "secondary")
        set_button_role(self.cancel_metadata_enrichment_button, "danger")
        self.setup_button_tooltips()

        # Set up menu items
        self.setup_menu_actions()

        # Add buttons to the layout and connect signals
        self.setup_buttons_layout()
        self._setup_shortcuts()
        self._sync_context_rows()
        self._restore_ui_preferences()
        apply_metroliza_theme(self)

    def schedule_feature_import_warmup(
        self,
        *,
        delay_ms: int = 100,
        on_finished: Callable[[], None] | None = None,
        status_callback: Callable[[str], None] | None = None,
    ) -> None:
        """Schedule feature import warmup after the first visible window paint."""
        if self._feature_import_warmup_closed:
            return
        if self._feature_import_warmup_completed:
            if on_finished is not None:
                QTimer.singleShot(0, on_finished)
            return
        if self._feature_import_warmup_completed or self._feature_import_warmup_scheduled:
            return
        from metroliza.app.startup_stall_probe import begin_post_paint_probe

        begin_post_paint_probe()
        self._feature_import_warmup_scheduled = True
        self._feature_import_warmup_on_finished = on_finished
        self._feature_import_warmup_status_callback = status_callback
        self._feature_import_warmup_loaded_modules = []
        self._feature_import_warmup_failures = []
        self._feature_import_warmup_queue = list(FEATURE_IMPORT_WARMUP_MODULES)
        self._feature_import_warmup_start = None
        record_event("feature_warmup_scheduled", delay_ms=max(0, int(delay_ms)))
        self.statusBar().showMessage("Loading tools...", 2000)
        if status_callback is not None:
            status_callback("Loading tools...")
        QTimer.singleShot(max(0, int(delay_ms)), self._preload_next_feature_import)

    def _preload_next_feature_import(self):
        """Load the next feature module and yield back to Qt before continuing."""
        if self._feature_import_warmup_completed or self._feature_import_warmup_closed:
            return

        if os.getenv(WARMUP_IN_THREAD_ENV) != "0" and self._feature_import_warmup_queue:
            self._start_threaded_feature_import_warmup()
            return

        if not self._feature_import_warmup_queue:
            self._finish_feature_import_warmup()
            return

        if len(self._feature_import_warmup_queue) == len(FEATURE_IMPORT_WARMUP_MODULES):
            self._feature_import_warmup_start = perf_counter()
            record_event("feature_warmup_start", module_count=len(FEATURE_IMPORT_WARMUP_MODULES))

        label, module_name = self._feature_import_warmup_queue.pop(0)
        self.statusBar().showMessage(f"Loading {label}...", 2000)
        if self._feature_import_warmup_status_callback is not None:
            self._feature_import_warmup_status_callback(f"Loading {label}...")

        loaded_module, failed_module = _warm_feature_module(
            label,
            module_name,
            importer=self._feature_import_warmup_importer,
        )
        if loaded_module is not None:
            self._feature_import_warmup_loaded_modules.append(loaded_module)
        if failed_module is not None:
            self._feature_import_warmup_failures.append(failed_module)

        QTimer.singleShot(0, self._preload_next_feature_import)

    def _start_threaded_feature_import_warmup(self):
        """Import without Qt access; Python's per-module import locks also protect tool opens.

        Do not hold an application lock around imports: a GUI import must wait only
        for its module/dependencies, never for the rest of the warm-up queue.
        """
        self._feature_import_warmup_start = perf_counter()
        record_event("feature_warmup_start", module_count=len(FEATURE_IMPORT_WARMUP_MODULES),
                     mode="thread")
        queue = list(self._feature_import_warmup_queue)
        self._feature_import_warmup_queue = []
        importer = self._feature_import_warmup_importer
        done = threading.Event()
        stop = self._feature_import_warmup_stop
        loaded = self._feature_import_warmup_loaded_modules
        failed = self._feature_import_warmup_failures

        def work():
            try:
                # Must precede feature imports, including transitive pyplot imports.
                from metroliza.charts.matplotlib_runtime import configure_headless_matplotlib

                configure_headless_matplotlib()
                for label, module_name in queue:
                    if stop.is_set():
                        break
                    loaded_module, failed_module = _warm_feature_module(label, module_name, importer=importer)
                    if loaded_module is not None:
                        loaded.append(loaded_module)
                    if failed_module is not None:
                        failed.append(failed_module)
            except Exception as exc:
                failed.append({"module": "<warmup>", "error_type": type(exc).__name__, "message": str(exc)})
            finally:
                done.set()

        self._feature_import_warmup_done = done
        self._feature_import_warmup_thread = threading.Thread(
            target=work, name="metroliza-feature-warmup", daemon=False,
        )
        self._feature_import_warmup_thread.start()
        self._feature_import_warmup_timer.start()

    def _poll_feature_import_warmup(self):
        if self._feature_import_warmup_done.is_set():
            self._feature_import_warmup_timer.stop()
            self._finish_feature_import_warmup()

    def _stop_feature_import_warmup(self):
        """Cancel pending imports and wait at most 250 ms for the current import.

        Python cannot interrupt a running import safely. A timed-out import is
        reported and retains normal non-daemon interpreter shutdown semantics.
        """
        self._feature_import_warmup_closed = True
        self._feature_import_warmup_stop.set()
        self._feature_import_warmup_timer.stop()
        thread = self._feature_import_warmup_thread
        if thread is not None:
            thread.join(timeout=FEATURE_WARMUP_JOIN_TIMEOUT_S)
            record_event("feature_warmup_join", timeout_s=FEATURE_WARMUP_JOIN_TIMEOUT_S,
                         finished=not thread.is_alive())
            self._feature_import_warmup_thread = None

    def _finish_feature_import_warmup(self):
        if self._feature_import_warmup_completed or self._feature_import_warmup_closed:
            return
        loaded_modules = list(self._feature_import_warmup_loaded_modules)
        failed_modules = list(self._feature_import_warmup_failures)
        warmup_start = self._feature_import_warmup_start or perf_counter()
        record_event(
            "feature_warmup_done",
            loaded_count=len(loaded_modules),
            failed_count=len(failed_modules),
            elapsed_ms=round((perf_counter() - warmup_start) * 1000, 3),
        )
        self._feature_import_warmup_completed = True
        self._feature_import_warmup_scheduled = False
        self._feature_import_warmup_failures = list(failed_modules)
        self._feature_import_warmup_queue = []
        on_finished = self._feature_import_warmup_on_finished
        self._feature_import_warmup_on_finished = None
        self._feature_import_warmup_status_callback = None
        if failed_modules:
            self.statusBar().showMessage(
                "Some tools will finish loading when opened.",
                5000,
            )
            for failure in failed_modules:
                exception = RuntimeError(
                    "Feature import warm-up failed for "
                    f"{failure['module']}: {failure['error_type']}: {failure['message']}"
                )
                CustomLogger(exception, reraise=False)
            if on_finished is not None:
                on_finished()
            return

        if loaded_modules:
            self.statusBar().showMessage("Tools ready", 2000)
        if on_finished is not None:
            on_finished()

    def decode_icon(self, encoded_icon_payload):
        """Decode the base64 encoded icon and return a QIcon object."""
        icon_decoded = base64.b64decode(encoded_icon_payload)
        byte_array = QByteArray(icon_decoded)
        pixmap = QPixmap()
        pixmap.loadFromData(byte_array)
        icon = QIcon(pixmap)
        return icon

    def setup_button_tooltips(self):
        """Set up the tooltips for the buttons."""
        self.parse_button.setToolTip("Open Reports and focus the next available report action.")
        self.modifydb_button.setToolTip("Clean stored references, sample numbers, headers, and record values.")
        self.export_button.setToolTip("Filter, group, and export database measurements to an Excel workbook.")
        self.map_characteristics_button.setToolTip("Map different report names to one common characteristic name.")
        self.cancel_metadata_enrichment_button.setToolTip("Request metadata enrichment cancellation after the current report")

    def setup_menu_actions(self):
        """Set up the menu actions for the main window."""
        self.file_menu = self.menuBar().addMenu("&File")
        self.open_database_action = self.file_menu.addAction("Open database…", self._choose_database)
        self.file_menu.addAction("Back up Reports database…", self._launch_database_backup)
        self.file_menu.addAction("Restore database copy…", self._launch_database_restore)
        self.choose_report_folder_action = self.file_menu.addAction("Choose report folder…", self._choose_report_folder)
        self.save_workspace_action = self.file_menu.addAction("Save workspace…", self._save_workspace_file)
        self.workspace_context.workspace_dirty_changed.connect(
            lambda dirty: self.save_workspace_action.setText("Save workspace… *" if dirty else "Save workspace…")
        )
        self.open_workspace_action = self.file_menu.addAction("Open workspace…", self._open_workspace_file)
        self.file_menu.addAction("Analysis history…", self._open_analysis_history)
        self.verify_bundle_action = self.file_menu.addAction(self.tr("Verify results bundle…"), self._verify_bundle)
        self.record_analysis_history_action = self.file_menu.addAction(self.tr("Record analysis history"))
        self.record_analysis_history_action.setCheckable(True)
        self.record_analysis_history_action.triggered.connect(self._set_history_recording)
        self.file_menu.aboutToShow.connect(self._refresh_history_recording_action)
        self._refresh_history_recording_action()
        self.recent_workspace_menu = self.file_menu.addMenu("Recent workspaces")
        self.recent_database_menu = self.file_menu.addMenu("Recent databases")
        self.recent_folder_menu = self.file_menu.addMenu("Recent report folders")
        self.clear_recent_action = self.file_menu.addAction("Clear recent lists", self._clear_recent_locations)
        self.file_menu.addSeparator()
        self.file_menu.addAction("Exit", self.close)
        self._refresh_recent_menus()
        self.about_button = QAction("About", self)
        self.about_button.triggered.connect(self.open_about_window)
        self.release_notes_action = QAction("Release notes", self)
        self.release_notes_action.triggered.connect(self.open_release_notes_dialog)
        self.csv_summary_action = QAction("CSV Summary...", self)
        self.csv_summary_action.setToolTip("Analyze CSV or Excel data with dashboards and workbook output.")
        self.csv_summary_action.triggered.connect(lambda: self._activate_workspace("csv_summary"))
        self.enrich_metadata_action = QAction("Enrich existing database metadata...", self)
        self.enrich_metadata_action.setToolTip("Run OCR metadata enrichment on reports already saved in the selected database")
        self.enrich_metadata_action.triggered.connect(self.launch_metadata_enrichment)
        self.industrial_data_action = QAction("Industrial Data...", self)
        self.industrial_data_action.setToolTip("Configure, sync, link, and export cached Oznak industrial data")
        self.industrial_data_action.triggered.connect(lambda: self._activate_workspace("industrial_data"))
        self.realtime_monitoring_action = QAction("Realtime Monitor...", self)
        self.realtime_monitoring_action.setToolTip(
            "Configure and run realtime polling for industrial source databases."
        )
        self.realtime_monitoring_action.triggered.connect(lambda: self._activate_workspace("realtime_monitor"))
        self.parser_profiles_action = QAction("Parser Profiles...", self)
        self.parser_profiles_action.setToolTip("Manage installed profiles or add a new format: Prepare → Check / Validate → Install / Enable.")
        self.parser_profiles_action.triggered.connect(lambda: self._activate_workspace("parser_profiles"))
        for action, module in (
            (self.csv_summary_action, "CSV Summary"), (self.industrial_data_action, "Industrial Data"),
            (self.realtime_monitoring_action, "Realtime Monitor"), (self.parser_profiles_action, "Parser Profiles"),
        ):
            action.setIconText(module)
            action.setStatusTip(f"Open or resume {module}")
            action.setToolTip(f"{module} — {action.toolTip()}")
        self.tools_menu = self.menuBar().addMenu("&Tools")
        self.tools_menu.setToolTipsVisible(True)
        self.tools_menu.setToolTip("Open work modules and database maintenance utilities.")
        self.tools_menu.addAction(self.csv_summary_action)
        self.tools_menu.addAction(self.enrich_metadata_action)
        self.tools_menu.addAction(self.industrial_data_action)
        self.tools_menu.addAction(self.realtime_monitoring_action)
        self.tools_menu.addAction(self.parser_profiles_action)
        self.view_menu = self.menuBar().addMenu("&View")
        self.restore_last_page_action = self.view_menu.addAction("Open last workspace on startup")
        self.restore_last_page_action.setCheckable(True)
        self.restore_last_page_action.triggered.connect(
            lambda checked: self.ui_preferences.set("presentation/navigation/restore_last_page", checked)
        )
        self.theme_menu = self.view_menu.addMenu("Theme")
        self.theme_action_group = QActionGroup(self)
        self.theme_action_group.setExclusive(True)
        self.theme_actions = {}
        for mode, label in (
            ("system", "System"),
            ("light", "Light"),
            ("dark", "Dark"),
            ("high_contrast", "System high contrast"),
        ):
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, selected_mode=mode: (
                    self._set_theme_mode(selected_mode) if checked else None
                )
            )
            self.theme_action_group.addAction(action)
            self.theme_menu.addAction(action)
            self.theme_actions[mode] = action
        _, self.help_menu = build_help_menu(
            self,
            [
                ("Main window manual", 'main_window'),
                ("Startup, license, and support", 'help_startup_and_license'),
            ],
            menu_bar=self.menuBar(),
        )
        self.help_menu.setTitle("&Help")
        self.page_help_action = self.help_menu.actions()[0]
        if getattr(sys, "frozen", False):
            from metroliza.ui.offline_manual_dialog import add_offline_manual_action

            add_offline_manual_action(self, self.help_menu)
        if hasattr(self.help_menu, "addSeparator"):
            self.help_menu.addSeparator()
        self.help_menu.addAction(self.release_notes_action)
        self.diagnostic_incidents_action = QAction("Diagnostic incidents…", self)
        self.diagnostic_incidents_action.triggered.connect(self.open_diagnostic_incidents)
        self.help_menu.addAction(self.diagnostic_incidents_action)
        self.report_problem_action = QAction("Report a problem…", self)
        self.report_problem_action.triggered.connect(self.open_safe_bug_report)
        self.help_menu.addAction(self.report_problem_action)
        self.help_menu.aboutToShow.connect(self._refresh_incident_action)
        self._refresh_incident_action()
        self.help_menu.addAction(self.about_button)

    def _setup_shortcuts(self):
        bind_shortcut(self.open_database_action, MAIN_SHORTCUTS["open_database"][0])
        self.command_actions = {}
        self.legacy_command_actions = {}
        for command, sequence in LEGACY_MAIN_SHORTCUTS.items():
            action = QAction(MAIN_SHORTCUTS[command][1], self)
            bind_shortcut(action, sequence)
            action.setAutoRepeat(False)
            action.triggered.connect(lambda: self.command_actions["import_reports"].trigger())
            self.addAction(action)
            self.legacy_command_actions[command] = action
        self.tools_menu.addSeparator()
        for command, callback in (
            ("report_database", self._choose_context_database),
            ("choose_source", self._choose_context_report_source),
            ("cancel_reports", self.home_cancel_report.click),
            ("review_reports", lambda: self._trigger_report_command("scan_button")),
            ("import_reports", lambda: self._trigger_report_command("parse_button")),
            ("export_workbook", lambda: self.launch_export_dialog()),
        ):
            sequence, label = MAIN_SHORTCUTS[command]
            action = self.tools_menu.addAction(label, callback)
            action.setAutoRepeat(False)
            bind_shortcut(action, sequence)
            self.addAction(action)
            self.command_actions[command] = action
        pages = self.view_menu.addMenu("Workspaces")
        self.workspace_actions = {}
        module_actions = {
            "csv_summary": self.csv_summary_action, "industrial_data": self.industrial_data_action,
            "realtime_monitor": self.realtime_monitoring_action, "parser_profiles": self.parser_profiles_action,
        }
        for page_id, sequence in WORKSPACE_SHORTCUTS.items():
            action = module_actions.get(page_id)
            if action is None:
                index = self.navigation_combo.findData(page_id)
                action = pages.addAction(self.navigation_combo.itemText(index).split(" [")[0])
                action.triggered.connect(lambda checked=False, selected=page_id: self._activate_workspace(selected))
            else:
                pages.addAction(action)
            bind_shortcut(action, sequence)
            self.addAction(action)
            self.workspace_actions[page_id] = action
        for button, letter in ((self.home_review_action, "p"), (self.home_cancel_report, "l"),
                               (self.modifydb_button, "d"), (self.map_characteristics_button, "m"),
                               (self.export_button, "e")):
            set_mnemonic(button, letter)
        shortcut_tooltip(self.export_button, "export_workbook")

    def _trigger_report_command(self, button_name):
        host = self._ensure_reports_workspace()
        button = getattr(host, button_name)
        if button.isEnabled():
            self._show_workspace_page("reports")
            button.click()

    def _sync_shortcuts(self):
        host = self._reports_workspace
        for command, name, letter in (("review_reports", "scan_button", "r"),
                                      ("import_reports", "parse_button", "i")):
            enabled = bool(self.directory and self.db_file) if command == "review_reports" else False
            reason = "Select a source and database, then review reports."
            if host is not None:
                button = getattr(host, name)
                enabled = button.isEnabled()
                reason = availability_reason(button) or reason
                set_mnemonic(button, letter)
                shortcut_tooltip(button, command)

            set_available(self.command_actions[command], enabled, reason)
        if host is not None:
            shortcut_tooltip(host.directory_button, "choose_source")
            shortcut_tooltip(host.database_button, "report_database")
        set_available(
            self.command_actions["export_workbook"], self.export_button.isEnabled(),
            "Select a database and wait for Reports to finish.",
        )
        set_available(
            self.legacy_command_actions["import_reports"], self.command_actions["import_reports"].isEnabled(),
            "Review reports and check at least one ready report.",
        )
        busy = host is not None and not host.can_change_workspace()
        in_reports = self.navigation_combo.currentData() == "reports"
        database_enabled = host.database_button.isEnabled() if in_reports and host is not None else (
            bool(self.directory) if in_reports else not busy
        )
        set_available(
            self.command_actions["report_database"], database_enabled,
            "Select a report source and wait for Reports to finish.",
        )
        self.command_actions["report_database"].setText(
            "Select or create Reports database…" if in_reports else "Open database…"
        )
        set_available(
            self.command_actions["choose_source"], host.directory_button.isEnabled() if host is not None else True,
            "Wait for the active Reports operation to finish.",
        )
        set_available(
            self.command_actions["cancel_reports"], busy,
            "There is no active report operation to cancel.",
        )

    def _launch_home_next_action(self):
        reports = self._reports_workspace
        busy = reports is not None and not reports.can_change_workspace()
        if self._export_ready and not busy:
            self.launch_export_dialog()
        elif not self.directory and not busy:
            self._choose_home_report_source()
        else:
            self.launch_parsing_dialog()

    def _choose_context_report_source(self):
        if self.navigation_combo.currentData() == "home":
            self._choose_home_report_source()
        else:
            self._trigger_report_command("directory_button")

    def _choose_home_report_source(self, *, archive=False):
        from metroliza.ui.workflow_accessibility import restore_focus

        if not self._report_context_change_allowed():
            return
        invoker = self.focusWidget()
        if archive:
            from metroliza.ui.parsing_dialog import choose_report_archive

            source = choose_report_archive(self)
        else:
            source = QFileDialog.getExistingDirectory(self, "Choose report folder")
        restore_focus(invoker)
        if source and self.set_directory(source):
            self.launch_parsing_dialog()

    def _choose_context_database(self):
        if self.navigation_combo.currentData() == "reports":
            self._trigger_report_command("database_button")
        else:
            self._choose_database()

    def _choose_database(self):
        from metroliza.shared.sqlite_paths import SQLITE_FILE_FILTER
        from metroliza.ui.workflow_accessibility import restore_focus

        if self._report_context_change_allowed():
            invoker = self.focusWidget()
            filename, _ = QFileDialog.getOpenFileName(self, "Open database", "", SQLITE_FILE_FILTER)
            restore_focus(invoker)
            if filename:
                self._open_recent_location("databases", filename)

    def _launch_database_backup(self):
        if not self.db_file:
            self.statusBar().showMessage("Open a Reports database before creating a backup.", 5000)
            return
        self._open_database_copy_dialog("backup_database", create_backup=True)

    def _launch_database_restore(self):
        self._open_database_copy_dialog("restore_database")

    def _open_database_copy_dialog(self, window_id, *, create_backup=False):
        from metroliza.ui.database_restore_dialog import DatabaseRestoreDialog

        def create_dialog(snapshot):
            dialog = DatabaseRestoreDialog(
                self, snapshot.database_file, create_backup=create_backup,
                source_binding=self._database_source_binding(snapshot.database_file) if create_backup else None,
            )
            dialog.copy_failed_on_close.connect(lambda: self._show_database_copy_failure(window_id))
            return dialog

        self._open_coordinated_window(
            window_id, create_dialog,
            context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
            context_policy=WindowContextPolicy.CLOSE,
        )

    def _show_database_copy_failure(self, window_id):
        self._on_coordinated_close_deferral_cancelled(window_id)
        self.workspace_notice_label.setText(
            "The database copy failed. Open the backup or restore dialog to try again."
        )
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()

    def _choose_report_folder(self):
        if self._report_context_change_allowed():
            folder = QFileDialog.getExistingDirectory(self, "Choose report folder")
            if folder:
                self._open_recent_location("folders", folder)

    def _workspace_files(self):
        if getattr(self, "_workspace_file_commands", None) is None:
            from metroliza.ui.workspace_files import WorkspaceFiles

            self._workspace_file_commands = WorkspaceFiles(self)
        return self._workspace_file_commands

    def _save_workspace_file(self):
        self._workspace_files().save()

    def _open_workspace_file(self):
        self._workspace_files().open()

    def get_report_grouping_draft(self, database):
        if database and database == self.db_file and self._database_source_is_current(database):
            return self.report_grouping_draft
        return None

    def keep_report_grouping_draft(self, database, preset):
        if database and database == self.db_file and self._database_source_is_current(database):
            self.report_grouping_draft = preset

    def restore_workspace_locations(self, database, source, page, *, report_grouping_draft=None,
                                    verified_workspace_source=None):
        if self.navigation_combo.findData(page) < 0:
            QMessageBox.warning(self, "Open workspace", "The workspace refers to an unknown page.")
            return False
        if not self._report_context_change_allowed():
            return False
        if (verified_workspace_source is None and report_grouping_draft is not None
                and database == self.db_file and not self._database_source_is_current(database)):
            return False
        export = self.export_dialog
        current_export = export is not None and getattr(export, "db_file", None) == database
        restore_draft = getattr(export, "restore_report_grouping_draft", None) if current_export else None
        if restore_draft is not None and (
            report_grouping_draft is not None or self.report_grouping_draft is not None
            or getattr(export, "_grouping_rule_source", None) is not None
        ) and export.has_open_scope_editors():
            QMessageBox.warning(self, "Open workspace", "Close the Report Filters or Grouping editor and open the workspace again.")
            return False
        accepted = self._restore_workspace_inputs(database, source, verified_workspace_source)
        if accepted:
            self.report_grouping_draft = report_grouping_draft
            if restore_draft is not None:
                restore_draft(report_grouping_draft)
            self._show_workspace_page(page)
        return accepted

    def _restore_workspace_inputs(self, database, source, verified):
        if verified is not None:
            try:
                verified.require(database)
            except (DatabaseSourceChanged, ValueError, OSError) as exc:
                QMessageBox.warning(self, "Open workspace", str(exc))
                return False
            if self._database_source_binding(database) != verified.file_binding:
                return self.set_db_file(database, workspace_source=source, _verified_workspace_binding=verified.file_binding)
        if database != self.db_file:
            return self.set_db_file(database, workspace_source=source)
        return self.set_directory(source)

    def _open_analysis_history(self):
        from metroliza.ui.analysis_history_dialog import AnalysisHistoryDialog

        dialog = self._open_coordinated_window(
            "analysis_history", lambda _snapshot: AnalysisHistoryDialog(self), context_fields=frozenset(),
        )
        dialog.reload()

    def _verify_bundle(self):
        if not self.verify_bundle_action.isEnabled():
            return
        window_id = "results_bundle_verification"
        if self.window_coordinator.get(window_id) is not None:
            self.window_coordinator.open_modeless(window_id)
            return

        set_available(self.verify_bundle_action, False, "Wait for the current bundle verification to finish.")
        path, _ = QFileDialog.getOpenFileName(
            self, self.tr("Verify results bundle"), "", self.tr("ZIP archives (*.zip)"),
        )
        if not path:
            set_available(self.verify_bundle_action, True)
            return

        from metroliza.ui.bundle_verification_dialog import BundleVerificationDialog

        dialog = self._open_coordinated_window(
            window_id, lambda _snapshot: BundleVerificationDialog(self), context_fields=frozenset(),
        )
        dialog.verify(path, self, MainWindow._bundle_verification_finished)

    def _bundle_verification_finished(self, task):
        from metroliza.ui.detached_threads import run_when_finished

        set_available(self.verify_bundle_action, True)
        run_when_finished((task,), task.deleteLater)

    def _record_analysis(self, receipt):
        from metroliza.app.analysis_history import prepare_analysis_record
        from metroliza.ui.local_file_task import LocalFileTask

        sender = self.sender()
        if sender is not None:
            sender.last_analysis_source = receipt.get("source")
        try:
            pending = prepare_analysis_record(receipt)
            if pending is None:
                return
            if pending.output_bytes <= 1024**2:
                pending.save()
                return
            task = LocalFileTask(pending.save)
            task.failed.connect(self._history_record_failed)
            task.succeeded.connect(self._history_record_saved)
            task.start_owned(self, MainWindow._history_record_finished)
        except (OSError, ValueError, TypeError) as exc:
            self._history_record_failed(str(exc))

    def _history_record_failed(self, error):
        self.statusBar().showMessage(f"Result saved. Could not add it to analysis history: {error}", 8000)

    def _history_record_saved(self, _entry):
        history = self.window_coordinator.get("analysis_history")
        if history is not None and history.runs.count() == 0:
            history.reload()

    def _history_record_finished(self, task):
        from metroliza.ui.detached_threads import run_when_finished

        run_when_finished((task,), task.deleteLater)

    def _refresh_history_recording_action(self):
        enabled = history_recording_enabled()
        self.record_analysis_history_action.setChecked(enabled is True)
        self.record_analysis_history_action.setStatusTip(
            self.tr("New entries are paused because the history setting could not be read.")
            if enabled is None else self.tr("Choose whether to record new entries. Saved history stays available.")
        )

    def _set_history_recording(self, enabled):
        try:
            set_history_recording_enabled(enabled)
        except OSError:
            self._refresh_history_recording_action()
            QMessageBox.warning(
                self, self.tr("Analysis history"), self.tr("Could not save the analysis history setting."),
            )

    def _connect_analysis_history(self, dialog):
        completed = getattr(dialog, "analysis_completed", None)
        if completed is not None:
            completed.connect(self._record_analysis)

    def _after_database_edit(self, database):
        dialog = self.export_dialog
        previous_source = getattr(dialog, "last_analysis_source", None)
        if previous_source and Path(previous_source).resolve() == Path(database).resolve():
            dialog.last_result_row.mark_source_changed()
        history = self.window_coordinator.get("analysis_history")
        if history is not None:
            history.refresh_database_source(database)
        self.statusBar().showMessage("Database updated. Run analyses using this database again to refresh their results.", 8000)

    def _open_recent_location(self, kind, path):
        if not self._report_context_change_allowed():
            return
        exists = path_is_dir(path) if kind == "folders" else path_is_file(path)
        if not exists:
            self.recent_locations.remove(kind, path)
            self._refresh_recent_menus()
            QMessageBox.warning(self, "Location unavailable", "This location no longer exists. "
                                "Use File → Open workspace…, Open database… or Choose report folder… "
                                "to select its new location.")
            return
        if kind == "workspaces":
            self._workspace_files().open(path)
            return
        (self.set_db_file if kind == "databases" else self.set_directory)(path)

    def _clear_recent_locations(self):
        self.recent_locations.clear()
        self._refresh_recent_menus()

    def _refresh_recent_menus(self):
        for kind, menu in (("databases", self.recent_database_menu), ("folders", self.recent_folder_menu),
                           ("workspaces", self.recent_workspace_menu)):
            menu.clear()
            paths = self.recent_locations.paths(kind)
            set_available(menu, bool(paths), "Open a location to add it to this list.")
            menu.setToolTipsVisible(True)
            for path in paths:
                action = menu.addAction(Path(path).name.replace("&", "&&") or path)
                action.setToolTip(path)
                action.setStatusTip(path)
                action.triggered.connect(lambda checked=False, k=kind, p=path: self._open_recent_location(k, p))

    def _inspect_database(self, db_file):
        """Validate existing SQLite without creating it; only real rows imply readiness."""
        if not db_file or not path_is_file(db_file):
            return False
        from metroliza.reports.report_schema import (
            ReportUpgradeAsCopyRequired,
            UnsupportedReportSchema,
            check_report_schema_version,
        )

        try:
            # Keep the user's mapped drive path rather than resolving it to a UNC alias.
            with sqlite_readonly_connection_scope(str(db_file), resolve_path=False, timeout_s=0.1) as db:
                check_report_schema_version(db, opening=True)
                for table, query in (("parsed_reports", "SELECT 1 FROM parsed_reports LIMIT 1"),
                                     ("reports", "SELECT 1 FROM REPORTS LIMIT 1")):
                    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND lower(name)=? LIMIT 1",
                                        (table,)).fetchone()
                    if exists is not None and db.execute(query).fetchone() is not None:
                        return True
                return False
        except (ReportUpgradeAsCopyRequired, UnsupportedReportSchema) as error:
            QMessageBox.warning(self, "Cannot open database", f"{error} The current database was kept.")
            return None
        except sqlite3.OperationalError:
            QMessageBox.warning(
                self, "Cannot open database",
                "Metroliza could not read the selected database. Try again when it is available. "
                "The current database was kept.",
            )
            return None
        except (sqlite3.DatabaseError, OSError, ValueError):
            QMessageBox.warning(self, "Cannot open database", "Select a readable SQLite database. The current database was kept.")
            return None

    def _refresh_incident_action(self):
        available = importlib.util.find_spec("metroliza.ui.incident_dialog") is not None
        set_available(
            self.diagnostic_incidents_action, available,
            "Diagnostic incidents are unavailable in this build.",
        )
        explanation = (
            "Inspect and export selected local diagnostic incidents."
            if available else "Diagnostic incidents are unavailable in this build."
        )
        self.diagnostic_incidents_action.setToolTip(explanation)
        self.diagnostic_incidents_action.setStatusTip(explanation)

    def open_diagnostic_incidents(self):
        """Use the normal lazy viewer entry; report absent and broken features separately."""
        try:
            module = importlib.import_module("metroliza.ui.incident_dialog")
        except ModuleNotFoundError as exc:
            if exc.name == "metroliza.ui.incident_dialog":
                set_available(
                    self.diagnostic_incidents_action, False,
                    "Diagnostic incidents are unavailable in this build.",
                )
                message = "Diagnostic incidents are unavailable in this build."
            else:
                message = "Diagnostic incidents could not load because an installed dependency is unavailable."
            QMessageBox.warning(self, "Diagnostic incidents", message)
            return False
        except Exception:
            QMessageBox.warning(self, "Diagnostic incidents", "The installed diagnostic feature could not be loaded.")
            return False
        try:
            module.open_incident_viewer(self)
        except Exception:
            QMessageBox.warning(self, "Diagnostic incidents", "The diagnostic viewer could not be opened.")
            return False
        return True

    def open_safe_bug_report(self):
        """Open the fixed-schema local report flow without collecting free text."""
        try:
            module = importlib.import_module("metroliza.ui.safe_bugreport_dialog")
            module.open_safe_bug_report_dialog(self)
        except Exception:
            QMessageBox.warning(
                self,
                "Report a problem",
                "The local safe report could not be opened.",
            )

    def start_local_bugreport_history(self):
        """Initialize bounded history without delaying the initial window paint."""
        try:
            module = importlib.import_module("metroliza.ui.safe_bugreport_dialog")
            app = QApplication.instance()
            if app is not None:
                module.start_local_bugreport_history(self, app)
        except Exception:
            pass

    def setup_buttons_layout(self):
        """Compose primary workspaces around one persistent report owner."""
        self.layout.addWidget(self.workspace_notice_label)
        self.navigation_combo = WorkspaceNavigationCombo()
        self.navigation_combo.setAccessibleName("Metroliza workspace navigation")
        # Share the compact navigation row so a database switch leaves room
        # for the planner's details or outcome. Longer notices can still wrap.
        navigation_row = QHBoxLayout()
        navigation_row.addWidget(self.navigation_combo)
        navigation_row.addWidget(self.database_change_label, 1)
        self.layout.addLayout(navigation_row)
        shell_row = QHBoxLayout()
        shell_row.setContentsMargins(0, 0, 0, 0)
        shell_row.setSpacing(8)
        self.navigation_list = QListWidget()
        self.navigation_list.setObjectName("workspaceNavigation")
        self.navigation_list.setFixedWidth(168)
        self.workspace_stack = QStackedWidget()
        self.workspace_stack.setObjectName("workspacePages")
        # A hidden page's size hint must not force the current page wider/taller.
        self.workspace_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        shell_row.addWidget(self.navigation_list)
        shell_row.addWidget(self.workspace_stack, 1)
        self.layout.addLayout(shell_row, 1)

        self.home_page = QScrollArea()
        self.home_page.setAccessibleName("Home actions and report sources")
        self.home_page.setWidgetResizable(True)
        self.home_page.setFrameShape(QScrollArea.Shape.NoFrame)
        home_content = QWidget()
        self.home_page.setWidget(home_content)
        home_layout = QVBoxLayout(home_content)
        home_layout.setContentsMargins(4, 4, 4, 4)
        home_layout.setSpacing(8)
        from metroliza.ui.recipe_workspace import RecipeHome
        self.recipe_home = RecipeHome(self)
        self.recipe_home.launch_requested.connect(self._launch_recipe)
        home_layout.addWidget(self.recipe_home)
        for widget in (
            section_label("Home"), self.context_label, self.source_status_label,
            self.source_path_field, self.database_status_label, self.database_path_field, self.workflow_hint_label,
            self.workflow_next_step_label, self.home_report_progress,
            self.home_report_result, self.home_next_action, self.home_archive_action,
            self.home_review_action, self.home_cancel_report,
        ):
            home_layout.addWidget(widget)
        module_grid = QGridLayout()
        for index, (page_id, title) in enumerate((
            ("reports", "Reports"), ("csv_summary", "CSV Summary"),
            ("industrial_data", "Industrial Data"), ("realtime_monitor", "Realtime Monitor"),
            ("parser_profiles", "Parser Profiles"), ("tools", "Tools"),
        )):
            button = QPushButton()
            button.clicked.connect(lambda checked=False, selected=page_id: self._activate_workspace(selected))
            self._module_launch_buttons.setdefault(page_id, []).append((button, title))
            if page_id in ("industrial_data", "realtime_monitor"):
                self._database_workflow_buttons.append(button)
            module_grid.addWidget(button, index // 2, index % 2)
        home_layout.addWidget(secondary_label("Open database [Ctrl+D] · Reports source [Ctrl+Shift+D]"))
        home_layout.addLayout(module_grid)
        home_layout.addStretch(1)
        self._add_workspace_page("Home", self.home_page)

        from metroliza.ui.workflow_accessibility import WorkflowBody, scrollable_body

        reports_content = WorkflowBody()
        self.reports_page = scrollable_body(reports_content, "Report review and export")
        reports_layout = QVBoxLayout(reports_content)
        self._reports_layout = reports_layout
        reports_layout.setContentsMargins(0, 0, 0, 0)
        reports_layout.setSpacing(2)
        downstream_row = QHBoxLayout()
        downstream_row.setSpacing(4)
        for button in (self.modifydb_button, self.map_characteristics_button,
                       self.export_import_batch_button, self.export_button):
            downstream_row.addWidget(button)
        self.export_shortcut_hint = secondary_label("Ctrl+E")
        downstream_row.addWidget(self.export_shortcut_hint)
        reports_layout.addLayout(downstream_row)
        self._add_workspace_page("Reports", self.reports_page)
        for title, description, action, callback in (
            ("CSV Summary", "Analyze CSV or Excel data and prepare dashboards or workbooks.",
             "Open CSV Summary", self.launch_csv_summary_dialog),
            ("Industrial Data", "Configure read-only sources and work with their bounded local cache.",
             "Open Industrial Data", self.launch_industrial_data_dialog),
            ("Realtime Monitor", "Monitor reviewed source configurations and inspect source lag and events.",
             "Open Realtime Monitor", self.launch_realtime_industrial_monitoring_dialog),
            ("Parser Profiles", "Manage installed profiles or add a new format: Prepare → Check / Validate → Install / Enable.",
             "Open Parser Profiles", self.launch_parser_plugin_wizard),
            ("Tools", "Maintenance utilities for the current database. Domain shortcuts in the Tools menu open their named windows.",
             "Enrich existing database metadata", self.launch_metadata_enrichment),
        ):
            self._add_workspace_page(title, self._build_workspace_landing_page(
                title, description, ((action, callback),),
            ))
        self.recipe_page = QWidget()
        self.recipe_page.setLayout(QVBoxLayout())
        self._add_workspace_page("Receptury", self.recipe_page)
        self.navigation_list.installEventFilter(self)
        self.navigation_list.viewport().installEventFilter(self)
        self.navigation_list.itemClicked.connect(
            lambda item: self._activate_workspace(item.data(Qt.ItemDataRole.UserRole))
        )
        self.navigation_list.currentRowChanged.connect(self._on_navigation_changed)
        self.navigation_combo.currentIndexChanged.connect(self.navigation_list.setCurrentRow)
        self.navigation_combo.confirmed.connect(
            lambda index: self._activate_workspace(self.navigation_combo.itemData(index))
        )
        self.navigation_list.setCurrentRow(0)
        self.navigation_list.currentRowChanged.connect(self._persist_navigation_index)

        task_row = QHBoxLayout()
        task_row.setSpacing(4)
        task_row.addWidget(self.metadata_enrichment_status_label, 1)
        task_row.addWidget(self.metadata_enrichment_progress_bar)
        task_row.addWidget(self.cancel_metadata_enrichment_button)
        self.layout.addLayout(task_row)
        self.home_next_action.clicked.connect(self._launch_home_next_action)
        self.home_archive_action.clicked.connect(lambda: self._choose_home_report_source(archive=True))
        self.home_review_action.clicked.connect(self.launch_parsing_dialog)
        self.home_cancel_report.clicked.connect(self._cancel_report_operation)
        self.modifydb_button.clicked.connect(self.launch_modifydb_dialog)
        self.export_button.clicked.connect(self._launch_reports_export)
        self.export_import_batch_button.clicked.connect(self._launch_last_import_export)
        self.map_characteristics_button.clicked.connect(self.launch_characteristic_mapping_dialog)
        self.cancel_metadata_enrichment_button.clicked.connect(self.stop_metadata_enrichment)
        self.metadata_enrichment_status_label.hide()
        self.metadata_enrichment_progress_bar.hide()
        self.cancel_metadata_enrichment_button.hide()
        configure_accessibility(self.export_button, name="Export Workbook")
        configure_accessibility(self.modifydb_button, name="Modify Database")
        configure_accessibility(self.map_characteristics_button, name="Match Characteristic Names")
        configure_accessibility(self.workflow_next_step_label, name="Recommended next workflow step")
        configure_accessibility(self.cancel_metadata_enrichment_button, name="Cancel metadata enrichment")
        configure_accessibility(self.navigation_list, name="Metroliza workspace navigation",
                                description="Choose a workflow without closing other work.")
        self._sync_module_launchers()
        self._update_navigation_layout()

    def _ensure_recipe_workspace(self):
        workspace = getattr(self, "recipe_workspace", None)
        if workspace is None:
            from metroliza.ui.recipe_workspace import RecipeWorkspace
            workspace = RecipeWorkspace(self)
            self._connect_analysis_history(workspace)
            self.recipe_workspace = workspace
            self.recipe_page.layout().addWidget(workspace)
        return workspace

    def _launch_recipe(self, identity=""):
        self._show_workspace_page("receptury")
        self._ensure_recipe_workspace().launch(identity)

    def _add_workspace_page(self, label: str, page: QWidget) -> None:
        page_id = label.lower().replace(" ", "_")
        sequence = WORKSPACE_SHORTCUTS.get(page_id, "")
        item = QListWidgetItem(f"{label}  [{sequence}]" if sequence else label)
        item.setData(Qt.ItemDataRole.UserRole, page_id)
        self.navigation_list.addItem(item)
        self.navigation_combo.addItem(f"{label} [{sequence}]" if sequence else label, page_id)
        self.workspace_stack.addWidget(page)

    def _show_workspace_page(self, page_id):
        index = self.navigation_combo.findData(page_id)
        if index >= 0:
            self.navigation_list.setCurrentRow(index)

    def _activate_workspace(self, page_id):
        """One activation path for menu, keyboard, navigation and launcher."""
        self._show_workspace_page(page_id)
        if page_id == "reports":
            return self.launch_parsing_dialog()
        callback = {
            "csv_summary": self.launch_csv_summary_dialog,
            "industrial_data": self.launch_industrial_data_dialog,
            "realtime_monitor": self.launch_realtime_industrial_monitoring_dialog,
            "parser_profiles": self.launch_parser_plugin_wizard,
        }.get(page_id)
        return callback() if callback else None

    def _on_navigation_changed(self, index):
        page_id = self.navigation_combo.itemData(index)
        if page_id == "receptury":
            self._ensure_recipe_workspace()

        if page_id in WORKSPACE_MANUALS:
            self.page_help_action.setData(WORKSPACE_MANUALS[page_id])
            title = self.navigation_combo.itemText(index).partition(" [")[0]
            self.page_help_action.setText("Main window manual" if page_id == "home" else f"{title} manual")
        activities = {
            "reports": BugReportAction.WORKSPACE_REPORTS_OPENED,
            "database": BugReportAction.WORKSPACE_DATABASE_OPENED,
            "characteristic_mapping": BugReportAction.WORKSPACE_CHARACTERISTIC_MAPPING_OPENED,
            "metadata_enrichment": BugReportAction.WORKSPACE_METADATA_ENRICHMENT_OPENED,
            "export": BugReportAction.WORKSPACE_EXPORT_OPENED,
            "csv_summary": BugReportAction.WORKSPACE_CSV_OPENED,
            "industrial_data": BugReportAction.WORKSPACE_INDUSTRIAL_OPENED,
            "realtime_monitor": BugReportAction.WORKSPACE_REALTIME_OPENED,
            "parser_profiles": BugReportAction.WORKSPACE_PARSER_PROFILES_OPENED,
        }
        activity = activities.get(page_id) if type(page_id) is str else None
        if activity is not None:
            _bugreport_recorder.record(activity)
        if self._reports_first_paint and self.navigation_combo.itemData(index) == "reports":
            self._ensure_reports_workspace()
        self.workspace_stack.setCurrentIndex(index)
        self.navigation_combo.blockSignals(True)
        self.navigation_combo.setCurrentIndex(index)
        self.navigation_combo.blockSignals(False)
        if hasattr(self, "command_actions"):
            self._sync_shortcuts()

    def eventFilter(self, watched, event):
        navigation = getattr(self, "navigation_list", None)
        if navigation is not None and watched is navigation.viewport():
            if event.type() == QEvent.Type.MouseButtonPress:
                self._skip_navigation_release = False
            if event.type() == QEvent.Type.MouseButtonDblClick:
                self._skip_navigation_release = True
                return True
            if event.type() == QEvent.Type.MouseButtonRelease and self._skip_navigation_release:
                self._skip_navigation_release = False
                return True
        if (watched is navigation
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)):
            self._activate_workspace(self.navigation_combo.currentData())
            return True
        return super().eventFilter(watched, event)

    def _update_navigation_layout(self):
        compact = self.width() < 1000
        self.navigation_list.setVisible(not compact)
        self.navigation_combo.setVisible(compact)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "navigation_list"):
            self._update_navigation_layout()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._reports_first_paint:
            self._reports_first_paint = True
            if self.navigation_combo.currentData() == "reports":
                QTimer.singleShot(0, self._ensure_reports_workspace)

    @property
    def reports_workspace(self):
        return self._ensure_reports_workspace()

    def _ensure_reports_workspace(self):
        """Create the sole owner on entry, preserving startup's first-paint boundary."""
        if self._reports_workspace is None:
            from metroliza.ui.parsing_dialog import ReportsWorkspace
            from metroliza.ui.report_planner import PLANNER_ACTION_STYLE

            host = ReportsWorkspace(self.reports_page)
            host.operation_start_allowed = self._report_start_allowed
            host.database_source_binding = self._database_source_binding
            self._reports_workspace = host
            self.parsing_dialog = host
            host.source_change_requested.connect(self.set_directory)
            host.database_change_requested.connect(self.set_db_file)
            host.metadata_enrichment_requested.connect(self.start_metadata_enrichment_from_parsing)
            host.state_changed.connect(self._sync_workflow_next_step)
            host.import_destination_created.connect(self._on_report_import_destination_created)
            host.import_batch_finished.connect(self._on_report_import_batch_finished)
            host.shutdown_ready.connect(self._on_reports_shutdown_ready)
            self._reports_layout.insertWidget(0, host, 1)
            host.layout.addWidget(secondary_label("Review [Ctrl+R] · Import [Ctrl+S]"), 5, 0, 1, 2)
            for button in (self.modifydb_button, self.map_characteristics_button,
                           self.export_import_batch_button, self.export_button):
                button.setStyleSheet(PLANNER_ACTION_STYLE)
            host.apply_workspace_snapshot(self.workspace_context.snapshot)
            self._sync_workflow_next_step()
            self._compose_reports_tab_order(host)
        return self._reports_workspace

    def _compose_reports_tab_order(self, host):
        """Rebind the final shell chain after lazy insertion of the Reports owner."""
        planner = host.report_planner
        order = (
            self.navigation_list, self.navigation_combo,
            host.directory_text_label, host.directory_button, host.archive_button,
            host.database_text_label, host.database_button, host.metadata_mode_combo,
            host.scan_button, planner.search, planner.status_filter, planner.parser_filter,
            planner.attention_filter, planner.select_ready, planner.clear, planner.table,
            planner.details_button, planner.details, planner.ocr_button, planner.metadata_button,
            host.parse_button, planner.outcome_button, planner.outcome,
            self.modifydb_button, self.map_characteristics_button, self.export_import_batch_button, self.export_button,
        )
        for first, second in zip(order, order[1:]):
            self.setTabOrder(first, second)

    def _cancel_report_operation(self):
        if self._reports_workspace is not None:
            self._reports_workspace._request_active_worker_cancellation()

    def _build_workspace_landing_page(
        self,
        title: str,
        description: str,
        actions: tuple[tuple[str, Callable[[], None]], ...],
    ) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)
        layout.addWidget(section_label(title))
        description_label = secondary_label(description)
        layout.addWidget(description_label)
        for index, (label, callback) in enumerate(actions):
            button = QPushButton(label)
            page_id = title.lower().replace(" ", "_")
            if title != "Tools":
                self._module_launch_buttons.setdefault(page_id, []).append((button, title))
                def callback(selected=page_id):
                    return self._activate_workspace(selected)
            set_button_role(button, "primary" if index == 0 else "secondary")
            button.clicked.connect(lambda checked=False, activate=callback: activate())
            if title in ("Industrial Data", "Realtime Monitor", "Tools"):
                self._database_workflow_buttons.append(button)
            layout.addWidget(button)
        context = secondary_label("Uses its own window; opening again resumes the current session.")
        context.setTextFormat(Qt.TextFormat.PlainText)
        context.setAccessibleName(f"{title} context")
        self._module_context_labels[page_id] = context
        layout.addWidget(context)
        layout.addStretch(1)
        return page

    def _sync_module_launchers(self):
        for page_id, label in self._module_context_labels.items():
            if page_id == "csv_summary":
                csv = self.window_coordinator.get("csv_summary")
                field = getattr(csv, "input_file_field", None)
                path = field.text() if field is not None else "No CSV/Excel file selected"
                context = csv.source_context() if hasattr(csv, "source_context") else ""
                sheet = " · ".join(context.splitlines()[1:])
                label.setText(f"Source: {path}" + (f" · {sheet}" if sheet else "")
                              + "\nIndependent of the Reports database.")
            elif page_id in ("industrial_data", "realtime_monitor"):
                dialog = self.window_coordinator.get(page_id)
                database = getattr(dialog, "db_file", None) if dialog is not None else self.db_file
                kind = "Cache" if page_id == "industrial_data" else "Database"
                label.setText(f"{kind}: {database or 'not selected; choose in this module'}"
                              + ("\nResume the open window." if dialog is not None else ""))
            elif page_id == "tools":
                label.setText(f"Database: {self.db_file or 'not selected'}")
            label.setAccessibleDescription(label.text())
        for page_id, controls in self._module_launch_buttons.items():
            active = (self._reports_workspace is not None if page_id == "reports"
                      else self.window_coordinator.get(page_id) is not None)
            for button, title in controls:
                caption = f"{'Resume' if active else 'Open'} {title}" if page_id != "tools" else "Database maintenance tools"
                button.setText(caption)
                visible_shortcut(button, WORKSPACE_SHORTCUTS[page_id])

    def _show_database_switch(self, snapshot, dispositions):
        names = {
            "export": "Export", "modify_database": "Modify Database",
            "characteristic_mapping": "Match Characteristic Names", "industrial_data": "Industrial Data",
            "realtime_monitor": "Realtime Monitor", "csv_summary": "CSV Summary",
            "backup_database": "Backup", "restore_database": "Restore",
        }
        parts = [f"{names[key]}: {action}" for key, action in dispositions.items() if key in names]
        label = self.database_change_label
        database = snapshot.database_file
        heading = f"Last switch · Database: {Path(database).name if database else 'none'}"
        reports = self._reports_workspace
        if reports is not None:
            action = "updated" if reports.db_file == database else "previous database"
            parts.insert(0, f"Reports: {action}")
        label.setText("  |  ".join((heading, *parts)))
        label.setToolTip(database or "")
        label.setAccessibleDescription(label.text() + "\n" + (database or ""))
        label.setVisible(bool(parts))
        self._sync_module_launchers()

    def _on_workspace_snapshot_changed(self, current, _previous) -> None:
        self.directory = current.source_directory
        self.db_file = current.database_file
        if current.database_file != _previous.database_file:
            self.report_grouping_draft = None
            self._on_report_import_batch_finished(None)
        if self._reports_workspace is not None:
            self._reports_workspace.apply_workspace_snapshot(current)
        self._sync_context_rows()

    def _restore_ui_preferences(self) -> None:
        theme_mode = self.ui_preferences.get(
            "theme/mode",
            "system",
            expected_type=str,
        )
        if theme_mode not in self.theme_actions:
            theme_mode = "system"
        self._set_theme_mode(theme_mode, persist=False)

        restore_last = self.ui_preferences.get("presentation/navigation/restore_last_page", True, expected_type=bool)
        self.restore_last_page_action.setChecked(restore_last)
        if restore_last:
            page_id = self.ui_preferences.get("presentation/navigation/page", "", expected_type=str)
            if page_id:
                self._show_workspace_page("csv_summary" if page_id == "csv_analytics" else page_id)
            else:
                # Existing six-page integer preferences retain their original meaning.
                navigation_index = self.ui_preferences.get("presentation/navigation/current", 0, expected_type=int)
                if 0 <= navigation_index < 6:
                    self.navigation_list.setCurrentRow(navigation_index)

        geometry = self.ui_preferences.get(
            "windows/main/geometry",
            QByteArray(),
            expected_type=QByteArray,
        )
        if not geometry.isEmpty():
            self.restoreGeometry(geometry)

        if self.ui_preferences.schema_is_newer:
            notice = (
                "Display settings came from a newer version. Started with defaults. "
                "Display choices apply for this session. Open the newer Metroliza version to use your saved settings."
            )
        elif not self.ui_preferences.schema_healthy or self.ui_preferences.corrupt_keys:
            notice = (
                "Some display settings could not be restored. Defaults are active for those settings."
            )
        else:
            return
        self.workspace_notice_label.setText(notice)
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()

    def _set_theme_mode(self, mode: str, *, persist: bool = True) -> None:
        if mode not in self.theme_actions:
            mode = "system"
        apply_metroliza_application_theme(QApplication.instance(), mode=mode)
        self.theme_actions[mode].setChecked(True)
        if persist:
            self.ui_preferences.set("theme/mode", mode)

    def _persist_navigation_index(self, index: int) -> None:
        if index >= 0 and hasattr(self, "ui_preferences") and self.ui_preferences.schema_healthy:
            self.ui_preferences.set("presentation/navigation/current", int(index))
            self.ui_preferences.set("presentation/navigation/page", self.navigation_combo.itemData(index))

    def _sync_context_rows(self):
        source_text = self.directory if self.directory else "not selected"
        database_text = self.db_file if self.db_file else "not selected"
        self.source_status_label.setText(f"Source: {'selected' if self.directory else source_text}")
        self.database_status_label.setText(f"Database: {'selected' if self.db_file else database_text}")
        update_path_field(self.source_path_field, self.directory)
        update_path_field(self.database_path_field, self.db_file)
        set_status_variant(self.source_status_label, "success" if self.directory else "neutral")
        set_status_variant(self.database_status_label, "success" if self.db_file else "neutral")
        self._sync_workflow_next_step()

    def _sync_workflow_next_step(self):
        if not hasattr(self, "workflow_next_step_label"):
            return
        reports = self._reports_workspace
        busy = reports is not None and not reports.can_change_workspace()
        export_active = self._report_export_active()
        set_report_workspace_busy = getattr(self.export_dialog, "set_report_workspace_busy", None)
        if set_report_workspace_busy is not None:
            set_report_workspace_busy(busy)
        if reports is not None:
            reports.set_export_primary(not busy and self._export_ready)
        caption = self._home_next_caption(reports, busy)
        choosing_source = not self.directory and not busy and not self._export_ready
        self._sync_reports_export_actions(busy, export_active)
        tooltip = ("Open Export Workbook." if caption == "Export Workbook" else
                   "Choose a report folder, then continue in Reports." if choosing_source else
                   "Open Reports and focus the next available report action.")
        self.home_next_action.setToolTip(tooltip)
        self.home_review_action.setVisible(self._export_ready)
        self.home_archive_action.setVisible(choosing_source)
        self.home_next_action.setText(caption)
        self.home_next_action.setAccessibleName(caption)
        shortcut = "Ctrl+E" if caption == "Export Workbook" else MAIN_SHORTCUTS["choose_source"][0] if choosing_source else "Ctrl+2"
        visible_shortcut(self.home_next_action, shortcut)
        visible_shortcut(self.home_review_action, "Ctrl+2")
        visible_shortcut(self.home_cancel_report, MAIN_SHORTCUTS["cancel_reports"][0])
        set_mnemonic(self.home_next_action, "w" if caption == "Export Workbook" else "a" if busy else "o")
        if caption == "Export Workbook":
            shortcut_tooltip(self.home_next_action, "export_workbook")
        if reports is not None:
            guidance = reports.readiness_label.text()
            variant = reports.readiness_label.property("statusVariant")
        else:
            guidance = (
                "Select a source and database to review reports." if not self.directory
                else "Select or create a database before reviewing reports." if not self.db_file
                else "Ready to review. No database changes are made until you import."
            )
            variant = "warning"
        self.workflow_next_step_label.setText(guidance)
        set_status_variant(self.workflow_next_step_label, variant)
        self.home_cancel_report.setVisible(busy)
        self.home_report_progress.setVisible(busy)
        phase = "Reviewing reports" if busy and reports.preflight_thread is not None else "Processing selected reports"
        self.home_report_progress.setText(f"{phase}: {reports._operation_progress}%" if busy else "")
        outcome = reports.report_planner.outcome.toPlainText() if reports is not None else ""
        summary = " · ".join(line for line in outcome.splitlines() if line)[:300]
        self.home_report_result.setText(summary)
        self.home_report_result.setVisible(bool(summary))
        for button in (self.modifydb_button, self.map_characteristics_button):
            set_available(
                button, bool(self.db_file) and not busy and not export_active,
                "Wait for Reports or export to finish." if busy or export_active else "Select a database first.",
            )
        for button in self._database_workflow_buttons:
            set_available(button, not busy and not export_active, "Wait for Reports or export to finish.")
        set_available(
            self.industrial_data_action, not busy and not export_active,
            "Wait for Reports or export to finish.",
        )
        set_available(
            self.realtime_monitoring_action, not busy and not export_active,
            "Wait for Reports or export to finish.",
        )
        set_available(
            self.enrich_metadata_action, self._pdf_execution_available() and not export_active,
            "Finish the active Reports, OCR or export operation first.",
        )
        self._sync_shortcuts()
        self._sync_module_launchers()

    def _sync_reports_export_actions(self, busy, export_active):
        batch = self._last_report_import
        set_button_role(self.export_button, "primary" if self._export_ready and not busy and batch is None else "secondary")
        set_button_role(self.export_import_batch_button, "primary" if batch is not None and not busy else "secondary")
        self.export_import_batch_button.setVisible(batch is not None)
        set_available(
            self.export_import_batch_button, not busy and not export_active,
            "Wait for Reports or export to finish.",
        )
        if batch is not None:
            self.export_import_batch_button.setText(f"Eksportuj partię ({len(batch.reports)})")
        self.export_button.setText("Eksportuj całą bazę" if batch is not None else "Export Workbook")
        self.export_button.setAccessibleName(self.export_button.text())
        set_mnemonic(self.export_button, "e")
        self.export_shortcut_hint.setVisible(batch is None)
        self.export_button.setToolTip("Eksportuj raporty z całej bazy." if batch is not None else "Open Export Workbook.")
        set_available(
            self.export_button, bool(self.db_file) and not busy,
            "Wait for Reports to finish." if busy else "Select a database before exporting.",
        )
        if batch is None:
            shortcut_tooltip(self.export_button, "export_workbook")

    def _on_report_import_destination_created(self, selected, created):
        if (selected is None or selected.identity is not None
                or self._database_source_binding(self.db_file) != selected):
            return
        try:
            created.require(self.db_file)
        except (DatabaseSourceChanged, OSError):
            return
        self._accepted_database_source = (str(self.db_file), created.binding)

    def _on_report_import_batch_finished(self, batch):
        self._last_report_import = None
        if batch is not None and batch.matches_database(self.db_file):
            binding = self._database_source_binding(self.db_file)
            if binding is None or binding.identity == batch.database_identity:
                self._last_report_import = batch
        update_export = getattr(self.export_dialog, "set_import_batch", None)
        if update_export is not None:
            update_export(self._last_report_import)
        if self._last_report_import is not None and not self._export_ready:
            self.recent_locations.record("databases", self.db_file)
            self._refresh_recent_menus()
            self._export_ready = True

    def _home_next_caption(self, reports, busy):
        if busy:
            return "View active report operation"
        if self._export_ready:
            return "Export Workbook"
        if not self.directory:
            return "Wybierz folder raportów…"
        if not self.db_file:
            return "Choose database in Reports"
        if reports is not None and reports.parse_button.isEnabled():
            return "Continue selected import in Reports"
        return "Review reports in Reports"

    def _pdf_execution_available(self, *, from_reports=False):
        """GUI-thread admission for shell PDF work, across all databases.

        Reports serializes its own workers, including cooperative reader stops.
        Shell enrichment must also wait for every one of those workers to exit.
        """
        if self.is_metadata_enrichment_active():
            return False
        return from_reports or self._reports_workspace is None or self._reports_workspace.pdf_workers_idle()

    def is_metadata_enrichment_active(self):
        return (
            self.metadata_enrichment_thread is not None
            and self.metadata_enrichment_thread.isRunning()
        )

    def launch_metadata_enrichment(self):
        """Start modeless OCR metadata enrichment for the selected database."""
        if not self._report_database_action_allowed():
            return
        if not self._pdf_execution_available():
            self.metadata_enrichment_status_label.setText("Wait for the active PDF operation to finish")
            self.metadata_enrichment_status_label.setVisible(True)
            set_status_variant(self.metadata_enrichment_status_label, "warning")
            return
        try:
            from metroliza.parsing.metadata_enrichment_thread import MetadataEnrichmentThread

            if not self.db_file:
                self.metadata_enrichment_status_label.setText("Select a database before enrichment")
                self.metadata_enrichment_status_label.setVisible(True)
                set_status_variant(self.metadata_enrichment_status_label, "warning")
                return
            if self.is_metadata_enrichment_active():
                self.metadata_enrichment_status_label.setText("Metadata enrichment already running")
                self.metadata_enrichment_status_label.setVisible(True)
                set_status_variant(self.metadata_enrichment_status_label, "info")
                return

            self.metadata_enrichment_thread = MetadataEnrichmentThread(self.db_file)
            self.metadata_enrichment_error_message = None
            self.metadata_enrichment_warnings = []
            self.metadata_enrichment_status_label.setToolTip("")
            self.metadata_enrichment_thread.update_label.connect(self.metadata_enrichment_status_label.setText)
            self.metadata_enrichment_thread.update_progress.connect(self.metadata_enrichment_progress_bar.setValue)
            self.metadata_enrichment_thread.error_occurred.connect(self.on_metadata_enrichment_error)
            self.metadata_enrichment_thread.warning.connect(self.on_metadata_enrichment_warning)
            self.metadata_enrichment_thread.enrichment_finished.connect(self.on_metadata_enrichment_finished)
            self.metadata_enrichment_thread.finished.connect(self._clear_metadata_enrichment_thread)

            self.metadata_enrichment_status_label.setText("Metadata enrichment starting")
            self.metadata_enrichment_status_label.setVisible(True)
            set_status_variant(self.metadata_enrichment_status_label, "info")
            self.metadata_enrichment_progress_bar.setValue(0)
            self.metadata_enrichment_progress_bar.setVisible(True)
            set_available(self.cancel_metadata_enrichment_button, True)
            self.cancel_metadata_enrichment_button.setVisible(True)
            set_available(
                self.enrich_metadata_action, False,
                "Finish the active Reports, OCR or export operation first.",
            )
            self._start_metadata_enrichment_progress()
            self._metadata_enrichment_bugreport_reported = False
            _bugreport_recorder.record(BugReportAction.METADATA_ENRICHMENT_STARTED)
            self.metadata_enrichment_thread.start()
        except Exception as e:
            self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_FAILED)
            self.log_and_exit(e)

    def _clear_metadata_enrichment_thread(self):
        from metroliza.ui.worker_progress_dialog import dismiss_worker_progress_dialog

        progress = getattr(self, "_metadata_enrichment_progress_dialog", None)
        dismiss_worker_progress_dialog(progress)
        self._metadata_enrichment_progress_dialog = None
        self.metadata_enrichment_thread = None
        self._sync_workflow_next_step()

    def _start_metadata_enrichment_progress(self):
        from metroliza.ui.worker_progress_dialog import create_delayed_worker_progress_dialog

        dialog, label, bar, _movie = create_delayed_worker_progress_dialog(
            self, window_title="Metadata enrichment",
            initial_status_text="Metadata enrichment\nFinding reports to enrich\nETA --",
            on_cancel=self.stop_metadata_enrichment,
        )
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        self._metadata_enrichment_progress_dialog = dialog
        self.metadata_enrichment_thread.update_label.connect(label.setText)
        self.metadata_enrichment_thread.update_progress.connect(bar.setValue)
        self.metadata_enrichment_thread.warning.connect(label.setText)
        self.metadata_enrichment_thread.error_occurred.connect(label.setText)
        dialog.show()

    def stop_metadata_enrichment(self):
        try:
            if self.metadata_enrichment_thread is not None and self.metadata_enrichment_thread.isRunning():
                self.metadata_enrichment_thread.stop_enrichment()
                set_available(
                    self.cancel_metadata_enrichment_button, False,
                    "Cancellation has already been requested.",
                )
                self.metadata_enrichment_status_label.setText("Canceling metadata enrichment...")
                set_status_variant(self.metadata_enrichment_status_label, "warning")
        except Exception as e:
            self.log_and_exit(e)

    def on_metadata_enrichment_error(self, message):
        self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_FAILED)
        self.metadata_enrichment_error_message = message
        self.metadata_enrichment_status_label.setText(f"Metadata enrichment failed: {message}")
        set_status_variant(self.metadata_enrichment_status_label, "danger")

    def on_metadata_enrichment_warning(self, message):
        warnings = getattr(self, "metadata_enrichment_warnings", [])
        if len(warnings) < 20:
            warnings.append(str(message)[:500])
        elif len(warnings) == 20:
            warnings.append("Further warnings omitted from this preview; see the failed/skipped counts.")
        self.metadata_enrichment_warnings = warnings
        self.metadata_enrichment_status_label.setToolTip("\n".join(warnings))
        self.metadata_enrichment_status_label.setText(str(message)[:500])
        set_status_variant(self.metadata_enrichment_status_label, "warning")

    def on_metadata_enrichment_finished(self):
        try:
            set_available(
                self.enrich_metadata_action, self._pdf_execution_available(),
                "Finish the active Reports, OCR or export operation first.",
            )
            set_available(
                self.cancel_metadata_enrichment_button, False,
                "There is no active metadata operation to cancel.",
            )
            self.cancel_metadata_enrichment_button.setVisible(False)
            if self.metadata_enrichment_error_message:
                result = getattr(self.metadata_enrichment_thread, "result", None)
                detail = ""
                if result is not None:
                    self._show_metadata_enrichment_result(result)
                    detail = f"\n{self.metadata_enrichment_status_label.text()}"
                    failed = int(getattr(result, "failed_files", 0) or 0)
                    enriched = int(getattr(result, "enriched_files", 0) or 0)
                    self._record_metadata_enrichment_bugreport(
                        BugReportAction.METADATA_ENRICHMENT_FINISHED_WITH_WARNINGS
                        if enriched > 0 and failed > 0
                        else BugReportAction.METADATA_ENRICHMENT_FAILED
                    )
                else:
                    self._record_metadata_enrichment_bugreport(
                        BugReportAction.METADATA_ENRICHMENT_RESULT_UNKNOWN
                    )
                self.metadata_enrichment_status_label.setText(
                    f"Metadata enrichment failed: {self.metadata_enrichment_error_message}{detail}"
                )
                set_status_variant(self.metadata_enrichment_status_label, "danger")
                return
            if self.metadata_enrichment_thread is None:
                return
            result = getattr(self.metadata_enrichment_thread, "result", None)
            if result is not None:
                self._show_metadata_enrichment_result(result)
                cancelled = (
                    bool(getattr(result, "cancellation_requested", False))
                    or getattr(result, "termination_reason", None) == "cancelled"
                )
                failed = getattr(result, "failed_files", 0)
                skipped = getattr(result, "skipped_files", 0)
                warnings = getattr(self, "metadata_enrichment_warnings", ())
                if cancelled:
                    self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_CANCELLED)
                elif failed and not getattr(result, "enriched_files", 0):
                    self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_FAILED)
                elif failed or skipped or warnings:
                    self._record_metadata_enrichment_bugreport(
                        BugReportAction.METADATA_ENRICHMENT_FINISHED_WITH_WARNINGS
                    )
                else:
                    self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_FINISHED)
            else:
                self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_RESULT_UNKNOWN)
        except Exception as e:
            self._record_metadata_enrichment_bugreport(BugReportAction.METADATA_ENRICHMENT_FAILED)
            self.log_and_exit(e)

    def _record_metadata_enrichment_bugreport(self, action):
        if getattr(self, "_metadata_enrichment_bugreport_reported", False):
            return
        _bugreport_recorder.record(action)
        self._metadata_enrichment_bugreport_reported = True

    def _show_metadata_enrichment_result(self, result):
        failed = getattr(result, "failed_files", 0)
        skipped = getattr(result, "skipped_files", 0)
        processed = result.enriched_files + failed + skipped
        remaining = max(0, result.total_files - processed)
        cancelled = getattr(result, "cancellation_requested", False)
        warnings = getattr(self, "metadata_enrichment_warnings", [])
        counts = (
            f"{processed} of {result.total_files} processed, {result.enriched_files} updated kept; "
            f"{failed} failed, {skipped} skipped, {remaining} not processed"
        )
        variant = "warning"
        if getattr(result, "termination_reason", None) == "failed":
            text, variant = f"Failed — {counts}", "danger"
        elif cancelled:
            text = f"Cancelled — {counts}"
        elif failed or skipped or remaining or warnings:
            text = f"Completed with warnings — {counts}"
        elif not result.total_files:
            text, variant = "No reports need metadata enrichment", "info"
        else:
            text = f"Metadata enrichment complete: {result.enriched_files}/{result.total_files} reports updated"
            variant = "success"
        progress = int(100 * processed / result.total_files) if result.total_files else 0
        self.metadata_enrichment_progress_bar.setValue(100 if variant == "success" else min(99, progress))
        self.metadata_enrichment_status_label.setText(text)
        self.metadata_enrichment_status_label.setToolTip("\n".join([counts, *warnings]))
        set_status_variant(self.metadata_enrichment_status_label, variant)

    def closeEvent(self, event):
        recipes = getattr(self, "recipe_workspace", None)
        if recipes is not None and not recipes.request_close():
            event.ignore()
            return
        if not self._background_shutdown_allows_close():
            event.ignore()
            return
        realtime_dialog = self.realtime_monitoring_dialog
        if realtime_dialog is not None:
            if not realtime_dialog.request_shutdown():
                deferred_check = getattr(realtime_dialog, "is_close_deferred", None)
                self._close_deferred_for_realtime = bool(
                    callable(deferred_check) and deferred_check()
                )
                if not self._close_deferred_for_realtime:
                    cleanup_check = getattr(realtime_dialog, "dashboard_cleanup_retry_required", None)
                    if callable(cleanup_check) and cleanup_check():
                        self.workspace_notice_label.setText(
                            "Private dashboard storage could not be removed. Close again to retry."
                        )
                    else:
                        self.workspace_notice_label.setText(
                            "Metroliza close was cancelled because Realtime Monitor kept "
                            "unsaved source changes. Resolve them and try again."
                        )
                    set_status_variant(self.workspace_notice_label, "warning")
                    self.workspace_notice_label.setVisible(True)
                event.ignore()
                return
            managed_realtime = self.window_coordinator.get("realtime_monitor")
            if realtime_dialog is not managed_realtime and realtime_dialog.close() is False:
                self._show_close_blocked_notice(("realtime_monitor",))
                event.ignore()
                return
        blocked_windows = self.window_coordinator.close_all()
        if blocked_windows:
            deferred_windows = tuple(
                window_id
                for window_id in blocked_windows
                if self.window_coordinator.is_close_deferred(window_id)
            )
            closes_automatically = len(deferred_windows) == len(blocked_windows)
            self._close_deferred_for_children = closes_automatically
            self._deferred_close_blockers = (
                set(deferred_windows) if closes_automatically else set()
            )
            self._deferred_child_close_retry_scheduled = False
            self._show_close_blocked_notice(
                blocked_windows,
                closes_automatically=closes_automatically,
            )
            event.ignore()
            return
        self._close_deferred_for_children = False
        self._deferred_close_blockers.clear()
        self._deferred_child_close_retry_scheduled = False
        forbidden_realtime_archive = (
            self.db_file
            if self.db_file and not self._is_realtime_session_database(self.db_file)
            else None
        )
        realtime_retained, _saved_path = self._resolve_realtime_session_before_discard(
            forbidden_destination=forbidden_realtime_archive
        )
        if not realtime_retained:
            self._close_deferred_for_realtime = False
            self._close_deferred_for_children = False
            self._deferred_close_blockers.clear()
            self._deferred_child_close_retry_scheduled = False
            self.workspace_notice_label.setText(
                "Temporary realtime data was kept. Save or discard it before closing Metroliza."
            )
            set_status_variant(self.workspace_notice_label, "warning")
            self.workspace_notice_label.setVisible(True)
            event.ignore()
            return
        self._close_deferred_for_realtime = False
        self._cleanup_realtime_session_db()
        MainWindow._persist_window_preferences(self)
        self._stop_feature_import_warmup()
        super().closeEvent(event)

    def _persist_window_preferences(self) -> None:
        if self.ui_preferences.schema_healthy:
            self.ui_preferences.set("windows/main/geometry", self.saveGeometry())
        self._persist_navigation_index(self.navigation_list.currentRow())

    def _background_shutdown_allows_close(self):
        if self._defer_close_for_filter_loaders():
            return False
        if not self._reports_shutdown_allows_close():
            return False
        if self.is_metadata_enrichment_active():
            self.stop_metadata_enrichment()
            return False
        return True

    def _reports_shutdown_allows_close(self):
        if self._reports_workspace is None or self._reports_workspace.request_shutdown():
            self._close_deferred_for_reports = False
            return True
        self._close_deferred_for_reports = True
        self.workspace_notice_label.setText("Waiting for the report operation to stop before closing Metroliza.")
        self.workspace_notice_label.show()
        return False

    def _defer_close_for_filter_loaders(self):
        from metroliza.ui.filter_values_loader import cancel_filter_loaders

        if cancel_filter_loaders():
            return False
        if not getattr(self, "_filter_close_retry_scheduled", False):
            self._filter_close_retry_scheduled = True
            QTimer.singleShot(10, self._retry_close_after_filter_loaders)
        self.workspace_notice_label.setText(
            "Waiting for filter values to stop safely before closing Metroliza."
        )
        self.workspace_notice_label.show()
        return True

    def _retry_close_after_filter_loaders(self):
        self._filter_close_retry_scheduled = False
        self.close()

    def _on_reports_shutdown_ready(self):
        if self._close_deferred_for_reports:
            self._close_deferred_for_reports = False
            QTimer.singleShot(0, self.close)

    def _show_close_blocked_notice(
        self,
        window_ids: tuple[str, ...],
        *,
        closes_automatically: bool = False,
    ) -> None:
        labels: list[str] = []
        for window_id in window_ids:
            widget = self.window_coordinator.get(window_id)
            title = widget.windowTitle().strip() if widget is not None else ""
            labels.append(title or window_id.replace("_", " ").title())
        joined_labels = ", ".join(labels)
        if closes_automatically:
            message = (
                f"Waiting for {joined_labels} to stop safely. "
                "Metroliza will close when active work finishes."
            )
        else:
            message = f"Close blocked by: {joined_labels}. Resolve unsaved work and try again."
        self.workspace_notice_label.setText(message)
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.setVisible(True)

    def _open_coordinated_window(
        self,
        window_id: str,
        factory,
        *,
        context_policy=WindowContextPolicy.KEEP,
        context_fields=frozenset(
            {WorkspaceField.SOURCE_DIRECTORY, WorkspaceField.DATABASE_FILE}
        ),
        context_updater=None,
    ):
        if window_id not in self.window_coordinator.registered_window_ids:
            self.window_coordinator.register_modeless(
                window_id,
                factory,
                context_policy=context_policy,
                context_fields=context_fields,
                context_updater=context_updater,
            )
        widget = self.window_coordinator.open_modeless(window_id)
        attribute = self._coordinated_window_attributes.get(window_id)
        if attribute:
            setattr(self, attribute, widget)
        self._sync_module_launchers()
        return widget

    def _on_coordinated_window_closed(self, window_id: str) -> None:
        self._sync_module_launchers()
        if window_id == "realtime_monitor":
            self._pending_realtime_database = None
            self._pending_realtime_source = None
        attribute = self._coordinated_window_attributes.get(window_id)
        if attribute:
            setattr(self, attribute, None)
        if window_id == "export":
            self._sync_workflow_next_step()
        if window_id in self._deferred_close_blockers:
            self._deferred_close_blockers.discard(window_id)
            if (
                self._close_deferred_for_children
                and not self._deferred_close_blockers
                and not self._deferred_child_close_retry_scheduled
            ):
                self._deferred_child_close_retry_scheduled = True
                QTimer.singleShot(0, self._retry_deferred_child_close)

    def _retry_deferred_child_close(self) -> None:
        self._deferred_child_close_retry_scheduled = False
        if self._close_deferred_for_children and not self._deferred_close_blockers:
            self.close()

    def _on_coordinated_close_deferral_cancelled(self, window_id: str) -> None:
        if window_id not in self._deferred_close_blockers:
            return
        self._close_deferred_for_children = False
        self._deferred_close_blockers.clear()
        self._deferred_child_close_retry_scheduled = False
        self.workspace_notice_label.setText(
            "Metroliza close was cancelled because a child editor kept unsaved work."
        )
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.setVisible(True)

    def _update_realtime_window_context(self, widget, snapshot) -> bool | WindowContextPolicy:
        database = snapshot.database_file
        if not database:
            self._pending_realtime_database = self._pending_realtime_source = None
            return WindowContextPolicy.KEEP
        if not self._rebind_realtime_dialog(widget, database):
            self.workspace_notice_label.setText(
                "Realtime Monitor is still using its previous database. Stop it before "
                "switching monitor context, or resolve its temporary session data."
            )
            set_status_variant(self.workspace_notice_label, "danger")
            self.workspace_notice_label.show()
            return False
        self.workspace_notice_label.show()
        return True

    def launch_parsing_dialog(self):
        """Compatibility action: focus the one persistent Reports owner."""
        self._show_workspace_page("reports")
        self.reports_workspace.focus_primary_action()
        _bugreport_recorder.record(BugReportAction.WORKSPACE_REPORTS_OPENED)
        return self.reports_workspace

    def start_metadata_enrichment_from_parsing(self, db_file):
        if db_file != self.workspace_context.snapshot.database_file:
            self.workspace_notice_label.setText("Report completion belongs to a different database.")
            self.workspace_notice_label.show()
            return
        self.launch_metadata_enrichment()

    def launch_modifydb_dialog(self):
        if not self._report_database_action_allowed():
            return
        try:
            from metroliza.ui.modify_db import ModifyDB

            if self._is_qwidget_type(ModifyDB):
                self.modifydb_dialog = self._open_coordinated_window(
                    "modify_database",
                    lambda snapshot: self._create_modify_database_dialog(ModifyDB, snapshot.database_file),
                    context_policy=WindowContextPolicy.CLOSE,
                    context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
                )
            elif not self.modifydb_dialog or not self.modifydb_dialog.isVisible():
                self.modifydb_dialog = ModifyDB(self, self.db_file)
                self._track_modeless_dialog("modifydb_dialog", self.modifydb_dialog)
                self.modifydb_dialog.show()

            self.modifydb_dialog.database_change_allowed = self._report_database_action_allowed
            self.modifydb_dialog.raise_()
            self.modifydb_dialog.activateWindow()
            _bugreport_recorder.record(BugReportAction.WORKFLOW_DATABASE_EDIT_OPENED)
        except Exception as e:
            self.log_and_exit(e)

    def _create_modify_database_dialog(self, factory, database):
        dialog = factory(self, database, modal=False)
        edited = getattr(dialog, "database_edited", None)
        if edited is not None:
            edited.connect(self._after_database_edit)
        return dialog

    def _launch_reports_export(self):
        if self._last_report_import is None:
            self.launch_export_dialog()
        else:
            self.launch_export_dialog(whole_database=True)

    def _launch_last_import_export(self):
        batch = self._last_report_import
        if batch is None:
            return
        if not batch.matches_database(self.db_file):
            self._on_report_import_batch_finished(None)
            self._sync_workflow_next_step()
            self.statusBar().showMessage("The database changed. Choose an export scope again.", 5000)
            return
        self.launch_export_dialog(batch=batch)

    def launch_export_dialog(self, *, batch=None, whole_database=False):
        if self._report_export_active():
            self.export_dialog.raise_()
            self.export_dialog.activateWindow()
            return
        if not self._report_database_action_allowed():
            return
        try:
            from metroliza.ui.export_dialog import ExportDialog

            if self._is_qwidget_type(ExportDialog):
                from metroliza.ui.workflow_accessibility import return_focus_on_close

                invoker = self.focusWidget() or self.export_button
                self.export_dialog = self._open_coordinated_window(
                    "export",
                    lambda snapshot: self._create_report_export_dialog(ExportDialog, snapshot.database_file),
                    context_policy=WindowContextPolicy.KEEP,
                    context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
                )
                return_focus_on_close(self.export_dialog, invoker)
            elif not self.export_dialog or not self.export_dialog.isVisible():
                self.export_dialog = ExportDialog(self, self.db_file)
                self._track_modeless_dialog("export_dialog", self.export_dialog)
                self.export_dialog.show()

            self.export_dialog.database_change_allowed = self._report_database_action_allowed
            if hasattr(self.export_dialog, "set_import_batch"):
                explicit_scope = batch is not None or whole_database
                if explicit_scope and self.export_dialog.db_file != self.db_file and not (
                    self.export_dialog._update_database_context(self.db_file)
                ):
                    return
                if whole_database:
                    self.export_dialog.use_whole_database()
                latest = self._last_report_import
                if batch is not None and batch is not latest:
                    self.export_dialog.set_import_batch(None, select=True)
                self.export_dialog.set_import_batch(latest, select=batch is not None and batch is latest)
            self.export_dialog.raise_()
            self.export_dialog.activateWindow()
            _bugreport_recorder.record(BugReportAction.WORKSPACE_EXPORT_OPENED)
        except Exception as e:
            self.log_and_exit(e)

    def _create_report_export_dialog(self, factory, database):
        dialog = factory(self, database)
        self._connect_analysis_history(dialog)
        dialog.operation_start_allowed = self._report_export_start_allowed
        dialog.operation_state_changed.connect(self._sync_workflow_next_step)
        return dialog

    def open_about_window(self):
        try:
            from metroliza.ui.about_window import AboutWindow

            about_window = AboutWindow(self, days_until_expiration=self.days_until_expiration)
            about_window.exec()
        except Exception as e:
            self.log_and_exit(e)

    def open_release_notes_dialog(self):
        try:
            from metroliza.app.version import release_notes
            from metroliza.ui.release_notes_dialog import ReleaseNotesDialog

            release_notes_dialog = ReleaseNotesDialog(self, release_notes)
            release_notes_dialog.exec()
        except Exception as e:
            self.log_and_exit(e)

    def launch_csv_summary_dialog(self):
        try:
            from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog, SOURCE_TABULAR_FILE

            def create_csv(_snapshot):
                dialog = IndustrialAnalyticsDialog(self, source_kind=SOURCE_TABULAR_FILE)
                self._connect_analysis_history(dialog)
                dialog.setModal(False)
                dialog.setWindowModality(Qt.WindowModality.NonModal)
                field = getattr(dialog, "input_file_field", None)
                if field is not None:
                    field.textChanged.connect(self._sync_module_launchers)
                if hasattr(dialog, "source_context_changed"):
                    dialog.source_context_changed.connect(self._sync_module_launchers)
                return dialog

            return self._open_coordinated_window(
                "csv_summary", create_csv, context_policy=WindowContextPolicy.KEEP,
                context_fields=frozenset(),
            )
        except Exception as e:
            self.log_and_exit(e)

    def launch_industrial_data_dialog(self):
        if not self._report_database_action_allowed():
            return
        try:
            from metroliza.ui.industrial_data_dialog import IndustrialDataDialog

            if self._is_qwidget_type(IndustrialDataDialog):
                def create_industrial(snapshot):
                    dialog = IndustrialDataDialog(
                        self, snapshot.database_file,
                        source_binding=self._database_source_binding(snapshot.database_file),
                    )
                    field = getattr(dialog, "database_field", None)
                    if field is not None:
                        field.textChanged.connect(self._sync_module_launchers)
                    return dialog

                self.industrial_data_dialog = self._open_coordinated_window(
                    "industrial_data", create_industrial,
                    context_policy=WindowContextPolicy.UPDATE,
                    context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
                    context_updater=lambda dialog, snapshot: dialog.update_db_file(
                        snapshot.database_file
                    ),
                )
            elif not self.industrial_data_dialog or not self.industrial_data_dialog.isVisible():
                self.industrial_data_dialog = IndustrialDataDialog(self, self.db_file)
                self._track_modeless_dialog("industrial_data_dialog", self.industrial_data_dialog)
                self.industrial_data_dialog.show()

            self.industrial_data_dialog.database_change_allowed = self._report_database_action_allowed
            self.industrial_data_dialog.raise_()
            self.industrial_data_dialog.activateWindow()
            _bugreport_recorder.record(BugReportAction.WORKSPACE_INDUSTRIAL_OPENED)
        except Exception as e:
            self.log_and_exit(e)

    def launch_realtime_industrial_monitoring_dialog(self):
        if not self._report_database_action_allowed():
            return
        try:
            dashboard_db_path, using_session_db = self._realtime_dashboard_db_file(self.db_file)
            from metroliza.ui.realtime_industrial_monitoring_dialog import (
                RealtimeIndustrialMonitoringDialog,
            )

            if (
                self.realtime_monitoring_dialog is not None
                and self.realtime_monitoring_dialog.isVisible()
                and self.realtime_monitoring_dialog.db_file != dashboard_db_path
            ):
                if not self._rebind_realtime_dialog(
                    self.realtime_monitoring_dialog,
                    dashboard_db_path,
                ):
                    self.statusBar().showMessage(
                        "Realtime Monitor kept its previous database. Stop active work or "
                        "resolve unsaved source changes before switching.",
                        5000,
                    )
                    return
            if self._is_qwidget_type(RealtimeIndustrialMonitoringDialog):
                def create_realtime(snapshot):
                    database, temporary_session = self._realtime_dashboard_db_file(snapshot.database_file)
                    dialog = RealtimeIndustrialMonitoringDialog(
                        self,
                        database,
                        temporary_session=temporary_session,
                        source_binding=self._database_source_binding(database),
                    )
                    dialog.shutdown_complete.connect(
                        self._on_realtime_monitoring_shutdown_complete
                    )
                    self._connect_realtime_shutdown_cleanup_failure(dialog)
                    dialog.database_work_idle.connect(self._retry_pending_realtime_rebind)
                    return dialog

                self.realtime_monitoring_dialog = self._open_coordinated_window(
                    "realtime_monitor",
                    create_realtime,
                    context_policy=WindowContextPolicy.UPDATE,
                    context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
                    context_updater=self._update_realtime_window_context,
                )
                dashboard_db_path = self.realtime_monitoring_dialog.db_file
                using_session_db = self.realtime_monitoring_dialog.temporary_session
            elif self.realtime_monitoring_dialog is None or not self.realtime_monitoring_dialog.isVisible():
                self.realtime_monitoring_dialog = RealtimeIndustrialMonitoringDialog(
                    self,
                    dashboard_db_path,
                    temporary_session=using_session_db,
                )
                self._track_modeless_dialog("realtime_monitoring_dialog", self.realtime_monitoring_dialog)
                self.realtime_monitoring_dialog.shutdown_complete.connect(
                    self._on_realtime_monitoring_shutdown_complete
                )
                self._connect_realtime_shutdown_cleanup_failure(self.realtime_monitoring_dialog)
                self.realtime_monitoring_dialog.database_work_idle.connect(
                    self._retry_pending_realtime_rebind
                )
                self.realtime_monitoring_dialog.show()
            else:
                self.realtime_monitoring_dialog.reload_from_database()
            self.last_realtime_dashboard_db_path = dashboard_db_path
            self.realtime_monitoring_dialog.raise_()
            self.realtime_monitoring_dialog.activateWindow()
            _bugreport_recorder.record(BugReportAction.REALTIME_MONITORING_OPENED)
            if using_session_db:
                self.statusBar().showMessage(
                    "Realtime Monitor opened with temporary session database.",
                    5000,
                )
            else:
                self.statusBar().showMessage("Realtime Monitor opened.", 5000)
        except Exception as e:
            self.log_and_exit(e)

    def _connect_realtime_shutdown_cleanup_failure(self, dialog) -> None:
        cleanup_failed = getattr(dialog, "shutdown_cleanup_failed", None)
        if cleanup_failed is not None:
            cleanup_failed.connect(self._on_realtime_shutdown_cleanup_failed)

    def _on_realtime_shutdown_cleanup_failed(self) -> None:
        if self.sender() is not self.realtime_monitoring_dialog:
            return
        retry_root_close = self._close_deferred_for_realtime
        self._close_deferred_for_realtime = False
        if not retry_root_close:
            return
        self._close_deferred_for_children = False
        self._deferred_close_blockers.clear()
        self._deferred_child_close_retry_scheduled = False
        self.workspace_notice_label.setText(
            "Private dashboard storage could not be removed. Close again to retry."
        )
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.setVisible(True)

    def _on_realtime_monitoring_shutdown_complete(self) -> None:
        retry_root_close = self._close_deferred_for_realtime
        self._close_deferred_for_realtime = False
        dialog = self.realtime_monitoring_dialog
        if dialog is not None:
            dialog.close()
        if retry_root_close:
            QTimer.singleShot(0, self.close)

    def launch_realtime_industrial_monitoring_dashboard(self):
        self.launch_realtime_industrial_monitoring_dialog()

    def _realtime_dashboard_db_file(self, database):
        binding = self._database_source_binding(database)
        if database and (binding is None or binding.identity is not None):
            return database, False
        if self._realtime_session_db_path is None or not path_exists(self._realtime_session_db_path):
            session_dir = Path(tempfile.gettempdir()) / "metroliza" / "realtime_sessions"
            session_dir.mkdir(parents=True, exist_ok=True)
            session_file = tempfile.NamedTemporaryFile(
                prefix="metroliza_realtime_session_",
                suffix=".sqlite",
                dir=session_dir,
                delete=False,
            )
            session_file.close()
            self._realtime_session_db_path = Path(session_file.name)
        return str(self._realtime_session_db_path), True

    def _is_realtime_session_database(self, database: str | Path | None) -> bool:
        session_path = self._realtime_session_db_path
        if session_path is None or not database:
            return False
        try:
            return Path(database).expanduser().resolve() == session_path.expanduser().resolve()
        except OSError:
            return str(database) == str(session_path)

    def _realtime_session_disposable_counts(self) -> dict[str, int]:
        session_path = self._realtime_session_db_path
        if session_path is None or not path_is_file(session_path):
            return {}
        from metroliza.industrial.industrial_cache_target import disposable_cache_counts

        try:
            counts = disposable_cache_counts(session_path)
        except Exception:
            # An unreadable session may still contain recoverable operator data.
            # Require an explicit save/discard choice instead of deleting it.
            return {"unreadable_realtime_session": 1}
        if not counts.get("industrial_source_profiles"):
            return counts
        dialog = self.realtime_monitoring_dialog
        config_path = getattr(dialog, "config_path", None)
        if not config_path:
            return counts
        try:
            from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
            from metroliza.industrial.industrial_source_config import (
                load_source_profiles_from_config,
                source_profile_configuration_signature,
            )

            configured_signatures = {
                source_profile_configuration_signature(profile)
                for profile in load_source_profiles_from_config(config_path)
            }
            stored_profiles = IndustrialDataRepository(
                str(session_path)
            ).list_source_profiles(include_disabled=True)
        except Exception:
            return counts
        derived_profiles = sum(
            source_profile_configuration_signature(profile) in configured_signatures
            for profile in stored_profiles
        )
        counts["industrial_source_profiles"] = max(
            0,
            counts["industrial_source_profiles"] - derived_profiles,
        )
        return counts

    def _resolve_realtime_session_before_discard(
        self,
        *,
        forbidden_destination: str | Path | None = None,
    ) -> tuple[bool, Path | None]:
        from metroliza.industrial.industrial_cache_target import temporary_cache_contents_summary

        counts = self._realtime_session_disposable_counts()
        if not any(counts.values()):
            return True, None
        choice = QMessageBox.question(
            self,
            "Temporary realtime data",
            f"The temporary realtime session contains {temporary_cache_contents_summary(counts)}. "
            "Save a separate durable archive before removing the session?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Cancel:
            return False, None
        if choice == QMessageBox.StandardButton.Discard:
            return True, None

        selected, _filter = QFileDialog.getSaveFileName(
            self,
            "Save separate realtime session archive",
            "realtime_session.sqlite",
            "SQLite database (*.db *.sqlite *.sqlite3);;All files (*)",
        )
        if not selected:
            return False, None
        if not selected.lower().endswith((".db", ".sqlite", ".sqlite3")):
            selected = f"{selected}.sqlite"
        destination = Path(selected).expanduser().resolve()
        if forbidden_destination is not None:
            reserved_path = Path(forbidden_destination).expanduser().resolve()
            if destination == reserved_path:
                QMessageBox.warning(
                    self,
                    "Temporary realtime data",
                    "Choose a separate archive file. The active Metroliza database will not be "
                    "replaced or merged automatically.",
                )
                return False, None
        from metroliza.shared.sqlite_paths import SQLiteSnapshotNameError

        try:
            from metroliza.industrial.industrial_cache_target import (
                IndustrialCacheTarget,
                persist_temporary_industrial_cache,
            )

            persist_temporary_industrial_cache(
                IndustrialCacheTarget(
                    mode="temporary",
                    cache_db_file=str(self._realtime_session_db_path),
                    is_temporary=True,
                ),
                destination,
            )
        except SQLiteSnapshotNameError as exc:
            QMessageBox.warning(
                self, "Temporary realtime data", f"{exc} The temporary session data was kept.",
            )
            return False, None
        except Exception as exc:
            CustomLogger(exc, reraise=False)
            QMessageBox.warning(
                self,
                "Temporary realtime data",
                "The realtime session could not be saved. Its temporary data was kept.",
            )
            return False, None
        return True, destination

    def _rebind_realtime_dialog(self, dialog, database: str, *, source_binding=None) -> bool:
        binding = source_binding or self._database_source_binding(database)
        if binding is not None and binding.identity is None:
            return False
        active_check = getattr(dialog, "is_monitoring_active", None)
        if callable(active_check) and active_check():
            self._pending_realtime_database = database
            self._pending_realtime_source = binding
            dialog.rebind_database(database)
            return False
        moving_from_session = self._is_realtime_session_database(
            getattr(dialog, "db_file", None)
        )
        saved_path: Path | None = None
        if moving_from_session:
            approved, saved_path = self._resolve_realtime_session_before_discard(
                forbidden_destination=database
            )
            if not approved:
                return False
        if not self._apply_realtime_database_binding(dialog, database, binding):
            return False
        self._pending_realtime_database = None
        self._pending_realtime_source = None
        if moving_from_session:
            self._cleanup_realtime_session_db()
            set_storage_mode = getattr(dialog, "set_temporary_session_storage", None)
            if callable(set_storage_mode):
                set_storage_mode(False)
        if saved_path is None:
            message = "Realtime Monitor moved to the active database."
        else:
            message = f"Realtime session saved to {saved_path}; monitor moved to the active database."
        self._sync_module_launchers()
        self.workspace_notice_label.setText(message)
        set_status_variant(self.workspace_notice_label, "success")
        return True

    def _apply_realtime_database_binding(self, dialog, database, binding):
        if binding is None:
            return dialog.rebind_database(database)
        try:
            binding.require(database)
        except DatabaseSourceChanged as error:
            if self._database_source_binding(database) == binding:
                self._export_ready = False
                self._sync_workflow_next_step()
            QMessageBox.warning(self, "Cannot switch realtime database", str(error))
            return False
        rebind_selected = getattr(dialog, "rebind_selected_database", None)
        if callable(rebind_selected):
            return rebind_selected(database, binding)
        return dialog.rebind_database(database)

    def _retry_pending_realtime_rebind(self) -> None:
        database = self._pending_realtime_database
        binding = self._pending_realtime_source
        dialog = self.realtime_monitoring_dialog
        self._pending_realtime_database = None
        self._pending_realtime_source = None
        if not database or dialog is None:
            return
        if getattr(dialog, "db_file", None) == database:
            return
        if not self._rebind_realtime_dialog(dialog, database, source_binding=binding):
            self.workspace_notice_label.setText(
                "Realtime Monitor is still using its previous database. Resolve its temporary "
                "session data before switching monitor context."
            )
            set_status_variant(self.workspace_notice_label, "warning")
            self.workspace_notice_label.setVisible(True)

    def _cleanup_realtime_session_db(self):
        session_db_path = self._realtime_session_db_path
        self._realtime_session_db_path = None
        if session_db_path is None:
            return
        for path in (
            session_db_path,
            Path(f"{session_db_path}-wal"),
            Path(f"{session_db_path}-shm"),
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            session_db_path.parent.rmdir()
        except OSError:
            pass

    def launch_parser_plugin_wizard(self):
        try:
            from metroliza.ui.parser_plugin_wizard import ParserPluginWizardDialog

            if self._is_qwidget_type(ParserPluginWizardDialog):
                self.parser_plugin_wizard_dialog = self._open_coordinated_window(
                    "parser_profiles",
                    lambda _snapshot: ParserPluginWizardDialog(self),
                )
            elif not self.parser_plugin_wizard_dialog or not self.parser_plugin_wizard_dialog.isVisible():
                self.parser_plugin_wizard_dialog = ParserPluginWizardDialog(self)
                self._track_modeless_dialog(
                    "parser_plugin_wizard_dialog",
                    self.parser_plugin_wizard_dialog,
                )
                self.parser_plugin_wizard_dialog.show()

            self.parser_plugin_wizard_dialog.raise_()
            self.parser_plugin_wizard_dialog.activateWindow()
            _bugreport_recorder.record(BugReportAction.WORKSPACE_PARSER_PROFILES_OPENED)
        except Exception as e:
            self.log_and_exit(e)

    def launch_characteristic_mapping_dialog(self):
        if not self._report_database_action_allowed() or not self._database_source_is_current(self.db_file):
            return
        try:
            from metroliza.ui.characteristic_mapping_dialog import CharacteristicMappingDialog

            self.characteristic_mapping_dialog = self._open_coordinated_window(
                "characteristic_mapping",
                lambda snapshot: CharacteristicMappingDialog(self, snapshot.database_file, modal=False),
                context_policy=WindowContextPolicy.KEEP,
                context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
            )
            self.characteristic_mapping_dialog.database_change_allowed = self._report_database_action_allowed
            self.characteristic_mapping_dialog.report_database_is_current = self._database_source_is_current
        except Exception as e:
            self.log_and_exit(e)

    def select_industrial_report_database(self, dialog, db_file) -> bool:
        """Admit an Industrial picker selection before either window adopts it."""
        return self.set_db_file(db_file, _industrial_picker=dialog)

    def _database_source_binding(self, db_file):
        accepted = self._accepted_database_source
        if accepted is not None and accepted[0] == str(db_file):
            return accepted[1]
        return None

    def _database_source_is_current(self, db_file):
        binding = self._database_source_binding(db_file)
        if binding is None:
            return True
        try:
            binding.require(db_file)
        except DatabaseSourceChanged as error:
            self._export_ready = False
            self.statusBar().showMessage(str(error), 5000)
            return False
        return True

    def set_db_file(self, db_file, *, workspace_source=_UNCHANGED_WORKSPACE_SOURCE, _industrial_picker=None,
                    _verified_workspace_binding=None):
        try:
            binding = _verified_workspace_binding
            if binding is None and db_file and str(db_file) != ":memory:":
                binding = SQLiteFileBinding.capture(db_file)
            if not self._database_copy_allows_selection(db_file) or not self._report_selection_change_allowed(
                db_file, self.db_file, database=True,
            ):
                return False
            if _verified_workspace_binding is not None:
                _verified_workspace_binding.require(db_file)
            readiness = self._inspect_database(db_file)
            if readiness is None:
                return False
            return self._accept_database_selection(db_file, binding, readiness, workspace_source, _industrial_picker)
        except (DatabaseSourceChanged, ValueError, OSError) as error:
            QMessageBox.warning(self, "Cannot open database", f"{error} The current database was kept.")
            return False
        except Exception as error:
            self.log_and_exit(error)

    def _accept_database_selection(self, db_file, binding, readiness, workspace_source, industrial_picker):
        if binding is not None:
            binding.require(db_file)
        prepared = self._prepare_industrial_database_change(db_file, industrial_picker)
        if prepared is None:
            return False
        dialog, target = prepared
        try:
            if not self._database_copy_allows_selection(db_file):
                return False
            if binding is not None:
                binding.require(db_file)
            recovery = self._recover_abandoned_realtime_staging(db_file, binding)
            if binding is not None:
                binding.require(db_file)
            if dialog is not None:
                dialog.adopt_workspace_database_change(target, db_file, source_binding=binding)
            self._activate_database_selection(db_file, binding, readiness, workspace_source)
            self._announce_database_selection(db_file, recovery)
            return True
        finally:
            if dialog is not None:
                dialog.discard_prepared_workspace_database(target)

    def _activate_database_selection(self, db_file, binding, readiness, workspace_source) -> None:
        self.workspace_notice_label.setVisible(False)
        self._accepted_database_source = (str(db_file), binding)
        self._export_ready = readiness
        self._apply_database_location(db_file, workspace_source)
        if db_file and path_is_file(db_file):
            self.recent_locations.record("databases", db_file)
            self._refresh_recent_menus()
        self._sync_workflow_next_step()

    def _announce_database_selection(self, db_file, recovery_result) -> None:
        realtime = self.realtime_monitoring_dialog
        if (
            realtime is not None
            and realtime is not self.window_coordinator.get("realtime_monitor")
            and realtime.isVisible()
            and getattr(realtime, "db_file", None) != db_file
        ):
            rebound = bool(
                hasattr(realtime, "rebind_database")
                and self._rebind_realtime_dialog(realtime, str(db_file or ""))
            )
            if not rebound:
                self.workspace_notice_label.setText(
                    "Realtime Monitor is still using its previous database. Stop it before "
                    "switching monitor context, or resolve its temporary session data."
                )
                set_status_variant(self.workspace_notice_label, "danger")
            self.workspace_notice_label.setVisible(True)
        stale_workflows = self._workflows_using_previous_database(db_file)
        if stale_workflows:
            self._show_previous_database_workflows_notice(stale_workflows)
        if recovery_result and recovery_result.get("runs_failed", 0):
            self.statusBar().showMessage(
                "Recovered abandoned industrial sync staging: "
                f"{recovery_result['runs_failed']} run(s), "
                f"{recovery_result.get('rows_discarded', 0)} row(s) discarded.",
                8000,
            )


    def _database_copy_allows_selection(self, database):
        for window_id in ("backup_database", "restore_database"):
            dialog = self.window_coordinator.get(window_id)
            if dialog is not None and dialog.owns_destination(database):
                self.statusBar().showMessage("Wait for the database copy to finish before opening its destination.", 5000)
                return False
        return True

    def _apply_database_location(self, db_file, workspace_source):
        if workspace_source is _UNCHANGED_WORKSPACE_SOURCE:
            self.workspace_context.set_database_file(db_file)
            return
        self.workspace_context.update(database_file=db_file, source_directory=workspace_source)
        if workspace_source and path_is_dir(workspace_source):
            self.recent_locations.record("folders", workspace_source)
            self._refresh_recent_menus()

    def _show_previous_database_workflows_notice(self, labels):
        notice = self.workspace_notice_label
        text = (f"{', '.join(labels)} remain on their previously selected database. "
                "Finish or close them before starting work in the new context.")
        notice.setText(text)
        # Presentation ownership only; actual owners are always read from the live windows.
        notice.setProperty("metrolizaPreviousDatabaseOwnersText", text)
        set_status_variant(notice, "warning")
        notice.show()

    def refresh_characteristic_mapping_database_notice(self):
        """Reconcile the host notice after the accepted mapping picker retargets its owner."""
        notice = self.workspace_notice_label
        if notice.property("metrolizaPreviousDatabaseOwnersText") != notice.text():
            return  # another operation owns the current warning
        notice.setProperty("metrolizaPreviousDatabaseOwnersText", None)
        labels = self._workflows_using_previous_database(self.db_file)
        if labels:
            self._show_previous_database_workflows_notice(labels)
        else:
            notice.clear()
            notice.hide()
        realtime = self.realtime_monitoring_dialog
        if (realtime is not None and realtime.isVisible()
                and getattr(realtime, "db_file", None) != self.db_file):
            # A stale-workflow notice may have overlaid the existing realtime warning.
            prefix = notice.text() + "\n" if labels else ""
            notice.setText(prefix + "Realtime Monitor is still using its previous database. Stop it before "
                           "switching monitor context, or resolve its temporary session data.")
            set_status_variant(notice, "danger")
            notice.show()

    def _prepare_industrial_database_change(self, db_file, picker):
        dialog = picker if picker is not None else self.industrial_data_dialog
        if dialog is None or (picker is None and not dialog.isVisible()
                              and dialog is not self.window_coordinator.get("industrial_data")):
            return None, None
        prepare = getattr(dialog, "prepare_workspace_database_change", None)
        if callable(prepare):
            target = prepare(db_file)
            if target is not None:
                return dialog, target
        elif dialog.update_db_file(db_file) is not False:
            return None, None
        self.workspace_notice_label.setText(
            "Industrial Data: database change cancelled. Resolve pending work or temporary cache data first."
        )
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.setVisible(True)
        return None

    def _workflows_using_previous_database(self, database_file) -> tuple[str, ...]:
        labels = []
        for label, dialog in (
            ("Export", self.export_dialog),
            ("Database editor", self.modifydb_dialog),
            ("Name matching", getattr(self, "characteristic_mapping_dialog", None)),
        ):
            if dialog is None:
                continue
            try:
                visible = bool(dialog.isVisible())
            except (AttributeError, RuntimeError):
                visible = False
            dialog_database = getattr(dialog, "db_file", None)
            if visible and dialog_database and dialog_database != database_file:
                labels.append(label)
        return tuple(labels)

    def _recover_abandoned_realtime_staging(self, db_file, binding):
        if binding is None or binding.identity is None:
            return None
        if binding in self._recovered_realtime_db_paths:
            return None
        from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

        with sqlite_selected_reports_connection_scope(db_file, binding) as connection:
            repository = IndustrialDataRepository(str(db_file), connection=connection)
            result = repository.recover_abandoned_sync_staging_at_startup()
        binding.require(db_file)
        self._recovered_realtime_db_paths.add(binding)
        return result

    def set_directory(self, directory):
        try:
            if directory != self.directory and not self._report_selection_change_allowed(directory, self.directory):
                return False
            self.workspace_context.set_source_directory(directory)
            if directory and path_is_dir(directory):
                self.recent_locations.record("folders", directory)
                self._refresh_recent_menus()
            return True
        except Exception as e:
            self.log_and_exit(e)

    def _report_selection_change_allowed(self, selected, current, *, database=False):
        if database and not self._recipe_database_change_allowed(selected):
            return False
        if not self._report_context_change_allowed():
            return False
        host = self._reports_workspace
        if selected != current and host is not None and any(
            row.edited_fields for row in host.report_planner.model.metadata_rows.values()
        ):
            answer = QMessageBox.question(
                self, "Discard report corrections?",
                "Changing the source or database discards unsaved report metadata corrections. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            return answer == QMessageBox.StandardButton.Yes and self._report_context_change_allowed()
        return True

    def _recipe_database_change_allowed(self, database_file):
        workspace = getattr(self, "recipe_workspace", None)
        if workspace is None or workspace.database_change_allowed(database_file):
            return True
        self.workspace_notice_label.setText(
            "This database overlaps an active recipe's outputs. Finish or cancel the recipe first."
        )
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()
        return False

    def _report_context_change_allowed(self):
        if self._report_export_active():
            self.statusBar().showMessage("Finish or stop the report export before changing its workspace context.", 5000)
            return False
        if self._reports_workspace is None or self._reports_workspace.can_change_workspace():
            return True
        self.workspace_notice_label.setText("Finish or cancel the report operation before changing its source or database.")
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()
        return False

    def _report_database_action_allowed(self):
        if not self._recipe_allows_report_work():
            return False
        if self._report_export_active():
            self.statusBar().showMessage("Finish or stop the report export before starting another database workflow.", 5000)
            return False
        if self._reports_workspace is None or self._reports_workspace.can_change_workspace():
            return True
        self.workspace_notice_label.setText("Finish or cancel the report operation before starting another database workflow.")
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()
        return False

    def _report_export_active(self):
        is_active = getattr(getattr(self, "export_dialog", None), "is_export_active", None)
        return bool(is_active is not None and is_active())

    def _report_export_start_allowed(self, database):
        if not self._database_source_is_current(database) or not self._recipe_allows_report_work():
            return False
        blockers = self._same_database_workflow_labels(database, exclude_export=True)
        if self.is_metadata_enrichment_active():
            blockers.append("metadata enrichment")
        if self._reports_workspace is not None and not self._reports_workspace.can_change_workspace():
            blockers.append("Reports")
        if not blockers:
            return True
        detail = f"Finish or close {', '.join(blockers)} before exporting from this database."
        self.statusBar().showMessage(detail, 5000)
        return False

    def _report_start_allowed(self):
        """Keep existing same-database windows safe without closing their work."""
        if not self._database_source_is_current(self.db_file) or not self._recipe_allows_report_work():
            return False
        if getattr(self.export_dialog, "database_context_transition_active", False):
            self.statusBar().showMessage(
                "Report start was blocked during Export database selection.", 5000
            )
            return False
        blockers = []
        if not self._pdf_execution_available(from_reports=True):
            blockers.append("metadata enrichment")
        if self.db_file:
            blockers.extend(self._same_database_workflow_labels(allow_idle_export=True))
        if not blockers:
            return True
        self.workspace_notice_label.setText(
            f"Finish or close {', '.join(blockers)} before reviewing or importing reports in this database."
        )
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()
        return False

    def _recipe_allows_report_work(self):
        workspace = getattr(self, "recipe_workspace", None)
        if workspace is None or not workspace.controller.append_in_progress:
            return True
        self.workspace_notice_label.setText("Finish or cancel the recipe that is appending reports first.")
        set_status_variant(self.workspace_notice_label, "warning")
        self.workspace_notice_label.show()
        return False

    def _recipe_append_allowed(self, database):
        return (self._database_source_is_current(database) and self._pdf_execution_available()
                and not self._same_database_workflow_labels(database))

    def _on_recipe_database_appended(self, database):
        from metroliza.recipes.bindings import paths_alias

        if self._reports_workspace is not None and self.db_file and paths_alias(database, Path(self.db_file)):
            self._reports_workspace.refresh_review_after_append()

    def _same_database_workflow_labels(self, database=None, *, exclude_export=False, allow_idle_export=False):
        """Collect visible workflow owners of this report database or an unknown one."""
        from metroliza.recipes.bindings import paths_alias

        database = database or self.db_file
        blockers = []
        for label, dialog in (
            ("Export", self.export_dialog), ("Database editor", self.modifydb_dialog),
            ("Name matching", getattr(self, "characteristic_mapping_dialog", None)),
            ("Industrial Data", self.industrial_data_dialog),
            ("Realtime Monitor", self.realtime_monitoring_dialog),
        ):
            if dialog is None:
                continue
            if label == "Export":
                can_review = getattr(dialog, "has_open_scope_editors", None)
                if exclude_export or (allow_idle_export and can_review is not None
                                      and not self._report_export_active() and not can_review()):
                    continue
            try:
                if not dialog.isVisible():
                    continue
            except RuntimeError:
                continue
            databases = tuple(path for path in (
                getattr(dialog, "db_file", None), getattr(dialog, "report_db_file", None),
            ) if path)
            if not databases or (database and any(paths_alias(Path(path), Path(database)) for path in databases)):
                blockers.append(label)
        return blockers

    def _track_modeless_dialog(self, attribute: str, dialog) -> None:
        if hasattr(dialog, "setAttribute"):
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        destroyed = getattr(dialog, "destroyed", None)
        if destroyed is not None and hasattr(destroyed, "connect"):
            destroyed.connect(
                lambda _object=None, name=attribute, instance=dialog: self._clear_tracked_dialog(
                    name,
                    instance,
                )
            )

    @staticmethod
    def _is_qwidget_type(candidate) -> bool:
        try:
            return issubclass(candidate, QWidget)
        except TypeError:
            return False

    def _clear_tracked_dialog(self, attribute: str, dialog) -> None:
        if getattr(self, attribute, None) is dialog:
            setattr(self, attribute, None)

    def log_and_exit(self, exception):
        CustomLogger(exception, reraise=False)
