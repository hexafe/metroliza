"""Regression coverage for saved preset previews and unsaved Export options."""

from dataclasses import replace
from pathlib import Path
from threading import get_ident

import pytest

from metroliza.reports import report_grouping_rules, report_query_service
from metroliza.ui import export_dialog, export_option_profiles as profiles
from tests.test_recipe_real_flows import _seed_export_scope
from tests.test_report_planner_integration import wait_until
from tests.test_report_preset_contract import _LEGACY, dialog as dialog
from tests.test_report_workspace_shell import (
    _open_workspace_menu, _save_workspace_menu, app as app, window as window,
)


@pytest.mark.parametrize("columns", [(), ("REVISION",)])
def test_selection_and_apply_read_source_once_off_gui(dialog, columns, monkeypatch, qapplication_session):
    _seed_export_scope(Path(dialog.db_file))
    profile = replace(_LEGACY, grouping_columns=columns)
    dialog._store_option_profile(profile, "Save")
    owner, method = ((report_grouping_rules.ReportGroupingSource, "read_rows") if columns
                     else (report_query_service, "require_export_columns"))
    original = getattr(owner, method)
    reads = []

    def counted(*args, **kwargs):
        reads.append(get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, method, counted)
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert len(reads) == 1
    dialog.apply_preset_button.click()
    assert dialog._active_preset()[1] == profile
    assert len(reads) == 1
    assert reads[0] != get_ident()


@pytest.mark.parametrize("operation", ["save", "open"])
def test_workspace_file_cannot_acknowledge_unsaved_preset_edits(window, app, monkeypatch, tmp_path, operation):
    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path)
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda self: {})
    monkeypatch.setattr(export_dialog.ExportDialog, "_save_dialog_config", lambda self: None)
    widget = export_dialog.ExportDialog(window)
    try:
        path = tmp_path / "session.metroliza-workspace"
        if operation == "open":
            _save_workspace_menu(window, app, monkeypatch, path)
        assert window.set_directory(str(tmp_path))
        widget.hide_ok_results_checkbox.click()
        context = window.workspace_context
        assert context.is_dirty
        if operation == "save":
            _save_workspace_menu(window, app, monkeypatch, path)
        else:
            _open_workspace_menu(window, app, monkeypatch, path)
            assert context.snapshot.source_directory is None
        assert context.is_dirty
        assert not window.save_workspace_action.text().endswith("*")
        assert widget.save_options_button.text().endswith("*")
    finally:
        widget.close()


def test_programmatic_checkbox_and_scope_sync_are_clean(dialog):
    context = dialog.workspace_context
    initial = context.snapshot
    dialog.include_google_sheets_checkbox.setChecked(True)
    dialog.generate_html_dashboard_checkbox.setChecked(True)
    dialog.include_industrial_context_checkbox.setChecked(True)
    dialog.hide_ok_results_checkbox.setChecked(True)
    dialog._refresh_scope_controls()
    assert context.snapshot is initial
    assert not context.is_dirty
    dialog.include_google_sheets_checkbox.click()
    assert context.is_dirty and context.snapshot.preset_revision == 1


def test_saving_options_acknowledges_only_the_draft(dialog, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QInputDialog

    context = dialog.workspace_context
    context.set_source_directory(tmp_path)
    dialog.generate_html_dashboard_checkbox.click()
    assert context.preset_dirty
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Draft", False))
    dialog.save_options_button.click()
    assert context.preset_dirty
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Draft", True))
    dialog.save_options_button.click()
    assert not context.preset_dirty and context.is_dirty
    assert not dialog.save_options_button.text().endswith("*")
    assert dialog._export_option_profiles.load()[0].local_html
    context.mark_saved(context.snapshot)
    assert not context.is_dirty


def test_cached_analysis_survives_spawn_pickle():
    from multiprocessing.reduction import ForkingPickler
    from metroliza.exporting.contracts import ExportOptions

    options = ExportOptions(sorting_parameter="sample #", violin_plot_min_samplesize=25,
                            generate_summary_sheet=True, group_analysis_level="standard")
    analysis = options.analysis
    restored, shared = ForkingPickler.loads(ForkingPickler.dumps((options, analysis)))
    assert restored == options and shared == analysis
    assert restored.analysis is shared and shared is not analysis


def test_preview_rechecks_key_without_rereading_unchanged_source(dialog, monkeypatch, qapplication_session, tmp_path):
    import os
    from shutil import copyfile

    database = Path(dialog.db_file)
    _seed_export_scope(database)
    dialog._store_option_profile(_LEGACY, "Save")
    reads = []
    original = report_query_service.require_export_columns

    def counted(connection, query, columns):
        reads.append((query, columns))
        return original(connection, query, columns)

    monkeypatch.setattr(report_query_service, "require_export_columns", counted)
    combo = dialog.preset_combobox

    def select():
        combo.setCurrentIndex(combo.findData(_LEGACY.profile_id))
        wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)

    select()
    combo.setCurrentIndex(combo.findData("full_report"))
    select()
    assert len(reads) == 1
    stat = database.stat()
    os.utime(database, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    dialog.apply_preset_button.click()
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert len(reads) == 2 and "preview changed" in dialog.preset_preview_label.text()
    assert dialog._active_preset()[1] is None
    other = copyfile(database, tmp_path / "other.db")
    assert dialog._update_database_context(str(other))
    dialog._preview_selected_preset()
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert len(reads) == 3
    dialog.set_filter_query("SELECT SAMPLE_NUMBER FROM vw_measurement_export")
    dialog._preview_selected_preset()
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert len(reads) == 4 and not dialog._preset_preview.conflicts
    replacement = replace(_LEGACY, sorting_parameter="date")
    monkeypatch.setattr(export_dialog.QMessageBox, "question", lambda *_: export_dialog.QMessageBox.StandardButton.Yes)
    dialog._store_option_profile(replacement, "Replace")
    dialog._preview_selected_preset()
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert len(reads) == 5 and "DATE" in dialog.preset_preview_label.text()
    dialog.apply_preset_button.click()
    assert len(reads) == 5 and dialog._active_preset()[1] is None


def test_slow_preview_coalesces_selections_and_discards_stale_results(dialog, monkeypatch, qapplication_session):
    from threading import Event

    _seed_export_scope(Path(dialog.db_file))
    first = replace(_LEGACY, grouping_columns=("REVISION",))
    second = replace(_LEGACY, name="Skipped")
    last = replace(_LEGACY, name="Latest", grouping_columns=("PART_NAME",))
    for profile in (first, second, last):
        dialog._store_option_profile(profile, "Save")
    started, release = Event(), Event()
    reads = []
    original = export_dialog.read_preset_source

    def delayed(profile, *args):
        reads.append(profile)
        started.set()
        if not release.wait(5):
            raise TimeoutError
        return original(profile, *args)

    monkeypatch.setattr(export_dialog, "read_preset_source", delayed)
    combo = dialog.preset_combobox
    try:
        combo.setCurrentIndex(combo.findData(first.profile_id))
        wait_until(qapplication_session, started.is_set)
        combo.setCurrentIndex(combo.findData(second.profile_id))
        combo.setCurrentIndex(combo.findData(last.profile_id))
        assert not dialog.apply_preset_button.isEnabled()
        assert reads == [first]
    finally:
        release.set()
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert reads == [first, last]
    assert dialog._preset_preview.grouping.grouping_columns == ("PART_NAME",)
    assert "REVISION" not in dialog.preset_preview_label.text()
    dialog.apply_preset_button.click()
    assert dialog._active_preset()[1] == last and reads == [first, last]


def test_delayed_workspace_save_only_acknowledges_its_locations(dialog, tmp_path):
    context = dialog.workspace_context
    saving = context.set_source_directory(tmp_path)
    dialog.hide_ok_results_checkbox.click()
    context.mark_saved(saving)
    assert context.preset_dirty
    context.mark_preset_saved(context.snapshot)
    assert not context.is_dirty
    saving = context.set_source_directory(None)
    context.set_source_directory(tmp_path)
    context.mark_saved(saving)
    assert context.is_dirty and not context.preset_dirty


def test_closing_export_drops_only_the_discarded_draft(dialog, tmp_path):
    context = dialog.workspace_context
    context.set_source_directory(tmp_path)
    dialog.show()
    dialog.include_industrial_context_checkbox.click()
    assert context.preset_dirty
    dialog.close()
    assert context.is_dirty and not context.preset_dirty
