"""Compatibility notices and recovery of synthetic settings for issue #956."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import warnings

import pytest

from metroliza.app import version, workspace_file
from metroliza.exporting import export_group_comparison_writer as comparison
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.ui import bom_manager, export_dialog
from tests.test_report_workspace_shell import (
    _open_workspace_menu, _save_workspace_menu, app as app, window as window,
)


def test_comparison_notice_names_the_replacement_and_pending_cutoff(monkeypatch):
    monkeypatch.setattr(comparison, "_DEPRECATION_WARNING_EMITTED", False)
    with pytest.warns(DeprecationWarning, match="final supported version will be announced in the release notes") as caught:
        comparison.prepare_group_comparison_payload([])
    assert "TBD" not in str(caught[0].message)
    assert "Group Analysis" in str(caught[0].message)
    assert "Group comparison" in str(caught[0].message)


def test_bom_notice_also_appears_in_the_editor(qapplication_session, tmp_path, monkeypatch):
    monkeypatch.setattr(bom_manager, "_DEPRECATION_WARNING_EMITTED", False)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        manager = bom_manager.BOMManager(str(tmp_path / "bom.db"))
    try:
        assert any(str(item.message) == bom_manager.DEPRECATION_NOTICE for item in caught)
        assert "metroliza.app.legacy_bom_export" in bom_manager.DEPRECATION_NOTICE
        assert "final supported version will be announced in the release notes" in bom_manager.DEPRECATION_NOTICE
        assert "TBD" not in bom_manager.DEPRECATION_NOTICE
        assert manager.deprecation_label.text() == bom_manager.DEPRECATION_NOTICE
        assert not manager.deprecation_label.isHidden()
    finally:
        manager.close()


def _preference(tmp_path, monkeypatch, raw):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = tmp_path / ".metroliza" / ".export_dialog_config.json"
    config.parent.mkdir()
    config.write_bytes(raw)
    return config


@pytest.mark.parametrize("legacy", ["group_comparison", "BOM Manager"])
def test_export_preserves_legacy_name_but_saves_current_selection(qapplication_session, monkeypatch, tmp_path, legacy):
    original = {"selected_preset": legacy, "extra": {"path": "private.db"}}
    raw = json.dumps(original).encode()
    config = _preference(tmp_path, monkeypatch, raw)
    database = str(tmp_path / "reports.db")
    dialog = export_dialog.ExportDialog(db_file=database)
    try:
        assert config.read_bytes() == raw
        notice = dialog.preset_load_warning_label.text()
        assert ("Group Analysis" if legacy == "group_comparison" else "legacy_bom_export") in notice
        assert "private.db" not in notice
        dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData("full_report"))
        dialog.apply_selected_preset()
        expected = {"selected_preset": "full_report", "legacy_selected_preset": legacy, "extra": original["extra"]}
        assert json.loads(config.read_bytes()) == expected
        request = ExportRequest(
            paths=AppPaths(db_file=database, excel_file=str(tmp_path / "out.xlsx")),
            options=ExportOptions(preset="full_report"),
        )
        started = []
        monkeypatch.setattr(dialog, "_build_export_request", lambda: request)
        monkeypatch.setattr(dialog, "_start_export_worker", lambda req, elapsed: started.append(req))
        dialog.show_loading_screen()
        assert started == [request]
        assert json.loads(config.read_bytes()) == expected
    finally:
        dialog.close()
    reopened = export_dialog.ExportDialog()
    try:
        assert reopened.preset_combobox.currentData() == "full_report"
        assert json.loads(config.read_bytes()) == expected
    finally:
        reopened.close()


@pytest.mark.parametrize("raw", [
    b"", b'{"selected_preset": "Group Comparison"', b'not JSON', b'[]', b'\xff',
    b'{"selected_preset": "BOM Manager", "selected_preset": "full_report"}',
])
def test_bad_preference_warns_generically_then_self_heals(qapplication_session, tmp_path, monkeypatch, raw):
    path = _preference(tmp_path, monkeypatch, raw)
    dialog = export_dialog.ExportDialog()
    try:
        assert dialog.preset_combobox.currentData() == "fast_diagnostics"
        assert path.read_bytes() == raw
        notice = dialog.preset_load_warning_label.text()
        assert "default" in notice.lower()
        assert "Group Comparison" not in notice and "BOM" not in notice
        dialog.apply_selected_preset()
        assert json.loads(path.read_bytes()) == {"selected_preset": "fast_diagnostics"}
    finally:
        dialog.close()


@pytest.mark.parametrize("preset", ["unknown", " FULL_REPORT "])
def test_valid_preference_object_preserves_other_keys_and_stays_writable(qapplication_session, tmp_path, monkeypatch, preset):
    path = _preference(tmp_path, monkeypatch, json.dumps({"selected_preset": preset, "future": 42}).encode())
    dialog = export_dialog.ExportDialog()
    try:
        expected = "fast_diagnostics" if preset == "unknown" else "full_report"
        assert dialog.preset_combobox.currentData() == expected
        if preset == "unknown":
            assert "default" in dialog.preset_load_warning_label.text().lower()
        else:
            assert json.loads(path.read_bytes()) == {"selected_preset": expected, "future": 42}
        dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData("html_dashboard_only"))
        dialog.apply_selected_preset()
        assert json.loads(path.read_bytes()) == {"selected_preset": "html_dashboard_only", "future": 42}
    finally:
        dialog.close()


def test_apply_preserves_a_legacy_preference_restored_while_open(qapplication_session, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    dialog = export_dialog.ExportDialog()
    try:
        dialog.config_path.write_bytes(b'{"selected_preset":"group_comparison"}')
        dialog.apply_selected_preset()
        assert json.loads(dialog.config_path.read_bytes()) == {
            "selected_preset": "fast_diagnostics", "legacy_selected_preset": "group_comparison",
        }
        assert not dialog.preset_load_warning_label.isHidden()
    finally:
        dialog.close()


def test_preference_replace_failure_preserves_original_and_cleans_stage(tmp_path, monkeypatch):
    from metroliza.exporting.export_preset_utils import save_export_dialog_config

    config = tmp_path / "config.json"
    original = b'{"selected_preset":"group_comparison"}'
    config.write_bytes(original)
    new = {"selected_preset": "full_report"}

    def interrupt(stage, target):
        assert Path(stage).parent == config.parent and Path(target) == config
        assert json.loads(Path(stage).read_bytes()) == new
        assert config.read_bytes() == original
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        save_export_dialog_config(config, new)
    assert config.read_bytes() == original and list(tmp_path.iterdir()) == [config]


@pytest.mark.parametrize("page", ["bom", "BOMManager", " Group Comparison ", "group_comparison_sheet"])
def test_legacy_page_opens_nonmodally_and_round_trips(window, app, tmp_path, monkeypatch, page):
    path = tmp_path / "old.metroliza-workspace"
    raw = json.dumps({"version": 1, "state": {"page": page, "source": None, "database": None}}).encode()
    path.write_bytes(raw)
    prepared = workspace_file.prepare_workspace(path)
    assert not prepared.unresolved and prepared.state.page == page
    assert any("legacy page" in notice.lower() for notice in prepared.state.notices)
    alerts = []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *args: alerts.append(args))
    _open_workspace_menu(window, app, monkeypatch, path)
    assert not alerts and "legacy page" in window.statusBar().currentMessage().lower()
    assert not window._workspace_files().dirty
    saved = tmp_path / "copy.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)
    assert workspace_file.read_workspace(saved).page == page
    assert path.read_bytes() == raw


@pytest.mark.parametrize("location", ["envelope", "state"])
def test_extra_v1_fields_warn_without_blocking_or_naming_a_surface(window, app, tmp_path, monkeypatch, location):
    path = tmp_path / "old.metroliza-workspace"
    payload = {"version": 1, "state": {"page": "reports", "source": None, "database": None}}
    extra = payload if location == "envelope" else payload["state"]
    extra["private field"] = {"bom_manager": "private.db"}
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    _open_workspace_menu(window, app, monkeypatch, path)
    notice = window.statusBar().currentMessage().lower()
    assert "unknown fields will not be saved" in notice
    assert all(text not in notice for text in ("group comparison", "bom", "private"))
    saved = tmp_path / "copy.metroliza-workspace"
    _save_workspace_menu(window, app, monkeypatch, saved)
    assert "private field" not in saved.read_text(encoding="utf-8")
    assert path.read_bytes() == raw


def test_proposals_and_optional_migration_are_in_current_notes():
    migration = version.CURRENT_RELEASE_SECTIONS["Migrations"]
    assert "No migration is required" in migration
    assert "will be announced" in migration
    assert "Group Comparison" in migration and "Group Analysis" in migration
    assert "BOM Manager" in migration and "legacy_bom_export" in migration
    current = version.release_notes.split("Earlier development highlights", 1)[0]
    assert "product-owner" not in current and "TBD" not in current
    assert "BOM Manager" not in version.CURRENT_RELEASE_SECTIONS["Known limitations"]


@pytest.mark.parametrize("error", ["database is locked", "database is busy", "database table is locked"])
def test_busy_bom_can_retry_and_recover_editing(qapplication_session, tmp_path, monkeypatch, error):
    manager = bom_manager.BOMManager(str(tmp_path / "busy.db"))
    try:
        manager.product_reference_input.setText("Item")
        manager.add_bom_entry()
        manager.modify_bom_entry(0, 0)
        assert manager.save_button.isEnabled()

        def busy(*args):
            raise sqlite3.OperationalError(error)

        with monkeypatch.context() as patch:
            patch.setattr(manager, "_execute_read", busy)
            manager.refresh_table()
        assert "database is busy" in manager.deprecation_label.text().lower()
        assert "try again" in manager.deprecation_label.text().lower()
        assert not manager.retry_button.isHidden()
        manager.retry_button.click()
        assert manager.deprecation_label.text() == bom_manager.DEPRECATION_NOTICE
        assert manager.retry_button.isHidden()
        assert manager.add_button.isEnabled() and manager.delete_button.isEnabled() and manager.save_button.isEnabled()
        assert manager.bom_table.rowCount() == 1
    finally:
        manager.close()


def test_bom_reopen_shows_saved_rows_and_parent_without_a_write(qapplication_session, tmp_path):
    source = tmp_path / "existing.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("""CREATE TABLE bom (
            id INTEGER PRIMARY KEY AUTOINCREMENT, product_reference TEXT, description TEXT,
            part_reference TEXT, part_description TEXT, parent_id INTEGER REFERENCES bom(id))""")
        db.executemany("INSERT INTO bom VALUES (?, ?, ?, ?, ?, ?)", [
            (20, "Assembly", None, "A-1", None, None),
            (10, "Child", "Łódź", "C-2", None, 20),
        ])
        before = db.execute("SELECT * FROM bom ORDER BY id").fetchall()

    manager = bom_manager.BOMManager(str(source))
    try:
        table = manager.bom_table
        assert table.rowCount() == 2
        rows = {table.item(row, 0).text(): row for row in range(table.rowCount())}
        assert table.item(rows["Child"], 4).text() == "A-1"
        assert table.item(rows["Child"], 1).text() == "Łódź"
        assert manager.parent_combo_box.count() == 2
    finally:
        manager.close()
    with closing(sqlite3.connect(source)) as db:
        assert db.execute("SELECT * FROM bom ORDER BY id").fetchall() == before


@pytest.mark.parametrize("name", ["group_comparison", "bom_manager"])
def test_recipe_cannot_default_legacy_preset_to_a_different_report(name):
    from dataclasses import replace

    from metroliza.recipes.builtin_recipes import REPORTS_EXCEL_MAIN, builtin_binding
    from metroliza.recipes.contracts import ParameterKey, RecipeError
    from metroliza.recipes.validation import validate_binding

    original = builtin_binding(REPORTS_EXCEL_MAIN)
    values = tuple((key, name if key == ParameterKey.EXPORT_PRESET else value) for key, value in original.values)
    with pytest.raises(RecipeError, match="unsupported_preset"):
        validate_binding(REPORTS_EXCEL_MAIN, replace(original, values=values))


@pytest.mark.parametrize("damage", ["missing_column", "non_text"])
def test_unreadable_bom_explains_recovery_and_prevents_edits(qapplication_session, tmp_path, damage):
    path = tmp_path / "existing.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE bom (
            id INTEGER PRIMARY KEY, product_reference TEXT, description TEXT,
            part_reference TEXT, part_description TEXT, parent_id INTEGER)""")
        db.execute("INSERT INTO bom VALUES (1, 'private item', ?, NULL, NULL, NULL)", (b"invalid",))
        if damage == "missing_column":
            db.execute("ALTER TABLE bom RENAME COLUMN part_description TO unsupported")
        original = db.execute("SELECT * FROM bom").fetchall()

    manager = bom_manager.BOMManager(str(path))
    try:
        assert "could not load" in manager.deprecation_label.text().lower()
        assert "private item" not in manager.deprecation_label.text()
        assert not any(button.isEnabled() for button in (manager.add_button, manager.delete_button, manager.save_button))
    finally:
        manager.close()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM bom").fetchall() == original


def test_open_workspace_cli_reports_nonblocking_notices_without_values(tmp_path, capsys):
    from metroliza.app import cli

    path = tmp_path / "old.metroliza-workspace"
    path.write_text(json.dumps({"version": 1, "state": {
        "page": "bom", "source": None, "database": None, "private-key": "private-value",
    }}), encoding="utf-8")
    assert cli.main(["open-workspace", str(path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "verified" and payload["diagnostics"] == {}
    assert "legacy page" in payload["guidance"].lower()
    assert "unknown fields will not be saved" in payload["guidance"].lower()
    assert "private" not in payload["guidance"]


def test_bom_busy_during_initial_open_can_retry(qapplication_session, tmp_path, monkeypatch):
    def busy(self):
        exc = sqlite3.OperationalError("locked during initialization")
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        raise exc

    with monkeypatch.context() as patch:
        patch.setattr(bom_manager.BOMManager, "create_bom_table", busy)
        manager = bom_manager.BOMManager(str(tmp_path / "busy.db"))
    try:
        assert "database is busy" in manager.deprecation_label.text().lower()
        assert not manager.add_button.isEnabled()
        manager.retry_button.click()
        assert manager.add_button.isEnabled() and manager.delete_button.isEnabled()
        assert not manager.save_button.isEnabled()
        assert manager.retry_button.isHidden()
    finally:
        manager.close()


def test_supported_preset_still_persists(qapplication_session, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    dialog = export_dialog.ExportDialog()
    try:
        original = dialog.config_path.stat()
        dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData("full_report"))
        dialog.apply_selected_preset()
        assert json.loads(dialog.config_path.read_bytes()) == {"selected_preset": "full_report"}
        assert not os.path.samestat(original, dialog.config_path.stat())
    finally:
        dialog.close()
