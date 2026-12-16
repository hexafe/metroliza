from dataclasses import asdict, replace
from time import monotonic

from metroliza.ui.control_state import set_available
from metroliza.shared.custom_logger import CustomLogger
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
try:
    from metroliza.ui.worker_progress_dialog import (
        create_delayed_worker_progress_dialog,
        dismiss_worker_progress_dialog,
    )
except ImportError:  # pragma: no cover - lightweight Qt stubs used for query-only tests.
    def create_delayed_worker_progress_dialog(*args, **kwargs):
        from metroliza.ui.worker_progress_dialog import create_delayed_worker_progress_dialog as factory

        return factory(*args, **kwargs)

    def dismiss_worker_progress_dialog(dialog):
        if dialog is not None:
            from metroliza.ui.worker_progress_dialog import dismiss_worker_progress_dialog as dismiss

            dismiss(dialog)
from metroliza.shared.list_selection_utils import ListSelectionUtils
from metroliza.ui import ui_theme_tokens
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
from metroliza.ui.shortcuts import apply_dialog_mnemonics, bind_search_shortcut
from metroliza.shared.filter_state import (
    NOK_MEASUREMENTS_LABEL,
    REPORTS_WITH_NOK_LABEL,
    FilterState,
    summarize_filter_state,
)
from metroliza.reports.report_query_service import (
    build_distinct_value_query as _build_distinct_value_query,
    build_measurement_expression_clause as _build_measurement_expression_clause,
    build_measurement_filter_query as _build_measurement_filter_query,
)
from PyQt6.QtCore import QDate, Qt
import PyQt6.QtWidgets as QtWidgets
import inspect
from PyQt6.QtWidgets import(
    QDateEdit,
    QDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
)


def build_measurement_filter_query(**kwargs):
    return _build_measurement_filter_query(**kwargs)


def build_distinct_value_query(column_name, *, source_view="vw_measurement_export", filter_query=None):
    return _build_distinct_value_query(column_name, source_view=source_view, filter_query=filter_query)


def build_measurement_expression_clause(expression_text):
    return _build_measurement_expression_clause(expression_text)


def _record_filter_action(action: BugReportAction, *, enabled: bool | None = None) -> None:
    try:
        _bugreport_recorder.record(action, enabled=enabled)
    except Exception:
        # A local report must never change the user's filter workflow.
        return


_FILTER_DATE_ACTIONS = {
    "All dates": BugReportAction.OPTION_EXPORT_FILTER_DATE_ALL,
    "Today": BugReportAction.OPTION_EXPORT_FILTER_DATE_TODAY,
    "Yesterday": BugReportAction.OPTION_EXPORT_FILTER_DATE_YESTERDAY,
    "Last 7 days": BugReportAction.OPTION_EXPORT_FILTER_DATE_LAST_SEVEN_DAYS,
    "This month": BugReportAction.OPTION_EXPORT_FILTER_DATE_THIS_MONTH,
    "Custom": BugReportAction.OPTION_EXPORT_FILTER_DATE_CUSTOM,
}


def _record_filter_submission_options(has_nok_only: bool, date_preset) -> None:
    _record_filter_action(
        BugReportAction.OPTION_EXPORT_FILTER_HAS_NOK_ONLY,
        enabled=bool(has_nok_only),
    )
    action = _FILTER_DATE_ACTIONS.get(date_preset) if type(date_preset) is str else None
    if type(action) is BugReportAction:
        _record_filter_action(action)


def ensure_report_schema(database):
    from metroliza.reports.report_schema import ensure_report_schema as _ensure_report_schema

    return _ensure_report_schema(database)


def _normalize_filter_values(values):
    normalized_values = []
    for value in values or ():
        if value is None:
            continue
        text = str(value).strip()
        if text:
            normalized_values.append(text)
    return normalized_values


def _build_in_clause(column_name, values):
    normalized_values = _normalize_filter_values(values)
    if not normalized_values:
        return None

    escaped_values = []
    for value in normalized_values:
        escaped_values.append("'" + value.replace("'", "''") + "'")
    return f"{column_name} IN ({', '.join(escaped_values)})"


class FilterDialog(QDialog):
    FILTER_SECTIONS = (
        (
            "Measurement",
            (
                ("ax_label", "ax_search_input", "ax_list"),
                ("reference_label", "reference_search_input", "reference_list"),
                ("header_label", "header_search_input", "header_list"),
                ("selected_headers_label", None, "selected_headers_list"),
                ("status_code_label", "status_code_search_input", "status_code_list"),
            ),
        ),
        (
            "Report metadata",
            (
                ("part_name_label", "part_name_search_input", "part_name_list"),
                ("revision_label", "revision_search_input", "revision_list"),
                ("template_variant_label", "template_variant_search_input", "template_variant_list"),
                ("sample_number_label", "sample_number_search_input", "sample_number_list"),
                ("operator_name_label", "operator_name_search_input", "operator_name_list"),
                ("sample_number_kind_label", "sample_number_kind_search_input", "sample_number_kind_list"),
            ),
        ),
        (
            "Source",
            (
                ("filename_label", "filename_search_input", "filename_list"),
                ("parser_id_label", "parser_id_search_input", "parser_id_list"),
                ("template_family_label", "template_family_search_input", "template_family_list"),
            ),
        ),
    )
    _FILTER_LIST_ATTRS = (
        "ax_list",
        "reference_list",
        "header_list",
        "part_name_list",
        "revision_list",
        "template_variant_list",
        "sample_number_list",
        "operator_name_list",
        "sample_number_kind_list",
        "status_code_list",
        "filename_list",
        "parser_id_list",
        "template_family_list",
    )

    def __init__(self, parent=None, db_file=""):
        super().__init__(parent)

        self.setWindowTitle("Data filtering")
        if parent is not None and hasattr(parent, "windowIcon"):
            self.setWindowIcon(parent.windowIcon())
        self.setModal(True)

        self.db_file = db_file
        if self.parent() is not None and hasattr(self.parent(), "get_filter_query"):
            self.filter_query = self.parent().get_filter_query()
        else:
            self.filter_query = ""
        self._choice_scope_query = self.filter_query

        self._choice_status_labels = {}
        parent_state = getattr(parent, "filter_state", None)
        self._applied_scope_text = (summarize_filter_state(parent_state)[0] if isinstance(parent_state, FilterState)
                                    else "Existing database filter" if self.filter_query else "All values · All dates")
        self._list_selection_utils = ListSelectionUtils()
        self._discard_gate_active = False
        self._value_loader = None
        self._value_request = 0
        self._values_loading = False
        self._values_closed = False
        self._values_error = False
        self._values_source_changed = False
        self._typed_preview_request = 0
        self._typed_preview_loader = None
        self._typed_preview_scope = None
        self._typed_preview_status = ""

        self.setup_ui()

    @staticmethod
    def _multi_selection_mode():
        selection_mode_enum = getattr(getattr(QtWidgets, "QAbstractItemView", None), "SelectionMode", None)
        return getattr(selection_mode_enum, "MultiSelection", 2)

    @classmethod
    def _build_filter_sections(cls):
        return cls.FILTER_SECTIONS

    def _ensure_schema_ready(self):
        if str(self.db_file or "").strip():
            ensure_report_schema(self.db_file)

    def setup_ui(self):
        try:
            self.create_widgets()
            self.arrange_layout()
            apply_dialog_mnemonics(self, "filter")
            self.search_action = bind_search_shortcut(self, [
                (getattr(self, search), getattr(self, listing))
                for _, fields in self.FILTER_SECTIONS
                for _, search, listing in fields if search
            ] + [(self.header_search_input, self.selected_headers_list)])
            self._apply_list_theme_styles()
            self.connect_signals()
            self._refresh_filter_summary()
            self._committed_draft_snapshot = self._draft_snapshot()
            self.populate_list_widgets()
            self._setup_filter_commands()
            self._refresh_draft_presentation()
        except Exception as e:
            self.log_and_exit(e)

    def create_widgets(self):
        try:
            # Create labels and list widgets for each column to be filtered
            self.ax_label = QLabel("AX:")
            self.ax_list = QListWidget()
            self.ax_list.setSelectionMode(self._multi_selection_mode())

            self.reference_label = QLabel("Reference:")
            self.reference_list = QListWidget()
            self.reference_list.setSelectionMode(self._multi_selection_mode())

            self.header_label = QLabel("Header:")
            self.header_list = QListWidget()
            self.header_list.setSelectionMode(self._multi_selection_mode())
            self.all_headers_list = QListWidget()
            self.all_headers_list.setSelectionMode(self._multi_selection_mode())

            self.part_name_label = QLabel("Part name:")
            self.part_name_list = QListWidget()
            self.part_name_list.setSelectionMode(self._multi_selection_mode())

            self.revision_label = QLabel("Revision:")
            self.revision_list = QListWidget()
            self.revision_list.setSelectionMode(self._multi_selection_mode())

            self.template_variant_label = QLabel("Template variant:")
            self.template_variant_list = QListWidget()
            self.template_variant_list.setSelectionMode(self._multi_selection_mode())

            self.sample_number_label = QLabel("Sample number:")
            self.sample_number_list = QListWidget()
            self.sample_number_list.setSelectionMode(self._multi_selection_mode())

            self.operator_name_label = QLabel("Operator:")
            self.operator_name_list = QListWidget()
            self.operator_name_list.setSelectionMode(self._multi_selection_mode())

            self.sample_number_kind_label = QLabel("Sample number kind:")
            self.sample_number_kind_list = QListWidget()
            self.sample_number_kind_list.setSelectionMode(self._multi_selection_mode())

            self.status_code_label = QLabel("Measurement status:")
            self.status_code_list = QListWidget()
            self.status_code_list.setSelectionMode(self._multi_selection_mode())

            self.filename_label = QLabel("Filename:")
            self.filename_list = QListWidget()
            self.filename_list.setSelectionMode(self._multi_selection_mode())

            self.parser_id_label = QLabel("Parser ID:")
            self.parser_id_list = QListWidget()
            self.parser_id_list.setSelectionMode(self._multi_selection_mode())

            self.template_family_label = QLabel("Template family:")
            self.template_family_list = QListWidget()
            self.template_family_list.setSelectionMode(self._multi_selection_mode())

            self.selected_headers_label = QLabel("Selected headers:")
            self.selected_headers_list = QListWidget()
            self.selected_headers_list.setSelectionMode(self._multi_selection_mode())

            self.has_nok_button = QPushButton(REPORTS_WITH_NOK_LABEL)
            if hasattr(self.has_nok_button, "setCheckable"):
                self.has_nok_button.setCheckable(True)
            if hasattr(self.has_nok_button, "setChecked"):
                self.has_nok_button.setChecked(False)
            self.has_nok_button.setToolTip("Include every matching measurement from reports that contain at least one NOK.")
            self.measurement_nok_button = QPushButton(NOK_MEASUREMENTS_LABEL)
            self.measurement_nok_button.setCheckable(True)
            self.measurement_nok_button.setToolTip("Set Measurement status to NOK, even if there are no matching measurements.")

            self.date_range_label = QLabel("Date &range:")
            self.date_range_selector = QtWidgets.QComboBox()
            self.date_range_selector.addItems((
                "All dates", "Today", "Yesterday", "Last 7 days", "This month", "Custom",
            ))
            self.date_range_label.setBuddy(self.date_range_selector)
            self.date_range_selector.setAccessibleName("Date range")
            self.date_range_selector.setToolTip(
                "Inclusive local calendar dates. Choose Custom to edit From and To."
            )
            self.date_from_label = QLabel("Measurement date from:")
            self.date_from_calendar = QDateEdit(calendarPopup=True)
            self.date_from_calendar.setCalendarPopup(True)
            self.date_from_calendar.setDate(QDate(1970, 1, 1))
            self.date_from_calendar.setMinimumWidth(100)

            self.date_to_label = QLabel("Measurement date to:")
            self.date_to_calendar = QDateEdit(calendarPopup=True)
            self.date_to_calendar.setCalendarPopup(True)
            self.date_to_calendar.setDate(QDate.currentDate())
            self.date_to_calendar.setMinimumWidth(100)
            self.date_from_calendar.setAccessibleName("Measurement date from")
            self.date_to_calendar.setAccessibleName("Measurement date to")
            self.date_from_label.setBuddy(self.date_from_calendar)
            self.date_to_label.setBuddy(self.date_to_calendar)
            self.date_error_label = QLabel("")
            ui_foundation.set_status_variant(self.date_error_label, "danger")
            self.header_availability_label = QLabel("")
            self.header_availability_label.setTextFormat(Qt.TextFormat.PlainText)
            self.header_availability_label.setWordWrap(True)

            self.expression_label = QLabel("Advanced expression (optional):")
            self.expression_input = QLineEdit()
            self.expression_input.setPlaceholderText("Reference=REF1 AND Dimension=VAL1")
            expression_tooltip = (
                "Optional combined filter. Examples: Reference=REF1 AND Dimension=VAL1, "
                "Header IN (VAL1, VAL2) AND Status=NOK."
            )
            self.expression_label.setToolTip(expression_tooltip)
            self.expression_input.setToolTip(expression_tooltip)

            # Set the default selection for list widgets as "SELECT ALL"
            self.ax_list.addItem("SELECT ALL")
            self.reference_list.addItem("SELECT ALL")
            self.header_list.addItem("SELECT ALL")
            self.all_headers_list.addItem("SELECT ALL")
            self.part_name_list.addItem("SELECT ALL")
            self.revision_list.addItem("SELECT ALL")
            self.template_variant_list.addItem("SELECT ALL")
            self.sample_number_list.addItem("SELECT ALL")
            self.operator_name_list.addItem("SELECT ALL")
            self.sample_number_kind_list.addItem("SELECT ALL")
            self.status_code_list.addItem("SELECT ALL")
            self.filename_list.addItem("SELECT ALL")
            self.parser_id_list.addItem("SELECT ALL")
            self.template_family_list.addItem("SELECT ALL")

            # Create separate QLineEdit widgets for searching in each list widget
            self.ax_search_input = QLineEdit()
            self.ax_search_input.setPlaceholderText("Search AX...")
            self.reference_search_input = QLineEdit()
            self.reference_search_input.setPlaceholderText("Search reference...")
            self.header_search_input = QLineEdit()
            self.header_search_input.setPlaceholderText("Search header...")
            self.part_name_search_input = QLineEdit()
            self.part_name_search_input.setPlaceholderText("Search part name...")
            self.revision_search_input = QLineEdit()
            self.revision_search_input.setPlaceholderText("Search revision...")
            self.template_variant_search_input = QLineEdit()
            self.template_variant_search_input.setPlaceholderText("Search template variant...")
            self.sample_number_search_input = QLineEdit()
            self.sample_number_search_input.setPlaceholderText("Search sample number...")
            self.operator_name_search_input = QLineEdit()
            self.operator_name_search_input.setPlaceholderText("Search operator...")
            self.sample_number_kind_search_input = QLineEdit()
            self.sample_number_kind_search_input.setPlaceholderText("Search sample number kind...")
            self.status_code_search_input = QLineEdit()
            self.status_code_search_input.setPlaceholderText("Search status code...")
            self.filename_search_input = QLineEdit()
            self.filename_search_input.setPlaceholderText("Search filename...")
            self.parser_id_search_input = QLineEdit()
            self.parser_id_search_input.setPlaceholderText("Search parser ID...")
            self.template_family_search_input = QLineEdit()
            self.template_family_search_input.setPlaceholderText("Search template family...")

            # Create a button to apply the filters
            self.apply_button = QPushButton("Apply Filters")
            if hasattr(self.apply_button, "setDefault"):
                self.apply_button.setDefault(True)
            if hasattr(self.apply_button, "setAutoDefault"):
                self.apply_button.setAutoDefault(True)

            # Create a button to select today's date as "date TO"
            self.select_today_button = QPushButton("Select today")

            # Create a button to select the beginning of time
            self.select_beginning_button = QPushButton("Select beginning of time")
            self._update_date_field_state()
            self.reset_button = QPushButton("Reset draft")
            self.cancel_button = QPushButton("Cancel")
            self.filter_summary_label = ui_foundation.status_chip("No active filters", variant="neutral")
            self.draft_status_label = ui_foundation.status_chip("Draft unchanged since opening", variant="neutral")
            self.clear_search_button = QPushButton("Clear searches")
            self.clear_values_button = QPushButton("Clear value selections (All)")
            self.clear_expression_button = QPushButton("Clear expression")
            self.saved_filters_button = QPushButton("Saved filters…")
            self.saved_filters_button.setToolTip("Save the current filter as a named draft or load a saved filter.")
            self.typed_mode_button = self.typed_preview_button = None
            if callable(getattr(self.parent(), "typed_report_filter_blocker", None)):
                self.typed_mode_button = QPushButton("Typed expression")
                self.typed_mode_button.setCheckable(True)
                self.typed_mode_button.setToolTip(
                    "Use typed fields. Text such as 001 keeps its leading zeros. Available fields: "
                    "Reference (Ref), Dimension, Axis, Status, Measurement (meas), Date. "
                    "Available with Whole database, Main plots and local XLSX."
                )
                self.typed_preview_button = QPushButton("Preview rows…")
                set_available(
                    self.typed_preview_button, False,
                    "Choose typed mode and wait for filter values to load.",
                )
            ui_foundation.configure_accessibility(
                self.expression_input,
                name="Advanced report filter expression",
                description=expression_tooltip,
            )
            ui_foundation.configure_accessibility(
                self.filter_summary_label,
                name="Report filter validation and active condition summary",
            )
            ui_foundation.configure_accessibility(self.has_nok_button, name=REPORTS_WITH_NOK_LABEL)
            ui_foundation.configure_accessibility(self.measurement_nok_button, name=NOK_MEASUREMENTS_LABEL)
        except Exception as e:
            self.log_and_exit(e)

    def arrange_layout(self):
        try:
            from metroliza.ui.workflow_accessibility import WorkflowBody, scrollable_body

            outer = QtWidgets.QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            attach_help_menu_to_layout(outer, self, [("Filtering manual", 'export_filtering')])
            body = WorkflowBody()
            self.layout = QtWidgets.QVBoxLayout(body)
            self.layout.setContentsMargins(8, 8, 8, 8)
            self.layout.setSpacing(4)
            ui_foundation.apply_metroliza_theme(self)

            self.layout.addWidget(self.draft_status_label)
            search_help = QtWidgets.QLabel("Search hides choices only; hidden selections still filter data. [Ctrl+F]")
            search_help.setWordWrap(True)
            self.layout.addWidget(search_help)
            utility = QtWidgets.QHBoxLayout()
            for button in (self.clear_search_button, self.clear_values_button, self.clear_expression_button,
                           self.saved_filters_button):
                utility.addWidget(button)
            self.layout.addLayout(utility)
            self._add_filter_tabs(self.layout)
            self._add_filter_footer(self.layout)
            outer.addWidget(scrollable_body(body, "Report filter settings"), 1)
            self._apply_window_size_constraints()
        except Exception as e:
            self.log_and_exit(e)

    def _add_filter_tabs(self, parent_layout):
        self.filter_tabs = QtWidgets.QTabWidget()
        self.filter_tabs.tabBar().setAccessibleName("Report filter categories")
        for title, field_specs in self._build_filter_sections():
            tab_page = QtWidgets.QWidget()
            tab_layout = QtWidgets.QVBoxLayout(tab_page)
            tab_layout.setContentsMargins(0, 0, 0, 0)

            scroll_area = QtWidgets.QScrollArea()
            scroll_area.setAccessibleName(f"{title} filter choices")
            scroll_area.setWidgetResizable(True)
            scroll_content = QtWidgets.QWidget()
            section_layout = QGridLayout(scroll_content)
            section_layout.setContentsMargins(8, 8, 8, 8)
            section_layout.setHorizontalSpacing(8)
            section_layout.setVerticalSpacing(8)
            self._add_filter_group(section_layout, field_specs, max_columns=3)
            scroll_area.setWidget(scroll_content)
            tab_layout.addWidget(scroll_area)

            self.filter_tabs.addTab(tab_page, title)

        parent_layout.addWidget(self.filter_tabs, 1)

    def _add_filter_group(self, group_layout, field_specs, *, max_columns=3):
        for index, (label_attr, search_attr, list_attr) in enumerate(field_specs):
            row = index // max_columns
            column = index % max_columns
            field_widget = QtWidgets.QWidget()
            field_layout = QtWidgets.QVBoxLayout(field_widget)
            field_layout.setContentsMargins(0, 0, 0, 0)
            field_layout.setSpacing(4)

            field_label = getattr(self, label_attr)
            label_text = field_label.text().removesuffix(":")
            field_layout.addWidget(field_label)
            if search_attr is not None:
                search_widget = getattr(self, search_attr)
                ui_foundation.configure_accessibility(search_widget, name=f"Search {label_text.lower()} choices")
                self._set_widget_size_policy(search_widget, min_width=150)
                field_layout.addWidget(search_widget)

            list_widget = getattr(self, list_attr)
            ui_foundation.configure_accessibility(list_widget, name=f"{label_text} choices")
            self._set_widget_size_policy(list_widget, min_width=150, min_height=110, expands_vertically=True)
            if list_attr in self._FILTER_LIST_ATTRS:
                from metroliza.ui.filter_presentation import list_choice_text
                label = QtWidgets.QLabel(list_choice_text(list_widget, all_marker="SELECT ALL"))
                label.setWordWrap(True)
                field_layout.addWidget(label)
                self._choice_status_labels[list_widget] = label
            field_layout.addWidget(list_widget, 1)
            if list_attr == "selected_headers_list":
                field_layout.addWidget(self.header_availability_label)
            group_layout.addWidget(field_widget, row, column)

        for column in range(max_columns):
            group_layout.setColumnStretch(column, 1)

    def _add_filter_footer(self, parent_layout):
        footer_widget = QtWidgets.QWidget()
        footer_widget.setStyleSheet("QPushButton { min-height: 1.7em; }")
        footer_layout = QGridLayout(footer_widget)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setHorizontalSpacing(8)
        # Preserve full-height controls and the menu on the compact 480px surface.
        # Six compact gaps leave the footer's own minimum inside its allocation.
        footer_layout.setVerticalSpacing(2)

        footer_layout.addWidget(self.expression_label, 0, 0)
        footer_layout.addWidget(self.expression_input, 0, 1, 1, 3)
        footer_layout.addWidget(self.date_range_label, 1, 0)
        footer_layout.addWidget(self.date_range_selector, 1, 1)
        footer_layout.addWidget(self.date_from_label, 2, 0)
        footer_layout.addWidget(self.date_from_calendar, 2, 1)
        footer_layout.addWidget(self.select_beginning_button, 2, 2)
        footer_layout.addWidget(self.has_nok_button, 2, 3)
        footer_layout.addWidget(self.date_to_label, 3, 0)
        footer_layout.addWidget(self.date_to_calendar, 3, 1)
        footer_layout.addWidget(self.select_today_button, 3, 2)
        footer_layout.addWidget(self.measurement_nok_button, 3, 3)
        footer_layout.addWidget(self.date_error_label, 4, 0, 1, 3)
        footer_layout.addWidget(self.filter_summary_label, 5, 0, 1, 3)
        self.setTabOrder(self.date_range_selector, self.date_from_calendar)
        self.setTabOrder(self.date_from_calendar, self.date_to_calendar)

        action_layout = QtWidgets.QHBoxLayout()
        action_layout.setContentsMargins(0, 0, 0, 0)
        if self.typed_mode_button is not None:
            action_layout.addWidget(self.typed_mode_button)
            action_layout.addWidget(self.typed_preview_button)
        action_layout.addStretch(1)
        action_layout.addWidget(self.reset_button)
        ui_foundation.add_workflow_footer(action_layout, cancel=self.cancel_button, apply=self.apply_button)
        footer_layout.addLayout(action_layout, 6, 0, 1, 4)
        footer_layout.setColumnStretch(1, 1)
        footer_layout.setColumnStretch(3, 1)
        parent_layout.addWidget(footer_widget)

    def _set_widget_size_policy(self, widget, *, min_width=None, min_height=None, expands_vertically=False):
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

    def _apply_window_size_constraints(self):
        ui_foundation.configure_window_size(
            self,
            minimum=(620, 420),
            initial=(760, 560),
            screen_margin=48,
        )

    def connect_signals(self):
        try:
            self.ax_search_input.textChanged.connect(lambda: self.search_list_widgets(self.ax_list, self.ax_search_input.text()))
            self.header_search_input.textChanged.connect(lambda: self.search_list_widgets(self.header_list, self.header_search_input.text()))
            self.reference_search_input.textChanged.connect(lambda: self.search_list_widgets(self.reference_list, self.reference_search_input.text()))
            self.part_name_search_input.textChanged.connect(lambda: self.search_list_widgets(self.part_name_list, self.part_name_search_input.text()))
            self.revision_search_input.textChanged.connect(lambda: self.search_list_widgets(self.revision_list, self.revision_search_input.text()))
            self.template_variant_search_input.textChanged.connect(lambda: self.search_list_widgets(self.template_variant_list, self.template_variant_search_input.text()))
            self.sample_number_search_input.textChanged.connect(lambda: self.search_list_widgets(self.sample_number_list, self.sample_number_search_input.text()))
            self.operator_name_search_input.textChanged.connect(lambda: self.search_list_widgets(self.operator_name_list, self.operator_name_search_input.text()))
            self.sample_number_kind_search_input.textChanged.connect(lambda: self.search_list_widgets(self.sample_number_kind_list, self.sample_number_kind_search_input.text()))
            self.status_code_search_input.textChanged.connect(lambda: self.search_list_widgets(self.status_code_list, self.status_code_search_input.text()))
            self.filename_search_input.textChanged.connect(lambda: self.search_list_widgets(self.filename_list, self.filename_search_input.text()))
            self.parser_id_search_input.textChanged.connect(lambda: self.search_list_widgets(self.parser_id_list, self.parser_id_search_input.text()))
            self.template_family_search_input.textChanged.connect(lambda: self.search_list_widgets(self.template_family_list, self.template_family_search_input.text()))

            self._dimension_selections = {
                getattr(self, attr_name): {
                    item.text()
                    for item in getattr(self, attr_name).selectedItems()
                    if item is not None and hasattr(item, "text")
                }
                for attr_name in self._FILTER_LIST_ATTRS
                if getattr(self, attr_name, None) is not None
            }
            for attr_name in self._FILTER_LIST_ATTRS:
                widget = getattr(self, attr_name)
                widget.itemSelectionChanged.connect(
                    lambda lw=widget: self._normalize_dimension_selection(lw)
                )
            # Normalize scope before dependent refreshes see the selection.
            self.header_list.itemSelectionChanged.connect(self.update_selected_headers)
            self.reference_list.itemSelectionChanged.connect(self.on_reference_selection_changed)

            self._connect_shift_range_for_list(self.ax_list)
            self._connect_shift_range_for_list(self.reference_list)
            self._connect_shift_range_for_list(self.header_list)
            self._connect_shift_range_for_list(self.part_name_list)
            self._connect_shift_range_for_list(self.revision_list)
            self._connect_shift_range_for_list(self.template_variant_list)
            self._connect_shift_range_for_list(self.sample_number_list)
            self._connect_shift_range_for_list(self.operator_name_list)
            self._connect_shift_range_for_list(self.sample_number_kind_list)
            self._connect_shift_range_for_list(self.status_code_list)
            self._connect_shift_range_for_list(self.filename_list)
            self._connect_shift_range_for_list(self.parser_id_list)
            self._connect_shift_range_for_list(self.template_family_list)
            self._connect_shift_range_for_list(self.selected_headers_list)

            self.select_today_button.clicked.connect(self.select_today_as_date_to)
            self.select_beginning_button.clicked.connect(self.select_beginning_of_time)
            self.apply_button.clicked.connect(self.apply_filters)
            self.reset_button.clicked.connect(self._request_reset_draft)
            self.cancel_button.clicked.connect(self._request_cancel)
            self.clear_search_button.clicked.connect(self._clear_searches)
            self.clear_values_button.clicked.connect(self._clear_value_selections)
            self.clear_expression_button.clicked.connect(self.expression_input.clear)
            self.saved_filters_button.clicked.connect(self._show_saved_filters)
            ui_foundation.configure_dialog_button_roles(
                primary=self.apply_button,
                secondary=(self.cancel_button,),
                quiet=(
                    self.reset_button,
                    self.select_today_button,
                    self.select_beginning_button,
                ),
            )
            for list_widget in (
                self.ax_list,
                self.header_list,
                self.reference_list,
                self.part_name_list,
                self.revision_list,
                self.template_variant_list,
                self.sample_number_list,
                self.operator_name_list,
                self.sample_number_kind_list,
                self.status_code_list,
                self.filename_list,
                self.parser_id_list,
                self.template_family_list,
                self.selected_headers_list,
            ):
                list_widget.itemSelectionChanged.connect(self._refresh_filter_summary)
            if hasattr(self.date_from_calendar, "dateChanged"):
                self.date_from_calendar.dateChanged.connect(self._date_fields_edited)
            if hasattr(self.date_to_calendar, "dateChanged"):
                self.date_to_calendar.dateChanged.connect(self._date_fields_edited)
            self.date_range_selector.currentTextChanged.connect(self._apply_date_preset)
            if hasattr(self.has_nok_button, "toggled"):
                self.has_nok_button.toggled.connect(self._refresh_filter_summary)
            self.measurement_nok_button.toggled.connect(self._select_only_nok_measurements)
            if hasattr(self.expression_input, "textChanged"):
                self.expression_input.textChanged.connect(self._refresh_filter_summary)
            if self.typed_mode_button is not None:
                self.typed_mode_button.toggled.connect(self._typed_mode_changed)
                self.typed_preview_button.clicked.connect(self._request_typed_preview)
        except Exception as e:
            self.log_and_exit(e)


    def _setup_filter_commands(self):
        from metroliza.ui.filter_presentation import FilterCommandBindings

        self.filter_commands = FilterCommandBindings(self, (
            ("Ctrl+S", self.apply_button), ("Ctrl+Shift+R", self.reset_button), ("Ctrl+W", self.cancel_button),
        ))
        ordered = [self.clear_search_button, self.clear_values_button, self.clear_expression_button,
                   self.saved_filters_button, self.filter_tabs]
        for _title, fields in self.FILTER_SECTIONS:
            for _label, search, listing in fields:
                if search:
                    ordered.append(getattr(self, search))
                ordered.append(getattr(self, listing))
        ordered.append(self.expression_input)
        if self.typed_mode_button is not None:
            ordered.extend((self.typed_mode_button, self.typed_preview_button))
        ordered.extend((self.date_range_selector, self.date_from_calendar,
                        self.date_to_calendar, self.select_beginning_button, self.select_today_button,
                        self.has_nok_button, self.measurement_nok_button,
                        self.reset_button, self.cancel_button, self.apply_button))
        for first, second in zip(ordered, ordered[1:]):
            self.setTabOrder(first, second)

    def _refresh_choice_presentation(self, widget):
        label = getattr(self, "_choice_status_labels", {}).get(widget)
        if label is not None:
            from metroliza.ui.filter_presentation import list_choice_text

            text = list_choice_text(widget, all_marker="SELECT ALL")
            label.setText(text)
            widget.setAccessibleDescription(text)

    def _refresh_draft_presentation(self):
        label = getattr(self, "draft_status_label", None)
        if label is None:
            return
        state = "Draft edited; applied scope is unchanged" if self._is_dirty() else "Draft unchanged since opening or Apply"
        label.setText(f"{state}\nApplied: {self._applied_scope_text}")
        label.setToolTip(label.text())

    def _clear_searches(self):
        for _title, fields in self.FILTER_SECTIONS:
            for _label, search, _listing in fields:
                if search:
                    getattr(self, search).clear()

    def _clear_value_selections(self):
        for name in self._FILTER_LIST_ATTRS:
            widget = getattr(self, name)
            self._set_selected_values(widget, ())
            self._refresh_choice_presentation(widget)
        self.update_selected_headers()
        self._refresh_filter_summary()

    def _apply_list_theme_styles(self):
        highlight_name = ui_theme_tokens.SELECTED_ROW_BACKGROUND_FALLBACK
        for list_widget in (
            getattr(self, 'ax_list', None),
            getattr(self, 'reference_list', None),
            getattr(self, 'header_list', None),
            getattr(self, 'part_name_list', None),
            getattr(self, 'revision_list', None),
            getattr(self, 'template_variant_list', None),
            getattr(self, 'sample_number_list', None),
            getattr(self, 'operator_name_list', None),
            getattr(self, 'sample_number_kind_list', None),
            getattr(self, 'status_code_list', None),
            getattr(self, 'filename_list', None),
            getattr(self, 'parser_id_list', None),
            getattr(self, 'template_family_list', None),
            getattr(self, 'selected_headers_list', None),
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

    def _connect_shift_range_for_list(self, list_widget):
        self._list_selection_utils.connect_shift_range_behavior(list_widget)

    def _handle_list_item_pressed(self, list_widget, item):
        self._list_selection_utils.handle_shift_range_press(list_widget, item)

    @staticmethod
    def _selected_value_count(list_widget):
        if list_widget is None or not hasattr(list_widget, "selectedItems"):
            return 0
        values = [
            item.text()
            for item in list_widget.selectedItems()
            if item is not None and hasattr(item, "text")
        ]
        if "SELECT ALL" in values:
            return 0
        return len(values)

    def _filter_expression_text(self):
        expression_input = getattr(self, "expression_input", None)
        if expression_input is None or not hasattr(expression_input, "text"):
            return ""
        return str(expression_input.text() or "").strip()

    def _validate_filter_expression(self):
        expression_text = self._filter_expression_text()
        if expression_text:
            build_measurement_expression_clause(expression_text)
        return expression_text

    def _draft_snapshot(self):
        selections = []
        for attr_name in self._FILTER_LIST_ATTRS:
            list_widget = getattr(self, attr_name, None)
            values = ()
            if list_widget is not None and hasattr(list_widget, "selectedItems"):
                values = tuple(
                    sorted(
                        item.text()
                        for item in list_widget.selectedItems()
                        if item is not None and hasattr(item, "text")
                    )
                )
            selections.append((attr_name, values))
        date_from = (
            self.date_from_calendar.date().toString("yyyy-MM-dd")
            if hasattr(self, "date_from_calendar")
            else "1970-01-01"
        )
        date_to = (
            self.date_to_calendar.date().toString("yyyy-MM-dd")
            if hasattr(self, "date_to_calendar")
            else QDate.currentDate().toString("yyyy-MM-dd")
        )
        has_nok_only = bool(getattr(self.has_nok_button, "isChecked", lambda: False)())
        selector = getattr(self, "date_range_selector", None)
        preset = selector.currentText() if selector is not None else (
            "Custom" if self._has_custom_date_range() else "All dates"
        )
        return (
            tuple(selections), date_from, date_to, has_nok_only,
            self._filter_expression_text(), preset, self._typed_mode(),
        )

    def _is_dirty(self):
        committed = getattr(self, "_committed_draft_snapshot", self._draft_snapshot())
        return self._draft_snapshot() != committed

    def _has_active_draft(self):
        selections, _date_from, _date_to, has_nok_only, expression, _preset, typed = self._draft_snapshot()
        has_selected_values = any(
            any(value != "SELECT ALL" for value in selected_values)
            for _attr_name, selected_values in selections
        )
        return bool(
            has_selected_values
            or has_nok_only
            or expression
            or typed
            or self._has_custom_date_range()
        )

    def _confirm_discard(self, *, title, message):
        result = QtWidgets.QMessageBox.question(
            self,
            title,
            message,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        return result == QtWidgets.QMessageBox.StandardButton.Yes

    def _set_selected_values(self, list_widget, selected_values):
        if list_widget is None or not hasattr(list_widget, "count"):
            return
        previous_state = list_widget.blockSignals(True) if hasattr(list_widget, "blockSignals") else False
        try:
            selected_lookup = set(selected_values)
            # Legacy mixed saved states retain concrete values (the narrower scope).
            if selected_lookup - {"SELECT ALL"}:
                selected_lookup.discard("SELECT ALL")
            for row in range(list_widget.count()):
                item = list_widget.item(row)
                if item is not None and hasattr(item, "setSelected") and hasattr(item, "text"):
                    item.setSelected(item.text() in selected_lookup)
        finally:
            if hasattr(list_widget, "blockSignals"):
                list_widget.blockSignals(previous_state)
        if hasattr(self, "_dimension_selections"):
            self._dimension_selections[list_widget] = selected_lookup
        self._refresh_choice_presentation(list_widget)

    def _normalize_dimension_selection(self, widget):
        values = {item.text() for item in widget.selectedItems()}
        previous = set(self._dimension_selections.get(widget, set()))
        if "SELECT ALL" in values and len(values) > 1:
            values = {"SELECT ALL"} if "SELECT ALL" not in previous else values - {"SELECT ALL"}
            self._set_selected_values(widget, values)
        self._dimension_selections[widget] = values
        if values - previous:
            _record_filter_action(BugReportAction.WORKFLOW_EXPORT_FILTER_CRITERIA_ADDED)
        if previous - values:
            _record_filter_action(BugReportAction.WORKFLOW_EXPORT_FILTER_CRITERIA_REMOVED)
        self._refresh_choice_presentation(widget)

    def _restore_draft_snapshot(self, snapshot):
        selections, date_from, date_to, has_nok_only, expression, preset, typed = snapshot
        if self.typed_mode_button is not None:
            self.typed_mode_button.setChecked(typed)
        for attr_name, selected_values in selections:
            widget = getattr(self, attr_name, None)
            self._retain_saved_choices(widget, selected_values)
            self._set_selected_values(widget, selected_values)
        if hasattr(self, "date_from_calendar"):
            self.date_from_calendar.setDate(QDate.fromString(date_from, "yyyy-MM-dd"))
        if hasattr(self, "date_to_calendar"):
            self.date_to_calendar.setDate(QDate.fromString(date_to, "yyyy-MM-dd"))
        self._set_date_preset_label(preset)
        if hasattr(self.has_nok_button, "setChecked"):
            self.has_nok_button.setChecked(has_nok_only)
        if hasattr(self.expression_input, "setText"):
            self.expression_input.setText(expression)
        self._reconcile_date_preset()
        self.update_selected_headers()
        self._refresh_filter_summary()
        self.on_reference_selection_changed()

    @staticmethod
    def _retain_saved_choices(widget, selected_values):
        if not selected_values or widget is None:
            return
        available = {widget.item(row).text() for row in range(widget.count())}
        for value in selected_values:
            if value != "SELECT ALL" and value not in available:
                item = QListWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, "unavailable")
                item.setToolTip("Unavailable in the loaded choices; retained in the filter")
                widget.addItem(item)

    def _show_saved_filters(self):
        from metroliza.ui.report_filter_presets import ReportFilterPresets

        store = ReportFilterPresets()
        presets, unavailable = store.load()
        typed_presets, typed_unavailable = self._read_typed_preset_menu(store)
        menu = QtWidgets.QMenu(self)
        typed = self._typed_mode()
        save = menu.addAction("Save typed filter draft as…" if typed else "Save filter draft as…")
        set_available(
            save, (not self._values_loading and not self._values_error and bool(self._filter_expression_text())
                         and self._validate_date_range()) if typed else self.apply_button.isEnabled(),
            "Wait for values to load and enter a valid filter before saving.",
        )
        save.triggered.connect(lambda: self._save_filter_draft(store))
        menu.addSeparator()
        self._add_saved_filter_actions(menu, presets, unavailable)
        self._add_saved_filter_actions(menu, typed_presets, typed_unavailable, typed_store=store)
        if not any((presets, unavailable, typed_presets, typed_unavailable)):
            set_available(menu.addAction("No saved filters"), False, "Save a filter to reuse it here.")
        menu.exec(self.saved_filters_button.mapToGlobal(self.saved_filters_button.rect().bottomLeft()))

    def _read_typed_preset_menu(self, store):
        if self.typed_mode_button is None:
            return [], []
        try:
            return store.load_typed()
        except (OSError, ValueError) as error:
            return [], [("Typed preset file", str(error))]

    def _add_saved_filter_actions(self, menu, presets, unavailable, *, typed_store=None):
        typed = typed_store is not None
        load_label = "Load typed as draft" if typed else "Load as draft"
        unavailable_label = "Unavailable typed preset" if typed else "Unavailable"
        for name, state in presets:
            label = name.replace("&", "&&")
            action = menu.addAction(f"{load_label}: {label}")
            set_available(action, not self._values_loading, "Wait for filter values to load.")
            action.triggered.connect(lambda _checked, value=state: self._load_saved_filter(value, typed=typed))
        for name, detail in unavailable:
            label = (name if typed else " ".join(name.split())).replace("&", "&&")
            message = menu.addAction(f"{unavailable_label}: {label}…")
            message.triggered.connect(
                lambda _checked, key=name, reason=detail: self._show_unavailable_entry(key, reason, typed_store)
            )

    def _show_unavailable_entry(self, name, reason, typed_store):
        try:
            draft = typed_store.load_typed_repair_draft(name) if typed_store is not None else None
        except (OSError, ValueError) as error:
            self._show_unavailable_filter(str(error))
            return
        if draft is None:
            self._show_unavailable_filter(reason)
            return
        self._show_unavailable_filter(reason, repair_draft=draft)

    def _show_unavailable_filter(self, reason, *, title="Saved filter unavailable", repair_draft=None):
        message = QtWidgets.QMessageBox(self)
        message.setWindowTitle(title)
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setText(reason)
        edit = None
        if repair_draft is not None:
            message.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Close)
            edit = message.addButton("Edit expression…", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        message.exec()
        if edit is not None and message.clickedButton() is edit:
            self._edit_typed_preset_expression(repair_draft)

    def _edit_typed_preset_expression(self, draft):
        text, accepted = QtWidgets.QInputDialog.getMultiLineText(
            self, "Edit saved filter expression", "Choose fields and operators from the current catalog.",
            draft.expression_text,
        )
        if accepted and text.strip() != draft.expression_text.strip():
            self._load_saved_filter(replace(draft, expression_text=text), typed=True)

    def _save_filter_draft(self, store):
        typed = self._typed_mode()
        name, accepted = QtWidgets.QInputDialog.getText(self, "Save filter", "Filter name")
        if not accepted:
            return
        name = name.strip()
        try:
            record = store.typed_record(name) if typed else None
            exists = record is not None if typed else store.contains_name(name)
            if exists:
                replace = QtWidgets.QMessageBox.question(
                    self, "Replace saved filter?", f"Replace the saved filter {name!r}? Its previous conditions will be lost.",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.No,
                )
                if replace != QtWidgets.QMessageBox.StandardButton.Yes:
                    return
            state = self._current_filter_state()
            if typed:
                store.save_typed(name, state, expected_record=record)
            else:
                store.save(name, state)
        except (OSError, ValueError) as error:
            if typed:
                self._show_unavailable_filter(str(error), title="Could not save typed filter")
            else:
                QtWidgets.QMessageBox.warning(self, "Save filter", "Could not save the filter. Check its name and conditions.")

    def _load_saved_filter(self, state, *, typed=False):
        if typed:
            error = self._typed_preset_draft_error(state)
            if error:
                self._show_unavailable_filter(error)
                return
            self._stop_typed_preview()
            self._typed_preview_scope = None
            self._typed_preview_status = ""
        selections = tuple((name, getattr(state, name.removesuffix("_list") + "_values"))
                           for name in self._FILTER_LIST_ATTRS)
        date_from = state.date_from or "1970-01-01"
        date_to = state.date_to or QDate.currentDate().toString("yyyy-MM-dd")
        preset = "Custom" if (state.date_from or state.date_to) else "All dates"
        self._restore_draft_snapshot((selections, date_from, date_to, state.has_nok_only,
                                      state.expression_text, preset, typed))

    def _typed_preset_draft_error(self, state):
        if self.typed_mode_button is None:
            return "This dialog cannot load a typed Reports draft."
        from metroliza.ui.report_filter_presets import typed_preset_expression_fits

        if not typed_preset_expression_fits(state.expression_text, self.expression_input.maxLength()):
            return "The saved typed expression is too long for the filter editor."
        for label, value, calendar in (
            ("From", state.date_from, self.date_from_calendar),
            ("To", state.date_to, self.date_to_calendar),
        ):
            if value is not None:
                day = QDate.fromString(value, "yyyy-MM-dd")
                if not day.isValid() or not calendar.minimumDate() <= day <= calendar.maximumDate():
                    return f"The saved {label} date is outside the date control's range."
        return ""

    def _reset_draft(self):
        if self.typed_mode_button is not None:
            self.typed_mode_button.setChecked(False)
        for attr_name in self._FILTER_LIST_ATTRS:
            self._set_selected_values(getattr(self, attr_name, None), ())
        self._set_date_preset_label("All dates")
        self._apply_date_preset("All dates")
        if hasattr(self.has_nok_button, "setChecked"):
            self.has_nok_button.setChecked(False)
        self.expression_input.clear()
        self.update_selected_headers()
        self._refresh_filter_summary()

    def _request_reset_draft(self):
        has_active_draft = self._has_active_draft()
        if has_active_draft and not self._confirm_discard(
            title="Reset filter draft?",
            message=(
                "Reset every condition in this draft? The applied filter will not change "
                "until you choose Apply Filters."
            ),
        ):
            return
        self._reset_draft()
        if has_active_draft:
            _record_filter_action(BugReportAction.WORKFLOW_EXPORT_FILTER_RESET)

    def _request_cancel(self):
        self.reject()

    def _discard_draft_if_allowed(self):
        """Guard every native reject path and restore retained modeless state once."""

        if self._discard_gate_active:
            return False
        if not self._is_dirty():
            self._stop_value_load()
            self._stop_typed_preview()
            return True
        if self.isVisible():
            self._discard_gate_active = True
            try:
                allowed = self._confirm_discard(
                    title="Discard filter changes?",
                    message="Discard the changes made since this filter dialog was opened?",
                )
            finally:
                self._discard_gate_active = False
            if not allowed:
                return False
        self._stop_value_load()
        self._stop_typed_preview()
        committed = getattr(self, "_committed_draft_snapshot", None)
        if committed is not None:
            self._restore_draft_snapshot(committed)
            _record_filter_action(BugReportAction.WORKFLOW_EXPORT_FILTER_CANCELLED)
        return True

    def reject(self):
        if not self._discard_draft_if_allowed():
            return
        # Discard already cancelled the old draft request. Let the committed
        # scope refresh finish for this retained dialog, without a hidden duck.
        self._dismiss_value_progress()
        super().reject()

    def showEvent(self, event):
        super().showEvent(event)
        self._reconcile_date_preset()
        if self._values_closed or not self._values_loading:
            self._values_closed = False
            self.populate_list_widgets()

    def _selected_filter_counts(self):
        field_widgets = (
            ("AX", "ax_list"),
            ("Reference", "reference_list"),
            ("Header", "header_list"),
            ("Part", "part_name_list"),
            ("Revision", "revision_list"),
            ("Variant", "template_variant_list"),
            ("Sample", "sample_number_list"),
            ("Operator", "operator_name_list"),
            ("Sample kind", "sample_number_kind_list"),
            ("Status", "status_code_list"),
            ("Filename", "filename_list"),
            ("Parser", "parser_id_list"),
            ("Template family", "template_family_list"),
        )
        return {
            label: self._selected_value_count(getattr(self, attribute, None))
            for label, attribute in field_widgets
        }

    @staticmethod
    def _preset_dates(preset):
        today = QDate.currentDate()
        return {
            "All dates": (QDate(1970, 1, 1), today),
            "Today": (today, today),
            "Yesterday": (today.addDays(-1), today.addDays(-1)),
            "Last 7 days": (today.addDays(-6), today),
            "This month": (QDate(today.year(), today.month(), 1), today),
        }.get(preset)

    def _update_date_field_state(self):
        enabled = self.date_range_selector.currentText() != "All dates"
        set_available(self.date_from_calendar, enabled, "Choose a custom date range to edit dates.")
        set_available(self.date_to_calendar, enabled, "Choose a custom date range to edit dates.")
        set_available(self.select_beginning_button, enabled, "Choose a custom date range to edit dates.")
        set_available(self.select_today_button, enabled, "Choose a custom date range to edit dates.")

    def _set_date_preset_label(self, preset):
        blocked = self.date_range_selector.blockSignals(True)
        self.date_range_selector.setCurrentText(preset)
        self.date_range_selector.blockSignals(blocked)
        self._update_date_field_state()

    def _apply_date_preset(self, preset):
        dates = self._preset_dates(preset)
        if dates is not None:
            for widget, date in zip((self.date_from_calendar, self.date_to_calendar), dates):
                blocked = widget.blockSignals(True)
                widget.setDate(date)
                widget.blockSignals(blocked)
        self._update_date_field_state()
        self._refresh_filter_summary()

    def _date_fields_edited(self):
        self._set_date_preset_label("Custom")
        self._refresh_filter_summary()

    def _reconcile_date_preset(self):
        """Refresh All dates; keep concrete dates for stale relative presets."""
        selector = getattr(self, "date_range_selector", None)
        if selector is None:
            return
        preset = selector.currentText()
        dates = self._preset_dates(preset)
        if dates is None:
            return
        actual = (self.date_from_calendar.date(), self.date_to_calendar.date())
        if actual != dates:
            previous = self._draft_snapshot()
            if preset == "All dates":
                self._apply_date_preset(preset)
            else:
                self._set_date_preset_label("Custom")
            if previous == getattr(self, "_committed_draft_snapshot", None):
                self._committed_draft_snapshot = self._draft_snapshot()
            self._refresh_filter_summary()

    def _has_custom_date_range(self) -> bool:
        selector = getattr(self, "date_range_selector", None)
        if selector is not None:
            return selector.currentText() != "All dates"
        # Query-only legacy callers can supply calendars without creating UI.
        if not hasattr(self, "date_from_calendar") or not hasattr(self, "date_to_calendar"):
            return False
        return (
            self.date_from_calendar.date().toString("yyyy-MM-dd") != "1970-01-01"
            or self.date_to_calendar.date().toString("yyyy-MM-dd")
            != QDate.currentDate().toString("yyyy-MM-dd")
        )

    def _date_range_summary(self):
        selector = getattr(self, "date_range_selector", None)
        if selector is None:
            return ""
        preset = selector.currentText()
        if preset == "All dates":
            return "All dates"
        start = self.date_from_calendar.date().toString("yyyy-MM-dd")
        end = self.date_to_calendar.date().toString("yyyy-MM-dd")
        return f"{preset}: {start} to {end}"

    def _validate_filter_expression(self, expression_text: str) -> str:
        if not expression_text:
            return ""
        try:
            build_measurement_expression_clause(expression_text)
        except (KeyError, TypeError, ValueError) as exc:
            return str(exc)
        return ""

    def _set_filter_apply_enabled(self, enabled: bool) -> None:
        button = getattr(self, "apply_button", None)
        if button is not None and hasattr(button, "setEnabled"):
            set_available(
                button, enabled,
                "Correct the filter or preview the typed draft as shown in the summary.",
            )

    def _typed_mode(self):
        button = getattr(self, "typed_mode_button", None)
        return button is not None and button.isChecked()

    def _typed_mode_changed(self):
        self._stop_typed_preview()
        self._typed_preview_scope = None
        self._typed_preview_status = ""
        self._refresh_filter_summary()

    def _stop_typed_preview(self):
        self._typed_preview_request += 1
        loader = self._typed_preview_loader
        self._typed_preview_loader = None
        if loader is not None:
            loader.requestInterruption()
        if self.typed_preview_button is not None:
            self.typed_preview_button.setText("Preview rows…")

    def _request_typed_preview(self):
        if self._typed_preview_loader is not None:
            self._stop_typed_preview()
            self._typed_preview_status = "Preview canceled."
            self._refresh_filter_summary()
            return
        if not self._typed_mode() or self._values_loading or self._values_error:
            return
        from metroliza.reports.report_typed_filter import prepare_report_typed_filter
        from metroliza.ui.filter_values_loader import ReportTypedFilterLoader

        self._reconcile_date_preset()
        self._typed_preview_scope = None
        try:
            blocker = self.parent().typed_report_filter_blocker()
            if blocker:
                raise ValueError(blocker)
            scope = prepare_report_typed_filter(self.db_file, self._current_filter_state())
        except (KeyError, TypeError, ValueError, OSError) as error:
            self._typed_preview_status = str(error)
        else:
            self._typed_preview_request += 1
            loader = ReportTypedFilterLoader(self._typed_preview_request, scope)
            self._typed_preview_loader = loader
            loader.values_ready.connect(self._typed_preview_received)
            loader.load_failed.connect(self._typed_preview_failed)
            loader.preview_finished.connect(self._typed_preview_finished)
            self.typed_preview_button.setText("Cancel preview")
            self._typed_preview_status = "Counting typed matches…"
            loader.start()
        self._refresh_filter_summary()

    def _typed_preview_received(self, request, preview):
        if request != self._typed_preview_request or self._typed_preview_loader is None:
            return
        scope = self._typed_preview_loader.scope
        self._stop_typed_preview()
        if scope.state != self._current_filter_state() or not self._typed_mode():
            self._typed_preview_status = "The draft changed. Preview it again."
            self._refresh_filter_summary()
            return
        self._typed_preview_scope = scope
        self._typed_preview_status = f"Typed preview · {preview.matching_count:,} matching measurements"
        self._refresh_filter_summary()
        if self.isVisible():
            self._show_typed_preview(preview)

    def _typed_preview_failed(self, request, error):
        if request != self._typed_preview_request or self._typed_preview_loader is None:
            return
        self._stop_typed_preview()
        self._typed_preview_status = str(error) if isinstance(error, ValueError) else (
            "Could not preview this report database. Check its schema or try again."
        )
        self._refresh_filter_summary()

    def _typed_preview_finished(self, request):
        if self._typed_preview_loader is not None and request == self._typed_preview_request:
            self._stop_typed_preview()
            self._typed_preview_status = "Preview canceled."
            self._refresh_filter_summary()

    def _show_typed_preview(self, preview):
        message = QtWidgets.QMessageBox(self)
        message.setWindowTitle("Typed report filter preview")
        message.setTextFormat(Qt.TextFormat.PlainText)
        message.setText(f"{preview.matching_count:,} matching measurements. Preview reads the database with a scan.")
        if preview.rows:
            message.setDetailedText("\n".join(
                ["Measurement ID | Reference | Dimension | Measurement | Date"]
                + [" | ".join("" if value is None else str(value)[:80] for value in row)
                   for row in preview.rows]
            ))
        message.exec()

    def _refresh_typed_filter_summary(self, summary):
        blocker = self.parent().typed_report_filter_blocker()
        scope = self._typed_preview_scope
        ready = not blocker and scope is not None and scope.state == self._current_filter_state()
        self._set_filter_apply_enabled(bool(ready))
        if blocker:
            set_available(self.typed_preview_button, False, blocker)
        valid_status = self._typed_preview_status if scope is None or ready else "The draft changed. Preview it again."
        summary.setTextFormat(Qt.TextFormat.PlainText)
        summary.setText(blocker or valid_status or "Preview the typed draft before applying it.")
        ui_foundation.set_status_variant(summary, "success" if ready else "neutral")

    def _apply_typed_report_filter(self, state):
        scope = self._typed_preview_scope
        if scope is None or scope.state != state:
            self._refresh_filter_summary()
            return False
        parent = self.parent()
        try:
            parent.set_typed_report_filter(scope)
        except (ValueError, OSError) as error:
            self._typed_preview_scope = None
            self._typed_preview_status = str(error)
            self._refresh_filter_summary()
            return False
        _record_filter_submission_options(state.has_nok_only, self.date_range_selector.currentText())
        self._committed_draft_snapshot = self._draft_snapshot()
        self._applied_scope_text = "Typed filter applied"
        self._refresh_draft_presentation()
        self.hide()
        return True

    def _refresh_filter_summary(self):
        self._refresh_draft_presentation()
        summary_label = getattr(self, "filter_summary_label", None)
        if summary_label is None or not hasattr(summary_label, "setText"):
            return
        if self.typed_preview_button is not None:
            set_available(
                self.typed_mode_button, self._typed_mode() or not self.parent().typed_report_filter_blocker(),
                "Clear incompatible export settings before using a typed filter.",
            )
            set_available(
                self.typed_preview_button, self._typed_mode() and not self._values_loading,
                "Choose typed mode and wait for filter values to load.",
            )
        if not self._validate_date_range():
            summary_label.setText("Invalid date range: From must be on or before To.")
            ui_foundation.set_status_variant(summary_label, "danger")
            self._set_filter_apply_enabled(False)
            return
        if getattr(self, "_values_loading", False) or getattr(self, "_values_error", False):
            if self._values_loading:
                message = "Loading filter values…"
            elif self._values_source_changed:
                message = "The saved filter's database changed. Reopen the workspace to retry."
            else:
                message = "Unable to load filter values. Reopen the dialog to retry."
            summary_label.setText(message)
            self._set_filter_apply_enabled(False)
            return
        if self._typed_mode():
            self._sync_measurement_nok_button()
            self._refresh_typed_filter_summary(summary_label)
        else:
            self._refresh_active_filter_summary(summary_label)

    def _refresh_active_filter_summary(self, summary_label):
        only_nok_measurements = self._sync_measurement_nok_button()
        selected_counts = self._selected_filter_counts()
        active_fields = sum(1 for count in selected_counts.values() if count > 0)
        selected_values = sum(selected_counts.values())
        has_nok_only = bool(
            getattr(self.has_nok_button, "isChecked", lambda: False)()
            if hasattr(self, "has_nok_button")
            else False
        )
        active_fields += int(has_nok_only)
        if self._has_custom_date_range():
            active_fields += 1
        expression_text = self._filter_expression_text()
        if expression_text:
            active_fields += 1
        expression_error = self._validate_filter_expression(expression_text)
        if expression_error:
            summary_label.setText(f"Invalid expression: {expression_error}")
            ui_foundation.set_status_variant(summary_label, "danger")
            self._set_filter_apply_enabled(False)
            return
        self._set_filter_apply_enabled(True)
        if active_fields == 0:
            summary_label.setText("No active filters | All dates")
            ui_foundation.set_status_variant(summary_label, "neutral")
            return

        summary_text = f"Active filters: {active_fields} | Selected values: {selected_values}"
        date_summary = self._date_range_summary()
        if date_summary:
            summary_text += f" | {date_summary}"
        if has_nok_only:
            summary_text += f" | {REPORTS_WITH_NOK_LABEL}"
        if only_nok_measurements:
            summary_text += f" | {NOK_MEASUREMENTS_LABEL}"
        if expression_text:
            summary_text += " | Advanced expression"
        unavailable_count = self._unavailable_selection_count()
        if unavailable_count:
            summary_text += f" | Unavailable selections: {unavailable_count} (may return 0 rows)"
        summary_label.setText(summary_text)
        ui_foundation.set_status_variant(summary_label, "warning" if unavailable_count else "success")

    def _unavailable_selection_count(self):
        return sum(item.data(Qt.ItemDataRole.UserRole) == "unavailable"
                   for name in self._FILTER_LIST_ATTRS for item in getattr(self, name).selectedItems())

    def _select_only_nok_measurements(self, checked):
        choices = self.status_code_list
        if checked and not choices.findItems("nok", Qt.MatchFlag.MatchExactly):
            choices.addItem("nok")
        self._set_selected_values(choices, ("nok",) if checked else ())
        self._refresh_filter_summary()

    def _sync_measurement_nok_button(self):
        button = getattr(self, "measurement_nok_button", None)
        if button is None:
            return False
        values = {item.text() for item in self.status_code_list.selectedItems()}
        checked = values == {"nok"}
        previous = button.blockSignals(True)
        button.setChecked(checked)
        button.blockSignals(previous)
        return checked

    def _delete_selected_headers(self):
        selected_headers = {item.text() for item in self.selected_headers_list.selectedItems()}
        if not selected_headers:
            return False

        for row in range(self.header_list.count()):
            header_item = self.header_list.item(row)
            if header_item is not None and header_item.text() in selected_headers:
                header_item.setSelected(False)

        self.update_selected_headers()
        return True

    def keyPressEvent(self, event):
        try:
            pressed_key = event.key() if event is not None and hasattr(event, "key") else None
            if (
                pressed_key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
                and self.selected_headers_list is not None
                and (
                    self.selected_headers_list.hasFocus()
                    or (
                        hasattr(self.selected_headers_list, "viewport")
                        and self.selected_headers_list.viewport() is not None
                        and self.selected_headers_list.viewport().hasFocus()
                    )
                )
            ):
                if not getattr(event, "isAutoRepeat", lambda: False)():
                    self._delete_selected_headers()
                event.accept()
                return
        except Exception as e:
            self.log_and_exit(e)

        super().keyPressEvent(event)

    def populate_list_widgets(self):
        from metroliza.reports.filter_values import FILTER_VALUE_SPECS

        self._start_value_load(FILTER_VALUE_SPECS, self._choice_scope_query)

    def _stop_value_load(self):
        self._dismiss_value_progress()
        self._values_closed = True
        self._value_request += 1
        loader = self._value_loader
        self._value_loader = None
        if loader is not None:
            loader.requestInterruption()
            loader.values_ready.disconnect(self._receive_filter_values)
            loader.load_failed.disconnect(self._filter_values_failed)

    def _start_value_load(self, specs, filter_query):
        action_started_at = monotonic()
        from metroliza.ui.filter_values_loader import FilterValuesLoader

        self._stop_value_load()
        self._values_closed = False
        self._values_loading = True
        self._values_error = False
        self._values_source_changed = False
        set_available(self.filter_tabs, False, "Wait for filter values to load.")
        set_available(self.reset_button, False, "Wait for filter values to load.")
        self._refresh_filter_summary()
        active_source = getattr(self.parent(), "_active_workspace_filter_source", None)
        loader = FilterValuesLoader(
            self._value_request, self.db_file, filter_query, specs,
            source=active_source() if active_source is not None else None,
        )
        self._value_loader = loader
        loader.values_ready.connect(self._receive_filter_values)
        loader.load_failed.connect(self._filter_values_failed)
        loader.finished.connect(self._value_load_finished)
        dialog, _label, bar, _movie = create_delayed_worker_progress_dialog(
            self, window_title="Loading filter values...",
            initial_status_text="Loading filter values...\nReading available choices\nETA --",
            on_cancel=lambda: None, cancellable=False, action_started_at=action_started_at,
        )
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        bar.setRange(0, 0)
        self._value_progress_dialog = dialog
        loader.start()
        dialog.show()

    def _dismiss_value_progress(self):
        dismiss_worker_progress_dialog(getattr(self, "_value_progress_dialog", None))
        self._value_progress_dialog = None

    def _value_load_finished(self):
        # Interrupted requests emit no result. Drop their wrapper before the
        # registry deletes it, including during application shutdown.
        if self.sender() is self._value_loader:
            self._values_error = True
            self._finish_value_load()

    def _finish_value_load(self):
        self._value_loader = None
        self._values_loading = False
        set_available(self.filter_tabs, True)
        set_available(self.reset_button, True)
        self._refresh_filter_summary()
        self._dismiss_value_progress()

    def _receive_filter_values(self, request_id, values):
        if request_id != self._value_request or self._values_closed:
            return
        for attribute, items in values.items():
            widget = getattr(self, attribute)
            selected = tuple(item.text() for item in widget.selectedItems())
            blocked = widget.blockSignals(True)
            widget.clear()
            widget.addItem("SELECT ALL")
            # A database refresh changes available choices, not the user's
            # conditions. Keep missing selections as ordinary selectable items
            # until the user explicitly clears them.
            choices = tuple(items)
            available = set(choices) | {"SELECT ALL"}
            choices += tuple(value for value in selected if value not in available)
            for value in choices:
                item = QListWidgetItem(value)
                if value not in available:
                    item.setData(Qt.ItemDataRole.UserRole, "unavailable")
                    item.setToolTip("Unavailable in the loaded choices; retained in the filter")
                widget.addItem(item)
            self._set_selected_values(widget, selected)
            widget.blockSignals(blocked)
            self._refresh_choice_presentation(widget)
        self.update_selected_headers()
        self._finish_value_load()
        # Full loads restore references with signals blocked. Reapply their
        # header scope only once; header-only results must not start a loop.
        if "reference_list" in values and self._selected_value_count(self.reference_list):
            self.on_reference_selection_changed()

    def _filter_values_failed(self, request_id, exception):
        if request_id != self._value_request or self._values_closed:
            return
        self._values_error = True
        if getattr(self._value_loader, "source", None) is not None:
            from metroliza.reports.db import DatabaseSourceChanged

            self._values_source_changed = isinstance(exception, DatabaseSourceChanged)
        self._finish_value_load()
        self.log_and_exit(exception)

    def _populate_distinct_values(self, list_widget, column_name, *, source_view="vw_measurement_export", filter_query=None):
        attribute = next(name for name in self._FILTER_LIST_ATTRS if getattr(self, name) is list_widget)
        self._start_value_load(((attribute, column_name, source_view),), filter_query)

    def search_list_widgets(self, list_widget, search_text):
        try:
            self._list_selection_utils.preserve_selection_during_filter(
                list_widget, search_text, visibility_only=True,
            )
            self._refresh_choice_presentation(list_widget)
        except Exception as e:
            self.log_and_exit(e)

    def on_reference_selection_changed(self):
        try:
            selected_references = [item.text() for item in self.reference_list.selectedItems()]
            if selected_references and "SELECT ALL" not in selected_references:
                filter_query = build_measurement_filter_query(reference_values=selected_references)
                self._populate_distinct_values(self.header_list, "HEADER", filter_query=filter_query)
            else:
                if getattr(self, "_value_loader", None) is not None:
                    self._stop_value_load()
                    self._finish_value_load()
                self._values_closed = False
                self._receive_filter_values(self._value_request, {
                    "header_list": tuple(
                        self.all_headers_list.item(row).text()
                        for row in range(self.all_headers_list.count())
                        if self.all_headers_list.item(row).text() != "SELECT ALL"
                    ),
                })
            self._refresh_filter_summary()
        except Exception as e:
            self.log_and_exit(e)

    def update_selected_headers(self):
        try:
            # Clear the current items in the "SELECTED HEADERS" list
            self.selected_headers_list.clear()

            # Get selected items from the "HEADER" list
            selected_header_items = [
                self.header_list.item(row)
                for row in range(self.header_list.count())
                if self.header_list.item(row) is not None and self.header_list.item(row).isSelected()
            ]

            # Add the selected headers to the "SELECTED HEADERS" list
            for item in selected_header_items:
                selected_header_item = QListWidgetItem(item.text())
                self.selected_headers_list.addItem(selected_header_item)
            unavailable = [item.text() for item in selected_header_items
                           if hasattr(item, "data") and item.data(Qt.ItemDataRole.UserRole) == "unavailable"]
            notice = getattr(self, "header_availability_label", None)
            if notice is not None:
                notice.setText(
                    "Unavailable headers retained in filter: " + ", ".join(unavailable)
                    if unavailable else ""
                )
            self._refresh_filter_summary()
        except Exception as e:
            self.log_and_exit(e)

    def select_beginning_of_time(self):
        try:
            beginning_of_time = QDate(1970, 1, 1)
            self.date_from_calendar.setDate(beginning_of_time)
        except Exception as e:
            self.log_and_exit(e)

    def select_today_as_date_to(self):
        try:
            today = QDate.currentDate()
            self.date_to_calendar.setDate(today)
        except Exception as e:
            self.log_and_exit(e)

    def _current_filter_state(self):
        values = {}
        for name in self._FILTER_LIST_ATTRS:
            selection = tuple(item.text() for item in getattr(self, name).selectedItems())
            values[name.removesuffix("_list") + "_values"] = () if "SELECT ALL" in selection else selection
        date_from = date_to = None
        if self._has_custom_date_range():
            date_from = self.date_from_calendar.date().toString("yyyy-MM-dd")
            date_to = self.date_to_calendar.date().toString("yyyy-MM-dd")
        return FilterState(
            **values,
            has_nok_only=bool(getattr(self.has_nok_button, "isChecked", lambda: False)()),
            date_from=date_from,
            date_to=date_to,
            expression_text=self._filter_expression_text(),
        )

    def apply_filters(self):
        self._reconcile_date_preset()
        if not self._validate_date_range():
            self._set_filter_apply_enabled(False)
            return
        if getattr(self, "_values_loading", False) or getattr(self, "_values_error", False):
            return
        try:
            filter_state = self._current_filter_state()
            if self._typed_mode():
                return self._apply_typed_report_filter(filter_state)
            expression_error = self._validate_filter_expression(filter_state.expression_text)
            if expression_error:
                if self.filter_summary_label is not None and hasattr(self.filter_summary_label, "setText"):
                    self.filter_summary_label.setText(f"Invalid expression: {expression_error}")
                    ui_foundation.set_status_variant(self.filter_summary_label, "danger")
                self._set_filter_apply_enabled(False)
                return

            self.filter_query = build_measurement_filter_query(**asdict(filter_state))

            parent = self.parent()
            if parent is not None and hasattr(parent, "set_filter_query"):
                parent.set_filter_query(self.filter_query)
            if parent is not None and hasattr(parent, "set_filter_state"):
                parent.set_filter_state(filter_state)
            if parent is not None and hasattr(parent, "set_filter_applied"):
                self._call_parent_filter_applied(parent, filter_state)

            selected_date_preset = (
                self.date_range_selector.currentText()
                if hasattr(self, "date_range_selector")
                else "All dates"
            )
            _record_filter_submission_options(filter_state.has_nok_only, selected_date_preset)

            self._committed_draft_snapshot = self._draft_snapshot()
            self._applied_scope_text = summarize_filter_state(filter_state)[0]
            self._refresh_draft_presentation()

            # Hide the filter window
            self.hide()
            return True
        except Exception as e:
            self.log_and_exit(e)

    def _validate_date_range(self):
        if not hasattr(self, "date_from_calendar") or not hasattr(self, "date_to_calendar"):
            return True
        date_from = self.date_from_calendar.date().toString("yyyy-MM-dd")
        date_to = self.date_to_calendar.date().toString("yyyy-MM-dd")
        valid = date_from <= date_to
        label = getattr(self, "date_error_label", None)
        if label is not None:
            label.setText("From must be on or before To." if not valid else "")
        return valid

    def accept(self):
        """Apply the same scope validation for native and programmatic acceptance."""
        if self.apply_filters():
            super().accept()

    @staticmethod
    def _call_parent_filter_applied(parent, filter_state):
        method = getattr(parent, "set_filter_applied", None)
        if method is None:
            return
        try:
            parameter_count = len(inspect.signature(method).parameters)
        except (TypeError, ValueError):
            parameter_count = 0
        if parameter_count >= 1:
            method(filter_state)
        else:
            method()

    def log_and_exit(self, exception):
        CustomLogger(exception, reraise=False, logger_name=__name__)
