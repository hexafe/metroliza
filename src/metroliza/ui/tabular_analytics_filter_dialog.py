"""Visual row filter dialog for CSV/Excel analytics inputs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from metroliza.ui.control_state import set_available
from metroliza.ui.worker_progress_dialog import dismiss_worker_progress_dialog

from PyQt6.QtCore import QDate, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QLayout,
    QScrollArea,
    QWidget,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from metroliza.analytics.row_table import RowTable
from metroliza.ui.help_menu import attach_help_menu_to_layout
from metroliza.ui.shortcuts import apply_dialog_mnemonics, bind_search_shortcut
from metroliza.shared.list_selection_utils import ListSelectionUtils
from metroliza.tabular.tabular_column_selection import (
    column_sequence_text,
    current_column_from_list,
    populate_column_list,
    set_current_column,
)
from metroliza.tabular.tabular_analytics_service import (
    TabularColumnFilter,
    apply_tabular_row_filter,
    selectable_tabular_source_columns,
)
from metroliza.tabular.tabular_typed_filter import prepare_tabular_typed_filter, tabular_typed_filter_fields
from metroliza.ui.ui_foundation import (
    add_workflow_footer,
    apply_list_selection_style,
    apply_metroliza_theme,
    configure_accessibility,
    configure_dialog_button_roles,
    configure_window_size,
    section_label,
    set_status_variant,
    status_chip,
)
from metroliza.shared.lazy_modules import LazyPandas as _LazyPandas

try:
    from metroliza.ui.worker_progress_dialog import create_delayed_worker_progress_dialog
except ImportError:  # pragma: no cover - compatibility with lightweight test stubs.
    from metroliza.ui.worker_progress_dialog import (
        create_worker_progress_dialog as create_delayed_worker_progress_dialog,
    )

if TYPE_CHECKING:
    from metroliza.tabular.csv_summary_utils import CsvGroupingIndex


_MAX_VISIBLE_MATCHES = 1000
OPEN_TYPED_FILTER = 2
_DETACHED_PREVIEW_THREADS: list[QThread] = []
_SQLITE_SOURCE_EXCLUDED_COLUMNS = {
    "source_row_number",
    "source_file",
    "source_sheet",
    "process_datetime",
    "reference",
    "GROUP",
    "GROUP_KEY",
    "GROUP_COLOR",
}


pd = _LazyPandas()


def _legacy_grouping_index(dataframe, columns):
    from metroliza.tabular.csv_summary_utils import CsvGroupingIndex

    return CsvGroupingIndex(dataframe, columns)


def _release_detached_preview_thread(thread: QThread) -> None:
    if thread in _DETACHED_PREVIEW_THREADS:
        _DETACHED_PREVIEW_THREADS.remove(thread)
    thread.deleteLater()


class _SqliteValuePreviewThread(QThread):
    result_ready = pyqtSignal(int, str, list, int)
    error_occurred = pyqtSignal(int, str, str)

    def __init__(self, *, request_id: int, sqlite_store, column: str, search_text: str, limit: int):
        super().__init__()
        self.request_id = request_id
        self.sqlite_store = sqlite_store
        self.column = column
        self.search_text = search_text
        self.limit = limit

    def run(self) -> None:
        try:
            preview_rows, total_rows = self.sqlite_store.preview_value_rows(
                self.column,
                search_text=self.search_text,
                limit=self.limit,
            )
            self.result_ready.emit(self.request_id, self.column, list(preview_rows), int(total_rows))
        except Exception as exc:
            self.error_occurred.emit(self.request_id, self.column, str(exc))


class _FilterBody(QWidget):
    """Lay out the current scroll body rectangle before queued layout requests."""

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        layout = self.layout()
        if layout is not None:
            layout.setGeometry(self.rect())


class _LocalReturnLineEdit(QLineEdit):
    """Submit a field without also invoking the dialog's default Apply."""

    def keyPressEvent(self, event) -> None:
        is_return = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        super().keyPressEvent(event)
        if is_return:
            event.accept()


class TabularAnalyticsFilterDialog(QDialog):
    """Select CSV/Excel rows through user-selected source-column combinations."""

    def __init__(
        self,
        parent=None,
        *,
        dataframe: pd.DataFrame | None = None,
        column_mapping: dict[str, str] | None = None,
        filter_columns: tuple[str, ...] | list[str] | None = None,
        selected_filter_keys: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] | None = None,
        column_filters: tuple[TabularColumnFilter, ...] | list[TabularColumnFilter] | None = None,
        filter_expression: str | None = None,
        sqlite_store=None,
        typed_filter_blocker: str | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("CSV / Excel row filter")
        configure_window_size(self, minimum=(620, 420), initial=(960, 720))

        self.sqlite_store = sqlite_store
        if sqlite_store is not None:
            self.source_dataframe = (
                dataframe.copy()
                if isinstance(dataframe, RowTable)
                else RowTable(rows=(), columns=tuple(sqlite_store.columns))
            )
        else:
            self.source_dataframe = (
                dataframe.copy() if isinstance(dataframe, pd.DataFrame) else pd.DataFrame()
            )
        self.column_labels = {
            normalized: original
            for original, normalized in (column_mapping or {}).items()
            if isinstance(normalized, str) and isinstance(original, str)
        }
        initial_filters = tuple(column_filters or ())
        self.filter_columns: list[str] = []
        self.value_filters: dict[str, set[str]] = {}
        self.date_filters: dict[str, dict[str, str | None]] = {}
        self._date_filterable_cache: dict[str, bool] = {}
        self._value_index_by_column: dict[str, CsvGroupingIndex] = {}
        self._filter_value_series_by_column: dict[str, pd.Series] = {}
        self._filter_date_series_by_column: dict[str, pd.Series] = {}
        self._list_selection_utils = ListSelectionUtils()
        self._syncing_current_filter = False
        self._applied_matching_search_text = ""
        self._preview_request_id = 0
        self._preview_threads: list[_SqliteValuePreviewThread] = []
        self._preview_loading_dialog = None
        self._preview_loading_label = None
        self._preview_loading_bar = None
        self._preview_loading_gif = None
        self._discard_gate_active = False
        self._preview_cleanup_done = False
        self._initial_filter_expression = str(filter_expression or "").strip()
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(80)
        self._status_timer.timeout.connect(self._sync_status_now)
        if initial_filters:
            self._load_column_filters(initial_filters)
        else:
            self._load_legacy_filter(filter_columns, selected_filter_keys)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(10, 10, 10, 10)
        attach_help_menu_to_layout(outer_layout, self, [("CSV Summary manual", "csv_filter")])
        self.filter_body_scroll = QScrollArea()
        self.filter_body_scroll.setWidgetResizable(True)
        self.filter_body_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = _FilterBody()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(8)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.filter_body_scroll.setWidget(body)
        outer_layout.addWidget(self.filter_body_scroll, 1)

        self.status_label = status_chip("No row filter selected", "neutral")
        layout.addWidget(section_label("Column filters"))
        layout.addWidget(self.status_label)
        self.draft_status_label = status_chip("Draft unchanged since opening", "neutral")
        layout.addWidget(self.draft_status_label)
        search_help = QLabel("Search hides choices only; hidden selections still filter data. [Ctrl+F]")
        search_help.setWordWrap(True)
        layout.addWidget(search_help)

        expression_title = QHBoxLayout()
        expression_title.addWidget(QLabel("Advanced expression (optional)"))
        if typed_filter_blocker is not None:
            self.typed_filter_button = QPushButton("Typed expression…")
            set_available(
                self.typed_filter_button, not typed_filter_blocker,
                typed_filter_blocker or "Clear incompatible filters first.",
            )
            self.typed_filter_button.setToolTip(typed_filter_blocker or "Preview a typed rule before applying it.")
            self.typed_filter_button.clicked.connect(self._open_typed_filter)
            expression_title.addWidget(self.typed_filter_button)
        layout.addLayout(expression_title)
        self.expression_input = QLineEdit()
        self.expression_input.setPlaceholderText("Param1 > 4000 and < 5000")
        self.expression_input.setText(self._initial_filter_expression)
        configure_accessibility(
            self.expression_input,
            name="Advanced CSV row-filter expression",
            description=(
                "Optional expression for conditions that cannot be represented by the column controls."
            ),
        )
        layout.addWidget(self.expression_input)
        self.expression_error_label = status_chip("", "danger")
        self.expression_error_label.setVisible(False)
        configure_accessibility(
            self.expression_error_label,
            name="Advanced filter expression validation",
        )
        layout.addWidget(self.expression_error_label)

        columns_grid = QGridLayout()
        columns_grid.setContentsMargins(0, 0, 0, 0)
        columns_grid.setHorizontalSpacing(10)
        columns_grid.setVerticalSpacing(6)
        columns_grid.addWidget(QLabel("Available columns — E adds the current column"), 0, 0)
        columns_grid.addWidget(QLabel("Selected columns — R removes the current column"), 0, 1)

        self.column_search = QLineEdit()
        self.column_search.setPlaceholderText("Search columns")
        self.selected_column_search = QLineEdit()
        self.selected_column_search.setPlaceholderText("Search selected columns")
        columns_grid.addWidget(self.column_search, 1, 0)
        columns_grid.addWidget(self.selected_column_search, 1, 1)

        self.column_list = QListWidget()
        self.selected_columns_list = QListWidget()
        for list_widget in (self.column_list, self.selected_columns_list):
            apply_list_selection_style(list_widget)
            list_widget.setMinimumHeight(160)
            list_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        configure_accessibility(self.column_search, name="Search CSV filter columns")
        configure_accessibility(self.selected_column_search, name="Search selected CSV filter columns")
        configure_accessibility(self.column_list, name="Available CSV filter columns")
        configure_accessibility(self.selected_columns_list, name="Selected CSV filter columns")
        columns_grid.addWidget(self.column_list, 2, 0)
        columns_grid.addWidget(self.selected_columns_list, 2, 1)
        columns_grid.setColumnStretch(0, 1)
        columns_grid.setColumnStretch(1, 1)
        layout.addLayout(columns_grid, 1)

        column_actions = QHBoxLayout()
        column_actions.setSpacing(8)
        self.add_column_button = QPushButton("Add column")
        self.remove_column_button = QPushButton("Remove column")
        self.clear_columns_button = QPushButton("Clear columns")
        configure_accessibility(self.add_column_button, name="Add CSV filter column")
        configure_accessibility(self.remove_column_button, name="Remove selected CSV filter column")
        configure_accessibility(self.clear_columns_button, name="Clear CSV filter columns")
        column_actions.addWidget(self.add_column_button)
        column_actions.addWidget(self.remove_column_button)
        column_actions.addWidget(self.clear_columns_button)
        column_actions.addStretch(1)
        layout.addLayout(column_actions)

        layout.addWidget(QLabel("Values for selected column"))
        self.matching_search = _LocalReturnLineEdit()
        self.matching_search.setPlaceholderText("Search values in selected column")
        configure_accessibility(self.matching_search, name="Search CSV row-filter values")
        layout.addWidget(self.matching_search)
        self.matching_status_label = status_chip("", "neutral")
        layout.addWidget(self.matching_status_label)
        self.value_scope_label = status_chip("Values: All", "neutral")
        layout.addWidget(self.value_scope_label)
        self.matching_list = QListWidget()
        self.matching_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        apply_list_selection_style(self.matching_list)
        self.matching_list.setMinimumHeight(190)
        self.matching_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        configure_accessibility(self.matching_list, name="CSV row-filter values")
        layout.addWidget(self.matching_list, 2)

        date_row = QHBoxLayout()
        date_row.setSpacing(8)
        self.date_mode_combo = QComboBox()
        self.date_mode_combo.addItem("Any date", "any")
        self.date_mode_combo.addItem("On or after", "from")
        self.date_mode_combo.addItem("On or before", "to")
        self.date_mode_combo.addItem("Between", "between")
        self.date_from_calendar = QDateEdit(calendarPopup=True)
        self.date_from_calendar.setCalendarPopup(True)
        self.date_from_calendar.setDisplayFormat("yyyy-MM-dd")
        self.date_to_calendar = QDateEdit(calendarPopup=True)
        self.date_to_calendar.setCalendarPopup(True)
        self.date_to_calendar.setDisplayFormat("yyyy-MM-dd")
        configure_accessibility(self.date_mode_combo, name="CSV date filter mode")
        configure_accessibility(self.date_from_calendar, name="CSV date filter from")
        configure_accessibility(self.date_to_calendar, name="CSV date filter to")
        self.date_filter_label = QLabel("Date")
        date_row.addWidget(self.date_filter_label)
        date_row.addWidget(self.date_mode_combo)
        date_row.addWidget(self.date_from_calendar)
        date_row.addWidget(self.date_to_calendar)
        date_row.addStretch(1)
        self.date_filter_widgets = (
            self.date_filter_label,
            self.date_mode_combo,
            self.date_from_calendar,
            self.date_to_calendar,
        )
        layout.addLayout(date_row)
        self.date_error_label = status_chip("", "danger")
        self.date_error_label.hide()
        layout.addWidget(self.date_error_label)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.clear_selection_button = QPushButton("Clear condition (values + dates)")
        self.clear_values_only_button = QPushButton("Clear selection (All values)")
        self.clear_search_button = QPushButton("Clear searches")
        self.clear_expression_button = QPushButton("Clear expression")
        self.clear_filter_button = QPushButton("Reset draft")
        self.cancel_button = QPushButton("Cancel")
        self.apply_button = QPushButton("Apply filter")
        self.apply_button.setDefault(True)
        configure_accessibility(self.clear_selection_button, name="Clear current CSV column condition")
        configure_accessibility(self.clear_filter_button, name="Reset CSV row filter")
        configure_accessibility(self.cancel_button, name="Cancel CSV row filter")
        configure_accessibility(self.apply_button, name="Apply CSV row filter")
        utility = QGridLayout()
        for index, button in enumerate((self.clear_search_button, self.clear_values_only_button,
                                        self.clear_selection_button, self.clear_expression_button)):
            utility.addWidget(button, index // 2, index % 2)
        layout.addLayout(utility)
        footer.addWidget(self.clear_filter_button)
        footer.addStretch(1)
        add_workflow_footer(footer, cancel=self.cancel_button, apply=self.apply_button)
        outer_layout.addLayout(footer)

        self.column_search.textChanged.connect(self._refresh_available_columns)
        self.selected_column_search.textChanged.connect(self._search_selected_columns)
        self.column_list.itemDoubleClicked.connect(lambda _item: self.add_filter_column())
        self.selected_columns_list.itemSelectionChanged.connect(self._handle_selected_column_changed)
        self.selected_columns_list.itemDoubleClicked.connect(lambda _item: self.remove_selected_filter_column())
        self.add_column_button.clicked.connect(self.add_filter_column)
        self.remove_column_button.clicked.connect(self.remove_selected_filter_column)
        self.clear_columns_button.clicked.connect(self.clear_filter_columns)
        self.clear_selection_button.clicked.connect(self.clear_selection)
        self.clear_values_only_button.clicked.connect(self._clear_value_selection)
        self.clear_search_button.clicked.connect(self._clear_searches)
        self.clear_expression_button.clicked.connect(self.expression_input.clear)
        self.clear_filter_button.clicked.connect(self._request_reset_filter)
        self.cancel_button.clicked.connect(self._request_cancel)
        self.apply_button.clicked.connect(self._accept_filter)
        self.expression_input.textChanged.connect(lambda _text: self._schedule_status_sync())
        self.matching_search.textChanged.connect(self._handle_matching_search_text_changed)
        self.matching_search.returnPressed.connect(self._apply_matching_search)
        self.matching_list.itemSelectionChanged.connect(self._store_current_selection)
        self.date_mode_combo.currentIndexChanged.connect(self._store_current_date_filter)
        self.date_from_calendar.dateChanged.connect(self._store_current_date_filter)
        self.date_to_calendar.dateChanged.connect(self._store_current_date_filter)

        configure_dialog_button_roles(
            primary=self.apply_button,
            secondary=(self.cancel_button,),
            quiet=(
                self.clear_filter_button,
                self.clear_selection_button,
                self.add_column_button,
                self.remove_column_button,
                self.clear_columns_button,
            ),
        )
        apply_metroliza_theme(self)
        self._list_selection_utils.connect_shift_range_behavior(self.matching_list)
        self._refresh_all()
        self._capture_committed_filter_state()
        apply_dialog_mnemonics(self, "csv_filter")
        bind_search_shortcut(self, (
            (self.column_search, self.column_list),
            (self.selected_column_search, self.selected_columns_list),
            (self.matching_search, self.matching_list),
        ))
        self._setup_filter_commands()
        self._sync_draft_presentation()

    def _setup_filter_commands(self):
        from metroliza.ui.filter_presentation import FilterCommandBindings

        self.filter_commands = FilterCommandBindings(self, (
            ("Ctrl+E", self.add_column_button), ("Ctrl+Shift+E", self.remove_column_button),
            ("Ctrl+S", self.apply_button), ("Ctrl+Shift+R", self.clear_filter_button), ("Ctrl+W", self.cancel_button),
        ), local=(
            ((self.column_list, Qt.Key.Key_E), self.add_column_button),
            ((self.selected_columns_list, Qt.Key.Key_R), self.remove_column_button),
        ))
        ordered = (self.expression_input, self.column_search, self.column_list, self.add_column_button,
                   self.selected_column_search, self.selected_columns_list, self.remove_column_button,
                   self.matching_search, self.matching_list, self.date_mode_combo, self.date_from_calendar,
                   self.date_to_calendar, self.clear_filter_button, self.cancel_button, self.apply_button)
        for first, second in zip(ordered, ordered[1:]):
            self.setTabOrder(first, second)

    def _source_columns(self) -> list[str]:
        if self.sqlite_store is not None:
            excluded = {column.casefold() for column in _SQLITE_SOURCE_EXCLUDED_COLUMNS}
            return [
                str(column)
                for column in self.sqlite_store.source_columns
                if str(column).casefold() not in excluded and not str(column).startswith("__")
            ]
        return selectable_tabular_source_columns(
            self.source_dataframe,
            normalized_source_columns=set(self.column_labels),
        )

    def _available_columns(self) -> list[str]:
        return [column for column in self._source_columns() if column not in self.filter_columns]

    def _column_label(self, column: str) -> str:
        label = str(self.column_labels.get(column, column)).strip()
        return label if label else column

    def _filter_columns_text(self) -> str:
        return column_sequence_text(self.filter_columns, label_for=self._column_label)

    def _load_column_filters(self, column_filters: tuple[TabularColumnFilter, ...]) -> None:
        valid_columns = set(self._source_columns())
        for item in column_filters:
            if not isinstance(item, TabularColumnFilter) or item.column not in valid_columns:
                continue
            column = str(item.column)
            if column not in self.filter_columns:
                self.filter_columns.append(column)
            self.value_filters[column] = set(item.selected_values)
            self.date_filters[column] = {
                "mode": item.date_mode if item.date_mode in {"from", "to", "between"} else "any",
                "from": item.date_from,
                "to": item.date_to,
            }

    def _load_legacy_filter(self, filter_columns, selected_filter_keys) -> None:
        valid_columns = set(self._source_columns())
        columns = [column for column in (filter_columns or ()) if column in valid_columns]
        self.filter_columns = list(columns)
        for index, column in enumerate(columns):
            values = {
                str(key[index])
                for key in (selected_filter_keys or ())
                if isinstance(key, (list, tuple)) and len(key) == len(columns)
            }
            self.value_filters[column] = values
            self.date_filters[column] = {"mode": "any", "from": None, "to": None}

    def _current_filter_column(self) -> str | None:
        return current_column_from_list(self.selected_columns_list)

    def _filter_for_column(self, column: str) -> TabularColumnFilter:
        date_filter = self.date_filters.get(column, {})
        return TabularColumnFilter(
            column=column,
            selected_values=tuple(sorted(self.value_filters.get(column, set()))),
            date_mode=str(date_filter.get("mode") or "any"),
            date_from=date_filter.get("from"),
            date_to=date_filter.get("to"),
        )

    def _active_column_filters(self) -> tuple[TabularColumnFilter, ...]:
        return tuple(
            item for item in (self._filter_for_column(column) for column in self.filter_columns)
            if item.is_active
        )

    def _refresh_available_columns(self) -> None:
        populate_column_list(
            self.column_list,
            self._available_columns(),
            label_for=self._column_label,
            search_text=self.column_search.text(),
            fallback="first",
        )
        set_available(
            self.add_column_button, self.column_list.count() > 0,
            "Choose an available column or clear the search.",
        )

    def _refresh_selected_columns(self, *, select_fallback=True) -> None:
        current_column = self._current_filter_column()
        populate_column_list(
            self.selected_columns_list,
            self.filter_columns,
            label_for=self._selected_column_label,
            search_text=self.selected_column_search.text(),
            current_column=current_column,
            fallback="first",
            block_signals=True,
        )
        if not select_fallback and self._current_filter_column() != current_column:
            # Searching reveals choices; it does not activate another condition or scan its source.
            blocked = self.selected_columns_list.blockSignals(True)
            self.selected_columns_list.setCurrentRow(-1)
            self.selected_columns_list.clearSelection()
            self.selected_columns_list.blockSignals(blocked)

    def _search_selected_columns(self):
        previous = self._current_filter_column()
        self._refresh_selected_columns(select_fallback=False)
        current = self._current_filter_column()
        if current != previous:
            self._refresh_values()
            self._sync_date_controls()
        set_available(self.remove_column_button, bool(current), "Select a filter column first.")
        set_available(
            self.clear_selection_button, bool(current and self._filter_for_column(current).is_active),
            "Select a column with an active filter.",
        )
        set_available(
            self.clear_values_only_button, bool(current and self.value_filters.get(current)),
            "Select a column with chosen values.",
        )

    def _selected_column_label(self, column: str) -> str:
        column_filter = self._filter_for_column(column)
        details: list[str] = []
        if column_filter.selected_values:
            details.append(f"{len(column_filter.selected_values)} value(s)")
        if column_filter.has_date_filter:
            if column_filter.date_mode == "from":
                details.append(f">= {column_filter.date_from}")
            elif column_filter.date_mode == "to":
                details.append(f"<= {column_filter.date_to}")
            elif column_filter.date_mode == "between":
                details.append(f"{column_filter.date_from} to {column_filter.date_to}")
        suffix = f": {', '.join(details)}" if details else ": all values"
        return f"{self._column_label(column)}{suffix}"

    def add_filter_column(self) -> None:
        item = self.column_list.currentItem()
        if item is None:
            return
        column = item.data(Qt.ItemDataRole.UserRole)
        if not column or column in self.filter_columns:
            return
        column = str(column)
        self.filter_columns.append(column)
        self.value_filters.setdefault(column, set())
        self.date_filters.setdefault(column, {"mode": "any", "from": None, "to": None})
        self._refresh_all()
        self._set_current_selected_column(column)

    def remove_selected_filter_column(self) -> None:
        column = self._current_filter_column()
        if column is None or column not in self.filter_columns:
            return
        self.filter_columns.remove(column)
        self.value_filters.pop(column, None)
        self.date_filters.pop(column, None)
        self._value_index_by_column.pop(column, None)
        self._refresh_all()

    def clear_filter_columns(self) -> None:
        self.filter_columns = []
        self.value_filters = {}
        self.date_filters = {}
        self._value_index_by_column = {}
        self._filter_value_series_by_column = {}
        self._filter_date_series_by_column = {}
        self._refresh_all()

    def clear_selection(self) -> None:
        column = self._current_filter_column()
        if column is not None:
            self.value_filters[column] = set()
        self.matching_list.clearSelection()
        self._store_current_date_filter(force_clear=True)
        self._refresh_all()

    def clear_filter(self) -> None:
        self.filter_columns = []
        self.value_filters = {}
        self.date_filters = {}
        self._value_index_by_column = {}
        self._filter_value_series_by_column = {}
        self._filter_date_series_by_column = {}
        self.expression_input.clear()
        self._refresh_all()

    def _draft_signature(self) -> tuple[object, ...]:
        """Return a stable value-only snapshot of the editable filter draft."""

        return (
            tuple(self.filter_columns),
            tuple(
                (
                    column,
                    tuple(sorted(self.value_filters.get(column, set()))),
                    str(self.date_filters.get(column, {}).get("mode") or "any"),
                    self.date_filters.get(column, {}).get("from"),
                    self.date_filters.get(column, {}).get("to"),
                )
                for column in self.filter_columns
            ),
            self._filter_expression_text(),
        )

    def _capture_committed_filter_state(self) -> None:
        self._committed_filter_state = self._draft_signature()
        self._committed_filter_signature = self._committed_filter_state
        self._applied_scope_text = self._scope_description()
        self._sync_draft_presentation()

    def _restore_committed_filter_state(self) -> None:
        snapshot = getattr(self, "_committed_filter_state", self._draft_signature())
        columns, filters, expression = snapshot
        self.filter_columns = list(columns)
        self.value_filters = {
            str(column): set(selected_values)
            for column, selected_values, _mode, _date_from, _date_to in filters
        }
        self.date_filters = {
            str(column): {
                "mode": str(mode),
                "from": date_from,
                "to": date_to,
            }
            for column, _selected_values, mode, date_from, date_to in filters
        }
        self._value_index_by_column = {}
        self._filter_value_series_by_column = {}
        self._filter_date_series_by_column = {}
        self.expression_input.setText(str(expression))
        self._refresh_all()

    def _is_dirty(self) -> bool:
        committed = getattr(self, "_committed_filter_signature", self._draft_signature())
        return self._draft_signature() != committed

    def _has_draft_content(self) -> bool:
        return bool(
            self.filter_columns
            or self._active_column_filters()
            or self._filter_expression_text()
        )

    def _confirm_discard(self, *, title: str, message: str) -> bool:
        answer = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _request_reset_filter(self) -> None:
        if self._has_draft_content() and not self._confirm_discard(
            title="Reset filter draft?",
            message=(
                "Reset all column conditions and the advanced expression? "
                "The applied filter will not change until you choose Apply filter."
            ),
        ):
            return
        self.clear_filter()

    def _request_cancel(self) -> None:
        self.reject()

    def _discard_draft_if_allowed(self) -> bool:
        """Guard all reject paths and restore state before a retained dialog can close."""

        if self._discard_gate_active:
            return False
        if not self._is_dirty():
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
        self._restore_committed_filter_state()
        return True

    def _store_current_selection(self) -> None:
        if self._syncing_current_filter:
            return
        column = self._current_filter_column()
        if column is None:
            return
        visible_values = {
            str(self.matching_list.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.matching_list.count())
        }
        selected_visible_values = {
            str(item.data(Qt.ItemDataRole.UserRole))
            for item in self.matching_list.selectedItems()
        }
        existing = set(self.value_filters.get(column, set()))
        self.value_filters[column] = (existing - visible_values) | selected_visible_values
        self._refresh_selected_columns()
        self._sync_value_presentation()
        self._schedule_status_sync()

    def _handle_selected_column_changed(self) -> None:
        self._refresh_values()
        self._sync_date_controls()
        self._schedule_status_sync()

    def _matching_search_text(self) -> str:
        if self.sqlite_store is not None:
            return str(self._applied_matching_search_text or "")
        return str(self.matching_search.text() or "")

    def _filter_expression_text(self) -> str:
        return str(self.expression_input.text() or "").strip()

    def _filter_expression_aliases(self) -> dict[str, str]:
        aliases: dict[str, str] = {}
        source_columns = set(self._source_columns())
        for normalized, original in self.column_labels.items():
            if normalized not in source_columns:
                continue
            aliases[str(original)] = str(normalized)
            aliases[str(normalized)] = str(normalized)
        for column in source_columns:
            aliases.setdefault(str(column), str(column))
            aliases.setdefault(str(column).replace("_", " "), str(column))
        return aliases

    def _handle_matching_search_text_changed(self) -> None:
        if self.sqlite_store is not None:
            if str(self.matching_search.text() or "") != str(self._applied_matching_search_text or ""):
                self.matching_status_label.setText("Press Enter to search values.")
                set_status_variant(self.matching_status_label, "neutral")
            return
        self._refresh_values()

    def _apply_matching_search(self) -> None:
        self._applied_matching_search_text = str(self.matching_search.text() or "").strip()
        self._refresh_values()

    def _set_current_selected_column(self, column: str) -> None:
        set_current_column(self.selected_columns_list, column)

    def _value_index(self, column: str) -> CsvGroupingIndex:
        index = self._value_index_by_column.get(column)
        if index is None:
            index = _legacy_grouping_index(self.source_dataframe, (column,))
            self._value_index_by_column[column] = index
        return index

    def _normalized_filter_series(self, column: str) -> pd.Series:
        cached = self._filter_value_series_by_column.get(column)
        if cached is not None:
            return cached
        series = self.source_dataframe[column]
        normalized = series.where(~series.isna(), "(blank)")
        normalized = normalized.map(lambda value: str(value).strip() or "(blank)").astype("string")
        self._filter_value_series_by_column[column] = normalized
        return normalized

    def _date_filter_series(self, column: str) -> pd.Series:
        cached = self._filter_date_series_by_column.get(column)
        if cached is not None:
            return cached
        parsed = pd.to_datetime(self.source_dataframe[column], errors="coerce")
        dates = parsed.dt.date
        self._filter_date_series_by_column[column] = dates
        return dates

    def _refresh_values(self) -> None:
        column = self._current_filter_column()
        self._syncing_current_filter = True
        self.matching_list.blockSignals(True)
        self.matching_list.clear()
        if column is None:
            self.matching_status_label.setText("Select a column to edit its values and dates; search only hides conditions."
                                              if self.filter_columns else "Add a filter column to preview values.")
            set_status_variant(self.matching_status_label, "neutral")
            self.matching_list.blockSignals(False)
            self._syncing_current_filter = False
            self._sync_value_presentation()
            return
        if self.sqlite_store is not None:
            self._start_sqlite_value_preview(column)
            self.matching_list.blockSignals(False)
            self._syncing_current_filter = False
            return
        preview_rows, total_rows = self._value_index(column).preview_rows(
            search_text=self._matching_search_text(),
            limit=_MAX_VISIBLE_MATCHES,
        )
        self._apply_value_preview(column, preview_rows, total_rows)
        self.matching_list.blockSignals(False)
        self._syncing_current_filter = False

    def _apply_value_preview(self, column: str, preview_rows, total_rows: int) -> None:
        selected_values = set(self.value_filters.get(column, set()))
        for row in preview_rows:
            self.matching_list.addItem(f"{row['label']} (n={row['row_count']})")
            item = self.matching_list.item(self.matching_list.count() - 1)
            value = str(tuple(row["key"])[0])
            item.setData(Qt.ItemDataRole.UserRole, value)
            if value in selected_values:
                item.setSelected(True)
        if total_rows > len(preview_rows):
            self.matching_status_label.setText(
                f"Showing {len(preview_rows)} of {total_rows} value(s). Search to narrow."
            )
            set_status_variant(self.matching_status_label, "warning")
        else:
            self.matching_status_label.setText(f"Showing {total_rows} value(s).")
            set_status_variant(self.matching_status_label, "info" if total_rows else "warning")
        self._sync_value_presentation()

    def _start_sqlite_value_preview(self, column: str) -> None:
        self._preview_request_id += 1
        request_id = self._preview_request_id
        search_text = self._matching_search_text()
        self.matching_status_label.setText("Loading matching values...")
        set_status_variant(self.matching_status_label, "neutral")
        self._close_preview_loading_dialog()
        (
            self._preview_loading_dialog,
            self._preview_loading_label,
            self._preview_loading_bar,
            self._preview_loading_gif,
        ) = create_delayed_worker_progress_dialog(
            self,
            window_title="Loading CSV / Excel values...",
            initial_status_text="Loading matching values...\nReading SQLite preview rows\nETA --",
            on_cancel=self._cancel_sqlite_value_preview,
        )
        self._preview_loading_bar.setRange(0, 0)
        thread = _SqliteValuePreviewThread(
            request_id=request_id,
            sqlite_store=self.sqlite_store,
            column=column,
            search_text=search_text,
            limit=_MAX_VISIBLE_MATCHES,
        )
        self._preview_threads.append(thread)
        thread.result_ready.connect(self._on_sqlite_value_preview_ready)
        thread.error_occurred.connect(self._on_sqlite_value_preview_error)
        thread.finished.connect(lambda thread=thread: self._on_sqlite_value_preview_stopped(thread))
        thread.start()
        self._preview_loading_dialog.show()

    def _cancel_sqlite_value_preview(self) -> None:
        self._preview_request_id += 1
        for thread in tuple(self._preview_threads):
            thread.requestInterruption()
        if self._preview_loading_label is not None:
            self._preview_loading_label.setText(
                "Canceling value preview...\nWaiting for the current SQLite read to stop\nETA --"
            )
        self.matching_status_label.setText("Value preview canceled.")
        set_status_variant(self.matching_status_label, "warning")
        self._close_preview_loading_dialog()

    def _close_preview_loading_dialog(self) -> None:
        if self._preview_loading_dialog is not None:
            dismiss_worker_progress_dialog(self._preview_loading_dialog)
        self._preview_loading_dialog = None
        self._preview_loading_label = None
        self._preview_loading_bar = None
        self._preview_loading_gif = None

    def _on_sqlite_value_preview_ready(
        self,
        request_id: int,
        column: str,
        preview_rows: list,
        total_rows: int,
    ) -> None:
        if request_id != self._preview_request_id or column != self._current_filter_column():
            return
        self.matching_list.blockSignals(True)
        self.matching_list.clear()
        self._syncing_current_filter = True
        self._apply_value_preview(column, preview_rows, total_rows)
        self._syncing_current_filter = False
        self.matching_list.blockSignals(False)

    def _on_sqlite_value_preview_error(self, request_id: int, column: str, message: str) -> None:
        if request_id != self._preview_request_id or column != self._current_filter_column():
            return
        self.matching_status_label.setText(f"Could not load values: {message}")
        set_status_variant(self.matching_status_label, "danger")

    def _on_sqlite_value_preview_stopped(self, thread: _SqliteValuePreviewThread) -> None:
        if thread in self._preview_threads:
            self._preview_threads.remove(thread)
        if thread.request_id == self._preview_request_id:
            self._close_preview_loading_dialog()
        thread.deleteLater()

    def _detach_sqlite_value_preview_threads(self) -> None:
        self._preview_request_id += 1
        self._close_preview_loading_dialog()
        for thread in tuple(self._preview_threads):
            try:
                thread.result_ready.disconnect(self._on_sqlite_value_preview_ready)
            except TypeError:
                pass
            try:
                thread.error_occurred.disconnect(self._on_sqlite_value_preview_error)
            except TypeError:
                pass
            try:
                thread.finished.disconnect()
            except TypeError:
                pass
            thread.requestInterruption()
            self._preview_threads.remove(thread)
            if not thread.isRunning():
                thread.deleteLater()
                continue
            _DETACHED_PREVIEW_THREADS.append(thread)
            thread.finished.connect(lambda thread=thread: _release_detached_preview_thread(thread))

    def _cleanup_preview_once(self) -> None:
        if self._preview_cleanup_done:
            return
        self._preview_cleanup_done = True
        self._status_timer.stop()
        self._detach_sqlite_value_preview_threads()

    def showEvent(self, event) -> None:
        was_cleaned = self._preview_cleanup_done
        self._preview_cleanup_done = False
        super().showEvent(event)
        if was_cleaned:
            self._refresh_all()

    def _open_typed_filter(self) -> None:
        if self._discard_draft_if_allowed():
            self._cleanup_preview_once()
            self.done(OPEN_TYPED_FILTER)

    def accept(self) -> None:
        self._capture_committed_filter_state()
        self._cleanup_preview_once()
        super().accept()

    def reject(self) -> None:
        if not self._discard_draft_if_allowed():
            return
        self._cleanup_preview_once()
        super().reject()

    def closeEvent(self, event) -> None:
        if not self._discard_draft_if_allowed():
            event.ignore()
            return
        self._cleanup_preview_once()
        super().closeEvent(event)

    def _is_date_filterable(self, column: str | None) -> bool:
        if self.sqlite_store is not None:
            if not column:
                return False
            cached = self._date_filterable_cache.get(column)
            if cached is not None:
                return cached
            is_date = bool(self.sqlite_store.is_date_filterable(column))
            self._date_filterable_cache[column] = is_date
            return is_date
        if not column or column not in self.source_dataframe.columns:
            return False
        cached = self._date_filterable_cache.get(column)
        if cached is not None:
            return cached
        series = self.source_dataframe[column]
        if pd.api.types.is_datetime64_any_dtype(series):
            self._date_filterable_cache[column] = True
            return True
        if pd.api.types.is_numeric_dtype(series):
            self._date_filterable_cache[column] = False
            return False
        column_key = column.casefold()
        if not any(token in column_key for token in ("date", "time", "timestamp", "created", "updated")):
            self._date_filterable_cache[column] = False
            return False
        sample = series.dropna().head(200)
        if sample.empty:
            self._date_filterable_cache[column] = False
            return False
        parsed = pd.to_datetime(sample, errors="coerce")
        is_date = bool(parsed.notna().mean() >= 0.6)
        self._date_filterable_cache[column] = is_date
        return is_date

    def _column_date_bounds(self, column: str) -> tuple[QDate, QDate]:
        if self.sqlite_store is not None:
            bounds = self.sqlite_store.date_bounds(column)
            if bounds is None:
                today = QDate.currentDate()
                return today, today
            start, end = bounds
            return QDate(start.year, start.month, start.day), QDate(end.year, end.month, end.day)
        parsed = pd.to_datetime(self.source_dataframe[column], errors="coerce").dropna()
        if parsed.empty:
            today = QDate.currentDate()
            return today, today
        start = parsed.min().date()
        end = parsed.max().date()
        return QDate(start.year, start.month, start.day), QDate(end.year, end.month, end.day)

    def _qdate_to_text(self, value: QDate) -> str:
        return value.toString("yyyy-MM-dd")

    def _set_combo_data(self, combo: QComboBox, value: str) -> None:
        for index in range(combo.count()):
            if combo.itemData(index) == value:
                combo.setCurrentIndex(index)
                return
        combo.setCurrentIndex(0)

    def _sync_date_controls(self) -> None:
        column = self._current_filter_column()
        is_date = self._is_date_filterable(column)
        for widget in self.date_filter_widgets:
            widget.setVisible(is_date)
        if not is_date or column is None:
            return
        lower, upper = self._column_date_bounds(column)
        date_filter = self.date_filters.setdefault(column, {"mode": "any", "from": None, "to": None})
        self._syncing_current_filter = True
        self.date_from_calendar.blockSignals(True)
        self.date_to_calendar.blockSignals(True)
        self.date_mode_combo.blockSignals(True)
        self.date_from_calendar.setDate(
            QDate.fromString(str(date_filter.get("from") or ""), "yyyy-MM-dd")
            if date_filter.get("from")
            else lower
        )
        if not self.date_from_calendar.date().isValid():
            self.date_from_calendar.setDate(lower)
        self.date_to_calendar.setDate(
            QDate.fromString(str(date_filter.get("to") or ""), "yyyy-MM-dd")
            if date_filter.get("to")
            else upper
        )
        if not self.date_to_calendar.date().isValid():
            self.date_to_calendar.setDate(upper)
        self._set_combo_data(self.date_mode_combo, str(date_filter.get("mode") or "any"))
        self.date_from_calendar.blockSignals(False)
        self.date_to_calendar.blockSignals(False)
        self.date_mode_combo.blockSignals(False)
        self._syncing_current_filter = False

    def _store_current_date_filter(self, *_args, force_clear: bool = False) -> None:
        if self._syncing_current_filter:
            return
        column = self._current_filter_column()
        if column is None:
            return
        if force_clear:
            self.date_filters[column] = {"mode": "any", "from": None, "to": None}
        elif not self._is_date_filterable(column):
            return
        else:
            mode = str(self.date_mode_combo.currentData() or "any")
            self.date_filters[column] = {
                "mode": mode,
                "from": (
                    self._qdate_to_text(self.date_from_calendar.date())
                    if mode in {"from", "between"}
                    else None
                ),
                "to": (
                    self._qdate_to_text(self.date_to_calendar.date())
                    if mode in {"to", "between"}
                    else None
                ),
            }
        self._refresh_selected_columns()
        self._schedule_status_sync()

    def _commit_current_filter_controls(self) -> None:
        if self._syncing_current_filter:
            return
        self._store_current_selection()
        self.date_from_calendar.interpretText()
        self.date_to_calendar.interpretText()
        self._store_current_date_filter()
        self._flush_pending_status_update()

    def _accept_filter(self) -> None:
        self._commit_current_filter_controls()
        if self._date_range_error():
            return
        try:
            self._filtered_row_count(self._active_column_filters())
        except (KeyError, RuntimeError, ValueError) as exc:
            self.status_label.setText("Advanced expression needs attention")
            set_status_variant(self.status_label, "danger")
            self.expression_error_label.setText(f"Invalid advanced expression: {exc}")
            self.expression_error_label.setVisible(True)
            self._sync_status_controls(self._active_column_filters(), expression_valid=False)
            return
        self.accept()

    def _sync_status(self) -> None:
        self._sync_status_now()

    def _schedule_status_sync(self) -> None:
        self._sync_draft_presentation()
        self._sync_status_controls(self._active_column_filters())
        self._status_timer.start()

    def _flush_pending_status_update(self) -> None:
        if self._status_timer.isActive():
            self._status_timer.stop()
        self._sync_status_now()

    def _sync_status_now(self) -> None:
        self._sync_draft_presentation()
        if self._date_range_error():
            self.status_label.setText("Date range needs attention")
            set_status_variant(self.status_label, "danger")
            self._sync_status_controls(self._active_column_filters(), expression_valid=False)
            return
        active_filters = self._active_column_filters()
        expression_text = self._filter_expression_text()
        try:
            row_count = self._filtered_row_count(active_filters)
        except (KeyError, RuntimeError, ValueError) as exc:
            self.status_label.setText("Advanced expression needs attention")
            set_status_variant(self.status_label, "danger")
            self.expression_error_label.setText(f"Invalid advanced expression: {exc}")
            self.expression_error_label.setVisible(True)
            self._sync_status_controls(active_filters, expression_valid=False)
            return

        self.expression_error_label.clear()
        self.expression_error_label.setVisible(False)

        if not self.filter_columns and not expression_text:
            self.status_label.setText("No row filter selected")
            set_status_variant(self.status_label, "neutral")
        elif expression_text and active_filters:
            self.status_label.setText(
                f"{len(active_filters)} column filter(s) + advanced expression, {row_count} rows"
            )
            set_status_variant(self.status_label, "success" if row_count else "danger")
        elif expression_text:
            self.status_label.setText(f"Advanced expression, {row_count} rows")
            set_status_variant(self.status_label, "success" if row_count else "danger")
        elif active_filters:
            self.status_label.setText(f"{len(active_filters)} column filter(s), {row_count} rows")
            set_status_variant(self.status_label, "success" if row_count else "danger")
        else:
            self.status_label.setText(f"{self._filter_columns_text()}: all rows")
            set_status_variant(self.status_label, "info")
        self._sync_status_controls(active_filters)

    def _sync_status_controls(
        self,
        active_filters: tuple[TabularColumnFilter, ...],
        *,
        expression_valid: bool = True,
    ) -> None:
        set_available(
            self.remove_column_button, bool(self._current_filter_column()),
            "Select a filter column first.",
        )
        set_available(self.clear_columns_button, bool(self.filter_columns), "Add a filter column first.")
        current_column = self._current_filter_column()
        set_available(
            self.clear_selection_button, bool(current_column and self._filter_for_column(current_column).is_active),
            "Select a column with an active filter.",
        )
        set_available(
            self.clear_filter_button, bool(self.filter_columns or active_filters or self._filter_expression_text()),
            "There are no filters to clear.",
        )
        set_available(
            self.clear_values_only_button, bool(current_column and self.value_filters.get(current_column)),
            "Select a column with chosen values.",
        )
        set_available(
            self.apply_button, expression_valid and not self._date_range_error(),
            self._date_range_error() or "Correct the filter expression before applying.",
        )

    def _clear_searches(self):
        self.column_search.clear()
        self.selected_column_search.clear()
        self.matching_search.clear()
        if self.sqlite_store is not None:
            self._apply_matching_search()

    def _clear_value_selection(self):
        column = self._current_filter_column()
        if column is None:
            return
        self.value_filters[column] = set()
        blocked = self.matching_list.blockSignals(True)
        self.matching_list.clearSelection()
        self.matching_list.blockSignals(blocked)
        self._refresh_selected_columns()
        self._sync_value_presentation()
        self._schedule_status_sync()

    def _scope_description(self):
        parts = [self._selected_column_label(column) for column in self.filter_columns[:4]]
        if len(self.filter_columns) > 4:
            parts.append(f"+{len(self.filter_columns) - 4} more columns")
        if self._filter_expression_text():
            parts.append("advanced expression")
        return "; ".join(parts) or "All values · Any date"

    def _sync_draft_presentation(self):
        state = "Draft edited; applied scope is unchanged" if self._is_dirty() else "Draft unchanged since opening or Apply"
        self.draft_status_label.setText(f"{state}\nApplied: {getattr(self, '_applied_scope_text', self._scope_description())}")
        self.draft_status_label.setToolTip(self.draft_status_label.text())
        error = self._date_range_error()
        self.date_error_label.setText(error)
        self.date_error_label.setVisible(bool(error))

    def _date_range_error(self):
        for column in self.filter_columns:
            rule = self.date_filters.get(column, {})
            if (rule.get("mode") == "between" and rule.get("from") and rule.get("to")
                    and rule["from"] > rule["to"]):
                return f"Invalid date range for {self._column_label(column)}: From must be on or before To."
        return ""

    def _sync_value_presentation(self):
        from metroliza.ui.filter_presentation import choice_scope_text

        column = self._current_filter_column()
        selected = self.value_filters.get(column, set())
        shown = {str(self.matching_list.item(row).data(Qt.ItemDataRole.UserRole))
                 for row in range(self.matching_list.count())}
        self.value_scope_label.setText(choice_scope_text(len(selected), "Search hides choices only",
                                                        hidden_count=len(selected - shown)))

    def _filtered_row_count(self, active_filters: tuple[TabularColumnFilter, ...]) -> int:
        expression_text = self._filter_expression_text()
        if self.sqlite_store is not None:
            return int(
                self.sqlite_store.count_rows(
                    column_filters=active_filters,
                    grouping_filter_expression=expression_text,
                    grouping_filter_aliases=self._filter_expression_aliases(),
                )
            )
        if not active_filters and not expression_text:
            return int(len(self.source_dataframe.index))
        if not expression_text:
            mask = pd.Series(True, index=self.source_dataframe.index)
            for column_filter in active_filters:
                column_mask = pd.Series(True, index=self.source_dataframe.index)
                if column_filter.selected_values:
                    selected_values = set(column_filter.selected_values)
                    column_mask &= self._normalized_filter_series(column_filter.column).isin(selected_values)
                if column_filter.has_date_filter:
                    column_mask &= self._date_filter_mask(column_filter)
                mask &= column_mask.fillna(False)
            return int(mask.fillna(False).sum())
        return int(
            len(
                apply_tabular_row_filter(
                    self.source_dataframe,
                    column_filters=active_filters,
                    row_filter_expression=expression_text,
                    row_filter_aliases=self._filter_expression_aliases(),
                ).dataframe.index
            )
        )

    def _date_filter_mask(self, column_filter: TabularColumnFilter) -> pd.Series:
        dates = self._date_filter_series(column_filter.column)
        mask = pd.Series(True, index=self.source_dataframe.index)
        lower = pd.to_datetime(column_filter.date_from, errors="coerce")
        upper = pd.to_datetime(column_filter.date_to, errors="coerce")
        if column_filter.date_mode in {"from", "between"} and not pd.isna(lower):
            mask &= dates >= lower.date()
        if column_filter.date_mode in {"to", "between"} and not pd.isna(upper):
            mask &= dates <= upper.date()
        return mask.fillna(False)

    def _refresh_all(self) -> None:
        self._refresh_available_columns()
        self._refresh_selected_columns()
        self._refresh_values()
        self._sync_date_controls()
        self._sync_status()

    def get_column_filters(self) -> tuple[TabularColumnFilter, ...]:
        self._commit_current_filter_controls()
        return self._active_column_filters()

    def get_filter_expression(self) -> str:
        self._commit_current_filter_controls()
        return self._filter_expression_text()

    def get_filter(self) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
        self._commit_current_filter_controls()
        active_filters = self._active_column_filters()
        if not active_filters:
            return (), ()
        if self.sqlite_store is not None:
            columns = tuple(item.column for item in active_filters)
            return columns, self.sqlite_store.preview_group_keys(
                columns,
                column_filters=active_filters,
            )
        filtered = apply_tabular_row_filter(self.source_dataframe, column_filters=active_filters).dataframe
        columns = tuple(item.column for item in active_filters)
        if filtered.empty:
            return columns, ()
        preview_rows, _total = _legacy_grouping_index(filtered, columns).preview_rows()
        keys = {tuple(row["key"]) for row in preview_rows}
        return columns, tuple(sorted(keys))


__all__ = ["TabularAnalyticsFilterDialog"]


class TabularTypedFilterDialog(QDialog):
    """Preview one typed expression and apply exactly the rule that was previewed."""

    def __init__(self, parent, *, loaded, expression=""):
        super().__init__(parent)
        self.setWindowTitle("Typed CSV / Excel row filter")
        configure_window_size(self, minimum=(480, 230), initial=(680, 295))
        self._loaded = loaded
        self.result_scope = None
        self.result_preview = None
        layout = QVBoxLayout(self)
        attach_help_menu_to_layout(layout, self, [("Typed filter manual", "csv_filter")])
        layout.addWidget(QLabel("Fields and their loaded types"))
        field_row = QHBoxLayout()
        self.field_combo = QComboBox()
        self.field_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.field_combo.setAccessibleName("Typed filter fields")
        for item in tabular_typed_filter_fields(loaded):
            self.field_combo.addItem(f"{item.label} · {item.kind}", item.field_id)
        field_row.addWidget(self.field_combo, 1)
        insert = QPushButton("Insert field")
        insert.clicked.connect(lambda: self.expression_input.insert(self.field_combo.currentData() or ""))
        field_row.addWidget(insert)
        layout.addLayout(field_row)
        self.expression_input = _LocalReturnLineEdit(expression)
        self.expression_input.setAccessibleName("Typed filter expression")
        self.expression_input.setMaxLength(8192)
        self.expression_input.setPlaceholderText("Insert a field, then add a condition such as >= 10")
        self.expression_input.textChanged.connect(self._invalidate_preview)
        self.expression_input.returnPressed.connect(self.preview_expression)
        layout.addWidget(self.expression_input)
        self.preview_status = QLabel()
        self.preview_status.setTextFormat(Qt.TextFormat.PlainText)
        self.preview_status.setWordWrap(True)
        self.preview_status.setAccessibleName("Typed filter preview")
        layout.addWidget(self.preview_status)
        layout.addStretch()
        actions = QHBoxLayout()
        actions.addStretch()
        self.preview_button = QPushButton("Preview rows")
        self.preview_button.clicked.connect(self.preview_expression)
        self.apply_button = QPushButton("Apply typed filter")
        self.apply_button.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        for button in (cancel, self.preview_button, self.apply_button):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)
        configure_dialog_button_roles(primary=self.apply_button, secondary=(cancel,))
        self._invalidate_preview()
        self.expression_input.setFocus()
        apply_metroliza_theme(self)

    def _invalidate_preview(self) -> None:
        self.result_scope = None
        self.result_preview = None
        set_available(self.apply_button, False, "Preview the current expression before applying.")
        set_available(
            self.preview_button, bool(self.expression_input.text().strip()),
            "Enter a typed expression first.",
        )
        self.preview_status.setText("Preview the expression before applying it.")

    def preview_expression(self) -> None:
        from metroliza.ui.tabular_analytics_grouping_dialog import _run_csv_scope_query

        self._invalidate_preview()
        try:
            scope = prepare_tabular_typed_filter(self._loaded, self.expression_input.text())
            preview = _run_csv_scope_query(
                self, lambda: scope.preview(cancel_check=QThread.currentThread().isInterruptionRequested),
                "Previewing the typed row filter",
            )
        except (OSError, KeyError, RuntimeError, ValueError) as exc:
            self.preview_status.setText(str(exc))
            return
        if preview is None:
            self.preview_status.setText("Preview canceled.")
            return
        if scope.text != self.expression_input.text().strip():
            return
        self.result_scope, self.result_preview = scope, preview
        sample = ", ".join(str(row_id) for row_id in preview.sample_row_ids)
        self.preview_status.setText(f"{preview.matching_count} matching rows"
                                    + (f" · source row IDs {sample}" if sample else ""))
        set_available(self.apply_button, True)

    def accept(self) -> None:
        if self.result_scope is not None and self.result_scope.text == self.expression_input.text().strip():
            super().accept()

    def reject(self) -> None:
        if not getattr(self, "_scope_query_running", False):
            super().reject()

    def closeEvent(self, event) -> None:
        if getattr(self, "_scope_query_running", False):
            event.ignore()
        else:
            super().closeEvent(event)
