"""Regression cases for the #955 review follow-up."""

from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

from PyQt6.QtWidgets import QLineEdit, QMessageBox, QPushButton
import pytest

from metroliza.app import offline_manual
from metroliza.ui import help_menu, modify_db, parser_plugin_wizard
from metroliza.ui.control_state import set_available
from metroliza.ui.incident_dialog import IncidentDialog, IncidentStore, StoreStatus
from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog
from metroliza.ui.industrial_analytics_filter_dialog import IndustrialAnalyticsFilterDialog
from metroliza.ui.industrial_export_dialog import IndustrialExportDialog
from metroliza.ui.industrial_filter_dialog import IndustrialFilterDialog
from metroliza.ui.industrial_linking_dialog import IndustrialLinkingDialog
from tests import test_contextual_help as inventory
from tests.test_contextual_help import shell as shell
from tests.test_industrial_linking_dialog import _prepare_linking_db


@pytest.mark.parametrize("blank", ["", "  "])
def test_dynamic_disable_without_a_message_keeps_control_context(qapplication_session, blank):
    control = QPushButton("Apply filters")
    set_available(control, False, blank)
    assert not control.isEnabled() and "Apply filters" in control.statusTip()
    set_available(control, False, "Choose a reference column.")
    set_available(control, False, blank)
    assert control.statusTip() == "Choose a reference column."


def test_missing_reason_never_uses_an_editable_value_as_a_caption(qapplication_session):
    field = QLineEdit("synthetic input")
    field.setEchoMode(QLineEdit.EchoMode.Password)
    set_available(field, False, "")
    assert field.statusTip() and field.text() not in field.toolTip()


@pytest.mark.parametrize(("dialog_type", "validate", "slot"), [
    (IndustrialAnalyticsFilterDialog, "current_state", "_sync_draft_state"),
    (IndustrialAnalyticsFilterDialog, "current_state", "accept"),
    (IndustrialFilterDialog, "_validated_current_state", "_sync_draft_state"),
    (IndustrialFilterDialog, "_validated_current_state", "apply_filter"),
])
def test_blank_filter_error_disables_apply_with_guidance(qapplication_session, monkeypatch, dialog_type, validate, slot):
    dialog = dialog_type()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(dialog, validate, Mock(side_effect=ValueError()))
            getattr(dialog, slot)()
        assert not dialog.apply_button.isEnabled()
        reason = dialog.apply_button.statusTip()
        assert "filter" in reason.lower() and reason in dialog.apply_button.toolTip()
        assert dialog.validation_error_label.text() == reason
        dialog._sync_draft_state()
        assert dialog.apply_button.isEnabled() and reason not in dialog.apply_button.toolTip()
    finally:
        dialog.close()


@pytest.mark.parametrize("operation", ["analytics", "export"])
def test_empty_readiness_disables_start_with_guidance(qapplication_session, tmp_path, monkeypatch, operation):
    dialog = (IndustrialAnalyticsDialog() if operation == "analytics"
              else IndustrialExportDialog(config_path=tmp_path / "sources.yaml"))
    try:
        monkeypatch.setattr(dialog.readiness_label, "text", lambda: "")
        dialog._sync_ui_state()
        assert not dialog.start_button.isEnabled()
        reason = dialog.start_button.statusTip()
        assert operation in reason.lower() and reason in dialog.start_button.toolTip()
    finally:
        dialog.close()


@pytest.mark.parametrize("failure", ["storage", "missing", "invalid"])
def test_empty_incident_status_disables_export_with_guidance(qapplication_session, tmp_path, monkeypatch, failure):
    dialog = IncidentDialog(store=IncidentStore(tmp_path / "diagnostics"))
    try:
        monkeypatch.setattr(dialog, "_selected_report_id", lambda: 1)
        result = SimpleNamespace(status=StoreStatus.AVAILABLE, incident=object())
        if failure == "missing":
            result.status = StoreStatus.NOT_FOUND
        load = Mock(return_value=result, side_effect=OSError() if failure == "storage" else None)
        monkeypatch.setattr(dialog.store, "load", load)
        monkeypatch.setattr(dialog, "_render_incident", lambda _: None)
        monkeypatch.setattr(dialog.status_label, "text", lambda: "")
        set_available(dialog.export_button, True)
        dialog._load_selected()
        assert not dialog.export_button.isEnabled()
        reason = dialog.export_button.statusTip()
        assert "incident" in reason.lower() and reason in dialog.export_button.toolTip()
    finally:
        dialog.close()


def test_missing_packaged_sha_uses_headings_of_effective_ref(monkeypatch):
    identity = SimpleNamespace(packager="pyinstaller", git_sha=None, release_label="0.8.0-dev.1")
    monkeypatch.setattr(offline_manual, "load_build_provenance", lambda: identity)
    monkeypatch.delenv("METROLIZA_RELEASE_DOCS_REF", raising=False)
    for key, heading in help_menu.PINNED_SECTION_FALLBACKS.items():
        target = urlsplit(help_menu.manual_url(key))
        assert f"/blob/{help_menu.DEFAULT_RELEASE_DOCS_REF}/" in target.path
        assert target.fragment == heading, key
    monkeypatch.setenv("METROLIZA_RELEASE_DOCS_REF", "b" * 40)
    target = urlsplit(help_menu.manual_url("main_window"))
    assert f"/blob/{'b' * 40}/" in target.path
    assert target.fragment == help_menu.MANUAL_ANCHORS["main_window"]


def test_ci_requires_the_pinned_manual_commit(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(inventory, "subprocess", SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(returncode=1)))
    try:
        with pytest.raises(pytest.fail.Exception, match=help_menu.DEFAULT_RELEASE_DOCS_REF):
            inventory.test_pinned_online_sections_exist_in_the_matching_release()
    except pytest.skip.Exception:
        pytest.fail("Missing pinned documentation silently skipped in CI")


def test_only_local_history_can_skip_the_pinned_manual_check(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(inventory, "subprocess", SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(returncode=1)))
    with pytest.raises(pytest.skip.Exception, match=help_menu.DEFAULT_RELEASE_DOCS_REF):
        inventory.test_pinned_online_sections_exist_in_the_matching_release()


def test_report_shortcut_inherits_disable_reason_even_after_status_update(shell):
    button = shell.reports_workspace.parse_button
    reason = "Check a ready report to import."
    set_available(button, False, reason)
    button.setStatusTip("Import the selection")
    shell._sync_shortcuts()
    assert shell.command_actions["import_reports"].statusTip() == reason


def test_edit_start_failure_restores_disabled_reason(qapplication_session, monkeypatch):
    dialog = modify_db.ModifyDB(modal=False)
    try:
        reason = "Choose a writable database."
        set_available(dialog.apply_button, False, reason)
        monkeypatch.setattr(modify_db, "RecordSaveThread", Mock(side_effect=RuntimeError("start failed")))
        with pytest.raises(RuntimeError, match="start failed"):
            dialog._apply_edit_payload({})
        assert not dialog.apply_button.isEnabled()
        assert dialog.apply_button.statusTip() == reason
    finally:
        dialog.close()


def test_validation_start_failure_restores_disabled_reason(qapplication_session, tmp_path, monkeypatch):
    dialog = parser_plugin_wizard.ParserPluginWizardDialog(home=tmp_path)
    try:
        reason = "Validate this package before installing."
        set_available(dialog.install_button, False, reason)
        monkeypatch.setattr(parser_plugin_wizard._ProfileValidationThread, "start",
                            Mock(side_effect=RuntimeError("start failed")))
        with pytest.raises(RuntimeError, match="start failed"):
            dialog._start_validation(None, None, None, None)
        assert not dialog.install_button.isEnabled()
        assert dialog.install_button.statusTip() == reason
    finally:
        dialog.close()


def test_clear_recent_lists_does_not_prompt(shell, tmp_path, monkeypatch):
    assert shell.set_directory(str(tmp_path))
    assert shell.recent_locations.paths("folders")
    ask = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", ask)
    shell._clear_recent_locations()
    ask.assert_not_called()
    assert not shell.recent_locations.paths("folders") and tmp_path.is_dir()


def test_manual_link_only_prompts_for_a_changed_target(qapplication_session, tmp_path, monkeypatch):
    from metroliza.reports.db import sqlite_connection_scope

    from metroliza.industrial.industrial_data_repository import IndustrialDataRepository

    db = _prepare_linking_db(tmp_path)
    with sqlite_connection_scope(db) as conn:
        profile_id, = conn.execute("SELECT id FROM industrial_source_profiles").fetchone()
    IndustrialDataRepository(db).upsert_industrial_records_from_rows(
        source_profile_id=profile_id, source_db_alias="plant_a",
        rows=[{"source_record_key": "PROD-10", "reference": "SECOND", "station": "S1"}],
    )

    def linked_records():
        with sqlite_connection_scope(db) as conn:
            return conn.execute("SELECT industrial_record_id FROM industrial_link_candidates").fetchall()

    dialog = IndustrialLinkingDialog(db_file=db)
    ask = Mock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", ask)
    try:
        dialog.report_table.selectRow(0)
        dialog.production_table.selectRow(0)
        original = dialog.selected_production_record_id()
        dialog.link_selected_records()
        dialog.link_selected_records()
        ask.assert_not_called()
        assert linked_records() == [(original,)]
        dialog.production_table.selectRow(1)
        replacement = dialog.selected_production_record_id()
        assert replacement and replacement != original
        dialog.link_selected_records()
        ask.assert_called_once()
        assert ask.call_args.args[4] == QMessageBox.StandardButton.No
        assert "replace" in ask.call_args.args[2].lower()
        assert linked_records() == [(original,)]
        ask.return_value = QMessageBox.StandardButton.Yes
        dialog.link_selected_records()
        assert linked_records() == [(replacement,)]
    finally:
        dialog.close()


def test_stale_first_link_does_not_replace_a_newer_choice(tmp_path):
    from metroliza.industrial.industrial_join_service import current_report_link, set_manual_industrial_report_link
    from metroliza.reports.db import sqlite_connection_scope

    db = _prepare_linking_db(tmp_path)
    with sqlite_connection_scope(db) as conn:
        report_id, = conn.execute("SELECT id FROM parsed_reports").fetchone()
        target, = conn.execute("SELECT id FROM industrial_records").fetchone()
    before = current_report_link(db, report_id)
    set_manual_industrial_report_link(db, report_id=report_id, industrial_record_id=target)
    with pytest.raises(ValueError, match="link changed"):
        set_manual_industrial_report_link(db, report_id=report_id, industrial_record_id=target, expected_link=before)
    assert current_report_link(db, report_id).record_id == target


def test_late_dialog_import_still_has_real_qt_help(qapplication_session):
    """The missing-runtime manual test must not leave the UI bound to stub Qt classes."""
    import importlib
    from PyQt6.QtWidgets import QDialog, QVBoxLayout
    from tests.test_help_menu import _import_help_menu_without_qt

    fallback = _import_help_menu_without_qt()
    assert fallback.QMenuBar is not help_menu.QMenuBar
    dialog = QDialog()
    try:
        module = importlib.import_module("metroliza.ui.help_menu")
        bar, menu = module.attach_help_menu_to_layout(
            QVBoxLayout(dialog), dialog, [("Grouping rule help", "grouping_rules")],
        )
        assert bar is dialog.layout().menuBar()
        assert menu.actions()[0].data() == "grouping_rules"
    finally:
        dialog.close()
