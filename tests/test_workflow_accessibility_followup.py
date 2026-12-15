"""Regression controls for the #946 workflow review."""
import re

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QAction, QKeyEvent, QKeySequence, QShortcut
from PyQt6.QtWidgets import QMessageBox, QPushButton, QWidget

from metroliza.ui.shortcuts import plain_text
from tests import test_workflow_accessibility as workflow
from tests.test_workflow_accessibility import (
    app as app, dialog as dialog, populated as populated, private_config as private_config,
    report_database as report_database, window as window,
)


def test_preview_name_tracks_start_and_cancel(populated):
    _, filters, _ = populated
    filters.typed_mode_button.click()
    filters.expression_input.setText('Ref = "001"')
    button = filters.typed_preview_button
    states = []
    for step in range(3):
        if step:
            button.click()
        caption = plain_text(button.text())
        states.append((caption, button.accessibleName() or caption))
    assert [caption for caption, _ in states] == ["Preview rows…", "Cancel preview", "Preview rows…"]
    assert all(caption == name for caption, name in states), states


@pytest.mark.parametrize("kind", ["action", "shortcut", "button"])
def test_altgr_check_detects_conflicting_binding(dialog, kind):
    # Also inspect alternate sequences and every stroke in a chord.
    bad = QKeySequence("F9, Ctrl+Alt+L")
    if kind == "action":
        owner = QAction(dialog)
        owner.setShortcuts([QKeySequence("F8"), QKeySequence("F9, Ctrl+Alt+Shift+L")])
        dialog.addAction(owner)
    elif kind == "shortcut":
        owner = QShortcut(dialog)
        owner.setKeys([QKeySequence("F8"), bad])
    else:
        owner = QPushButton("Test", dialog)
        owner.setShortcut(bad)
    with pytest.raises(AssertionError, match="Ctrl\\+Alt"):
        workflow._assert_no_altgr(dialog)


def test_dialog_radio_wrap_and_failed_open_cleanup():
    from metroliza.charts.dashboard_html_controls import render_dashboard_component_keys_js
    from tests.test_dashboard_presentation import _node

    driver = r"""
    const source = JSON.parse(require("fs").readFileSync(0, "utf8"));
    const run = new Function(source + `
      const listeners = new Map();
      const control = id => ({
        id, isConnected: true, tabIndex: 0, focus() { document.activeElement = this; },
        getClientRects() { return [1]; }, matches() { return false; }
      });
      const radio = (id, name, checked) => ({...control(id), type: 'radio', name, checked});
      const opener = control("opener"), a = radio("a", "mode", false), b = radio("b", "mode", true);
      const c = radio("c", "size", true), d = radio("d", "size", false);
      const nodes = [a, b, control("middle"), c, d];
      global.getComputedStyle = () => ({ visibility: "visible" });
      global.document = {activeElement: opener, body: {}};
      const dialog = {
        addEventListener(type, cb, options) {
          listeners.set(cb, type);
          options.signal?.addEventListener('abort', () => listeners.delete(cb));
        },
        querySelectorAll() { return nodes; },
        showModal() { throw new Error("blocked"); }
      };
      try { openDashboardDialog(dialog, opener); } catch (e) { if (e.message !== "blocked") throw e; }
      const leaked = [...listeners.values()];
      dialog.showModal = function () { this.open = true; };
      openDashboardDialog(dialog, opener);
      const states = [document.activeElement.id];
      function tab(shiftKey) {
        for (const [cb, type] of listeners) {
          if (type === 'keydown') cb({key: 'Tab', shiftKey, preventDefault() {}});
        }
        states.push(document.activeElement.id);
      }
      tab(true);
      tab(false);
      a.checked = true;
      b.checked = false;
      c.focus();
      tab(false);
      c.checked = false;
      tab(true);
      return {leaked, states};
    `);
    process.stdout.write(JSON.stringify(run()));
    """
    assert _node(driver, render_dashboard_component_keys_js()) == {
        "leaked": [], "states": ["b", "c", "b", "a", "c"],
    }


def test_label_in_name_with_data(window, populated, app):
    from metroliza.ui.export_dialog import show_export_result_message

    export, _, _ = populated
    assert window.home_archive_action.isVisible()
    issues = list(workflow._unnamed(window))
    planner = window.launch_parsing_dialog().report_planner
    app.processEvents()
    assert planner.select_ready.text() == "Zaznacz widoczne (0)"
    issues.extend(workflow._unnamed(window))
    export.show()
    for expanded in (True, False):
        export.advanced_toggle_button.setChecked(expanded)
        app.processEvents()
        issues.extend(workflow._unnamed(export))
    export.hide()
    show_export_result_message(window, "warning", "Export warning", "No data",
                               diagnostics="Synthetic warning", modeless=True)
    app.processEvents()
    result = next(child for child in window.findChildren(QMessageBox) if child.isVisible())
    try:
        issues.extend(workflow._unnamed(result))
    finally:
        result.close()
    assert not issues, "\n" + "\n".join(map(str, issues))


def test_inventory_checks_buddy_fallback_roles_and_visible_label(app):
    from PyQt6.QtWidgets import QLabel, QLineEdit

    panel = QWidget()
    label = QLabel("Sample &number:", panel)
    edit = QLineEdit(panel)
    assert list(workflow._unnamed(panel))
    label.setBuddy(edit)
    assert not list(workflow._unnamed(panel))
    for name in ("Line edit", "Report ID"):
        edit.setAccessibleName(name)
        assert list(workflow._unnamed(panel))
    edit.setAccessibleName("Sample number for report")
    assert not list(workflow._unnamed(panel))
    label.setBuddy(None)
    edit.setAccessibleName("Line edit")
    assert list(workflow._unnamed(panel))


def test_held_backspace_edits_filter_text(populated, app):
    _, filters, _ = populated
    filters.show()
    filters.activateWindow()
    edit = filters.expression_input
    edit.setText("ABC")
    edit.setFocus()
    app.processEvents()
    assert edit.hasFocus()
    app.sendEvent(edit, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace,
                                  Qt.KeyboardModifier.NoModifier, "", True, 1))
    assert edit.text() == "AB"


def test_held_enter_and_unrelated_delete_are_not_swallowed(dialog, app):
    from metroliza.shared.list_selection_utils import GroupingShortcutBindings

    calls = []
    edit = dialog.column_search
    dialog.show()
    dialog.activateWindow()
    edit.setFocus()
    app.processEvents()
    assert edit.hasFocus()
    bindings = GroupingShortcutBindings(focused_line_edits=[(edit, lambda: calls.append("enter"))])

    def repeat(key):
        return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, "", True, 2)

    assert bindings.handle_key_press(repeat(Qt.Key.Key_Return))
    assert calls == ["enter"]
    assert not bindings.handle_key_press(repeat(Qt.Key.Key_Delete))



def test_held_enter_on_group_lists_acts_once(app):
    from PyQt6.QtWidgets import QListWidget
    from metroliza.shared.list_selection_utils import GroupingShortcutBindings

    calls = []
    source, groups = QListWidget(), QListWidget()
    bindings = GroupingShortcutBindings(
        source_list=source, groups_list=groups,
        create_group=lambda: calls.append("create"), rename_group=lambda: calls.append("rename"),
    )

    def key(repeat):
        return QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "", repeat, 1)

    for widget, name in ((source, "create"), (groups, "rename")):
        widget.show()
        widget.activateWindow()
        widget.setFocus()
        app.processEvents()
        assert widget.hasFocus()
        calls.clear()
        assert bindings.handle_key_press(key(False))
        assert bindings.handle_key_press(key(True))
        assert bindings.handle_key_press(key(True))
        assert calls == [name]
        widget.hide()

def test_focus_style_for_workflow_controls(window, populated, app):
    from metroliza.ui.export_dialog import show_export_result_message
    from metroliza.ui.ui_foundation import metroliza_stylesheet
    from metroliza.ui.ui_theme_tokens import theme_tokens

    export, filters, grouping = populated
    export.advanced_toggle_button.setChecked(True)
    window.launch_parsing_dialog()
    show_export_result_message(window, "warning", "Export warning", "No data",
                               diagnostics="Synthetic warning", modeless=True)
    app.processEvents()
    result = next(child for child in window.findChildren(QMessageBox) if child.isVisible())
    try:
        next(button for button in result.buttons() if "Details" in button.text()).click()
        app.processEvents()
        kinds = {}
        for panel in (window, export, filters, grouping, result):
            for widget in panel.findChildren(QWidget):
                if (widget.window() is panel and widget.focusPolicy() != Qt.FocusPolicy.NoFocus
                        and widget.focusProxy() is None):
                    kinds.setdefault(widget.metaObject().className(), widget)
        assert {"QPushButton", "QLineEdit", "QTabBar", "QListWidget", "QScrollArea", "QPlainTextEdit"} <= kinds.keys()
        for dark in (True, False):
            focus_color = theme_tokens(dark_mode=dark)["FOCUS_RING"]
            rules = re.findall(r"([^{}]+)\{([^{}]*)\}", metroliza_stylesheet(dark))
            selectors = {selector.strip() for group, body in rules for selector in group.split(",")
                         if f"border: 2px solid {focus_color}" in body}
            missing = [kind for kind, widget in kinds.items() if not any(
                widget.inherits(selector.split(":")[0]) for selector in selectors if selector.endswith(":focus")
            )]
            assert not missing, [(kind, kinds[kind].objectName(), kinds[kind].focusPolicy(),
                                  type(kinds[kind].window()).__name__) for kind in missing]
    finally:
        result.close()
