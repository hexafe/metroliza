"""Issue 955. Exercise real Help routes, state transitions and safety boundaries."""

import ast
import os
from pathlib import Path
import re
import subprocess
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QDesktopServices, QKeySequence
from PyQt6.QtWidgets import QLabel, QMessageBox, QWidget
import pytest

from metroliza.app import version
from metroliza.app.workspace_file import PreparedWorkspace, SavedWorkspace
from metroliza.ui import help_menu
from metroliza.ui.main_window import MainWindow
from metroliza.ui.offline_manual_dialog import OfflineManualDialog
from metroliza.ui.ui_preferences import UiPreferences
from tests.qt_key_input import press_key
from tests.test_offline_manual import _stage_package


ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "src/metroliza/ui"
PAGES = {
    "home": "main_window", "reports": "parsing", "csv_summary": "csv_summary",
    "industrial_data": "industrial_data", "realtime_monitor": "realtime_industrial_monitoring",
    "parser_profiles": "parser_profiles", "tools": "metadata_enrichment", "receptury": "recipes",
}
# Independent inventory of the shell's launchers and the next step windows.
DIALOGS = {
    "_ReportOperations": "parsing",
    "ModifyDB": "modify_database",
    "CharacteristicMappingDialog": "characteristic_name_matching",
    "CharacteristicAliasEditorDialog": "characteristic_name_matching",
    "ExportDialog": "export_overview",
    "FilterDialog": "export_filtering",
    "DataGrouping": "export_grouping",
    "ReportGroupingRulesDialog": "grouping_rules",
    "DashboardVisualOptionsDialog": "dashboard_visuals",
    "DashboardInteractivityOptionsDialog": "dashboard_visuals",
    "DashboardPopulationLayerOptionsDialog": "group_analysis",
    "MetricSelectionDialog": "csv_metrics",
    "MetricLimitsDialog": "csv_metrics",
    "ColumnTypesDialog": "csv_metrics",
    "TabularAnalyticsFilterDialog": "csv_filter",
    "TabularTypedFilterDialog": "csv_filter",
    "TabularAnalyticsGroupingDialog": "csv_grouping",
    "IndustrialDataDialog": "industrial_data",
    "IndustrialAnalyticsFilterDialog": "production_filters",
    "IndustrialSourceProfilesDialog": "industrial_sources",
    "IndustrialSyncDialog": "industrial_sync",
    "IndustrialSqlQueryDialog": "industrial_sql",
    "IndustrialFilterDialog": "industrial_filters",
    "IndustrialGroupingDialog": "industrial_grouping",
    "IndustrialLinkingDialog": "industrial_links",
    "IndustrialExportDialog": "industrial_export",
    "RealtimeIndustrialMonitoringDialog": "realtime_industrial_monitoring",
    "ParserPluginWizardDialog": "parser_profiles",
    "RecipeEditor": "recipe_editor",
    "DatabaseRestoreDialog": "database_copy",
    "AnalysisHistoryDialog": "analysis_history",
    "BundleVerificationDialog": "verify_bundle",
    "SafeBugReportDialog": "diagnostic_zip",
    "IncidentDialog": "diagnostic_incidents",
}


@pytest.fixture
def shell(qapplication_session, tmp_path):
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)
    window = MainWindow("synthetic", None, ui_preferences=UiPreferences(settings))
    window.show()
    qapplication_session.processEvents()
    yield window
    window.close()
    window.deleteLater()


def test_each_shell_page_routes_one_visible_action_and_f1(shell, qapplication_session, monkeypatch):
    opened = []
    monkeypatch.setitem(MainWindow.setup_menu_actions.__globals__["build_help_menu"].__globals__,
                        "open_manual", lambda parent, key: opened.append((parent, key)))
    ids = [shell.navigation_combo.itemData(i) for i in range(shell.workspace_stack.count())]
    assert ids == list(PAGES)
    for page in ids:
        shell._show_workspace_page(page)
        action, = [a for a in shell.help_menu.actions() if a.shortcut() == QKeySequence("F1")]
        assert action.isVisible() and action.isEnabled() and action in shell.actions()
        press_key(qapplication_session, shell, "F1")
        action.trigger()
        assert opened[-2:] == [(shell, PAGES[page])] * 2
    assert help_menu.WORKSPACE_MANUALS == PAGES


def _tree(module):
    return ast.parse((UI / f"{module}.py").read_text(encoding="utf-8"))


def test_every_primary_dialog_registers_its_manual():
    registered = {}
    for path in UI.glob("*.py"):
        tree = _tree(path.stem)
        for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            menus = [call for call in ast.walk(cls) if isinstance(call, ast.Call)
                     and getattr(call.func, "id", "") == "attach_help_menu_to_layout"]
            if not menus:
                continue
            menu, = menus
            if cls.name == "IndustrialAnalyticsDialog":
                # Both source kinds are exercised with real F1 in test_industrial_analytics_dialog.
                assert any(kw.arg == "f1_manual" for kw in menu.keywords)
                continue
            entries = ast.literal_eval(menu.args[2])
            assert all(label and key in help_menu.MANUAL_ANCHORS for label, key in entries)
            registered[cls.name] = entries[0][1]
            if cls.name == "ExportDialog":
                assert "group_analysis" in dict(entries).values()
    assert registered == DIALOGS


def test_production_filter_help_is_a_real_dialog_action(qapplication_session, monkeypatch):
    from metroliza.ui.industrial_analytics_filter_dialog import IndustrialAnalyticsFilterDialog

    dialog = IndustrialAnalyticsFilterDialog()
    opened = []
    monkeypatch.setattr(help_menu, "open_manual", lambda parent, key: opened.append((parent, key)))
    try:
        dialog.show()
        bar = dialog.layout().menuBar()
        assert bar and bar.isVisible()
        action, = bar.actions()[0].menu().actions()
        press_key(qapplication_session, dialog, "F1")
        action.trigger()
        assert opened == [(dialog, "production_filters")] * 2
    finally:
        dialog.close()


def test_staged_build_opens_every_matching_heading_offline(tmp_path, monkeypatch, qapplication_session):
    _, identity = _stage_package(ROOT, tmp_path, monkeypatch)
    external = []
    views = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: external.append(url) or True)

    def inspect_section(dialog):
        dialog.show()
        qapplication_session.processEvents()
        block = dialog.browser.textCursor().block()
        assert block.blockFormat().headingLevel() > 0
        assert dialog.browser.viewport().rect().intersects(dialog.browser.cursorRect())
        assert dialog.status.isHidden()
        anchor = re.sub(r"[^\w -]", "", block.text().strip().lower()).replace(" ", "-")
        views.append((dialog._manual.provenance, dialog._page, anchor))
        dialog.close()

    monkeypatch.setattr(OfflineManualDialog, "exec", inspect_section)
    owner = QWidget()
    for key in help_menu.MANUAL_RELATIVE_PATHS:
        assert help_menu.open_manual(owner, key)
        assert not external, key
        path = help_menu.manual_path(key).relative_to(help_menu.USER_MANUAL_ROOT).as_posix()
        assert views.pop() == (identity, path, help_menu.MANUAL_ANCHORS[key]), key
    assert help_menu.MANUAL_ANCHORS.keys() == help_menu.MANUAL_RELATIVE_PATHS.keys()


def test_source_and_versioned_fallback_never_mix_manual_builds(tmp_path, monkeypatch, qapplication_session):
    opened = []
    local = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    monkeypatch.setattr(OfflineManualDialog, "exec", lambda dialog: local.append(dialog._page))
    owner = QWidget()
    assert help_menu.open_manual(owner, "parsing")
    assert local == ["parsing.md"] and not opened
    directory, identity = _stage_package(ROOT, tmp_path, monkeypatch)
    (directory / "parsing.md").write_text("corrupt", encoding="utf-8")
    assert help_menu.open_manual(owner, "parsing")
    assert local == ["parsing.md"]
    fallback, = opened
    target = urlsplit(fallback)
    assert f"/blob/{identity.git_sha}/docs/user_manual/parsing.md" in target.path
    assert parse_qs(target.query)["version"] == [identity.release_label]
    assert target.fragment == "review-and-select"


def test_online_manual_links_include_app_version():
    from metroliza.exporting.group_analysis_writer import GROUP_ANALYSIS_MANUAL_PDF_GITHUB_URL

    urls = [help_menu.manual_url(key) for key in help_menu.MANUAL_RELATIVE_PATHS]
    urls.append(GROUP_ANALYSIS_MANUAL_PDF_GITHUB_URL)
    for url in urls:
        target = urlsplit(url)
        assert parse_qs(target.query).get("version") == [version.VERSION_LABEL]
        assert f"/blob/{help_menu.DEFAULT_RELEASE_DOCS_REF}/" in target.path


def test_pinned_online_sections_exist_in_the_matching_release():
    pin = help_menu.DEFAULT_RELEASE_DOCS_REF
    available = subprocess.run(
        ["git", "cat-file", "-e", f"{pin}^{{commit}}"], cwd=ROOT, capture_output=True, check=False,
    )
    if available.returncode:
        message = f"Pinned manual commit {pin} is missing. Fetch its history to verify the online headings."
        if "CI" in os.environ:
            pytest.fail(message)
        pytest.skip(message)

    def pinned_text(path):
        return subprocess.check_output(["git", "show", f"{pin}:{path}"], cwd=ROOT, text=True)

    metadata = ast.parse(pinned_text("src/metroliza/app/version.py"))
    label, = (ast.literal_eval(node.value) for node in metadata.body if isinstance(node, ast.Assign)
              and getattr(node.targets[0], "id", None) == "RELEASE_VERSION")
    assert label == version.VERSION_LABEL
    for key, path in help_menu.MANUAL_RELATIVE_PATHS.items():
        anchor = urlsplit(help_menu.manual_url(key)).fragment
        headings = re.findall(r"^#+ (.+)$", pinned_text(path), re.MULTILINE)
        assert anchor in {re.sub(r"[^\w -]", "", h.lower().strip()).replace(" ", "-") for h in headings}, key


def test_all_ui_disables_supply_a_reason():
    # Cover conditional transitions, aliases and setDisabled as well as literal False.
    missing = []
    for path in sorted(UI.glob("*.py")):
        if path.stem == "control_state":
            continue
        tree = _tree(path.stem)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("setEnabled", "setDisabled"):
                missing.append(f"{path.name}:{node.lineno} {ast.unparse(node)}")
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "set_available":
                if len(node.args) == 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value is True:
                    continue
                if len(node.args) != 3 or (isinstance(node.args[2], ast.Constant)
                                          and not str(node.args[2].value or "").strip()):
                    missing.append(f"{path.name}:{node.lineno} missing reason")
    assert not missing, f"{len(missing)} unguarded transitions: {missing[:12]}"


def test_disabled_reasons_follow_report_inputs_and_recover(shell, tmp_path):
    reports = shell.reports_workspace
    assert not reports.database_button.isEnabled()
    assert "source" in reports.database_button.toolTip().lower()
    assert "database" in shell.export_button.toolTip().lower()
    assert shell.set_directory(str(tmp_path))
    assert reports.database_button.isEnabled()
    assert "source" not in reports.database_button.toolTip().lower()
    assert "database" in reports.scan_button.toolTip().lower()
    assert shell.set_db_file(str(tmp_path / "target.db"))
    assert reports.scan_button.isEnabled() and shell.export_button.isEnabled()
    assert "Ctrl+E" in shell.export_button.toolTip()
    assert "select a database" not in shell.export_button.toolTip().lower()


def test_invalid_filter_explains_the_actual_error_and_clears_it(qapplication_session):
    from metroliza.ui.industrial_analytics_filter_dialog import IndustrialAnalyticsFilterDialog

    dialog = IndustrialAnalyticsFilterDialog()
    dialog.source_profile_ids_field.setText("bad")
    message = dialog.validation_error_label.text()
    assert not dialog.apply_button.isEnabled() and message
    assert message in dialog.apply_button.toolTip()
    dialog.source_profile_ids_field.clear()
    assert dialog.apply_button.isEnabled() and message not in dialog.apply_button.toolTip()
    dialog.close()


# Persistent changes, lost drafts, source load and replacement prompts. No wipe-database
# command exists. Restore creates a separate copy. Selection resets do not erase records.
RISKS = {
    ("analysis_history_dialog", "delete_entry"): "Source data and output files will be kept",
    ("analysis_history_dialog", "collect_output_consent"): "overwrites its previous contents",
    ("workspace_files", "_apply"): "unsaved grouping draft",
    ("main_window", "_resolve_realtime_session_before_discard"): "removing the session",
    ("main_window", "_report_selection_change_allowed"): "discards unsaved report metadata",
    ("data_grouping", "delete_group"): "return its records",
    ("tabular_analytics_grouping_dialog", "delete_group"): "return its rows",
    ("characteristic_mapping_dialog", "delete_mapping"): "no longer be applied to future work",
    ("characteristic_mapping_dialog", "_confirm_alias_import"): "overwrites saved name matches",
    ("characteristic_mapping_dialog", "_resolve_alias_conflict"): "saved rows will use the selected common name",
    ("modify_db", "confirm_and_apply_changes"): "save includes all pending changes",
    ("modify_db", "_confirm_stored_ocr"): "stored OCR suggestion",
    ("report_planner", "_choose_copy_scope"): "existing manual corrections may be overwritten",
    ("export_dialog", "_choose_output_collision"): "overwrites existing outputs",
    ("industrial_analytics_dialog", "_choose_tabular_output"): "nadpisze istniejące wyniki",
    ("filter_dialog", "_save_filter_draft"): "previous conditions will be lost",
    ("export_dialog", "_store_option_profile"): "previous settings will be lost",
    ("dashboard_visual_options_dialog", "_delete_theme"): "remove this saved theme from your library",
    ("dashboard_visual_options_dialog", "_update_theme"): "replace the previous settings",
    ("industrial_data_dialog", "_resolve_temporary_cache_before_discard"): "removing the temporary files",
    ("industrial_sync_dialog", "_start_oznak_operation"): "large local SQLite cache",
    ("industrial_source_profiles_dialog", "save_source"): "future fetches will use the new settings",
    ("industrial_sync_dialog", "forget_saved_credentials"): "sign in again",
    ("industrial_linking_dialog", "clear_selected_manual_link"): "remove this report's manual association",
    ("industrial_linking_dialog", "link_selected_records"): "replace the report's current production link",
    ("parser_plugin_wizard", "_restore_profile"): "kept as a backup",
    ("safe_bugreport_dialog", "clear_history"): "delete the recorded local activity",
    ("bom_manager", "delete_bom_entry"): "permanently delete",
}


def _prompt_text(method, expression):
    """Follow local message variables, including appended preview notices."""
    literals = []
    for node in ast.walk(expression):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals.append(node.value)
        if isinstance(node, ast.Name):
            for statement in ast.walk(method):
                if not isinstance(statement, (ast.Assign, ast.AugAssign)) or statement.lineno >= node.lineno:
                    continue
                target = statement.targets[0] if isinstance(statement, ast.Assign) else statement.target
                if isinstance(target, ast.Name) and target.id == node.id:
                    literals.append(_prompt_text(method, statement.value))
    return " ".join(literals).casefold()


def _confirmation(method, monkeypatch):
    calls = [node for node in ast.walk(method) if isinstance(node, ast.Call)]
    direct = [call for call in calls if ast.unparse(call.func) in {
        "confirm_change", "QMessageBox.question", "QtWidgets.QMessageBox.question",
    }]
    if direct:
        prompt, = direct
        if ast.unparse(prompt.func) == "confirm_change":
            from metroliza.ui.confirmations import confirm_change

            ask = Mock(return_value=QMessageBox.StandardButton.No)
            monkeypatch.setattr(QMessageBox, "question", ask)
            message = _prompt_text(method, prompt.args[2])
            assert not confirm_change(None, "Title", message)
            assert ask.call_args.args[2] == message
            assert ask.call_args.args[4] == QMessageBox.StandardButton.No
        else:
            assert ast.unparse(prompt.args[4]) in {
                "QMessageBox.StandardButton.No", "QMessageBox.StandardButton.Cancel",
                "QtWidgets.QMessageBox.StandardButton.No", "QtWidgets.QMessageBox.StandardButton.Cancel",
            }
        return [_prompt_text(method, prompt.args[2])]

    box, = [node.targets[0].id for node in ast.walk(method) if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == "QMessageBox"]
    arguments = {name: [call.args[0] for call in calls if ast.unparse(call.func) == f"{box}.{name}"]
                 for name in ("setText", "setInformativeText", "setDefaultButton")}
    assert len(arguments["setDefaultButton"]) == 1, "The prompt needs an explicit safe default"
    default, = arguments["setDefaultButton"]
    if isinstance(default, ast.Name):
        button, = [node.value for node in ast.walk(method) if isinstance(node, ast.Assign)
                   and ast.unparse(node.targets[0]) == default.id]
        assert ast.unparse(button.func) == f"{box}.addButton"
        assert ast.unparse(button.args[-1]) == "QMessageBox.StandardButton.Cancel" or (
            ast.unparse(button.args[-1]) == "QMessageBox.ButtonRole.RejectRole"
            and ast.literal_eval(button.args[0]) == "Anuluj"
        )
    else:
        assert ast.unparse(default) in {"QMessageBox.StandardButton.No", "QMessageBox.StandardButton.Cancel"}
    info = " ".join(_prompt_text(method, arg) for arg in arguments["setInformativeText"])
    return [_prompt_text(method, arg) + " " + info for arg in arguments["setText"]]


@pytest.mark.parametrize(("module", "function"), RISKS)
def test_high_risk_inventory_has_consequences_in_the_confirmation(module, function, monkeypatch):
    method, = [node for node in ast.walk(_tree(module))
               if isinstance(node, ast.FunctionDef) and node.name == function]
    messages = _confirmation(method, monkeypatch)
    assert messages and all(RISKS[module, function].casefold() in message for message in messages)


def test_file_replacement_defaults_to_no_and_preserves_output(tmp_path, monkeypatch):
    from metroliza.ui.analysis_history_dialog import collect_output_consent

    path = tmp_path / "existing.zip"
    path.write_bytes(b"old")
    ask = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", ask)
    assert collect_output_consent(None, path) is None
    assert path.read_bytes() == b"old"
    assert ask.call_args.args[-1] == QMessageBox.StandardButton.No
    assert "previous contents" in ask.call_args.args[2]


def test_declining_workspace_replacement_precedes_mutation(shell, tmp_path, monkeypatch):
    assert shell.set_directory(str(tmp_path))
    files = shell._workspace_files()
    files.context_at_open = files._report_context_token()
    apply = Mock(return_value=False)
    monkeypatch.setattr(shell, "restore_workspace_locations", apply)
    ask = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", ask)
    state = SavedWorkspace(page="home", source=None, database=None)
    files._apply(PreparedWorkspace(tmp_path / "empty.metroliza-workspace", state, (), None, None, None))
    apply.assert_not_called()
    assert "unsaved" in ask.call_args.args[2] and ask.call_args.args[-1] == QMessageBox.StandardButton.No


@pytest.mark.parametrize("icon", [QMessageBox.Icon.Warning, QMessageBox.Icon.Critical])
def test_error_details_offer_offline_troubleshooting_and_diagnostic_zip(shell, monkeypatch, icon):
    opened = []
    monkeypatch.setattr(OfflineManualDialog, "exec", lambda dialog: opened.append(
        (dialog._page, dialog.browser.textCursor().block().text())))
    box = QMessageBox(icon, "Failed", "Safe message", parent=shell)
    box.setDetailedText("Safe diagnostic ID")
    try:
        box.show()
        label = box.findChild(QLabel, "troubleshootingLink")
        assert label and label.isVisible()
        assert "Help" in label.text() and "Report a problem" in label.text() and "Save diagnostic ZIP" in label.text()
        assert box.detailedText() == "Safe diagnostic ID" and box.text() == "Safe message"
        details, = [button for button in box.buttons() if "details" in button.text().lower()]
        details.click()
        assert label.isVisible() and box.rect().contains(label.geometry())
        label.linkActivated.emit("troubleshooting")
        assert opened == [("diagnostic_incidents.md", "Troubleshooting")]
        assert box.isVisible()
    finally:
        box.close()


CATEGORIES = ["New features", "Behavior changes", "Migrations", "Known limitations", "Manual gates"]


def test_current_notes_and_template_have_all_distinct_sections():
    current = version.release_notes.split("<br><b>Earlier development highlights:", 1)[0]
    sections = re.split(r"<br><b>([^<>]+):</b><br>", current)
    assert sections[3::2] == CATEGORIES
    from html import unescape

    for heading, content in zip(sections[3::2], sections[4::2], strict=True):
        assert version.CURRENT_RELEASE_SECTIONS[heading] == unescape(content.replace("<br>", "").strip())
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split("\n## ", 2)[1]
    chunks = re.split(r"^### (.+)$", changelog, flags=re.MULTILINE)
    assert chunks[1::2] == CATEGORIES
    assert all(text.strip() for text in chunks[2::2])
    assert list(version.CURRENT_RELEASE_SECTIONS) == CATEGORIES
    for heading, content in zip(chunks[1::2], chunks[2::2], strict=True):
        assert content.strip().rstrip(".") == version.CURRENT_RELEASE_SECTIONS[heading].rstrip(".")


def test_availability_keeps_shortcuts_and_menu_hints(qapplication_session):
    from PyQt6.QtWidgets import QMenu, QPushButton
    from metroliza.ui.control_state import set_available
    from metroliza.ui.shortcuts import shortcut_tooltip

    control = QPushButton("Export")
    control.setToolTip("Create a workbook")
    control.setStatusTip("Start export")
    set_available(control, False, "Open a database first.")
    shortcut_tooltip(control, "export_workbook")
    set_available(control, False, "Select a file.")
    assert control.toolTip() == "Select a file.\nCreate a workbook (Ctrl+E)"
    assert control.statusTip() == "Select a file."
    set_available(control, True)
    assert control.toolTip() == "Create a workbook (Ctrl+E)"
    assert control.statusTip() == "Start export"
    menu = QMenu()
    child = menu.addMenu("Recent")
    set_available(child, False, "No recent files.")
    assert menu.toolTipsVisible() and child.menuAction().toolTip().startswith("No recent files.")
    set_available(child, True)
    assert "No recent files" not in child.menuAction().toolTip()


FINAL_OUTPUT_CHECKS = {
    ("industrial_analytics_dialog", "_confirm_production_output"),
    ("industrial_export_dialog", "show_loading_screen"),
    ("industrial_sync_dialog", "save_sql_recipe"),
    ("export_dialog", "_export_option_profile"),
    ("report_grouping_rules_dialog", "_save_preset"),
    ("realtime_industrial_monitoring_dialog", "choose_dashboard_path"),
}


def test_destructive_buttons_and_final_output_checks_are_inventoried():
    destructive = set()
    checked = set()
    for path in UI.glob("*.py"):
        for method in ast.walk(_tree(path.stem)):
            if not isinstance(method, ast.FunctionDef):
                continue
            key = path.stem, method.name
            if key in FINAL_OUTPUT_CHECKS:
                checked.add(key)
                assert "confirm_output_replacement(" in ast.unparse(method), key
            if method.name.startswith(("delete_", "forget_")) and method.name != "delete_on_owner_thread":
                destructive.add(key)
            if any(isinstance(n, ast.Attribute) and n.attr == "DestructiveRole" for n in ast.walk(method)):
                destructive.add(key)
    assert checked == FINAL_OUTPUT_CHECKS
    assert destructive <= RISKS.keys()
    assert "nadpisze" in ast.unparse(_tree("recipe_runner_page"))


def test_declining_actual_sql_filename_keeps_the_file(qapplication_session, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog
    from metroliza.ui.industrial_sync_dialog import IndustrialSyncDialog

    path = tmp_path / "existing.sql"
    path.write_text("original", encoding="utf-8")
    dialog = IndustrialSyncDialog(db_file=str(tmp_path / "test.db"), config_path=tmp_path / "sources.yaml")
    dialog.sql_query_edit.setPlainText("SELECT 1")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(path.with_suffix("")), ""))
    ask = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", ask)
    try:
        dialog.save_sql_recipe()
        assert "overwrite" in ask.call_args.args[2] and path.name in ask.call_args.args[2]
        assert ask.call_args.args[-1] == QMessageBox.StandardButton.No
        assert path.read_text(encoding="utf-8") == "original"
    finally:
        dialog.close()


def test_declining_history_deletion_never_queues_a_clear(qapplication_session, monkeypatch):
    from metroliza.ui import safe_bugreport_dialog

    dialog = safe_bugreport_dialog.SafeBugReportDialog()
    clear = Mock()
    monkeypatch.setattr(safe_bugreport_dialog.recorder, "clear_history", clear)
    ask = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", ask)
    try:
        dialog.clear_history()
        assert "saved diagnostic ZIPs" in ask.call_args.args[2]
        assert ask.call_args.args[-1] == QMessageBox.StandardButton.No
        clear.assert_not_called()
    finally:
        dialog.close()


def test_static_warning_also_displays_reachable_help(shell, qapplication_session):
    from PyQt6.QtCore import QTimer

    observed = []

    def dismiss():
        box = qapplication_session.activeModalWidget()
        if isinstance(box, QMessageBox):
            label = box.findChild(QLabel, "troubleshootingLink")
            observed.append(bool(label and label.isVisible() and box.rect().contains(label.geometry())))
            box.accept()

    QTimer.singleShot(0, dismiss)
    QMessageBox.warning(shell, "Validation", "Select an output file.")
    assert observed == [True]


def test_source_replacement_consent_tracks_settings_not_generated_timestamps(
    qapplication_session, tmp_path, monkeypatch,
):
    from metroliza.industrial import industrial_source_config
    from metroliza.ui.industrial_source_profiles_dialog import IndustrialSourceProfilesDialog

    clock = ["2026-01-01T10:00:00Z"]
    monkeypatch.setattr(industrial_source_config, "utc_timestamp", lambda: clock[0])
    path = tmp_path / "synthetic.yaml"
    dialog = IndustrialSourceProfilesDialog(db_file=None, config_path=path)
    dialog.source_name_edit.setText("Synthetic")
    dialog.alias_edit.setText("synthetic")
    dialog.host_edit.setText("first.invalid")
    dialog.database_edit.setText("test")
    dialog.table_edit.setText("events")
    dialog.columns_edit.setText("record_id, station")
    dialog.record_key_edit.setText("record_id")
    prompts = []

    def answer(owner, title, text, buttons, default):
        prompts.append((text, default))
        if len(prompts) == 1:
            return QMessageBox.StandardButton.No
        clock[0] = "2026-01-01T10:00:05Z"
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", answer)
    try:
        dialog.save_source()
        initial = path.read_bytes()
        dialog.host_edit.setText("second.invalid")
        dialog.save_source()
        assert initial == path.read_bytes()
        dialog.save_source()
        assert b"second.invalid" in path.read_bytes()
        clock[0] = "2026-01-01T10:00:10Z"
        dialog.save_source()
        assert len(prompts) == 2
        assert all("Future fetches" in text and default == QMessageBox.StandardButton.No for text, default in prompts)
    finally:
        dialog.close()
