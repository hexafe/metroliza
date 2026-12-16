"""Provide the data-grouping dialog used to curate export grouping presets.

This UI reads report data from SQLite and coordinates with the main window to
store, apply, and clear reference/part grouping assignments.
"""

import functools
import inspect
import re
import sqlite3

import metroliza.shared.custom_logger as custom_logger
from metroliza.ui.control_state import set_available
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
from metroliza.reports.db import read_sql_dataframe, sqlite_readonly_connection_scope
from metroliza.tabular.data_grouping_service import (
    build_grouping_row_index,
    native_group_color_assignment,
    build_grouping_query as _build_grouping_query,
    build_grouping_scope_query_from_filter_state,
    compute_group_key_for_df as _compute_group_key_for_df,
    load_grouping_dataframe,
    reassign_group_keys_to_default,
)
from metroliza.exporting.export_grouping_utils import set_default_group_label
from metroliza.shared.grouping_filter_core import parse_filter_expression
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.shared.list_selection_utils import GroupingShortcutBindings, ListSelectionUtils
from metroliza.ui import detached_threads, ui_theme_tokens
try:
    from metroliza.ui import ui_foundation
except Exception:  # pragma: no cover - fallback for heavily stubbed tests
    class _UiFoundationFallback:
        @staticmethod
        def apply_metroliza_theme(_widget):
            return None

        @staticmethod
        def configure_window_size(widget, *, minimum=(420, 260), initial=(640, 420), screen_margin=40):
            del minimum, screen_margin
            if hasattr(widget, "resize"):
                widget.resize(*initial)

        @staticmethod
        def status_chip(text, variant="neutral"):
            del variant
            return QtWidgets.QLabel(text)

        @staticmethod
        def configure_accessibility(_widget, **_kwargs):
            return None

        @staticmethod
        def configure_dialog_button_roles(**_kwargs):
            return None

        @staticmethod
        def set_status_variant(_widget, _variant):
            return None

    ui_foundation = _UiFoundationFallback()
from metroliza.ui.help_menu import attach_help_menu_to_layout
from metroliza.ui.shortcuts import apply_dialog_mnemonics, bind_search_shortcut, install_button_commands
from PyQt6.QtCore import Qt
try:
    from PyQt6.QtCore import QEvent
except ImportError:  # Compatibility with narrow Qt test stubs.
    QEvent = None
import PyQt6.QtWidgets as QtWidgets
from PyQt6.QtGui import QColor, QBrush
from PyQt6.QtWidgets import(
    QDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QInputDialog,
    QMessageBox,
)


def _record_grouping_action(action: BugReportAction) -> None:
    try:
        _bugreport_recorder.record(action)
    except Exception:
        # Local diagnostics must not change the grouping draft or applied result.
        return


def _can_batch_native_part_selection(part_list, items):
    try:
        from PyQt6.sip import wrappertype
    except ImportError:  # Legacy Qt stand-ins have no native wrapper API.
        return False
    if type(QListWidget) is not wrappertype:
        return False
    if (QListWidget is not QtWidgets.QListWidget
            or QListWidgetItem is not QtWidgets.QListWidgetItem
            or type(part_list) is not QtWidgets.QListWidget):
        return False
    # SIP descriptors identify native dispatch without evaluating an overridden
    # property or method. Exported aliases alone do not establish native identity.
    descriptor_type = type(inspect.getattr_static(QtWidgets.QWidget, "blockSignals", None))
    methods = ((QtWidgets.QListWidget, 'blockSignals'),
               (QtWidgets.QListWidgetItem, 'isSelected'),
               (QtWidgets.QListWidgetItem, 'setSelected'),
               (QtWidgets.QListWidgetItem, 'isHidden'))
    return (all(type(inspect.getattr_static(owner, name, None)) is descriptor_type
                for owner, name in methods)
            and not vars(part_list)
            and all(type(item) is QtWidgets.QListWidgetItem and not vars(item) for item in items))


class _LazyPandas:
    def __getattr__(self, name):
        import importlib

        value = getattr(importlib.import_module("pandas"), name)
        # Cache on the instance: list rendering reads ``pd.isna`` for every cell.
        setattr(self, name, value)
        return value


pd = _LazyPandas()


@functools.lru_cache(maxsize=1024)
def _cached_ideal_text_color(background_hex):
    return ui_theme_tokens.ideal_text_color(background_hex)


@functools.lru_cache(maxsize=1024)
def _cached_is_dark_mode_base(base_hex):
    return ui_theme_tokens.is_dark_mode_base(base_hex)


@functools.lru_cache(maxsize=1024)
def _cached_group_display_color(color, dark_mode, fallback):
    return ui_theme_tokens.normalize_group_display_color(color, dark_mode=dark_mode, fallback=fallback)


_GROUPING_LIST_PREVIEW_LIMIT = 1000
_PART_SEARCH_FIELDS = ("PART_NAME", "SAMPLE_NUMBER", "FILENAME")
_SCOPE_FILTER_PLACEHOLDER = "Filter rows (Enter), e.g. Status=NOK AND Part=Body*"
_SCOPE_FILTER_DISPLAY_COLUMNS = {
    "Reference": "__metroliza_grouping_filter_reference",
    "Ref": "__metroliza_grouping_filter_reference",
    "Sample": "__metroliza_grouping_filter_sample",
    "Date": "__metroliza_grouping_filter_date",
    "Part": "__metroliza_grouping_filter_part",
    "Supplier": "__metroliza_grouping_filter_supplier",
    "Rev": "__metroliza_grouping_filter_revision",
    "Revision": "__metroliza_grouping_filter_revision",
    "Variant": "__metroliza_grouping_filter_variant",
    "Status": "__metroliza_grouping_filter_status",
    "Op": "__metroliza_grouping_filter_operator",
    "Operator": "__metroliza_grouping_filter_operator",
    "File": "__metroliza_grouping_filter_file",
    "Rows": "__metroliza_grouping_filter_rows",
}
_SCOPE_FILTER_ALIAS_CANDIDATES = (
    ("Reference", ("REFERENCE", "reference")),
    ("Ref", ("REFERENCE", "reference")),
    ("Sample", ("SAMPLE_NUMBER", "sample_number")),
    ("Date", ("DATE", "date", "report_date")),
    ("Part", ("PART_NAME", "part_name")),
    ("Supplier", ("SUPPLIER", "supplier", "SUPPLIER_NAME", "supplier_name")),
    ("Rev", ("REVISION", "revision")),
    ("Revision", ("REVISION", "revision")),
    ("Variant", ("TEMPLATE_VARIANT", "template_variant")),
    ("Status", ("STATUS_CODE", "status_code")),
    ("Op", ("OPERATOR_NAME", "operator_name")),
    ("Operator", ("OPERATOR_NAME", "operator_name")),
    ("File", ("FILENAME", "file_name", "filename")),
    ("Rows", ("ROW_COUNT", "row_count")),
)
_SCOPE_FILTER_DISPLAY_FIELD_SPECS = {
    _SCOPE_FILTER_DISPLAY_COLUMNS["Reference"]: ("REFERENCE", "reference"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Sample"]: ("SAMPLE_NUMBER", "sample_number"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Date"]: ("DATE", "date", "report_date"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Part"]: ("PART_NAME", "part_name"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Supplier"]: (
        "SUPPLIER",
        "Supplier",
        "supplier",
        "SUPPLIER_NAME",
        "supplier_name",
    ),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Rev"]: ("REVISION", "revision"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Variant"]: ("TEMPLATE_VARIANT", "template_variant"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Op"]: ("OPERATOR_NAME", "operator_name"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["File"]: ("FILENAME", "file_name", "filename"),
    _SCOPE_FILTER_DISPLAY_COLUMNS["Rows"]: ("ROW_COUNT", "row_count"),
}
_SCOPE_FILTER_FIELD_SUGGESTIONS = (
    "Sample, Date, Part, Supplier, Rev/Revision, Variant, Status, Op/Operator, File, Rows"
)
_SCOPE_FILTER_TERM_SPLIT_RE = re.compile(r"(\s+(?:AND|OR)\s+)", flags=re.IGNORECASE)
_SCOPE_FILTER_FIELD_RE = re.compile(
    r"^(?P<leading>\s*)(?P<field>.+?)(?P<operator>\s*(?:>=|<=|!=|=|>|<|\bNOT\s+IN\b|\bIN\b)\s*)",
    flags=re.IGNORECASE,
)
_GROUPING_SEARCH_ROLE = int(Qt.ItemDataRole.UserRole) + 1
_GROUPING_LOADING_TEXT = "Loading grouping data..."
# Upper bound for the GUI thread to wait for a loader that was asked to stop; a loader that has not
# stopped by then is detached (it finishes in the background and its result is dropped).
_GROUPING_LOAD_STOP_WAIT_MS = 2000


_GROUPING_LOAD_THREAD_CLASS = None


def _read_grouping_dataframe(db_file, filter_query, source=None, should_cancel=None):
    if source is None:
        ensure_report_schema(db_file)
    if should_cancel is not None and should_cancel():
        return None
    if source is None:
        return load_grouping_dataframe(read_sql_dataframe, db_file, filter_query)
    source.require(db_file)
    with sqlite_readonly_connection_scope(str(source.path), existing_identity=source.identity) as connection:
        reader = functools.partial(read_sql_dataframe, connection=connection)
        frame = load_grouping_dataframe(reader, db_file, filter_query)
    source.require(db_file)
    return frame


def _grouping_load_thread_class():
    """Return the loader thread class (built on first use so that stubbed Qt modules still import)."""
    global _GROUPING_LOAD_THREAD_CLASS
    if _GROUPING_LOAD_THREAD_CLASS is not None:
        return _GROUPING_LOAD_THREAD_CLASS

    from PyQt6.QtCore import QThread, pyqtSignal

    class _GroupingLoadThread(QThread):
        """Read the grouping dataset off the GUI thread (schema check, query, DataFrame)."""

        loaded = pyqtSignal(int, object)
        failed = pyqtSignal(int, object)

        def __init__(self, *, request_id, db_file, filter_query, workspace_source=None):
            super().__init__()
            self.request_id = request_id
            self.db_file = db_file
            self.filter_query = filter_query
            self.workspace_source = workspace_source

        def release(self):
            """Drop the registry reference once the thread has finished."""
            detached_threads.discard(self)

        def run(self):
            try:
                frame = _read_grouping_dataframe(
                    self.db_file, self.filter_query, self.workspace_source, self.isInterruptionRequested,
                )
            except Exception as exc:  # reported to the GUI thread, which owns logging and widgets
                if not self.isInterruptionRequested():
                    self.failed.emit(self.request_id, exc)
                return
            if not self.isInterruptionRequested():
                self.loaded.emit(self.request_id, frame)

    _GROUPING_LOAD_THREAD_CLASS = _GroupingLoadThread
    return _GroupingLoadThread


class DataGrouping(QDialog):
    """DataGrouping public interface used by export and UI workflows."""

    _grouping_loading = False
    _load_request_id = 0
    _load_thread = None
    _load_progress_dialog = None
    _load_aborted = False

    def __init__(self, parent=None, db_file="", *, background_load=False):
        """Create the dialog.

        With ``background_load`` the dataset is read in a worker thread: the dialog is usable for
        Cancel/close right away and fills its lists when the data arrives (``is_loading_grouping``).
        The default reads and populates synchronously.
        """
        super().__init__(parent)
        self.setWindowTitle("Data grouping")
        if parent is not None and hasattr(parent, "windowIcon"):
            self.setWindowIcon(parent.windowIcon())
        self.setModal(True)

        self.db_file = db_file
        self.df = None
        self.default_group = "POPULATION"
        self.default_group_color = self._resolve_default_group_color()
        self.group_color_column = "GROUP_COLOR"
        self.group_palette = ui_theme_tokens.themed_group_palette(
            dark_mode=self._is_dark_mode_base(self.default_group_color)
        )
        self._group_display_to_name = {}
        self._reference_display_to_name = {}
        self._list_selection_utils = ListSelectionUtils()
        self._grouping_shortcuts = None
        self._applied_scope_filter_text = ""
        self._cached_filtered_grouping_dataframe = None
        self._cached_grouping_row_index = None
        self._cached_full_grouping_row_index = None
        self._discard_gate_active = False
        self._grouping_loading = False
        self._load_request_id = 0
        self._load_thread = None
        self._load_progress_dialog = None
        self._load_aborted = False

        self.setup_ui()

        if background_load and str(db_file or "").strip():
            # Dirty checks need a committed baseline while the data is still loading.
            self._capture_committed_grouping_state()
            self._start_background_load()
            return
        self.read_data_to_df()
        self.add_default_group()
        self._restore_saved_grouping_state()
        self.populate_list_widgets()
        self._capture_committed_grouping_state()

    def is_loading_grouping(self):
        """Return True while the dataset is being read in the background."""
        return bool(self._safe_attr(self, "_grouping_loading", False))

    def _loading_controls(self):
        names = (
            "reference_list",
            "part_list",
            "groups_list",
            "part_group_list",
            "reference_search_input",
            "part_search_input",
            "group_search_input",
            "part_group_search_input",
            "scope_filter_input",
            "grouping_rules_button",
            "use_grouping_button",
            "dont_use_grouping_button",
        )
        return [widget for widget in (self._safe_attr(self, name) for name in names) if widget is not None]

    def _set_loading_controls_enabled(self, enabled):
        for widget in self._loading_controls():
            if hasattr(widget, "setEnabled"):
                set_available(widget, enabled, "Wait for grouping data to load.")

    def _start_background_load(self):
        try:
            initial_filter_query = getattr(self, "_initial_grouping_filter_query", None)
            filter_query = initial_filter_query() if callable(initial_filter_query) else None
        except Exception as e:
            self.log_and_exit(e)
            return
        from metroliza.ui.worker_progress_dialog import create_delayed_worker_progress_dialog

        self._grouping_loading = True
        self._set_loading_controls_enabled(False)
        (
            self._load_progress_dialog,
            _loading_label,
            loading_bar,
            _loading_gif,
        ) = create_delayed_worker_progress_dialog(
            self,
            window_title=_GROUPING_LOADING_TEXT,
            initial_status_text=f"{_GROUPING_LOADING_TEXT}\nReading the database\nETA --",
            on_cancel=self._cancel_background_load,
        )
        loading_bar.setRange(0, 0)
        thread = _grouping_load_thread_class()(
            request_id=self._load_request_id,
            db_file=self.db_file,
            filter_query=filter_query,
            workspace_source=getattr(self.parent(), "workspace_filter_source", None),
        )
        self._load_thread = thread
        # SQL reads finish natively even after dialog cancellation.
        detached_threads.register(thread, defer_quit=True)
        thread.loaded.connect(self._on_background_load_finished)
        thread.failed.connect(self._on_background_load_failed)
        thread.finished.connect(thread.release)
        thread.start()
        self._load_progress_dialog.show()

    def _dismiss_load_progress_dialog(self):
        progress_dialog = self._load_progress_dialog
        self._load_progress_dialog = None
        if progress_dialog is not None:
            from metroliza.ui.worker_progress_dialog import dismiss_worker_progress_dialog

            dismiss_worker_progress_dialog(progress_dialog)
            progress_dialog.deleteLater()

    def _stop_background_load(self, *, wait_ms=None):
        """Invalidate a pending load and wait a bounded time for its thread."""
        self._load_request_id += 1
        if self._grouping_loading:
            self._load_aborted = True
        self._grouping_loading = False
        self._dismiss_load_progress_dialog()
        thread = self._load_thread
        self._load_thread = None
        if thread is None:
            return
        for signal, slot in (
            (thread.loaded, self._on_background_load_finished),
            (thread.failed, self._on_background_load_failed),
        ):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        thread.requestInterruption()
        if thread.wait(_GROUPING_LOAD_STOP_WAIT_MS if wait_ms is None else wait_ms):
            thread.release()

    def _cancel_background_load(self):
        self._stop_background_load()
        QDialog.reject(self)

    def _on_background_load_finished(self, request_id, frame):
        if request_id != self._load_request_id or not self._grouping_loading:
            return
        self._grouping_loading = False
        self._dismiss_load_progress_dialog()
        self._load_thread = None
        try:
            self.df = frame
            self._invalidate_grouping_cache()
            self.add_default_group()
            self._restore_saved_grouping_state()
            self.populate_list_widgets()
            self._capture_committed_grouping_state()
        finally:
            self._set_loading_controls_enabled(True)
            self._refresh_selection_summary()

    def _on_background_load_failed(self, request_id, exc):
        if request_id != self._load_request_id or not self._grouping_loading:
            return
        self._grouping_loading = False
        self._dismiss_load_progress_dialog()
        self._load_thread = None
        self.log_and_exit(exc)
        summary_label = self._safe_attr(self, "scope_filter_summary_label")
        if summary_label is not None and hasattr(summary_label, "setText"):
            summary_label.setText("Grouping data could not be loaded")
            ui_foundation.set_status_variant(summary_label, "warning")

    @staticmethod
    def _multi_selection_mode():
        selection_mode_enum = getattr(getattr(QtWidgets, "QAbstractItemView", None), "SelectionMode", None)
        return getattr(selection_mode_enum, "MultiSelection", 2)

    @staticmethod
    def _safe_attr(instance, name, default=None):
        try:
            return getattr(instance, name, default)
        except RuntimeError:
            # PyQt raises this for uninitialized QObject test doubles created
            # with __new__ to exercise pure helper behavior.
            return default

    def setup_ui(self):
        """Handle `setup_ui` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            self.create_widgets()
            self.arrange_layout()
            apply_dialog_mnemonics(self, "grouping")
            install_button_commands(self, "grouping")
            self.search_action = bind_search_shortcut(self, [
                (self.reference_search_input, self.reference_list),
                (self.part_search_input, self.part_list),
                (self.group_search_input, self.groups_list),
                (self.part_group_search_input, self.part_group_list),
                (self.scope_filter_input, self.scope_filter_input),
            ])
            self.connect_signals()
            self._refresh_selection_summary()
        except Exception as e:
            self.log_and_exit(e)

    def create_widgets(self):
        """Handle `create_widgets` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            # Create labels and list widgets for each column to be filtered
            self.reference_label = QLabel("Reference:")
            self.reference_list = QListWidget()

            self.part_label = QLabel("Parts:")
            self.part_list = QListWidget()
            self.part_list.setSelectionMode(self._multi_selection_mode())
            self.all_parts_list = QListWidget()
            self.all_parts_list.setSelectionMode(self._multi_selection_mode())

            self.groups_label = QLabel("Groups:")
            self.groups_list = QListWidget()

            self.part_group_label = QLabel("Parts in selected group:")
            self.part_group_list = QListWidget()
            self.part_group_list.setSelectionMode(self._multi_selection_mode())

            # Create separate QLineEdit widgets for searching in each list widget
            self.reference_search_input = QLineEdit()
            self.reference_search_input.setPlaceholderText("Search reference...")
            self.part_search_input = QLineEdit()
            self.part_search_input.setPlaceholderText("Search part, sample, or file...")
            self.group_search_input = QLineEdit()
            self.group_search_input.setPlaceholderText("Search group...")
            self.part_group_search_input = QLineEdit()
            self.part_group_search_input.setPlaceholderText("Search part, sample, or file in group...")

            # Create buttons
            self.create_group_button = QPushButton("Create or add")
            set_available(self.create_group_button, False, "Select records to assign to a group.")
            self.rename_group_button = QPushButton("Rename group")
            set_available(self.rename_group_button, False, "Select a group to rename.")
            self.remove_from_group_button = QPushButton("Remove from group")
            set_available(self.remove_from_group_button, False, "Select members of a non-default group.")
            self.delete_group_button = QPushButton("Delete group")
            set_available(self.delete_group_button, False, "Select a non-default group to delete.")
            self.grouping_rules_button = QPushButton("Grouping rules…")
            self.grouping_rules_button.clicked.connect(self._open_grouping_rules)

            self.use_grouping_button = QPushButton("Use grouping")
            self.dont_use_grouping_button = QPushButton("Reset changes")
            self.cancel_button = QPushButton("Cancel")
            for button in (
                self.create_group_button,
                self.rename_group_button,
                self.remove_from_group_button,
                self.delete_group_button,
                self.grouping_rules_button,
                self.use_grouping_button,
                self.dont_use_grouping_button,
                self.cancel_button,
            ):
                if hasattr(button, "setDefault"):
                    button.setDefault(False)
                if hasattr(button, "setAutoDefault"):
                    button.setAutoDefault(False)
            self.reference_summary_label = ui_foundation.status_chip("Reference: none", variant="neutral")
            self.group_summary_label = ui_foundation.status_chip("Group: none", variant="neutral")
            self.selection_summary_label = ui_foundation.status_chip("Selected parts: 0", variant="neutral")
            self.scope_filter_input = QLineEdit()
            self.scope_filter_input.setPlaceholderText(self._scope_filter_placeholder())
            self.scope_filter_summary_label = ui_foundation.status_chip("Scope: all rows", variant="neutral")
            ui_foundation.configure_accessibility(
                self.scope_filter_input,
                name="Grouping scope search or advanced expression",
                description=(
                    "Press Enter to apply a temporary row scope. This does not change grouping "
                    "until Use grouping is chosen."
                ),
            )
            ui_foundation.configure_accessibility(
                self.scope_filter_summary_label,
                name="Grouping scope validation",
            )
        except Exception as e:
            self.log_and_exit(e)

    def arrange_layout(self):
        """Handle `arrange_layout` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            from metroliza.ui.workflow_accessibility import action_footer, scrollable_body

            outer = QtWidgets.QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            attach_help_menu_to_layout(outer, self, [("Grouping manual", 'export_grouping')])
            # Let the grid account for wrapped summaries and the list viewport
            # when the footer takes a second row at large text sizes.
            body = QtWidgets.QWidget()
            self.layout = QGridLayout(body)
            self.layout.setContentsMargins(10, 10, 10, 10)
            self.layout.setHorizontalSpacing(8)
            self.layout.setVerticalSpacing(8)
            ui_foundation.apply_metroliza_theme(self)

            summary_row = QtWidgets.QHBoxLayout()
            summary_row.setContentsMargins(0, 0, 0, 0)
            summary_row.setSpacing(8)
            summary_row.addWidget(self.reference_summary_label, 1)
            summary_row.addWidget(self.group_summary_label, 1)
            summary_row.addWidget(self.selection_summary_label, 1)
            summary_row.addWidget(self.scope_filter_input, 2)
            summary_row.addWidget(self.scope_filter_summary_label, 1)
            self.layout.addLayout(summary_row, 0, 0, 1, 4)

            self.layout.addWidget(self.reference_label, 1, 0)
            self.layout.addWidget(self.reference_search_input, 2, 0)
            self.layout.addWidget(self.reference_list, 3, 0)

            self.layout.addWidget(self.part_label, 1, 1)
            self.layout.addWidget(self.part_search_input, 2, 1)
            self.layout.addWidget(self.part_list, 3, 1)

            self.layout.addWidget(self.groups_label, 1, 2)
            self.layout.addWidget(self.group_search_input, 2, 2)
            self.layout.addWidget(self.groups_list, 3, 2)

            self.layout.addWidget(self.part_group_label, 1, 3)
            self.layout.addWidget(self.part_group_search_input, 2, 3)
            self.layout.addWidget(self.part_group_list, 3, 3)

            self._configure_pane_widget(self.reference_search_input, min_width=160)
            self._configure_pane_widget(self.part_search_input, min_width=220)
            self._configure_pane_widget(self.group_search_input, min_width=180)
            self._configure_pane_widget(self.part_group_search_input, min_width=220)
            self._configure_pane_widget(self.reference_list, min_width=160, min_height=220, expands_vertically=True)
            self._configure_pane_widget(self.part_list, min_width=220, min_height=220, expands_vertically=True)
            self._configure_pane_widget(self.groups_list, min_width=180, min_height=220, expands_vertically=True)
            self._configure_pane_widget(self.part_group_list, min_width=220, min_height=220, expands_vertically=True)

            for column in range(4):
                self.layout.setColumnStretch(column, 1 if column in (0, 2) else 2)
                self.layout.setColumnMinimumWidth(column, 150 if column in (0, 2) else 210)
            self.layout.setRowStretch(3, 1)

            actions_row_one = QtWidgets.QHBoxLayout()
            actions_row_one.setContentsMargins(0, 0, 0, 0)
            actions_row_one.setSpacing(8)
            actions_row_one.addWidget(self.create_group_button)
            actions_row_one.addWidget(self.rename_group_button)
            actions_row_one.addWidget(self.grouping_rules_button)
            actions_row_one.addStretch(1)
            self.layout.addLayout(actions_row_one, 4, 0, 1, 4)

            actions_row_two = QtWidgets.QHBoxLayout()
            actions_row_two.setContentsMargins(0, 0, 0, 0)
            actions_row_two.setSpacing(8)
            actions_row_two.addWidget(self.remove_from_group_button)
            actions_row_two.addWidget(self.delete_group_button)
            actions_row_two.addStretch(1)
            self.layout.addLayout(actions_row_two, 5, 0, 1, 4)

            final_row = action_footer(
                self.dont_use_grouping_button,
                ui_foundation.workflow_action(self.cancel_button, "cancel-draft"),
                ui_foundation.workflow_action(self.use_grouping_button, "apply-draft"),
            )
            outer.addWidget(scrollable_body(body, "Report group assignments"), 1)
            final_row.setContentsMargins(10, 4, 10, 10)
            outer.addLayout(final_row)

            ui_foundation.configure_window_size(
                self,
                minimum=(900, 500),
                initial=(1240, 700),
                screen_margin=44,
            )
            self._configure_grouping_accessibility()
        except Exception as e:
            self.log_and_exit(e)

    def _configure_grouping_accessibility(self):
        panes = (
            (self.reference_search_input, self.reference_list, "Report references"),
            (self.part_search_input, self.part_list, "Parts in selected reference"),
            (self.group_search_input, self.groups_list, "Report groups"),
            (self.part_group_search_input, self.part_group_list, "Parts in selected group"),
        )
        for listing in (self.part_list, self.part_group_list):
            listing.selectionModel().selectionChanged.connect(self._mark_selected_parts)
        order = [self.scope_filter_input]
        for search, listing, name in panes:
            ui_foundation.configure_accessibility(search, name=f"Search {name.lower()}")
            ui_foundation.configure_accessibility(listing, name=name)
            order.extend((search, listing))
        order.extend((self.create_group_button, self.rename_group_button, self.remove_from_group_button,
                      self.delete_group_button, self.grouping_rules_button,
                      self.dont_use_grouping_button, self.cancel_button,
                      self.use_grouping_button))
        for first, second in zip(order, order[1:]):
            self.setTabOrder(first, second)

    def connect_signals(self):
        """Handle `connect_signals` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            self._connect_live_search_input(self.reference_search_input, self.reference_list)
            self._connect_live_search_input(self.part_search_input, self.part_list)
            self._connect_live_search_input(self.group_search_input, self.groups_list)
            self._connect_live_search_input(self.part_group_search_input, self.part_group_list)
            self.scope_filter_input.returnPressed.connect(self._apply_scope_filter)

            # Connect the itemSelectionChanged signal of the "REFERENCE" list to the on_reference_selection_changed method
            self.reference_list.itemSelectionChanged.connect(self.on_reference_selection_changed)
            self.reference_list.itemDoubleClicked.connect(self.on_reference_item_double_clicked)

            # Connect the itemSelectionChanged signal of the "GROUPS" list to the on_group_selection_changed method
            self.groups_list.itemSelectionChanged.connect(self.on_group_selection_changed)
            self.groups_list.itemDoubleClicked.connect(self.on_group_item_double_clicked)

            # Connect the itemSelectionChanged signal of the "PART #" list to the on_part_selection_changed method
            self.part_list.itemSelectionChanged.connect(self.on_part_selection_changed)
            self.part_list.itemDoubleClicked.connect(self.on_part_item_double_clicked)

            # Connect the itemSelectionChanged signal of the "PART IN SELECTED GROUP" list to the on_part_group_selection_changed method
            self.part_group_list.itemSelectionChanged.connect(self.on_part_group_selection_changed)

            self._connect_shift_range_for_list(self.part_list)
            self._connect_shift_range_for_list(self.part_group_list)
            self._grouping_shortcuts = GroupingShortcutBindings(
                source_list=self.part_list,
                reference_list=self.reference_list,
                groups_list=self.groups_list,
                assigned_list=self.part_group_list,
                create_group=self.create_group,
                create_group_from_reference=self._create_group_from_selected_reference,
                rename_group=self.rename_group,
                delete_group=self.delete_group,
                remove_from_source=self._delete_selected_parts_from_part_list,
                remove_from_assigned=self._delete_selected_parts_from_group,
                focused_line_edits=(
                    (
                        self.reference_search_input,
                        lambda: self.search_list_widgets(
                            self.reference_list,
                            self.reference_search_input.text(),
                        ),
                    ),
                    (
                        self.part_search_input,
                        lambda: self.search_list_widgets(
                            self.part_list,
                            self.part_search_input.text(),
                        ),
                    ),
                    (
                        self.group_search_input,
                        lambda: self.search_list_widgets(
                            self.groups_list,
                            self.group_search_input.text(),
                        ),
                    ),
                    (
                        self.part_group_search_input,
                        lambda: self.search_list_widgets(
                            self.part_group_list,
                            self.part_group_search_input.text(),
                        ),
                    ),
                    (self.scope_filter_input, self._apply_scope_filter),
                ),
                error_handler=self.log_and_exit,
                qt_namespace=Qt,
            )

            for pane in (self.part_list, self.part_group_list):
                if QEvent is not None:
                    pane.installEventFilter(self)
                    pane.viewport().installEventFilter(self)
            self.create_group_button.clicked.connect(self.create_group)
            self.rename_group_button.clicked.connect(self.rename_group)
            self.remove_from_group_button.clicked.connect(self.remove_from_group)
            self.delete_group_button.clicked.connect(self.delete_group)

            self.use_grouping_button.clicked.connect(self.use_grouping)
            self.dont_use_grouping_button.clicked.connect(self._request_reset_grouping)
            cancel_button = self._safe_attr(self, "cancel_button")
            if cancel_button is not None:
                cancel_button.clicked.connect(self._request_cancel)
            ui_foundation.configure_dialog_button_roles(
                primary=self.use_grouping_button,
                secondary=((cancel_button,) if cancel_button is not None else ()),
                quiet=(
                    self.dont_use_grouping_button,
                    self.create_group_button,
                    self.rename_group_button,
                    self.remove_from_group_button,
                ),
                danger=(self.delete_group_button,),
            )
            for list_widget in (
                self.reference_list,
                self.part_list,
                self.groups_list,
                self.part_group_list,
            ):
                list_widget.itemSelectionChanged.connect(self._refresh_selection_summary)
        except Exception as e:
            self.log_and_exit(e)

    def _connect_live_search_input(self, line_edit, list_widget):
        def _apply_search(*_args):
            self.search_list_widgets(list_widget, line_edit.text())

        line_edit.textChanged.connect(_apply_search)
        line_edit.returnPressed.connect(_apply_search)

    def _connect_shift_range_for_list(self, list_widget):
        self._list_selection_utils.connect_shift_range_behavior(list_widget)

    def _handle_list_item_pressed(self, list_widget, item):
        self._list_selection_utils.handle_shift_range_press(list_widget, item)

    def _configure_pane_widget(self, widget, *, min_width=None, min_height=None, expands_vertically=False):
        if widget is None:
            return
        if min_width is not None and hasattr(widget, "setMinimumWidth"):
            widget.setMinimumWidth(min_width)
        if min_height is not None and hasattr(widget, "setMinimumHeight"):
            widget.setMinimumHeight(min_height)
        size_policy_class = getattr(QtWidgets, "QSizePolicy", None)
        policy_enum = getattr(size_policy_class, "Policy", None)
        if size_policy_class is None or policy_enum is None or not hasattr(widget, "setSizePolicy"):
            return
        horizontal_policy = getattr(policy_enum, "Expanding", None)
        vertical_policy = getattr(policy_enum, "Expanding" if expands_vertically else "Preferred", None)
        if horizontal_policy is not None and vertical_policy is not None:
            widget.setSizePolicy(horizontal_policy, vertical_policy)

    def _refresh_selection_summary(self):
        reference_label = self._safe_attr(self, "reference_summary_label")
        group_label = self._safe_attr(self, "group_summary_label")
        selection_label = self._safe_attr(self, "selection_summary_label")
        if reference_label is None and group_label is None and selection_label is None:
            return

        reference_text = "none"
        selected_reference = self._selected_reference_name()
        if selected_reference:
            reference_text = getattr(self, '_reference_key_to_label', {}).get(
                selected_reference, selected_reference
            )
        if reference_label is not None and hasattr(reference_label, "setText"):
            reference_label.setText(f"Reference: {reference_text}")

        selected_group_name = self._selected_group_name() or "none"
        custom_group_count, assigned_row_count = self._grouping_counts()
        if group_label is not None and hasattr(group_label, "setText"):
            group_label.setText(
                f"Group: {selected_group_name} | Draft: {custom_group_count} custom, "
                f"{assigned_row_count:,} assigned"
            )

        part_list = self._safe_attr(self, "part_list")
        part_group_list = self._safe_attr(self, "part_group_list")
        selected_part_count = len(part_list.selectedItems()) if part_list is not None and hasattr(part_list, "selectedItems") else 0
        selected_group_part_count = len(part_group_list.selectedItems()) if part_group_list is not None and hasattr(part_group_list, "selectedItems") else 0
        summary_text = f"Selected parts: {selected_part_count}"
        if selected_group_part_count:
            summary_text += f" | Selected in group: {selected_group_part_count}"
        if selection_label is not None and hasattr(selection_label, "setText"):
            selection_label.setText(summary_text)
        create_button = self._safe_attr(self, "create_group_button")
        if create_button is not None and hasattr(create_button, "setEnabled"):
            set_available(create_button, self._has_groupable_selection(), "Select records to assign to a group.")
        use_button = self._safe_attr(self, "use_grouping_button")
        if use_button is not None and hasattr(use_button, "setEnabled"):
            set_available(
                use_button, not bool(self._safe_attr(self, "_scope_filter_error", "")),
                "Correct the grouping filter before applying.",
            )

    def _grouping_counts(self):
        df = self._safe_attr(self, "df")
        if df is None:
            return 0, 0  # no dataset yet: do not import pandas on the GUI thread just to say so
        if not isinstance(df, pd.DataFrame) or df.empty or "GROUP" not in df.columns:
            return 0, 0
        group_names = df["GROUP"].fillna(self.default_group).astype(str)
        custom_mask = group_names != str(self.default_group)
        custom_group_count = int(group_names.loc[custom_mask].nunique())
        if not custom_mask.any():
            return custom_group_count, 0
        if "GROUP_KEY" in df.columns:
            assigned_row_count = int(df.loc[custom_mask, "GROUP_KEY"].nunique())
        else:
            assigned_row_count = int(custom_mask.sum())
        return custom_group_count, assigned_row_count

    def _capture_committed_grouping_state(self):
        df = self._safe_attr(self, "df")
        self._committed_grouping_dataframe = self._copy_grouping_dataframe(df)
        self._committed_default_group = self.default_group

    @staticmethod
    def _copy_grouping_dataframe(dataframe):
        copy_method = getattr(dataframe, "copy", None)
        if not callable(copy_method):
            return None
        try:
            return copy_method(deep=True)
        except TypeError:
            return copy_method()

    def _is_grouping_dirty(self):
        df = self._safe_attr(self, "df")
        committed_df = self._safe_attr(self, "_committed_grouping_dataframe")
        if self.default_group != self._safe_attr(self, "_committed_default_group", self.default_group):
            return True
        equals = getattr(df, "equals", None)
        if callable(equals) and committed_df is not None:
            return not bool(equals(committed_df))
        return df is not committed_df

    def _confirm_discard(self, *, title, message):
        answer = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _reset_grouping_draft(self):
        committed_df = self._safe_attr(self, "_committed_grouping_dataframe")
        self.df = self._copy_grouping_dataframe(committed_df)
        self.default_group = self._safe_attr(
            self,
            "_committed_default_group",
            self.default_group,
        )
        self._invalidate_grouping_cache()
        self.populate_list_widgets(preferred_group_name=self.default_group)

    def _request_reset_grouping(self):
        if not self._is_grouping_dirty():
            return
        if not self._confirm_discard(
            title="Reset grouping changes?",
            message="Restore the grouping draft to the last applied state?",
        ):
            return
        self._reset_grouping_draft()
        _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUPING_CANCELLED)

    def _request_cancel(self):
        self.reject()

    def _discard_draft_if_allowed(self):
        """Guard Cancel, Escape, and window close through one reentrancy-safe path."""

        if self._discard_gate_active:
            return False
        if self._safe_attr(self, "_load_aborted", False):
            # The data never arrived, so there is no draft to resolve.
            return True
        if not self._is_grouping_dirty():
            return True
        if self.isVisible():
            self._discard_gate_active = True
            try:
                allowed = self._confirm_discard(
                    title="Discard grouping changes?",
                    message="Discard all grouping changes made in this dialog?",
                )
            finally:
                self._discard_gate_active = False
            if not allowed:
                return False
        self._reset_grouping_draft()
        _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUPING_CANCELLED)
        return True

    def reject(self):
        """Route Escape and dialog rejection through the unsaved-draft guard."""

        if self.is_loading_grouping():
            self._stop_background_load()
        if not self._discard_draft_if_allowed():
            return
        super().reject()

    def closeEvent(self, event):
        """Accept a native close only after the grouping draft is resolved."""

        if self.is_loading_grouping():
            self._stop_background_load()
        if not self._discard_draft_if_allowed():
            event.ignore()
            return
        super().closeEvent(event)

    def read_data_to_df(self):
        """Handle `read_data_to_df` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            initial_filter_query = getattr(self, "_initial_grouping_filter_query", None)
            filter_query = initial_filter_query() if callable(initial_filter_query) else None
            source = getattr(self.parent(), "workspace_filter_source", None)
            self.df = _read_grouping_dataframe(self.db_file, filter_query, source)
            self._invalidate_grouping_cache()
        except (sqlite3.Error, ValueError, TypeError) as e:
            self.log_and_exit(e)
        except Exception as e:
            self.log_and_exit(e, reraise=True)

    def _initial_grouping_filter_query(self):
        parent = self.parent()
        if parent is None:
            return None
        filter_state = getattr(parent, "filter_state", None)
        if filter_state is not None:
            return build_grouping_scope_query_from_filter_state(filter_state)
        get_filter_query = getattr(parent, "get_filter_query", None)
        if callable(get_filter_query):
            return get_filter_query()
        return None

    @staticmethod
    def _build_grouping_query(filter_query):
        return _build_grouping_query(filter_query)

    def refresh_data(self):
        """Handle `refresh_data` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            self._stop_background_load()
            self._load_aborted = False
            self._set_loading_controls_enabled(True)
            self.read_data_to_df()
            self.add_default_group()
            self._restore_saved_grouping_state()
            self._invalidate_grouping_cache()
            self.populate_list_widgets()
            self._capture_committed_grouping_state()
        except Exception as e:
            self.log_and_exit(e, reraise=True)

    def add_default_group(self):
        """Handle `add_default_group` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            self.df["GROUP"] = self.default_group
            self.df[self.group_color_column] = self.default_group_color
            self.df["GROUP_KEY"] = self._compute_group_key_for_df(self.df)
            self._invalidate_grouping_cache()
        except Exception as e:
            self.log_and_exit(e)

    def _restore_saved_grouping_state(self):
        try:
            parent = self.parent()
            saved_df = getattr(parent, 'df_for_grouping', None) if parent is not None else None
            if isinstance(saved_df, tuple) and getattr(parent, "_grouping_rule_source", None) is not None:
                self._restore_rule_assignments(saved_df)
                return
            if not isinstance(saved_df, pd.DataFrame) or saved_df.empty:
                return

            merge_columns = ['GROUP_KEY', 'GROUP']
            if self.group_color_column in saved_df.columns:
                merge_columns.append(self.group_color_column)

            saved_projection = saved_df[merge_columns].drop_duplicates(subset=['GROUP_KEY'], keep='last')
            merged = self.df.drop(columns=['GROUP'], errors='ignore').merge(saved_projection, on='GROUP_KEY', how='left')
            self.df['GROUP'] = merged['GROUP'].fillna(self.default_group)
            if self.group_color_column in merged.columns:
                self.df[self.group_color_column] = merged[self.group_color_column].fillna(self.default_group_color)
            else:
                self.df[self.group_color_column] = self.default_group_color
            self._ensure_group_color_integrity()
            self._invalidate_grouping_cache()
        except Exception as e:
            self.log_and_exit(e)

    def _restore_rule_assignments(self, assignments):
        groups = {assignment.report_id: assignment.group for assignment in assignments}
        colors = {assignment.report_id: assignment.group_color for assignment in assignments}
        ids = self.df["REPORT_ID"]
        self.df["GROUP"] = ids.map(groups).fillna(self.default_group)
        self.df[self.group_color_column] = ids.map(colors).fillna(self.default_group_color)
        self._invalidate_grouping_cache()

    def _open_grouping_rules(self):
        parent = self.parent()
        if self.is_loading_grouping() or parent is None:
            return
        from metroliza.ui.report_grouping_rules_dialog import ReportGroupingRulesDialog

        dialog = ReportGroupingRulesDialog(
            self, self.db_file, parent.get_filter_query(), self.group_palette,
            draft=parent.get_report_grouping_draft(),
        )
        try:
            if not dialog.exec():
                return
            preview = dialog.accepted_preview
            if preview is not None:
                preview.source.require_current(parent.db_file, parent.get_filter_query())
                parent.set_df_for_grouping(preview.assignments, rule_source=preview.source)
                parent.set_grouping_applied(True)
                self.hide()
            parent.keep_report_grouping_draft(dialog.kept_preset)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Apply grouping rules", str(exc))
        finally:
            dialog.deleteLater()

    @staticmethod
    def _ideal_text_color(background_hex):
        return _cached_ideal_text_color(background_hex)

    @staticmethod
    def _resolve_default_group_color_from_base(base_hex, fallback_hex='#FFFFFF'):
        return ui_theme_tokens.resolve_default_group_color_from_base(
            base_hex,
            fallback_hex=fallback_hex,
        )

    @staticmethod
    def _is_dark_mode_base(base_hex):
        return _cached_is_dark_mode_base(base_hex)

    @staticmethod
    def _clamp_group_color_for_theme(color_hex, dark_mode=False):
        return ui_theme_tokens.clamp_group_color_for_theme(color_hex, dark_mode=dark_mode)

    def _palette_for_current_theme(self, base_palette):
        dark_mode = self._is_dark_mode_base(self.default_group_color)
        return ui_theme_tokens.themed_group_palette(base_palette=base_palette, dark_mode=dark_mode)

    def _resolve_default_group_color(self):
        return ui_theme_tokens.resolve_widget_base_row_background(self)

    def _next_group_color(self):
        used = set(
            self.df.loc[self.df['GROUP'] != self.default_group, self.group_color_column]
            .dropna()
            .astype(str)
            .tolist()
        )
        for color in self.group_palette:
            if color not in used:
                return color

        seed = len(used)
        dark_mode = self._is_dark_mode_base(self.default_group_color)
        return ui_theme_tokens.generate_group_color(seed, dark_mode=dark_mode)

    def _ensure_group_color_integrity(self):
        if self.group_color_column not in self.df.columns:
            self.df[self.group_color_column] = self.default_group_color

        self.df[self.group_color_column] = self.df[self.group_color_column].fillna(self.default_group_color)
        self.df.loc[self.df['GROUP'] == self.default_group, self.group_color_column] = self.default_group_color

        assigned = native_group_color_assignment(
            self.df, default_group=self.default_group, default_color=self.default_group_color,
            color_column=self.group_color_column,
        )
        if assigned is not None:
            self.df[self.group_color_column] = assigned
            return

        for group_name in self.df['GROUP'].dropna().astype(str).unique():
            if group_name == self.default_group:
                continue
            existing = self.df.loc[self.df['GROUP'] == group_name, self.group_color_column].dropna().astype(str)
            assigned_color = next((value for value in existing if value and value != self.default_group_color), None)
            if assigned_color is None:
                assigned_color = self._next_group_color()
            self.df.loc[self.df['GROUP'] == group_name, self.group_color_column] = assigned_color

    def _group_color_for_row(self, row):
        color = getattr(row, self.group_color_column, self.default_group_color)
        if pd.isna(color) or not str(color).strip():
            return self.default_group_color
        dark_mode = self._is_dark_mode_base(self.default_group_color)
        return _cached_group_display_color(str(color), dark_mode, self.default_group_color)

    def _apply_item_color(self, item, color_hex):
        color = QColor(color_hex)
        if not color.isValid():
            color = QColor(self.default_group_color)
        resolved_background = color.name().upper()
        item.setBackground(QBrush(color))
        item.setForeground(QBrush(QColor(self._ideal_text_color(resolved_background))))

    def _apply_list_theme_styles(self):
        highlight_name = ui_theme_tokens.SELECTED_ROW_BACKGROUND_FALLBACK
        for list_widget in (
            getattr(self, 'reference_list', None),
            getattr(self, 'part_list', None),
            getattr(self, 'groups_list', None),
            getattr(self, 'part_group_list', None),
        ):
            if list_widget is None or not hasattr(list_widget, 'setStyleSheet'):
                continue

            palette = list_widget.palette() if hasattr(list_widget, 'palette') else None
            highlight_color = palette.highlight().color() if palette is not None and hasattr(palette, 'highlight') else None
            if highlight_color is not None and hasattr(highlight_color, 'isValid') and highlight_color.isValid():
                highlight_name = highlight_color.name()

            highlight_name = ui_theme_tokens.selected_row_background_override(highlight_name)
            selected_text_color = ui_theme_tokens.selected_text_color(highlight_name)
            list_widget.setStyleSheet(
                "QListWidget::item:selected {"
                f" background-color: {highlight_name};"
                f" color: {selected_text_color};"
                " }"
            )

    def _compute_group_key_for_df(self, df):
        try:
            return _compute_group_key_for_df(df)
        except Exception as e:
            self.log_and_exit(e)

    @staticmethod
    def _display_text(value):
        if value is None:
            return ""

        try:
            if pd.isna(value):
                return ""
        except TypeError:
            pass

        text = str(value).strip()
        if text in {"", "None", "<NA>"}:
            return ""
        return text

    @staticmethod
    def _truthy_text(value):
        text = DataGrouping._display_text(value)
        if not text:
            return False
        normalized = text.lower()
        if normalized in {"false", "no", "none"}:
            return False
        try:
            return float(normalized.replace(",", ".")) != 0.0
        except ValueError:
            return normalized != "0"

    @staticmethod
    def _scope_filter_placeholder():
        return _SCOPE_FILTER_PLACEHOLDER

    @staticmethod
    def _row_field_value(row, field_name):
        if hasattr(row, field_name):
            return getattr(row, field_name)
        try:
            return row[field_name]
        except (AttributeError, KeyError, TypeError):
            return None

    @classmethod
    def _first_row_field_value(cls, row, field_names):
        for field_name in field_names:
            value = cls._row_field_value(row, field_name)
            if cls._display_text(value):
                return value
        return None

    @staticmethod
    def _scope_filter_alias_kw():
        try:
            parameters = inspect.signature(parse_filter_expression).parameters
        except (TypeError, ValueError):
            return None

        for name in ("aliases", "field_aliases", "column_aliases"):
            if name in parameters:
                return name
        if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
            return "aliases"
        return None

    @classmethod
    def _scope_filter_field_aliases(cls, columns):
        column_lookup = {str(column).casefold(): str(column) for column in columns}
        aliases = {}
        for alias, candidate_columns in _SCOPE_FILTER_ALIAS_CANDIDATES:
            display_column = _SCOPE_FILTER_DISPLAY_COLUMNS.get(alias)
            resolved_display_column = column_lookup.get(str(display_column or "").casefold())
            if resolved_display_column:
                aliases[alias] = resolved_display_column
                continue
            for candidate_column in candidate_columns:
                resolved_column = column_lookup.get(str(candidate_column).casefold())
                if resolved_column:
                    aliases[alias] = resolved_column
                    break
        return aliases

    @classmethod
    def _normalize_scope_filter_aliases(cls, expression, aliases):
        if not aliases:
            return expression

        alias_lookup = {str(alias).casefold(): str(column) for alias, column in aliases.items()}
        parts = _SCOPE_FILTER_TERM_SPLIT_RE.split(str(expression or ""))
        normalized_parts = []
        for part in parts:
            if _SCOPE_FILTER_TERM_SPLIT_RE.fullmatch(part or ""):
                normalized_parts.append(part)
                continue

            match = _SCOPE_FILTER_FIELD_RE.match(part or "")
            if match is None:
                normalized_parts.append(part)
                continue

            requested_field = match.group("field").strip()
            resolved_field = alias_lookup.get(requested_field.casefold())
            if not resolved_field:
                normalized_parts.append(part)
                continue

            normalized_parts.append(
                f"{match.group('leading')}{resolved_field}{match.group('operator')}{part[match.end():]}"
            )
        return "".join(normalized_parts)

    @classmethod
    def _parse_scope_filter_expression(cls, expression, columns):
        aliases = cls._scope_filter_field_aliases(columns)
        alias_kw = cls._scope_filter_alias_kw()
        if alias_kw:
            return parse_filter_expression(expression, columns, **{alias_kw: aliases})
        normalized_expression = cls._normalize_scope_filter_aliases(expression, aliases)
        return parse_filter_expression(normalized_expression, columns)

    @classmethod
    def _scope_filter_error_text(cls, exc):
        return f"Scope: invalid filter ({exc}). Fields: {_SCOPE_FILTER_FIELD_SUGGESTIONS}"

    @classmethod
    def _display_filter_series(cls, data_frame, field_names):
        values = pd.Series("", index=data_frame.index, dtype="object")
        for field_name in field_names:
            if field_name not in data_frame.columns:
                continue
            candidate_values = data_frame[field_name].map(cls._display_text)
            values = values.mask(values.eq(""), candidate_values)
        return values

    @classmethod
    def _scope_filter_dataframe(cls, data_frame):
        if not isinstance(data_frame, pd.DataFrame):
            return pd.DataFrame()

        filter_frame = data_frame.copy()
        for column, field_names in _SCOPE_FILTER_DISPLAY_FIELD_SPECS.items():
            filter_frame[column] = cls._display_filter_series(data_frame, field_names)
        filter_frame[_SCOPE_FILTER_DISPLAY_COLUMNS["Status"]] = pd.Series(
            (cls._status_filter_text(row) for row in data_frame.itertuples(index=False)),
            index=data_frame.index,
            dtype="object",
        )
        return filter_frame

    @classmethod
    def _status_filter_text(cls, row):
        status_code = cls._display_text(cls._row_field_value(row, 'STATUS_CODE'))
        has_nok = cls._row_field_value(row, 'HAS_NOK')
        nok_count = cls._display_text(cls._row_field_value(row, 'NOK_COUNT'))

        if status_code:
            return status_code.upper()
        if has_nok is not None and cls._display_text(has_nok) != "":
            return "NOK" if cls._truthy_text(has_nok) else "OK"
        if nok_count and nok_count not in {"0", "0.0"}:
            return "NOK"
        return ""

    def _status_display_text(self, row):
        status_text = self._status_filter_text(row)
        nok_count = self._display_text(self._row_field_value(row, 'NOK_COUNT'))

        if status_text and nok_count and nok_count not in {"0", "0.0"}:
            return f"{status_text} ({nok_count})"
        return status_text

    def _part_display_label(self, row):
        tokens = []
        sample_number = self._display_text(self._row_field_value(row, 'SAMPLE_NUMBER'))
        if sample_number:
            tokens.append(f"Sample: {sample_number}")

        date_value = self._display_text(self._row_field_value(row, 'DATE'))
        if date_value:
            tokens.append(f"Date: {date_value}")

        part_name = self._display_text(self._row_field_value(row, 'PART_NAME'))
        if part_name:
            tokens.append(f"Part: {part_name}")

        supplier_name = self._display_text(
            self._first_row_field_value(row, ('SUPPLIER', 'Supplier', 'supplier', 'SUPPLIER_NAME'))
        )
        if supplier_name:
            tokens.append(f"Supplier: {supplier_name}")

        revision = self._display_text(self._row_field_value(row, 'REVISION'))
        if revision:
            tokens.append(f"Rev: {revision}")

        template_variant = self._display_text(self._row_field_value(row, 'TEMPLATE_VARIANT'))
        if template_variant:
            tokens.append(f"Variant: {template_variant}")

        status_text = self._status_display_text(row)
        if status_text:
            tokens.append(f"Status: {status_text}")

        operator_name = self._display_text(self._row_field_value(row, 'OPERATOR_NAME'))
        if operator_name:
            tokens.append(f"Op: {operator_name}")

        filename = self._display_text(self._row_field_value(row, 'FILENAME'))
        if filename:
            tokens.append(f"File: {filename}")

        row_count = self._display_text(self._row_field_value(row, 'ROW_COUNT'))
        if row_count and row_count not in {"1", "1.0"}:
            tokens.append(f"Rows: {row_count}")

        return " | ".join(tokens)

    @classmethod
    def _part_search_label(cls, row):
        return cls._display_text(cls._row_field_value(row, 'PART_NAME'))

    def _scope_filter_text(self):
        scope_filter_input = self._safe_attr(self, "scope_filter_input")
        if scope_filter_input is None or not hasattr(scope_filter_input, "text"):
            return ""
        return str(scope_filter_input.text() or "").strip()

    def _invalidate_grouping_cache(self, *, filtered=True, full=True):
        if filtered:
            self._cached_filtered_grouping_dataframe = None
            self._cached_grouping_row_index = None
        if full:
            self._cached_full_grouping_row_index = None

    def _apply_scope_filter(self):
        try:
            self._applied_scope_filter_text = self._scope_filter_text()
            self._invalidate_grouping_cache(filtered=True, full=False)
            self.populate_list_widgets()
        except Exception as e:
            self.log_and_exit(e)

    def _filtered_grouping_dataframe(self):
        cached = getattr(self, "_cached_filtered_grouping_dataframe", None)
        if isinstance(cached, pd.DataFrame):
            return cached
        df = self.df if isinstance(self.df, pd.DataFrame) else pd.DataFrame()
        expression = str(getattr(self, "_applied_scope_filter_text", "") or "").strip()
        summary_label = self._safe_attr(self, "scope_filter_summary_label")
        if not expression:
            self._scope_filter_error = ""
            if summary_label is not None and hasattr(summary_label, "setText"):
                summary_label.setText(f"Scope: all rows ({len(df.index)} rows)")
                ui_foundation.set_status_variant(summary_label, "neutral")
            self._cached_filtered_grouping_dataframe = df
            return df
        try:
            filter_frame = self._scope_filter_dataframe(df)
            parsed = self._parse_scope_filter_expression(expression, filter_frame.columns)
            mask = parsed.mask(filter_frame).reindex(df.index, fill_value=False).astype(bool)
            filtered = df.loc[mask].copy()
        except (KeyError, TypeError, ValueError) as exc:
            self._scope_filter_error = str(exc)
            if summary_label is not None and hasattr(summary_label, "setText"):
                summary_label.setText(self._scope_filter_error_text(exc))
                ui_foundation.set_status_variant(summary_label, "danger")
            filtered = df.iloc[0:0].copy()
            self._cached_filtered_grouping_dataframe = filtered
            return filtered
        self._scope_filter_error = ""
        if summary_label is not None and hasattr(summary_label, "setText"):
            summary_label.setText(f"Scope: {len(filtered.index)} of {len(df.index)} rows")
            ui_foundation.set_status_variant(summary_label, "info")
        self._cached_filtered_grouping_dataframe = filtered
        return filtered

    def _current_grouping_row_index(self):
        cached = getattr(self, "_cached_grouping_row_index", None)
        if isinstance(cached, pd.DataFrame):
            return cached
        filtered = self._filtered_grouping_dataframe()
        if filtered is self.df and type(filtered) is pd.DataFrame:
            # Reuse only this revision's exact full input; keep independent result mutation.
            row_index = self._current_full_grouping_row_index().copy(deep=True)
        else:
            row_index = build_grouping_row_index(
                filtered,
                group_color_column=self.group_color_column,
            )
        self._cached_grouping_row_index = row_index
        return row_index

    def _current_full_grouping_row_index(self):
        cached = getattr(self, "_cached_full_grouping_row_index", None)
        if isinstance(cached, pd.DataFrame):
            return cached
        df = self.df if isinstance(self.df, pd.DataFrame) else pd.DataFrame()
        row_index = build_grouping_row_index(
            df,
            group_color_column=self.group_color_column,
        )
        self._cached_full_grouping_row_index = row_index
        return row_index

    def _cached_grouping_row_index_for_selection(self, *, filtered=True):
        cache_name = "_cached_grouping_row_index" if filtered else "_cached_full_grouping_row_index"
        cached = getattr(self, cache_name, None)
        if isinstance(cached, pd.DataFrame):
            return cached
        if isinstance(getattr(self, "df", None), pd.DataFrame):
            return self._current_grouping_row_index() if filtered else self._current_full_grouping_row_index()
        return None

    def _grouping_row_index(self, *, selected_reference=None, selected_group=None, row_index=None):
        if row_index is None:
            rows_df = self._current_grouping_row_index()
        else:
            rows_df = row_index.copy()
        if rows_df is None or rows_df.empty:
            return rows_df
        if selected_reference:
            rows_df = self._with_reference_selection(rows_df)
            rows_df = rows_df[rows_df['_REFERENCE_SELECTION_KEY'] == str(selected_reference)]
        if selected_group:
            rows_df = rows_df[rows_df['GROUP'].astype(str) == str(selected_group)]
        return rows_df

    @staticmethod
    def _with_reference_selection(rows_df):
        """Give missing references a report-scoped UI key without changing REFERENCE."""
        selected = rows_df.copy()
        reference = selected['REFERENCE'].astype('string')
        missing = reference.isna() | reference.str.strip().eq('').fillna(False)
        report_identity = 'REPORT_ID' if 'REPORT_ID' in selected.columns else 'GROUP_KEY'
        report_ids = selected[report_identity].astype('string')
        selected['_REFERENCE_SELECTION_KEY'] = reference.fillna('')
        selected['_REFERENCE_SELECTION_LABEL'] = reference.fillna('')
        selected.loc[missing, '_REFERENCE_SELECTION_KEY'] = (
            '\x1fmissing-report:' + report_ids[missing]
        )
        selected.loc[missing, '_REFERENCE_SELECTION_LABEL'] = (
            'Report ' + report_ids[missing] + ' (no reference)'
        )
        return selected

    def _add_list_limit_marker(self, list_widget, total_rows, *, hint="Narrow the filter/search."):
        remaining = int(total_rows) - _GROUPING_LIST_PREVIEW_LIMIT
        if remaining <= 0:
            return
        item = QListWidgetItem(f"… {remaining:,} more matches. {hint}")
        item.setData(Qt.ItemDataRole.UserRole, None)
        if hasattr(item, "setFlags"):
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        list_widget.addItem(item)

    def _populate_part_list(self, selected_reference=None, *, row_index=None):
        rows_df = self._grouping_row_index(selected_reference=selected_reference, row_index=row_index)
        self._part_search_scope = rows_df
        self._apply_list_theme_styles()
        search = self._safe_attr(self, "part_search_input")
        self._render_part_matches(self.part_list, rows_df, search.text() if search is not None else "")


    def _populate_part_group_list(self, selected_group=None, *, row_index=None):
        rows_df = self._grouping_row_index(selected_group=selected_group, row_index=row_index)
        self._assigned_search_scope = rows_df
        self._apply_list_theme_styles()
        search = self._safe_attr(self, "part_group_search_input")
        self._render_part_matches(self.part_group_list, rows_df, search.text() if search is not None else "")

    @staticmethod
    def _matching_part_preview(rows_df, search_text):
        needle = str(search_text or "").strip().casefold()
        if not needle or rows_df.empty:
            return rows_df.head(_GROUPING_LIST_PREVIEW_LIMIT), len(rows_df)
        matches = pd.Series(False, index=rows_df.index)
        for field in _PART_SEARCH_FIELDS:
            if field in rows_df:
                values = rows_df[field].astype("string").str.casefold()
                matches |= values.str.contains(needle, regex=False, na=False)
        positions = matches.to_numpy().nonzero()[0]
        return rows_df.iloc[positions[:_GROUPING_LIST_PREVIEW_LIMIT]], len(positions)

    def _render_part_matches(self, list_widget, rows_df, search_text, *, preserve_selection=False):
        rows, total = self._matching_part_preview(rows_df, search_text)
        selected = set(self._selected_part_keys_from_list(list_widget)) if preserve_selection else set()
        blocked = list_widget.blockSignals(True) if hasattr(list_widget, "blockSignals") else None
        try:
            list_widget.clear()
            for row in rows.itertuples(index=False):
                item = QListWidgetItem(f"Group: {row.GROUP} | {self._part_display_label(row)}")
                item.setData(Qt.ItemDataRole.UserRole, row.GROUP_KEY)
                item.setData(_GROUPING_SEARCH_ROLE, self._part_search_label(row))
                self._apply_item_color(item, self._group_color_for_row(row))
                list_widget.addItem(item)
                if row.GROUP_KEY in selected:
                    item.setSelected(True)
            self._add_list_limit_marker(list_widget, total, hint="Search by part, sample, or file to narrow the list.")
        finally:
            if blocked is not None:
                list_widget.blockSignals(blocked)
        self._describe_part_preview(list_widget, len(rows), total)

    @staticmethod
    def _mark_selected_parts(selected, deselected):
        # Only touch changed rows. Filtering and assignment use separate, stable data roles.
        for change, prefix in ((deselected, ""), (selected, "Selected · ")):
            for index in change.indexes():
                text = index.data()
                if isinstance(text, str):
                    index.model().setData(index, prefix + text.removeprefix("Selected · "))

    def _describe_part_preview(self, list_widget, shown, total):
        assigned = list_widget is self._safe_attr(self, "part_group_list")
        title = "Parts in selected group" if assigned else "Parts"
        label = self._safe_attr(self, "part_group_label" if assigned else "part_label")
        if label is not None:
            label.setText(f"{title} ({shown:,} of {total:,} matches):")
            list_widget.setAccessibleDescription(f"Showing {shown:,} of {total:,} matching reports.")

    @staticmethod
    def _group_display_label(group_name, sample_size, *, display_index=None, default_group=None):
        group_name = str(group_name)
        if default_group is not None and group_name == str(default_group):
            return f"{group_name} (n={sample_size})"
        if display_index is not None:
            return f"{group_name} [{int(display_index)}] (n={sample_size})"
        return f"{group_name} (n={sample_size})"

    @staticmethod
    def _reference_display_label(reference_name, sample_size):
        return f"{reference_name} (n={sample_size})"

    def _selected_group_name(self):
        groups_list = self._safe_attr(self, "groups_list")
        if groups_list is None or not hasattr(groups_list, "currentItem"):
            return None

        selected = groups_list.currentItem()
        if selected is None:
            return None

        item_data_role = getattr(Qt, "ItemDataRole", None)
        user_role = getattr(item_data_role, "UserRole", None)
        canonical_name = selected.data(user_role) if user_role is not None and hasattr(selected, "data") else None
        if canonical_name:
            return str(canonical_name)

        display_name = selected.text()
        return self._group_display_to_name.get(display_name, display_name)

    def _selected_reference_name(self):
        reference_list = self._safe_attr(self, 'reference_list')
        if reference_list is None or not hasattr(reference_list, 'currentItem'):
            return None

        selected = reference_list.currentItem()
        if selected is None:
            return None

        item_data_role = getattr(Qt, "ItemDataRole", None)
        user_role = getattr(item_data_role, "UserRole", None)
        canonical_name = selected.data(user_role) if user_role is not None and hasattr(selected, "data") else None
        if canonical_name:
            return str(canonical_name)

        display_name = selected.text()
        reference_display_to_name = getattr(self, "_reference_display_to_name", {})
        return reference_display_to_name.get(display_name, display_name)

    def _reassign_group_keys_to_default(self, selected_part_keys, preferred_group_name=None, preferred_reference_name=None):
        did_reassign = reassign_group_keys_to_default(
            self.df,
            selected_part_keys=selected_part_keys,
            default_group=self.default_group,
            group_color_column=self.group_color_column,
            default_group_color=self.default_group_color,
        )
        if did_reassign:
            self._invalidate_grouping_cache()

        try:
            self.populate_list_widgets(
                preferred_group_name=preferred_group_name,
                preferred_reference_name=preferred_reference_name,
            )
        except TypeError:
            # Compatibility for tests/stubs that override populate_list_widgets
            # with the historical single-parameter signature.
            self.populate_list_widgets(preferred_group_name=preferred_group_name)
        set_available(self.remove_from_group_button, False, "Select members of a non-default group.")
        return did_reassign

    def populate_list_widgets(self, preferred_group_name=None, preferred_reference_name=None):
        """Handle `populate_list_widgets` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        signal_blockers = []
        try:
            widgets = [self._safe_attr(self, name) for name in (
                'reference_list', 'part_list', 'all_parts_list', 'groups_list', 'part_group_list',
            )]
            if QListWidget.__module__ == 'PyQt6.QtWidgets' and all(
                isinstance(widget, QListWidget) for widget in widgets
            ):
                try:
                    from PyQt6.QtCore import QSignalBlocker
                except ImportError:
                    pass  # Preserve the general population path when the binding lacks it.
                else:
                    for widget in widgets:
                        signal_blockers.append(QSignalBlocker(widget))
            self._apply_list_theme_styles()
            self._ensure_group_color_integrity()
            row_index = self._with_reference_selection(self._grouping_row_index())
            group_row_index = self._current_full_grouping_row_index()
            unique_groups = group_row_index["GROUP"].unique()
            self._group_display_to_name = {}
            self._reference_display_to_name = {}

            # Populate reference_list
            self.reference_list.clear()
            reference_counts = (
                row_index.groupby(
                    ['_REFERENCE_SELECTION_KEY', '_REFERENCE_SELECTION_LABEL'],
                    sort=False,
                    dropna=False,
                )["GROUP_KEY"]
                .nunique()
                .reset_index(name="sample_size")
            )
            unique_references = reference_counts['_REFERENCE_SELECTION_KEY'].tolist()
            self._reference_key_to_label = dict(zip(
                reference_counts['_REFERENCE_SELECTION_KEY'],
                reference_counts['_REFERENCE_SELECTION_LABEL'],
            ))
            for record in reference_counts.head(_GROUPING_LIST_PREVIEW_LIMIT).to_dict('records'):
                reference_name = record['_REFERENCE_SELECTION_KEY']
                display_label = self._reference_display_label(
                    record['_REFERENCE_SELECTION_LABEL'], int(record['sample_size'])
                )
                item = QListWidgetItem(display_label)
                item.setData(Qt.ItemDataRole.UserRole, reference_name)
                self._reference_display_to_name[display_label] = reference_name
                self.reference_list.addItem(item)
            self._add_list_limit_marker(self.reference_list, len(reference_counts.index))

            # Select the first item in the reference_list by default
            if self.reference_list.count() > 0:
                preferred_reference_index = 0
                if preferred_reference_name in unique_references:
                    preferred_reference_index = unique_references.index(preferred_reference_name)
                if preferred_reference_index >= self.reference_list.count():
                    preferred_reference_index = 0
                self.reference_list.setCurrentRow(preferred_reference_index)

            # Use clear and addItems for the rest of the lists
            if not signal_blockers:
                selected_reference = self._selected_reference_name()
                try:
                    self._populate_part_list(selected_reference, row_index=row_index)
                except TypeError:
                    self._populate_part_list(selected_reference)

            self.all_parts_list.clear()
            if 'SAMPLE_NUMBER' in row_index.columns:
                sample_counts = row_index.groupby("SAMPLE_NUMBER", sort=False, dropna=False)["GROUP_KEY"].nunique()
                self.all_parts_list.addItems(
                    f"{sample_number} (n={int(sample_size)})"
                    for sample_number, sample_size in sample_counts.head(_GROUPING_LIST_PREVIEW_LIMIT).items()
                )
                self._add_list_limit_marker(self.all_parts_list, len(sample_counts.index))

            group_names = list(map(str, unique_groups))
            self.groups_list.clear()
            non_default_group_index = 0
            for group_name in group_names:
                sample_size = int(group_row_index[group_row_index['GROUP'] == group_name]['GROUP_KEY'].nunique())
                display_index = None
                if group_name != self.default_group:
                    non_default_group_index += 1
                    display_index = non_default_group_index
                display_label = self._group_display_label(
                    group_name,
                    sample_size,
                    display_index=display_index,
                    default_group=self.default_group,
                )
                item = QListWidgetItem(display_label)
                item.setData(Qt.ItemDataRole.UserRole, group_name)
                self._group_display_to_name[display_label] = group_name
                group_color = self.default_group_color
                if group_name != self.default_group:
                    group_rows = group_row_index[group_row_index['GROUP'] == group_name]
                    if not group_rows.empty:
                        group_color = str(group_rows[self.group_color_column].iloc[-1])
                self._apply_item_color(item, group_color)
                self.groups_list.addItem(item)

            # Select the first item in the groups_list by default
            if self.groups_list.count() > 0:
                preferred_group_index = 0
                if preferred_group_name in group_names:
                    preferred_group_index = group_names.index(preferred_group_name)
                self.groups_list.setCurrentRow(preferred_group_index)
            if signal_blockers:
                self.on_reference_selection_changed()
                self.on_group_selection_changed()
            else:
                selected_group = self._selected_group_name()
                try:
                    self._populate_part_group_list(selected_group, row_index=group_row_index)
                except TypeError:
                    self._populate_part_group_list(selected_group)
            self._refresh_selection_summary()
        except Exception as e:
            self.log_and_exit(e)
        finally:
            for blocker in reversed(signal_blockers):
                blocker.unblock()

    def search_list_widgets(self, list_widget, search_text):
        """Handle `search_list_widgets` for `DataGrouping`.

        Args:
            list_widget (object): Method input value.
            search_text (object): Method input value.

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            if self._search_part_rows(list_widget, search_text):
                return
            canonical_text_getter = self._search_text_getter_for_list(list_widget)
            self._list_selection_utils.preserve_selection_during_filter(
                list_widget,
                search_text,
                canonical_text_getter=canonical_text_getter,
                include_item_text=self._include_item_text_for_search(list_widget),
            )
        except Exception as e:
            self.log_and_exit(e)

    def _search_part_rows(self, list_widget, search_text):
        if list_widget is self._safe_attr(self, "part_list"):
            scope = self._safe_attr(self, "_part_search_scope")
            summary = self.on_part_selection_changed
        elif list_widget is self._safe_attr(self, "part_group_list"):
            scope = self._safe_attr(self, "_assigned_search_scope")
            summary = self.on_part_group_selection_changed
        else:
            return False
        if scope is None:
            return False
        self._render_part_matches(list_widget, scope, search_text, preserve_selection=True)
        summary()
        return True

    def _search_text_getter_for_list(self, list_widget):
        part_lists = (
            self._safe_attr(self, "part_list"),
            self._safe_attr(self, "part_group_list"),
        )
        role = (
            _GROUPING_SEARCH_ROLE
            if any(list_widget is managed_list for managed_list in part_lists)
            else Qt.ItemDataRole.UserRole
        )
        return lambda item: item.data(role)

    def _include_item_text_for_search(self, list_widget):
        managed_lists = (
            self._safe_attr(self, "reference_list"),
            self._safe_attr(self, "part_list"),
            self._safe_attr(self, "groups_list"),
            self._safe_attr(self, "part_group_list"),
        )
        return not any(list_widget is managed_list for managed_list in managed_lists)

    def on_reference_selection_changed(self):
        """Handle `on_reference_selection_changed` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            selected_reference = self._selected_reference_name()
            row_index = self._cached_grouping_row_index_for_selection(filtered=True)
            try:
                if row_index is None:
                    self._populate_part_list(selected_reference)
                else:
                    self._populate_part_list(selected_reference, row_index=row_index)
            except TypeError:
                self._populate_part_list(selected_reference)
            set_available(
                self.create_group_button, self._has_groupable_selection(),
                "Select records to assign to a group.",
            )
            self._refresh_selection_summary()
        except Exception as e:
            self.log_and_exit(e)

    def on_part_selection_changed(self):
        """Handle `on_part_selection_changed` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            set_available(
                self.create_group_button, self._has_groupable_selection(),
                "Select records to assign to a group.",
            )
            self._refresh_selection_summary()
        except Exception as e:
            self.log_and_exit(e)

    def on_part_item_double_clicked(self, item):
        """Open create-group flow when a part row is double-clicked."""

        try:
            if item is None:
                return
            self.create_group()
        except Exception as e:
            self.log_and_exit(e)

    def on_reference_item_double_clicked(self, item):
        """Open create-group flow for the selected reference."""

        try:
            if item is None:
                return
            self._create_group_from_selected_reference()
        except Exception as e:
            self.log_and_exit(e)

    def on_group_selection_changed(self):
        """Handle `on_group_selection_changed` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            selected_group_name = self._selected_group_name()
            row_index = self._cached_grouping_row_index_for_selection(filtered=False)
            try:
                if row_index is None:
                    self._populate_part_group_list(selected_group_name)
                else:
                    self._populate_part_group_list(selected_group_name, row_index=row_index)
            except TypeError:
                self._populate_part_group_list(selected_group_name)

            selected_group = self.groups_list.currentItem() is not None
            is_default_group = selected_group_name == self.default_group
            set_available(self.rename_group_button, selected_group, "Select a group to rename.")
            set_available(
                self.delete_group_button, selected_group and not is_default_group,
                "Select a non-default group to delete.",
            )

            selected_part_group = self.part_group_list.currentItem() is not None
            set_available(
                self.remove_from_group_button, selected_group and not is_default_group and selected_part_group,
                "Select members of a non-default group.",
            )
            set_available(
                self.create_group_button, self._has_groupable_selection(),
                "Select records to assign to a group.",
            )
            self._refresh_selection_summary()
        except Exception as e:
            self.log_and_exit(e)

    def on_group_item_double_clicked(self, item):
        """Open rename flow when a group is double-clicked."""

        try:
            if item is None:
                return
            self.rename_group()
        except Exception as e:
            self.log_and_exit(e)

    def on_part_group_selection_changed(self):
        """Handle `on_part_group_selection_changed` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            selected_part_group = self.part_group_list.currentItem() is not None
            selected_group_name = self._selected_group_name()
            set_available(
                self.remove_from_group_button, selected_part_group and selected_group_name != self.default_group,
                "Select members of a non-default group.",
            )
            set_available(
                self.create_group_button, self._has_groupable_selection(),
                "Select records to assign to a group.",
            )
            self._refresh_selection_summary()
        except Exception as e:
            self.log_and_exit(e)

    def _selected_part_keys_from_list(self, list_widget):
        if list_widget is None or not hasattr(list_widget, "selectedItems"):
            return []
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for item in list_widget.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole)
        ]

    def _selected_groupable_part_keys(self):
        for name in ("part_list", "part_group_list"):
            if self._list_or_viewport_has_focus(self._safe_attr(self, name)):
                self._last_active_part_pane = name
        active = self._safe_attr(self, "_last_active_part_pane")
        if active in ("part_list", "part_group_list"):
            active_keys = self._selected_part_keys_from_list(self._safe_attr(self, active))
            if active_keys:
                return active_keys
            self._last_active_part_pane = None
        part_keys = self._selected_part_keys_from_list(self._safe_attr(self, "part_list"))
        group_part_keys = self._selected_part_keys_from_list(self._safe_attr(self, "part_group_list"))
        if part_keys:
            self._last_active_part_pane = "part_list"
            return part_keys
        if group_part_keys:
            self._last_active_part_pane = "part_group_list"
        return group_part_keys

    def _has_groupable_selection(self):
        return bool(self._selected_groupable_part_keys())

    def eventFilter(self, watched, event):
        """Remember the last parts pane before focus moves to an action button."""
        if QEvent is not None and event.type() in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonPress):
            for name in ("part_list", "part_group_list"):
                pane = self._safe_attr(self, name)
                if pane is not None and (watched is pane or watched is pane.viewport()):
                    self._last_active_part_pane = name
        return super().eventFilter(watched, event)

    def create_group(self, initial_group_name=""):
        """Handle `create_group` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            selected_reference = self._selected_reference_name()
            target_group_keys = self._selected_groupable_part_keys()
            if not target_group_keys:
                return

            default_name = (initial_group_name or "").strip()
            if not default_name:
                selected_group = (self._selected_group_name() or "").strip()
                if selected_group and selected_group != self.default_group:
                    default_name = selected_group
            source = ("Parts in selected group" if self._safe_attr(self, "_last_active_part_pane") == "part_group_list"
                      else "Parts in selected reference")
            from metroliza.ui.workflow_accessibility import restore_focus

            invoker = QtWidgets.QApplication.focusWidget()
            new_group_name, ok_pressed = QInputDialog.getText(
                self,
                "New group",
                f"Enter group name for {len(target_group_keys)} selected parts from {source}:",
                text=default_name,
            )
            restore_focus(invoker)
            new_group_name = (new_group_name or "").strip()

            if ok_pressed and target_group_keys and new_group_name:
                group_exists = bool((self.df['GROUP'] == new_group_name).any())
                group_assignment_changes = bool(
                    (self.df.loc[self.df['GROUP_KEY'].isin(target_group_keys), 'GROUP']
                     != new_group_name).any()
                )
                assigned_color = self._next_group_color() if not group_exists else self.df.loc[self.df['GROUP'] == new_group_name, self.group_color_column].iloc[-1]
                # Update the dataframe with the new group information
                self.df.loc[
                    self.df['GROUP_KEY'].isin(target_group_keys),
                    'GROUP'
                ] = new_group_name
                self.df.loc[
                    self.df['GROUP_KEY'].isin(target_group_keys),
                    self.group_color_column
                ] = assigned_color
                self._invalidate_grouping_cache()
                if not group_exists:
                    _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUP_CREATED)
                elif group_assignment_changes:
                    _record_grouping_action(
                        BugReportAction.WORKFLOW_EXPORT_GROUP_MEMBERS_ASSIGNED
                    )

            preferred_group_name = new_group_name if ok_pressed and target_group_keys and new_group_name else None
            try:
                self.populate_list_widgets(
                    preferred_group_name=preferred_group_name,
                    preferred_reference_name=selected_reference,
                )
            except TypeError:
                self.populate_list_widgets()
            set_available(self.remove_from_group_button, False, "Select members of a non-default group.")
        except Exception as e:
            self.log_and_exit(e)

    def rename_group(self):
        """Handle `rename_group` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            from metroliza.ui.workflow_accessibility import restore_focus

            selected_group = self._selected_group_name()
            invoker = QtWidgets.QApplication.focusWidget()
            new_group_name, ok_pressed = QInputDialog.getText(self, "Rename group", f"Enter new name for '{selected_group}':")
            restore_focus(invoker)
            new_group_name = (new_group_name or "").strip()
            if not ok_pressed or not selected_group or not new_group_name or new_group_name == str(selected_group).strip():
                return
            # Group identity is case-sensitive, matching create/add and SQL scope.
            existing_names = set(self.df['GROUP'].dropna().astype(str))
            existing_names.add(str(self.default_group))
            existing_names.update((self._safe_attr(self, "_group_display_to_name") or {}).values())
            if new_group_name in map(str.strip, existing_names):
                QMessageBox.warning(self, "Group name already exists", f"A group named '{new_group_name}' already exists.")
                return

            if ok_pressed and selected_group and new_group_name:
                existing_color = self.df.loc[self.df['GROUP'] == selected_group, self.group_color_column].iloc[-1]
                # Update the dataframe with the new group name
                self.df.loc[self.df['GROUP'] == selected_group, 'GROUP'] = new_group_name
                self.df.loc[self.df['GROUP'] == new_group_name, self.group_color_column] = existing_color
                if selected_group == self.default_group:
                    self.default_group = str(new_group_name)
                    default_color = getattr(self, 'default_group_color', existing_color)
                    self.df.loc[self.df['GROUP'] == self.default_group, self.group_color_column] = default_color
                self._invalidate_grouping_cache()
                _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUP_RENAMED)

            self.populate_list_widgets()
            set_available(self.remove_from_group_button, False, "Select members of a non-default group.")
        except Exception as e:
            self.log_and_exit(e)

    def remove_from_group(self):
        """Handle `remove_from_group` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            self._delete_selected_parts_from_group()
        except Exception as e:
            self.log_and_exit(e)

    def _delete_selected_parts_from_group(self):
        selected_part_keys = [
            item.data(Qt.ItemDataRole.UserRole)
            for item in self.part_group_list.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole)
        ]
        selected_group = self._selected_group_name()
        selected_reference = self._selected_reference_name()

        if selected_group is None or not selected_part_keys:
            return False

        did_reassign = self._reassign_group_keys_to_default(
            selected_part_keys,
            preferred_group_name=selected_group,
            preferred_reference_name=selected_reference,
        )
        if did_reassign:
            _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUP_MEMBERS_UNASSIGNED)
        return did_reassign

    def _delete_selected_parts_from_part_list(self):
        selected_part_keys = [
            item.data(Qt.ItemDataRole.UserRole)
            for item in self.part_list.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole)
        ]
        did_reassign = self._reassign_group_keys_to_default(
            selected_part_keys,
            preferred_group_name=self._selected_group_name(),
            preferred_reference_name=self._selected_reference_name(),
        )
        if did_reassign:
            _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUP_MEMBERS_UNASSIGNED)
        return did_reassign

    @staticmethod
    def _list_or_viewport_has_focus(list_widget):
        if list_widget is None:
            return False
        if hasattr(list_widget, "hasFocus") and list_widget.hasFocus():
            return True
        if hasattr(list_widget, "viewport") and list_widget.viewport() is not None:
            return bool(list_widget.viewport().hasFocus())
        return False

    def _create_group_from_selected_reference(self):
        reference_name = self._selected_reference_name()
        self._select_visible_parts_for_grouping()
        self._last_active_part_pane = "part_list"
        self.create_group(initial_group_name=self._suggested_scope_group_name(reference_name))

    def _suggested_scope_group_name(self, reference_name=None):
        parent_method = getattr(self, "parent", None)
        parent = parent_method() if callable(parent_method) else None
        filter_state = getattr(parent, "filter_state", None) if parent is not None else None
        headers = tuple(getattr(filter_state, "header_values", ()) or ()) if filter_state is not None else ()
        references = tuple(getattr(filter_state, "reference_values", ()) or ()) if filter_state is not None else ()
        selected_reference = str(
            getattr(self, '_reference_key_to_label', {}).get(reference_name, reference_name) or ''
        ).strip()
        if not selected_reference and len(references) == 1:
            selected_reference = str(references[0]).strip()
        if selected_reference and len(headers) == 1:
            return f"{selected_reference}-{str(headers[0]).strip()}"
        return selected_reference

    def _select_visible_parts_for_grouping(self):
        part_list = self._safe_attr(self, "part_list")
        if part_list is None:
            return

        items = []
        if hasattr(part_list, "count") and hasattr(part_list, "item"):
            items = [part_list.item(row) for row in range(part_list.count())]
        elif hasattr(part_list, "_items"):
            items = list(getattr(part_list, "_items", ()) or ())

        # Only native objects without instance hooks can coalesce selection signals.
        # Custom widgets/items retain the original per-item dispatch and error order.
        native = _can_batch_native_part_selection(part_list, items)
        if native:
            previous = part_list.blockSignals(True)
            changed = False
            try:
                for item in items:
                    before = item.isSelected()
                    item.setSelected(not item.isHidden())
                    changed = changed or before != item.isSelected()
            finally:
                part_list.blockSignals(previous)
            if changed and not previous:
                part_list.itemSelectionChanged.emit()
            return

        for item in items:
            if item is None or not hasattr(item, "setSelected"):
                continue
            hidden = False
            if hasattr(item, "isHidden"):
                hidden = bool(item.isHidden())
            item.setSelected(not hidden)

    def keyPressEvent(self, event):
        """Handle keyboard shortcuts for list-driven grouping workflows."""

        shortcut_handler = getattr(self, "_grouping_shortcuts", None)
        if shortcut_handler is None:
            shortcut_handler = GroupingShortcutBindings(
                source_list=getattr(self, "part_list", None),
                reference_list=getattr(self, "reference_list", None),
                groups_list=getattr(self, "groups_list", None),
                assigned_list=getattr(self, "part_group_list", None),
                create_group=getattr(self, "create_group", None),
                create_group_from_reference=getattr(
                    self,
                    "_create_group_from_selected_reference",
                    None,
                ),
                rename_group=getattr(self, "rename_group", None),
                delete_group=getattr(self, "delete_group", None),
                remove_from_source=getattr(self, "_delete_selected_parts_from_part_list", None),
                remove_from_assigned=getattr(self, "_delete_selected_parts_from_group", None),
                focused_line_edits=(
                    (
                        getattr(self, "reference_search_input", None),
                        lambda: self.search_list_widgets(
                            self.reference_list,
                            self.reference_search_input.text(),
                        ),
                    ),
                    (
                        getattr(self, "part_search_input", None),
                        lambda: self.search_list_widgets(
                            self.part_list,
                            self.part_search_input.text(),
                        ),
                    ),
                    (
                        getattr(self, "group_search_input", None),
                        lambda: self.search_list_widgets(
                            self.groups_list,
                            self.group_search_input.text(),
                        ),
                    ),
                    (
                        getattr(self, "part_group_search_input", None),
                        lambda: self.search_list_widgets(
                            self.part_group_list,
                            self.part_group_search_input.text(),
                        ),
                    ),
                    (getattr(self, "scope_filter_input", None), getattr(self, "_apply_scope_filter", None)),
                ),
                error_handler=getattr(self, "log_and_exit", None),
                qt_namespace=Qt,
            )
        if shortcut_handler.handle_key_press(event):
            return

        super().keyPressEvent(event)

    def delete_group(self):
        """Handle `delete_group` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            # Get the selected group
            selected_group = self._selected_group_name()
            if selected_group == self.default_group:
                return

            # Create a QMessageBox with the Question icon
            confirmation = QMessageBox(QMessageBox.Icon.Question, "Delete group", "")
            confirmation.setTextFormat(Qt.TextFormat.PlainText)
            confirmation.setText(
                f"Delete group '{selected_group}' and return its records to {self.default_group}? "
                "The measurements stay unchanged."
            )

            # Add buttons to the QMessageBox
            confirmation.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)

            # Execute the QMessageBox and check the result
            confirmation.setDefaultButton(QMessageBox.StandardButton.No)
            result = confirmation.exec()

            if result == QMessageBox.StandardButton.Yes and selected_group is not None:
                # Update the dataframe with the default group value for the selected group
                self.df.loc[self.df['GROUP'] == selected_group, 'GROUP'] = self.default_group
                self.df.loc[self.df['GROUP'] == self.default_group, self.group_color_column] = self.default_group_color
                self._invalidate_grouping_cache()
                _record_grouping_action(BugReportAction.WORKFLOW_EXPORT_GROUP_DELETED)

            # Repopulate the list widgets after updating the dataframe
            self.populate_list_widgets()
            set_available(self.remove_from_group_button, False, "Select members of a non-default group.")
        except Exception as e:
            self.log_and_exit(e)

    def use_grouping(self):
        """Handle `use_grouping` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            if self.is_loading_grouping():
                return
            if bool(self._safe_attr(self, "_scope_filter_error", "")):
                self._refresh_selection_summary()
                return
            parent = self.parent()
            if getattr(parent, "_grouping_rule_source", None) is not None and not self._is_grouping_dirty():
                self.hide()
                return
            self.hide()
            committed_df = self.df.copy(deep=True)
            set_default_group_label(committed_df, self.default_group)
            if parent is not None:
                parent.set_df_for_grouping(committed_df)
                parent.set_grouping_applied(True)
            self._capture_committed_grouping_state()
        except Exception as e:
            self.log_and_exit(e)

    def dont_use_grouping(self):
        """Handle `dont_use_grouping` for `DataGrouping`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        try:
            self.hide()
            self.parent().set_df_for_grouping(None)
            self.parent().set_grouping_applied(False)
        except Exception as e:
            self.log_and_exit(e)

    def log_and_exit(self, exception, *, reraise=False):
        """Handle `log_and_exit` for `DataGrouping`.

        Args:
            exception (object): Method input value.

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        caller = inspect.stack()[1].function
        if hasattr(custom_logger, "handle_exception") and hasattr(custom_logger, "LOG_ONLY"):
            custom_logger.handle_exception(
                exception,
                behavior=custom_logger.LOG_ONLY,
                logger_name=__name__,
                context=f"DataGrouping.{caller}",
                reraise=reraise,
            )
            return
        if reraise:
            raise exception
