from __future__ import annotations

import importlib.util
import json
import types
from dataclasses import replace
from pathlib import Path

import pytest

if importlib.util.find_spec("PyQt6") is None:  # pragma: no cover - optional local test runtime.
    QApplication = None
    QDialog = None
    export_dialog = None
    FilterState = None
    NOT_APPLIED_LABEL = "Not applied"
    PYQT_IMPORT_ERROR = ModuleNotFoundError("PyQt6 is not installed")
else:
    from PyQt6.QtCore import QUrl
    from PyQt6.QtWidgets import QApplication, QDialog

    import metroliza.ui.export_dialog as export_dialog
    from metroliza.shared.filter_state import FilterState, NOT_APPLIED_LABEL
    PYQT_IMPORT_ERROR = None


pytestmark = pytest.mark.skipif(
    QApplication is None,
    reason=f"PyQt6 export dialog widgets are not available: {PYQT_IMPORT_ERROR}",
)
_QT_APP = None


def _app():
    global _QT_APP
    _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


def _build_dialog(monkeypatch, tmp_path, *, db_file=""):
    _app()
    monkeypatch.setattr(
        export_dialog.ExportDialog,
        "_load_dialog_config",
        lambda self: {"selected_preset": "fast_diagnostics"},
    )
    monkeypatch.setattr(export_dialog.ExportDialog, "_save_dialog_config", lambda self: None)
    monkeypatch.setattr(export_dialog, "load_dashboard_visual_settings", lambda: {"preset": "auto"})
    dialog = export_dialog.ExportDialog(parent=None, db_file=db_file)
    dialog.config_path = tmp_path / "export-config.json"
    return dialog


def _combo_labels(combo):
    return [combo.itemText(index) for index in range(combo.count())]


def _select_and_apply_preset(dialog, needle):
    for label in _combo_labels(dialog.preset_combobox):
        if needle in label:
            dialog.preset_combobox.setCurrentText(label)
            dialog.apply_preset_button.click()
            return label
    raise AssertionError(f"Missing export preset containing {needle!r}")


@pytest.mark.parametrize("html_only", [False, True])
@pytest.mark.parametrize("has_database", [False, True])
def test_dated_export_default_and_collision_counter(monkeypatch, tmp_path, html_only, has_database):
    from datetime import date

    class FrozenDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 4)

    monkeypatch.setattr(export_dialog, "date", FrozenDate, raising=False)
    monkeypatch.setattr(export_dialog.Path, "home", lambda: tmp_path)
    database = str(tmp_path / "line-a.db") if has_database else ""
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=database)
    monkeypatch.setattr(dialog, "_is_html_dashboard_only", lambda: html_only)
    captured = []
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName",
                        lambda _p, _t, proposed, _f: (captured.append(proposed) or "", ""))
    stem = "line-a" if has_database else "export"
    suffix = "_dashboard.html" if html_only else ".xlsx"
    expected = tmp_path / f"{stem}_2026-11-04{suffix}"
    try:
        dialog.select_excel_file()
        assert captured[-1] == str(expected)
        assert dialog.excel_file == ""  # Cancelling does not select the proposal.
        expected.touch()
        expected.with_stem(expected.stem + "_1").touch()
        dialog.select_excel_file()
        assert captured[-1] == str(expected.with_stem(expected.stem + "_2"))
    finally:
        dialog.close()


@pytest.mark.parametrize("html_only", [False, True])
def test_export_keeps_user_chosen_name_when_browsing_again(monkeypatch, tmp_path, html_only):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "line-a.db"))
    monkeypatch.setattr(dialog, "_is_html_dashboard_only", lambda: html_only)
    chosen = tmp_path / ("chosen.html" if html_only else "chosen.xlsx")
    chosen.touch()
    captured = []

    def select(_parent, _title, proposed, _filter):
        captured.append(proposed)
        return str(chosen), ""

    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", select)
    try:
        dialog.select_excel_file()
        assert dialog.excel_file == chosen
        dialog.select_excel_file()
        assert captured[-1] == str(chosen)
        dialog._coerce_output_path_for_mode()
        assert dialog.excel_file == chosen
    finally:
        dialog.close()


def test_output_modes_remember_explicit_paths_and_optional_html(monkeypatch, tmp_path):
    from tests.test_1089_acceptance_analytics import _fixture_db

    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(_fixture_db(tmp_path)))
    workbook = tmp_path / "quality_dashboard.xlsx"
    standalone = tmp_path / "independent-dashboard.html"
    targets = iter((workbook, standalone))
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *args: (str(next(targets)), ""))
    try:
        workbook_preset = dialog.preset_combobox.currentText()
        dialog.select_excel_file()
        dialog.generate_html_dashboard_checkbox.setChecked(True)
        _select_and_apply_preset(dialog, "HTML dashboard only")
        assert dialog.excel_file == workbook.with_suffix(".html")
        dialog.select_excel_file()
        assert dialog._build_export_request().paths.html_dashboard_file == str(standalone)
        _select_and_apply_preset(dialog, workbook_preset)
        assert dialog.excel_file == workbook
        assert dialog.generate_html_dashboard_checkbox.isChecked()

        dialog.set_grouping_applied(True)
        assert not dialog.generate_html_dashboard_checkbox.isEnabled()
        assert "Grouping requires" in dialog.generate_html_dashboard_checkbox.toolTip()
        dialog.clear_grouping()
        assert dialog.generate_html_dashboard_checkbox.isChecked()

        workbook.write_bytes(b"previous synthetic workbook")
        collision = []

        def save_copy(_database, paths, conflicts, copy_path):
            collision.append((paths, conflicts, copy_path))
            return "copy"

        monkeypatch.setattr(dialog, "_choose_output_collision", save_copy)
        request = dialog._build_export_request()
        original_summary = dialog.request_summary_label.toolTip()
        copied = dialog._confirm_output_publication(request)
        paths, conflicts, copy_path = collision[0]
        assert paths[0] == workbook and conflicts == (workbook,)
        assert all(str(path) in original_summary for path in paths)
        assert copied.paths.excel_file == str(copy_path) and dialog.excel_file == copy_path
        assert workbook.read_bytes() == b"previous synthetic workbook"

        dialog.generate_html_dashboard_checkbox.setChecked(False)
        dialog.set_grouping_applied(True)
        assert dialog.generate_html_dashboard_checkbox.isChecked()
        _select_and_apply_preset(dialog, "HTML dashboard only")
        assert dialog.excel_file == standalone
        dialog.clear_grouping()
        _select_and_apply_preset(dialog, workbook_preset)
        assert dialog.excel_file == copy_path
        assert not dialog.generate_html_dashboard_checkbox.isChecked()
    finally:
        dialog.close()


def test_preview_then_apply_export_preset_with_keyboard(monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "source.db"))
    path = tmp_path / "export.xlsx"
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    dialog.show()
    try:
        dialog.select_excel_file()
        assert dialog.path_readiness_label.text() == "Database and output workbook selected. Ready for export."
        dialog.export_type_combobox.setCurrentText("Scatter")
        dialog.preset_combobox.setFocus()
        _app().processEvents()
        QTest.keyClick(dialog.preset_combobox, Qt.Key.Key_End)
        assert dialog.preset_combobox.currentText() == "HTML dashboard only"
        assert "no workbook" in dialog.preset_preview_label.accessibleDescription()
        dialog.summary_plot_scale.setText("0,5")
        assert "Current chart limits need correction" in dialog.preset_preview_label.text()
        assert dialog.export_type_combobox.currentText() == "Scatter"
        assert not dialog.export_button.isEnabled() and dialog.excel_file == path
        assert dialog.path_readiness_label.text() == "Apply the selected preset to enable export."
        QTest.keyClick(dialog.preset_combobox, Qt.Key.Key_Tab)
        assert dialog.apply_preset_button.hasFocus()
        QTest.keyClick(dialog.apply_preset_button, Qt.Key.Key_Space)
        assert dialog.summary_plot_scale.text() == "0,5"
        dialog._use_chart_defaults()
        assert dialog.export_type_combobox.currentText() == "Line"
        assert dialog._selected_export_target() == "html_dashboard"
        assert dialog.select_excel_button.accessibleName() == "Browse [Ctrl+Shift+E] for standalone HTML dashboard"
        assert dialog.export_button.isEnabled() and dialog.excel_file.suffix == ".html"
        assert dialog.path_readiness_label.text() == "Database and HTML dashboard selected. Ready for export."
    finally:
        dialog.close()


def test_saved_export_options_reopen_preview_and_apply(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QInputDialog
    from metroliza.ui import export_option_profiles

    monkeypatch.setattr(export_option_profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("Night inspection", True))
    source = tmp_path / "private-source.db"
    output = tmp_path / "private-output.xlsx"
    first = _build_dialog(monkeypatch, tmp_path, db_file=str(source))
    try:
        _select_and_apply_preset(first, "Extended plots")
        first._set_output_path(output, remember=True)
        first.export_type_combobox.setCurrentText("Scatter")
        first.sort_measurements_combobox.setCurrentText("Sample #")
        first.violin_plot_min_samplesize.setText("15")
        first.summary_plot_scale.setText("2")
        first.hide_ok_results_checkbox.setChecked(True)
        first.generate_html_dashboard_checkbox.setChecked(True)
        first.save_options_button.click()
    finally:
        first.close()

    store = export_option_profiles.ExportOptionProfiles()
    assert [profile.name for profile in store.load()] == ["Night inspection"]
    payload = store.path.read_text(encoding="utf-8")
    assert source.name not in payload and output.name not in payload

    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(source))
    try:
        dialog._set_output_path(output, remember=True)
        dialog.violin_plot_min_samplesize.setText("invalid")
        dialog.summary_plot_scale.setText("0,5")
        dialog.preset_combobox.setCurrentText("Night inspection (saved)")
        assert "Scatter" in dialog.preset_preview_label.text()
        assert "Optional HTML: On" in dialog.preset_preview_label.text()
        assert dialog.export_type_combobox.currentText() == "Line"
        assert not dialog.generate_html_dashboard_checkbox.isChecked()
        assert not dialog.export_button.isEnabled()
        assert dialog.violin_plot_min_samplesize.text() == "invalid"
        assert dialog.summary_plot_scale.text() == "0,5"
        dialog.apply_preset_button.click()
        result = dialog._build_export_request()
        assert result.paths.db_file == str(source) and result.paths.excel_file == str(output)
        assert result.options.preset == "full_report" and result.options.generate_summary_sheet
        assert result.options.export_type == "scatter" and result.options.sorting_parameter == "sample #"
        assert result.options.violin_plot_min_samplesize == 15 and result.options.summary_plot_scale == 2
        assert result.options.hide_ok_results and result.options.generate_html_dashboard
    finally:
        dialog.close()


def test_export_skips_unreadable_profiles_and_keeps_supported_settings(monkeypatch, tmp_path):
    from PyQt6.QtCore import QSettings
    from metroliza.ui import export_option_profiles

    monkeypatch.setattr(export_option_profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    store = export_option_profiles.ExportOptionProfiles()
    valid = export_option_profiles.ExportOptionProfile(
        "Good settings", "full_report", "line", "date", 6, 0, False, True, False, False,
    )
    store.save(valid)
    settings = QSettings(str(store.path), QSettings.Format.IniFormat)
    settings.setValue("export_options_v1/broken", '{"name":"private profile contents",')
    settings.setValue("export_options_v3/unsupported", "private future contents")
    settings.sync()
    before = store.path.read_bytes()

    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "source.db"))
    try:
        warning = dialog.preset_load_warning_label
        assert not warning.isHidden()
        assert "invalid" in warning.text()
        assert "unsupported version" in warning.text()
        assert "private" not in warning.text()
        dialog.preset_combobox.setCurrentText("Good settings (saved)")
        dialog.apply_preset_button.click()
        assert dialog._selected_preset_options()["generate_summary_sheet"]
        assert dialog.generate_html_dashboard_checkbox.isChecked()
        assert store.path.read_bytes() == before
    finally:
        dialog.close()


def _portable_export_profile():
    from metroliza.ui.export_option_profiles import ExportOptionProfile

    return ExportOptionProfile("Zmiana Nocna", "full_report", "scatter", "sample #", 15, 2, True, True, True, False)


def test_portable_export_profile_menu_roundtrip_previews_without_applying(monkeypatch, tmp_path):
    import pandas as pd
    from metroliza.ui import export_option_profiles as profiles

    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    profile = _portable_export_profile()
    incoming = tmp_path / "incoming.json"
    outgoing = tmp_path / "outgoing.json"
    profiles.write_export_option_profile(incoming, profile)
    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName", lambda *_: (str(incoming), ""))
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *_: (str(outgoing), ""))
    source = tmp_path / "private-source.db"
    output = tmp_path / "private-output.xlsx"
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(source))
    try:
        dialog._set_output_path(output, remember=True)
        filters = dialog.filter_state = FilterState(ax_values=("X",))
        grouping = pd.DataFrame({"GROUP_KEY": ["test-report"], "GROUP": ["Group A"]})
        dialog.set_df_for_grouping(grouping)
        import_action, export_action = dialog.profile_files_button.menu().actions()
        assert not export_action.isEnabled()
        import_action.trigger()

        assert profiles.ExportOptionProfiles().load() == [profile]
        assert dialog.preset_combobox.currentData() == profile.profile_id
        assert "Scatter" in dialog.preset_preview_label.text()
        assert "Google Sheets: On" in dialog.preset_preview_label.text()
        assert dialog.export_type_combobox.currentText() == "Line"
        assert not dialog.include_google_sheets_checkbox.isChecked()
        assert dialog.apply_preset_button.isEnabled() and not dialog.export_button.isEnabled()
        assert dialog.filter_state is filters and dialog.df_for_grouping is grouping
        assert (dialog.db_file, dialog.excel_file) == (str(source), output)

        assert export_action.isEnabled()
        export_action.trigger()
        assert profiles.read_export_option_profile(outgoing) == profile
        assert json.loads(outgoing.read_text(encoding="utf-8"))["version"] == 2
        assert source.name not in outgoing.read_text() and output.name not in outgoing.read_text()
        dialog.apply_preset_button.click()
        assert dialog.export_type_combobox.currentText() == "Scatter"
        assert dialog.include_google_sheets_checkbox.isChecked()
    finally:
        dialog.close()


@pytest.mark.parametrize("outcome", ["cancel", "reject", "save-error", "replace"])
def test_import_replacing_applied_export_profile_keeps_active_options(monkeypatch, tmp_path, outcome):
    from metroliza.ui import export_option_profiles as profiles

    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    original = replace(_portable_export_profile(), base_preset="fast_diagnostics", export_type="line", google_sheets=False)
    replacement = _portable_export_profile()
    store = profiles.ExportOptionProfiles()
    store.save(original)
    before = store.path.read_bytes()
    path = tmp_path / "replacement.json"
    profiles.write_export_option_profile(path, replacement)
    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName",
                        lambda *_: (str(path) if outcome != "cancel" else "", ""))
    questions = []
    warnings = []

    def question(*args):
        questions.append(args[-1])
        return export_dialog.QMessageBox.StandardButton.No if outcome == "reject" else export_dialog.QMessageBox.StandardButton.Yes

    def fail_save(_profile):
        raise OSError("synthetic save failure")

    monkeypatch.setattr(export_dialog.QMessageBox, "question", question)
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *_: warnings.append(True))
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(original.profile_id))
        dialog.apply_preset_button.click()
        if outcome == "save-error":
            monkeypatch.setattr(dialog._export_option_profiles, "save", fail_save)
        dialog.profile_files_button.menu().actions()[0].trigger()

        assert questions == ([] if outcome == "cancel" else [export_dialog.QMessageBox.StandardButton.No])
        assert warnings == ([True] if outcome == "save-error" else [])
        assert dialog._active_preset() == (original.profile_id, original)
        assert dialog.export_type_combobox.currentText() == "Line"
        assert not dialog.include_google_sheets_checkbox.isChecked()
        if outcome == "replace":
            assert store.load() == [replacement]
            assert dialog.apply_preset_button.isEnabled()
            assert "Scatter" in dialog.preset_preview_label.text()
            dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData("full_report"))
            assert dialog._active_preset() == (original.profile_id, original)
            dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(replacement.profile_id))
            assert dialog.apply_preset_button.isEnabled()
            dialog.apply_preset_button.click()
            assert dialog._active_preset() == (replacement.profile_id, replacement)
            assert dialog.export_type_combobox.currentText() == "Scatter"
            assert dialog.include_google_sheets_checkbox.isChecked()
        else:
            assert store.path.read_bytes() == before
            assert dialog._saved_presets[original.profile_id] == original
            assert not dialog.apply_preset_button.isEnabled()
    finally:
        dialog.close()


def test_save_options_replacing_applied_profile_keeps_live_options(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QInputDialog
    from metroliza.ui import export_option_profiles as profiles

    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    original = _portable_export_profile()
    store = profiles.ExportOptionProfiles()
    store.save(original)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: (original.name, True))
    monkeypatch.setattr(export_dialog.QMessageBox, "question", lambda *_: export_dialog.QMessageBox.StandardButton.Yes)
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(original.profile_id))
        dialog.apply_preset_button.click()
        dialog.export_type_combobox.setCurrentText("Line")
        dialog.save_options_button.click()
        saved, = store.load()
        assert saved.export_type == "line"
        assert dialog._selected_preset_options()["export_type"] == "line"
        assert not dialog.apply_preset_button.isEnabled() and dialog.save_options_button.isEnabled()
        assert dialog.preset_preview_label.text() == f"Saved profile: {original.name}."
    finally:
        dialog.close()


@pytest.mark.parametrize("outcome", ["identical", "replace", "reject", "ambiguous"])
def test_portable_export_profile_matches_existing_composed_or_decomposed_name(monkeypatch, tmp_path, outcome):
    from unicodedata import normalize
    from metroliza.ui import export_option_profiles as profiles

    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    composed = "Żółć"
    decomposed = normalize("NFD", composed)
    original = replace(_portable_export_profile(), name=decomposed)
    store = profiles.ExportOptionProfiles()
    store.save(original)
    if outcome == "ambiguous":
        store.save(replace(original, name=composed))
    before = store.path.read_bytes()
    incoming = original if outcome == "identical" else replace(original, name=composed.upper(), export_type="line")
    path = tmp_path / "unicode.json"
    profiles.write_export_option_profile(path, incoming)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["profile"]["name"] == normalize("NFC", incoming.name)
    if outcome == "identical":
        document["profile"]["name"] = decomposed
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    assert profiles.read_export_option_profile(path).name == normalize("NFC", incoming.name)
    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    questions, warnings = [], []

    def question(*args):
        questions.append(args[-1])
        return export_dialog.QMessageBox.StandardButton.No if outcome == "reject" else export_dialog.QMessageBox.StandardButton.Yes

    monkeypatch.setattr(export_dialog.QMessageBox, "question", question)
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *_args: warnings.append(_args[-1]))
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        dialog.profile_files_button.menu().actions()[0].trigger()
        if outcome in {"identical", "replace"}:
            saved, = store.load()
            assert saved.name == decomposed and saved.profile_id == original.profile_id
            assert dialog.preset_combobox.currentData() == original.profile_id
            assert dialog.apply_preset_button.isEnabled()
            assert saved.export_type == ("line" if outcome == "replace" else "scatter")
        else:
            assert store.path.read_bytes() == before
            assert dialog.preset_combobox.currentData() == "fast_diagnostics"
        if outcome == "identical":
            assert store.path.read_bytes() == before
        assert questions == ([export_dialog.QMessageBox.StandardButton.No] if outcome in {"replace", "reject"} else [])
        if outcome == "ambiguous":
            assert warnings == ["More than one saved export profile matches this name. Rename the incoming profile and retry."]
        else:
            assert not warnings
    finally:
        dialog.close()


def test_profile_file_actions_are_locked_with_export_settings(monkeypatch, tmp_path):
    from metroliza.ui import export_option_profiles as profiles

    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    profile = _portable_export_profile()
    profiles.ExportOptionProfiles().save(profile)
    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName", lambda *_: pytest.fail("locked import picker"))
    monkeypatch.setattr(export_dialog.QFileDialog, "getSaveFileName", lambda *_: pytest.fail("locked export picker"))
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        dialog.preset_combobox.setCurrentIndex(dialog.preset_combobox.findData(profile.profile_id))
        dialog.apply_preset_button.click()
        assert dialog.profile_files_button.isEnabled() and dialog.save_options_button.isEnabled()
        dialog._export_starting = True
        dialog._refresh_background_controls()
        assert not dialog.profile_files_button.isEnabled() and not dialog.save_options_button.isEnabled()
        for action in dialog.profile_files_button.menu().actions():
            action.trigger()
    finally:
        dialog._export_starting = False
        dialog.close()


def test_export_profile_file_preserves_existing_destination_on_failed_commit(monkeypatch, tmp_path):
    from metroliza.ui import export_option_profiles as profiles

    original_save_file = profiles.QSaveFile

    class FailedSaveFile(original_save_file):
        def commit(self):
            assert not self.directWriteFallback()
            self.cancelWriting()
            return super().commit()

    target = tmp_path / "existing.json"
    target.write_bytes(b"previous destination")
    monkeypatch.setattr(profiles, "QSaveFile", FailedSaveFile)
    with pytest.raises(OSError, match="Could not save the export profile file"):
        profiles.write_export_option_profile(target, _portable_export_profile())
    assert target.read_bytes() == b"previous destination"


def test_export_profile_store_restores_pending_replacement_on_failed_sync(monkeypatch, tmp_path):
    from metroliza.ui import export_option_profiles as profiles

    store = profiles.ExportOptionProfiles(tmp_path / "profiles.ini")
    original = _portable_export_profile()
    store.save(original)
    before = store.path.read_bytes()
    settings = store._settings()
    statuses = iter((profiles.QSettings.Status.NoError, profiles.QSettings.Status.AccessError))
    failed_settings = types.SimpleNamespace(
        childGroups=settings.childGroups, contains=settings.contains,
        beginGroup=settings.beginGroup, value=settings.value, setValue=settings.setValue,
        remove=settings.remove, status=lambda: next(statuses), sync=lambda: None,
    )
    monkeypatch.setattr(store, "_settings", lambda: failed_settings)
    with pytest.raises(OSError, match="Could not save the export option profile"):
        store.save(replace(original, export_type="line"))
    settings.endGroup()
    settings.sync()
    assert store.path.read_bytes() == before
    assert profiles.ExportOptionProfiles(store.path).load() == [original]


@pytest.mark.parametrize(("mutation", "message"), [
    (lambda raw: raw.replace(b'"version": 2', b'"version": 3'), "Unsupported export profile version"),
    (lambda raw: raw.replace(b'"version": 2', b'"version": true'), "Unsupported export profile version"),
    (lambda raw: raw.replace(b'"version": 2', b'"version": 2, "version": 2'), "duplicate JSON field"),
    (lambda raw: raw.replace(b'"profile": {', b'"unknown": false, "profile": {'), "Expected a Metroliza"),
    (lambda raw: raw.replace(b'"profile": {', b'"profile": {"google_sheets": false,'), "duplicate JSON field"),
    (lambda raw: raw.replace(b'"profile": {', b'"profile": {"source_path": "private.db",'), "supported settings"),
    (lambda raw: raw.replace(b'"google_sheets": true', b'"google_sheets": 1'), "invalid settings"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'" Zmiana Nocna"'), "invalid name"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'"Zmiana Nocna "'), "invalid name"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'"Zmiana\\tNocna"'), "invalid name"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'"Zmiana\\u2028Nocna"'), "invalid name"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'"Zmiana\\u2029Nocna"'), "invalid name"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'"Zmiana\\u202eNocna"'), "invalid name"),
    (lambda raw: raw.replace(b'"Zmiana Nocna"', b'"Zmiana\\u2067Nocna"'), "invalid name"),
    (lambda raw: b'\xff' + raw, "valid UTF-8 JSON"),
    (lambda raw: raw + b' ' * 16_384, "16 KiB limit"),
])
def test_import_rejects_malformed_portable_profiles_before_preferences_write(monkeypatch, tmp_path, mutation, message):
    from metroliza.ui import export_option_profiles as profiles

    monkeypatch.setattr(profiles, "local_metroliza_directory", lambda: tmp_path / "settings")
    input_path = tmp_path / "malformed.json"
    profiles.write_export_option_profile(input_path, _portable_export_profile())
    input_path.write_bytes(mutation(input_path.read_bytes()))
    monkeypatch.setattr(export_dialog.QFileDialog, "getOpenFileName", lambda *_: (str(input_path), ""))
    warnings = []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *_args: warnings.append(_args[-1]))
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        before = dialog.preset_combobox.currentData()
        dialog.profile_files_button.menu().actions()[0].trigger()
        assert len(warnings) == 1 and message in warnings[0] and "private.db" not in warnings[0]
        assert not profiles.ExportOptionProfiles().path.exists()
        assert dialog.preset_combobox.currentData() == before and not dialog.apply_preset_button.isEnabled()
    finally:
        dialog.close()


def test_result_dialog_sanitizes_details_before_display_or_copy(monkeypatch):
    captured = {}

    class _Dialog:
        def exec(self):
            captured["executed"] = True

    monkeypatch.setattr(export_dialog, "QMessageBox", lambda _parent: _Dialog())
    monkeypatch.setattr(
        export_dialog,
        "_configure_export_result_dialog",
        lambda _dialog, **kwargs: captured.setdefault("display", kwargs["diagnostics"]),
    )
    monkeypatch.setattr(
        export_dialog,
        "_add_export_result_actions",
        lambda _dialog, **_kwargs: (None, None),
    )
    monkeypatch.setattr(export_dialog, "_connect_export_result_links", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        export_dialog,
        "_handle_export_result_action",
        lambda _dialog, **kwargs: captured.setdefault("copy", kwargs["diagnostics"]),
    )
    secret = "postgresql://operator:secret-password@host/reports"

    export_dialog.show_export_result_message(
        None,
        "error",
        "Export failed",
        "The export failed.",
        diagnostics=f"terminal_failure: RuntimeError: could not connect to {secret}",
    )

    assert captured["executed"]
    assert captured["display"] == captured["copy"]
    assert secret not in captured["display"]
    assert "could not connect" not in captured["display"]
    assert "terminal_failure" in captured["display"]
    assert "failure_type=ExportError" in captured["display"]


def test_path_filter_group_controls_and_button_state(monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        assert dialog.database_text_label.accessibleName() == "Export source database"
        assert dialog.excel_file_text_label.accessibleName() == "Output workbook – export path"
        assert dialog.select_excel_button.accessibleName() == "Browse [Ctrl+Shift+E] for output workbook"
        assert dialog.clear_filter_button.accessibleName() == "Clear filters [Ctrl+Shift+R] for export"
        assert dialog.clear_group_button.accessibleName() == "Clear grouping [Ctrl+Shift+Q] for export"
        assert dialog.export_button.property("workflowAction") == "run"
        assert not dialog.export_button.isEnabled()
        assert "Select both" in dialog.path_readiness_label.text()

        dialog.excel_file = tmp_path / "export.xlsx"
        dialog._set_path_field_value(dialog.excel_file_text_label, dialog.excel_file)
        dialog._update_export_button_enabled_state()

        assert not dialog.export_button.isEnabled()
        assert "Select a database file" in dialog.path_readiness_label.text()

        dialog.set_filter_state(FilterState(ax_values=("AX1",), has_nok_only=True))
        dialog.set_grouping_applied(True)

        class _ChildDialog:
            def __init__(self):
                self.closed = False
                self.deleted = False

            def close(self):
                self.closed = True

            def deleteLater(self):
                self.deleted = True

        filter_window = _ChildDialog()
        grouping_window = _ChildDialog()
        dialog.filter_window = filter_window
        dialog.grouping_window = grouping_window
        dialog.df_for_grouping = object()

        dialog._update_database_context(str(tmp_path / "source.db"))

        assert dialog.export_button.isEnabled()
        assert "Ready for export" in dialog.path_readiness_label.text()
        assert dialog.filter_query == export_dialog.DEFAULT_FILTER_QUERY
        assert dialog.filter_state is None
        assert dialog.select_filter_label.text() == NOT_APPLIED_LABEL
        assert dialog.df_for_grouping is None
        assert dialog.select_group_label.text() == "Not applied"
        assert dialog._selected_group_analysis_level() == "off"
        assert not hasattr(dialog, "group_analysis_level_combobox")
        assert not hasattr(dialog, "group_analysis_scope_combobox")
        assert dialog.filter_window is None
        assert dialog.grouping_window is None
        assert filter_window.closed and filter_window.deleted
        assert grouping_window.closed and grouping_window.deleted

        dialog.clear_filters()
        dialog.clear_grouping()

        assert dialog.filter_query == export_dialog.DEFAULT_FILTER_QUERY
        assert dialog.select_filter_label.text() == NOT_APPLIED_LABEL
        assert dialog.select_group_label.text() == "Not applied"
    finally:
        dialog.close()


def test_export_parent_honors_dirty_child_close_refusal(monkeypatch, tmp_path):
    original_db = str(tmp_path / "original.db")
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=original_db)

    class _RefusingChild:
        def __init__(self):
            self.allow_close = False
            self.close_calls = 0
            self.deleted = False

        def close(self):
            self.close_calls += 1
            return self.allow_close

        def deleteLater(self):
            self.deleted = True

    child = _RefusingChild()
    dialog.filter_window = child
    dialog.show()
    try:
        assert dialog._update_database_context(str(tmp_path / "replacement.db")) is False
        assert dialog.db_file == original_db
        assert dialog.filter_window is child
        assert child.deleted is False

        assert dialog.close() is False
        assert dialog.isVisible()
        assert dialog.filter_window is child

        child.allow_close = True
        assert dialog.close() is True
        assert child.deleted is True
        assert dialog.filter_window is None
    finally:
        child.allow_close = True
        dialog.close()


def test_output_mode_and_option_synchronization(monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "source.db"))
    try:
        dialog.excel_file = tmp_path / "source.xlsx"
        dialog.include_google_sheets_checkbox.setChecked(True)

        assert dialog._selected_export_target() == "google_sheets_drive_convert"
        assert dialog._selected_group_analysis_level() == "off"
        assert dialog._selected_group_analysis_scope() == "auto"
        assert not hasattr(dialog, "group_analysis_level_combobox")
        assert not hasattr(dialog, "group_analysis_scope_combobox")

        dialog.set_grouping_applied(True)
        assert dialog._selected_group_analysis_level() == "standard"
        assert dialog._selected_group_analysis_scope() == "auto"
        assert dialog.generate_html_dashboard_checkbox.isChecked()
        assert not dialog.generate_html_dashboard_checkbox.isEnabled()
        assert dialog.dashboard_visuals_button.isEnabled()

        _select_and_apply_preset(dialog, "HTML dashboard only")
        dialog._sync_html_dashboard_only_state()

        assert dialog._selected_export_target() == "html_dashboard"
        assert dialog.generate_html_dashboard_checkbox.isChecked()
        assert not dialog.generate_html_dashboard_checkbox.isEnabled()
        assert not dialog.include_google_sheets_checkbox.isChecked()
        assert not dialog.include_google_sheets_checkbox.isEnabled()
        assert dialog.select_excel_label.text() == "Dashboard:"
        assert str(dialog.excel_file).endswith("_dashboard.html")
        assert "HTML dashboard selected" in dialog.path_readiness_label.text()
        assert not dialog.dashboard_visuals_button.isHidden()
        assert dialog.dashboard_visuals_button.isEnabled()
        assert "Adjust HTML dashboard" in dialog.dashboard_visuals_button.toolTip()

        _select_and_apply_preset(dialog, "Main plots")
        dialog._sync_html_dashboard_only_state()

        assert dialog.select_excel_label.text() == "Output workbook:"
        assert str(dialog.excel_file).endswith("source.xlsx")
        assert dialog.include_google_sheets_checkbox.isEnabled()
    finally:
        dialog.close()


def test_deliverables_summary_tracks_export_context(monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path)
    try:
        summary = dialog.deliverables_summary_label.text()
        assert "Database: not selected" in summary
        assert "Output workbook: not selected" in summary
        assert "Preset: Main plots" in summary
        assert "HTML dashboard: off" in summary
        assert "Google Sheets: off" in summary
        assert "Grouping: off" in summary
        assert "Industrial context: off" in summary

        dialog._update_database_context(str(tmp_path / "source.db"))
        dialog.excel_file = tmp_path / "export.xlsx"
        dialog._set_path_field_value(dialog.excel_file_text_label, dialog.excel_file)
        dialog._update_export_button_enabled_state()
        dialog.include_google_sheets_checkbox.setChecked(True)
        dialog.generate_html_dashboard_checkbox.setChecked(True)
        dialog.include_industrial_context_checkbox.setChecked(True)
        dialog.set_grouping_applied(True)

        summary = dialog.deliverables_summary_label.text()
        assert "Database: source.db" in summary
        assert "Output workbook: export.xlsx" in summary
        assert "HTML dashboard: on (grouping)" in summary
        assert "Google Sheets: on" in summary
        assert "Grouping: on" in summary
        assert "Industrial context: on" in summary
        assert dialog.deliverables_summary_label.property("statusVariant") == "success"

        dialog.set_grouping_applied(False)
        _select_and_apply_preset(dialog, "HTML dashboard only")
        dialog._sync_html_dashboard_only_state()

        summary = dialog.deliverables_summary_label.text()
        assert "Dashboard: export_dashboard.html" in summary
        assert "HTML dashboard: standalone" in summary
        assert "Google Sheets: off (dashboard only)" in summary
    finally:
        dialog.close()


def test_select_excel_file_and_validation_warning_branches(monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "source.db"))
    try:
        selected_path = tmp_path / "manual.xlsx"
        monkeypatch.setattr(
            export_dialog.QFileDialog,
            "getSaveFileName",
            lambda *args: (str(selected_path), "Excel workbook (*.xlsx)"),
        )

        dialog.select_excel_file()

        assert dialog.excel_file == selected_path
        assert dialog.export_button.isEnabled()

        dialog.violin_plot_min_samplesize.setText("1")
        dialog.summary_plot_scale.setText("bad")
        dialog.validate_violin_plot_min_samplesize_input()
        dialog.validate_plot_scale_input()

        assert dialog.violin_plot_min_samplesize.text() == "1"
        assert dialog.summary_plot_scale.text() == "bad"
        assert "whole number of 2 or more" in dialog.violin_input_error.text()
        assert "whole number of 0 or more" in dialog.plot_scale_error.text()

        warnings = []
        monkeypatch.setattr(
            export_dialog.QMessageBox,
            "warning",
            lambda *args: warnings.append(args),
        )
        monkeypatch.setattr(
            export_dialog,
            "build_validated_export_request",
            lambda **kwargs: (_ for _ in ()).throw(ValueError("missing source rows")),
        )

        dialog.show()
        dialog.show_loading_screen()

        assert not warnings
        assert dialog.advanced_toggle_button.isChecked()
        assert dialog.focusWidget() is dialog.violin_plot_min_samplesize
        assert dialog.export_thread is None

        dialog.violin_plot_min_samplesize.setText("2")
        dialog.summary_plot_scale.setText("0,5")
        dialog.show_loading_screen()
        assert not warnings and dialog.focusWidget() is dialog.summary_plot_scale
        assert dialog.summary_plot_scale.text() == "0,5"

        dialog.chart_defaults_button.click()
        preset = dialog._selected_preset_options()
        assert dialog.violin_plot_min_samplesize.text() == str(preset["violin_plot_min_samplesize"])
        assert dialog.summary_plot_scale.text() == str(preset["summary_plot_scale"])
        assert not dialog.violin_input_error.text() and not dialog.plot_scale_error.text()
        dialog.show_loading_screen()

        assert warnings
        assert warnings[0][1] == "Export validation failed"
        assert "missing source rows" in warnings[0][2]
        assert dialog.export_thread is None
    finally:
        dialog.close()


def test_save_recipe_focuses_invalid_chart_option(monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "source.db"))
    from metroliza.ui import recipe_workspace

    capture_calls = []
    warnings = []
    monkeypatch.setattr(
        recipe_workspace,
        "open_capture_editor",
        lambda *args, **kwargs: capture_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        export_dialog.QMessageBox,
        "warning",
        lambda *args: warnings.append(args),
    )
    try:
        dialog.violin_plot_min_samplesize.setText("1")
        dialog.show()
        dialog.save_recipe_button.click()

        assert dialog.advanced_toggle_button.isChecked()
        assert dialog.focusWidget() is dialog.violin_plot_min_samplesize
        assert dialog.violin_plot_min_samplesize.accessibleDescription() == (
            "Enter a whole number of 2 or more."
        )
        assert capture_calls == []
        assert warnings == []

        dialog.violin_plot_min_samplesize.setText("2")
        dialog.summary_plot_scale.setText("bad")
        dialog.save_recipe_button.click()

        assert dialog.advanced_toggle_button.isChecked()
        assert dialog.focusWidget() is dialog.summary_plot_scale
        assert dialog.summary_plot_scale.accessibleDescription() == (
            "Enter a whole number of 0 or more."
        )
        assert capture_calls == []
        assert warnings == []
    finally:
        dialog.close()


def test_filter_group_window_guards_and_metadata_notice(monkeypatch, tmp_path):
    class _Parent(QDialog):
        def __init__(self):
            super().__init__()
            self.db_file = None

        def is_metadata_enrichment_active(self):
            return True

        def set_db_file(self, db_file):
            self.db_file = db_file

    _app()
    parent = _Parent()
    dialog = _build_dialog(monkeypatch, tmp_path, db_file="")
    dialog.setParent(parent)
    try:
        notices = []
        monkeypatch.setattr(
            export_dialog.QMessageBox,
            "information",
            lambda *args: notices.append(args),
        )

        assert dialog._refresh_metadata_enrichment_notice() is True
        assert not dialog.metadata_enrichment_notice_label.isHidden()

        dialog.open_filter_window()
        dialog.open_grouping_window()

        assert [notice[1] for notice in notices] == ["Database required", "Database required"]

        class _FakeChild:
            def __init__(self, *args, **kwargs):
                self.show_count = 0
                self.raise_count = 0
                self.activate_count = 0
                self.refresh_count = 0

            def isVisible(self):
                return self.show_count > 0

            def show(self):
                self.show_count += 1

            def raise_(self):
                self.raise_count += 1

            def activateWindow(self):
                self.activate_count += 1

            def refresh_data(self):
                self.refresh_count += 1

        monkeypatch.setattr(export_dialog, "FilterDialog", _FakeChild)
        monkeypatch.setattr(export_dialog, "DataGrouping", _FakeChild)
        dialog.db_file = str(tmp_path / "source.db")

        dialog.open_filter_window()
        dialog.open_filter_window()
        dialog.open_grouping_window()
        dialog.open_grouping_window()

        assert dialog.filter_window.show_count == 1
        assert dialog.filter_window.raise_count == 2
        assert dialog.grouping_window.show_count == 1
        assert dialog.grouping_window.refresh_count == 1
    finally:
        dialog.close()
        parent.close()


def test_export_dialog_helper_methods(monkeypatch, tmp_path):
    linked = export_dialog.format_message_with_clickable_links(
        "See https://example.invalid/a?b=1&c=2\nDone"
    )

    assert '<a href="https://example.invalid/a?b=1&amp;c=2">' in linked
    assert "<br>" in linked

    class _TerminalDialog:
        def __init__(self):
            self.calls = []

        def reject_as_terminal(self):
            self.calls.append("reject_as_terminal")

    terminal_dialog = _TerminalDialog()
    export_dialog._reject_progress_dialog_as_terminal(terminal_dialog)

    assert terminal_dialog.calls == ["reject_as_terminal"]

    class _LegacyDialog:
        def __init__(self):
            self.calls = []

        def request_terminal_close(self):
            self.calls.append("request_terminal_close")

        def reject(self):
            self.calls.append("reject")

    legacy_dialog = _LegacyDialog()
    export_dialog._reject_progress_dialog_as_terminal(legacy_dialog)

    assert legacy_dialog.calls == ["request_terminal_close", "reject"]

    exported_file = tmp_path / "export.xlsx"
    exported_file.write_text("placeholder", encoding="utf-8")
    reveals = []
    opened = []
    monkeypatch.setattr(export_dialog, "reveal_file_in_explorer", lambda path: reveals.append(path))
    monkeypatch.setattr(export_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)

    export_dialog.handle_export_result_link(
        None,
        QUrl.fromLocalFile(str(exported_file)).toString(),
        excel_file=exported_file,
    )
    export_dialog.handle_export_result_link(None, "https://example.invalid/result", excel_file=exported_file)

    assert reveals == []
    assert len(opened) == 2
    assert opened[0].toLocalFile() == str(exported_file)
    assert opened[1].scheme() == "https"


def test_reveal_file_in_explorer_failure_branch(tmp_path):
    with pytest.raises(FileNotFoundError):
        export_dialog.reveal_file_in_explorer(Path(tmp_path / "missing.xlsx"))


def test_export_lifecycle_success_cancel_and_terminal_paths(monkeypatch, tmp_path):
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "source.db"))
    try:
        dialog.excel_file = tmp_path / "source.xlsx"
        dialog.violin_plot_min_samplesize.setText("7")
        dialog.summary_plot_scale.setText("3")

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
        export_request = ExportRequest(
            paths=AppPaths(db_file=str(tmp_path / "source.db"), excel_file=str(tmp_path / "validated.xlsx")),
            options=ExportOptions(violin_plot_min_samplesize=7, summary_plot_scale=3),
        )
        validation_calls = {}
        monkeypatch.setattr(
            export_dialog,
            "build_validated_export_request",
            lambda **kwargs: validation_calls.update(kwargs) or export_request,
        )
        monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *args: None)

        class _Signal:
            def __init__(self):
                self.callbacks = []

            def connect(self, callback):
                self.callbacks.append(callback)

        class _FakeThread:
            def __init__(self):
                self.update_label = _Signal()
                self.update_progress = _Signal()
                self.error_occurred = _Signal()
                self.completed = _Signal()
                self.finished = _Signal()
                self.canceled = _Signal()
                self.running = True
                self.started = False
                self.stopped = False
                self.deleted = False
                self.export_target = "excel_xlsx"
                self.completion_metadata = {"excel_file": str(tmp_path / "validated.xlsx")}

            def start(self):
                self.started = True

            def isRunning(self):
                return self.running

            def stop_exporting(self):
                self.stopped = True

            def deleteLater(self):
                self.deleted = True

        events = []

        class _FakeProgressDialog:
            def __init__(self):
                self.shown = False
                self.accepted = False
                self.rejected_as_terminal = False
                self.cancel_button = export_dialog.QPushButton("Cancel")

            def show(self):
                self.shown = True

            def accept(self):
                self.accepted = True
                events.append("progress_accepted")

            def reject_as_terminal(self):
                self.rejected_as_terminal = True
                events.append("progress_rejected")

            def findChildren(self, *_args):
                return [self.cancel_button]

        progress_dialog = _FakeProgressDialog()
        loading_label = export_dialog.QLabel("")
        loading_bar = types.SimpleNamespace(setValue=lambda value: None)
        fake_thread = _FakeThread()
        monkeypatch.setattr(
            export_dialog,
            "create_worker_progress_dialog",
            lambda *args, **kwargs: (progress_dialog, loading_label, loading_bar, None),
        )
        monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: fake_thread)

        preview = "Group Analysis preview · one pair"
        dialog.last_result_row.set_result("completed", counts=preview, accessible_description=preview)
        dialog._update_export_button_enabled_state()
        assert not dialog.last_result_row.isHidden()
        dialog.show_loading_screen()
        assert dialog.last_result_row.isHidden()
        assert not dialog.last_result_row.summary.text()
        assert not dialog.last_result_row.summary.accessibleDescription()

        assert validation_calls["db_file"] == str(tmp_path / "source.db")
        assert dialog.excel_file == tmp_path / "validated.xlsx"
        assert dialog.violin_plot_min_samplesize.text() == "7"
        assert dialog.summary_plot_scale.text() == "3"
        assert fake_thread.started
        assert progress_dialog.shown
        assert not dialog.export_button.isEnabled()
        assert fake_thread.update_label.callbacks == [loading_label.setText]
        assert fake_thread.update_progress.callbacks == [loading_bar.setValue]

        dialog.stop_exporting()

        assert fake_thread.stopped
        assert dialog._cancel_requested is True
        assert not progress_dialog.cancel_button.isEnabled()
        assert "Cancel requested" in loading_label.text()

        notices = []

        def _record_information(*args):
            notices.append(args)
            events.append("message")

        monkeypatch.setattr(export_dialog.QMessageBox, "information", _record_information)
        cancel_results = []
        monkeypatch.setattr(
            export_dialog,
            "show_export_result_message",
            lambda *args, **kwargs: (
                cancel_results.append((args, kwargs)),
                events.append("rich_message"),
            ),
        )
        dialog.on_export_canceled()

        assert cancel_results[-1][0][2] == "Export cancelled"
        assert "cancelled" in dialog.last_result_row.summary.text()
        assert not dialog.last_result_row.findChildren(export_dialog.QPushButton)
        assert progress_dialog.rejected_as_terminal
        assert events[-2:] == ["progress_rejected", "rich_message"]
        assert not dialog.export_button.isEnabled()
        assert dialog.is_export_active()
        assert dialog._cancel_requested is False
        assert progress_dialog.cancel_button.isEnabled()

        result_messages = []
        monkeypatch.setattr(
            export_dialog,
            "build_export_completion_message",
            lambda **kwargs: (
                ("error", "Export failed", "The export did not complete its required output.")
                if kwargs.get("terminal_failure")
                else ("info", "Export complete", "Done")
            ),
        )
        monkeypatch.setattr(
            export_dialog,
            "show_export_result_message",
            lambda *args, **kwargs: (
                result_messages.append((args, kwargs)),
                events.append("rich_message"),
            ),
        )

        dialog.export_thread = fake_thread
        dialog.loading_dialog = progress_dialog
        events.clear()
        dialog.on_export_finished()

        assert progress_dialog.accepted
        assert result_messages
        assert events[:2] == ["progress_accepted", "rich_message"]
        assert dialog.export_error_message is None

        dialog.export_error_message = "disk full"
        events.clear()
        dialog.on_export_finished()

        assert result_messages[-1][0][2:4] == (
            "Export failed",
            "The export did not complete its required output.",
        )
        assert events[:2] == ["progress_accepted", "rich_message"]

        progress_dialog.accepted = False
        fake_thread.running = False
        dialog._export_terminal_handled = False
        dialog.export_error_message = None
        dialog._cancel_requested = False
        dialog.on_export_thread_stopped()

        assert progress_dialog.accepted
        assert dialog.export_button.isEnabled()
        assert fake_thread.deleted
        assert dialog.export_thread is None

        dialog.stop_exporting()

        assert not notices
    finally:
        dialog.close()


@pytest.mark.parametrize("produced", [("book.xlsx",), ("dash.html",), ("book.xlsx", "dash.html"), ()])
def test_w1_completion_actions_only_for_produced_files(monkeypatch, tmp_path, produced):
    _app()
    paths = tuple(tmp_path / name for name in produced)
    for path in paths:
        path.touch()
    (tmp_path / "stale.xlsx").touch()
    QApplication.clipboard().setText("previous")
    opened, revealed = [], []
    monkeypatch.setattr(export_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr(export_dialog, "reveal_file_in_explorer", lambda path: revealed.append(Path(path)))

    def acknowledge(box):
        buttons = {button.text(): button for button in box.buttons()}
        expected = {"OK"}
        if produced:
            expected.update({"Show in folder", "Copy paths"})
        if "book.xlsx" in produced:
            expected.add("Open workbook")
        if "dash.html" in produced:
            expected.add("Open dashboard")
        assert set(buttons) == expected
        for text, button in buttons.items():
            if text != "OK":
                button.click()
        return 0

    monkeypatch.setattr(export_dialog.QMessageBox, "exec", acknowledge)
    export_dialog.show_export_result_message(None, "info", "Done", "Done", artifacts=(*paths, tmp_path / "missing.html"))
    assert {url.toLocalFile() for url in opened} == {str(path) for path in paths}
    assert revealed == list(paths[:1])
    assert QApplication.clipboard().text() == ("\n".join(map(str, paths)) if produced else "previous")


def test_export_result_copy_rejects_replaced_artifact(monkeypatch, tmp_path):
    _app()
    dashboard = tmp_path / "dash.html"
    workbook = tmp_path / "book.xlsx"
    dashboard.touch()
    workbook.write_bytes(b"first")
    replacement = tmp_path / "replacement.xlsx"
    replacement.write_bytes(b"later")
    clipboard = QApplication.clipboard()
    clipboard.setText("previous")
    warnings = []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *args: warnings.append(args[1]))

    def acknowledge(box):
        replacement.replace(workbook)
        copy, = (button for button in box.buttons() if button.text() == "Copy paths")
        copy.click()
        return 0

    monkeypatch.setattr(export_dialog.QMessageBox, "exec", acknowledge)
    export_dialog.show_export_result_message(None, "info", "Done", "Done", artifacts=(dashboard, workbook))
    assert clipboard.text() == "previous"
    assert warnings == ["Output changed"]


@pytest.mark.parametrize("modeless", [False, True])
@pytest.mark.parametrize(("level", "details", "offers_guide"), [
    ("warning", "terminal_failure=ExportError", True),
    ("error", "terminal_failure=ExportError", True),
    ("error", "", False),
    ("info", "terminal_failure=ExportError", False),
])
def test_export_result_offers_diagnostic_guide_for_actionable_outcomes(
    monkeypatch, modeless, level, details, offers_guide,
):
    from PyQt6.QtWidgets import QWidget

    app = _app()
    parent = QWidget()
    opened = []
    monkeypatch.setattr(export_dialog, "open_manual", lambda *args: opened.append(args))

    def exercise(box):
        buttons = {button.text(): button for button in box.buttons()}
        assert bool(box.findChild(export_dialog.QLabel, "troubleshootingLink")) is (level != "info")
        assert ("Diagnostic incidents guide" in buttons) is offers_guide
        assert ("Copy diagnostics" in buttons) == bool(details)
        assert ("Report a problem…" in box.text()) is offers_guide
        if offers_guide:
            buttons["Diagnostic incidents guide"].click()
        else:
            buttons["OK"].click()
        return 0

    if not modeless:
        monkeypatch.setattr(export_dialog.QMessageBox, "exec", exercise)
    export_dialog.show_export_result_message(parent, level, "Export result", "Done", diagnostics=details, modeless=modeless)
    if modeless:
        box = parent.findChild(export_dialog.QMessageBox)
        assert box.isVisible()
        exercise(box)
    assert opened == ([(parent, "diagnostic_incidents")] if offers_guide else [])
    parent.close()
    app.processEvents()


@pytest.mark.parametrize("dismissal", ["close", "escape"])
def test_modeless_export_result_with_file_actions_can_be_dismissed(tmp_path, dismissal):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QMessageBox, QWidget

    app = _app()
    parent = QWidget()
    output = tmp_path / "report.xlsx"
    output.touch()
    export_dialog.show_export_result_message(
        parent, "info", "Done", "Done", artifacts=(output,), modeless=True,
    )
    box = parent.findChild(QMessageBox)
    assert box.isVisible()
    assert {button.text() for button in box.buttons()} >= {"OK", "Open workbook"}
    if dismissal == "close":
        assert box.close()
    else:
        QTest.keyClick(box, Qt.Key.Key_Escape)
    assert not box.isVisible()
    app.processEvents()


@pytest.mark.parametrize("reveal", [False, True])
def test_w1_actions_check_missing_files_and_open_failure(monkeypatch, tmp_path, reveal):
    _app()
    path = tmp_path / "gone.xlsx"
    warnings, opened = [], []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(export_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url) or False)
    monkeypatch.setattr(export_dialog, "reveal_file_in_explorer", lambda p: opened.append(p))
    if reveal:
        from metroliza.ui.result_actions import activate_result_file
        activate_result_file(None, path, reveal=lambda p: opened.append(p))
    else:
        export_dialog.handle_export_result_link(None, path.resolve().as_uri(), excel_file=path)
    assert not opened
    assert str(path) in warnings[-1] and "was moved or deleted" in warnings[-1]
    path.touch()
    export_dialog.handle_export_result_link(None, path.resolve().as_uri(), excel_file=path)
    assert len(opened) == 1
    assert path.name in warnings[-1]


def test_w1_failed_shell_reveal_warns_instead_of_raising(monkeypatch, tmp_path):
    # Raised inside a Qt slot this would abort the app (no sys.excepthook).
    import subprocess
    from metroliza.ui.result_actions import activate_result_file

    _app()
    path = tmp_path / "out.xlsx"
    path.touch()
    warnings = []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))

    def failing_reveal(_path):
        raise subprocess.CalledProcessError(3, ["xdg-open", str(tmp_path)])

    activate_result_file(None, path, reveal=failing_reveal)
    assert str(path) in warnings[-1] and "CalledProcessError" in warnings[-1]


def test_w1_local_folder_link_opens_folder(monkeypatch, tmp_path):
    _app()
    opened, warnings = [], []
    monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(export_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    export_dialog.handle_export_result_link(None, tmp_path.resolve().as_uri())
    assert [url.toLocalFile() for url in opened] == [str(tmp_path.resolve())]
    assert warnings == []


@pytest.mark.parametrize("status", ["complete", "complete_with_omissions", "cancelled", "failed"])
def test_w1_export_retains_typed_outcome_after_acknowledge(monkeypatch, tmp_path, status):
    from metroliza.exporting.export_outcomes import (
        ExportArtifactResult, ExportArtifactStatus, ExportRunResult, ExportRunStatus,
    )
    from metroliza.exporting.report_group_analysis import ReportGroupAnalysisPreview
    dialog = _build_dialog(monkeypatch, tmp_path)
    path = tmp_path / "result.xlsx"
    path.touch()
    completed = status in {"complete", "complete_with_omissions"}
    result = ExportRunResult(ExportRunStatus(status), (ExportArtifactResult(
        "workbook", "Workbook", ExportArtifactStatus.COMPLETE if completed else ExportArtifactStatus.FAILED,
        True, str(path),
    ),), ())
    QApplication.clipboard().setText("previous")
    opened, revealed = [], []
    monkeypatch.setattr(export_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr(export_dialog, "reveal_file_in_explorer", lambda path: revealed.append(Path(path)))
    sheet_name = "Group Analysis_1" if status == "complete_with_omissions" else "Group Analysis"
    dialog.export_thread = types.SimpleNamespace(
        export_run_result=result,
        completion_metadata={},
        _report_group_analysis_preview=ReportGroupAnalysisPreview("Group Analysis preview · one pair", sheet_name),
    )
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kw: None)
    try:
        dialog.on_export_finished()
        row = dialog.last_result_row
        assert not row.isHidden()
        assert "Last export" in row.summary.text()
        assert {"complete": "completed", "complete_with_omissions": "completed with warnings"}.get(status, status) in row.summary.text()
        import re
        assert re.search(r"\b\d{2}:\d{2}\b", row.summary.text())
        assert bool(row.findChildren(export_dialog.QPushButton)) == completed
        assert (path.name in row.summary.text()) == completed
        assert ("Group Analysis preview" in row.summary.text()) == completed
        assert (f"Open workbook and go to {sheet_name} for full evidence." in row.summary.text()) == completed
        assert ("Group Analysis preview" in row.summary.accessibleDescription()) == completed
        for button in row.findChildren(export_dialog.QPushButton):
            button.click()
        assert [url.toLocalFile() for url in opened] == ([str(path)] if completed else [])
        assert revealed == ([path] if completed else [])
        assert QApplication.clipboard().text() == (str(path) if completed else "previous")
        if completed:
            warnings = []
            monkeypatch.setattr(export_dialog.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
            QApplication.clipboard().setText("previous")
            replacement = tmp_path / "replacement.xlsx"
            replacement.touch()
            replacement.replace(path)
            copy, = (button for button in row.findChildren(export_dialog.QPushButton) if button.text() == "Copy paths")
            copy.click()
            assert QApplication.clipboard().text() == "previous"
            assert len(warnings) == 1 and "replaced after the analysis" in warnings[0]
            warnings.clear()
            path.unlink()
            for button in row.findChildren(export_dialog.QPushButton):
                button.click()
            assert len(opened) == len(revealed) == 1
            assert all("was moved or deleted" in warning and str(path) in warning for warning in warnings)
            assert len(warnings) == 3  # Open workbook, Show in folder and Copy paths.
            assert QApplication.clipboard().text() == "previous"
            path.touch()
            row.set_result("completed", (path,), validate=lambda _path: False)
            warnings.clear()
            for button in row.findChildren(export_dialog.QPushButton):
                button.click()
            assert len(warnings) == 3 and all("replaced after the analysis" in warning for warning in warnings)
            assert QApplication.clipboard().text() == "previous"
            assert len(opened) == len(revealed) == 1
    finally:
        dialog.export_thread = None
        dialog.close()


def test_export_preview_omits_manual_comparison_when_companion_dashboard_did_not_survive(monkeypatch, tmp_path):
    from metroliza.exporting.export_outcomes import (
        ExportArtifactResult, ExportArtifactStatus, ExportRunResult, ExportRunStatus,
    )
    from metroliza.exporting.report_group_analysis import ReportGroupAnalysisPreview

    dialog = _build_dialog(monkeypatch, tmp_path)
    workbook = tmp_path / "manual.xlsx"
    workbook.touch()
    result = ExportRunResult(ExportRunStatus.COMPLETE_WITH_OMISSIONS, (
        ExportArtifactResult("workbook", "Workbook", ExportArtifactStatus.COMPLETE, True, str(workbook)),
        ExportArtifactResult("html_dashboard", "Dashboard", ExportArtifactStatus.OMITTED, False),
    ), ())
    dialog.export_thread = types.SimpleNamespace(
        export_run_result=result,
        completion_metadata={},
        _report_group_analysis_preview=ReportGroupAnalysisPreview("Group Analysis preview · one pair", None),
    )
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: None)
    try:
        dialog.on_export_finished()
        row = dialog.last_result_row
        assert "completed with warnings" in row.summary.text()
        assert "Group Analysis preview" not in row.summary.text()
        assert not row.summary.accessibleDescription()
        assert {button.text() for button in row.findChildren(export_dialog.QPushButton)} == {
            "Open workbook", "Show in folder", "Copy paths",
        }
    finally:
        dialog.export_thread = None
        dialog.close()


def test_w1_local_link_opens_named_file_and_uses_basename(monkeypatch, tmp_path):
    _app()
    path = tmp_path / "work book.xlsx"
    path.touch()
    opened = []
    monkeypatch.setattr(export_dialog.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr(export_dialog, "reveal_file_in_explorer", lambda path: pytest.fail("link must open"))
    uri = path.resolve().as_uri()
    export_dialog.handle_export_result_link(None, uri, excel_file=path)
    assert opened[0].toLocalFile() == str(path)
    linked = export_dialog.format_message_with_clickable_links(uri)
    assert f'>{path.name}</a>' in linked
    assert f'href="{uri}"' in linked
