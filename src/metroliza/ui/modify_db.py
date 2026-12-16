"""Dialog for bulk and targeted metadata edits in the SQLite database."""

from PyQt6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QTableWidget,
    QTableWidgetItem,
    QPushButton,
    QFileDialog,
    QMessageBox,
)
import PyQt6.QtCore as QtCore
from PyQt6.QtCore import QTimer, Qt, pyqtSignal
from PyQt6 import sip
from functools import partial
from pathlib import Path
import weakref
from metroliza.ui.control_state import availability_reason, set_available
from metroliza.ui import detached_threads
import PyQt6.QtWidgets as QtWidgets
import logging
import sqlite3
from metroliza.shared.custom_logger import CustomLogger, LOG_ONLY
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
from metroliza.shared.safe_bugreport_context import ContextOperationOutcome, OptionSnapshotKind
from metroliza.reports.db import (
    execute_select_with_columns,
    quote_identifier,
    sqlite_file_identity,
)
from metroliza.reports.report_curation import (
    DETAIL_ROW_LIMIT, StoredOcrApproval, StoredOcrDecision, load_stored_report_context, report_context_projections,
)
from metroliza.reports.report_edit_service import (
    LEGACY_MEASUREMENT_FIELD_COLUMNS as EDIT_SERVICE_LEGACY_MEASUREMENT_FIELDS,
    LEGACY_REPORT_FIELD_COLUMNS as EDIT_SERVICE_LEGACY_REPORT_FIELDS,
    ReportEditExpectations,
    ReportEditService,
)
from metroliza.ui.curation_presentation import bind_button, short_value
from metroliza.ui.help_menu import attach_help_menu_to_layout
from metroliza.ui.shortcuts import install_button_commands, apply_dialog_mnemonics, bind_search_shortcut
from metroliza.ui.modify_db_records import (
    FILTER_DEBOUNCE_MS,
    RecordBusyBanner,
    RecordLoadThread,
    RecordRows,
    RecordSaveThread,
    RecordTableModel,
    RecordTableSlot,
    RecordTableView,
    cancel_load_thread,
    display_value,
    load_record_rows,
    start_load_thread,
    _NATIVE_RECORD_CLASS,
    _NATIVE_RECORD_INIT,
    _NATIVE_RECORD_START,
)
from metroliza.reports.report_repository import ReportRepository, validate_manual_number
from metroliza.reports.report_metadata_models import USER_SOURCE_TYPE
from metroliza.reports.report_metadata_review import FIELD_LABELS, OCR_ACCEPTED
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.ui.ui_foundation import (
    add_workflow_footer, apply_metroliza_theme,
    configure_dialog_button_roles,
    configure_table,
    configure_window_size,
)
from metroliza.ui.worker_progress_dialog import (
    create_delayed_worker_progress_dialog,
    dismiss_worker_progress_dialog,
)


logger = logging.getLogger(__name__)


def _record_database_edit_action(action: BugReportAction) -> None:
    try:
        _bugreport_recorder.record(action)
    except Exception:
        # Diagnostic history is best effort; an edit must keep its real outcome.
        return


def _record_database_edit_options(payload):
    """Observe only which fixed categories are present in the accepted edit."""
    try:
        normalization = payload["normalization_changes"]
        return _bugreport_recorder.record_option_snapshot(
            OptionSnapshotKind.DATABASE_EDIT,
            {
                "normalization_reference": bool(normalization.get("reference")),
                "normalization_sample_number": bool(normalization.get("sample_number")),
                "normalization_header": bool(normalization.get("header")),
                "report_updates_present": bool(payload["report_updates"] or payload.get("stored_ocr_approval")),
                "measurement_updates_present": bool(payload["measurement_updates"]),
            },
        )
    except Exception:
        # Edit values stay in the existing persistence payload only.
        return None


def _record_database_edit_outcome(token, outcome: ContextOperationOutcome) -> None:
    try:
        if token is not None:
            _bugreport_recorder.record_option_outcome(token, outcome)
    except Exception:
        return


def _stored_ocr_decision_lines(decisions: tuple[StoredOcrDecision, ...]) -> list[str]:
    if not decisions:
        return []
    lines = ["", "Stored OCR decisions"]
    for decision in decisions:
        provenance = [decision.source_type]
        if decision.region_name:
            provenance.append(decision.region_name)
        if decision.page_number is not None:
            provenance.append(f"page {decision.page_number}")
        if decision.confidence is not None:
            provenance.append(f"{round(decision.confidence * 100)}% confidence")
        value_label = "Accepted value" if decision.decision == OCR_ACCEPTED else "Suggested value"
        lines.append(
            f"{FIELD_LABELS[decision.field_name]} · {decision.decision.capitalize()} · "
            f"{value_label}: {decision.value} ({' / '.join(provenance)})"
        )
    return lines


QItemSelection = getattr(QtCore, "QItemSelection", None)
QItemSelectionModel = getattr(QtCore, "QItemSelectionModel", None)

class ModifyDB(QDialog):
    """Provide table-based editing for selected report metadata fields.

    The first tab keeps the legacy global value normalization behavior. The
    record tabs load report and measurement rows and apply changed fields
    through the repository API when available.
    """

    database_edited = pyqtSignal(str)
    database_edit_receipt = pyqtSignal(object)

    REPORT_RECORD_COLUMNS = (
        {"label": "REPORT_ID", "field": "report_id", "source": "report_id", "editable": False, "key": True},
        {"label": "REFERENCE", "field": "reference", "source": "reference", "editable": True},
        {"label": "DATE", "field": "report_date", "source": "report_date", "editable": True},
        {"label": "TIME", "field": "report_time", "source": "report_time", "editable": True},
        {"label": "PART_NAME", "field": "part_name", "source": "part_name", "editable": True},
        {"label": "REVISION", "field": "revision", "source": "revision", "editable": True},
        {"label": "SAMPLE_NUMBER", "field": "sample_number", "source": "sample_number", "editable": True},
        {"label": "OPERATOR_NAME", "field": "operator_name", "source": "operator_name", "editable": True},
        {"label": "COMMENT", "field": "comment", "source": "comment", "editable": True},
        {"label": "FILENAME", "field": "file_name", "source": "file_name", "editable": False},
        {"label": "TEMPLATE_VARIANT", "field": "template_variant", "source": "template_variant", "editable": False},
        {"label": "Source path", "field": "absolute_path", "source": "absolute_path", "editable": False},
        {"label": "Parser", "field": "parser_id", "source": "parser_id", "editable": False},
        {"label": "Parse status", "field": "parse_status", "source": "parse_status", "editable": False},
        {"label": "Metadata profile", "field": "metadata_profile", "source": "metadata_profile", "editable": False},
        {"label": "Review warnings", "field": "review_warning_count", "source": "review_warning_count", "editable": False},
        {"label": "Source ID", "field": "source_file_id", "source": "source_file_id", "editable": False, "internal": True},
    )

    MEASUREMENT_RECORD_COLUMNS = (
        {"label": "MEASUREMENT_ID", "field": "measurement_id", "source": "measurement_id", "editable": False, "key": True},
        {"label": "REPORT_ID", "field": "report_id", "source": "report_id", "editable": False},
        {"label": "HEADER", "field": "header", "source": "header", "editable": True},
        {"label": "SECTION_NAME", "field": "section_name", "source": "section_name", "editable": True},
        {"label": "FEATURE_LABEL", "field": "feature_label", "source": "feature_label", "editable": True},
        {"label": "CHARACTERISTIC_NAME", "field": "characteristic_name", "source": "characteristic_name", "editable": True},
        {
            "label": "CHARACTERISTIC_FAMILY",
            "field": "characteristic_family",
            "source": "characteristic_family",
            "editable": True,
        },
        {"label": "DESCRIPTION", "field": "description", "source": "description", "editable": True},
        {"label": "AX", "field": "ax", "source": "ax", "editable": True},
        {"label": "NOM", "field": "nominal", "source": "nominal", "editable": True, "value_type": "float"},
        {"label": "+TOL", "field": "tol_plus", "source": "tol_plus", "editable": True, "value_type": "float"},
        {"label": "-TOL", "field": "tol_minus", "source": "tol_minus", "editable": True, "value_type": "float"},
        {"label": "BONUS", "field": "bonus", "source": "bonus", "editable": True, "value_type": "float"},
        {"label": "MEAS", "field": "meas", "source": "meas", "editable": True, "value_type": "float"},
        {"label": "DEV", "field": "dev", "source": "dev", "editable": True, "value_type": "float"},
        {"label": "OUTTOL", "field": "outtol", "source": "outtol", "editable": True, "value_type": "float"},
        {"label": "STATUS_CODE", "field": "status_code", "source": "status_code", "editable": True},
    )

    MEASUREMENT_TABLE_COLUMNS = tuple(
        {**column, "source": "id"} if column["field"] == "measurement_id" else column
        for column in MEASUREMENT_RECORD_COLUMNS
    )

    LEGACY_REPORT_RECORD_COLUMNS = (
        {"label": "REPORT_ID", "field": "report_id", "source": "ID", "editable": False, "key": True},
        {"label": "REFERENCE", "field": "reference", "source": "REFERENCE", "editable": True},
        {"label": "DATE", "field": "report_date", "source": "DATE", "editable": True},
        {"label": "SAMPLE_NUMBER", "field": "sample_number", "source": "SAMPLE_NUMBER", "editable": True},
        {"label": "FILELOC", "field": "fileloc", "source": "FILELOC", "editable": False},
        {"label": "FILENAME", "field": "filename", "source": "FILENAME", "editable": False},
    )

    LEGACY_MEASUREMENT_RECORD_COLUMNS = (
        {"label": "MEASUREMENT_ID", "field": "measurement_id", "source": "ID", "editable": False, "key": True},
        {"label": "REPORT_ID", "field": "report_id", "source": "REPORT_ID", "editable": False},
        {"label": "HEADER", "field": "header", "source": "HEADER", "editable": True},
        {"label": "AX", "field": "ax", "source": "AX", "editable": True},
        {"label": "NOM", "field": "nominal", "source": "NOM", "editable": True, "value_type": "float"},
        {"label": "+TOL", "field": "tol_plus", "source": "+TOL", "editable": True, "value_type": "float"},
        {"label": "-TOL", "field": "tol_minus", "source": "-TOL", "editable": True, "value_type": "float"},
        {"label": "BONUS", "field": "bonus", "source": "BONUS", "editable": True, "value_type": "float"},
        {"label": "MEAS", "field": "meas", "source": "MEAS", "editable": True, "value_type": "float"},
        {"label": "DEV", "field": "dev", "source": "DEV", "editable": True, "value_type": "float"},
        {"label": "OUTTOL", "field": "outtol", "source": "OUTTOL", "editable": True, "value_type": "float"},
    )

    LEGACY_REPORT_FIELD_COLUMNS = EDIT_SERVICE_LEGACY_REPORT_FIELDS
    LEGACY_MEASUREMENT_FIELD_COLUMNS = EDIT_SERVICE_LEGACY_MEASUREMENT_FIELDS

    def __init__(self, parent=None, db_file="", *, modal=True):
        super().__init__(parent)
        self.setWindowTitle("Modify Database")
        if parent is not None and hasattr(parent, "windowIcon"):
            self.setWindowIcon(parent.windowIcon())
        configure_window_size(self, minimum=(680, 480), initial=(1100, 650))
        self.setModal(modal)

        self.db_file = db_file
        self.database_change_allowed = None
        self.undo_data = {}
        self._measurement_report_id = None
        self._dirty_normalize_rows = {}
        self._last_clicked_row_by_table = {}
        self._record_slots = []
        self._storage_flavor = "current"
        self._changes_committed = False
        self._discard_confirmed = False
        self._safe_report_open_recorded = False
        self.report_warnings_filter = None
        self.report_details_button = None

        self.setup_ui()

    @staticmethod
    def _multi_selection_mode():
        selection_mode_enum = getattr(getattr(QtWidgets, "QAbstractItemView", None), "SelectionMode", None)
        return getattr(selection_mode_enum, "MultiSelection", 2)

    @staticmethod
    def _select_rows_behavior():
        selection_behavior_enum = getattr(getattr(QtWidgets, "QAbstractItemView", None), "SelectionBehavior", None)
        return getattr(selection_behavior_enum, "SelectRows", 1)

    @staticmethod
    def _keyboard_modifiers():
        app_cls = getattr(QtWidgets, "QApplication", None)
        if app_cls is None or not hasattr(app_cls, "keyboardModifiers"):
            return 0
        return app_cls.keyboardModifiers()

    @staticmethod
    def _shift_modifier_flag():
        keyboard_modifier_enum = getattr(Qt, "KeyboardModifier", None)
        return getattr(keyboard_modifier_enum, "ShiftModifier", 0)

    def setup_ui(self):
        try:
            self.create_widgets()
            self.arrange_layout()
            self.connect_signals()
            self._refresh_pending_status()
            apply_dialog_mnemonics(self, "modify")
            install_button_commands(self, "modify")
            self.apply_action = bind_button(self, self.apply_button, "Ctrl+S")
            self.close_action = bind_button(self, self.cancel_button, "Ctrl+W")
            self.search_action = bind_search_shortcut(self, [
                (self.reference_filter_edit, self.reference_table),
                (self.part_number_filter_edit, self.part_number_table),
                (self.header_filter_edit, self.header_table),
                (self.report_filter_edit, self.report_records_table),
                (self.measurement_filter_edit, self.measurement_records_table),
            ])
            apply_metroliza_theme(self)
            if self.db_file:
                ModifyDB._refresh_tables_for_view(self)
        except Exception as e:
            self.log_and_exit(e)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._safe_report_open_recorded:
            self._safe_report_open_recorded = True
            _record_database_edit_action(BugReportAction.WORKFLOW_DATABASE_EDIT_OPENED)

    def create_widgets(self):
        try:
            self.reference_filter_edit = QtWidgets.QLineEdit()
            self.reference_filter_edit.setPlaceholderText("Search references [Ctrl+F]")
            self.reference_table = self._create_normalize_table()

            self.part_number_filter_edit = QtWidgets.QLineEdit()
            self.part_number_filter_edit.setPlaceholderText("Search sample numbers [Ctrl+F]")
            self.part_number_table = self._create_normalize_table()

            self.header_filter_edit = QtWidgets.QLineEdit()
            self.header_filter_edit.setPlaceholderText("Search headers [Ctrl+F]")
            self.header_table = self._create_normalize_table()

            self.tab_widget = QtWidgets.QTabWidget()
            self.normalize_tab = QtWidgets.QWidget()
            self.normalize_tab_widget = QtWidgets.QTabWidget()
            self.report_records_tab = QtWidgets.QWidget()
            self.measurement_rows_tab = QtWidgets.QWidget()

            self.report_filter_edit = QtWidgets.QLineEdit()
            self.report_filter_edit.setPlaceholderText("Filter report records [Ctrl+F]")
            self.report_records_table = self._create_record_table()
            self.report_busy_banner = RecordBusyBanner("Loading report records...")

            self.measurement_filter_edit = QtWidgets.QLineEdit()
            self.measurement_filter_edit.setPlaceholderText("Filter measurement rows [Ctrl+F]")
            self.measurement_records_table = self._create_record_table()
            self.measurement_busy_banner = RecordBusyBanner("Loading measurement rows...")
            self._record_slots = [
                self._create_record_slot(
                    "report", self.report_records_tab, self.report_records_table,
                    self.report_filter_edit, self.report_busy_banner,
                ),
                self._create_record_slot(
                    "measurement", self.measurement_rows_tab, self.measurement_records_table,
                    self.measurement_filter_edit, self.measurement_busy_banner,
                ),
            ]

            # Save still requires explicit confirmation.
            self.select_db_button = QPushButton("Select database")
            self.apply_button = QPushButton("Save changes")
            if not self.db_file:
                set_available(self.apply_button, False, "Select a database before saving changes.")
            self.rename_normalized_button = QPushButton("Rename selected")
            self.show_measurements_button = QPushButton("Show measurements")
            self.show_all_measurements_button = QPushButton("Show all measurements")
            self.measurement_scope_label = QtWidgets.QLabel("All measurements")
            set_available(self.show_all_measurements_button, False, "The view already includes all reports.")
            set_available(self.show_measurements_button, False, "Select a report first.")
            self.undo_button = QPushButton("Undo last change")
            self.cancel_button = QPushButton("Close")
            self.pending_label = QtWidgets.QLabel("Draft: no pending changes. Save requires confirmation. Close asks before discarding.")
            self.pending_label.setWordWrap(True)
            self.context_label = QtWidgets.QLineEdit()
            self.context_label.setReadOnly(True)
            self.context_label.setAccessibleName("Database")
            configure_dialog_button_roles(
                primary=self.apply_button,
                secondary=(self.select_db_button,),
                quiet=(self.cancel_button,),
            )
        except Exception as e:
            self.log_and_exit(e)

    def _create_record_table(self):
        table = RecordTableView()
        table.setSelectionMode(self._multi_selection_mode())
        table.setSelectionBehavior(self._select_rows_behavior())
        table.set_record_model(RecordTableModel())
        configure_table(table, min_height=260)
        return table

    def _create_record_slot(self, kind, tab, table, filter_edit, banner):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(FILTER_DEBOUNCE_MS)
        return RecordTableSlot(
            kind=kind, tab=tab, view=table, filter_edit=filter_edit, banner=banner, filter_timer=timer
        )

    def _create_normalize_table(self):
        table = QTableWidget()
        table.setSelectionMode(self._multi_selection_mode())
        table.setSelectionBehavior(self._select_rows_behavior())
        table.setColumnCount(3)
        table.setHorizontalHeaderLabels(["Original value", "New value", "Occurrences"])
        self._configure_normalize_table(table)
        return table

    @staticmethod
    def _configure_normalize_table(table):
        configure_table(table, stretch_column=1, resize_to_contents=(2,), min_height=220)
        header = table.horizontalHeader() if hasattr(table, "horizontalHeader") else None
        resize_mode_enum = getattr(getattr(QtWidgets, "QHeaderView", None), "ResizeMode", None)
        stretch_mode = getattr(resize_mode_enum, "Stretch", None)
        resize_to_contents_mode = getattr(resize_mode_enum, "ResizeToContents", None)
        if header is None or stretch_mode is None or resize_to_contents_mode is None:
            return
        header.setSectionResizeMode(0, stretch_mode)
        header.setSectionResizeMode(1, stretch_mode)
        header.setSectionResizeMode(2, resize_to_contents_mode)

    def arrange_layout(self):
        try:
            layout = QGridLayout(self)
            attach_help_menu_to_layout(layout, self, [("Modify Database manual", 'modify_database')])
            if hasattr(layout, "setContentsMargins"):
                layout.setContentsMargins(14, 14, 14, 14)
            if hasattr(layout, "setHorizontalSpacing"):
                layout.setHorizontalSpacing(10)
            if hasattr(layout, "setVerticalSpacing"):
                layout.setVerticalSpacing(8)

            normalize_layout = QtWidgets.QVBoxLayout(self.normalize_tab)
            normalize_layout.addWidget(self.normalize_tab_widget)
            normalize_layout.addWidget(self.rename_normalized_button)
            self._add_normalize_field_tab("Reference", self.reference_filter_edit, self.reference_table)
            self._add_normalize_field_tab("Sample number", self.part_number_filter_edit, self.part_number_table)
            self._add_normalize_field_tab("Header", self.header_filter_edit, self.header_table)

            report_layout = QtWidgets.QVBoxLayout(self.report_records_tab)
            report_layout.addWidget(self.report_filter_edit)
            report_layout.addWidget(self.report_busy_banner)
            report_layout.addWidget(self.report_records_table)
            report_layout.addWidget(self.show_measurements_button)

            measurement_layout = QtWidgets.QVBoxLayout(self.measurement_rows_tab)
            measurement_layout.addWidget(self.measurement_filter_edit)
            scope_row = QHBoxLayout()
            scope_row.addWidget(self.measurement_scope_label, 1)
            scope_row.addWidget(self.show_all_measurements_button)
            measurement_layout.addLayout(scope_row)
            measurement_layout.addWidget(self.measurement_busy_banner)
            measurement_layout.addWidget(self.measurement_records_table)

            self.tab_widget.addTab(self.normalize_tab, "Normalize values")
            self.tab_widget.addTab(self.report_records_tab, "Report records")
            self.tab_widget.addTab(self.measurement_rows_tab, "Measurement rows")

            layout.addWidget(self.context_label, 0, 0, 1, 3)
            layout.addWidget(self.tab_widget, 1, 0, 1, 3)
            layout.setRowStretch(1, 1)
            layout.addWidget(self.pending_label, 2, 0, 1, 3)

            footer_layout = QHBoxLayout()
            if hasattr(footer_layout, "setSpacing"):
                footer_layout.setSpacing(8)
            footer_layout.addWidget(self.select_db_button)
            footer_layout.addStretch(1)
            add_workflow_footer(
                footer_layout, close=self.cancel_button, save=self.apply_button,
            )
            # Undo remains non-primary until editing behavior is revisited.
            # footer_layout.addWidget(self.undo_button)
            layout.addLayout(footer_layout, 3, 0, 1, 3)

            self.show()
        except Exception as e:
            self.log_and_exit(e)

    def _add_normalize_field_tab(self, title, search_edit, table):
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addWidget(search_edit)
        layout.addWidget(table)
        self.normalize_tab_widget.addTab(tab, title)

    def connect_signals(self):
        try:
            # Connect signals for button clicks or list item selection if needed
            self.select_db_button.clicked.connect(self.select_db_file)
            self.apply_button.clicked.connect(self.confirm_and_apply_changes)
            self.undo_button.clicked.connect(self.undo_last_change)
            self.cancel_button.clicked.connect(self.cancel_changes)
            self.rename_normalized_button.clicked.connect(lambda: self._rename_normalized(self._visible_normalize_table()))
            self.show_measurements_button.clicked.connect(self._show_selected_report_measurements)
            self.show_all_measurements_button.clicked.connect(lambda: self._set_measurement_scope(None))


            for table in (self.reference_table, self.part_number_table, self.header_table):
                table.itemChanged.connect(lambda item, table=table: self._normalization_item_changed(table, item))
                if hasattr(table, "installEventFilter"):
                    table.installEventFilter(self)
            self._connect_shift_range_for_table(self.reference_table)
            self._connect_shift_range_for_table(self.part_number_table)
            self._connect_shift_range_for_table(self.header_table)
            self._connect_shift_range_for_table(self.report_records_table)
            self._connect_shift_range_for_table(self.measurement_records_table)
            self.tab_widget.currentChanged.connect(self._on_main_tab_changed)
            normalize_changed = getattr(self.normalize_tab_widget, "currentChanged", None)
            if hasattr(normalize_changed, "connect"):
                normalize_changed.connect(lambda _index: ModifyDB._load_visible_normalize_table(self))
            for slot in self._record_slots:
                slot.filter_edit.textChanged.connect(lambda _text, timer=slot.filter_timer: timer.start())
                slot.filter_timer.timeout.connect(lambda slot=slot: self._apply_record_filter(slot))
            self.reference_filter_edit.textChanged.connect(
                lambda text: self._filter_table_rows(self.reference_table, text)
            )
            self.part_number_filter_edit.textChanged.connect(
                lambda text: self._filter_table_rows(self.part_number_table, text)
            )
            self.header_filter_edit.textChanged.connect(
                lambda text: self._filter_table_rows(self.header_table, text)
            )
        except Exception as e:
            self.log_and_exit(e)

    def _connect_shift_range_for_table(self, table_widget):
        table_widget.cellPressed.connect(
            lambda row, column, tw=table_widget: self._handle_table_cell_pressed(tw, row, column)
        )

    def _handle_table_cell_pressed(self, table_widget, row, column):
        del column
        previous_row = self._last_clicked_row_by_table.get(table_widget)
        keyboard_modifiers = self._keyboard_modifiers()
        shift_modifier_flag = self._shift_modifier_flag()
        is_shift_pressed = (
            bool(keyboard_modifiers & shift_modifier_flag)
            if shift_modifier_flag
            else bool(keyboard_modifiers)
        )

        if is_shift_pressed and previous_row is not None:
            start_row = min(previous_row, row)
            end_row = max(previous_row, row)
            selection_model = table_widget.selectionModel()
            table_model = table_widget.model()
            last_column = max(table_widget.columnCount() - 1, 0)

            selection_flag_enum = getattr(QItemSelectionModel, "SelectionFlag", None)
            select_flag = getattr(selection_flag_enum, "Select", 0)
            rows_flag = getattr(selection_flag_enum, "Rows", 0)
            selection_flags = select_flag | rows_flag

            if QItemSelection is not None and QItemSelectionModel is not None:
                selection = QItemSelection(
                    table_model.index(start_row, 0),
                    table_model.index(end_row, last_column),
                )
                selection_model.select(selection, selection_flags)
                selection_model.select(table_model.index(previous_row, 0), selection_flags)
            else:
                for selected_row in range(start_row, end_row + 1):
                    selection_model.select(table_model.index(selected_row, 0), selection_flags)

            table_widget.setCurrentCell(row, 0)
            return

        self._last_clicked_row_by_table[table_widget] = row

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._handle_bulk_rename_shortcut():
                event.accept()
                return

        super().keyPressEvent(event)

    def eventFilter(self, watched, event):
        if (
            event.type() == QtCore.QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and watched in (self.reference_table, self.part_number_table, self.header_table)
        ):
            # The table handles Enter before QDialog receives it. Keep the key
            # local so it cannot activate the default Save button.
            self._rename_normalized(watched)
            return True
        return super().eventFilter(watched, event)

    def _handle_bulk_rename_shortcut(self):
        target_table = self._focused_table_widget()
        if target_table is None:
            return False

        return self._rename_normalized(target_table)

    def _visible_normalize_table(self):
        tables = (self.reference_table, self.part_number_table, self.header_table)
        index = self.normalize_tab_widget.currentIndex()
        return tables[index] if 0 <= index < len(tables) else None

    def _rename_normalized(self, target_table):
        if target_table is None:
            return False
        selected_rows = sorted({index.row() for index in target_table.selectionModel().selectedRows()})
        if not selected_rows:
            return False

        visible_rows = [row for row in selected_rows if not target_table.isRowHidden(row)]
        hidden_count = len(selected_rows) - len(visible_rows)
        if hidden_count:
            selected_rows = self._confirm_rename_scope(visible_rows, selected_rows, hidden_count)
            if not selected_rows:
                return True
        edit_column = self._normalize_table_edit_column(target_table)
        current_row = target_table.currentRow()
        if current_row not in selected_rows:
            current_row = selected_rows[0]
        suggested_item = target_table.item(current_row, edit_column)
        current_item = target_table.currentItem()
        if suggested_item is None:
            suggested_item = current_item
        suggested_value = suggested_item.text() if suggested_item is not None else ""
        new_value, is_confirmed = QtWidgets.QInputDialog.getText(
            self,
            "Rename selected items",
            f"Enter new value for {len(selected_rows)} selected item(s):",
            text=suggested_value,
        )
        if not is_confirmed:
            return True

        normalized_value = str(new_value)
        for row in selected_rows:
            item = target_table.item(row, edit_column)
            if item is not None:
                item.setText(normalized_value)

        return True

    def _confirm_rename_scope(self, visible_rows, all_rows, hidden_count):
        scope = QMessageBox(self)
        scope.setWindowTitle("Scope of bulk rename")
        scope.setText(f"Selected values: {len(all_rows)}. Hidden by the search: {hidden_count}.")
        visible = scope.addButton("Rename visible only", QMessageBox.ButtonRole.AcceptRole)
        everything = scope.addButton("Rename all selected", QMessageBox.ButtonRole.ActionRole)
        cancel = scope.addButton(QMessageBox.StandardButton.Cancel)
        set_available(visible, bool(visible_rows), "No selected rows are visible. Clear the search first.")
        scope.setDefaultButton(visible if visible_rows else cancel)
        scope.exec()
        if scope.clickedButton() is visible:
            return visible_rows
        if scope.clickedButton() is everything:
            return all_rows
        return []

    def _show_selected_report_measurements(self):
        report_id = self._selected_report_id()
        if report_id is not None:
            self._set_measurement_scope(report_id)
            self.tab_widget.setCurrentWidget(self.measurement_rows_tab)

    def _selected_report_id(self):
        view = self.report_records_table
        selected = view.currentIndex()
        if selected.isValid():
            model = view.model()
            key = next((i for i, spec in enumerate(model.specs) if spec.get("key")), None)
            if key is not None:
                return self._coerce_record_id(model.original_value(model.source_row(selected.row()), key))
        return None

    def _show_selected_report_details(self):
        report_id = self._selected_report_id()
        if report_id is None or self._uses_legacy_schema():
            return
        try:
            context = load_stored_report_context(self.db_file, report_id)
        except (sqlite3.Error, ValueError):
            QMessageBox.warning(self, "Report details", "Could not read report details. Try again.")
            return
        if context is None:
            QMessageBox.information(self, "Report details", "This report is no longer available.")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Report details · #{report_id}")
        configure_window_size(dialog, minimum=(500, 330), initial=(720, 490))
        layout = QtWidgets.QVBoxLayout(dialog)
        details = QtWidgets.QPlainTextEdit(dialog)
        details.setReadOnly(True)
        details.setAccessibleName("Stored report details")
        details.setPlainText(self._report_details_text(context))
        layout.addWidget(details)
        self._add_stored_ocr_controls(dialog, layout, context.ocr_decisions)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close, parent=dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _add_stored_ocr_controls(self, dialog, layout, decisions):
        approvals = [item.approval for item in decisions if item.approval is not None]
        if not approvals:
            return
        row = QHBoxLayout()
        label = QtWidgets.QLabel("Deferred field", dialog)
        choice = QtWidgets.QComboBox(dialog)
        choice.setAccessibleName("Deferred OCR field")
        label.setBuddy(choice)
        for approval in approvals:
            choice.addItem(FIELD_LABELS[approval.field_name], approval)
        accept = QPushButton("Use OCR suggestion", dialog)
        accept.setAutoDefault(False)
        accept.clicked.connect(lambda: self._confirm_stored_ocr(dialog, choice.currentData()))
        row.addWidget(label)
        row.addWidget(choice, 1)
        row.addWidget(accept)
        layout.addLayout(row)

    def _can_accept_stored_ocr(self, approval):
        return (
            isinstance(approval, StoredOcrApproval)
            and approval.database.identity == getattr(self, "_edit_database_identity", None)
            and approval.report_id == self._selected_report_id()
            and not self._uses_legacy_schema()
            and not getattr(self, "_save_in_progress", False) and getattr(self, "_edit_thread", None) is None
            and not self.has_pending_changes()
        )

    def _confirm_stored_ocr(self, dialog, approval):
        if not self._can_accept_stored_ocr(approval):
            QMessageBox.warning(dialog, "Use OCR suggestion", "Finish pending edits or reopen the report before accepting OCR.")
            return
        field = FIELD_LABELS[approval.field_name]
        prompt = QMessageBox(QMessageBox.Icon.Question, "Use OCR suggestion", "",
                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, dialog)
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        prompt.setDefaultButton(QMessageBox.StandardButton.No)
        question = f"Replace {field} with the stored OCR suggestion?"
        if len(approval.normalized_value) <= 120:
            prompt.setText(f"{question}\n\n{approval.normalized_value}")
        else:
            prompt.setText(question)
            prompt.setDetailedText(approval.normalized_value)
        if prompt.exec() != QMessageBox.StandardButton.Yes or sip.isdeleted(dialog) or sip.isdeleted(self):
            return
        if not self._can_accept_stored_ocr(approval):
            QMessageBox.warning(
                dialog, "Use OCR suggestion", "The report changed. Reopen Report details and review the suggestion again.",
            )
            return
        dialog.reject()
        _record_database_edit_action(BugReportAction.WORKFLOW_DATABASE_EDIT_STARTED)
        try:
            completed, receipt = self._apply_edit_payload(dict(
                storage_flavor=self._storage_flavor,
                normalization_changes={"reference": (), "sample_number": (), "header": ()},
                report_updates=(), measurement_updates=(), stored_ocr_approval=approval,
            ))
            if completed:
                self._edit_succeeded(receipt)
        except Exception as error:
            self._report_save_error(error)

    @staticmethod
    def _report_details_text(context):
        def bounded(value, limit=120):
            return display_value(value)[:limit] + ("…" if value is not None and len(str(value)) > limit else "")

        names = (
            ("file_name", "Source file"), ("absolute_path", "Source path"), ("sha256", "Source SHA-256"),
            ("parser_id", "Parser"), ("parser_version", "Parser version"), ("template_family", "Template family"),
            ("template_variant", "Template variant"), ("metadata_profile", "Metadata profile"),
            ("parse_status", "Parse status"), ("measurement_count", "Measurements"), ("nok_count", "NOK measurements"),
        )
        lines = [f"{label}: {context.report[field]}" for field, label in names if context.report.get(field) is not None]
        lines.extend(_stored_ocr_decision_lines(context.ocr_decisions))
        count = context.report.get("review_warning_count")
        if count is not None:
            lines.extend(("", f"Review warnings: {count}"))
            for severity, code, field, message in context.warnings:
                scope = f" · {bounded(field)}" if field else ""
                lines.append(f"{severity.capitalize()} · {bounded(code)}{scope}: {bounded(message, 600)}")
            remaining = count - len(context.warnings)
            if remaining:
                lines.append(f"{remaining} more stored warning(s).")
        if context.selected_fields:
            lines.extend(("", "Selected metadata evidence"))
            for field, source, detail, value in context.selected_fields[:DETAIL_ROW_LIMIT]:
                source_label = "Manual" if source == USER_SOURCE_TYPE else bounded(source)
                if detail:
                    source_label += f" / {bounded(detail)}"
                lines.append(f"{bounded(field)}: {bounded(value)} ({source_label})")
            if len(context.selected_fields) > DETAIL_ROW_LIMIT:
                lines.append("More stored metadata evidence is available.")
        return "\n".join(lines)

    def _set_measurement_scope(self, report_id):
        self._measurement_report_id = report_id
        self.measurement_scope_label.setText(f"Measurements for report #{report_id}" if report_id else "All measurements")
        set_available(
            self.show_all_measurements_button, report_id is not None,
            "The view already includes all reports.",
        )
        slot = self._record_slots[1]
        if slot.state == "loaded":
            slot.view.model().set_report_scope(report_id)

    def _focused_table_widget(self):
        app_cls = getattr(QtWidgets, "QApplication", None)
        focused_widget = app_cls.focusWidget() if app_cls is not None and hasattr(app_cls, "focusWidget") else None
        table_widgets = (self.reference_table, self.part_number_table, self.header_table)

        for table_widget in table_widgets:
            if focused_widget is table_widget or table_widget.isAncestorOf(focused_widget):
                return table_widget

        for table_widget in table_widgets:
            if table_widget.hasFocus() or table_widget.viewport().hasFocus():
                return table_widget

        return None

    def select_db_file(self):
        """Select a database file and load editable values into each table."""
        from metroliza.shared.sqlite_paths import SQLITE_FILE_FILTER, sqlite_database_path

        if vars(self).get("_save_in_progress", False):
            return
        try:
            if self.database_change_allowed is not None and not self.database_change_allowed():
                return
            if self.has_pending_changes() and not self._confirm_discard_changes(
                "Choose another database"
            ):
                return
            """Open a file dialog to select a database file"""
            filename, _ = QFileDialog.getOpenFileName(
                self, "Select a database file", "", SQLITE_FILE_FILTER
            )
            if filename:
                if self.database_change_allowed is not None and not self.database_change_allowed():
                    return
                filename = sqlite_database_path(filename)
                logger.info("Selected DB file: %s", filename)
                self.db_file = filename
                ModifyDB._refresh_tables_for_view(self)
                set_available(self.apply_button, True)
        except Exception as e:
            self.log_and_exit(e)

    def _refresh_tables_for_view(self):
        # Preserve eager public/subclass/fake-widget behavior. Only the native dialog's
        # own UI entry points opt in to deferring tables until their tab is shown.
        tabs = self.normalize_tab_widget
        if type(self) is ModifyDB and type(tabs).__module__ == "PyQt6.QtWidgets" and type(tabs) is QtWidgets.QTabWidget:
            self.populate_tables(defer_hidden=True)
        else:
            self.populate_tables()

    def populate_tables(self, *, defer_hidden=False):
        """Refresh the normalization tables and reset the lazily loaded record tables."""
        try:
            # Clear existing items in table widgets and undo data
            self.reference_table.clearContents()
            self.part_number_table.clearContents()
            self.header_table.clearContents()
            self._defer_normalize_tables = defer_hidden
            if defer_hidden:
                for table in (self.reference_table, self.part_number_table, self.header_table):
                    table.setRowCount(0)
            self._pending_normalize_sources = {}
            self._reset_record_tables()
            self._set_measurement_scope(None)
            set_available(self.show_measurements_button, False, "Select a report first.")
            self.undo_data.clear()
            self._dirty_normalize_rows.clear()
            self._refresh_pending_status()
            self._changes_committed = False
            self._discard_confirmed = False
            self._prepare_database_for_loading()
            if type(self) is ModifyDB and type(self.tab_widget) is QtWidgets.QTabWidget and self.db_file:
                self._edit_database_identity = sqlite_file_identity(Path(self.db_file).resolve())

            reference_source = ("REPORTS", "REFERENCE") if self._uses_legacy_schema() else ("report_metadata", "reference")
            sample_number_source = (
                ("REPORTS", "SAMPLE_NUMBER") if self._uses_legacy_schema() else ("report_metadata", "sample_number")
            )
            header_source = ("MEASUREMENTS", "HEADER") if self._uses_legacy_schema() else ("report_measurements", "header")

            self._pending_normalize_sources = {
                self.reference_table: reference_source,
                self.part_number_table: sample_number_source,
                self.header_table: header_source,
            }
            if defer_hidden:
                ModifyDB._load_visible_normalize_table(self)
            else:
                for table in tuple(self._pending_normalize_sources):
                    ModifyDB._load_normalize_table(self, table)

            # Report/measurement records load the first time their tab is shown.
            self._load_visible_record_table()
        except Exception as e:
            self.log_and_exit(e)

    def _load_normalize_table(self, table):
        pending = getattr(self, "_pending_normalize_sources", {})
        source = pending.get(table)
        if source is not None:
            self.populate_table(table, self._distinct_value_counts(*source))
            del pending[table]
            if self._defer_normalize_tables:
                filters = {self.reference_table: self.reference_filter_edit,
                           self.part_number_table: self.part_number_filter_edit,
                           self.header_table: self.header_filter_edit}
                self._filter_table_rows(table, filters[table].text())

    def _load_visible_normalize_table(self):
        if not getattr(self, "_pending_normalize_sources", None):
            return
        if not self.db_file or self.tab_widget.currentWidget() is not self.normalize_tab:
            return
        tables = (self.reference_table, self.part_number_table, self.header_table)
        index = self.normalize_tab_widget.currentIndex()
        if 0 <= index < len(tables):
            try:
                ModifyDB._load_normalize_table(self, tables[index])
            except Exception as e:
                self.log_and_exit(e)

    def _prepare_database_for_loading(self):
        """Resolve current vs legacy storage before querying schema-specific tables."""
        if not self.db_file:
            return

        has_current_metadata = bool(self._source_columns("report_metadata"))
        has_legacy_reports = bool(self._source_columns("REPORTS"))
        has_legacy_measurements = bool(self._source_columns("MEASUREMENTS"))

        if has_legacy_reports and has_legacy_measurements and not has_current_metadata:
            self._storage_flavor = "legacy"
            return

        self._storage_flavor = "current"
        ensure_report_schema(self.db_file)

    def _uses_legacy_schema(self):
        return self._storage_flavor == "legacy"

    def _distinct_value_counts(self, source_name, column_name):
        available_columns = self._source_columns(source_name)
        if column_name.lower() not in available_columns:
            return []

        quoted_column = self._quote_identifier(column_name)
        quoted_source = self._quote_identifier(source_name)
        rows, _columns = execute_select_with_columns(
            self.db_file,
            f"""
            SELECT {quoted_column}, COUNT(*) AS occurrences
            FROM {quoted_source}
            WHERE {quoted_column} IS NOT NULL
            GROUP BY {quoted_column}
            ORDER BY {quoted_column};
            """,
        )
        return rows

    def populate_table(self, table, values):
        previous_blocked = table.blockSignals(True)
        self._dirty_normalize_rows[table] = set()
        table.setRowCount(len(values))
        self.undo_data[table] = {}
        for i, value in enumerate(values):
            original_value = str(value[0])
            occurrences = value[1] if len(value) > 1 else ""
            original_item = self._record_table_item(original_value, editable=False)
            new_item = self._record_table_item(original_value, editable=True)
            count_item = self._record_table_item(occurrences, editable=False)
            new_item.setData(Qt.ItemDataRole.UserRole, original_value)
            table.setItem(i, 0, original_item)
            table.setItem(i, 1, new_item)
            table.setItem(i, 2, count_item)
            self.undo_data[table][i] = original_value

        self._configure_normalize_table(table)
        table.blockSignals(previous_blocked)
        self._refresh_pending_status()

    def _normalization_item_changed(self, table, item):
        if item.column() != 1:
            return
        dirty = item.data(Qt.ItemDataRole.UserRole) != item.text()
        rows = self._dirty_normalize_rows.setdefault(table, set())
        rows.add(item.row()) if dirty else rows.discard(item.row())
        blocked = table.blockSignals(True)
        font = item.font()
        font.setBold(dirty)
        item.setFont(font)
        item.setToolTip(f"Pending: {short_value(item.data(Qt.ItemDataRole.UserRole))} → "
                        f"{short_value(item.text())}" if dirty else "")
        table.blockSignals(blocked)
        self._refresh_pending_status()

    def _refresh_pending_status(self):
        normalization = sum(len(rows) for rows in self._dirty_normalize_rows.values())
        records = sum(model.pending_cell_count for slot in self._record_slots
                      if (model := self._record_model(slot.view)) is not None)
        self.pending_label.setText(
            f"Draft: {records} record cells · {normalization} normalization values pending. "
            "Normalization affects all listed occurrences. Save requires confirmation. Close asks before discarding.")
        self.context_label.setText(f"Database: {self.db_file or 'None selected'}")

    def pending_preview(self, limit=12):
        lines = []
        for table, label in ((self.reference_table, "Reference"),
                             (self.part_number_table, "Sample number"), (self.header_table, "Header")):
            for row in self._dirty_normalize_rows.get(table, ()):
                item = table.item(row, 1)
                lines.append(f"{label}: {short_value(item.data(Qt.ItemDataRole.UserRole))} → "
                             f"{short_value(item.text())} ({table.item(row, 2).text()} occurrences)")
                if len(lines) >= limit:
                    return lines
        for slot in self._record_slots:
            model = self._record_model(slot.view)
            if model is not None:
                lines.extend(f"{slot.kind}: {line}" for line in model.pending_preview(limit - len(lines)))
                if len(lines) >= limit:
                    break
        return lines

    def _plan_report_records(self):
        """Return ``(specs, query)`` for the report-level rows of the overview view."""
        available_columns = self._source_columns("vw_report_overview")
        supplemental = {}
        if "report_id" in available_columns:
            supplemental = report_context_projections(
                self._source_columns("report_metadata"), self._source_columns("report_metadata_warnings"),
            )
        available_columns.update(supplemental)
        specs = self._available_specs(self.REPORT_RECORD_COLUMNS, available_columns)
        if not specs:
            return [], ""

        select_exprs = self._select_exprs_for_specs(specs)
        for index, spec in enumerate(specs):
            if expression := supplemental.get(spec["source"].lower()):
                select_exprs[index] = f"{expression} AS {self._quote_identifier(spec['field'])}"
        order_by = " ORDER BY report_id" if "report_id" in available_columns else ""
        return specs, f"SELECT {', '.join(select_exprs)} FROM vw_report_overview AS report{order_by};"

    def _plan_measurement_records(self):
        """Return ``(specs, query)`` for measurement rows keyed by measurement id when exposed."""
        view_columns = self._source_columns("vw_measurement_export")
        use_export_view = "measurement_id" in view_columns
        if use_export_view:
            source_name = "vw_measurement_export"
            available_columns = view_columns
            specs = self._available_specs(self.MEASUREMENT_RECORD_COLUMNS, available_columns)
            order_by = " ORDER BY report_id, measurement_id"
        else:
            source_name = "report_measurements"
            available_columns = self._source_columns(source_name)
            specs = self._available_specs(self.MEASUREMENT_TABLE_COLUMNS, available_columns)
            order_by = " ORDER BY report_id, id"

        if not specs:
            return [], ""

        select_exprs = self._select_exprs_for_specs(specs)
        quoted_source = self._quote_identifier(source_name)
        return specs, f"SELECT {', '.join(select_exprs)} FROM {quoted_source}{order_by};"

    def _plan_legacy_report_records(self):
        available_columns = self._source_columns("REPORTS")
        specs = self._available_specs(self.LEGACY_REPORT_RECORD_COLUMNS, available_columns)
        if not specs:
            return [], ""

        select_exprs = self._select_exprs_for_specs(specs)
        order_by = " ORDER BY ID" if "id" in available_columns else ""
        return specs, f"SELECT {', '.join(select_exprs)} FROM REPORTS{order_by};"

    def _plan_legacy_measurement_records(self):
        available_columns = self._source_columns("MEASUREMENTS")
        specs = self._available_specs(self.LEGACY_MEASUREMENT_RECORD_COLUMNS, available_columns)
        if not specs:
            return [], ""

        select_exprs = self._select_exprs_for_specs(specs)
        order_by_parts = [column for column in ("REPORT_ID", "ID") if column.lower() in available_columns]
        order_by = f" ORDER BY {', '.join(order_by_parts)}" if order_by_parts else ""
        return specs, f"SELECT {', '.join(select_exprs)} FROM MEASUREMENTS{order_by};"

    def _record_load_plan(self, kind):
        legacy = self._uses_legacy_schema()
        if kind == "report":
            return self._plan_legacy_report_records() if legacy else self._plan_report_records()
        return self._plan_legacy_measurement_records() if legacy else self._plan_measurement_records()

    def _reset_record_tables(self):
        """Drop loaded record rows and pending fetches; the next tab visit reloads them."""
        if self.report_warnings_filter is not None:
            self.report_warnings_filter.hide()
        if self.report_details_button is not None:
            self.report_details_button.hide()
            set_available(self.report_details_button, False, "Select a report first.")
        for slot in self._record_slots:
            self._cancel_record_load(slot)
            slot.state = "idle"
            slot.view.set_record_model(RecordTableModel())
            self._last_clicked_row_by_table.pop(slot.view, None)

    def _on_main_tab_changed(self, _index):
        try:
            ModifyDB._load_visible_normalize_table(self)
            self._load_visible_record_table()
        except Exception as e:
            self.log_and_exit(e)

    def _load_visible_record_table(self):
        """Start loading the record table whose tab is showing, if it has not loaded yet."""
        if not self.db_file:
            return
        current_tab = self.tab_widget.currentWidget()
        for slot in self._record_slots:
            if slot.tab is current_tab and slot.state == "idle":
                self._start_record_load(slot)

    def _start_record_load(self, slot):
        specs, query = self._record_load_plan(slot.kind)
        if not specs:
            self._install_record_rows(slot, specs, RecordRows([], []))
            return

        slot.generation += 1
        slot.state = "loading"
        slot.pending_specs = specs
        slot.banner.setVisible(True)
        thread_factory = RecordLoadThread
        native_constructor = (thread_factory is _NATIVE_RECORD_CLASS
                              and _NATIVE_RECORD_CLASS.__dict__.get("__init__") is _NATIVE_RECORD_INIT)
        thread = thread_factory(slot.kind, slot.generation, self.db_file, query, specs)
        thread.loaded.connect(self._on_record_rows_loaded)
        thread.failed.connect(self._on_record_load_failed)
        slot.thread = thread
        progress, _label, _bar, _movie = create_delayed_worker_progress_dialog(
            self, window_title="Loading database records",
            initial_status_text=f"Loading {slot.kind} records...",
            on_cancel=lambda: self._cancel_record_load(slot), delay_ms=1000,
        )
        progress.setWindowModality(Qt.WindowModality.NonModal)
        slot.progress_dialog = progress
        progress.show()
        start = start_load_thread
        if native_constructor and start is _NATIVE_RECORD_START:
            start(thread, owner=self, on_finished=ModifyDB._deliver_record_load)
        else:
            start(thread)

    def _deliver_record_load(self, thread):
        delivery = vars(thread).pop("_pending_delivery", None)
        if delivery is None:
            return
        terminal, value = delivery
        if terminal == "loaded":
            self._on_record_rows_loaded(thread._kind, thread._generation, value)
        else:
            self._on_record_load_failed(thread._kind, thread._generation, value)

    @staticmethod
    def _release_record_progress(slot):
        progress, slot.progress_dialog = slot.progress_dialog, None
        if progress is not None:
            dismiss_worker_progress_dialog(progress)
            progress.deleteLater()

    def _slot_for_kind(self, kind):
        return next((slot for slot in self._record_slots if slot.kind == kind), None)

    def _current_record_slot(self, kind, generation):
        """Return the slot a worker result belongs to, or ``None`` when it is stale."""
        slot = self._slot_for_kind(kind)
        if slot is None or generation != slot.generation or slot.state != "loading":
            return None
        return slot

    def _on_record_rows_loaded(self, kind, generation, rows):
        slot = self._current_record_slot(kind, generation)
        if slot is None:
            return
        try:
            slot.thread = None
            self._install_record_rows(slot, slot.pending_specs or [], rows)
        except Exception as e:
            slot.state = "idle"
            slot.banner.setVisible(False)
            self._release_record_progress(slot)
            self.log_and_exit(e)
        else:
            self._release_record_progress(slot)

    def _on_record_load_failed(self, kind, generation, error):
        slot = self._current_record_slot(kind, generation)
        if slot is None:
            return
        slot.thread = None
        slot.state = "idle"
        slot.banner.setVisible(False)
        self._release_record_progress(slot)
        self.log_and_exit(error)

    def _cancel_record_load(self, slot, *, wait_ms=3000):
        """Invalidate the pending request and interrupt SQL without joining the GUI thread."""
        slot.generation += 1
        thread, slot.thread = slot.thread, None
        if slot.state == "loading":
            slot.state = "idle"
        slot.banner.setVisible(False)
        self._release_record_progress(slot)
        cancel_load_thread(thread, wait_ms=wait_ms)

    def ensure_record_tables_loaded(self):
        """Load every record table that is still empty and wait for the rows (blocking)."""
        try:
            if not self.db_file:
                return
            for table in tuple(getattr(self, "_pending_normalize_sources", {})):
                ModifyDB._load_normalize_table(self, table)
            for slot in self._record_slots:
                if slot.state != "loaded":
                    self._cancel_record_load(slot)
                    self._load_record_table_now(slot)
        except Exception as e:
            self.log_and_exit(e)

    def _load_record_table_now(self, slot):
        specs, query = self._record_load_plan(slot.kind)
        rows = load_record_rows(self.db_file, query, specs) if specs else RecordRows([], [])
        self._install_record_rows(slot, specs, rows)

    def _install_record_rows(self, slot, specs, record_rows):
        model = RecordTableModel(specs, record_rows.rows, record_rows.haystack)
        model.pendingChanged.connect(self._refresh_pending_status)
        if slot.kind == "report":
            self._prepare_report_controls(specs)
            model.set_filter_text(slot.filter_edit.text(), warnings_only=self._report_warnings_only())
        else:
            model.set_filter_text(slot.filter_edit.text())
        slot.view.set_record_model(model)
        if slot.kind == "measurement":
            model.set_report_scope(self._measurement_report_id)
        elif slot.kind == "report":
            slot.view.selectionModel().currentChanged.connect(self._on_report_current_changed)
            self._on_report_current_changed(slot.view.currentIndex(), None)
        self._configure_record_table(slot.view, specs)
        self._last_clicked_row_by_table.pop(slot.view, None)
        slot.state = "loaded"
        slot.pending_specs = None
        slot.banner.setVisible(False)
        self._refresh_pending_status()

    def _prepare_report_controls(self, specs):
        if self._uses_legacy_schema() or not any(spec.get("key") for spec in specs):
            return
        layout = self.report_records_tab.layout()
        if self.report_details_button is None:
            self.report_details_button = QPushButton("Report details", self.report_records_tab)
            self.report_details_button.clicked.connect(self._show_selected_report_details)
            layout.removeWidget(self.show_measurements_button)
            actions = QHBoxLayout()
            actions.addWidget(self.report_details_button)
            actions.addWidget(self.show_measurements_button)
            layout.addLayout(actions)
        self.report_details_button.show()

        if self._column_index_for_field(specs, "review_warning_count") is not None:
            if self.report_warnings_filter is None:
                self.report_warnings_filter = QtWidgets.QCheckBox("With warnings", self.report_records_tab)
                self.report_warnings_filter.setToolTip("Show reports with saved warnings or errors.")
                self.report_warnings_filter.toggled.connect(self._queue_report_warning_filter)
                layout.removeWidget(self.report_filter_edit)
                filters = QHBoxLayout()
                filters.addWidget(self.report_filter_edit, 1)
                filters.addWidget(self.report_warnings_filter)
                layout.insertLayout(0, filters)
            self.report_warnings_filter.show()

    def _on_report_current_changed(self, current, _previous):
        set_available(self.show_measurements_button, current.isValid(), "Select a report first.")
        if self.report_details_button is not None:
            set_available(self.report_details_button, current.isValid(), "Select a report first.")

    def _report_warnings_only(self):
        checkbox = self.report_warnings_filter
        return checkbox is not None and not checkbox.isHidden() and checkbox.isChecked()

    def _queue_report_warning_filter(self):
        self._record_slots[0].filter_timer.start()

    def _apply_record_filter(self, slot):
        try:
            slot.filter_timer.stop()
            options = {"warnings_only": self._report_warnings_only()} if slot.kind == "report" else {}
            if slot.view.try_apply_filter(slot.filter_edit.text(), **options):
                self._last_clicked_row_by_table.pop(slot.view, None)
                if slot.kind == "report":
                    self._on_report_current_changed(slot.view.currentIndex(), None)
            else:
                slot.filter_timer.start()
        except Exception as e:
            self.log_and_exit(e)

    def flush_record_filters(self):
        """Apply any record filter still waiting for its debounce interval."""
        for slot in self._record_slots:
            if slot.filter_timer.isActive():
                self._apply_record_filter(slot)

    def _shutdown_record_loading(self):
        for slot in getattr(self, "_record_slots", ()):
            slot.filter_timer.stop()
            self._cancel_record_load(slot)

    def _source_columns(self, source_name):
        try:
            quoted_source = self._quote_identifier(source_name)
            _rows, columns = execute_select_with_columns(
                self.db_file,
                f"SELECT * FROM {quoted_source} LIMIT 0;",
            )
            return {column.lower() for column in columns}
        except sqlite3.Error:
            return set()

    def _available_specs(self, specs, available_columns):
        return [spec for spec in specs if spec["source"].lower() in available_columns]

    def _select_exprs_for_specs(self, specs):
        expressions = []
        for spec in specs:
            source = spec["source"]
            field = spec["field"]
            quoted_source = self._quote_identifier(source)
            if source.lower() == field.lower():
                expressions.append(quoted_source)
            else:
                expressions.append(f"{quoted_source} AS {self._quote_identifier(field)}")
        return expressions

    @staticmethod
    def _quote_identifier(identifier):
        return quote_identifier(identifier)

    @staticmethod
    def _configure_record_table(table, specs):
        key_columns = tuple(index for index, spec in enumerate(specs) if spec.get("key"))
        for index, spec in enumerate(specs):
            if spec.get("internal"):
                table.setColumnHidden(index, True)
        preferred_stretch_fields = (
            "comment",
            "description",
            "characteristic_name",
            "feature_label",
            "section_name",
            "header",
            "reference",
            "part_name",
        )
        stretch_column = 0
        for candidate_field in preferred_stretch_fields:
            for index, spec in enumerate(specs):
                if spec.get("field") == candidate_field:
                    stretch_column = index
                    break
            else:
                continue
            break
        configure_table(
            table,
            stretch_column=stretch_column,
            resize_to_contents=key_columns,
            min_height=260,
        )

    def _record_table_item(self, value, *, editable):
        item = QTableWidgetItem(self._display_value(value))
        item.setData(Qt.ItemDataRole.UserRole, value)
        if not editable and hasattr(item, "flags") and hasattr(item, "setFlags"):
            item_flag_enum = getattr(Qt, "ItemFlag", None)
            item_is_editable = getattr(item_flag_enum, "ItemIsEditable", None)
            if item_is_editable is not None:
                item.setFlags(item.flags() & ~item_is_editable)
        return item

    @staticmethod
    def _display_value(value):
        return display_value(value)

    def _filter_table_rows(self, table, text):
        normalized_text = str(text).lower()
        for row in range(table.rowCount()):
            row_matches = not normalized_text
            for column in range(table.columnCount()):
                item = table.item(row, column)
                if item is not None and normalized_text in item.text().lower():
                    row_matches = True
                    break
            if hasattr(table, "setRowHidden"):
                table.setRowHidden(row, not row_matches)

    def confirm_and_apply_changes(self):
        """Show pending edits and apply them only after user confirmation."""
        try:
            # Validate all sparse record edits before presenting a bounded sample.
            self.collect_report_record_updates()
            self.collect_measurement_record_updates()
            modifications_text = self.pending_label.text() + "\n\n" + "\n".join(self.pending_preview())
            modifications_text += "\n\nShowing at most 12 changed cells/values. Save includes all pending changes. OK saves them to the database."
            if self._uses_native_edit_service() and "_edit_database_identity" in vars(self) and self.has_pending_changes():
                modifications_text += "\nA sample of previous and new values stays in this database and is copied with it."
            confirmation_dialog = QMessageBox(self)
            confirmation_dialog.setIcon(QMessageBox.Icon.Question)
            confirmation_dialog.setText(
                "The following modifications will be saved:\n\n" + modifications_text
            )
            confirmation_dialog.setWindowTitle("Confirm changes")
            confirmation_dialog.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
            confirmation_dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)

            if confirmation_dialog.exec() == QMessageBox.StandardButton.Ok:
                self.apply_changes()
        except Exception as e:
            self._report_save_error(e)

    def collect_modifications(self):
        """Collect a user-facing summary of all modified rows across tables."""
        modifications = []

        # Collect modifications for reference table
        reference_modifications = self.collect_table_modifications(self.reference_table, "References")
        if reference_modifications:
            modifications.append(reference_modifications)

        # Collect modifications for part number table
        part_number_modifications = self.collect_table_modifications(self.part_number_table, "Part numbers")
        if part_number_modifications:
            modifications.append(part_number_modifications)

        # Collect modifications for header table
        header_modifications = self.collect_table_modifications(self.header_table, "Headers")
        if header_modifications:
            modifications.append(header_modifications)

        report_modifications = self.collect_record_table_modifications(
            self.report_records_table,
            "Report records",
            "report_id",
        )
        if report_modifications:
            modifications.append(report_modifications)

        measurement_modifications = self.collect_record_table_modifications(
            self.measurement_records_table,
            "Measurement rows",
            "measurement_id",
        )
        if measurement_modifications:
            modifications.append(measurement_modifications)

        return "\n".join(modifications)

    @staticmethod
    def _summary_value(value):
        if value is None:
            return "NULL"
        text = str(value)
        return f'"{text}"'

    def collect_table_modifications(self, table, table_name):
        """Build a per-table change list using original values stored in UserRole."""
        lines = []
        edit_column = self._normalize_table_edit_column(table)

        for i in range(table.rowCount()):
            item = table.item(i, edit_column)
            if item is None:
                continue
            old_value = item.data(Qt.ItemDataRole.UserRole)
            new_value = str(item.text())
            occurrences_item = table.item(i, 2) if table.columnCount() > 2 else None
            occurrence_count = occurrences_item.text() if occurrences_item is not None else ""

            if old_value != new_value:
                line = (
                    f"{table_name}: {self._summary_value(old_value)} -> "
                    f"{self._summary_value(new_value)}"
                )
                if occurrence_count:
                    line += f" (occurrences: {occurrence_count})"
                lines.append(line)

        return "\n".join(lines)

    @staticmethod
    def _record_model(table):
        """Return the record model behind a record table, or ``None`` when nothing is loaded."""
        model = table.model() if hasattr(table, "model") else None
        return model if isinstance(model, RecordTableModel) else None

    def collect_record_table_modifications(self, table, table_name, key_field):
        """Build a summary of changed targeted record fields."""
        updates = self.collect_record_table_updates(table, key_field)
        if not updates:
            return ""

        model = self._record_model(table)
        specs = model.specs
        editable_fields = {spec["field"]: spec for spec in specs if spec.get("editable")}
        first_rows = self._first_edited_record_rows(model, key_field)

        lines = []
        for record_id, fields in updates:
            for field_name, new_value in fields.items():
                spec = editable_fields.get(field_name)
                if spec is None:
                    continue
                old_value = self._original_value_for_record_field(model, first_rows, record_id, field_name)
                lines.append(
                    f"{table_name}.{spec['label']}: "
                    f"{self._summary_value(old_value)} -> {self._summary_value(new_value)} "
                    f"({key_field.upper()}={record_id})"
                )

        if not lines:
            return ""
        return "\n".join(lines)

    def _first_edited_record_rows(self, model, key_field):
        key_column = self._column_index_for_field(model.specs, key_field)
        first_rows = {}
        for source_row, _edits in model.edited_rows():
            record_id = self._coerce_record_id(model.original_text(source_row, key_column))
            first_rows.setdefault(record_id, source_row)
        return first_rows

    def _original_value_for_record_field(self, model, first_rows, record_id, field_name):
        value_column = self._column_index_for_field(model.specs, field_name)
        source_row = first_rows.get(record_id)
        if value_column is None or source_row is None:
            return None
        return model.original_value(source_row, value_column)

    def apply_changes(self):
        """Collect table edits and delegate persistence to the report edit service."""
        if vars(self).get("_edit_thread") is not None or vars(self).get("_save_in_progress", False):
            return
        try:
            normalization_changes = {
                "reference": self.collect_normalization_value_changes(self.reference_table),
                "sample_number": self.collect_normalization_value_changes(self.part_number_table),
                "header": self.collect_normalization_value_changes(self.header_table),
            }
            report_updates = self.collect_report_record_updates()
            measurement_updates = self.collect_measurement_record_updates()

            if not any(normalization_changes.values()) and not report_updates and not measurement_updates:
                QMessageBox.information(self, "No changes", "No changes were detected.")
                return

            _record_database_edit_action(BugReportAction.WORKFLOW_DATABASE_EDIT_STARTED)
            completed, receipt = self._apply_edit_payload(dict(
                storage_flavor=self._storage_flavor,
                normalization_changes=normalization_changes,
                report_updates=report_updates,
                measurement_updates=measurement_updates,
            ))
            if completed:
                self._edit_succeeded(receipt)
        except Exception as e:
            self._report_save_error(e)

    def _edit_succeeded(self, receipt=None):
        if isinstance(self, ModifyDB) and not sip.isdeleted(self):
            self.database_edited.emit(str(self.db_file))
            if receipt is not None and not sip.isdeleted(self):
                self.database_edit_receipt.emit(receipt)
        _record_database_edit_action(BugReportAction.WORKFLOW_DATABASE_EDIT_COMPLETED)
        QMessageBox.information(self, "Changes applied", "Changes have been applied successfully.")
        if "_changes_committed" not in vars(self) or not sip.isdeleted(self):
            self._changes_committed = True
            self.close()

    def _report_save_error(self, error):
        _record_database_edit_action(BugReportAction.WORKFLOW_DATABASE_EDIT_FAILED)
        if getattr(self.log_and_exit, "__func__", None) is not ModifyDB.log_and_exit:
            self.log_and_exit(error)
            return
        CustomLogger(error, reraise=False, behavior=LOG_ONLY, logger_name=__name__)
        QMessageBox.critical(self, "Nothing was saved", f"Nothing was saved. Pending edits were kept.\n\n{error}")

    def _expected_record_values(self, table, key_field, updates):
        if not updates:
            return ()
        model = self._record_model(table)
        first_rows = self._first_edited_record_rows(model, key_field)
        return tuple(
            (record_id, {
                field: self._original_value_for_record_field(model, first_rows, record_id, field)
                for field in updates_by_field
            })
            for record_id, updates_by_field in updates if record_id in first_rows
        )

    def _expected_record_owners(self, table, key_field, owner_field, updates):
        if not updates:
            return ()
        model = self._record_model(table)
        column = self._column_index_for_field(model.specs, owner_field)
        if column is None:
            return ()
        first_rows = self._first_edited_record_rows(model, key_field)
        return tuple((record_id, model.original_value(row, column))
                     for record_id, _fields in updates if (row := first_rows.get(record_id)) is not None)

    def _edit_expectations(self, payload):
        normalization_counts = {}
        for field, table in (
            ("reference", self.reference_table), ("sample_number", self.part_number_table), ("header", self.header_table),
        ):
            old_values = {old for _new, old in payload["normalization_changes"][field]}
            if old_values:
                counts = {}
                for row in self._dirty_normalize_rows.get(table, ()):
                    old = table.item(row, 1).data(Qt.ItemDataRole.UserRole)
                    if old in old_values:
                        counts[old] = table.item(row, 2).data(Qt.ItemDataRole.UserRole)
                normalization_counts[field] = counts
        return ReportEditExpectations(
            report_values=self._expected_record_values(self.report_records_table, "report_id", payload["report_updates"]),
            measurement_values=self._expected_record_values(
                self.measurement_records_table, "measurement_id", payload["measurement_updates"],
            ),
            report_sources=self._expected_record_owners(
                self.report_records_table, "report_id", "source_file_id", payload["report_updates"],
            ),
            measurement_owners=self._expected_record_owners(
                self.measurement_records_table, "measurement_id", "report_id", payload["measurement_updates"],
            ),
            normalization_counts=normalization_counts,
            database_identity=self._edit_database_identity,
        )

    def _uses_native_edit_service(self):
        return ("_changes_committed" in vars(self)
                and type(self.db_file) is str
                and ReportEditService is _DEFAULT_EDIT_SERVICE
                and ReportRepository is _DEFAULT_EDIT_REPOSITORY
                and ReportEditService.apply_changes is _DEFAULT_EDIT_APPLY
                and all(name not in vars(self) and getattr(type(self), name) is method
                        for name, method in _DEFAULT_EDIT_METHODS.items()))

    def _apply_edit_payload(self, payload):
        if not self._uses_native_edit_service():
            service = self._create_report_edit_service()
            token = _record_database_edit_options(payload)
            try:
                if (type(service) is _DEFAULT_EDIT_SERVICE
                        and getattr(service.apply_changes, "__func__", None) is _DEFAULT_EDIT_APPLY):
                    receipt = service.apply_changes_with_receipt(**payload)
                else:
                    service.apply_changes(**payload)
                    receipt = None
            except BaseException:
                _record_database_edit_outcome(token, ContextOperationOutcome.FAILED)
                raise
            _record_database_edit_outcome(token, ContextOperationOutcome.COMPLETED)
            return True, receipt
        if "_edit_database_identity" in vars(self):
            payload["expected_edits"] = self._edit_expectations(payload)
        self._save_in_progress = True
        self._edit_thread, self._edit_progress = None, None
        self._edit_controls = [
            (control, control.isEnabled(), availability_reason(control))
            for control in (self.tab_widget, self.select_db_button, self.apply_button, self.undo_button)
        ]
        for control, _, _ in self._edit_controls:
            set_available(control, False, "Wait for the database changes to finish saving.")
        thread = None
        try:
            thread = RecordSaveThread(self.db_file, payload)
            self._edit_thread = thread
            progress, _, bar, _ = create_delayed_worker_progress_dialog(
                self, window_title="Save database changes", initial_status_text="Saving confirmed edits in one transaction…",
                on_cancel=lambda: None, cancellable=False,
            )
            self._edit_progress = progress
            bar.setRange(0, 0)
            detached_threads.register(thread, defer_quit=True, owner=self, on_finished=ModifyDB._finish_edit)
            detached_threads.run_when_finished((thread,), partial(_release_edit, weakref.ref(self), weakref.ref(thread)))
            progress.show()
            thread._bugreport_option_token = _record_database_edit_options(payload)
            thread.start()
        except Exception:
            if thread is not None:
                _record_database_edit_outcome(
                    getattr(thread, "_bugreport_option_token", None), ContextOperationOutcome.FAILED,
                )
                detached_threads.discard(thread)
            if self._save_in_progress:
                _release_edit(weakref.ref(self), weakref.ref(thread) if thread is not None else lambda: None)
            raise
        return False, None

    def _finish_edit(self, thread):
        if thread is not self._edit_thread:
            return
        self._save_in_progress = False
        error, thread.error = thread.error, None
        receipt, thread.receipt = thread.receipt, None
        _record_database_edit_outcome(
            getattr(thread, "_bugreport_option_token", None),
            ContextOperationOutcome.FAILED if error is not None else ContextOperationOutcome.COMPLETED,
        )
        progress = self._edit_progress
        dismiss_worker_progress_dialog(progress, rejected=error is not None)
        self._edit_progress = None
        detached_threads.delete_on_owner_thread(progress)
        if error is not None:
            self._report_save_error(error)
        else:
            self._edit_succeeded(receipt)

    def _apply_update_statements(self, cursor, statements):
        ReportEditService.apply_update_statements(cursor, statements)

    def build_update_statements(self, table_widget, table_name, column_name):
        """Compatibility wrapper for normalization statement tests and callers."""
        return ReportEditService.build_value_update_statements(
            table_name,
            column_name,
            ModifyDB.collect_normalization_value_changes(table_widget),
        )

    @staticmethod
    def collect_normalization_value_changes(table_widget):
        """Collect changed normalized values without owning persistence SQL."""
        changes = []
        edit_column = ModifyDB._normalize_table_edit_column(table_widget)
        for row in range(table_widget.rowCount()):
            item = table_widget.item(row, edit_column)
            if item is None:
                continue
            new_value = str(item.text())
            old_value = str(item.data(Qt.ItemDataRole.UserRole))

            if new_value != old_value:
                changes.append((new_value, old_value))

        return changes

    def _build_legacy_record_update_statements(self, report_updates, measurement_updates):
        return ReportEditService.build_legacy_record_update_statements(
            report_updates,
            measurement_updates,
        )

    def _build_legacy_update_statements(self, table_name, key_column, field_columns, updates):
        return ReportEditService._build_legacy_update_statements(
            table_name,
            key_column,
            field_columns,
            updates,
        )

    @staticmethod
    def _normalize_table_edit_column(table_widget):
        try:
            return 1 if table_widget.columnCount() > 1 else 0
        except AttributeError:
            return 0

    def collect_report_record_updates(self):
        return self.collect_record_table_updates(self.report_records_table, "report_id")

    def collect_measurement_record_updates(self):
        return self.collect_record_table_updates(self.measurement_records_table, "measurement_id")

    def collect_record_table_updates(self, table, key_field):
        """Collect changed editable cells as targeted repository update payloads."""
        model = self._record_model(table)
        if model is None:
            return []
        specs = model.specs
        key_column = self._column_index_for_field(specs, key_field)
        if key_column is None:
            return []

        updates = []
        for source_row, edits in model.edited_rows():
            record_id = self._coerce_record_id(model.original_text(source_row, key_column))
            if record_id is None:
                continue

            fields = {}
            for column_index, new_text in edits.items():
                spec = specs[column_index]
                if not spec.get("editable") or new_text == model.original_text(source_row, column_index):
                    continue
                try:
                    fields[spec["field"]] = self._coerce_record_value(new_text, spec.get("value_type"))
                except ValueError as exc:
                    raise ValueError(f"{key_field.upper()}={record_id}, {spec['label']}: {exc}") from exc

            if fields:
                updates.append((record_id, fields))

        return updates

    @staticmethod
    def _column_index_for_field(specs, field_name):
        for index, spec in enumerate(specs):
            if spec["field"] == field_name:
                return index
        return None

    @staticmethod
    def _coerce_record_id(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _coerce_record_value(value, value_type):
        if value == "":
            return None
        if value_type == "float":
            return validate_manual_number(value)
        return value

    def _create_report_repository(self):
        return ReportRepository(self.db_file)

    def _create_report_edit_service(self):
        if (ReportEditService is _DEFAULT_EDIT_SERVICE and ReportRepository is _DEFAULT_EDIT_REPOSITORY
                and getattr(self._create_report_repository, "__func__", None)
                is _DEFAULT_EDIT_METHODS["_create_report_repository"]):
            return ReportEditService(self.db_file)
        return ReportEditService(
            self.db_file,
            repository_factory=lambda _database: self._create_report_repository(),
        )

    def _validate_record_update_methods(self, repository, report_updates, measurement_updates):
        ReportEditService.validate_record_update_methods(
            repository,
            report_updates,
            measurement_updates,
        )

    def apply_record_updates(self, repository, report_updates, measurement_updates):
        ReportEditService.apply_record_updates(
            repository,
            report_updates,
            measurement_updates,
        )

    def undo_last_change(self):
        try:
            if self.undo_data:
                for table, changes in self.undo_data.items():
                    if changes:
                        # Get the current row index
                        current_row_index = table.currentRow()

                        # Check if there's a change at the current row
                        if current_row_index in changes:
                            original_value = changes[current_row_index]
                            # Set the current change back to its original value
                            table.item(current_row_index, 0).setText(original_value)
                            # Remove the current change from undo_data
                            del changes[current_row_index]

                QMessageBox.information(self, "Undo", "Last change has been undone.")
        except Exception as e:
            self.log_and_exit(e)

    def cancel_changes(self):
        self.close()

    def has_pending_changes(self) -> bool:
        """Return whether the editor contains unsaved table changes."""

        if not hasattr(self, "reference_table"):
            return False
        try:
            return bool(self.collect_modifications().strip())
        except ValueError:
            return True

    def _confirm_discard_changes(self, action: str = "Close editor") -> bool:
        choice = QMessageBox.question(
            self,
            "Unsaved database changes",
            f"{action} and discard the unsaved table changes?",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return choice == QMessageBox.StandardButton.Discard

    def done(self, result) -> None:
        """Stop record fetches before the dialog hides so no worker outlives its owner."""

        if vars(self).get("_save_in_progress", False):
            return
        self._shutdown_record_loading()
        super().done(result)

    def reject(self) -> None:
        """Route Escape through the same dirty-state guard as the Close button."""

        if vars(self).get("_save_in_progress", False):
            return
        if (
            not self._changes_committed
            and not self._discard_confirmed
            and self.has_pending_changes()
            and not self._confirm_discard_changes()
        ):
            return
        self._discard_confirmed = True
        super().reject()

    def closeEvent(self, event) -> None:
        if vars(self).get("_save_in_progress", False):
            event.ignore()
            return
        if (
            not self._changes_committed
            and not self._discard_confirmed
            and self.has_pending_changes()
            and not self._confirm_discard_changes()
        ):
            event.ignore()
            return
        self._discard_confirmed = True
        super().closeEvent(event)

    def log_and_exit(self, exception):
        CustomLogger(exception, reraise=False, logger_name=__name__)


_DEFAULT_EDIT_APPLY = ReportEditService.apply_changes
_DEFAULT_EDIT_SERVICE = ReportEditService
_DEFAULT_EDIT_REPOSITORY = ReportRepository
_DEFAULT_EDIT_METHODS = {name: getattr(ModifyDB, name) for name in
                         ("_create_report_repository", "_create_report_edit_service")}


def _release_edit(owner_ref, thread_ref):
    owner, thread = owner_ref(), thread_ref()
    if owner is not None and not sip.isdeleted(owner) and vars(owner).get("_edit_thread") is thread:
        owner._edit_thread = None
        owner._save_in_progress = False
        dismiss_worker_progress_dialog(owner._edit_progress)
        detached_threads.delete_on_owner_thread(owner._edit_progress)
        owner._edit_progress = None
        for control, enabled, reason in owner._edit_controls:
            set_available(control, enabled, reason or "Select a database and report to use this command.")
        owner._edit_controls = []
    if thread is not None:
        thread.error = None
        thread.receipt = None
        detached_threads.delete_on_owner_thread(thread)
