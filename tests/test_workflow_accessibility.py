"""Issue 946. Exercise the active window and the generated offline report."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3

import pytest
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QFontMetrics, QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog, QInputDialog, QLineEdit, QMessageBox

from tests.test_report_planner_integration import reports as reports, wait_until
from tests.test_report_typed_filter_export import report_database as report_database
from tests.test_report_workspace_shell import app as app, window as window, workspace_idle
from tests.test_tabular_grouping_member_controls import dialog as dialog


@pytest.fixture(autouse=True)
def private_config(tmp_path, monkeypatch, qapplication_session):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    flag = Qt.ApplicationAttribute.AA_DontUseNativeDialogs
    original = QApplication.testAttribute(flag)
    QApplication.setAttribute(flag)
    yield {name: getattr(QMessageBox, name) for name in ("information", "warning", "question")}
    QApplication.setAttribute(flag, original)


def _key(sequence):
    focus = QApplication.focusWidget()
    assert focus is not None, (sequence, QApplication.activeWindow())
    combination = QKeySequence(sequence)[0]
    QTest.keyClick(focus, combination.key(), combination.keyboardModifiers())
    QApplication.processEvents()


def _tab_to(widget):
    seen = []
    while QApplication.focusWidget() is not widget:
        focus = QApplication.focusWidget()
        assert focus not in seen and len(seen) < 100, (widget, seen)
        seen.append(focus)
        _key("Tab")


def _enter_dialog_text(sequence, value):
    """Type into the actual Qt picker/name prompt inside its nested event loop."""
    owner = QApplication.activeModalWidget()
    responses = []
    errors = []
    timer = QTimer()
    timer.setInterval(30)

    def answer():
        child = QApplication.activeModalWidget()
        if child is None or child is owner:
            return
        try:
            assert not responses, child.windowTitle()
            assert isinstance(child, (QFileDialog, QInputDialog))
            _assert_no_altgr(child)
            edit = (child.findChild(QLineEdit, "fileNameEdit") if isinstance(child, QFileDialog)
                    else child.findChild(QLineEdit))
            assert edit is not None
            _tab_to(edit)
            _key("Ctrl+A")
            if str(value).isascii():
                QTest.keyClicks(edit, str(value))
            else:
                # The QtTest ASCII helper cannot type a non-ASCII Windows temp path.
                QApplication.clipboard().setText(str(value))
                _key("Ctrl+V")
            responses.append(edit.text())
            _key("Return")
        except Exception as exc:
            errors.append(exc)
            QTest.keyClick(child, Qt.Key.Key_Escape)

    timer.timeout.connect(answer)
    timer.start()
    try:
        _key(sequence)
    finally:
        timer.stop()
    assert not errors, errors
    assert responses == [str(value)]


def _import_reports(app, window, reports):
    source, db = reports
    _key("Ctrl+2")
    host = window.reports_workspace
    _enter_dialog_text("Ctrl+Shift+D", source)
    assert Path(window.directory) == source
    assert app.focusWidget() is host.directory_button
    _enter_dialog_text("Ctrl+D", db)
    assert Path(window.db_file) == db
    assert app.focusWidget() is host.database_button
    _key("Ctrl+R")
    wait_until(app, workspace_idle(host))
    assert len(host.report_planner.model.selected_ids) == 5
    _key("Ctrl+I")
    wait_until(app, workspace_idle(host))
    assert "Import successful" in host.report_planner.outcome.toPlainText()
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0] == 5
    return host


def test_reports_to_workbook_by_keyboard(app, window, reports, tmp_path, private_config, monkeypatch):
    # The shared shell fixture bypasses static message boxes. Use the actual dialogs in this journey.
    for name, original in private_config.items():
        monkeypatch.setattr(QMessageBox, name, original)
    _import_reports(app, window, reports)
    _tab_to(window.map_characteristics_button)
    _key("Tab")
    assert app.focusWidget() is window.export_import_batch_button
    _key("Tab")
    assert app.focusWidget() is window.export_button
    assert not list(_unnamed(window))
    _key("Space")
    export = window.export_dialog
    assert app.activeWindow() is export
    output = tmp_path / "keyboard.xlsx"
    _enter_dialog_text("Ctrl+Shift+E", output)
    assert Path(export.excel_file) == output
    assert app.focusWidget() is export.select_excel_button
    _tab_to(export.filter_button)
    _key("Space")
    filters = export.filter_window
    wait_until(app, lambda: not filters._values_loading)
    _key("Ctrl+F")
    assert app.focusWidget() is filters.ax_search_input
    _key("Tab")
    assert app.focusWidget() is filters.ax_list
    _key("End")
    _key("Space")
    axis = filters.ax_list.selectedItems()[0].text()
    _key("Ctrl+S")
    assert export.filter_state.ax_values == (axis,) and not filters.isVisible()
    assert app.focusWidget() is export.filter_button
    _key("Ctrl+G")
    grouping = export.grouping_window
    wait_until(app, lambda: not grouping.is_loading_grouping())
    _tab_to(grouping.part_list)
    _key("Home")
    _key("Space")
    assert grouping.part_list.selectedItems()
    _enter_dialog_text("Ctrl+G", "Batch A")
    _key("Ctrl+S")
    assert not grouping.isVisible() and export._grouping_is_applied()
    assert app.focusWidget() is export.group_button
    assert "Batch A" in export.df_for_grouping["GROUP"].values
    _key("Ctrl+S")
    wait_until(app, lambda: export.export_thread is None)
    assert output.is_file()
    from openpyxl import load_workbook

    with closing(load_workbook(output, read_only=True)) as book:
        rows = book["MEASUREMENTS"].values
        axis_column = next(rows).index("AX")
        assert [row[axis_column] for row in rows] == [axis] * 5
        scope = {row[0]: row[1] for row in book["REPORT SCOPE"].values}
        assert scope["Filters"] == f"AX: {axis}"
        assert "Batch A" in scope["Grouping"] and "POPULATION" in scope["Grouping"]
        assert scope["Warning"]
    assert "completed with warnings" in export.last_result_row.summary.text()
    assert export.last_result_row.summary.isVisible()
    assert not list(_unnamed(export))
    if isinstance(app.activeWindow(), QMessageBox):
        _key("Esc")
    assert app.activeWindow() is export, app.activeWindow()
    _key("Ctrl+W")
    assert app.focusWidget() is window.export_button


@pytest.fixture
def panels(window, app, monkeypatch):
    import pandas as pd
    from metroliza.ui.data_grouping import DataGrouping
    from metroliza.ui.export_dialog import ExportDialog
    from metroliza.ui.filter_dialog import FilterDialog

    frame = pd.DataFrame([
        {"REPORT_ID": i, "REFERENCE": "REF", "PART_NAME": "Part", "DATE": "2026-01-01",
         "SAMPLE_NUMBER": str(i), "STATUS_CODE": status}
        for i, status in enumerate(("OK", "NOK"), start=1)
    ])
    monkeypatch.setattr(FilterDialog, "populate_list_widgets", lambda self: None)
    monkeypatch.setattr(DataGrouping, "read_data_to_df", lambda self: setattr(self, "df", frame.copy()))
    monkeypatch.setattr(DataGrouping, "_restore_saved_grouping_state", lambda self: None)
    export = ExportDialog(window, "synthetic.sqlite3")
    filters = FilterDialog(export)
    grouping = DataGrouping(export)
    for panel in (export, filters, grouping):
        panel.show()
    window.activateWindow()
    app.processEvents()
    yield export, filters, grouping
    for panel in (grouping, filters, export):
        panel.close()
        panel.deleteLater()
    app.processEvents()


@pytest.fixture
def populated(private_config, window, report_database, app):
    from metroliza.ui.data_grouping import DataGrouping
    from metroliza.ui.export_dialog import ExportDialog
    from metroliza.ui.filter_dialog import FilterDialog

    database = str(report_database)
    export = ExportDialog(window, database)
    filters = FilterDialog(export, database)
    grouping = DataGrouping(export, database)
    try:
        wait_until(app, lambda: not filters._values_loading)
        assert not filters._values_error and filters.header_list.count() > 1
        assert grouping.part_list.count() and grouping.groups_list.count()
        yield export, filters, grouping
    finally:
        for panel in (grouping, filters, export):
            panel.hide()
            panel.deleteLater()
        app.processEvents()


def _label(text):
    from metroliza.ui.shortcuts import plain_text

    return " ".join(plain_text(text).casefold().split()).rstrip(":")


def _role_only(name, widget):
    # Reject generic roles, including Qt class names rendered as words.
    words = re.sub(r"[\W_]+", "", name)
    roles = {"button", "edit", "textbox", "list", "table", "tree", "slider", "tab", "label",
             "checkbox", "combobox", "radiobutton", "spinbutton", "progressbar", "scrollarea"}
    meta = widget.metaObject()
    while meta is not None:
        roles.add(meta.className().removeprefix("Q").casefold())
        meta = meta.superClass()
    return not words or words in roles


def _unnamed(panel):
    from PyQt6.QtWidgets import (
        QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox, QComboBox,
        QHeaderView, QLabel, QListWidget, QPlainTextEdit, QScrollArea, QScrollBar, QTabBar, QTextEdit, QWidget,
    )

    buddies = {}
    for label in panel.findChildren(QLabel):
        buddy = label.buddy()
        if buddy is not None and label.window() is panel and label.isVisibleTo(panel):
            assert buddy.window() is panel and _label(label.text()), label.text()
            buddies.setdefault(buddy, []).append(_label(label.text()))
    controls = (QAbstractButton, QAbstractItemView, QAbstractSlider, QAbstractSpinBox, QComboBox,
                QLineEdit, QPlainTextEdit, QScrollArea, QTabBar, QTextEdit)
    for widget in panel.findChildren(QWidget):
        if widget.window() is not panel or (not isinstance(widget, controls) and widget not in buddies):
            continue
        if not widget.isVisibleTo(panel) or isinstance(widget, (QScrollBar, QHeaderView)):
            continue
        if isinstance(widget.parentWidget(), (QAbstractSpinBox, QTabBar)):
            continue
        labels = list(buddies.get(widget, ()))
        if isinstance(widget, QAbstractButton):
            caption = _label(widget.text())
            # Symbol-only info icons need an explicit purpose, not the glyph.
            if any(c.isalnum() for c in caption):
                labels.append(caption)
        # PyQt 6.6 does not expose QAccessible. Qt falls back to the current
        # button caption or buddy label when the explicit property is empty.
        name = _label(widget.accessibleName()) if widget.accessibleName() else next(iter(labels), "")
        if _role_only(name, widget) or any(label not in name for label in labels):
            yield (type(panel).__name__, type(widget).__name__, labels, name)
        if isinstance(widget, (QListWidget, QComboBox)):
            for row in range(widget.count()):
                index = widget.model().index(row, widget.modelColumn())
                if not index.flags() & Qt.ItemFlag.ItemIsSelectable:  # combo separators
                    continue
                visible = " ".join(str(index.data() or "").casefold().split())
                spoken = index.data(Qt.ItemDataRole.AccessibleTextRole)
                if spoken is None:
                    spoken = index.data()
                if not visible or visible not in " ".join(str(spoken).casefold().split()):
                    yield (type(panel).__name__, name, row, "missing item label")


def _assert_no_altgr(*panels):
    from PyQt6.QtGui import QAction, QShortcut
    from PyQt6.QtWidgets import QAbstractButton, QWidget

    ctrl_alt = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    for panel in panels:
        actions = set(panel.findChildren(QAction))
        for widget in [panel, *panel.findChildren(QWidget)]:
            actions.update(QWidget.actions(widget))
        bindings = [(action, action.shortcuts()) for action in actions]
        bindings.extend((shortcut, shortcut.keys()) for shortcut in panel.findChildren(QShortcut))
        bindings.extend((button, [button.shortcut()]) for button in panel.findChildren(QAbstractButton))
        for owner, sequences in bindings:
            for sequence in sequences:
                for index in range(sequence.count()):
                    assert sequence[index].keyboardModifiers() & ctrl_alt != ctrl_alt, (
                        "Ctrl+Alt conflicts with AltGr", type(panel).__name__, type(owner).__name__,
                        sequence.toString(QKeySequence.SequenceFormat.PortableText),
                    )


def test_control_inventory(window, populated, app, reports):
    from tests.test_report_workspace_shell import prepare_review

    export, filters, grouping = populated
    missing = list(_unnamed(window))
    host, _, _ = prepare_review(app, window, reports)
    planner = host.report_planner
    table = planner.table.model()
    assert table.rowCount() == 5
    assert all(table.headerData(col, Qt.Orientation.Horizontal) for col in range(table.columnCount()))
    for row in range(table.rowCount()):
        for column in (planner.model.LOCATION_COLUMN, planner.model.STATUS_COLUMN):
            index = table.index(row, column)
            assert index.data() and index.data() in index.data(Qt.ItemDataRole.AccessibleTextRole)
    planner.details_button.setChecked(True)
    missing.extend(_unnamed(window))
    export.generate_html_dashboard_checkbox.setChecked(True)
    export.advanced_toggle_button.setChecked(True)
    filters.header_list.item(1).setSelected(True)
    filters.update_selected_headers()
    assert filters.selected_headers_list.count()
    grouping.part_list.item(0).setSelected(True)
    assert "Selected" in grouping.part_list.item(0).text()
    _assert_no_altgr(window, export, filters, grouping)
    for panel in (export, filters, grouping):
        panel.show()
        for index in range(filters.filter_tabs.count() if panel is filters else 1):
            if panel is filters:
                filters.filter_tabs.setCurrentIndex(index)
            app.processEvents()
            missing.extend(_unnamed(panel))
        panel.hide()
    assert not missing, "\n".join(map(str, missing))


@pytest.fixture(params=(1.25, 1.5, 2.0))
def scaled_font(request, app):
    original = app.font()
    font = app.font()
    font.setPointSizeF(original.pointSizeF() * request.param)
    app.setFont(font)
    yield QFontMetrics(font).height()
    app.setFont(original)


def test_scaled_actions_fit(scaled_font, window, panels, app):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QScrollArea
    from metroliza.ui.shortcuts import plain_text

    export, filters, grouping = panels
    host = window.launch_parsing_dialog()
    problems = []
    for panel, buttons in (
        (window, (host.directory_button, host.database_button, host.scan_button, host.parse_button,
                  host.report_planner.select_ready, window.export_button)),
        (export, (export.select_excel_button, export.filter_button, export.group_button,
                  export.close_button, export.export_button)),
        (filters, (filters.reset_button, filters.cancel_button, filters.apply_button)),
        (grouping, (grouping.create_group_button, grouping.cancel_button, grouping.use_grouping_button)),
    ):
        app.processEvents()
        size = panel.minimumSize()
        panel.resize(size)
        app.processEvents()
        assert panel.size() == size
        for button in buttons:
            text = plain_text(button.text())
            hint = button.sizeHint()
            assert button.fontMetrics().height() >= scaled_font - 1
            rect = button.rect().translated(button.mapTo(panel, QPoint()))
            # In a scrolling body the entire button must fit the viewport at once.
            scroll = next((area for area in panel.findChildren(QScrollArea)
                           if area.isAncestorOf(button)), None)
            contained = panel.rect().contains(rect)
            if scroll is not None:
                contained = scroll.widget().rect().contains(
                    button.rect().translated(button.mapTo(scroll.widget(), QPoint()))
                ) and scroll.viewport().width() >= button.width() and scroll.viewport().height() >= button.height()
            if (not button.isVisible() or button.width() < hint.width() or button.height() < hint.height()
                    or button.fontMetrics().horizontalAdvance(text) > button.width()
                    or "…" in text or not contained):
                problems.append((type(panel).__name__, text, rect.getRect(), (hint.width(), hint.height())))
    assert not problems, "\n".join(map(str, problems))


def test_part_membership_and_selection_without_color(panels, app):
    grouping = panels[-1]
    grouping.activateWindow()
    app.processEvents()
    grouping.part_list.setFocus()
    _key("End")
    _key("Space")
    item = grouping.part_list.currentItem()
    assert "Status: NOK" in item.text()
    assert "Selected parts: 1" in grouping.selection_summary_label.text()
    assert grouping.default_group in item.text()
    assert "Selected" in item.text()
    _key("Space")
    assert "Selected" not in item.text()


def test_tab_order_visible_focus_and_picker_cancel(window, app):
    _key("Ctrl+2")
    host = window.reports_workspace
    _tab_to(host.directory_button)
    before = host.directory_button.grab().toImage()
    _key("Tab")
    assert app.focusWidget() is host.archive_button
    assert host.directory_button.grab().toImage() != before
    _key("Shift+Tab")
    assert app.focusWidget() is host.directory_button
    _escape_child("Space", QFileDialog)
    assert app.focusWidget() is host.directory_button


def test_catalog_hidden_reports_and_editing(window, app, monkeypatch):
    from PyQt6.QtGui import QAction
    from metroliza.ui.shortcuts import PAGE_SHORTCUTS, WORKSPACE_SHORTCUTS

    for launcher in ("launch_csv_summary_dialog", "launch_industrial_data_dialog",
                     "launch_realtime_industrial_monitoring_dialog"):
        monkeypatch.setattr(window, launcher, lambda: None)
    assert PAGE_SHORTCUTS == ("Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5")
    for index, sequence in enumerate(PAGE_SHORTCUTS):
        _key(sequence)
        assert window.navigation_combo.currentIndex() == index
        assert sequence in window.navigation_combo.currentText()
    assert set(WORKSPACE_SHORTCUTS.values()) == {*PAGE_SHORTCUTS, "Ctrl+Shift+F", "Ctrl+Shift+T"}
    bindings = {a.shortcut().toString() for a in window.findChildren(QAction)}
    assert {"Ctrl+O", "Ctrl+I", "Ctrl+D", "Ctrl+R", "Ctrl+S", "Ctrl+E"} <= bindings
    assert not {"Ctrl+6", "Ctrl+7"} & bindings
    for sequence in ("Ctrl+6", "Ctrl+7"):
        _key(sequence)
        assert window.navigation_combo.currentIndex() == 4
    _key("Ctrl+1")
    previous = app.focusWidget()
    _key("Ctrl+F")
    assert app.focusWidget() is previous and not window.reports_workspace.isVisible()
    _key("Ctrl+2")
    _key("Ctrl+F")
    edit = window.reports_workspace.report_planner.search
    assert edit.hasFocus()
    QTest.keyClicks(edit, "edit")
    _key("Ctrl+A")
    _key("Ctrl+C")
    _key("Ctrl+X")
    assert not edit.text()
    _key("Ctrl+V")
    assert edit.text() == "edit"
    _key("Ctrl+Z")
    assert not edit.text()
    assert window.reports_workspace.scan_button.shortcut().toString().startswith("Alt+")


def test_mutations_do_not_auto_repeat(window):
    for action in (window.command_actions["review_reports"], window.command_actions["import_reports"],
                   window.legacy_command_actions["import_reports"], window.command_actions["export_workbook"]):
        assert not action.autoRepeat(), action.shortcut().toString()


def test_polish_input_and_local_column_keys(dialog, app):
    from PyQt6.QtCore import QEvent, QObject
    from PyQt6.QtGui import QInputMethodEvent

    _assert_no_altgr(dialog)
    dialog.show()
    dialog.activateWindow()
    app.processEvents()
    edit = dialog.column_search
    edit.setFocus()
    ctrl_alt = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    delivered = []

    class KeyProbe(QObject):
        def eventFilter(self, watched, event):
            if event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
                delivered.append((event.type(), event.key(), event.modifiers()))
            return False

    probe = KeyProbe()
    edit.installEventFilter(probe)
    try:
        for modifiers in (ctrl_alt, ctrl_alt | Qt.KeyboardModifier.ShiftModifier):
            for letter in "ACELNOSXZ":
                key = getattr(Qt.Key, f"Key_{letter}")
                delivered.clear()
                QTest.keyClick(edit, key, modifiers)
                assert (QEvent.Type.ShortcutOverride, key, modifiers) in delivered
                assert (QEvent.Type.KeyPress, key, modifiers) in delivered
                assert edit.hasFocus() and not dialog.selector_columns
    finally:
        edit.removeEventFilter(probe)
    # Offscreen QtTest has no Polish keyboard layout. Check Unicode input separately.
    edit.clear()
    commit = QInputMethodEvent()
    commit.setCommitString("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
    app.postEvent(edit, commit)
    app.processEvents()
    assert edit.text() == "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ"
    assert not dialog.selector_columns and dialog.isVisible()
    _key("Ctrl+A")
    _key("Backspace")
    QTest.keyClicks(edit, "er")
    assert edit.text() == "er" and not dialog.selector_columns
    _key("Ctrl+A")
    _key("Backspace")
    _key("Return")
    assert dialog.isVisible()
    dialog.available_columns_list.setFocus()
    QTest.keyClick(app.focusWidget(), Qt.Key.Key_E, ctrl_alt)
    assert not dialog.selector_columns
    _key("E")
    assert dialog.selector_columns == ["part"]
    dialog.selected_columns_list.setFocus()
    _key("R")
    assert not dialog.selector_columns
    _key("Ctrl+E")
    assert dialog.selector_columns == ["part"]
    _key("Ctrl+Shift+E")
    assert not dialog.selector_columns


@pytest.mark.parametrize("sequence", ("Delete", "Backspace", "R", "Ctrl+D"))
def test_local_group_member_keys(dialog, app, sequence):
    dialog.show()
    dialog.activateWindow()
    app.processEvents()
    dialog.group_members_list.setFocus()
    dialog.group_members_list.setCurrentRow(0)
    _key("Ctrl+Alt+R")
    assert set(dialog._temp_assignments()) == {11, 27}
    _key(sequence)
    assert set(dialog._temp_assignments()) == {27}


@pytest.fixture(params=("reports", "csv"))
def dashboard(request, tmp_path):
    if request.param == "reports":
        from tests.test_export_html_dashboard import _write_minimal_export_dashboard

        return _write_minimal_export_dashboard(tmp_path)
    from tests.test_dashboard_presentation import _csv_manifest, _render_csv_html

    return _render_csv_html(_csv_manifest(), asset_directory_name="assets")


def test_dashboard_keyboard_contract(dashboard):
    import re

    assert '<a class="skip-link" href="#dashboard-content">' in dashboard
    assert '<main id="dashboard-content" tabindex="-1">' in dashboard
    assert 'aria-expanded="false" aria-controls="dashboard-visual-customize"' in dashboard
    assert 'aria-label="Point search results" tabindex="0"' in dashboard
    assert 'aria-label="Point search matches" tabindex="0"' in dashboard
    assert "event.getModifierState('AltGraph')" in dashboard
    for dialog_id in ("dashboard-visual-dialog", "chart-lightbox"):
        markup = re.search(fr'<dialog id="{dialog_id}"[^>]+>', dashboard)[0]
        assert 'aria-label="' in markup and 'tabindex="-1"' in markup
        assert 'aria-modal="true"' in markup
        assert f'aria-haspopup="dialog" aria-controls="{dialog_id}"' in dashboard
    assert "event.key === 'Escape'" in dashboard
    assert "event.key !== 'Tab'" in dashboard
    assert "event.shiftKey" in dashboard and "dialog.querySelectorAll(" in dashboard
    assert "dialog.showModal()" in dashboard and "dialog.addEventListener('close'" in dashboard
    assert "opener.focus(" in dashboard
    assert "openDashboardDialog(dialog, openButton)" in dashboard
    assert "openDashboardDialog(lightbox," in dashboard
    assert "document.addEventListener('keydown'" not in dashboard


def test_dashboard_non_color_and_selection(dashboard):
    assert 'role="status"' in dashboard
    assert 'class="visual-color-chip-label">' in dashboard
    assert 'data-dashboard-point-summary>None selected' in dashboard
    assert "button.setAttribute('aria-current'" in dashboard
    assert "Selected: " in dashboard
    assert '.theme-option[aria-pressed="true"]' in dashboard
    assert "prefers-reduced-motion: reduce" in dashboard
    assert "behavior: reduced ? 'auto' : 'smooth'" in dashboard
    assert "chip.setAttribute('aria-pressed'" in dashboard
    if 'id="production-dashboard-charts"' in dashboard:
        assert "<summary>Attention needed (1)</summary>" in dashboard
        assert "Specification limits missing: Cpk unavailable." in dashboard


def test_dashboard_navigation_and_text_status(tmp_path):
    from tests.test_export_html_dashboard import _write_minimal_export_dashboard

    page = _write_minimal_export_dashboard(tmp_path)
    assert 'class="section-chip" href="#section-001">Diameter / X</a>' in page
    assert 'id="section-001"' in page and 'Grouping: on' in page
    assert 'data-lightbox-route="image"' in page and 'data-lightbox-route="plotly"' in page
    assert "The interactive chart could not be loaded" in page
    assert 'aria-haspopup="dialog"' in page
    assert 'class="section-nav" aria-label=' in page
    assert 'role="button"' not in page.split('section-chip--back" href=', 1)[1].split('>', 1)[0]


@pytest.mark.parametrize("opener,child", (("filter_button", "filter_window"), ("group_button", "grouping_window")))
def test_scope_dialog_returns_to_invoker(window, app, monkeypatch, opener, child):
    from metroliza.ui.data_grouping import DataGrouping
    from metroliza.ui.export_dialog import ExportDialog
    from metroliza.ui.filter_dialog import FilterDialog

    monkeypatch.setattr(FilterDialog, "populate_list_widgets", lambda self: None)
    monkeypatch.setattr(DataGrouping, "_start_background_load", lambda self: None)
    export = ExportDialog(window, "source.sqlite3")
    export.show()
    export.activateWindow()
    app.processEvents()
    try:
        button = getattr(export, opener)
        _tab_to(button)
        _key("Space")
        editor = getattr(export, child)
        assert editor.isActiveWindow() and app.focusWidget().window() is editor
        _key("Esc")
        assert not editor.isVisible()
        QTest.qWait(20)
        assert app.focusWidget() is button
    finally:
        export.close()


def test_dialog_tab_cycle_and_escape():
    from metroliza.charts.dashboard_html_controls import render_dashboard_component_keys_js
    from tests.test_dashboard_presentation import _node

    driver = r"""
    const source = JSON.parse(require("fs").readFileSync(0, "utf8"));
    const run = new Function(source + `
      const listeners = {};
      const control = name => ({
        name, isConnected: true, tabIndex: 0, focus() { document.activeElement = this; },
        getClientRects() { return [1]; }, matches() { return false; }
      });
      const opener = control("opener"), first = control("first"), last = control("last");
      const hidden = {...control("hidden"), getClientRects() { return []; }};
      global.getComputedStyle = () => ({ visibility: "visible" });
      global.document = {activeElement: opener, body: {}};
      const dialog = {
        addEventListener(type, cb) { listeners[type] = cb; },
        querySelectorAll() { return [hidden, first, last, hidden]; },
        contains(target) { return [first,last].includes(target); },
        showModal() { this.open = true; },
        close() { this.open = false; document.activeElement = document.body; listeners.close(); }
      };
      openDashboardDialog(dialog, opener);
      const states = [document.activeElement.name];
      for (const [key, shiftKey] of [["Tab", true], ["Tab", false], ["Escape", false]]) {
        listeners.keydown({key, shiftKey, preventDefault() {}, target: document.activeElement});
        states.push(document.activeElement.name);
      }
      return states;
    `);
    process.stdout.write(JSON.stringify(run()));
    """
    assert _node(driver, render_dashboard_component_keys_js()) == ["first", "last", "first", "opener"]


def _escape_child(sequence, dialog_type):
    previous = QApplication.activeModalWidget()
    seen = []

    def cancel():
        dialog = QApplication.activeModalWidget()
        if dialog is not None and dialog is not previous:
            seen.append(type(dialog))
            QTest.keyClick(dialog, Qt.Key.Key_Escape)

    timer = QTimer()
    timer.timeout.connect(cancel)
    timer.start(30)
    try:
        _key(sequence)
        if not seen:
            QTest.qWait(200)  # Qt mnemonics use animateClick.
    finally:
        timer.stop()
    assert seen == [dialog_type]
    QTest.qWait(20)


@pytest.mark.parametrize("sequence", ("Ctrl+O", "Ctrl+Shift+D"))
def test_home_picker_returns_to_invoker(window, app, sequence):
    _tab_to(window.home_next_action)
    _escape_child(sequence, QFileDialog)
    assert app.focusWidget() is window.home_next_action


@pytest.mark.parametrize("sequence", ("Space", "Alt+B", "Ctrl+D"))
def test_export_database_picker_returns_to_invoker(window, app, sequence):
    from metroliza.ui.export_dialog import ExportDialog

    export = ExportDialog(window, "source.sqlite3")
    export.show()
    export.activateWindow()
    app.processEvents()
    try:
        _tab_to(export.select_db_button)
        _escape_child(sequence, QFileDialog)
        assert app.focusWidget() is export.select_db_button
    finally:
        export.close()


@pytest.mark.parametrize("pane", ("part_list", "groups_list"))
def test_group_name_prompt_returns_to_invoking_list(panels, app, pane):
    grouping = panels[-1]
    grouping.activateWindow()
    app.processEvents()
    invoking_list = getattr(grouping, pane)
    _tab_to(invoking_list)
    _key("Home")
    if not invoking_list.selectedItems():
        _key("Space")
    _escape_child("Return", QInputDialog)
    assert app.focusWidget() is invoking_list


def test_progress_names_and_focus_on_completion(window, app):
    from metroliza.ui.worker_progress_dialog import create_worker_progress_dialog, dismiss_worker_progress_dialog

    _tab_to(window.home_next_action)
    progress, status, bar, _ = create_worker_progress_dialog(
        window, window_title="Import reports", initial_status_text="Reading reports", on_cancel=lambda: None,
    )
    progress.show()
    app.processEvents()
    _assert_no_altgr(progress)
    missing = list(_unnamed(progress))
    names = (status.accessibleName(), bar.accessibleName())
    dismiss_worker_progress_dialog(progress)
    app.processEvents()
    assert app.focusWidget() is window.home_next_action
    assert not missing and all("Import reports" in name for name in names), (missing, names)


def test_result_message_action_names(window, app):
    from metroliza.ui.export_dialog import show_export_result_message

    show_export_result_message(window, "warning", "Export warning", "No data",
                               diagnostics="Synthetic warning", modeless=True)
    app.processEvents()
    result = next(child for child in window.findChildren(QMessageBox) if child.isVisible())
    try:
        _assert_no_altgr(result)
        assert not list(_unnamed(result))
    finally:
        QTest.keyClick(result, Qt.Key.Key_Escape)


@pytest.mark.parametrize("key", (Qt.Key.Key_Delete, Qt.Key.Key_Backspace))
def test_holding_member_removal_does_not_repeat(dialog, app, key):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent

    dialog.show()
    dialog.activateWindow()
    app.processEvents()
    members = dialog.group_members_list
    members.setFocus()
    members.setCurrentRow(0)
    assert members.hasFocus()
    app.sendEvent(members, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, "", True, 2))
    assert set(dialog._temp_assignments()) == {11, 27}


def test_filter_selection_rejects_repeated_delete(panels, app):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QKeyEvent

    _, filters, grouping = panels
    grouping.hide()
    filters.activateWindow()
    headers = filters.selected_headers_list
    for index in range(filters.filter_tabs.count()):
        filters.filter_tabs.setCurrentIndex(index)
        if headers.isVisible():
            break
    filters.header_list.addItem("Width")
    filters.header_list.item(0).setSelected(True)
    filters.update_selected_headers()
    headers.setFocus()
    app.processEvents()
    assert headers.hasFocus() and headers.count() == 1
    headers.item(0).setSelected(True)
    app.sendEvent(headers, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete,
                                    Qt.KeyboardModifier.NoModifier, "", True, 2))
    assert headers.count() == 1
    _key("Delete")
    assert headers.count() == 0


def test_tab_reveals_scaled_report_actions(scaled_font, window, reports, app):
    source, db = reports
    assert window.set_directory(str(source)) and window.set_db_file(str(db))
    window.resize(window.minimumSize())
    _key("Ctrl+2")
    host = window.reports_workspace
    for target in (host.directory_button, host.database_button, host.scan_button):
        _tab_to(target)
        assert target.visibleRegion().boundingRect().contains(target.rect()), (target.text(), target.visibleRegion().boundingRect())
    _key("Ctrl+F")
    edit = host.report_planner.search
    assert edit.hasFocus() and edit.visibleRegion().boundingRect().contains(edit.rect())


def test_tab_reveals_scaled_dialog_actions(scaled_font, panels, app):
    export, filters, grouping = panels
    for panel, buttons in (
        (grouping, (grouping.part_list, grouping.create_group_button, grouping.cancel_button)),
        (filters, (filters.reset_button, filters.cancel_button, filters.apply_button)),
        (export, (export.select_db_button, export.select_excel_button, export.filter_button,
                  export.group_button, export.close_button)),
    ):
        panel.resize(panel.minimumSize())
        panel.activateWindow()
        app.processEvents()
        for button in buttons:
            _tab_to(button)
            if button is grouping.part_list:
                _key("Home")
                if not button.selectedItems():
                    _key("Space")
                continue
            assert button.visibleRegion().boundingRect().contains(button.rect()), (
                button.text(), button.visibleRegion().boundingRect(), button.rect(),
            )
        panel.hide()


def test_reused_export_returns_to_latest_invoker(window, app, tmp_path):
    assert window.set_db_file(str(tmp_path / "source.sqlite3"))
    _key("Ctrl+2")
    _tab_to(window.export_button)
    _key("Space")
    export = window.export_dialog
    assert app.activeWindow() is export
    window.activateWindow()
    app.processEvents()
    _tab_to(window.reports_workspace.directory_button)
    _key("Ctrl+E")
    assert app.activeWindow() is export
    _key("Ctrl+W")
    assert app.focusWidget() is window.reports_workspace.directory_button


def test_expanded_diagnostic_details_have_name(window, app):
    from PyQt6.QtWidgets import QTextEdit
    from metroliza.ui.export_dialog import show_export_result_message

    show_export_result_message(window, "warning", "Export warning", "No data",
                               diagnostics="Synthetic warning", modeless=True)
    app.processEvents()
    result = next(child for child in window.findChildren(QMessageBox) if child.isVisible())
    result.activateWindow()
    app.processEvents()
    try:
        details = next(button for button in result.buttons() if "Details" in button.text())
        _tab_to(details)
        _key("Space")
        assert result.findChild(QTextEdit).isVisible()
        _assert_no_altgr(result)
        assert not list(_unnamed(result))
    finally:
        QTest.keyClick(result, Qt.Key.Key_Escape)
