from __future__ import annotations

import ast
from contextlib import contextmanager
import json
import os
import time
from pathlib import Path
from threading import Event

import pandas as pd
import pytest

from metroliza.ui.shortcuts import plain_text

try:
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent, QTimer, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import (
        QApplication,
        QLabel,
        QListWidgetItem,
        QMessageBox,
        QPushButton,
        QWidget,
    )
    from metroliza.ui import ui_theme_tokens
    from metroliza.shared.grouping_filter_core import DataFrameGroupingIndex
    from metroliza.shared.list_selection_utils import ListSelectionUtils
    from metroliza.tabular.tabular_analytics_service import (
        TabularColumnFilter,
        cleanup_tabular_load_result,
        load_tabular_analytics_file,
    )
    import metroliza.ui.tabular_analytics_grouping_dialog as grouping_dialog_module
    from metroliza.ui.tabular_analytics_grouping_dialog import TabularAnalyticsGroupingDialog
except ImportError as exc:  # pragma: no cover - depends on PyQt collection order
    Qt = None
    QTest = None
    QApplication = None
    QWidget = None
    QListWidgetItem = None
    TabularColumnFilter = None
    DataFrameGroupingIndex = None
    cleanup_tabular_load_result = None
    load_tabular_analytics_file = None
    ListSelectionUtils = None
    grouping_dialog_module = None
    TabularAnalyticsGroupingDialog = None
    PYQT_IMPORT_ERROR = exc
else:
    PYQT_IMPORT_ERROR = None

_APP = None
_UNJOINED_PREVIEW_TEST_OWNERS = []


def _app():
    if TabularAnalyticsGroupingDialog is None:
        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")
    global _APP
    _APP = QApplication.instance() or _APP or QApplication([])
    expected_platform = os.environ.get("METROLIZA_EXPECT_QT_PLATFORM")
    if expected_platform:
        assert _APP.platformName() == expected_platform
    return _APP


@pytest.fixture(autouse=True)
def _literal_group_color_palette():
    """Color literals assume light mode; do not inherit another module's dark theme.

    Tests that explicitly mutate their dialog's base color still exercise dark-mode
    normalization. Restore the caller's application theme after every test.
    """
    app = _app()
    palette, stylesheet = app.palette(), app.styleSheet()
    properties = {name: app.property(name) for name in
                  ('metrolizaThemeMode', 'metrolizaDarkMode', 'metrolizaThemeManaged')}
    app.setStyleSheet('')
    app.setPalette(app.style().standardPalette())
    app.setProperty('metrolizaThemeMode', 'light')
    app.setProperty('metrolizaDarkMode', False)
    try:
        yield
    finally:
        app.setStyleSheet(stylesheet)
        app.setPalette(palette)
        for name, value in properties.items():
            app.setProperty(name, value)


@pytest.mark.parametrize("with_workbook, fail_workbook", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("default_label", ["POPULATION", "Rest"])
def test_industrial_sqlite_grouping_creates_correct_dashboard_and_workbook(
    tmp_path, monkeypatch, with_workbook, fail_workbook, default_label,
) -> None:
    from metroliza.industrial import industrial_analytics_workflow as workflow
    from metroliza.industrial.industrial_analytics_state import (
        ProductionAggregationState, ProductionChartSelection, ProductionMetricSelection,
    )
    from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
    from metroliza.industrial.industrial_tabular_bridge import load_industrial_cache_tabular_result
    from metroliza.reports.db import sqlite_connection_scope
    from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog

    _app()
    database = tmp_path / "industrial.sqlite"
    repository = IndustrialDataRepository(str(database))
    profile = repository.upsert_source_profile(
        profile_key="synthetic", profile_name="Synthetic", source_db_alias="synthetic",
        database_type="sqlite", source_object_name="events",
    )
    repository.upsert_industrial_records_from_rows(
        source_profile_id=profile.id, source_db_alias=profile.source_db_alias,
        rows=({"source_record_key": f"row-{i}", "length_mm": 10 + i} for i in range(7)),
    )
    # CSV identities are dense source row numbers, not industrial_records.id.
    with sqlite_connection_scope(str(database)) as connection:
        connection.execute("DELETE FROM industrial_record_values WHERE record_id = 1")
        connection.execute("DELETE FROM industrial_records WHERE id = 1")
        connection.commit()
    loaded = load_industrial_cache_tabular_result(database)
    parent = IndustrialAnalyticsDialog(
        source_kind="tabular_file", tabular_load_result=loaded, input_file=str(database),
    )
    dialog = TabularAnalyticsGroupingDialog(
        parent, dataframe=loaded.dataframe, column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    captured = []
    write_dashboard = workflow._write_dashboard

    def capture_dashboard(**kwargs):
        captured.append(kwargs["frame"].copy())
        return write_dashboard(**kwargs)

    monkeypatch.setattr(workflow, "_write_dashboard", capture_dashboard)
    try:
        dialog._apply_group_assignments({1: ("Selected", "#123456"), 3: ("Selected", "#123456")})
        if default_label != "POPULATION":
            with monkeypatch.context() as scoped:
                scoped.setattr(dialog, "_selected_group_name", lambda: "POPULATION")
                scoped.setattr(grouping_dialog_module.QInputDialog, "getText", lambda *_a: (default_label, True))
                dialog.rename_group()
        assignment_store = dialog._sqlite_grouping_assignment_store()
        dialog.use_grouping()
        assert assignment_store._connection is None
        parent.output_dashboard_file = str(tmp_path / "dashboard.html")
        parent.output_workbook_file = str(tmp_path / "workbook.xlsx")
        parent.workbook_checkbox.setChecked(with_workbook)
        request = parent._build_analytics_request(require_runnable=True)
        assert [(row.report_id, row.group, row.group_color) for row in request.grouping_df] == [
            (1, "Selected", "#123456"), (3, "Selected", "#123456"),
        ]
        arguments = dict(
            input_file=str(database), tabular_load_result=loaded,
            output_dashboard_file=request.output_dashboard_file,
            output_workbook_file=request.output_workbook_file or None,
            grouping_df=request.grouping_df,
            grouping_default_group_label=request.grouping_default_group_label,
            metric_selection=(ProductionMetricSelection("length_mm"),),
            aggregation_state=ProductionAggregationState(time_bucket="none"),
            chart_selection=ProductionChartSelection(groupstats=True),
            separate_parameter_sheets=False,
        )
        if fail_workbook:
            Path(request.output_workbook_file).write_bytes(b"previous workbook")

            def fail_export(**kwargs):
                Path(kwargs["output_file"]).write_bytes(b"partial workbook")
                raise OSError("synthetic export failure")

            monkeypatch.setattr(workflow, "export_tabular_analytics_workbook", fail_export)
            with pytest.raises(OSError, match="synthetic export failure"):
                workflow.run_tabular_file_analytics(**arguments)
            assert Path(request.output_workbook_file).read_bytes() == b"previous workbook"
            assert not list(tmp_path.glob(".*.tmp.xlsx"))
            assert loaded.sqlite_store.count_rows() == 6
            return
        result = workflow.run_tabular_file_analytics(**arguments)
        dashboard = Path(request.output_dashboard_file).read_text(encoding="utf-8")
        _, separator, embedded = dashboard.partition(
            '<script id="production-dashboard-charts" type="application/json">',
        )
        assert separator
        charts = json.loads(embedded.split("</script>", 1)[0])
        selected_colors = {
            trace["marker"]["color"]
            for chart in charts
            for trace in chart["plotly_spec"]["data"]
            if trace.get("meta", {}).get("metroliza_legend_label") == "Selected"
        }
        assert selected_colors == {"#123456"}
        expected_groups = ["Selected", default_label, "Selected", default_label, default_label, default_label]
        assert captured[0]["GROUP"].tolist() == expected_groups
        assert "GROUP_COLOR" not in captured[0].columns
        assert captured[0]["length_mm"].astype(float).tolist() == [11, 12, 13, 14, 15, 16]
        assert result.groupstats_metric_count == 1
        if with_workbook:
            frame = pd.read_excel(request.output_workbook_file, sheet_name="Table Data")
            assert frame["GROUP"].tolist() == expected_groups
            assert "GROUP_COLOR" not in frame.columns
            assert frame["source_row_number"].tolist() == list(range(1, 7))
            assert frame["source_record_key"].tolist() == [f"row-{i}" for i in range(1, 7)]
    finally:
        _dispose_preview_dialog(dialog)
        view_name = loaded.sqlite_store.table_name
        parent.reject()
        with sqlite_connection_scope(str(database)) as connection:
            assert connection.execute(
                "SELECT name FROM sqlite_master WHERE name = ?", (view_name,),
            ).fetchall() == []


def _process_events_until(predicate, *, timeout_ms: int = 1500) -> bool:
    app = _app()
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _dialog_for_frame(frame: pd.DataFrame):
    if TabularAnalyticsGroupingDialog is None:
        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")
    dialog = TabularAnalyticsGroupingDialog.__new__(TabularAnalyticsGroupingDialog)
    dialog.source_dataframe = frame
    dialog.column_labels = {}
    dialog.selector_columns = []
    dialog.selected_selector_keys = set()
    dialog._selector_index = None
    dialog._selector_index_source_frame = None
    dialog._selector_preview_cache = {}
    dialog._applied_selector_filter_text = ""
    dialog.default_group = "POPULATION"
    dialog.default_group_color = ui_theme_tokens.DEFAULT_GROUP_COLOR
    dialog.group_color_column = "GROUP_COLOR"
    dialog.group_palette = ui_theme_tokens.themed_group_palette()
    dialog.sqlite_store = None
    dialog._temp_group_assignments = {}
    dialog._sqlite_assignment_operations = []
    dialog._base_grouping_dataframe_cache = None
    return dialog


class _FakeMouseEvent:
    def __init__(self, *, position, modifiers):
        self._position = position
        self._modifiers = modifiers
        self.accepted = False

    def pos(self):
        return self._position

    def modifiers(self):
        return self._modifiers

    def accept(self):
        self.accepted = True


class _FakeKeyEvent:
    def __init__(self, key):
        self._key = key
        self.accepted = False

    def key(self):
        return self._key

    def accept(self):
        self.accepted = True


def _background_hex(item) -> str:
    return item.background().color().name().upper()


def _item_for_data(list_widget, expected):
    for index in range(list_widget.count()):
        item = list_widget.item(index)
        if item.data(Qt.ItemDataRole.UserRole) == expected:
            return item
    raise AssertionError(f"Missing list item for {expected!r}")


def _select_selector_rows(dialog, start: int, stop: int) -> None:
    dialog.selector_list.blockSignals(True)
    for index in range(start, stop):
        dialog.selector_list.item(index).setSelected(True)
    dialog.selector_list.blockSignals(False)
    dialog._store_current_selection()


def _apply_selector_search(dialog, text: str) -> None:
    dialog.selector_search.setText(text)
    dialog._apply_selector_filter()


def _temporary_groups(dialog) -> dict[int, str]:
    return {
        int(row_id): group_name
        for row_id, (group_name, _color) in dialog._temp_group_assignments.items()
    }


def _temporary_colors(dialog) -> dict[int, str]:
    return {
        int(row_id): color
        for row_id, (_group_name, color) in dialog._temp_group_assignments.items()
    }


def test_selector_search_recognizes_in_expression_without_breaking_plain_search() -> None:
    if TabularAnalyticsGroupingDialog is None:
        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")

    assert TabularAnalyticsGroupingDialog._looks_like_filter_expression("Part IN (body*, cap)")
    assert TabularAnalyticsGroupingDialog._looks_like_filter_expression(
        "Supplier NOT IN (OTHER, TEST*)"
    )
    assert not TabularAnalyticsGroupingDialog._looks_like_filter_expression("bearing insert")


class _GroupingParent(QWidget if QWidget is not None else object):
    def __init__(self):
        super().__init__()
        self.grouping_frames: list[pd.DataFrame | None] = []
        self.grouping_applied: list[bool] = []

    def set_df_for_grouping(self, frame):
        self.grouping_frames.append(frame)

    def set_grouping_applied(self, applied: bool):
        self.grouping_applied.append(bool(applied))


def test_available_grouping_columns_include_tracecode_even_when_reference_is_different() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3],
                "reference": ["B1", "B1", "B2"],
                "tracecode": ["TC-001", "TC-002", "TC-003"],
                "length_mm": [10.0, 10.1, 10.2],
            }
        )
    )
    dialog.selector_columns = ["reference"]

    assert "tracecode" in dialog._available_columns()
    assert "reference" not in dialog._available_columns()
    assert "source_row_number" not in dialog._available_columns()


def test_selected_tracecode_keys_resolve_source_rows_independent_of_reference() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3],
                "reference": ["B1", "B1", "B2"],
                "tracecode": ["TC-001", "TC-002", "TC-003"],
                "length_mm": [10.0, 10.1, 10.2],
            }
        )
    )
    dialog.selector_columns = ["tracecode"]
    dialog.selected_selector_keys = {("TC-001",), ("TC-003",)}

    assert dialog._row_ids_for_selected_keys() == [1, 3]


def test_scoped_dataframe_for_applied_filter_is_cached(monkeypatch) -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3, 4],
                "TimeStamp": ["2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04"],
                "Value": [1, 2, 3, 4],
            }
        )
    )
    dialog._applied_selector_filter_text = "TimeStamp >= 2026-05-02 AND Value > 2"
    calls = 0
    original_apply_filter_specs = (
        TabularAnalyticsGroupingDialog._scoped_source_dataframe.__globals__["apply_filter_specs"]
    )

    def spy_apply_filter_specs(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_apply_filter_specs(*args, **kwargs)

    monkeypatch.setitem(
        TabularAnalyticsGroupingDialog._scoped_source_dataframe.__globals__,
        "apply_filter_specs",
        spy_apply_filter_specs,
    )

    first = dialog._scoped_source_dataframe()
    second = dialog._scoped_source_dataframe()
    dialog.selector_columns = ["TimeStamp", "Value"]
    dialog._current_selector_index()
    dialog._current_selector_index()

    assert first is second
    assert first["source_row_number"].tolist() == [3, 4]
    assert calls == 1


def test_apply_selector_filter_refreshes_selector_scope_without_full_refresh() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1],
                "Value": [1],
            }
        )
    )

    class _Search:
        def text(self):
            return "Value > 0"

    calls: list[object] = []
    dialog.selector_search = _Search()
    dialog._refresh_all = lambda *args, **kwargs: calls.append("full-refresh")
    dialog._refresh_selectors = lambda *args, **kwargs: calls.append("selectors")
    dialog._sync_status = lambda **kwargs: calls.append(("status", kwargs))
    dialog._scope_query_revision = 0

    dialog._apply_selector_filter()

    assert dialog._applied_selector_filter_text == "Value > 0"
    assert "full-refresh" not in calls
    assert calls == [
        "selectors",
        ("status", {"recompute_counts": False, "recompute_scope": True}),
    ]


def test_dataframe_grouping_index_caches_row_ids_by_selected_keys() -> None:
    if DataFrameGroupingIndex is None:
        pytest.skip(f"PyQt6 is unavailable in this environment: {PYQT_IMPORT_ERROR}")
    index = DataFrameGroupingIndex(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3, 4],
                "line": ["L1", "L1", "L2", "L1"],
                "station": ["A", "B", "A", "A"],
            }
        ),
        ("line", "station"),
    )

    assert index.row_ids_for_keys({("L1", "A")}) == [1, 4]
    assert index.row_ids_by_key({("L1", "A"), ("L2", "A")}) == {
        ("L1", "A"): (1, 4),
        ("L2", "A"): (3,),
    }
    assert index.row_ids_for_keys({("missing", "A")}) == []


def test_grouping_dataframe_labels_rows_with_selected_column_chain() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "reference": ["B1", "B1"],
                "tracecode": ["TC-001", "TC-002"],
                "cavity": ["C1", "C2"],
            }
        )
    )
    dialog.selector_columns = ["tracecode", "cavity"]

    grouping_frame = dialog._build_grouping_dataframe()

    assert grouping_frame["REFERENCE"].tolist() == ["TC-001 | C1", "TC-002 | C2"]
    assert grouping_frame["GROUP"].tolist() == ["POPULATION", "POPULATION"]
    assert grouping_frame["GROUP_COLOR"].tolist() == ["#FFFFFF", "#FFFFFF"]


def test_grouping_column_status_uses_original_column_labels() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1],
                "tracecode": ["TC-001"],
                "cavity": ["C1"],
            }
        )
    )
    dialog.column_labels = {"tracecode": "TraceCode", "cavity": "Cavity"}
    dialog.selector_columns = ["tracecode", "cavity"]

    assert dialog._selector_columns_text() == "TraceCode | Cavity"


def test_removing_middle_grouping_column_projects_selected_keys_by_column_name() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "tracecode": ["TC-001", "TC-002"],
                "cavity": ["C1", "C2"],
                "fixture": ["F1", "F2"],
            }
        )
    )
    dialog.selector_columns = ["tracecode", "fixture"]
    dialog.selected_selector_keys = {
        ("TC-001", "C1", "F1"),
        ("TC-002", "C2", "F2"),
    }
    dialog._rebuild_preserving_groups = lambda: None
    dialog._refresh_all = lambda: None

    dialog._after_selector_columns_removed(previous_columns=("tracecode", "cavity", "fixture"))

    assert dialog.selected_selector_keys == {("TC-001", "F1"), ("TC-002", "F2")}


def test_grouping_dialog_column_panes_are_tall_enough_for_multiple_columns() -> None:
    app = _app()
    dialog = TabularAnalyticsGroupingDialog(
        dataframe=pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "tracecode": ["TC-001", "TC-002"],
                "cavity": ["C1", "C2"],
                "fixture": ["F1", "F2"],
            }
        )
    )
    try:
        dialog.show()
        app.processEvents()
        app.processEvents()
        assert dialog.available_columns_list.minimumHeight() >= 120
        assert dialog.selected_columns_list.minimumHeight() >= 120
        assert dialog.available_columns_list.height() >= 120
        assert dialog.selected_columns_list.height() >= 120
        assert dialog.selector_list.minimumHeight() >= 80
    finally:
        dialog.close()


def test_grouping_dialog_exposes_column_actions_and_preserves_double_click_selection() -> None:
    _app()
    dialog = TabularAnalyticsGroupingDialog(
        dataframe=pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "tracecode": ["TC-001", "TC-002"],
                "cavity": ["C1", "C2"],
            }
        )
    )
    try:
        button_texts = {plain_text(button.text()) for button in dialog.findChildren(QPushButton)}
        assert "Add column (Ctrl+E)" in button_texts
        assert "Remove column (Ctrl+Shift+E)" in button_texts
        assert dialog.add_column_button.isEnabled()
        assert not dialog.remove_column_button.isEnabled()
        assert not hasattr(dialog, "clear_columns_button")
        assert "Clear columns" not in button_texts
        assert "Create or add" not in button_texts
        assert "Assign all filtered rows... [Ctrl+R]" in button_texts
        assert "Assign selected row values... [Ctrl+G]" in button_texts
        assert "Add filter row" not in button_texts
        assert "Clear scope filters" not in button_texts
        assert not hasattr(dialog, "add_scope_filter_button")
        assert not hasattr(dialog, "clear_scope_filters_button")
        assert dialog.selector_search.placeholderText() == (
            "Search values, or enter an advanced expression such as "
            "Supplier=SUPPLIER AND Value > 1"
        )
        assert dialog.create_group_button.accessibleName() == (
            "Assign selected CSV row values to a CSV analytics group"
        )
        assert dialog.assign_filtered_rows_button.accessibleName() == (
            "Assign all rows matching current search or filter"
        )
        action_buttons = (
            dialog.assign_filtered_rows_button,
            dialog.create_group_button,
            dialog.rename_group_button,
            dialog.delete_group_button,
            dialog.clear_selection_button,
            dialog.dont_use_grouping_button,
            dialog.cancel_button,
            dialog.use_grouping_button,
        )
        assert [button.isDefault() for button in action_buttons] == [
            False,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
        ]
        assert [button.autoDefault() for button in action_buttons] == [
            False,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
        ]
        assert plain_text(dialog.dont_use_grouping_button.text()) == "Reset changes [Ctrl+Shift+R]"
        assert dialog.previous_page_button.accessibleName() == "Previous matching rows page"
        assert dialog.selector_page_label.accessibleName() == "Matching rows page"

        trace_item = _item_for_data(dialog.available_columns_list, "tracecode")
        dialog.available_columns_list.setCurrentItem(trace_item)
        dialog.available_columns_list.itemDoubleClicked.emit(trace_item)

        assert dialog.selector_columns == ["tracecode"]

        selected_item = _item_for_data(dialog.selected_columns_list, "tracecode")
        dialog.selected_columns_list.setCurrentItem(selected_item)
        dialog.selected_columns_list.itemDoubleClicked.emit(selected_item)

        assert dialog.selector_columns == []
    finally:
        dialog.close()


def test_sqlite_grouping_dialog_uses_preview_rows_and_sparse_assignments(tmp_path) -> None:
    _app()
    input_file = tmp_path / "grouping.csv"
    pd.DataFrame(
        {
            "Line": ["A", "B", "A", "B"],
            "Station": ["S1", "S1", "S2", "S2"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        assert dialog.df.empty

        line_item = _item_for_data(dialog.available_columns_list, "line")
        dialog.available_columns_list.setCurrentItem(line_item)
        dialog.add_selector_column()

        assert dialog.selector_columns == ["line"]
        assert dialog.selector_list.count() == 2
        a_item = _item_for_data(dialog.selector_list, ("A",))
        dialog.selector_list.setCurrentItem(a_item)
        a_item.setSelected(True)
        dialog._store_current_selection()
        dialog.create_group(initial_group_name="Line A")

        assert dialog.df.empty
        assert _temporary_groups(dialog) == {}
        assert [operation.kind for operation in dialog._sqlite_assignment_operations] == ["scope"]
        first_operation = dialog._sqlite_assignment_operations[0]
        assert first_operation.scope is not None
        assert first_operation.scope.selected_group_keys == (("A",),)
        group_labels = {
            dialog.groups_list.item(index).text()
            for index in range(dialog.groups_list.count())
        }
        assert group_labels == {"POPULATION (n=2)", "Line A [1] (n=2)"}

        b_item = _item_for_data(dialog.selector_list, ("B",))
        dialog.selector_list.setCurrentItem(b_item)
        b_item.setSelected(True)
        dialog._store_current_selection()
        dialog.create_group(initial_group_name="Line B")

        assert _temporary_groups(dialog) == {}
        assert [operation.kind for operation in dialog._sqlite_assignment_operations] == [
            "scope",
            "scope",
        ]
        group_labels = {
            dialog.groups_list.item(index).text()
            for index in range(dialog.groups_list.count())
        }
        assert group_labels == {"Line A [1] (n=2)", "Line B [2] (n=2)"}

        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [1, 2, 3, 4]
        assert materialized["GROUP"].tolist() == ["Line A", "Line B", "Line A", "Line B"]
    finally:
        _dispose_preview_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def test_sqlite_grouping_dialog_loads_large_multi_column_preview_async(tmp_path) -> None:
    _app()
    input_file = tmp_path / "grouping_async.csv"
    pd.DataFrame(
        {
            "Line": ["A", "B", "A", "B"],
            "Station": ["S1", "S1", "S2", "S2"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    object.__setattr__(loaded.sqlite_store, "row_count", 300_000)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        dialog.selector_columns = ["line", "station"]
        dialog._refresh_selectors()

        assert dialog.selector_preview_label.text() == "Loading matching groups..."
        assert _process_events_until(lambda: dialog.selector_list.count() == 4)
        assert [dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole) for index in range(4)] == [
            ("A", "S1"), ("A", "S2"), ("B", "S1"), ("B", "S2"),
        ]
        assert dialog._selector_total_rows == 4
        assert dialog.selector_preview_label.text() == "Showing 4 matching group(s)."
    finally:
        _dispose_preview_dialog(dialog)
        cleanup_tabular_load_result(loaded)


def _dispose_preview_dialog(dialog):
    """Do not let this preview owner or its queued work escape into the next test."""
    workers = tuple(dialog._selector_preview_threads)
    dialog.close()
    workers = tuple(set(workers) | set(dialog._selector_preview_threads))
    late_join = _join_preview_test_workers(dialog, workers)
    assert _process_events_until(lambda: dialog._dialog_cleanup_done)
    for worker in workers:
        assert sip.isdeleted(worker) or worker.wait(1500)
    assert not dialog._selector_preview_threads
    assert not dialog._selector_preview_join_timer.isActive()
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _app().processEvents()
    assert sip.isdeleted(dialog)
    assert all(sip.isdeleted(worker) for worker in workers)
    assert not late_join, "test worker missed its acceptance join; safety cleanup completed"


def _join_preview_test_workers(dialog, workers):
    """Keep acceptance at 1500 ms; a safety join never changes FAIL to PASS."""
    late = [worker for worker in workers if not sip.isdeleted(worker) and not worker.wait(1500)]
    if not late:
        return False
    # The fixture gates are already released. Use their existing 5s safety
    # budget once for cooperative cleanup, not for accepting a slow result.
    deadline = time.monotonic() + 5
    for worker in late:
        worker.requestInterruption()
    unjoined = [worker for worker in late if not worker.wait(max(0, int((deadline - time.monotonic()) * 1000)))]
    if unjoined:
        _UNJOINED_PREVIEW_TEST_OWNERS.append((dialog, workers, dialog.sqlite_store))
        pytest.exit("grouping preview failed bounded cleanup; owners retained, next test prohibited", returncode=1)
    return True


@contextmanager
def _held_sqlite_preview(tmp_path, *, after_result=False):
    """Hold one real store/worker; never patch global Qt or database behavior."""
    _app()
    source = tmp_path / "held_preview.csv"
    pd.DataFrame({"Line": ["A", "B", "A", "B"], "Station": ["S1", "S1", "S2", "S2"]}).to_csv(source, index=False)
    loaded = load_tabular_analytics_file(source, force_sqlite=True)
    # Four real rows select the async branch, not a 300k-row performance claim.
    object.__setattr__(loaded.sqlite_store, "row_count", 300_000)
    entered, read_allowed, result_held, finish_allowed = (Event() for _ in range(4))
    preview = loaded.sqlite_store.preview_group_rows

    def held_preview(*args, **kwargs):
        entered.set()
        if not read_allowed.wait(5):
            raise RuntimeError("test preview gate was not released")
        return preview(*args, **kwargs)

    dialog = TabularAnalyticsGroupingDialog(dataframe=loaded.dataframe, column_mapping=loaded.column_mapping, sqlite_store=loaded.sqlite_store)
    worker = None
    try:
        dialog.show()
        object.__setattr__(loaded.sqlite_store, "preview_group_rows", held_preview)
        dialog.selector_columns = ["line", "station"]
        dialog._refresh_selectors()
        worker = dialog._selector_preview_threads[0]
        assert _process_events_until(entered.is_set)
        if after_result:
            def hold_emitter(*_args):
                result_held.set()
                finish_allowed.wait(5)

            worker.result_ready.connect(hold_emitter, Qt.ConnectionType.DirectConnection)
            read_allowed.set()
            assert _process_events_until(lambda: result_held.is_set() and dialog.selector_list.count() == 4)
        yield dialog, worker, loaded, read_allowed, finish_allowed
    finally:
        read_allowed.set()
        finish_allowed.set()
        workers = set(dialog._selector_preview_threads)
        if worker is not None:
            workers.add(worker)
        late_join = _join_preview_test_workers(dialog, workers)
        _app().processEvents()
        dialog.hide()
        _dispose_preview_dialog(dialog)
        if worker is not None:
            assert sip.isdeleted(worker)
        cleanup_tabular_load_result(loaded)
        assert not late_join, "test worker missed its acceptance join; safety cleanup completed"


@pytest.mark.parametrize("close_action", ["close", "reject", "accept"])
@pytest.mark.parametrize("after_result", [False, True], ids=["before-read", "result-not-finished"])
def test_async_preview_close_keeps_live_worker_and_database_owned(tmp_path, after_result, close_action) -> None:
    with _held_sqlite_preview(tmp_path, after_result=after_result) as (dialog, worker, loaded, read_allowed, finish_allowed):
        closed = []
        dialog.finished.connect(closed.append)
        heartbeat = []
        assert worker.isRunning()
        result = getattr(dialog, close_action)()
        if close_action == "close":
            assert result is False
        assert dialog.isVisible()
        assert worker in dialog._selector_preview_threads
        assert not dialog._dialog_cleanup_done
        assert Path(loaded.sqlite_store.path).is_file()
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        assert _process_events_until(lambda: heartbeat == [True])
        assert closed == []
        read_allowed.set()
        finish_allowed.set()
        assert _process_events_until(lambda: bool(closed))
        assert not dialog._selector_preview_threads
        assert dialog._dialog_cleanup_done
        assert Path(loaded.sqlite_store.path).is_file()


def test_async_preview_disposes_its_progress_objects_after_completion(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, _worker, _loaded, read_allowed, _finish_allowed):
        progress = dialog._selector_preview_loading_dialog
        movie = dialog._selector_preview_loading_gif
        read_allowed.set()
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(progress)
        assert sip.isdeleted(movie)


def test_d2_typing_round_trip_preserves_applied_async_preview_and_assignment(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, _worker, _loaded, read_allowed, _finish_allowed):
        dialog.selector_search.setText("line=A")
        dialog.selector_search.returnPressed.emit()
        request = dialog._selector_preview_request_id
        dialog.selector_search.setText("line=Ax")
        dialog.selector_search.setText("line=A")
        dialog.selector_search.returnPressed.emit()
        read_allowed.set()
        assert _process_events_until(lambda: (
            dialog._selector_preview_rendered_request_id == request
            and not dialog._selector_preview_threads
        ))
        assert dialog.selector_list.count() == 2, "typing discarded the applied predicate's preview"
        assert dialog._selector_preview_request_id == request
        assert dialog._selector_preview_loading_dialog is None, "dropped request left the duck open"
        dialog.assign_filtered_rows(initial_group_name="A only")
        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [1, 3]
        assert materialized["GROUP"].tolist() == ["A only", "A only"]
        # Let the assignment-triggered preview complete before fixture cleanup.
        assert _process_events_until(lambda: not dialog._selector_preview_threads)


def test_d2_superseded_preview_closes_dialog_and_unchanged_enter_retries(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, _worker, _loaded, read_allowed, _finish_allowed):
        progress = dialog._selector_preview_loading_dialog
        dialog._invalidate_sqlite_selector_preview()
        read_allowed.set()
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        assert dialog._selector_preview_loading_dialog is None, "superseded request kept its loading dialog"
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(progress)
        dialog._apply_selector_filter()
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        assert dialog.selector_list.count() == 4, "no-op Enter did not restore the missing list"


def test_async_preview_result_cannot_replace_new_invalid_filter(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, _worker, _loaded, read_allowed, _finish_allowed):
        _apply_selector_search(dialog, "MissingColumn=bad")
        assert dialog.selector_list.count() == 0
        assert dialog.selector_preview_label.text().startswith("Invalid filter:")
        read_allowed.set()
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        assert dialog.selector_list.count() == 0
        assert dialog._selector_total_rows == 0
        assert dialog.selector_preview_label.text().startswith("Invalid filter:")


def test_async_preview_queued_result_is_ignored_after_filter_invalidation(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, worker, loaded, read_allowed, _finish_allowed):
        queued = Event()
        worker.result_ready.connect(lambda *_args: queued.set(), Qt.ConnectionType.DirectConnection)
        read_allowed.set()
        # Hold the GUI delivery until the real producer has queued its result.
        assert queued.wait(1.5)
        _apply_selector_search(dialog, "MissingColumn=bad")
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        assert dialog.selector_list.count() == 0
        assert dialog._selector_total_rows == 0
        assert dialog.selector_preview_label.text().startswith("Invalid filter:")
        assert loaded.sqlite_store.row_ids_for_group_keys(("line", "station"), {("A", "S1")}) == [1]


def test_async_preview_completion_handler_does_not_release_live_worker(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, worker, _loaded, _read_allowed, _finish_allowed):
        # Invoke the GUI completion handler while the real worker is held;
        # do not synthesize Qt's private QThread.finished signal.
        dialog._on_sqlite_selector_preview_stopped()
        _app().processEvents()
        assert worker.isRunning()
        assert worker in dialog._selector_preview_threads
        assert not sip.isdeleted(worker)


def test_async_preview_reaper_waits_for_each_workers_queued_signal(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, worker, _loaded, read_allowed, _finish_allowed):
        request = dialog._selector_preview_request_id
        read_allowed.set()
        assert worker.wait(1500)

        # Model a reaper call caused by an older worker while the GUI still
        # has this worker's result and finished notifications queued.
        dialog._on_sqlite_selector_preview_stopped()
        assert worker in dialog._selector_preview_threads
        assert _process_events_until(
            lambda: dialog._selector_preview_rendered_request_id == request
            and not dialog._selector_preview_threads
        )
        assert dialog.selector_list.count() == 4


@pytest.mark.parametrize("close_action", ["close", "reject"])
@pytest.mark.parametrize("discard", [False, True])
def test_async_preview_dirty_close_confirms_once_without_starting_new_work(tmp_path, close_action, discard) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, worker, _loaded, read_allowed, _finish_allowed):
        dialog._temp_group_assignments[1] = ("Draft", "#123456")
        assert dialog._is_grouping_dirty()
        confirmations = []

        def confirm(**_kwargs):
            confirmations.append(True)
            return discard

        dialog._confirm_discard = confirm
        getattr(dialog, close_action)()
        assert confirmations == [True]
        assert dialog._selector_preview_threads == [worker]
        if not discard:
            assert dialog._is_grouping_dirty()
            assert dialog._selector_preview_close_action is None
        read_allowed.set()
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        assert confirmations == [True]
        assert dialog.isVisible() is (not discard)


def test_preview_fixture_late_join_still_fails_after_safe_disposal(tmp_path) -> None:
    dialog = worker = loaded = real_wait = None
    try:
        with pytest.raises(AssertionError, match="join"):
            with _held_sqlite_preview(tmp_path) as (dialog, worker, loaded, _read_allowed, _finish_allowed):
                real_wait = worker.wait
                acceptance_missed = False

                def miss_acceptance_once(timeout):
                    nonlocal acceptance_missed
                    if timeout == 1500 and not acceptance_missed:
                        acceptance_missed = True
                        return False
                    return real_wait(timeout)

                # Per-instance negative control for failed acceptance cleanup;
                # the real QThread and all subsequent joins remain untouched.
                worker.wait = miss_acceptance_once
        assert sip.isdeleted(dialog)
        assert sip.isdeleted(worker)
        assert not Path(loaded.sqlite_store.path).exists()
    finally:
        if worker is not None and not sip.isdeleted(worker):
            assert real_wait(1500)
        if dialog is not None and not sip.isdeleted(dialog):
            dialog.hide()
            _dispose_preview_dialog(dialog)
        if loaded is not None:
            cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("stale", [False, True])
def test_async_preview_error_delivery_respects_current_request(tmp_path, stale) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, worker, loaded, read_allowed, _finish_allowed):
        # The already-held real store call remains intact; errors are emitted by
        # its actual worker when the owned connection target no longer exists.
        original_path = loaded.sqlite_store.path
        object.__setattr__(loaded.sqlite_store, "path", str(tmp_path / "missing-parent" / "preview.sqlite"))
        queued = Event()
        worker.error_occurred.connect(lambda *_args: queued.set(), Qt.ConnectionType.DirectConnection)
        try:
            read_allowed.set()
            assert queued.wait(1.5)
        finally:
            object.__setattr__(loaded.sqlite_store, "path", original_path)
        if stale:
            _apply_selector_search(dialog, "MissingColumn=bad")
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        expected = "Invalid filter:" if stale else "Could not load groups:"
        assert dialog.selector_preview_label.text().startswith(expected)
        assert dialog.selector_list.count() == 0


def test_async_preview_cancel_ignores_late_result_and_reopens_cleanly(tmp_path) -> None:
    with _held_sqlite_preview(tmp_path) as (dialog, worker, _loaded, read_allowed, _finish_allowed):
        dialog._cancel_sqlite_selector_preview()
        assert worker in dialog._selector_preview_threads
        read_allowed.set()
        assert _process_events_until(lambda: not dialog._selector_preview_threads)
        assert dialog.selector_list.count() == 0
        assert dialog.selector_preview_label.text() == "Group preview canceled."
        for _ in range(2):
            dialog.close()
            assert dialog._dialog_cleanup_done
            dialog.show()
            assert _process_events_until(lambda: dialog.selector_list.count() == 4 and not dialog._selector_preview_threads)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            assert dialog._selector_preview_loading_dialog is None
            assert not dialog.findChildren(grouping_dialog_module._SqliteSelectorPreviewThread)


@pytest.mark.parametrize("columns", [("line",), ("line", "station")])
def test_sqlite_grouping_preview_with_actual_async_threshold_rows(tmp_path, columns) -> None:
    _app()
    source = tmp_path / "real_async_preview.csv"
    row_count = grouping_dialog_module._ASYNC_SQLITE_SELECTOR_PREVIEW_ROWS
    with source.open("w") as stream:
        stream.write("Line,Station\n")
        for index in range(row_count):
            stream.write(f"{'A' if index % 2 == 0 else 'B'},S{index % 4}\n")
    loaded = load_tabular_analytics_file(source, force_sqlite=True)
    dialog = TabularAnalyticsGroupingDialog(dataframe=loaded.dataframe, column_mapping=loaded.column_mapping, sqlite_store=loaded.sqlite_store)
    try:
        assert loaded.sqlite_store.row_count == row_count
        # Keep this as an actual threshold-size async read and native lifecycle
        # check, without treating cold expression-index DDL as a 1500 ms UI
        # performance contract. The held-worker cases above exercise ownership
        # while preview_group_rows performs its ordinary cold setup.
        loaded.sqlite_store._ensure_grouping_column_indexes(columns)
        dialog.selector_columns = list(columns)
        dialog._refresh_selectors()
        assert dialog._selector_preview_threads
        expected = [("A",), ("B",)] if len(columns) == 1 else [
            ("A", "S0"), ("A", "S2"), ("B", "S1"), ("B", "S3"),
        ]
        assert _process_events_until(lambda: dialog.selector_list.count() == len(expected) and not dialog._selector_preview_threads)
        assert [dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole) for index in range(len(expected))] == expected
        row_ids = loaded.sqlite_store.row_ids_for_group_keys(("line", "station"), {("A", "S0")})
        assert row_ids == list(range(1, row_count + 1, 4))
    finally:
        _dispose_preview_dialog(dialog)
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("columns", [("line",), ("line", "station")])
def test_review_f1_native_final_state_is_literal_at_150k(tmp_path, columns):
    import json

    _app()
    source = tmp_path / "native_state.csv"
    with source.open("w") as stream:
        stream.write("Line,Station\n")
        for index in range(150_000):
            stream.write(f"{'A' if index % 2 == 0 else 'B'},S{index % 4}\n")
    loaded = load_tabular_analytics_file(source, force_sqlite=True)
    dialog = TabularAnalyticsGroupingDialog(dataframe=loaded.dataframe, sqlite_store=loaded.sqlite_store)
    try:
        assert loaded.sqlite_store.row_count == 150_000
        loaded.sqlite_store._ensure_grouping_column_indexes(columns)
        expected = [("A",), ("B",)] if len(columns) == 1 else [
            ("A", "S0"), ("A", "S2"), ("B", "S1"), ("B", "S3"),
        ]
        dialog.selector_columns = list(columns)
        dialog.selected_selector_keys = {expected[0], ("hidden",)}
        dialog._refresh_selectors()
        assert _process_events_until(lambda: dialog.selector_list.count() == len(expected) and not dialog._selector_preview_threads)
        items = [dialog.selector_list.item(index) for index in range(len(expected))]
        assert [item.data(Qt.ItemDataRole.UserRole) for item in items] == expected
        assert [item.isSelected() for item in items] == [True] + [False] * (len(expected) - 1)
        assert dialog.selected_selector_keys == {expected[0], ("hidden",)}
        assert dialog._selector_total_rows == len(expected)
        assert dialog.selector_list.signalsBlocked() is False
        state = {"items": [(item.text(), item.data(Qt.ItemDataRole.UserRole), item.isSelected(),
                            item.background().color().name()) for item in items],
                 "selected": sorted(dialog.selected_selector_keys), "total": dialog._selector_total_rows,
                 "label": dialog.selector_preview_label.text(), "page": dialog.selector_page_label.text()}
        output = os.environ.get("METROLIZA_T22_OUTPUT")
        if output:
            Path(output, f"native-state-{len(columns)}.json").write_text(json.dumps(state, sort_keys=True))
    finally:
        _dispose_preview_dialog(dialog)
        cleanup_tabular_load_result(loaded)


@pytest.mark.parametrize("raises", [False, True])
def test_review_f1_selector_metaclass_equality_is_never_invoked(raises, monkeypatch):
    _app()
    calls = []

    class Meta(type):
        def __eq__(cls, other):
            calls.append(other)
            if raises:
                raise RuntimeError("unexpected metaclass equality")
            return False

    class RowIds(list, metaclass=Meta):
        pass

    class Index:
        def row_ids_by_key(self, keys):
            return {("A",): RowIds([1, 2])}

    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame({"REPORT_ID": [1, 2], "line": ["A", "A"]}))
    try:
        dialog.selector_columns = ["line"]
        monkeypatch.setattr(dialog, "_current_selector_index", lambda: Index())
        colors, mixed = dialog._selector_color_map([{"key": ("A",)}])
        assert calls == []
        assert colors == {("A",): dialog._normalized_group_color(dialog.default_group_color)}
        assert mixed == set()
    finally:
        dialog.close()


def test_grouping_parent_is_updated_only_after_use_grouping() -> None:
    _app()
    parent = _GroupingParent()
    dialog = TabularAnalyticsGroupingDialog(
        parent,
        dataframe=pd.DataFrame(
            {
                "source_row_number": [1, 2, 3],
                "tracecode": ["TC-001", "TC-002", "TC-003"],
                "length_mm": [1.0, 2.0, 3.0],
            }
        ),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _select_selector_rows(dialog, 0, 2)
        dialog.create_group(initial_group_name="Fixture A")

        assert parent.grouping_frames == []
        assert parent.grouping_applied == []
        assert dialog.df.empty
        assert _temporary_groups(dialog) == {1: "Fixture A", 2: "Fixture A"}

        dialog.use_grouping()

        assert parent.grouping_applied == [True]
        materialized = parent.grouping_frames[0]
        assert materialized["GROUP"].tolist() == ["Fixture A", "Fixture A", "POPULATION"]
        assert dialog.df is materialized
    finally:
        dialog.close()
        parent.close()


def test_sqlite_use_grouping_materializes_sparse_temp_assignments(tmp_path) -> None:
    _app()
    input_file = tmp_path / "sqlite_use_grouping.csv"
    pd.DataFrame(
        {
            "Line": ["A", "B", "A"],
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
            "Length mm": [10.0, 10.1, 10.2],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    parent = _GroupingParent()
    dialog = TabularAnalyticsGroupingDialog(
        parent,
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        dialog.selector_columns = ["line"]
        dialog._selector_index = None
        dialog._refresh_all()
        a_item = _item_for_data(dialog.selector_list, ("A",))
        dialog.selector_list.setCurrentItem(a_item)
        a_item.setSelected(True)
        dialog._store_current_selection()
        dialog.create_group(initial_group_name="Line A")

        assert parent.grouping_frames == []
        assert dialog.df.empty
        assert _temporary_groups(dialog) == {}
        assert [operation.kind for operation in dialog._sqlite_assignment_operations] == ["scope"]
        assert dialog._sqlite_assignment_operations[0].scope is not None
        assert dialog._sqlite_assignment_operations[0].scope.selected_group_keys == (("A",),)

        dialog.use_grouping()

        materialized = parent.grouping_frames[0]
        assert parent.grouping_applied == [True]
        assert materialized["REPORT_ID"].tolist() == [1, 3]
        assert materialized["GROUP"].tolist() == ["Line A", "Line A"]
    finally:
        dialog.close()
        parent.close()
        cleanup_tabular_load_result(loaded)


def test_clear_grouping_discards_temporary_assignments_without_materializing() -> None:
    _app()
    parent = _GroupingParent()
    dialog = TabularAnalyticsGroupingDialog(
        parent,
        dataframe=pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "tracecode": ["TC-001", "TC-002"],
            }
        ),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _select_selector_rows(dialog, 0, 1)
        dialog.create_group(initial_group_name="Fixture A")

        dialog.dont_use_grouping()

        assert dialog._temp_group_assignments == {}
        assert dialog.df.empty
        assert parent.grouping_frames == [None]
        assert parent.grouping_applied == [False]
    finally:
        dialog.close()
        parent.close()


def test_sqlite_source_filters_do_not_narrow_group_counts(tmp_path) -> None:
    _app()
    input_file = tmp_path / "filtered_group_counts.csv"
    pd.DataFrame(
        {
            "Line": ["A", "B", "A", "B"],
            "Station": ["S1", "S1", "S2", "S2"],
            "Length mm": [10.0, 10.2, 10.4, 10.6],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    existing_grouping = pd.DataFrame(
        {
            "REPORT_ID": [2, 4],
            "GROUP": ["Line B", "Line B"],
        }
    )

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        grouping_dataframe=existing_grouping,
        sqlite_store=loaded.sqlite_store,
        column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
    )
    try:
        group_labels = {
            dialog.groups_list.item(index).text()
            for index in range(dialog.groups_list.count())
        }

        assert group_labels == {"POPULATION (n=2)", "Line B [1] (n=2)"}
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_sqlite_assign_filtered_rows_combines_parent_and_search_expression(tmp_path) -> None:
    _app()
    input_file = tmp_path / "sqlite_scope_assign.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "B", "B"],
            "Supplier": ["SUPPLIER", "SUPPLIER", "OTHER", "SUPPLIER"],
            "TimeStamp": ["2026-04-30", "2026-05-02", "2026-05-03", "2026-05-04"],
            "Value": [1, 2, 1, 2],
            "Value2": [0, 2, 2, 3],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
        column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
    )
    try:
        _apply_selector_search(dialog, "Supplier=SUPPLIER AND TimeStamp>2026-05-01 AND Value2>1")

        assert dialog.assign_filtered_rows_button.isEnabled() is True
        assert dialog.selector_preview_label.text() == "Add a grouping column to preview row groups."

        dialog.assign_filtered_rows(initial_group_name="Scoped")
        assert dialog.df.empty
        assert _temporary_groups(dialog) == {}
        assert [operation.kind for operation in dialog._sqlite_assignment_operations] == ["scope"]
        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [2]
        assert materialized["GROUP"].tolist() == ["Scoped"]
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_sqlite_search_expression_filters_preview_and_assigns_all_matching_rows(
    tmp_path,
) -> None:
    _app()
    input_file = tmp_path / "sqlite_expression_selector.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "B", "A", "A"],
            "Supplier": ["SUPPLIER", "SUPPLIER", "SUPPLIER", "OTHER", "SUPPLIER"],
            "Part": ["body1", "body-side", "body-other", "cap", "bolt"],
            "Value2": [0, 1, 4, 3, 1],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
        column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "(Part=body* AND Supplier=SUPPLIER) OR Value2>2")

        assert dialog.selector_page_label.text() == "Page 1 of 1"
        assert dialog.selector_preview_label.text() == "Showing 3 matching group(s)."
        assert [
            dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(dialog.selector_list.count())
        ] == [("TC-001",), ("TC-002",), ("TC-004",)]

        dialog.assign_filtered_rows(initial_group_name="Expression")

        assert _temporary_groups(dialog) == {}
        assert [operation.kind for operation in dialog._sqlite_assignment_operations] == ["scope"]
        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [1, 2, 4]
        assert materialized["GROUP"].tolist() == ["Expression", "Expression", "Expression"]
        assert dialog.selected_selector_keys == set()
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_sqlite_search_membership_expression_filters_preview_and_assigns_rows(
    tmp_path,
) -> None:
    _app()
    input_file = tmp_path / "sqlite_membership_selector.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "B", "A"],
            "Supplier": ["SUPPLIER", "SUPPLIER", "OTHER", "SUPPLIER"],
            "Part": ["body1", "body-side", "cap", "bolt"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
        column_filters=(TabularColumnFilter("line", selected_values=("A",)),),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "Part IN (body*, cap) AND Supplier IN (SUPPLIER)")

        assert [
            dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(dialog.selector_list.count())
        ] == [("TC-001",), ("TC-002",)]

        dialog.assign_filtered_rows(initial_group_name="Membership")
        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [1, 2]
        assert materialized["GROUP"].tolist() == ["Membership", "Membership"]
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_sqlite_assign_filtered_rows_defers_row_id_expansion_until_materialization(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "sqlite_deferred_scope_assign.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "B", "A"],
            "TraceCode": ["MATCH-001", "MATCH-002", "OTHER-003", "MATCH-004"],
            "Length mm": [10.0, 10.1, 10.2, 10.3],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert loaded.sqlite_store is not None

    def fail_row_id_expansion(*_args, **_kwargs):
        raise AssertionError("assign-all should not eagerly fetch every matching row id")

    store_type = type(loaded.sqlite_store)
    monkeypatch.setattr(store_type, "row_ids", fail_row_id_expansion)
    monkeypatch.setattr(store_type, "row_ids_for_group_search", fail_row_id_expansion)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "MATCH")

        dialog.assign_filtered_rows(initial_group_name="Matches")

        assert _temporary_groups(dialog) == {}
        assert [operation.kind for operation in dialog._sqlite_assignment_operations] == ["scope"]
        group_labels = {
            dialog.groups_list.item(index).text()
            for index in range(dialog.groups_list.count())
        }
        assert group_labels == {"POPULATION (n=1)", "Matches [1] (n=3)"}

        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [1, 2, 4]
        assert materialized["GROUP"].tolist() == ["Matches", "Matches", "Matches"]
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_sqlite_create_group_defers_selected_key_row_id_expansion_until_materialization(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "sqlite_deferred_selected_key_assign.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "B", "A"],
            "Station": ["S1", "S2", "S1", "S3"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
            "Length mm": [10.0, 10.1, 10.2, 10.3],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert loaded.sqlite_store is not None

    def fail_row_id_expansion(*_args, **_kwargs):
        raise AssertionError("selected-key assignment should not eagerly fetch row ids")

    store_type = type(loaded.sqlite_store)
    monkeypatch.setattr(store_type, "row_ids_for_group_keys", fail_row_id_expansion)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        dialog.selector_columns = ["line"]
        dialog._selector_index = None
        dialog._refresh_all()
        a_item = _item_for_data(dialog.selector_list, ("A",))
        dialog.selector_list.setCurrentItem(a_item)
        a_item.setSelected(True)
        dialog._store_current_selection()

        dialog.create_group(initial_group_name="Line A")

        assert _temporary_groups(dialog) == {}
        assert len(dialog._sqlite_assignment_operations) == 1
        operation = dialog._sqlite_assignment_operations[0]
        assert operation.kind == "scope"
        assert operation.group_name == "Line A"
        assert operation.scope is not None
        assert operation.scope.selector_columns == ("line",)
        assert operation.scope.selected_group_keys == (("A",),)
        assert operation.scope.search_text == ""

        group_item = _item_for_data(dialog.groups_list, "Line A")
        assert _background_hex(group_item) == operation.color.upper()
        assert dialog.group_members_list.count() == 3
        assert [
            dialog.group_members_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(dialog.group_members_list.count())
        ] == [1, 2, 4]

        service_assignments = dialog._sqlite_grouping_assignment_store().assignments(
            tuple(dialog._sqlite_assignment_operations),
            default_group=dialog.default_group,
        )
        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [1, 2, 4]
        assert materialized["GROUP"].tolist() == ["Line A", "Line A", "Line A"]
        assert materialized["GROUP_COLOR"].tolist() == [operation.color] * 3
        assert list(
            zip(
                materialized["REPORT_ID"],
                materialized["GROUP"],
                materialized["GROUP_COLOR"],
                strict=True,
            )
        ) == [
            (assignment.row_id, assignment.group_name, assignment.color)
            for assignment in service_assignments
        ]
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_sqlite_group_refresh_reuses_effective_assignment_table(
    tmp_path,
    monkeypatch,
) -> None:
    _app()
    input_file = tmp_path / "sqlite_assignment_cache.csv"
    pd.DataFrame(
        {
            "Line": ["A", "A", "A", "B", "B"],
            "Station": ["S1", "S2", "S3", "S1", "S2"],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)
    assert loaded.sqlite_store is not None

    monkeypatch.setattr(grouping_dialog_module, "_GROUP_MEMBER_PREVIEW_LIMIT", 2)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        replay_count = 0
        assignment_store = dialog._sqlite_grouping_assignment_store()
        original_apply_scope = assignment_store._apply_scope_command

        def apply_scope_spy(*args, **kwargs):
            nonlocal replay_count
            replay_count += 1
            return original_apply_scope(*args, **kwargs)

        monkeypatch.setattr(assignment_store, "_apply_scope_command", apply_scope_spy)

        dialog.selector_columns = ["line"]
        dialog._selector_index = None
        dialog._refresh_all()
        a_item = _item_for_data(dialog.selector_list, ("A",))
        dialog.selector_list.setCurrentItem(a_item)
        a_item.setSelected(True)
        dialog._store_current_selection()

        dialog.create_group(initial_group_name="Line A")

        assert replay_count == 1
        group_labels = {
            dialog.groups_list.item(index).text()
            for index in range(dialog.groups_list.count())
        }
        assert group_labels == {"POPULATION (n=2)", "Line A [1] (n=3)"}
        assert dialog.group_members_list.count() == 3
        assert dialog.group_members_list.item(2).text() == "Showing first 2 of 3 row(s)."

        dialog._refresh_groups(preferred_group="Line A")
        dialog._populate_group_members()
        dialog._materialize_grouping_dataframe()

        assert replay_count == 1

        b_item = _item_for_data(dialog.selector_list, ("B",))
        dialog.selector_list.setCurrentItem(b_item)
        b_item.setSelected(True)
        dialog._store_current_selection()
        dialog.create_group(initial_group_name="Line B")

        assert len(dialog._sqlite_assignment_operations) == 2
        assert replay_count == 2

        dialog._sqlite_assignment_operations.clear()
        dialog._refresh_groups()

        cleared_group_labels = {
            dialog.groups_list.item(index).text()
            for index in range(dialog.groups_list.count())
        }
        assert cleared_group_labels == {"POPULATION (n=5)"}
        assert replay_count == 2
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_delete_and_backspace_remove_focused_selected_grouping_column() -> None:
    app = _app()
    dialog = TabularAnalyticsGroupingDialog(
        dataframe=pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "tracecode": ["TC-001", "TC-002"],
                "cavity": ["C1", "C2"],
            }
        )
    )
    try:
        dialog.selector_columns = ["tracecode", "cavity"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.show()
        app.processEvents()

        selected_item = _item_for_data(dialog.selected_columns_list, "tracecode")
        dialog.selected_columns_list.setCurrentItem(selected_item)
        dialog.selected_columns_list.setFocus()
        app.processEvents()

        delete_event = _FakeKeyEvent(Qt.Key.Key_Delete)
        dialog.keyPressEvent(delete_event)

        assert delete_event.accepted is True
        assert dialog.selector_columns == ["cavity"]

        selected_item = _item_for_data(dialog.selected_columns_list, "cavity")
        dialog.selected_columns_list.setCurrentItem(selected_item)
        dialog.selected_columns_list.setFocus()
        app.processEvents()

        backspace_event = _FakeKeyEvent(Qt.Key.Key_Backspace)
        dialog.keyPressEvent(backspace_event)

        assert backspace_event.accepted is True
        assert dialog.selector_columns == []
    finally:
        dialog.close()


def test_matching_rows_pane_removes_bulk_buttons_and_keeps_compact_pagination_row() -> None:
    from tests.qt_key_input import activate_for_key

    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 1003)),
            "tracecode": [f"TC-{index:04d}" for index in range(1002)],
            "length_mm": [float(index) for index in range(1002)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        button_texts = {plain_text(button.text()) for button in dialog.findChildren(QPushButton)}
        assert not hasattr(dialog, "select_visible_button")
        assert not hasattr(dialog, "select_all_matching_button")
        assert not hasattr(dialog, "clear_matching_button")
        assert {"Select visible", "Select all matching", "Clear matching"}.isdisjoint(button_texts)
        label_texts = {label.text() for label in dialog.findChildren(QLabel)}
        assert "Grouping columns" not in label_texts
        assert "Grouping-scope filters" not in label_texts
        assert "Match" not in label_texts
        assert button_texts.isdisjoint({"Assign filtered rows...", "Assign to group..."})
        assert "Assign all filtered rows... [Ctrl+R]" in button_texts
        assert "Assign selected row values... [Ctrl+G]" in button_texts

        footer_layout = dialog.layout().itemAt(dialog.layout().count() - 1).layout()
        assign_all_index = footer_layout.indexOf(dialog.assign_filtered_rows_button)
        assign_selected_index = footer_layout.indexOf(dialog.create_group_button)
        assert -1 not in (assign_all_index, assign_selected_index)
        assert assign_all_index < assign_selected_index

        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.show()
        app.processEvents()
        app.processEvents()

        navigation = (dialog.first_page_button, dialog.previous_page_button,
                      dialog.next_page_button, dialog.last_page_button)
        page_entry = (dialog.selector_page_label, dialog.page_jump_input, dialog.jump_page_button)
        assert all(widget.isVisible() for widget in (*navigation, *page_entry))
        for row in (navigation, page_entry):
            rects = [widget.geometry() for widget in row]
            assert all(rect.width() > 0 and rect.height() > 0 for rect in rects)
            assert all(first.right() < second.left() for first, second in zip(rects, rects[1:]))
            assert max(rect.top() for rect in rects) <= min(rect.bottom() for rect in rects)
        assert dialog.selector_list.geometry().bottom() < min(widget.y() for widget in navigation)
        assert max(widget.geometry().bottom() for widget in navigation) < min(widget.y() for widget in page_entry)

        assert dialog.selector_page_label.text() == "Page 1 of 2"
        assert dialog.selector_preview_label.text() == (
            "Showing 1-1000 of 1002; Assign all filtered rows skips paging."
        )
        assert dialog.previous_page_button.isEnabled() is False
        assert dialog.next_page_button.isEnabled() is True

        # Tab follows visible enabled navigation, then page entry; the status label is skipped.
        for start, following in ((dialog.next_page_button, (dialog.last_page_button,
                                   dialog.page_jump_input, dialog.jump_page_button)),
                                 (dialog.first_page_button, (dialog.previous_page_button,
                                   dialog.page_jump_input, dialog.jump_page_button))):
            if start is dialog.first_page_button:
                dialog.next_page_button.click()
                assert dialog.selector_page_label.text() == "Page 2 of 2"
                assert dialog.previous_page_button.isEnabled() is True
                assert dialog.next_page_button.isEnabled() is False
            activate_for_key(app, start)
            app.processEvents()
            assert app.focusWidget() is start
            for expected in following:
                QTest.keyClick(app.focusWidget(), Qt.Key.Key_Tab)
                app.processEvents()
                assert app.focusWidget() is expected
        dialog.previous_page_button.click()
        assert dialog.selector_page_label.text() == "Page 1 of 2"
    finally:
        dialog.close()


def test_matching_rows_paging_controls_stay_below_selector_list_at_constrained_height() -> None:
    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 1003)),
            "tracecode": [f"TC-{index:04d}" for index in range(1002)],
            "length_mm": [float(index) for index in range(1002)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.resize(dialog.width(), 520)
        dialog.show()
        app.processEvents()
        app.processEvents()

        selector_rect = dialog.selector_list.geometry()
        paging_rects = [
            widget.geometry()
            for widget in (
                dialog.previous_page_button,
                dialog.selector_page_label,
                dialog.next_page_button,
            )
        ]

        assert all(widget.isVisible() for widget in (
            dialog.previous_page_button,
            dialog.selector_page_label,
            dialog.next_page_button,
        ))
        assert all(rect.height() > 0 and rect.width() > 0 for rect in paging_rects)
        assert all(selector_rect.intersected(rect).isEmpty() for rect in paging_rects)
        assert all(selector_rect.bottom() < rect.top() for rect in paging_rects)
    finally:
        dialog.close()


def test_selector_pages_high_cardinality_groups_and_keeps_selection_across_pages() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 2506)),
            "tracecode": [f"TC-{index:04d}" for index in range(2505)],
            "length_mm": [float(index) for index in range(2505)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        assert dialog.selector_list.count() == 1000
        assert dialog.selector_page_label.text() == "Page 1 of 3"
        dialog.next_selector_page()

        assert dialog.selector_page_label.text() == "Page 2 of 3"
        assert dialog.selector_list.item(0).data(Qt.ItemDataRole.UserRole) == ("TC-1000",)
        _select_selector_rows(dialog, 0, 2)

        assert ("TC-1000",) in dialog.selected_selector_keys
        assert ("TC-1001",) in dialog.selected_selector_keys
        dialog.previous_selector_page()
        assert ("TC-1000",) in dialog.selected_selector_keys
        dialog.next_selector_page()
        assert dialog.selector_list.item(0).isSelected() is True
        assert dialog.selector_list.item(1).isSelected() is True
    finally:
        dialog.close()


def test_assign_all_filtered_rows_uses_plain_search_across_pages() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 2506)),
            "tracecode": [
                f"MATCH-{index:04d}" if index < 1500 else f"OTHER-{index:04d}"
                for index in range(2505)
            ],
            "length_mm": [float(index) for index in range(2505)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        _apply_selector_search(dialog, "MATCH")

        assert dialog.selector_page_label.text() == "Page 1 of 2"
        assert dialog.selector_list.item(0).data(Qt.ItemDataRole.UserRole) == ("MATCH-0000",)
        assert dialog.assign_filtered_rows_button.isEnabled() is True

        dialog.assign_filtered_rows(initial_group_name="Matched values")

        grouped = [
            row_id
            for row_id, group_name in sorted(_temporary_groups(dialog).items())
            if group_name == "Matched values"
        ]
        assert grouped == list(range(1, 1501))
        assert dialog.selector_page_label.text() == "Page 1 of 2"
        assert dialog.selected_selector_keys == set()
    finally:
        dialog.close()


def test_selector_search_waits_for_explicit_apply() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["MATCH-1", "OTHER-1", "MATCH-2"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        dialog.selector_search.setText("MATCH")

        assert dialog.selector_list.count() == 3
        assert dialog.selector_preview_label.text() == "Showing 3 matching group(s)."

        dialog._apply_selector_filter()

        assert dialog.selector_list.count() == 2
        assert [
            dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(dialog.selector_list.count())
        ] == [("MATCH-1",), ("MATCH-2",)]
    finally:
        dialog.close()


def test_selector_filter_does_not_clear_temporary_assignments() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["MATCH-1", "OTHER-1", "MATCH-2"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _select_selector_rows(dialog, 0, 1)
        dialog.create_group(initial_group_name="Matched")

        _apply_selector_search(dialog, "OTHER")

        assert _temporary_groups(dialog) == {1: "Matched"}
        assert dialog.selector_list.count() == 1
        assert dialog.selector_list.item(0).data(Qt.ItemDataRole.UserRole) == ("OTHER-1",)
    finally:
        dialog.close()


def test_enter_in_selector_search_applies_empty_filter_without_group_shortcut() -> None:
    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["MATCH-1", "OTHER-1", "MATCH-2"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "MATCH")
        assert dialog.selector_list.count() == 2

        dialog.show()
        app.processEvents()
        dialog.selector_search.setText("")
        dialog.selector_search.setFocus()
        app.processEvents()

        enter_event = _FakeKeyEvent(Qt.Key.Key_Return)
        dialog.keyPressEvent(enter_event)

        assert enter_event.accepted is True
        assert dialog._applied_selector_filter_text == ""
        assert dialog.selector_list.count() == 3
        assert dialog._temp_group_assignments == {}
    finally:
        dialog.close()


def test_selection_change_does_not_recount_matching_rows(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        monkeypatch.setattr(
            dialog,
            "_current_selector_index",
            lambda: (_ for _ in ()).throw(AssertionError("selection should not recount")),
        )
        dialog.selector_list.item(0).setSelected(True)
        dialog._store_current_selection()

        assert dialog.selected_selector_keys == {("TC-001",)}
        assert dialog.selector_status_label.text() == "tracecode: 1 selected group(s)"
    finally:
        dialog.close()


def test_selector_navigation_supports_first_last_and_page_jump() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 2506)),
            "tracecode": [f"TC-{index:04d}" for index in range(2505)],
            "length_mm": [float(index) for index in range(2505)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        assert dialog.selector_page_label.text() == "Page 1 of 3"
        dialog.last_selector_page()
        assert dialog.selector_page_label.text() == "Page 3 of 3"
        assert dialog.next_page_button.isEnabled() is False
        dialog.first_selector_page()
        assert dialog.selector_page_label.text() == "Page 1 of 3"
        assert dialog.previous_page_button.isEnabled() is False

        dialog.page_jump_input.setText("2")
        dialog.jump_selector_page()
        assert dialog.selector_page_label.text() == "Page 2 of 3"

        dialog.page_jump_input.setText("99")
        dialog.jump_selector_page()
        assert dialog.selector_page_label.text() == "Page 3 of 3"
    finally:
        dialog.close()


def test_standard_selection_can_group_rows_on_later_page() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 1501)),
            "tracecode": [f"TC-{index:04d}" for index in range(1500)],
            "length_mm": [float(index) for index in range(1500)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.next_selector_page()

        _select_selector_rows(dialog, 0, dialog.selector_list.count())

        assert len(dialog.selected_selector_keys) == 500
        assert dialog._row_ids_for_selected_keys() == list(range(1001, 1501))
    finally:
        dialog.close()


def test_create_group_uses_selected_keys_from_paged_selector() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 1501)),
            "tracecode": [f"TC-{index:04d}" for index in range(1500)],
            "length_mm": [float(index) for index in range(1500)],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.next_selector_page()
        _select_selector_rows(dialog, 0, dialog.selector_list.count())

        dialog.create_group(initial_group_name="Paged group")

        grouped = [
            row_id
            for row_id, group_name in sorted(_temporary_groups(dialog).items())
            if group_name == "Paged group"
        ]
        assert grouped == list(range(1001, 1501))
        assert dialog.groups_list.currentItem().data(Qt.ItemDataRole.UserRole) == "Paged group"
    finally:
        dialog.close()


def test_search_expression_filters_preview_and_assign_all_rows() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3, 4, 5],
            "tracecode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
            "value": [1, 1, 2, "x", None],
            "value2": [0, 2, 2, "x", 0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "value=1 AND value2>1")

        assert dialog.selector_list.count() == 1
        assert dialog.selector_list.item(0).data(Qt.ItemDataRole.UserRole) == ("TC-002",)
        assert dialog.selector_preview_label.text() == "Showing 1 matching group(s)."
        assert dialog.assign_filtered_rows_button.isEnabled() is True

        dialog.assign_filtered_rows(initial_group_name="Expression")
        assert _temporary_groups(dialog) == {2: "Expression"}
    finally:
        dialog.close()


def test_search_membership_expression_filters_preview_and_assign_all_rows() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3, 4, 5],
            "tracecode": ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"],
            "part": ["body1", "cap", "body-side", "nut", "gear"],
            "value2": [0, 2, 3, "x", 0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "part IN (body*, cap)")

        assert [
            dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(dialog.selector_list.count())
        ] == [("TC-001",), ("TC-002",), ("TC-003",)]

        dialog.assign_filtered_rows(initial_group_name="Membership")
        assert _temporary_groups(dialog) == {1: "Membership", 2: "Membership", 3: "Membership"}
    finally:
        dialog.close()


def test_invalid_search_expression_disables_assign_all_and_preview() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3, 4],
            "TraceCode": ["TC-001", "TC-002", "TC-003", "TC-004"],
            "Supplier": ["SUPPLIER", "SUPPLIER", "OTHER", "SUPPLIER"],
            "TimeStamp": ["2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04"],
            "Value2": [2, 2, 3, 0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["TraceCode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _apply_selector_search(dialog, "MissingColumn=SUPPLIER")

        assert dialog.selector_list.count() == 0
        assert dialog.selector_preview_label.text().startswith("Invalid filter:")
        assert dialog.selector_page_label.text() == "Page 0 of 0"
        assert dialog.assign_filtered_rows_button.isEnabled() is False
        assert dialog.use_grouping_button.isEnabled() is False
    finally:
        dialog.close()


def test_grouping_reset_restores_committed_draft_only_after_confirmation(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2],
            "tracecode": ["TC-001", "TC-002"],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog._temp_group_assignments[1] = ("Fixture", "#336699")
        answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
        monkeypatch.setattr(
            grouping_dialog_module.QMessageBox,
            "question",
            lambda *_args, **_kwargs: next(answers),
        )

        dialog._request_reset_grouping()
        assert 1 in dialog._temp_group_assignments
        dialog._request_reset_grouping()
        assert dialog._temp_group_assignments == {}
        assert dialog.result() != dialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_grouping_dirty_x_and_escape_restore_committed_state(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2],
            "tracecode": ["TC-001", "TC-002"],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    answers = iter(
        [
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        ]
    )
    monkeypatch.setattr(
        grouping_dialog_module.QMessageBox,
        "question",
        lambda *_args, **_kwargs: next(answers),
    )
    detach_calls = []
    store_cleanup_calls = []
    original_detach = dialog._detach_sqlite_selector_preview_threads
    original_store_cleanup = dialog._cleanup_sqlite_assignment_store

    def counted_detach():
        detach_calls.append(True)
        original_detach()

    def counted_store_cleanup():
        store_cleanup_calls.append(True)
        original_store_cleanup()

    monkeypatch.setattr(dialog, "_detach_sqlite_selector_preview_threads", counted_detach)
    monkeypatch.setattr(dialog, "_cleanup_sqlite_assignment_store", counted_store_cleanup)
    try:
        dialog.show()
        _app().processEvents()
        dialog._temp_group_assignments[1] = ("Fixture A", "#336699")

        assert dialog.close() is False
        assert detach_calls == []
        assert store_cleanup_calls == []
        assert dialog.isVisible()
        assert _temporary_groups(dialog) == {1: "Fixture A"}
        assert dialog.close() is True
        assert detach_calls == [True]
        assert store_cleanup_calls == [True]
        assert not dialog.isVisible()
        assert _temporary_groups(dialog) == {}

        dialog.show()
        _app().processEvents()
        dialog._temp_group_assignments[2] = ("Fixture B", "#663399")
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        _app().processEvents()
        assert dialog.isVisible()
        assert _temporary_groups(dialog) == {2: "Fixture B"}
        assert detach_calls == [True]
        assert store_cleanup_calls == [True]
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        _app().processEvents()
        assert not dialog.isVisible()
        assert _temporary_groups(dialog) == {}
        assert detach_calls == [True, True]
        assert store_cleanup_calls == [True, True]
    finally:
        dialog.close()


def test_create_or_add_prompts_each_time_so_second_group_can_be_created(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    responses = iter([("Fixture A", True), ("Fixture B", True)])
    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        lambda *_args, **_kwargs: next(responses),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        _select_selector_rows(dialog, 0, 1)
        dialog.create_group_button.click()
        assert dialog.groups_list.currentItem().data(Qt.ItemDataRole.UserRole) == "Fixture A"

        _select_selector_rows(dialog, 1, 2)
        dialog.create_group_button.click()

        assignments = _temporary_groups(dialog)
        assert assignments == {1: "Fixture A", 2: "Fixture B"}
        colors = _temporary_colors(dialog)
        assert colors[1] != dialog.default_group_color
        assert colors[2] != dialog.default_group_color
        assert colors[1] != colors[2]
    finally:
        dialog.close()


def test_create_group_prefills_prompt_with_selected_custom_group(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    prompt_defaults: list[str | None] = []

    def capture_prompt(*_args, **kwargs):
        prompt_defaults.append(kwargs.get("text"))
        return "", False

    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        capture_prompt,
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _select_selector_rows(dialog, 0, 1)
        dialog.create_group(initial_group_name="Fixture A")

        fixture_item = next(
            dialog.groups_list.item(index)
            for index in range(dialog.groups_list.count())
            if dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole) == "Fixture A"
        )
        dialog.groups_list.setCurrentItem(fixture_item)
        _select_selector_rows(dialog, 1, 2)

        dialog.create_group()

        assert prompt_defaults == ["Fixture A"]
    finally:
        dialog.close()


@pytest.mark.parametrize("selected_group_name", [None, "POPULATION", ""])
def test_create_group_does_not_prefill_prompt_for_default_or_blank_selection(
    monkeypatch,
    selected_group_name,
) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2],
            "tracecode": ["TC-001", "TC-002"],
            "length_mm": [1.0, 2.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    prompt_defaults: list[str | None] = []

    def capture_prompt(*_args, **kwargs):
        prompt_defaults.append(kwargs.get("text"))
        return "", False

    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        capture_prompt,
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _select_selector_rows(dialog, 0, 1)
        if selected_group_name is None:
            dialog.groups_list.setCurrentItem(None)
        else:
            monkeypatch.setattr(dialog, "_selected_group_name", lambda: selected_group_name)

        dialog.create_group()

        assert prompt_defaults == [""]
    finally:
        dialog.close()


def test_assign_filtered_rows_prefills_prompt_with_selected_custom_group(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    prompt_defaults: list[str | None] = []

    def capture_prompt(*_args, **kwargs):
        prompt_defaults.append(kwargs.get("text"))
        return "", False

    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        capture_prompt,
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        _select_selector_rows(dialog, 0, 1)
        dialog.create_group(initial_group_name="Fixture A")

        fixture_item = next(
            dialog.groups_list.item(index)
            for index in range(dialog.groups_list.count())
            if dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole) == "Fixture A"
        )
        dialog.groups_list.setCurrentItem(fixture_item)

        dialog.assign_filtered_rows()

        assert prompt_defaults == ["Fixture A"]
    finally:
        dialog.close()


@pytest.mark.parametrize("selected_group_name", [None, "POPULATION", ""])
def test_assign_filtered_rows_does_not_prefill_prompt_for_default_or_blank_selection(
    monkeypatch,
    selected_group_name,
) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2],
            "tracecode": ["TC-001", "TC-002"],
            "length_mm": [1.0, 2.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    prompt_defaults: list[str | None] = []

    def capture_prompt(*_args, **kwargs):
        prompt_defaults.append(kwargs.get("text"))
        return "", False

    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        capture_prompt,
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        if selected_group_name is None:
            dialog.groups_list.setCurrentItem(None)
        else:
            monkeypatch.setattr(dialog, "_selected_group_name", lambda: selected_group_name)

        dialog.assign_filtered_rows()

        assert prompt_defaults == [""]
    finally:
        dialog.close()


def test_population_group_is_hidden_when_all_rows_are_assigned() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        _select_selector_rows(dialog, 0, 2)
        dialog.create_group(initial_group_name="Fixture A")
        assert {
            dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole): dialog.groups_list.item(
                index
            ).text()
            for index in range(dialog.groups_list.count())
        } == {"POPULATION": "POPULATION (n=1)", "Fixture A": "Fixture A [1] (n=2)"}

        _select_selector_rows(dialog, 2, 3)
        dialog.create_group(initial_group_name="Fixture B")

        assert {
            dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole): dialog.groups_list.item(
                index
            ).text()
            for index in range(dialog.groups_list.count())
        } == {"Fixture A": "Fixture A [1] (n=2)", "Fixture B": "Fixture B [2] (n=1)"}
    finally:
        dialog.close()


def test_enter_in_matching_rows_opens_group_prompt_and_assigns_rows(monkeypatch) -> None:
    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        lambda *_args, **_kwargs: ("Fixture A", True),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.show()
        app.processEvents()

        _select_selector_rows(dialog, 0, 2)
        dialog.selector_list.setFocus()
        app.processEvents()

        enter_event = _FakeKeyEvent(Qt.Key.Key_Return)
        dialog.keyPressEvent(enter_event)

        assert enter_event.accepted is True
        assert _temporary_groups(dialog) == {1: "Fixture A", 2: "Fixture A"}
    finally:
        dialog.hide()
        dialog.close()


def test_double_click_matching_rows_opens_group_prompt_and_assigns_selection(monkeypatch) -> None:
    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        lambda *_args, **_kwargs: ("Fixture A", True),
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.show()
        app.processEvents()

        _select_selector_rows(dialog, 0, 2)
        dialog.selector_list.itemDoubleClicked.emit(dialog.selector_list.item(1))

        assert _temporary_groups(dialog) == {1: "Fixture A", 2: "Fixture A"}
    finally:
        dialog.hide()
        dialog.close()


def test_double_click_group_item_opens_rename_prompt(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.selected_selector_keys = {("TC-001",)}
        dialog.create_group(initial_group_name="Fixture A")
        monkeypatch.setattr(
            "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
            lambda *_args, **_kwargs: ("Fixture B", True),
        )

        group_item = next(
            dialog.groups_list.item(index)
            for index in range(dialog.groups_list.count())
            if dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole) == "Fixture A"
        )
        dialog.groups_list.setCurrentItem(group_item)
        dialog.groups_list.itemDoubleClicked.emit(group_item)

        assignments = _temporary_groups(dialog)
        assert assignments[1] == "Fixture B"
        assert "Fixture B" in {
            dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(dialog.groups_list.count())
        }
    finally:
        dialog.close()


def test_delete_key_on_group_list_confirms_and_deletes_custom_group(monkeypatch) -> None:
    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QMessageBox.question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.show()
        app.processEvents()

        dialog.selected_selector_keys = {("TC-001",), ("TC-002",)}
        dialog.create_group(initial_group_name="Fixture A")
        group_item = next(
            dialog.groups_list.item(index)
            for index in range(dialog.groups_list.count())
            if dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole) == "Fixture A"
        )
        dialog.groups_list.setCurrentItem(group_item)
        dialog.groups_list.setFocus()
        app.processEvents()

        delete_event = _FakeKeyEvent(Qt.Key.Key_Delete)
        dialog.keyPressEvent(delete_event)

        assert delete_event.accepted is True
        assert _temporary_groups(dialog) == {}
    finally:
        dialog.close()


def test_delete_key_on_group_members_removes_selected_rows_from_group() -> None:
    app = _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()
        dialog.show()
        app.processEvents()

        dialog.selected_selector_keys = {("TC-001",), ("TC-002",)}
        dialog.create_group(initial_group_name="Fixture A")
        member_item = dialog.group_members_list.item(0)
        member_item.setSelected(True)
        dialog.group_members_list.setFocus()
        app.processEvents()

        delete_event = _FakeKeyEvent(Qt.Key.Key_Delete)
        dialog.keyPressEvent(delete_event)

        assert delete_event.accepted is True
        assert _temporary_groups(dialog) == {2: "Fixture A"}
    finally:
        dialog.hide()
        dialog.close()


def test_add_to_existing_group_reuses_color_and_refreshes_colored_panes() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "length_mm": [1.0, 2.0, 3.0],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._selector_index = None
        dialog._refresh_all()

        dialog.selected_selector_keys = {("TC-001",)}
        dialog.create_group(initial_group_name="Fixture A")
        group_color = _temporary_colors(dialog)[1]

        dialog.selected_selector_keys = {("TC-002",)}
        dialog._refresh_selectors()
        dialog.create_group(initial_group_name="Fixture A")

        grouped = _temporary_groups(dialog)
        assert grouped == {1: "Fixture A", 2: "Fixture A"}
        assert set(_temporary_colors(dialog).values()) == {group_color}
        assert dialog.selected_selector_keys == set()
        assert dialog.selector_list.selectedItems() == []

        selector_colors = {
            dialog.selector_list.item(index).data(Qt.ItemDataRole.UserRole): _background_hex(
                dialog.selector_list.item(index)
            )
            for index in range(dialog.selector_list.count())
        }
        assert selector_colors[("TC-001",)] == group_color.upper()
        assert selector_colors[("TC-002",)] == group_color.upper()
        assert selector_colors[("TC-003",)] == dialog.default_group_color.upper()

        group_colors = {
            dialog.groups_list.item(index).data(Qt.ItemDataRole.UserRole): _background_hex(
                dialog.groups_list.item(index)
            )
            for index in range(dialog.groups_list.count())
        }
        assert group_colors["Fixture A"] == group_color.upper()
        assert group_colors["POPULATION"] == dialog.default_group_color.upper()

        assert dialog.group_members_list.count() == 2
        assert {
            _background_hex(dialog.group_members_list.item(index))
            for index in range(dialog.group_members_list.count())
        } == {group_color.upper()}
    finally:
        dialog.close()


def test_shift_range_selection_uses_pre_click_anchor_and_ctrl_toggles_range() -> None:
    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    list_widget = dialog.selector_list
    helper = ListSelectionUtils()
    try:
        dialog.show()
        _app().processEvents()
        for index in range(5):
            list_widget.addItem(f"Row {index}")
            list_widget.item(index).setData(Qt.ItemDataRole.UserRole, (str(index),))
        _app().processEvents()

        anchor_event = _FakeMouseEvent(
            position=list_widget.visualItemRect(list_widget.item(0)).center(),
            modifiers=Qt.KeyboardModifier.NoModifier,
        )
        assert helper.handle_mouse_press(list_widget, anchor_event) is False

        shift_event = _FakeMouseEvent(
            position=list_widget.visualItemRect(list_widget.item(3)).center(),
            modifiers=Qt.KeyboardModifier.ShiftModifier,
        )
        assert helper.handle_mouse_press(list_widget, shift_event) is True
        assert shift_event.accepted is True
        assert [list_widget.item(index).isSelected() for index in range(5)] == [
            True,
            True,
            True,
            True,
            False,
        ]

        ctrl_shift_event = _FakeMouseEvent(
            position=list_widget.visualItemRect(list_widget.item(1)).center(),
            modifiers=Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier,
        )
        assert helper.handle_mouse_press(list_widget, ctrl_shift_event) is True
        assert [list_widget.item(index).isSelected() for index in range(5)] == [
            False,
            False,
            True,
            True,
            False,
        ]
    finally:
        dialog.close()


def test_existing_grouping_assignments_are_preserved_when_dialog_reopens() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3],
                "reference": ["B1", "B1", "B2"],
                "tracecode": ["TC-001", "TC-002", "TC-003"],
            }
        )
    )
    assignments = dialog._group_assignments(
        pd.DataFrame(
            {
                "REPORT_ID": [1, 3],
                "GROUP": ["Fixture A", "Fixture B"],
                "GROUP_COLOR": ["#ABCDEF", "#FEDCBA"],
            }
        )
    )

    dialog._apply_group_assignments(assignments)

    assert _temporary_groups(dialog) == {1: "Fixture A", 3: "Fixture B"}
    assert _temporary_colors(dialog) == {1: "#ABCDEF", 3: "#FEDCBA"}

    materialized = dialog._materialize_grouping_dataframe()
    assert materialized["GROUP"].tolist() == ["Fixture A", "POPULATION", "Fixture B"]
    assert materialized["GROUP_COLOR"].tolist() == ["#ABCDEF", "#FFFFFF", "#FEDCBA"]


def test_grouping_dialog_color_helpers_normalize_defaults_and_mixed_selector_keys() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3],
                "tracecode": ["TC-001", "TC-001", "TC-002"],
            }
        )
    )
    dialog.selector_columns = ["tracecode"]
    dialog.group_palette = ["#123456"]
    dialog._temp_group_assignments = {
        1: ("Fixture A", "#123456"),
        2: ("Fixture B", ""),
        3: ("POPULATION", "#654321"),
    }

    dialog._ensure_group_color_integrity()

    assert 3 not in dialog._temp_group_assignments
    assert dialog._temp_group_assignments[2][1] != dialog.default_group_color
    assert dialog._next_group_color() != "#123456"

    assert dialog._group_color_for_row({"GROUP_COLOR": ""}) == dialog.default_group_color
    assert dialog._group_color_for_row({"GROUP_COLOR": None}) == dialog.default_group_color

    item = QListWidgetItem("invalid color")
    dialog._apply_item_color(item, "not-a-color")
    assert _background_hex(item) == dialog.default_group_color.upper()

    color_map, mixed_keys = dialog._selector_color_map(
        [{"key": ("TC-001",), "label": "TC-001", "row_count": 2}]
    )
    assert color_map == {}
    assert mixed_keys == {("TC-001",)}


def test_grouping_dialog_expression_specs_convert_to_tabular_filters() -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2],
                "Supplier Name": ["SUPPLIER", "OTHER"],
                "Value": [1.0, 2.0],
                "TimeStamp": ["2026-05-01", "2026-05-02"],
            }
        )
    )
    dialog.column_labels = {"Supplier Name": "Supplier Name", "Value": "Value", "TimeStamp": "Time Stamp"}
    dialog._applied_selector_filter_text = "Supplier Name=SUPPLIER AND Value>=1 AND Time Stamp<2026-05-03"

    state = dialog._selector_filter_state()
    converted = dialog._tabular_filters_for_expression_specs(state.specs)

    assert state.mode == "expression"
    assert converted == (
        TabularColumnFilter("Supplier Name", selected_values=("SUPPLIER",)),
        TabularColumnFilter("Value", numeric_operator=">=", numeric_value="1"),
        TabularColumnFilter("TimeStamp", date_operator="<", date_value="2026-05-03"),
    )

    dialog._applied_selector_filter_text = "Supplier Name=SUPPLIER AND Supplier Name=OTHER"
    duplicate_state = dialog._selector_filter_state()
    assert dialog._tabular_filters_for_expression_specs(duplicate_state.specs) is None
    assert dialog._tabular_filter_for_expression_spec(object()) is None
    assert dialog._selector_filter_input_text() == ""


def test_grouping_dialog_search_scope_helpers_cover_empty_invalid_and_exception_paths(monkeypatch) -> None:
    dialog = _dialog_for_frame(
        pd.DataFrame(
            {
                "source_row_number": [1, 2, 3],
                "tracecode": ["MATCH-1", "OTHER-1", "MATCH-2"],
                "value": [1, 2, 3],
            }
        )
    )

    dialog._applied_selector_filter_text = "MATCH"
    assert dialog._scope_row_count() == 0
    assert dialog._scope_has_rows() is False
    assert dialog._row_ids_for_scope() == []

    dialog.selector_columns = ["tracecode"]
    dialog._invalidate_selector_cache()
    assert dialog._scope_row_count() == 2
    assert dialog._scope_has_rows() is True
    assert dialog._row_ids_for_scope() == [1, 3]

    dialog._applied_selector_filter_text = "missing_column=1"
    assert dialog._scoped_source_dataframe().empty
    assert dialog._row_ids_for_selected_keys() == []

    dialog._applied_selector_filter_text = "value>1"
    dialog._invalidate_selector_cache()

    def fail_apply_filter_specs(*_args, **_kwargs):
        raise ValueError("bad filter")

    monkeypatch.setitem(
        TabularAnalyticsGroupingDialog._scoped_source_dataframe.__globals__,
        "apply_filter_specs",
        fail_apply_filter_specs,
    )
    assert dialog._scoped_source_dataframe().empty


def test_grouping_dialog_selection_and_navigation_noops_keep_state() -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": list(range(1, 4)),
            "tracecode": ["TC-001", "TC-002", "TC-003"],
            "cavity": ["C1", "C2", "C3"],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.available_columns_list.setCurrentItem(None)
        dialog.add_selector_column()
        assert dialog.selector_columns == []

        dialog.column_search.setText("trace")
        dialog._apply_column_search()
        assert dialog._applied_column_search_text == "trace"
        assert dialog.available_columns_list.count() == 1

        dialog.selected_column_search.setText("none")
        dialog._apply_selected_column_search()
        assert dialog._applied_selected_column_search_text == "none"

        dialog.remove_last_selector_column()
        dialog.remove_selected_selector_column()
        dialog.first_selector_page()
        dialog.previous_selector_page()
        dialog.next_selector_page()
        dialog.last_selector_page()
        for page_text in ("", "bad", "1"):
            dialog.page_jump_input.setText(page_text)
            dialog.jump_selector_page()

        assert dialog._selector_page_offset == 0

        trace_item = _item_for_data(dialog.available_columns_list, "tracecode")
        dialog.available_columns_list.setCurrentItem(trace_item)
        dialog.add_selector_column()
        dialog.selected_selector_keys = {("TC-001",)}
        dialog._refresh_selectors()
        dialog.clear_selection()
        assert dialog.selected_selector_keys == set()

        dialog.clear_selector_columns()
        assert dialog.selector_columns == []
        assert dialog.selector_status_label.text() == "No grouping columns selected"
    finally:
        dialog.close()


def test_grouping_dialog_validation_branches_do_not_mutate_assignments(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2],
            "tracecode": ["TC-001", "TC-002"],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    messages: list[str] = []
    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QMessageBox.information",
        lambda _parent, _title, message: messages.append(message),
    )
    monkeypatch.setattr(
        "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
        lambda *_args, **_kwargs: ("", True),
    )
    try:
        dialog.create_group()
        assert messages == ["Select matching rows before creating a group."]

        dialog.selector_columns = ["tracecode"]
        dialog._refresh_all()
        dialog.selected_selector_keys = {("TC-001",)}
        dialog.create_group(initial_group_name="")
        dialog.create_group()
        assert dialog._temp_group_assignments == {}

        _apply_selector_search(dialog, "NO_MATCH")
        dialog.assign_filtered_rows()
        assert messages[-1] == "No rows match the current search or filter."

        _apply_selector_search(dialog, "")
        dialog.assign_filtered_rows(initial_group_name="")
        assert dialog._temp_group_assignments == {}
    finally:
        dialog.close()


def test_grouping_dialog_rename_delete_and_member_removal_noops(monkeypatch) -> None:
    _app()
    frame = pd.DataFrame(
        {
            "source_row_number": [1, 2, 3],
            "tracecode": ["TC-001", "TC-002", "TC-003"],
        }
    )
    dialog = TabularAnalyticsGroupingDialog(dataframe=frame)
    try:
        dialog.selector_columns = ["tracecode"]
        dialog._refresh_all()
        dialog.selected_selector_keys = {("TC-001",), ("TC-002",)}
        dialog.create_group(initial_group_name="Fixture A")
        fixture_item = _item_for_data(dialog.groups_list, "Fixture A")
        dialog.groups_list.setCurrentItem(fixture_item)

        monkeypatch.setattr(
            "metroliza.ui.tabular_analytics_grouping_dialog.QInputDialog.getText",
            lambda *_args, **_kwargs: ("", True),
        )
        dialog.rename_group()
        assert set(_temporary_groups(dialog).values()) == {"Fixture A"}

        monkeypatch.setattr(
            "metroliza.ui.tabular_analytics_grouping_dialog.QMessageBox.question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
        )
        dialog.delete_group()
        assert set(_temporary_groups(dialog).values()) == {"Fixture A"}

        dialog.group_members_list.addItem("bad row id")
        bad_item = dialog.group_members_list.item(dialog.group_members_list.count() - 1)
        bad_item.setData(Qt.ItemDataRole.UserRole, "not-an-int")
        bad_item.setSelected(True)
        dialog.remove_selected_group_members()
        assert set(_temporary_groups(dialog).values()) == {"Fixture A"}

        dialog.groups_list.setCurrentItem(_item_for_data(dialog.groups_list, "POPULATION"))
        dialog.delete_group()
        dialog.remove_selected_group_members()
        assert set(_temporary_groups(dialog).values()) == {"Fixture A"}
    finally:
        dialog.close()


def test_sqlite_grouping_preview_and_assignment_lifecycle_branches(tmp_path) -> None:
    _app()
    input_file = tmp_path / "sqlite_grouping_lifecycle.csv"
    pd.DataFrame(
        {
            "Line": ["A", "B", "A"],
            "TraceCode": ["TC-001", "TC-002", "TC-003"],
        }
    ).to_csv(input_file, index=False)
    loaded = load_tabular_analytics_file(input_file, force_sqlite=True)

    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe,
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        assert dialog._sqlite_preview_rows(offset=0, limit=10) == ([], 0)
        assert dialog._sqlite_selector_row_count() == 3
        assert dialog._sqlite_total_grouping_rows() == 3

        dialog.selector_columns = ["line"]
        preview_rows, total_rows = dialog._sqlite_preview_rows(offset=0, limit=10)
        assert total_rows == 2
        assert [tuple(row["key"]) for row in preview_rows] == [("A",), ("B",)]
        dialog.selected_selector_keys = {("A",)}
        assert dialog._sqlite_row_ids_for_selected_keys() == [1, 3]
        assert dialog._sqlite_selector_row_count() == 2

        dialog._append_sqlite_row_assignment_operation([1, 1, 2], "Rows", "#123456")
        assert dialog._sqlite_assignment_operations[-1].row_ids == (1, 2)
        dialog._assign_rows_to_group([1], dialog.default_group)
        assert dialog._sqlite_assignment_operations[-1].group_name == dialog.default_group
        assert dialog._sqlite_assignment_operation_colors("Rows") == ["#123456"]

        dialog._sqlite_assignment_operations.clear()
        dialog._temp_group_assignments = {2: ("Rows", "#123456")}
        dialog._invalidate_sqlite_assignment_cache()
        dialog._append_sqlite_row_assignment_operation([2], "Rows", "#123456")
        materialized = dialog._materialize_grouping_dataframe()
        assert materialized["REPORT_ID"].tolist() == [2]
        assert materialized["GROUP"].tolist() == ["Rows"]

        dialog._on_sqlite_selector_preview_error(dialog._selector_preview_request_id + 1, "stale")
        assert not dialog.selector_preview_label.text().startswith("Could not load groups:")
        dialog._on_sqlite_selector_preview_error(dialog._selector_preview_request_id, "boom")
        assert dialog.selector_preview_label.text() == "Could not load groups: boom"

        class _Label:
            def __init__(self):
                self.text = ""

            def setText(self, text):
                self.text = text

        class _Dialog:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        loading_dialog = _Dialog()
        loading_label = _Label()
        dialog._selector_preview_loading_dialog = loading_dialog
        dialog._selector_preview_loading_label = loading_label
        dialog._cancel_sqlite_selector_preview()
        assert loading_label.text.startswith("Canceling group preview")
        assert loading_dialog.closed is True
        assert dialog.selector_preview_label.text() == "Group preview canceled."
    finally:
        dialog.close()
        cleanup_tabular_load_result(loaded)


def test_grouping_dialog_keeps_sqlite_assignment_persistence_behind_store_boundary() -> None:
    source_path = (
        Path(__file__).parents[1]
        / "src"
        / "metroliza"
        / "ui"
        / "tabular_analytics_grouping_dialog.py"
    )
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    forbidden_fragments = (
        "_where_clause_for_group_keys",
        "sqlite_connection_scope",
        "CREATE TABLE",
        "CREATE TEMP TABLE",
        "DROP TABLE",
        "DELETE FROM",
        "INSERT INTO",
        ".commit(",
    )

    persistence_calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        if node.func.attr in {"execute", "executemany", "commit"}
    }

    assert "metroliza.reports.db" not in imported_modules
    assert persistence_calls == set()
    assert not [fragment for fragment in forbidden_fragments if fragment in source]


@pytest.mark.parametrize("row_table", [False, True])
def test_t22_assignment_literal_last_wins_and_default_fallback(row_table):
    from metroliza.analytics.row_table import RowTable

    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    rows = [(2, " B ", "red"), (1, "A", None), (2, "C", "#123456"),
            (3, "POPULATION", "red"), (4, "", "red"), (1, "POPULATION", "blue")]
    columns = ("REPORT_ID", "GROUP", "GROUP_COLOR")
    frame = RowTable(rows=tuple(rows), columns=columns) if row_table else pd.DataFrame(rows, columns=columns)
    try:
        result = dialog._group_assignments(frame)
        assert result[2] == ("C", "#123456")
        assert result[1][0] == "A"
        if row_table:
            assert result[1][1] is None
        else:
            import struct
            assert type(result[1][1]) is float
            assert struct.pack(">d", result[1][1]).hex() == "7ff8000000000000"
        assert list(result) == ([2, 1] if row_table else [1, 2])
        assert dialog._group_assignments(None) == {}
        assert dialog._group_assignments(pd.DataFrame({"REPORT_ID": [1]})) == {}
        with pytest.raises(ValueError):
            dialog._apply_group_assignments({1: ("too", "many", "values")})
    finally:
        dialog.close()


def test_t22_custom_color_callbacks_remain_per_value():
    _app()
    calls = []

    class Color:
        def __str__(self):
            calls.append("color")
            return "#123456"

    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    try:
        color = Color()
        dialog._apply_group_assignments({1: ("A", color), 2: ("A", color)})
        assert dialog._temp_assignments() == {1: ("A", "#123456"), 2: ("A", "#123456")}
        assert calls == ["color", "color"]
    finally:
        dialog.close()


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("count", [2, 1000])
def test_t22_selector_restore_blocks_item_work_and_keeps_original_postcondition(blocked, count, monkeypatch):
    _app()
    keys = [(f"K{index:04}",) for index in range(count)]
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame({"REPORT_ID": range(1, count + 1), "line": [key[0] for key in keys]}))
    events = []
    callbacks = []
    try:
        dialog.selector_columns = ["line"]
        dialog.selected_selector_keys = set(keys) | {("hidden",)}
        dialog.selector_list.itemSelectionChanged.connect(lambda: events.append("item"))
        monkeypatch.setattr(dialog, "_sync_status", lambda **kw: callbacks.append(kw))
        dialog.selector_list.blockSignals(blocked)
        dialog._render_selector_preview(dialog._selector_filter_state(), [
            {"key": key, "label": key[0], "row_count": 1} for key in keys
        ], count)
        assert events == []
        assert callbacks == [{"recompute_counts": False, "recompute_scope": False}]
        assert dialog.selector_list.signalsBlocked() is False
        assert dialog.selected_selector_keys == set(keys) | {("hidden",)}
        assert len(dialog.selector_list.selectedItems()) == count
        dialog._refresh_selectors()
        assert dialog.selector_list.signalsBlocked() is False
    finally:
        dialog.close()


@pytest.mark.parametrize("columns", [("line",), ("line", "station")])
def test_t22_async_threshold_tracks_storage_threshold(columns):
    from types import SimpleNamespace
    from metroliza.tabular.tabular_analytics_service import TABULAR_SQLITE_ROW_THRESHOLD

    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    try:
        dialog.selector_columns = list(columns)
        dialog.sqlite_store = SimpleNamespace(row_count=TABULAR_SQLITE_ROW_THRESHOLD - 1)
        assert not dialog._sqlite_selector_preview_should_run_async()
        dialog.sqlite_store.row_count += 1
        assert dialog._sqlite_selector_preview_should_run_async()
        dialog.sqlite_store.row_count = "bad"
        assert not dialog._sqlite_selector_preview_should_run_async()
    finally:
        dialog.sqlite_store = None
        dialog.close()


def test_t22_overridden_normalizer_preserves_per_value_dispatch(monkeypatch):
    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    calls = []
    normalize = dialog._normalized_group_color
    try:
        monkeypatch.setattr(dialog, "_normalized_group_color", lambda value: (calls.append(value), normalize(value))[1])
        dialog._apply_group_assignments({1: ("A", "#123456"), 2: ("A", "#123456")})
        assert calls == ["#123456"] * 4
        assert dialog._temp_assignments() == {1: ("A", "#123456"), 2: ("A", "#123456")}
    finally:
        dialog.close()


def test_t22_restore_helper_collision_keeps_original_dispatch(monkeypatch):
    _app()

    class ExistingSubclass(TabularAnalyticsGroupingDialog):
        def _restore_sqlite_assignment_operations(self, assignments):
            raise AssertionError("new virtual helper dispatched")

    dialog = ExistingSubclass(dataframe=pd.DataFrame())
    operations = []
    try:
        dialog.sqlite_store = object()
        monkeypatch.setattr(dialog, "_append_sqlite_row_assignment_operation",
                            lambda ids, group, color: operations.append((ids, group, color)))
        dialog._apply_group_assignments({2: ("A", "#123456"), 1: ("A", "#123456")})
        assert operations == [([1, 2], "A", "#123456")]
    finally:
        dialog.sqlite_store = None
        dialog.close()


@pytest.mark.parametrize("mutation", ["default", "normalizer"])
def test_t22_color_callback_mutation_keeps_literal_state_and_lookups(mutation):
    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    calls = []

    def replacement(color):
        calls.append(color)
        return "#ABCDEF"

    class Color:
        def __str__(self):
            if mutation == "default":
                dialog.default_group_color = "#000000"
            else:
                dialog._normalized_group_color = replacement
            return "#123456"

    try:
        dialog.default_group_color = "#FFFFFF"
        value = "invalid" if mutation == "default" else "#123456"
        dialog._apply_group_assignments({1: ("A", value), 2: ("B", Color()), 3: ("C", value)})
        if mutation == "default":
            assert dialog._temp_assignments() == {
                1: ("A", "#B2B2B2"), 2: ("B", "#464646"), 3: ("C", "#464646"),
            }
            assert calls == []
        else:
            assert dialog._temp_assignments() == {
                1: ("A", "#ABCDEF"), 2: ("B", "#ABCDEF"), 3: ("C", "#ABCDEF"),
            }
            assert calls == ["#123456", "#123456", "#123456", "#ABCDEF"]
    finally:
        dialog.close()


@pytest.mark.parametrize("dtype,values,expected_type", [
    ("int64", [1, 2], int), ("bool", [True, False], bool),
    ("float64", [1.25, -0.0], float),
])
def test_t22_assignment_native_scalar_boxing(dtype, values, expected_type):
    import struct

    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    frame = pd.DataFrame({"REPORT_ID": [1, 2], "GROUP": ["A", "B"],
                          "GROUP_COLOR": pd.Series(values, dtype=dtype)})
    try:
        result = dialog._group_assignments(frame)
        for row_id, expected in enumerate(values, 1):
            color = result[row_id][1]
            assert type(color) is expected_type
            assert color == expected
            if expected_type is float:
                assert struct.pack(">d", color) == struct.pack(">d", expected)
    finally:
        dialog.close()


def test_t22_assignment_object_scalar_identity_and_subclass_fallback():
    import numpy as np

    _app()
    dialog = TabularAnalyticsGroupingDialog(dataframe=pd.DataFrame())
    values = [np.int64(7), True, np.float64(1.25), "red", None]
    frame = pd.DataFrame({"REPORT_ID": [1, 2, 3, 4, 5], "GROUP": ["A"] * 5,
                          "GROUP_COLOR": pd.Series(values, dtype=object)})
    calls = []

    class Frame(pd.DataFrame):
        @property
        def _constructor(self):
            return Frame

        def iterrows(self):
            calls.append("iterrows")
            return super().iterrows()

    try:
        for source in [frame, Frame(frame)]:
            result = dialog._group_assignments(source)
            for row_id, expected in enumerate(values, 1):
                color = result[row_id][1]
                if expected is None:
                    import struct
                    assert type(color) is float
                    assert struct.pack(">d", color).hex() == "7ff8000000000000"
                else:
                    assert color is expected
        assert calls == ["iterrows"]
    finally:
        dialog.close()


@pytest.mark.parametrize("sqlite", [False, True])
def test_t22_complete_saved_assignment_state(sqlite, tmp_path):
    """Full input qualification, optional outside the admitted synthetic fixture run."""
    import json

    data = os.environ.get("METROLIZA_STEP3_DATA")
    if not data:
        pytest.skip("full STEP3 synthetic fixture not selected")
    _app()
    saved = pd.read_csv(Path(data) / "csv_100k_groups.csv")
    assert len(saved) == 100_000 and saved["GROUP"].nunique() == 216
    expected = {int(row_id): (group, color.upper()) for row_id, group, color in saved.itertuples(index=False, name=None)}
    loaded = load_tabular_analytics_file(Path(data) / "csv_100k.csv", force_sqlite=sqlite)
    dialog = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe if sqlite else loaded.sqlite_store.read_dataframe(),
        column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store if sqlite else None, grouping_dataframe=saved,
    )
    try:
        assert dialog._temp_assignments() == expected
        expected_operations = [(group, color, [key for key, value in sorted(expected.items()) if value == (group, color)])
                               for group, color in sorted(set(expected.values()))] if sqlite else []
        operations = [(op.group_name, op.color, list(op.row_ids)) for op in dialog._sqlite_assignment_operations]
        assert operations == expected_operations
        materialized = dialog._materialize_grouping_dataframe()
        assert dialog._group_assignments(materialized) == expected
        dialog.selector_columns = ["line"]
        dialog.selected_selector_keys = {("LINE_B",), ("hidden",)}
        dialog._refresh_selectors()
        state = {
            "assignments": list(dialog._temp_assignments().items()),
            "operations": operations,
            "materialized": list(dialog._group_assignments(materialized).items()),
            "selectors": [(dialog.selector_list.item(i).text(),
                           dialog.selector_list.item(i).data(Qt.ItemDataRole.UserRole),
                           dialog.selector_list.item(i).isSelected(),
                           dialog.selector_list.item(i).background().color().name())
                          for i in range(dialog.selector_list.count())],
            "selected_keys": sorted(dialog.selected_selector_keys),
            "groups": [dialog.groups_list.item(i).text() for i in range(dialog.groups_list.count())],
            "commands": [op.kind for op in dialog._sqlite_assignment_operations],
        }
        assert len(state["groups"]) == 216
        assert state["selected_keys"] == [("LINE_B",), ("hidden",)]
        output = os.environ.get("METROLIZA_T22_OUTPUT")
        if output:
            Path(output, f"grouping-{sqlite}.json").write_text(json.dumps(state, sort_keys=True))
    finally:
        _dispose_preview_dialog(dialog)
        cleanup_tabular_load_result(loaded)
