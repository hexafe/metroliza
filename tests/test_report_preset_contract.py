"""Portable Reports presets through the actual preview, apply and export paths."""

from dataclasses import replace
import json
from pathlib import Path

import pytest
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtTest import QTest

from metroliza.exporting.export_preset_utils import preview_export_preset
from metroliza.ui import export_dialog, export_option_profiles as profiles
from metroliza.ui.workspace_context import WorkspaceContext, WorkspaceField
from tests.test_report_planner_integration import wait_until
from tests.test_report_workspace_shell import _save_workspace_menu, app as app, window as window


@pytest.fixture
def dialog(monkeypatch, tmp_path, qapplication_session):
    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path)
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda self: {})
    monkeypatch.setattr(export_dialog.ExportDialog, "_save_dialog_config", lambda self: None)
    monkeypatch.setattr(export_dialog, "load_dashboard_visual_settings", lambda: {})
    widget = export_dialog.ExportDialog(parent=None, db_file=str(tmp_path / "source.db"))
    yield widget
    widget.close()
    qapplication_session.processEvents()


def test_html_profile_cannot_silently_discard_google_on_apply(dialog):
    profile = profiles.ExportOptionProfile(
        "Browser", "html_dashboard_only", "scatter", "date", 10, 0, False, False, True, False,
    )
    dialog._store_option_profile(profile, "Save")
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
    label = dialog.preset_preview_label
    preview = label.text()
    dialog.apply_preset_button.click()
    assert "Google Sheets" in preview and "incompatible" in preview.lower()
    assert not label.isHidden() and "Google Sheets" in label.text()
    assert "not applied" in label.text().lower()
    assert label.accessibleDescription() == label.text()
    assert not dialog.include_google_sheets_checkbox.isChecked()


def test_target_limits_are_visible_before_and_after_successful_apply(dialog):
    profile = replace(_LEGACY, base_preset="html_dashboard_only", industrial_context=True)
    dialog._store_option_profile(profile, "Save")
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
    preview = dialog.preset_preview_label.text()
    dialog.apply_preset_button.click()
    result = dialog.preset_preview_label
    assert not result.isHidden() and "Preset applied." in result.text()
    for message in (preview, result.text()):
        assert "Optional HTML cannot" in message and "Hide OK results only" in message
        assert "industrial context worksheet" in message and "chart type only" in message
    assert dialog._active_preset()[1] == profile
    assert dialog.include_industrial_context_checkbox.isChecked()
    assert dialog.hide_ok_results_checkbox.isChecked()


def test_one_analysis_change_reaches_all_renderers_and_the_google_workbook(dialog, tmp_path):
    import pandas as pd
    from metroliza.exporting.export_data_thread import ExportDataThread
    from metroliza.exporting.report_export_context import export_settings

    rows = pd.DataFrame({"SAMPLE_NUMBER": ["2", "1"], "DATE": ["2026-01-01", "2026-01-02"]})
    consumed = {}
    for sort, expected_order in (("date", ["2", "1"]), ("sample #", ["1", "2"])):
        for target in ("html_dashboard", "excel_xlsx", "google_sheets_drive_convert"):
            html = target == "html_dashboard"
            profile = profiles.ExportOptionProfile(
                f"{target} {sort}", "html_dashboard_only" if html else "full_report",
                "line", sort, 13, 3, False, False, target == "google_sheets_drive_convert", False,
            )
            dialog._store_option_profile(profile, "Save")
            dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
            dialog.apply_preset_button.click()
            dialog._set_output_path(tmp_path / ("report.html" if html else "report.xlsx"))
            request = dialog._build_export_request()
            worker = ExportDataThread(request)
            assert worker.export_target == target
            assert worker.analysis is worker._summary_render_options.analysis
            assert worker.analysis == request.options.analysis
            assert worker.analysis.violin_plot_min_samplesize == 13
            assert worker.analysis.summary_plot_scale == 3
            assert export_settings(request)["Sort by"] == ("Date" if sort == "date" else "Sample number")
            assert worker._sort_header_group(rows)["SAMPLE_NUMBER"].tolist() == expected_order
            consumed[sort, target] = worker.analysis
        assert len({analysis for (key, _), analysis in consumed.items() if key == sort}) == 1
    assert consumed["date", "excel_xlsx"] != consumed["sample #", "excel_xlsx"]


_FIXTURES = Path(__file__).parent / "fixtures" / "report_presets"
_LEGACY = profiles.ExportOptionProfile(
    "Second shift", "full_report", "scatter", "sample #", 15, 2, True, True, False, False,
)


def test_every_legacy_profile_has_a_frozen_fixture_and_an_adjacent_migration():
    versions = {int(path.stem[1:]) for path in _FIXTURES.glob("v*.json")}
    assert versions == set(profiles._MIGRATIONS) == set(range(1, profiles._PROFILE_VERSION))


def test_v1_migrates_in_memory_both_from_file_and_ini_without_rewriting(tmp_path):
    fixture = _FIXTURES / "v1.json"
    assert profiles.read_export_option_profile(fixture) == _LEGACY
    original = json.loads(fixture.read_bytes())
    store = profiles.ExportOptionProfiles(tmp_path / "settings.ini")
    settings = QSettings(str(store.path), QSettings.Format.IniFormat)
    settings.setValue(f"export_options_v1/{_LEGACY.profile_id}", json.dumps(original["profile"]))
    settings.sync()
    before = store.path.read_bytes()
    assert store.load_with_diagnostics() == ([_LEGACY], ())
    assert store.path.read_bytes() == before
    output = tmp_path / "current.json"
    profiles.write_export_option_profile(output, _LEGACY)
    assert json.loads(output.read_bytes()) == {
        "format": original["format"], "version": 2, "profile": {**original["profile"], "grouping_columns": []},
    }
    replacement = replace(_LEGACY, grouping_columns=("REVISION",))
    store.save(replacement)
    assert profiles.ExportOptionProfiles(store.path).load() == [replacement]
    settings.setValue(f"export_options_v2/{replacement.profile_id}", "broken")
    settings.sync()
    assert not store.load()  # A broken replacement must not silently resurrect the v1 options.


def _import_document(dialog, monkeypatch, tmp_path, document):
    path = tmp_path / "incoming.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    messages = []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning",
                        lambda _, title, message: messages.append((message, dialog.preset_preview_label.text())))
    dialog._import_option_profile()
    return messages


def test_newer_version_cannot_replace_or_partially_apply(dialog, tmp_path, monkeypatch):
    dialog._store_option_profile(_LEGACY, "Save")
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(_LEGACY.profile_id))
    dialog.apply_preset_button.click()
    dialog.workspace_context.mark_preset_saved(dialog.workspace_context.snapshot)
    before = dialog._export_draft_signature(), dialog._active_preset(), dialog._export_option_profiles.path.read_bytes()
    future = json.loads((_FIXTURES / "v1.json").read_bytes())
    future["version"] = profiles._PROFILE_VERSION + 1
    future["profile"].update(export_type="line", grouping_columns=["REVISION"], future_setting="private value")
    (warning, _), = _import_document(dialog, monkeypatch, tmp_path, future)
    assert "Unsupported export profile version 3" in warning and "up to version 2" in warning
    assert "private value" not in warning and "Nothing was applied" in warning
    assert before == (dialog._export_draft_signature(), dialog._active_preset(), dialog._export_option_profiles.path.read_bytes())
    assert not dialog.workspace_context.is_dirty


def test_future_local_copy_cannot_be_shadowed_or_replaced(tmp_path):
    workspace = WorkspaceContext()
    store = profiles.ExportOptionProfiles(tmp_path / "settings.ini", workspace_context=workspace)
    store.save(_LEGACY)
    workspace.mark_preset_saved(workspace.snapshot)
    settings = QSettings(str(store.path), QSettings.Format.IniFormat)
    settings.setValue(f"export_options_v3/{_LEGACY.profile_id}", "private future contents")
    settings.sync()
    before = store.path.read_bytes()
    saved, warnings = store.load_with_diagnostics()
    assert not saved and "unsupported version" in warnings[0]
    with pytest.raises(ValueError, match="unsupported version"):
        store.save(replace(_LEGACY, export_type="line"))
    assert store.path.read_bytes() == before and not workspace.is_dirty


def test_incompatible_values_report_all_field_names_without_echoing_values(tmp_path):
    document = json.loads((_FIXTURES / "v1.json").read_bytes())
    document["profile"].update(google_sheets=1, export_type="private choice",
                               sorting_parameter="private order", unsupported_flag="private value")
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError) as rejected:
        profiles.read_export_option_profile(path)
    for field in ("google_sheets", "export_type", "sorting_parameter", "unsupported_flag"):
        assert field in str(rejected.value)
    assert "private" not in str(rejected.value)
    invalid = replace(_LEGACY, export_type="private choice", google_sheets=1)
    preview = preview_export_preset(invalid, database=None, filter_query=None)
    assert "export_type" in preview.feedback() and "google_sheets" in preview.feedback()
    assert not preview.apply(lambda _: pytest.fail("invalid options installed"), WorkspaceContext())


def test_mixed_incompatibilities_report_every_field_at_preview_and_refusal(dialog, monkeypatch, tmp_path):
    source = tmp_path / "incoming.json"
    profile = replace(_LEGACY, grouping_columns=("NO_SUCH_COLUMN", "REVISION", "OLD_LINE"),
                      google_sheets=True, base_preset="html_dashboard_only", industrial_context=True)
    profiles.write_export_option_profile(source, profile)
    document = json.loads(source.read_bytes())
    document["profile"].update(unknown_option="private value", old_flag=True)
    before = dialog._export_draft_signature(), dialog._active_preset()
    (warning, preview), = _import_document(dialog, monkeypatch, tmp_path, document)
    result = dialog.preset_preview_label
    assert "Incompatible" in preview and "not applied" in result.text()
    assert not result.isHidden() and result.accessibleDescription() == result.text()
    for message in (warning, preview, result.text()):
        for field in ("NO_SUCH_COLUMN", "OLD_LINE", "REVISION", "unknown_option", "old_flag",
                      "Google Sheets", "Industrial context", "Hide OK", "Optional HTML"):
            assert field in message
        assert "private value" not in message and dialog.db_file not in message
    assert (dialog._export_draft_signature(), dialog._active_preset()) == before
    assert not dialog._export_option_profiles.path.exists() and not dialog.workspace_context.is_dirty
    assert not Path(dialog.db_file).exists()
    with pytest.raises(profiles.UnsupportedProfileOptions) as rejected:
        profiles.read_export_option_profile(source)
    proposal = preview_export_preset(rejected.value.profile, database=dialog.db_file, filter_query=None,
                                     unknown_options=rejected.value.diagnostics)
    assert not proposal.apply(lambda _: pytest.fail("partial application"), dialog.workspace_context)
    assert proposal.feedback(attempted=True) == result.text()


def test_grouping_is_checked_in_the_current_source_and_applied_as_one_unit(dialog, tmp_path, app):
    from openpyxl import load_workbook
    from metroliza.exporting.export_data_thread import ExportDataThread
    from tests.test_recipe_real_flows import _seed_export_scope

    profile = replace(_LEGACY, grouping_columns=("REVISION", "PART_NAME"))
    dialog._store_option_profile(profile, "Save")
    dialog.workspace_context.mark_preset_saved(dialog.workspace_context.snapshot)
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
    original = dialog._active_preset()
    assert "Cannot group by REVISION, PART_NAME" in dialog.preset_preview_label.text()
    dialog.apply_preset_button.click()
    assert "not applied" in dialog.preset_preview_label.text()
    assert "REVISION, PART_NAME" in dialog.preset_preview_label.text()
    assert dialog._active_preset() == original and dialog.df_for_grouping is None
    assert not dialog.workspace_context.is_dirty
    _seed_export_scope(Path(dialog.db_file))
    dialog.apply_preset_button.click()
    wait_until(app, dialog.apply_preset_button.isEnabled)
    assert "preview changed" in dialog.preset_preview_label.text()
    assert "3 groups, 12 reports" in dialog.preset_preview_label.text()
    assert dialog._active_preset() == original and not dialog.workspace_context.is_dirty
    dialog.apply_preset_button.click()
    assert dialog.workspace_context.is_dirty
    dialog._set_output_path(tmp_path / "out.xlsx")
    request = dialog._build_export_request()
    assert request.options.analysis.group_analysis_level == "standard"
    assert request.grouping_rule_source.grouping_columns == ("REVISION", "PART_NAME")
    assert request.grouping_df == request.grouping_rule_source.assignments
    assert request.grouping_df[0].group == '["A", "Synthetic part"]'
    assert len(request.grouping_df) == 12
    assert "Synthetic part" not in dialog._export_option_profiles.path.read_text()
    worker = ExportDataThread(request)
    errors = []
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not errors
    workbook = load_workbook(request.paths.excel_file, read_only=True)
    try:
        scope = dict(workbook["REPORT SCOPE"].values)
        assert scope["Sort by"] == "Sample number"
        assert "12 report assignments" in scope["Grouping"] and "Synthetic part" in scope["Grouping"]
    finally:
        workbook.close()
    dashboard = Path(worker.html_dashboard_file).read_text(encoding="utf-8")
    assert "Synthetic part" in dashboard and "Sample number" in dashboard


@pytest.mark.parametrize("projection", ["report_id", "report_id, revision, revision AS REVISION"])
def test_grouping_rejects_missing_and_ambiguous_columns_before_sqlite_can_alias_them(dialog, projection, app):
    from tests.test_recipe_real_flows import _seed_export_scope

    _seed_export_scope(Path(dialog.db_file))
    dialog.set_filter_query(f"SELECT {projection} FROM vw_measurement_export")
    profile = replace(_LEGACY, grouping_columns=("REVISION", "PART_NAME"))
    dialog._store_option_profile(profile, "Save")
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
    before = dialog.workspace_context.snapshot, dialog._export_draft_signature()
    wait_until(app, dialog.apply_preset_button.isEnabled)
    preview = dialog.preset_preview_label.text()
    dialog.apply_preset_button.click()
    assert "not applied" in dialog.preset_preview_label.text()
    for message in (preview, dialog.preset_preview_label.text()):
        assert "Missing or ambiguous source columns: REVISION, PART_NAME" in message
    assert before == (dialog.workspace_context.snapshot, dialog._export_draft_signature())


def test_sorting_is_checked_even_when_the_preset_has_no_grouping(dialog, app):
    from tests.test_recipe_real_flows import _seed_export_scope

    _seed_export_scope(Path(dialog.db_file))
    dialog.set_filter_query("SELECT report_id FROM vw_measurement_export")
    profile = replace(_LEGACY, sorting_parameter="date")
    dialog._store_option_profile(profile, "Save")
    dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
    wait_until(app, dialog.apply_preset_button.isEnabled)
    preview = dialog.preset_preview_label.text()
    dialog.apply_preset_button.click()
    result = dialog.preset_preview_label.text()
    assert "not applied" in result
    for message in (preview, result):
        assert "Missing or ambiguous source columns: DATE, SAMPLE_NUMBER" in message


def test_preset_revision_and_save_checkpoint_belong_to_workspace_service(tmp_path):
    from metroliza.app.workspace_file import write_workspace

    workspace = WorkspaceContext()
    store = profiles.ExportOptionProfiles(tmp_path / "profiles.ini", workspace_context=workspace)
    transitions = []
    workspace.dirty_changed.connect(transitions.append)
    initial = workspace.snapshot
    assert not workspace.is_dirty
    preview = preview_export_preset(_LEGACY, database=None, filter_query=None)
    assert workspace.snapshot is initial
    installed = []
    assert preview.apply(installed.append, workspace)
    assert installed == [None] and workspace.is_dirty
    assert workspace.snapshot.changed_fields(initial) == {WorkspaceField.EXPORT_PRESET}
    applied = workspace.snapshot
    workspace.mark_preset_saved(applied)
    assert not workspace.is_dirty
    edited = workspace.mark_preset_changed()
    assert workspace.is_dirty
    store.save(_LEGACY)
    workspace.mark_preset_saved(edited)
    assert workspace.is_dirty
    workspace.mark_preset_saved(workspace.snapshot)
    assert not workspace.is_dirty
    store.save(_LEGACY)
    assert not workspace.is_dirty
    before = workspace.snapshot
    store.save(replace(_LEGACY, export_type="line"))
    assert workspace.snapshot.preset_revision == before.preset_revision + 1
    assert not workspace.is_dirty
    saving = workspace.set_source_directory(tmp_path)
    write_workspace(tmp_path / "test.metroliza-workspace", saving, "reports")
    workspace.mark_saved(saving)
    assert not workspace.is_dirty
    assert transitions == [True, False, True, False, True, False]


def test_save_workspace_action_leaves_applied_preset_marker(window, app, monkeypatch, tmp_path):
    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path)
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda self: {})
    monkeypatch.setattr(export_dialog.ExportDialog, "_save_dialog_config", lambda self: None)
    widget = export_dialog.ExportDialog(window)
    try:
        assert widget.workspace_context is window.workspace_context
        assert not window.workspace_context.is_dirty
        widget.preset_combobox.setCurrentText("Extended plots")
        widget.apply_preset_button.click()
        assert window.workspace_context.is_dirty
        assert widget.save_options_button.text().endswith("*")
        assert not window.save_workspace_action.text().endswith("*")
        _save_workspace_menu(window, app, monkeypatch, tmp_path / "reports.metroliza-workspace")
        assert window.workspace_context.is_dirty
        assert widget.save_options_button.text().endswith("*")
        assert not window.save_workspace_action.text().endswith("*")
    finally:
        widget.close()


def test_preview_is_clean_and_only_successful_apply_and_edits_dirty_the_shared_service(dialog):
    workspace = dialog.workspace_context
    assert not workspace.is_dirty
    dialog.preset_combobox.setCurrentText("Extended plots")
    assert not workspace.is_dirty
    dialog.apply_preset_button.click()
    assert workspace.is_dirty and workspace.snapshot.preset_revision == 1
    for change in (
        lambda: QTest.keyClicks(dialog.violin_plot_min_samplesize, "7"),
        lambda: QTest.keyClick(dialog.sort_measurements_combobox, Qt.Key.Key_Down),
        dialog.generate_html_dashboard_checkbox.click,
        dialog.include_google_sheets_checkbox.click,
    ):
        workspace.mark_preset_saved(workspace.snapshot)
        assert not workspace.is_dirty
        change()
        assert workspace.is_dirty
