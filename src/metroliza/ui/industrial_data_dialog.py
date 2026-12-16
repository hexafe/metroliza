"""Compact launcher for Oznak industrial-data workflows."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from contextlib import contextmanager
from functools import partial
import weakref

from PyQt6 import sip

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QMessageBox,
    QComboBox,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from metroliza.ui.control_state import set_available
from metroliza.industrial.industrial_data_repository import (
    IndustrialDataRepository,
    IndustrialSyncRunSummary,
    redact_sensitive_text,
)
from metroliza.industrial.industrial_cache_target import (
    IndustrialCacheTarget,
    cleanup_temporary_industrial_cache,
    create_temporary_industrial_cache_target,
    disposable_cache_counts,
    temporary_cache_contents_summary as _temporary_cache_contents_summary,
    existing_metroliza_cache_target,
    persist_temporary_industrial_cache,
    resolve_industrial_cache_destination,
)
from metroliza.industrial.industrial_tabular_bridge import (
    IndustrialCacheLoadCanceled,
    load_industrial_cache_tabular_result,
)
from metroliza.ui.curation_presentation import bind_button
from metroliza.ui.help_menu import attach_help_menu_to_layout
from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog
from metroliza.ui.industrial_export_dialog import IndustrialExportDialog
from metroliza.ui.industrial_linking_dialog import IndustrialLinkingDialog
from metroliza.industrial.industrial_source_config import (
    IndustrialSourceConfigError,
    default_industrial_source_config_path,
    import_source_profiles_to_repository,
    load_source_profiles_from_config,
    source_profile_configuration_signature,
)
from metroliza.ui.industrial_source_profiles_dialog import IndustrialSourceProfilesDialog
from metroliza.ui.industrial_sync_dialog import IndustrialSyncDialog

from metroliza.industrial.industrial_workers import (
    IndustrialExportThread as IndustrialExportThread,
    IndustrialLinkRefreshThread,
    IndustrialOznakSyncThread as IndustrialOznakSyncThread,
)
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
from metroliza.industrial.industrial_workflow_state import IndustrialFilterState, IndustrialGroupingState
from metroliza.industrial.oznak_adapter import get_oznak_adapter_status
from metroliza.industrial.realtime.timestamps import canonical_utc_timestamp
from metroliza.reports.db import (
    SQLiteFileBinding,
    _is_transient_sqlite_error,
    selected_reports_worker_options,
    sqlite_query_only_connection_scope,
    sqlite_readonly_connection_scope,
    sqlite_selected_reports_connection_scope,
)
from metroliza.tabular.tabular_analytics_service import cleanup_tabular_load_result
from metroliza.ui import detached_threads
from metroliza.ui.ui_foundation import (
    workflow_action,
    apply_metroliza_theme,
    configure_accessibility,
    configure_dialog_button_roles,
    configure_window_size,
    path_field,
    section_label,
    set_status_variant,
    status_chip,
    update_path_field,
)
from metroliza.ui.worker_progress_dialog import (
    create_delayed_worker_progress_dialog,
    dismiss_worker_progress_dialog,
)

_NATIVE_ANALYTICS_DIALOG = IndustrialAnalyticsDialog

OZNAK_CHECKING_TEXT = "Oznak connector: checking..."
ANALYTICS_LOADING_TEXT = "Loading industrial cache for CSV Summary..."
ANALYTICS_LOAD_CANCELED_TEXT = "Loading the industrial cache for CSV Summary was canceled."
# Compatibility constant; cancellation no longer joins on the GUI thread.
BACKGROUND_STOP_WAIT_MS = 2000
_CACHE_LOAD_ATTEMPTS = 3


def _format_oznak_status(status) -> str:
    """Return the Oznak connector status line for an adapter status."""

    if not status.available:
        return f"Unavailable ({status.error})"
    version = status.version or "unknown version"
    fetch_state = "fetch ready" if status.fetch_available else "fetch unavailable"
    contract_state = "contracts ready" if status.contracts_available else "contracts incomplete"
    sql_state = "SQL ready" if status.raw_sql_available else "SQL unavailable"
    return f"{version}, {contract_state}, {fetch_state}, {sql_state}"


class _OznakStatusThread(QThread):
    """Check the Oznak adapter off the GUI thread; importing the package is slow."""

    status_text_ready = pyqtSignal(str)

    def release(self) -> None:
        """Drop the registry reference once the thread has finished."""
        detached_threads.discard(self)

    def run(self) -> None:
        try:
            text = _format_oznak_status(get_oznak_adapter_status())
        except Exception as exc:
            text = f"Unavailable ({exc})"
        if vars(self).get("_defer_delivery", False):
            self._pending_status = text
        else:
            self.status_text_ready.emit(text)


class _AnalyticsCacheLoadThread(QThread):
    """Build the CSV Summary tabular view of the industrial cache off the GUI thread."""

    loaded = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(self, *, request_id: int, db_file: str, source_profile_ids):
        super().__init__()
        self.request_id = request_id
        self.db_file = db_file
        self.source_profile_ids = source_profile_ids

    def release(self) -> None:
        """Drop the registry reference once the thread has finished."""
        detached_threads.discard(self)

    def _load(self):
        # The load opens its own SQLite connections. Transient lock errors are retried like
        # execute_with_retry does; a failed attempt rolled its transaction back.
        for attempt in range(_CACHE_LOAD_ATTEMPTS):
            try:
                return load_industrial_cache_tabular_result(
                    self.db_file,
                    source_profile_ids=self.source_profile_ids,
                    cancel_check=self.isInterruptionRequested,
                )
            except sqlite3.OperationalError as exc:
                if (
                    attempt >= _CACHE_LOAD_ATTEMPTS - 1
                    or self.isInterruptionRequested()
                    or not _is_transient_sqlite_error(exc)
                ):
                    raise
                QThread.msleep(100 * (attempt + 1))
        raise RuntimeError("unreachable")  # pragma: no cover

    def run(self) -> None:
        try:
            result = self._load()
        except IndustrialCacheLoadCanceled:
            return
        except Exception as exc:
            if not self.isInterruptionRequested():
                if vars(self).get("_defer_delivery", False):
                    self._pending_error = exc
                else:
                    self.failed.emit(self.request_id, exc)
            return
        if vars(self).get("_defer_delivery", False):
            self._pending_result = result
            return
        if self.isInterruptionRequested():
            # Nobody owns the result any more: drop its view from the cache.
            try:
                cleanup_tabular_load_result(result)
            except Exception:
                pass
            return
        self.loaded.emit(self.request_id, result)


def _release_background_thread(thread_ref, owner_ref) -> None:
    thread = thread_ref()
    if thread is not None:
        try:
            result = vars(thread).pop("_pending_result", None)
            if result is not None:
                cleanup_tabular_load_result(result)
        finally:
            owner = owner_ref()
            if owner is not None and not sip.isdeleted(owner):
                owner._cache_holding_threads = [held for held in owner._cache_holding_threads if held is not thread]
            thread.deleteLater()


def _deliver_background_thread(owner, thread) -> None:
    if sip.isdeleted(owner):
        return
    if type(thread) is _OznakStatusThread:
        text = vars(thread).pop("_pending_status", None)
        if owner._oznak_status_thread is thread and text is not None:
            owner._on_oznak_status_ready(text)
        return
    error = vars(thread).pop("_pending_error", None)
    has_result = "_pending_result" in vars(thread)
    result = vars(thread).pop("_pending_result", None)
    if error is not None:
        owner._on_analytics_cache_failed(thread.request_id, error)
    elif has_result:
        owner._on_analytics_cache_loaded(thread.request_id, result)


def _register_background_thread(thread, owner) -> bool:
    native = type(thread) in (_OznakStatusThread, _AnalyticsCacheLoadThread)
    if native:
        thread._defer_delivery = True
        detached_threads.register(thread, defer_quit=True, owner=owner,
                                  on_finished=_deliver_background_thread)
        detached_threads.run_when_finished(
            (thread,), partial(_release_background_thread, weakref.ref(thread), weakref.ref(owner)))
    else:
        detached_threads.register(thread)
        thread.finished.connect(thread.release)
    return native


def _process_utc(value):
    if not value:
        return None
    try:
        return canonical_utc_timestamp(value)
    except (ValueError, OverflowError):
        return None


class IndustrialDataDialog(QDialog):
    """Show industrial-data status and launch source, sync, and export dialogs."""

    def __init__(self, parent=None, db_file: str | None = None, *, source_binding=None):
        super().__init__(parent)
        self.report_db_file = db_file
        self.database_change_allowed = None
        self._workspace_db_file = db_file
        self._cache_file_binding = source_binding
        self._cache_status_available = False
        self.cache_target: IndustrialCacheTarget = (
            existing_metroliza_cache_target(db_file)
            if db_file
            else create_temporary_industrial_cache_target()
        )
        self.db_file = self.cache_target.cache_db_file
        self.config_path = default_industrial_source_config_path()
        self.link_refresh_thread = None
        self._analytics_load_thread: _AnalyticsCacheLoadThread | None = None
        self._cache_holding_threads: list[_AnalyticsCacheLoadThread] = []
        self._analytics_load_request_id = 0
        self._analytics_load_context: tuple[int | None, str] | None = None
        self._analytics_progress_dialog = None
        self._oznak_status_thread: _OznakStatusThread | None = None
        self._oznak_status_text: str | None = None
        self.source_window = None
        self.sync_window = None
        self.export_window = None
        self.analytics_window = None
        self.linking_window = None
        self.sync_filter_state = IndustrialFilterState()
        self.export_filter_state = IndustrialFilterState()
        self.grouping_state = IndustrialGroupingState()
        self.include_plots = True

        self.setWindowTitle("Industrial Data")
        configure_window_size(self, minimum=(680, 420), initial=(900, 620), screen_margin=20)

        self.database_field = path_field(
            self._storage_field_text(),
            empty_text="Temporary industrial cache",
        )
        self.status_label = status_chip(
            "Fetch rows to cache, then open CSV Summary.",
            "neutral",
        )
        self.storage_lifecycle_label = status_chip(
            "Temporary storage is disposable until it is saved.",
            "warning",
        )
        self.workflow_steps_label = section_label(
            "1  Source   ·   2  Test access   ·   3  Fetch cache   ·   4  Analyze"
        )
        self.next_action_label = status_chip("Checking local source and cache state…", "neutral")
        self.oznak_label = status_chip(OZNAK_CHECKING_TEXT, "neutral")
        self.workflow_label = status_chip(
            "Source -> Access -> Cache -> CSV Summary: checking...",
            "neutral",
        )
        self.sync_summary_label = status_chip("Last sync/cache outcome: not checked", "neutral")
        self.cache_label = status_chip("Local industrial cache: not checked", "neutral")
        self.analysis_cache_scope = status_chip("", "neutral")
        self.analysis_cache_scope.setWordWrap(True)
        self.analysis_cache_scope.hide()
        self._analysis_cache_details = {}

        self.sources_label = status_chip("Production sources: none", "neutral")
        self.sync_filter_label = status_chip(self.sync_filter_state.summary(), "warning")
        self.export_filter_label = status_chip(self.export_filter_state.summary(), "neutral")
        self.grouping_label = status_chip(self.grouping_state.summary(), "neutral")
        self.export_options_label = status_chip("Export plots: included", "neutral")
        self.analytics_status_label = status_chip("CSV Summary needs cached production rows.", "neutral")
        self.analysis_source_combo = QComboBox()
        self.analysis_source_combo.setToolTip(
            "Choose which cached production source rows are opened in CSV Summary."
        )

        self.use_temp_button = QPushButton("Temp")
        self.select_database_button = QPushButton("Open...")
        self.create_database_button = QPushButton("Save cache as...")
        self.sources_button = QPushButton("Configure sources")
        self.sync_button = QPushButton("Fetch to cache")
        self.links_button = QPushButton("Production links...")
        self.export_button = QPushButton("Export workbook")
        self.analyze_button = QPushButton("Analyze cache")
        self.initialize_button = QPushButton("Initialize cache")
        self.diagnostics_button = QPushButton("Diagnostics...")
        self.diagnostics_menu = QMenu(self)
        self.initialize_cache_action = self.diagnostics_menu.addAction("Initialize cache")
        self.connector_details_action = self.diagnostics_menu.addAction("Show connector details")
        self.connector_details_action.setCheckable(True)
        self.connector_details_action.toggled.connect(self._show_connector_details)
        self.diagnostics_button.setMenu(self.diagnostics_menu)
        self.refresh_links_button = QPushButton("Refresh links")
        self.close_button = QPushButton("Close")
        self.sync_button.setToolTip(
            "Fetch rows from the selected production source into the active local industrial cache."
        )
        self.export_button.setToolTip(
            "Create an industrial workbook from cached rows in the active local industrial cache."
        )
        self.analyze_button.setToolTip(
            "Open cached industrial rows in the shared CSV Summary workflow."
        )
        self.create_database_button.setToolTip(
            "Save the active temporary cache, or create a durable industrial cache database."
        )

        self.use_temp_button.clicked.connect(self.use_temporary_cache)
        self.select_database_button.clicked.connect(self.select_database_file)
        self.create_database_button.clicked.connect(self.create_database_file)
        self.sources_button.clicked.connect(self.open_sources_dialog)
        self.sync_button.clicked.connect(self.open_sync_dialog)
        self.links_button.clicked.connect(self.open_links_dialog)
        self.export_button.clicked.connect(self.open_export_dialog)
        self.analyze_button.clicked.connect(self.open_analytics_dialog)
        self.analysis_source_combo.currentIndexChanged.connect(self._show_analysis_cache_scope)
        self.initialize_button.clicked.connect(self.initialize_cache)
        self.initialize_cache_action.triggered.connect(self.initialize_cache)
        self.refresh_links_button.clicked.connect(self.refresh_links)
        self.close_button.clicked.connect(self.reject)

        self._build_layout()
        self._configure_accessibility()
        self.command_actions = [bind_button(self, button, sequence) for button, sequence in (
            (self.sources_button, "Ctrl+D"), (self.sync_button, "Ctrl+R"),
            (self.analyze_button, "Ctrl+S"), (self.export_button, "Ctrl+E"),
            (self.close_button, "Ctrl+W"),
        )]
        self.refresh_status()
        apply_metroliza_theme(self)
        self._preserve_status_label_heights()

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        attach_help_menu_to_layout(layout, self, [("Industrial Data manual", "industrial_data")])
        self.cache_context_label = section_label("Industrial Data")
        self.cache_context_label.setAccessibleName("Industrial Data cache")
        layout.addWidget(self.cache_context_label)
        layout.addWidget(self.next_action_label)

        # The lifecycle/status rows remain persistent operator context.  Keep
        # their full label heights in a scrollable content surface so the
        # launcher stays reachable on compact working areas without clipping
        # text or replacing information with transient messages.
        self.content_scroll = QScrollArea(self)
        self.content_scroll.setWidgetResizable(True)
        content = QWidget(self.content_scroll)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)

        row = 0
        grid.addWidget(section_label("Storage"), row, 0)
        grid.addWidget(self.database_field, row, 1)
        storage_actions = QHBoxLayout()
        storage_actions.setContentsMargins(0, 0, 0, 0)
        storage_actions.setSpacing(6)
        storage_actions.addWidget(self.select_database_button)
        storage_actions.addWidget(self.create_database_button)
        grid.addLayout(storage_actions, row, 2)

        row += 1
        grid.addWidget(self.storage_lifecycle_label, row, 0, 1, 3)

        row += 1
        grid.addWidget(self.workflow_steps_label, row, 0, 1, 3)

        row += 1
        self.connector_details = QWidget()
        connector_layout = QVBoxLayout(self.connector_details)
        connector_layout.setContentsMargins(0, 0, 0, 0)
        connector_layout.addWidget(section_label("Connector diagnostics"))
        connector_layout.addWidget(self.oznak_label)
        grid.addWidget(self.connector_details, row, 0, 1, 3)
        self.connector_details.hide()

        row += 1
        grid.addWidget(section_label("Workflow"), row, 0)
        grid.addWidget(self.workflow_label, row, 1, 1, 2)

        row += 1
        grid.addWidget(section_label("Last cache outcome"), row, 0)
        grid.addWidget(self.sync_summary_label, row, 1, 1, 2)

        row += 1
        grid.addWidget(section_label("Local industrial cache"), row, 0)
        grid.addWidget(self.cache_label, row, 1, 1, 2)

        row += 1
        grid.addWidget(section_label("Production sources"), row, 0)
        grid.addWidget(self.sources_label, row, 1)

        row += 1
        grid.addWidget(section_label("Fetch scope"), row, 0)
        grid.addWidget(self.sync_filter_label, row, 1)

        row += 1
        grid.addWidget(section_label("Workbook filter"), row, 0)
        grid.addWidget(self.export_filter_label, row, 1)

        row += 1
        analytics_row = QHBoxLayout()
        analytics_row.setContentsMargins(0, 0, 0, 0)
        analytics_row.setSpacing(8)
        analytics_row.addWidget(self.analytics_status_label, 1)
        analytics_row.addWidget(self.analysis_source_combo)
        grid.addWidget(section_label("CSV Summary cache"), row, 0)
        grid.addLayout(analytics_row, row, 1)

        row += 1
        grid.addWidget(self.analysis_cache_scope, row, 1, 1, 2)

        row += 1
        grid.addWidget(section_label("Workbook groups"), row, 0)
        grid.addWidget(self.grouping_label, row, 1, 1, 2)

        row += 1
        grid.addWidget(section_label("Workbook options"), row, 0)
        grid.addWidget(self.export_options_label, row, 1, 1, 2)

        row += 1
        grid.addWidget(self.status_label, row, 0, 1, 3)
        self._persistent_status_labels = (
            self.storage_lifecycle_label,
            self.oznak_label,
            self.workflow_label,
            self.sync_summary_label,
            self.cache_label,
            self.sources_label,
            self.sync_filter_label,
            self.export_filter_label,
            self.grouping_label,
            self.export_options_label,
            self.analytics_status_label,
            self.status_label,
        )
        content_layout.addLayout(grid)
        self.content_scroll.setWidget(content)
        layout.addWidget(self.content_scroll, 1)

        workflow_actions = QGridLayout()
        for index, button in enumerate((self.sources_button, self.sync_button,
                                        self.analyze_button, self.export_button)):
            workflow_actions.addWidget(button, index // 2, index % 2)
        layout.addLayout(workflow_actions)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self.use_temp_button)
        actions.addWidget(self.initialize_button)
        self.initialize_button.hide()
        actions.addWidget(self.diagnostics_button)
        actions.addWidget(self.refresh_links_button)
        actions.addWidget(self.links_button)
        actions.addStretch(1)
        actions.addWidget(workflow_action(self.close_button, "close"))
        layout.addLayout(actions)

    def _show_connector_details(self, visible):
        self.connector_details.setVisible(visible)
        self._preserve_status_label_heights()
        if visible:
            self.content_scroll.ensureWidgetVisible(self.connector_details)

    def _present_next_action(self, message, *, variant="neutral"):
        self.next_action_label.setText(message)
        set_status_variant(self.next_action_label, variant)

    def _preserve_status_label_heights(self) -> None:
        """Let the scroll surface preserve themed status-label text heights."""

        for status_label in self._persistent_status_labels:
            status_label.setMinimumHeight(status_label.sizeHint().height())
        content = self.content_scroll.widget()
        content.setMinimumHeight(content.layout().sizeHint().height())

    def update_db_file(self, db_file: str | None) -> bool:
        """Point an already-open dialog at the current main-window database."""

        if db_file == self._workspace_db_file:
            return True
        target = self.prepare_workspace_database_change(db_file)
        if target is None:
            return False
        self.adopt_workspace_database_change(target, db_file)
        return True

    def prepare_workspace_database_change(self, db_file):
        """Resolve warnings and temporary data before adopting a workspace database."""
        target = (existing_metroliza_cache_target(db_file) if db_file
                  else create_temporary_industrial_cache_target())
        return target if self._can_set_cache_target(target, guard_workspace=True) else None

    def adopt_workspace_database_change(self, target, db_file, *, source_binding=None):
        """Apply a database change after the workspace accepts the file."""
        self._adopt_cache_target(target, source_binding=source_binding)
        self._workspace_db_file = db_file
        self.refresh_status()

    def discard_prepared_workspace_database(self, target):
        """Release any unused temporary target created while preparing the change."""
        if target != self.cache_target:
            cleanup_temporary_industrial_cache(target)

    def _set_cache_target(self, target: IndustrialCacheTarget, *, guard_workspace: bool = False) -> bool:
        if not self._can_set_cache_target(target, guard_workspace=guard_workspace):
            return False
        self._adopt_cache_target(target)
        return True

    def _can_set_cache_target(self, target: IndustrialCacheTarget, *, guard_workspace: bool) -> bool:
        previous = getattr(self, "cache_target", None)
        if guard_workspace and self.database_change_allowed is not None and not self.database_change_allowed():
            if previous is None or previous.cache_db_file != target.cache_db_file:
                cleanup_temporary_industrial_cache(target)
            return False
        if previous is not None and previous != target and self._background_work_owns_context():
            if previous.cache_db_file != target.cache_db_file:
                cleanup_temporary_industrial_cache(target)
            self._show_link_refresh_context_guard()
            return False
        if previous is not None and previous.cache_db_file != target.cache_db_file:
            if not self._resolve_temporary_cache_before_discard(
                previous,
                additional_forbidden=(target.cache_db_file,),
            ):
                cleanup_temporary_industrial_cache(target)
                return False
            if guard_workspace and self.database_change_allowed is not None and not self.database_change_allowed():
                cleanup_temporary_industrial_cache(target)
                return False
            if previous is not self.cache_target:
                cleanup_temporary_industrial_cache(target)
                return False
        return True

    def _adopt_cache_target(self, target: IndustrialCacheTarget, *, source_binding=None) -> None:
        previous = getattr(self, "cache_target", None)
        if previous is not None and previous.cache_db_file != target.cache_db_file:
            self._cleanup_temporary_cache(previous)
        self.cache_target = target
        self._cache_file_binding = source_binding
        self._cache_status_available = False
        self.db_file = target.cache_db_file
        self.report_db_file = target.report_db_file

    def _storage_field_text(self) -> str:
        target = getattr(self, "cache_target", None)
        if target is None:
            return ""
        if target.is_temporary:
            return f"{target.storage_label}: {target.cache_db_file}"
        return target.cache_db_file

    def use_temporary_cache(self) -> None:
        """Switch industrial caching to a disposable session SQLite file."""

        if self._background_work_owns_context():
            self._show_link_refresh_context_guard()
            return
        if self._set_cache_target(create_temporary_industrial_cache_target()):
            self.refresh_status()

    def select_database_file(self) -> None:
        """Select an existing Metroliza database used for cache and links."""

        if self.database_change_allowed is not None and not self.database_change_allowed():
            return
        if self._background_work_owns_context():
            self._show_link_refresh_context_guard()
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Open Metroliza database for industrial cache",
            str(self.report_db_file or self.db_file or ""),
            "SQLite database (*.db *.sqlite *.sqlite3);;All files (*)",
        )
        if not filename:
            return

        parent = self.parent()
        workspace_picker = getattr(parent, "select_industrial_report_database", None)
        if callable(workspace_picker):
            workspace_picker(self, filename)
            return

        self._select_local_report_database(parent, filename)

    def _select_local_report_database(self, parent, filename):
        from metroliza.reports.report_schema import check_report_schema_version

        try:
            binding = SQLiteFileBinding.capture(filename)
            if binding.identity is not None:
                with sqlite_readonly_connection_scope(filename, resolve_path=False) as reader:
                    check_report_schema_version(reader, opening=True)
                binding.require(filename)
            target = self.prepare_workspace_database_change(filename)
            if target is None:
                return
            binding.require(filename)
            set_database = getattr(parent, "set_db_file", None)
            if callable(set_database) and set_database(filename) is False:
                return
            binding.require(filename)
        except (OSError, ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        self.adopt_workspace_database_change(
            target, filename, source_binding=binding,
        )

    def create_database_file(self) -> None:
        """Create durable storage, preserving any populated temporary cache."""

        if self._background_work_owns_context():
            self._show_link_refresh_context_guard()
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Save industrial cache database",
            str(self.report_db_file or self.db_file or "industrial_cache.db"),
            "SQLite database (*.db *.sqlite *.sqlite3);;All files (*)",
        )
        if not filename:
            return
        destination = resolve_industrial_cache_destination(filename)
        previous = self.cache_target
        generated_target = None
        try:
            if previous.is_temporary:
                source_target = previous
            else:
                generated_target = create_temporary_industrial_cache_target()
                IndustrialDataRepository(generated_target.cache_db_file).ensure_schema()
                source_target = generated_target
            target = persist_temporary_industrial_cache(
                source_target,
                destination,
                forbidden_destinations=self._forbidden_cache_destinations(),
            )
        except Exception as exc:
            QMessageBox.warning(self, self.windowTitle(), f"Could not save cache: {exc}")
            return
        finally:
            cleanup_temporary_industrial_cache(generated_target)
        self._cleanup_temporary_cache(previous)
        self.cache_target = target
        self._cache_file_binding = None
        self.db_file = target.cache_db_file
        self.report_db_file = target.report_db_file
        self.refresh_status()

    def _resolve_temporary_cache_before_discard(
        self,
        target: IndustrialCacheTarget | None,
        *,
        additional_forbidden: tuple[str, ...] = (),
    ) -> bool:
        counts = self._temporary_cache_lifecycle_counts(target)
        if not any(counts.values()):
            return True
        choice = QMessageBox.question(
            self,
            "Temporary industrial data",
            f"This temporary cache contains {_temporary_cache_contents_summary(counts)}. "
            "Save it before removing the temporary files?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Discard:
            return True

        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Save temporary industrial cache",
            "industrial_cache.db",
            "SQLite database (*.db *.sqlite *.sqlite3);;All files (*)",
        )
        if not filename:
            return False
        destination = resolve_industrial_cache_destination(filename)
        try:
            persist_temporary_industrial_cache(
                target,
                destination,
                forbidden_destinations=self._forbidden_cache_destinations(
                    *additional_forbidden
                ),
            )
        except Exception as exc:
            QMessageBox.warning(self, self.windowTitle(), f"Could not save cache: {exc}")
            return False
        return True

    def _forbidden_cache_destinations(self, *additional: str) -> tuple[str, ...]:
        active_target = getattr(self, "cache_target", None)
        destinations = {
            str(candidate)
            for candidate in (
                self._workspace_db_file,
                active_target.cache_db_file if active_target is not None else None,
                *additional,
            )
            if str(candidate or "").strip()
        }
        return tuple(sorted(destinations))

    def _temporary_cache_lifecycle_counts(
        self,
        target: IndustrialCacheTarget | None,
    ) -> dict[str, int]:
        """Count disposable rows, excluding exact copies of durable YAML profiles."""

        if target is None or not target.is_temporary:
            return {}
        try:
            counts = disposable_cache_counts(target.cache_db_file)
        except Exception:
            # An unreadable cache may still contain recoverable operator data.
            # Force an explicit retention decision instead of crashing shutdown.
            return {"unreadable_industrial_cache": 1}
        if not counts.get("industrial_source_profiles"):
            return counts
        try:
            configured_signatures = {
                source_profile_configuration_signature(profile)
                for profile in load_source_profiles_from_config(self.config_path)
            }
            stored_profiles = IndustrialDataRepository(
                target.cache_db_file
            ).list_source_profiles(include_disabled=True)
        except Exception:
            # If profile provenance cannot be proven, retain the conservative
            # prompt so user-authored temporary configuration is not discarded.
            return counts
        derived_profile_count = sum(
            source_profile_configuration_signature(profile) in configured_signatures
            for profile in stored_profiles
        )
        counts["industrial_source_profiles"] = max(
            0,
            counts["industrial_source_profiles"] - derived_profile_count,
        )
        return counts

    def _refresh_storage_lifecycle(self) -> None:
        if self.cache_target.is_temporary:
            counts = self._temporary_cache_lifecycle_counts(self.cache_target)
            if any(counts.values()):
                self.storage_lifecycle_label.setText(
                    f"Temporary storage · {_temporary_cache_contents_summary(counts)} will be "
                    "deleted when this window closes. Save cache as… to keep them."
                )
                set_status_variant(self.storage_lifecycle_label, "danger")
            else:
                self.storage_lifecycle_label.setText(
                    "Temporary storage · data will be deleted when this window closes."
                )
                set_status_variant(self.storage_lifecycle_label, "warning")
            self.create_database_button.setText("Save cache as...")
        else:
            self.storage_lifecycle_label.setText("Durable storage · cached data is retained.")
            set_status_variant(self.storage_lifecycle_label, "success")
            self.create_database_button.setText("Create...")

    def _refresh_filter_and_grouping_status(self) -> None:
        self.oznak_label.setText(self._oznak_status_text or OZNAK_CHECKING_TEXT)
        self._start_oznak_status_check()
        self.sync_filter_label.setText(self._sync_scope_summary())
        self.export_filter_label.setText(self.export_filter_state.summary())
        self.grouping_label.setText(self.grouping_state.summary())
        self.export_options_label.setText(
            "Export plots: included" if self.include_plots else "Export plots: disabled"
        )
        set_status_variant(
            self.sync_filter_label,
            "success" if self.sync_filter_state.is_applied else "neutral",
        )
        set_status_variant(
            self.export_filter_label,
            "success" if self.export_filter_state.is_applied else "neutral",
        )
        set_status_variant(
            self.grouping_label,
            "success" if self.grouping_state.is_applied else "neutral",
        )

    def _refresh_unavailable_cache_status(self) -> None:
        self.cache_label.setText("Local industrial cache: unavailable")
        self.sources_label.setText(self._format_config_source_status())
        self.workflow_label.setText(
            self._format_workflow_strip(
                source_text="configure source",
                access_text="check access",
                cache_text="cache unavailable",
                csv_text="waiting",
            )
        )
        self.sync_summary_label.setText("Last sync/cache outcome: cache diagnostics unavailable")
        set_status_variant(self.workflow_label, "warning")
        set_status_variant(self.sync_summary_label, "neutral")
        self.analytics_status_label.setText("Select or create a cache before opening CSV Summary.")
        self._populate_analysis_source_options(None, (), 0)
        set_status_variant(self.analytics_status_label, "warning")
        self._set_action_buttons_enabled(cache_available=False)
        self.status_label.setText("Configure production sources, then fetch rows into a local cache.")
        set_status_variant(self.status_label, "warning")
        self._configure_action_roles(self.sources_button)
        self._present_next_action("Source setup needed. Next: Configure sources [Ctrl+D].", variant="warning")

    def _load_cache_status(self, repository):
        entry_errors = []
        try:
            import_source_profiles_to_repository(self.config_path, repository, entry_errors=entry_errors)
            config_error = " ".join(entry_errors)
        except IndustrialSourceConfigError as exc:
            config_error = str(exc)
        counts = repository.summarize_counts()
        profiles = repository.list_source_profiles(include_disabled=True)
        latest_sync = repository.latest_sync_run()
        return counts, profiles, latest_sync, config_error

    def _show_cache_load_failure(self) -> None:
        self._cache_status_available = False
        self._set_action_buttons_enabled(cache_available=False)
        self.cache_label.setText("Local industrial cache: not initialized")
        self.cache_label.setToolTip(
            "The selected file could not be opened as a Metroliza SQLite cache."
        )
        self.sources_label.setText("Production sources: not loaded")
        self.workflow_label.setText(
            self._format_workflow_strip(
                source_text="unknown",
                access_text="not checked",
                cache_text="reselect cache",
                csv_text="waiting",
            )
        )
        self.sync_summary_label.setText("Last sync/cache outcome: cache diagnostics unavailable")
        set_status_variant(self.workflow_label, "warning")
        set_status_variant(self.sync_summary_label, "warning")
        self.status_label.setText("Open a readable cache or use Temp.")
        set_status_variant(self.status_label, "warning")
        self._configure_action_roles(self.select_database_button)
        self._present_next_action("Local cache unavailable. Next: Open a readable cache or use Temp.", variant="warning")


    def _refresh_loaded_cache_status(
        self,
        repository,
        counts,
        profiles,
        latest_sync,
        config_error: str,
    ) -> None:
        self.cache_label.setText(
            f"{self.cache_target.status_prefix}: "
            f"{counts.records} records, {counts.sync_runs} sync runs, {counts.link_candidates} links"
        )
        enabled_profiles = tuple(profile for profile in profiles if profile.is_enabled)
        self.sources_label.setText(f"{len(profiles)} production source(s) configured; {len(enabled_profiles)} enabled")
        self.workflow_label.setText(self._format_workflow_summary(len(profiles), counts.records, latest_sync))
        set_status_variant(
            self.workflow_label,
            self._workflow_status_variant(
                profiles_count=len(profiles),
                records=counts.records,
                latest_sync=latest_sync,
            ),
        )
        self.sync_summary_label.setText(self._format_latest_sync_summary(latest_sync))
        set_status_variant(self.sync_summary_label, self._sync_summary_variant(latest_sync))
        self._populate_analysis_source_options(repository, profiles, counts.records)
        if counts.records > 0:
            self.analytics_status_label.setText("CSV Summary ready from cached production rows.")
            set_status_variant(self.analytics_status_label, "success")
        else:
            self.analytics_status_label.setText("CSV Summary needs fetched rows in the local cache.")
            set_status_variant(self.analytics_status_label, "warning")
        if config_error:
            self.status_label.setText(config_error)
            set_status_variant(self.status_label, "warning")
        elif counts.records > 0:
            self.status_label.setText(
                "Industrial cache ready. Open CSV Summary to analyze cached production rows."
            )
            set_status_variant(self.status_label, "success")
        elif enabled_profiles:
            self.status_label.setText(
                "Industrial cache empty. Fetch selected production rows into the local cache before opening CSV Summary."
            )
            set_status_variant(self.status_label, "warning")
        else:
            self.status_label.setText(
                "Industrial cache empty. Configure and enable a production source before fetching rows."
            )
            set_status_variant(self.status_label, "warning")
        if counts.records > 0:
            self._configure_action_roles(self.analyze_button)
            remote = " Last fetch failed; cached rows are still usable." if latest_sync and latest_sync.status == "failed" else ""
            self._present_next_action(f"Cache ready: {counts.records:,} rows.{remote} Next: Analyze cache [Ctrl+S], or Export [Ctrl+E].",
                                      variant="warning" if remote else "success")
        elif enabled_profiles:
            self._configure_action_roles(self.sync_button)
            if latest_sync and latest_sync.status == "failed":
                self._present_next_action("Last fetch failed. Next: open Fetch [Ctrl+R], check credentials/source settings and Check access.", variant="warning")
            else:
                self._present_next_action("Local cache empty. Next: Fetch to cache [Ctrl+R]; Check access there before fetching.", variant="warning")
        else:
            self._configure_action_roles(self.sources_button)
            self._present_next_action("No enabled production source. Next: Configure sources [Ctrl+D].", variant="warning")

    @contextmanager
    def _cache_repository(self):
        with sqlite_selected_reports_connection_scope(self.db_file, self._cache_file_binding) as connection:
            if connection is None:
                yield IndustrialDataRepository(self.db_file)
            else:
                yield IndustrialDataRepository(self.db_file, connection=connection)

    def refresh_status(self) -> None:
        update_path_field(
            self.database_field,
            self._storage_field_text(),
            empty_text="Temporary industrial cache",
        )
        self.cache_context_label.setTextFormat(Qt.TextFormat.PlainText)
        self.cache_context_label.setText(f"Industrial Data · Cache: {Path(self.db_file or '').name or 'not selected'}")
        self.cache_context_label.setToolTip(self._storage_field_text())
        self.cache_context_label.setAccessibleDescription(self._storage_field_text())
        self._refresh_storage_lifecycle()
        self._refresh_filter_and_grouping_status()
        if not self.db_file:
            self._refresh_unavailable_cache_status()
            return
        try:
            with self._cache_repository() as repository:
                self._refresh_loaded_cache_status(repository, *self._load_cache_status(repository))
        except Exception:
            self._show_cache_load_failure()
            return
        self._cache_status_available = True
        self._set_action_buttons_enabled(cache_available=True)

    def _configure_action_roles(self, primary: QPushButton) -> None:
        workflow_actions = (
            self.sources_button,
            self.sync_button,
            self.export_button,
            self.analyze_button,
            self.initialize_button,
        )
        configure_dialog_button_roles(
            primary=primary,
            secondary=tuple(button for button in workflow_actions if button is not primary),
            quiet=tuple(button for button in (
                self.use_temp_button, self.select_database_button, self.create_database_button,
                self.diagnostics_button, self.refresh_links_button, self.links_button, self.close_button,
            ) if button is not primary),
        )

    @staticmethod
    def _format_oznak_status(status) -> str:
        return _format_oznak_status(status)

    def _start_oznak_status_check(self) -> None:
        """Compute the adapter status in a background thread, once per dialog."""

        if self._oznak_status_text is not None or self._oznak_status_thread is not None:
            return
        thread = _OznakStatusThread()
        self._oznak_status_thread = thread
        _register_background_thread(thread, self)
        thread.status_text_ready.connect(self._on_oznak_status_ready)
        thread.start()

    def _on_oznak_status_ready(self, text: str) -> None:
        self._oznak_status_thread = None
        self._oznak_status_text = text
        self.oznak_label.setText(text)
        # The status row keeps the height of its final text, as when the text was known at construction.
        self._preserve_status_label_heights()

    def _stop_oznak_status_check(self) -> None:
        thread = self._oznak_status_thread
        self._oznak_status_thread = None
        if thread is None:
            return
        try:
            thread.status_text_ready.disconnect(self._on_oznak_status_ready)
        except (TypeError, RuntimeError):
            pass
        thread.requestInterruption()

    @staticmethod
    def _format_workflow_strip(
        *,
        source_text: str,
        access_text: str,
        cache_text: str,
        csv_text: str,
    ) -> str:
        return (
            "Source -> Access -> Cache -> CSV Summary | "
            f"Source: {source_text} -> Access: {access_text} -> "
            f"Cache: {cache_text} -> CSV Summary: {csv_text}"
        )

    def _format_workflow_summary(
        self,
        profiles_count: int,
        records: int,
        latest_sync: IndustrialSyncRunSummary | None,
    ) -> str:
        source_text = f"{profiles_count} configured" if profiles_count else "setup needed"
        access_text = self._format_access_step(latest_sync)
        cache_text = self._format_cache_step(records)
        csv_text = "ready" if records > 0 else "waiting"
        return self._format_workflow_strip(
            source_text=source_text, access_text=access_text, cache_text=cache_text, csv_text=csv_text,
        ) + "\nAccess history describes the last fetch, not a live connection check."

    @staticmethod
    def _format_access_step(latest_sync: IndustrialSyncRunSummary | None) -> str:
        if latest_sync is None:
            return "not checked"
        status = latest_sync.status.replace("_", " ")
        if latest_sync.status == "succeeded":
            return "last passed"
        if latest_sync.status == "completed_with_warnings":
            return "warnings"
        return status

    @staticmethod
    def _format_cache_step(records: int) -> str:
        if records == 1:
            return "1 row"
        if records > 1:
            return f"{records:,} rows"
        return "empty"

    def _format_latest_sync_summary(self, latest_sync: IndustrialSyncRunSummary | None) -> str:
        if latest_sync is None:
            return "Last sync/cache outcome: no sync recorded"
        finished_text = latest_sync.finished_at or latest_sync.started_at
        status_text = latest_sync.status.replace("_", " ")
        row_text = "1 row" if latest_sync.row_count == 1 else f"{latest_sync.row_count:,} rows"
        summary = (
            "Last sync/cache outcome: "
            f"{latest_sync.profile_name} {status_text}, {row_text}, {finished_text}"
        )
        detail = self._sync_diagnostic_detail(latest_sync)
        if detail:
            summary = f"{summary} - {detail}"
        return summary

    @staticmethod
    def _sync_diagnostic_detail(latest_sync: IndustrialSyncRunSummary) -> str:
        if latest_sync.error_summary:
            return redact_sensitive_text(latest_sync.error_summary, max_len=180)
        diagnostics = latest_sync.diagnostics
        for key in ("errors", "warnings"):
            value = diagnostics.get(key)
            if isinstance(value, str):
                return redact_sensitive_text(value, max_len=180)
            if isinstance(value, (list, tuple)):
                for item in value:
                    detail = redact_sensitive_text(item, max_len=180)
                    if detail:
                        return detail
        return ""

    @staticmethod
    def _workflow_status_variant(
        *,
        profiles_count: int,
        records: int,
        latest_sync: IndustrialSyncRunSummary | None,
    ) -> str:
        if latest_sync is not None and latest_sync.status == "failed":
            return "danger"
        if profiles_count > 0 and records > 0:
            return "success"
        return "warning"

    @staticmethod
    def _sync_summary_variant(latest_sync: IndustrialSyncRunSummary | None) -> str:
        if latest_sync is None:
            return "neutral"
        if latest_sync.status == "failed":
            return "danger"
        if latest_sync.status in {"cancelled", "completed_with_warnings"}:
            return "warning"
        if latest_sync.status == "succeeded":
            return "success"
        return "neutral"

    def initialize_cache(self) -> None:
        if not self.db_file:
            self.refresh_status()
            return
        try:
            with self._cache_repository() as repository:
                repository.ensure_schema()
        except Exception as exc:
            QMessageBox.warning(self, "Industrial Data", f"Could not initialize cache: {exc}")
            self.refresh_status()
            return
        self.status_label.setText("Local industrial cache initialized.")
        set_status_variant(self.status_label, "success")
        self.refresh_status()

    def _source_binding_options(self):
        binding = self._cache_file_binding
        return {"source_binding": binding} if binding is not None else {}

    def open_sources_dialog(self) -> None:
        if self.db_file and not self._cache_status_available:
            return
        _bugreport_recorder.record(BugReportAction.INDUSTRIAL_SOURCES_OPENED)
        self.source_window = IndustrialSourceProfilesDialog(
            self,
            db_file=self.db_file,
            config_path=self.config_path,
            **self._source_binding_options(),
        )
        self.source_window.exec()
        self.config_path = self.source_window.config_path
        self.refresh_status()

    def on_industrial_source_config_changed(self, config_path) -> None:
        """Adopt the modal editor's chosen file before any in-modal refresh or handoff."""
        self.config_path = config_path

    def open_sync_dialog(self) -> None:
        self.sync_window = IndustrialSyncDialog(
            self,
            db_file=self.db_file,
            report_db_file=self.report_db_file,
            config_path=self.config_path,
            access_only=False,
            filter_state=self.sync_filter_state,
            **self._source_binding_options(),
        )
        self.sync_window.exec()
        self.config_path = getattr(self.sync_window, "config_path", self.config_path)
        self.refresh_status()

    def open_export_dialog(self) -> None:
        self.export_window = IndustrialExportDialog(
            self,
            db_file=self.db_file,
            report_db_file=self.report_db_file,
            filter_state=self.export_filter_state,
            grouping_state=self.grouping_state,
            include_plots=self.include_plots,
            config_path=self.config_path,
            **self._source_binding_options(),
        )
        self.export_window.exec()
        self.refresh_status()

    def open_analytics_dialog(self) -> None:
        if self._analytics_load_thread is not None:
            return
        source_profile_id = self.analysis_source_combo.currentData()
        source_profile_ids = (int(source_profile_id),) if source_profile_id is not None else None
        source_label = self.analysis_source_combo.currentText().strip()
        source_suffix = f" ({source_label})" if source_label and source_profile_id is not None else ""
        self._analytics_load_request_id += 1
        self._analytics_load_context = (source_profile_id, source_suffix)
        self._analytics_progress_dialog, _label, progress_bar, _gif = create_delayed_worker_progress_dialog(
            self,
            window_title=ANALYTICS_LOADING_TEXT,
            initial_status_text=f"{ANALYTICS_LOADING_TEXT}\nPreparing the cached rows\nETA --",
            on_cancel=self._cancel_analytics_load,
        )
        progress_bar.setRange(0, 0)
        thread = _AnalyticsCacheLoadThread(
            request_id=self._analytics_load_request_id,
            db_file=self.db_file,
            source_profile_ids=source_profile_ids,
        )
        self._analytics_load_thread = thread
        _register_background_thread(thread, self)
        self._cache_holding_threads.append(thread)
        thread.loaded.connect(self._on_analytics_cache_loaded)
        thread.failed.connect(self._on_analytics_cache_failed)
        self._set_action_buttons_enabled(cache_available=bool(self.db_file))
        thread.start()
        self._analytics_progress_dialog.show()

    def is_loading_analytics_cache(self) -> bool:
        """Return True while the CSV Summary view of the cache is being built in the background."""

        return self._analytics_load_thread is not None

    def _dismiss_analytics_progress_dialog(self) -> None:
        progress_dialog = self._analytics_progress_dialog
        self._analytics_progress_dialog = None
        if progress_dialog is not None:
            dismiss_worker_progress_dialog(progress_dialog)
            progress_dialog.deleteLater()

    def _stop_analytics_load(self) -> None:
        """Invalidate delivery and interrupt the load, retaining its native owner."""

        self._analytics_load_request_id += 1
        self._dismiss_analytics_progress_dialog()
        thread = self._analytics_load_thread
        self._analytics_load_thread = None
        self._analytics_load_context = None
        if thread is None:
            return
        for signal, slot in (
            (thread.loaded, self._on_analytics_cache_loaded),
            (thread.failed, self._on_analytics_cache_failed),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        thread.requestInterruption()
        if thread not in self._cache_holding_threads:
            self._cache_holding_threads.append(thread)

    def _cleanup_temporary_cache(self, target: IndustrialCacheTarget | None) -> None:
        """Remove a temporary cache once no detached loader can still hold the file open."""

        holding = [thread for thread in self._cache_holding_threads if detached_threads.is_registered(thread)]
        self._cache_holding_threads = holding
        if not holding:
            cleanup_temporary_industrial_cache(target)
            return
        detached_threads.run_when_finished(holding, lambda: cleanup_temporary_industrial_cache(target))

    def _cancel_analytics_load(self) -> None:
        self._stop_analytics_load()
        self._set_action_buttons_enabled(cache_available=bool(self.db_file))
        self.status_label.setText(ANALYTICS_LOAD_CANCELED_TEXT)
        set_status_variant(self.status_label, "neutral")

    def _finish_analytics_load(self):
        """Release the load state after a result; return the context captured at the click."""

        context = self._analytics_load_context
        self._analytics_load_thread = None
        self._analytics_load_context = None
        self._dismiss_analytics_progress_dialog()
        self._set_action_buttons_enabled(cache_available=bool(self.db_file))
        return context

    def _on_analytics_cache_failed(self, request_id, exc) -> None:
        if request_id != self._analytics_load_request_id or self._analytics_load_thread is None:
            return
        self._finish_analytics_load()
        QMessageBox.warning(self, self.windowTitle(), f"Could not load industrial cache: {exc}")

    def _on_analytics_cache_loaded(self, request_id, loaded) -> None:
        if request_id != self._analytics_load_request_id or self._analytics_load_thread is None:
            cleanup_tabular_load_result(loaded)
            return
        _source_profile_id, source_suffix = self._finish_analytics_load()
        if int(getattr(loaded, "row_count", 0) or 0) <= 0:
            QMessageBox.warning(
                self,
                self.windowTitle(),
                "Fetch industrial data into the local cache before creating CSV Summary analytics.",
            )
            return
        self.analytics_window = IndustrialAnalyticsDialog(
            self,
            db_file=self.db_file,
            source_kind="tabular_file",
            tabular_load_result=loaded,
            input_file=self.db_file,
            source_label_override=(
                f"Industrial cache for CSV Summary{source_suffix}: {int(loaded.row_count or 0):,} rows"
            ),
            presentation_mode="industrial_cache",
        )
        analytics_window = self.analytics_window
        connect_history = getattr(self.parent(), "_connect_analysis_history", None)
        if connect_history is not None:
            connect_history(analytics_window)
        analytics_window.exec()
        # A custom dialog retains its old lifetime contract. For the native dialog,
        # modal return plus cleared worker references proves its callbacks/waits have
        # settled. A programmatic accept with pending work keeps the original owner.
        if (type(analytics_window) is _NATIVE_ANALYTICS_DIALOG
                and not sip.isdeleted(analytics_window)
                and analytics_window.tabular_load_thread is None
                and analytics_window.analytics_thread is None):
            analytics_window._set_tabular_load_result(None)
            analytics_window.deleteLater()
            if not sip.isdeleted(self) and self.analytics_window is analytics_window:
                self.analytics_window = None
        if not sip.isdeleted(self):
            self.refresh_status()

    def open_links_dialog(self) -> None:
        if not self.report_db_file:
            QMessageBox.information(
                self,
                self.windowTitle(),
                "Report-to-production links need an open Metroliza report database.",
            )
            return
        self.linking_window = IndustrialLinkingDialog(
            self, db_file=self.report_db_file, **self._source_binding_options(),
        )
        self.linking_window.exec()
        self.refresh_status()

    def refresh_links(self) -> None:
        if not self.report_db_file:
            self.refresh_status()
            return
        if self._link_refresh_owns_context():
            self.status_label.setText("Report-to-production link refresh already running.")
            set_status_variant(self.status_label, "neutral")
            return

        self.status_label.setText("Refreshing report-to-production links...")
        set_status_variant(self.status_label, "neutral")
        self.link_refresh_thread = IndustrialLinkRefreshThread(
            self.report_db_file, **selected_reports_worker_options(self.report_db_file, self._cache_file_binding),
        )
        self.link_refresh_thread.summary_ready.connect(self.on_link_refresh_finished)
        self.link_refresh_thread.error_occurred.connect(self.on_link_refresh_error)
        self.link_refresh_thread.finished.connect(self.on_link_refresh_thread_stopped)
        self._set_action_buttons_enabled(cache_available=False)
        _bugreport_recorder.record(BugReportAction.INDUSTRIAL_LINKS_REFRESH_STARTED)
        self.link_refresh_thread.start()

    def on_link_refresh_finished(self, summary) -> None:
        _bugreport_recorder.record(BugReportAction.INDUSTRIAL_LINKS_REFRESH_FINISHED)
        self.refresh_status()
        self.status_label.setText(
            "Industrial links refreshed: "
            f"{summary.accepted_links} accepted, "
            f"{summary.ambiguous_reports} ambiguous, "
            f"{summary.unmatched_reports} unmatched"
        )
        set_status_variant(self.status_label, "success")

    def on_link_refresh_error(self, message: str) -> None:
        _bugreport_recorder.record(BugReportAction.INDUSTRIAL_LINKS_REFRESH_FAILED)
        QMessageBox.warning(self, "Industrial Data", f"Could not refresh links: {message}")
        self.refresh_status()

    def on_link_refresh_thread_stopped(self) -> None:
        self.link_refresh_thread = None
        self._set_action_buttons_enabled(cache_available=bool(self.db_file))

    def _background_work_owns_context(self) -> bool:
        """Return whether a worker still uses the report/cache context."""

        return self._link_refresh_owns_context() or self._analytics_load_thread is not None

    def _link_refresh_owns_context(self) -> bool:
        """Return whether a refresh worker still owns the report/cache context."""

        # Keep ownership until QThread.finished is handled.  summary_ready and
        # error_occurred can be delivered before the worker has fully stopped.
        return self.link_refresh_thread is not None

    def _show_link_refresh_context_guard(self) -> None:
        if not self._link_refresh_owns_context():
            self.status_label.setText(
                "Wait for the CSV Summary cache load to finish before changing storage."
            )
        else:
            self.status_label.setText(
                "Wait for report-to-production link refresh to finish before changing storage."
            )
        set_status_variant(self.status_label, "warning")

    def set_sync_filter_state(self, state: IndustrialFilterState) -> None:
        self.sync_filter_state = state
        self.refresh_status()

    def set_export_filter_state(self, state: IndustrialFilterState) -> None:
        self.export_filter_state = state
        self.refresh_status()

    def set_industrial_grouping_state(self, state: IndustrialGroupingState) -> None:
        self.grouping_state = state
        self.refresh_status()

    def set_include_plots_state(self, include_plots: bool) -> None:
        self.include_plots = bool(include_plots)
        self.refresh_status()

    def _sync_scope_summary(self) -> str:
        if self.sync_filter_state.is_applied:
            return self.sync_filter_state.summary()
        return "No reference filter; fetch uses the row limit by default"

    def _populate_analysis_source_options(
        self,
        repository: IndustrialDataRepository | None,
        profiles,
        total_records: int,
    ) -> None:
        current = self.analysis_source_combo.currentData()
        self._analysis_cache_details = {}
        self.analysis_source_combo.blockSignals(True)
        try:
            self.analysis_source_combo.clear()
            if repository is None:
                self.analysis_source_combo.addItem("Select cache storage", None)
                set_available(
                    self.analysis_source_combo, False,
                    "Select cache storage to choose an analysis source.",
                )
                return
            if total_records <= 0:
                self.analysis_source_combo.addItem("No cached rows", None)
                set_available(
                    self.analysis_source_combo, False,
                    "Fetch production rows into the local cache first.",
                )
                return
            self.analysis_source_combo.addItem(f"All sources ({int(total_records):,} rows)", None)
            self._analysis_cache_details = self._cached_scope_by_profile(repository)
            for profile in profiles:
                source_records = self._analysis_cache_details.get(profile.id, (0, None, None, None))[0]
                if source_records <= 0:
                    continue
                self.analysis_source_combo.addItem(
                    f"{profile.profile_name} ({int(source_records):,} rows)",
                    profile.id,
                )
            selected_index = self.analysis_source_combo.findData(current)
            if selected_index >= 0:
                self.analysis_source_combo.setCurrentIndex(selected_index)
            set_available(self.analysis_source_combo, True)
        finally:
            self.analysis_source_combo.blockSignals(False)
            self._show_analysis_cache_scope()

    def _show_analysis_cache_scope(self, _index=None):
        selected = self.analysis_source_combo.currentData()
        detail = self._analysis_cache_details.get(selected)
        self.analysis_cache_scope.setVisible(detail is not None)
        if detail is not None:
            rows, start, end, updated = detail
            date_range = f"{start} → {end}" if start and end else "unknown"
            update_time = updated or "unknown"
            self.analysis_cache_scope.setText(
                f"Local cache · {int(rows):,} rows · Process start → data through (UTC): {date_range}"
                f" · Last cache update (UTC): {update_time}",
            )

    @staticmethod
    def _cached_scope_by_profile(repository: IndustrialDataRepository) -> dict:
        """Inspect persisted cache rows, without asking a remote source."""

        try:
            with sqlite_query_only_connection_scope(str(repository.database)) as connection:
                connection.create_function("process_utc", 1, _process_utc, deterministic=True)
                rows = connection.execute(
                    """SELECT source_profile_id, COUNT(*), MIN(process_utc(process_timestamp)),
                              MAX(process_utc(process_timestamp)), MAX(updated_at)
                       FROM industrial_records GROUP BY source_profile_id"""
                ).fetchall()
        except Exception:
            return {}
        scoped = {int(profile_id): (count, start, end, updated) for profile_id, count, start, end, updated in rows}
        if rows:
            scoped[None] = (sum(row[1] for row in rows),
                            min((row[2] for row in rows if row[2]), default=None),
                            max((row[3] for row in rows if row[3]), default=None),
                            max((row[4] for row in rows if row[4]), default=None))
        return scoped

    def _format_config_source_status(self) -> str:
        try:
            profiles = load_source_profiles_from_config(self.config_path)
        except Exception as exc:
            return f"Config file issue: {exc}"
        if profiles:
            return f"{len(profiles)} production source(s) configured in file"
        return "Production source config file ready"

    def _has_configured_sources(self) -> bool:
        try:
            return bool(load_source_profiles_from_config(self.config_path))
        except Exception:
            return False

    def _set_action_buttons_enabled(self, *, cache_available: bool) -> None:
        refresh_active = self._background_work_owns_context()
        cache_reason = ("Wait for background cache work to finish." if refresh_active
                        else "Select a readable cache database or use temporary storage.")
        storage_change_enabled = not refresh_active
        cache_action_enabled = bool(cache_available and self._cache_status_available and not refresh_active)
        set_available(
            self.select_database_button, storage_change_enabled,
            "Wait for background cache work to finish.",
        )
        set_available(self.use_temp_button, storage_change_enabled, "Wait for background cache work to finish.")
        set_available(
            self.create_database_button, storage_change_enabled,
            "Wait for background cache work to finish.",
        )
        set_available(
            self.sources_button, storage_change_enabled and (self._cache_status_available or not self.db_file),
            cache_reason,
        )
        set_available(self.initialize_button, cache_action_enabled, cache_reason)
        set_available(self.initialize_cache_action, cache_action_enabled, cache_reason)
        set_available(self.diagnostics_button, cache_action_enabled, cache_reason)
        set_available(self.sync_button, cache_action_enabled, cache_reason)
        set_available(self.export_button, cache_action_enabled, cache_reason)
        set_available(self.analyze_button, cache_action_enabled, cache_reason)
        links_available = bool(cache_action_enabled and self.report_db_file)
        set_available(
            self.links_button, links_available,
            cache_reason if not cache_action_enabled else "Select a Reports database to link cached rows.",
        )
        set_available(
            self.refresh_links_button, links_available,
            cache_reason if not cache_action_enabled else "Select a Reports database to link cached rows.",
        )

    def _configure_accessibility(self) -> None:
        configure_accessibility(self.database_field, name="Selected industrial cache storage")
        configure_accessibility(
            self.storage_lifecycle_label,
            name="Industrial cache data retention status",
        )
        configure_accessibility(self.oznak_label, name="Oznak connector readiness")
        configure_accessibility(self.workflow_label, name="Industrial workflow status")
        configure_accessibility(self.sync_summary_label, name="Industrial last cache outcome")
        configure_accessibility(self.cache_label, name="Industrial cache readiness")
        configure_accessibility(self.sources_label, name="Production source readiness")
        configure_accessibility(self.sync_filter_label, name="Industrial references-to-fetch summary")
        configure_accessibility(self.export_filter_label, name="Industrial export filter summary")
        configure_accessibility(self.analytics_status_label, name="Industrial CSV Summary readiness")
        configure_accessibility(self.grouping_label, name="Industrial export grouping summary")
        configure_accessibility(self.export_options_label, name="Industrial export option summary")
        configure_accessibility(self.use_temp_button, name="Use temporary industrial cache")
        configure_accessibility(self.select_database_button, name="Open Metroliza database for industrial cache")
        configure_accessibility(self.create_database_button, name="Create industrial cache database")
        configure_accessibility(self.sources_button, name="Open production sources")
        configure_accessibility(self.sync_button, name="Fetch industrial rows into cache")
        configure_accessibility(self.links_button, name="Open production links")
        configure_accessibility(self.export_button, name="Open industrial workbook export")
        configure_accessibility(self.analyze_button, name="Open industrial cache in CSV Summary")
        configure_accessibility(self.initialize_button, name="Initialize industrial cache")
        configure_accessibility(self.diagnostics_button, name="Open industrial diagnostics")
        configure_accessibility(self.refresh_links_button, name="Refresh industrial links")
        configure_accessibility(self.close_button, name="Close industrial data")

        self.setTabOrder(self.use_temp_button, self.select_database_button)
        self.setTabOrder(self.select_database_button, self.create_database_button)
        self.setTabOrder(self.create_database_button, self.sources_button)
        self.setTabOrder(self.sources_button, self.sync_button)
        self.setTabOrder(self.sync_button, self.export_button)
        self.setTabOrder(self.export_button, self.analyze_button)
        self.setTabOrder(self.analyze_button, self.initialize_button)
        self.setTabOrder(self.initialize_button, self.refresh_links_button)
        self.setTabOrder(self.refresh_links_button, self.links_button)
        self.setTabOrder(self.links_button, self.close_button)

    def _stop_background_threads(self) -> None:
        """Cancel background delivery without joining either worker on the GUI thread."""

        self._stop_analytics_load()
        self._stop_oznak_status_check()

    def _stop_threads_and_resolve_cache(self, target: IndustrialCacheTarget | None) -> bool:
        """Stop the background threads, then settle the temporary cache; False keeps the dialog open.

        When the user cancels the save/discard question the dialog stays open, so a CSV Summary load that
        was stopped for the close is reported as canceled and the action buttons are restored.
        """

        analytics_load_stopped = self._analytics_load_thread is not None
        self._stop_background_threads()
        if self._resolve_temporary_cache_before_discard(target):
            return True
        if analytics_load_stopped:
            self._set_action_buttons_enabled(cache_available=bool(self.db_file))
            self.status_label.setText(ANALYTICS_LOAD_CANCELED_TEXT)
            set_status_variant(self.status_label, "neutral")
        if self._oznak_status_text is None:
            self._start_oznak_status_check()
        return False

    def reject(self) -> None:
        if self._link_refresh_owns_context():
            QMessageBox.information(
                self,
                "Industrial Data",
                "Wait for report-to-production link refresh to finish.",
            )
            return
        target = getattr(self, "cache_target", None)
        if not self._stop_threads_and_resolve_cache(target):
            return
        self._cleanup_temporary_cache(target)
        super().reject()

    def closeEvent(self, event) -> None:
        if self._link_refresh_owns_context():
            QMessageBox.information(
                self,
                "Industrial Data",
                "Wait for report-to-production link refresh to finish.",
            )
            event.ignore()
            return
        target = getattr(self, "cache_target", None)
        if not self._stop_threads_and_resolve_cache(target):
            event.ignore()
            return
        self._cleanup_temporary_cache(target)
        super().closeEvent(event)
