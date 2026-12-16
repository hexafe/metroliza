"""#1159: no workbook or HTML output is replaced without operation-specific consent."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import errno
import os
import time
import zipfile

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows file attributes")
@pytest.mark.parametrize("suffix", [".xlsx", ".html", ".metroliza.json", ".zip"])
def test_publication_lock_sidecar_is_hidden_on_windows(tmp_path, suffix):
    from stat import FILE_ATTRIBUTE_HIDDEN

    from metroliza.charts.export_html_dashboard import _dashboard_publication_lock, _output_lock_path

    target = tmp_path / f"result{suffix}"
    with _dashboard_publication_lock(target):
        pass

    lock_path = _output_lock_path(target)
    assert lock_path.stat().st_file_attributes & FILE_ATTRIBUTE_HIDDEN


def _export_thread(target, *, cancel=False, race=False):
    def pipeline(writer):
        sheet = writer.book.add_worksheet("Measurements")
        sheet.write(0, 0, "NOK")
        sheet.write(1, 0, 12.5)
        if race:
            target.write_bytes(b"created by another operation")
        return not cancel

    return SimpleNamespace(
        excel_file=str(target), run_export_pipeline=pipeline,
        begin_workbook_close=lambda: None, complete_workbook_close=lambda _: None,
    )


def test_export_existing_target_without_consent_keeps_old_bytes(tmp_path):
    from metroliza.charts.export_html_dashboard import _output_lock_path
    from metroliza.exporting.export_backends import ExcelExportBackend

    target = tmp_path / "export.xlsx"
    target.write_bytes(b"last complete workbook")
    with pytest.raises(FileExistsError, match="Save a copy"):
        ExcelExportBackend().run(_export_thread(target))
    assert target.read_bytes() == b"last complete workbook"
    assert set(tmp_path.iterdir()) == {target, _output_lock_path(target)}


def test_export_race_created_after_check_does_not_replace_target(tmp_path):
    from metroliza.charts.export_html_dashboard import _output_lock_path
    from metroliza.exporting.export_backends import ExcelExportBackend

    target = tmp_path / "export.xlsx"
    with pytest.raises(FileExistsError, match="Save a copy"):
        ExcelExportBackend().run(_export_thread(target, race=True))
    assert target.read_bytes() == b"created by another operation"
    assert set(tmp_path.iterdir()) == {target, _output_lock_path(target)}


@pytest.mark.parametrize("locked", [False, True])
def test_export_replace_requires_consent_and_locked_file_keeps_old_result(tmp_path, monkeypatch, locked):
    from metroliza.charts.export_html_dashboard import _output_lock_path
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import OutputConsent
    import os

    target = tmp_path / "export.xlsx"
    target.write_bytes(b"old workbook")
    thread = _export_thread(target)
    thread.replace_outputs = (OutputConsent.for_path(target),)
    if locked:
        def locked_replace(*_args):
            raise PermissionError("Excel lock")

        monkeypatch.setattr(os, "replace", locked_replace)
        with pytest.raises(PermissionError, match="Close it in Excel"):
            ExcelExportBackend().run(thread)
        assert target.read_bytes() == b"old workbook"
    else:
        assert ExcelExportBackend().run(thread)
        with zipfile.ZipFile(target) as package:
            assert b"12.5" in package.read("xl/worksheets/sheet1.xml")
            assert b"NOK" in package.read("xl/sharedStrings.xml")
    lock_path = _output_lock_path(target)
    assert set(tmp_path.iterdir()) == {target, lock_path}
    if os.name == "nt":
        from stat import FILE_ATTRIBUTE_HIDDEN

        assert lock_path.stat().st_file_attributes & FILE_ATTRIBUTE_HIDDEN


def test_export_cancel_keeps_old_target(tmp_path):
    from metroliza.exporting.export_backends import ExcelExportBackend

    target = tmp_path / "export.xlsx"
    target.write_bytes(b"old workbook")
    assert not ExcelExportBackend().run(_export_thread(target, cancel=True))
    assert target.read_bytes() == b"old workbook"
    assert set(tmp_path.iterdir()) == {target}


def test_publication_missing_output_directory_reports_requested_target(tmp_path):
    from metroliza.exporting.output_publication import publish_output

    staged = tmp_path / "staged.xlsx"
    staged.write_bytes(b"complete synthetic workbook")
    target = tmp_path / "missing" / "output.xlsx"
    with pytest.raises(FileNotFoundError) as caught:
        publish_output(staged, target)
    assert caught.value.filename == str(staged)
    assert caught.value.filename2 == str(target)
    assert set(tmp_path.iterdir()) == {staged}


def test_long_case_aliases_share_the_output_lock(tmp_path):
    from metroliza.charts.export_html_dashboard import _output_lock_path

    upper = _output_lock_path(tmp_path / ("M" * 200 + ".XLSX"))
    lower = _output_lock_path(tmp_path / ("m" * 200 + ".xlsx"))
    other = _output_lock_path(tmp_path / ("m" * 199 + "a.xlsx"))
    assert upper == lower and upper != other
    assert len(upper.name.encode("utf-8")) <= 80


def test_report_and_analytics_workbook_commits_cannot_both_use_the_same_consent(tmp_path, monkeypatch):
    import os

    from metroliza.charts.export_html_dashboard import _dashboard_publication_lock
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import OutputConsent, publish_output

    target = tmp_path / "shared.xlsx"
    target.write_bytes(b"last complete workbook")
    second_stage = tmp_path / "analytics.xlsx"
    second_stage.write_bytes(b"analytics workbook")
    report = _export_thread(target)
    consent = OutputConsent.for_path(target)
    report.replace_outputs = (consent,)
    replacing, release, competing, acquired = Event(), Event(), Event(), Event()
    backend = ExcelExportBackend()

    def replace_when_released(source, destination):
        replacing.set()
        assert release.wait(10)
        os.replace(source, destination)

    def publish_analytics():
        competing.set()
        with _dashboard_publication_lock(target):
            acquired.set()
            publish_output(second_stage, target, consents=(consent,))

    monkeypatch.setattr(backend, "replace_workbook", replace_when_released)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(backend.run, report)
        try:
            assert replacing.wait(10)
            second = pool.submit(publish_analytics)
            assert competing.wait(10)
            assert not acquired.wait(0.1)
        finally:
            release.set()
        assert first.result(timeout=10)
        with pytest.raises(FileExistsError, match="Output changed after confirmation"):
            second.result(timeout=10)
    with zipfile.ZipFile(target) as archive:
        assert b"NOK" in archive.read("xl/sharedStrings.xml")


@dataclass(frozen=True)
class _StagedAnalyticsResult:
    html_dashboard_path: str
    html_dashboard_assets_path: str
    workbook_path: str


def _publish_held_report_workbook(target, consent, replacing, release):
    from metroliza.exporting import output_publication
    from metroliza.exporting.export_backends import ExcelExportBackend

    thread = _export_thread(target)
    backend = ExcelExportBackend()
    commit = os.replace if consent is not None else os.rename

    def commit_when_released(source, destination):
        if Path(destination) == target:
            replacing.set()  # consent or absence has already been checked
            assert release.wait(30)
        commit(source, destination)

    if consent is not None:
        thread.replace_outputs = (consent,)
        backend.replace_workbook = commit_when_released
    else:
        def unsupported_hardlink(*_args):
            raise OSError(errno.EOPNOTSUPP, "synthetic filesystem without hard links")

        output_publication._WINDOWS = False
        output_publication.os.link = unsupported_hardlink
        output_publication._rename_noreplace = lambda *_args: False
        output_publication.os.rename = commit_when_released
    assert backend.run(thread)


def _publish_competing_analytics_family(target, dashboard, consents, waiting, result):
    from metroliza.charts import export_html_dashboard as locks
    from metroliza.industrial.tabular_output_publication import (
        TabularOutputFiles, TabularOutputPublication, publish_tabular_analysis,
    )
    from xlsxwriter import Workbook

    lock = locks._lock_dashboard_publication_file
    workbook_lock = locks._output_lock_path(target)

    def observe_lock(handle, *args, **kwargs):
        if Path(handle.name) == workbook_lock:
            waiting.set()
        return lock(handle, *args, **kwargs)

    def render(*, output_dashboard_file, output_workbook_file, output_assets_dir):
        assets = Path(f"{output_assets_dir}.generation-" + "a" * 32)
        assets.mkdir()
        (assets / "data.js").write_text("const synthetic = true;", encoding="utf-8")
        Path(output_dashboard_file).write_text("synthetic dashboard", encoding="utf-8")
        with Workbook(output_workbook_file) as workbook:
            workbook.add_worksheet().write(0, 0, "synthetic CSV")
        return _StagedAnalyticsResult(output_dashboard_file, str(assets), output_workbook_file)

    locks._lock_dashboard_publication_file = observe_lock
    publication = TabularOutputPublication(TabularOutputFiles(dashboard, target), (), replace_outputs=consents)
    try:
        publish_tabular_analysis(render, publication, should_cancel=lambda: False)
    except FileExistsError as error:
        result.send(str(error))
    else:
        result.send("published")
    finally:
        result.close()


def _join_publication_process(process):
    process.join(15)
    if process.is_alive():
        process.terminate()
        process.join(5)


def _publish_competing_fresh_workbook(target, waiting, result):
    from metroliza.exporting.output_publication import publish_output

    stage = target.parent / "other-staged.xlsx"
    try:
        stage.write_bytes(b"completed standalone workbook")
        waiting.set()
        publish_output(stage, target)
    except FileExistsError as error:
        result.send(str(error))
    else:
        result.send("published")
    finally:
        stage.unlink(missing_ok=True)
        result.close()


@pytest.mark.parametrize("mode", [
    "replace", pytest.param("legacy", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX rename fallback")),
    pytest.param("mixed", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX rename fallback")),
])
def test_report_and_competing_publication_serialize_in_separate_processes(tmp_path, mode):
    from metroliza.charts.export_html_dashboard import _output_lock_path
    from metroliza.exporting.output_publication import OutputConsent

    target, dashboard = tmp_path / "shared.xlsx", tmp_path / "csv.html"
    if mode == "replace":
        target.write_bytes(b"existing workbook")
        dashboard.write_bytes(b"existing dashboard")
        workbook_consent = OutputConsent.for_path(target)
        consents = (OutputConsent.for_path(dashboard), workbook_consent)
    else:
        workbook_consent = consents = None
    context = get_context("spawn")
    replacing, release, competing = (context.Event() for _ in range(3))
    receiver, sender = context.Pipe(duplex=False)
    report = context.Process(target=_publish_held_report_workbook, args=(target, workbook_consent, replacing, release))
    if mode == "mixed":
        contender = context.Process(target=_publish_competing_fresh_workbook, args=(target, competing, sender))
    else:
        contender = context.Process(target=_publish_competing_analytics_family,
                                    args=(target, dashboard, consents, competing, sender))
    report.start()
    try:
        assert replacing.wait(20)
        contender.start()
        sender.close()
        assert competing.wait(20)
        # The other process must wait even with a complete staged output and valid original consent.
        assert not receiver.poll(0.3)
    finally:
        release.set()
        _join_publication_process(report)
        if contender.pid is not None:
            _join_publication_process(contender)
        sender.close()
    with receiver:
        assert report.exitcode == contender.exitcode == 0
        expected_error = "changed after confirmation" if mode == "replace" else "already exists"
        assert receiver.poll(2) and expected_error in receiver.recv()
    expected = {target, _output_lock_path(target)}
    if mode != "mixed":
        expected.add(_output_lock_path(dashboard))
    if mode == "replace":
        expected.add(dashboard)
        assert dashboard.read_bytes() == b"existing dashboard"
    assert set(tmp_path.iterdir()) == expected
    with zipfile.ZipFile(target) as archive:
        assert b"NOK" in archive.read("xl/sharedStrings.xml")


def test_cancel_report_replacement_during_another_process_lock(tmp_path, monkeypatch):
    from metroliza.charts import export_html_dashboard as locks
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import OutputConsent
    from tests.test_export_html_dashboard import _hold_dashboard_publication_lock_in_process

    target = tmp_path / "shared.xlsx"
    target.write_bytes(b"last complete workbook")
    report = _export_thread(target)
    report.replace_outputs = (OutputConsent.for_path(target),)
    context = get_context("spawn")
    acquired, release = context.Event(), context.Event()
    holder = context.Process(target=_hold_dashboard_publication_lock_in_process,
                             args=(str(target), acquired, release))
    waiting = Event()
    lock = locks._lock_dashboard_publication_file

    def observe_lock(handle, *args, **kwargs):
        waiting.set()
        return lock(handle, *args, **kwargs)

    monkeypatch.setattr(locks, "_lock_dashboard_publication_file", observe_lock)
    holder.start()
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            assert acquired.wait(20)
            running = pool.submit(ExcelExportBackend().run, report)
            assert waiting.wait(5)
            report.export_canceled = True
            assert not running.result(timeout=2)
            assert holder.is_alive()
        finally:
            release.set()
            _join_publication_process(holder)
    assert holder.exitcode == 0
    assert target.read_bytes() == b"last complete workbook"
    lock_path = locks._output_lock_path(target)
    assert set(tmp_path.iterdir()) == {target, lock_path}


def _request(database, target, *, dashboard=False, html_only=False):
    from metroliza.exporting.export_dialog_service import build_validated_export_request

    return build_validated_export_request(
        db_file=database, excel_file=target,
        selected_preset="html_dashboard_only" if html_only else "fast_diagnostics",
        export_type="Line", export_target="html_dashboard" if html_only else "excel_xlsx",
        sorting_parameter="Date", violin_input="6", summary_scale_input="0",
        hide_ok_results=False, generate_html_dashboard=dashboard,
        filter_query=None, grouping_df=None,
    )


@pytest.fixture
def dialog_host(qapplication_session, monkeypatch, tmp_path):
    from metroliza.exporting.export_preset_utils import get_export_preset_label
    from tests.test_export_dialog_behavior import _build_dialog

    owned = []

    def create(choice, request):
        dialog = _build_dialog(monkeypatch, tmp_path, db_file=request.paths.db_file)
        owned.append(dialog)
        dialog.preset_combobox.setCurrentText(get_export_preset_label(request.options.preset))
        dialog.export_type_combobox.setCurrentText(request.options.export_type.title())
        dialog.sort_measurements_combobox.setCurrentText("Date" if request.options.sorting_parameter == "date" else "Sample #")
        dialog.violin_plot_min_samplesize.setText(str(request.options.violin_plot_min_samplesize))
        dialog.summary_plot_scale.setText(str(request.options.summary_plot_scale))
        dialog.hide_ok_results_checkbox.setChecked(request.options.hide_ok_results)
        dialog.include_google_sheets_checkbox.setChecked(request.options.export_target == "google_sheets_drive_convert")
        dialog.generate_html_dashboard_checkbox.setChecked(request.options.generate_html_dashboard)
        dialog.include_industrial_context_checkbox.setChecked(request.options.include_industrial_context)
        dialog.dashboard_visual_settings = deepcopy(request.options.dashboard_visual_settings)
        dialog.filter_query = request.filter_query
        dialog.df_for_grouping = request.grouping_df
        dialog.excel_file = Path(request.paths.excel_file or request.paths.html_dashboard_file)
        dialog._set_path_field_value(dialog.excel_file_text_label, dialog.excel_file)
        monkeypatch.setattr(dialog, "_choose_output_collision", lambda *_: choice)
        monkeypatch.setattr(dialog, "log_and_exit", lambda error: pytest.fail(f"Unexpected export error: {error}"))
        return dialog

    yield create
    for dialog in reversed(owned):
        assert dialog.close()


@pytest.mark.parametrize("choice", ["copy", "replace", "cancel"])
def test_export_operation_decision_copy_replace_cancel_and_db_switch(tmp_path, choice, dialog_host):
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "output.xlsx"
    target.write_bytes(b"old")
    request = _request("first.sqlite", target)
    host = dialog_host(choice, request)
    result = ExportDialog._confirm_output_publication(host, request)
    if choice == "cancel":
        assert result is None
    elif choice == "copy":
        assert result.paths.excel_file == str(tmp_path / "output (2).xlsx")
        assert not result.replace_outputs
    else:
        assert len(result.replace_outputs) == 1
        prompts = []
        host._choose_output_collision = lambda db, *args: prompts.append(db) or "cancel"
        assert ExportDialog._confirm_output_publication(host, _request("other.DB", target)) is None
        assert prompts == ["other.DB"]
    assert target.read_bytes() == b"old"


@pytest.mark.parametrize("changed", ["visual", "grouping"])
def test_real_publication_scope_rejects_consent_changes_then_accepts_restored_attempt(
    tmp_path, monkeypatch, dialog_host, changed,
):
    from metroliza.ui.export_dialog import ExportDialog
    from PyQt6.QtWidgets import QMessageBox

    target = tmp_path / "guarded.xlsx"
    target.write_bytes(b"last complete workbook")
    request = _request("selected.db", target)
    host = dialog_host("copy", request)
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: messages.append(_args[-1]))

    def change_during_consent(*_args):
        if changed == "visual":
            host.dashboard_visual_settings["marker_size"] = 17.0
        else:
            host.df_for_grouping = ({"REPORT_ID": 1, "GROUP": "new group"},)
        return "copy"

    monkeypatch.setattr(host, "_choose_output_collision", change_during_consent)
    assert ExportDialog._confirm_output_publication(host, request) is None
    assert messages and "Settings changed" in messages[0]
    assert host.excel_file == target
    assert target.read_bytes() == b"last complete workbook"
    assert not target.with_stem("guarded (2)").exists()
    host.dashboard_visual_settings = deepcopy(request.options.dashboard_visual_settings)
    host.df_for_grouping = request.grouping_df
    monkeypatch.setattr(host, "_choose_output_collision", lambda *_: "copy")
    result = ExportDialog._confirm_output_publication(host, request)
    assert result.paths.excel_file == str(target.with_stem("guarded (2)"))
    assert result.copy_output_from == str(target)
    assert not result.replace_outputs
    assert target.read_bytes() == b"last complete workbook"


def test_collision_prompt_defaults_to_cancel_and_shows_database_and_paths(monkeypatch, qapplication_session, tmp_path):
    from PyQt6.QtWidgets import QMessageBox
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "existing.xlsx"
    copy = tmp_path / "existing (2).xlsx"
    seen = []
    dialog = ExportDialog()

    def click_default(prompt):
        assert dialog._publication_admission_dialog is prompt and prompt.parent() is dialog
        seen.append((prompt.defaultButton().text(), prompt.text()))
        prompt.defaultButton().click()

    monkeypatch.setattr(QMessageBox, "exec", click_default)
    try:
        assert dialog._choose_output_collision("selected.sqlite3", (target,), (target,), copy) == "cancel"
        assert dialog._publication_admission_dialog is None
        assert seen[0][0] == "Cancel"
        assert all(value in seen[0][1] for value in ("selected.sqlite3", str(target), str(copy)))
    finally:
        dialog.close()


def test_default_copy_publishes_new_workbook_and_keeps_old_bytes(tmp_path, dialog_host):
    from metroliza.ui.export_dialog import ExportDialog
    from metroliza.exporting.export_backends import ExcelExportBackend

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"last complete NOK workbook")
    request = _request("chosen.DB", target)
    request = ExportDialog._confirm_output_publication(dialog_host("copy", request), request)
    copied = Path(request.paths.excel_file)
    assert ExcelExportBackend().run(_export_thread(copied))
    assert copied.exists() and target.read_bytes() == b"last complete NOK workbook"


def test_changed_file_invalidates_replacement_consent(tmp_path):
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import OutputConsent

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"old")
    thread = _export_thread(target)
    thread.replace_outputs = (OutputConsent.for_path(target),)
    target.write_bytes(b"different file after confirmation")
    with pytest.raises(FileExistsError, match="changed after confirmation"):
        ExcelExportBackend().run(thread)
    assert target.read_bytes() == b"different file after confirmation"


@pytest.mark.parametrize("replace_existing", [False, True])
def test_dashboard_publication_protects_old_html_and_assets(tmp_path, replace_existing):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting.output_publication import OutputConsent, write_dashboard_safely

    target = tmp_path / "out_dashboard.html"
    assets = tmp_path / "out_dashboard_assets"
    target.write_text("old NOK dashboard")
    assets.mkdir()
    old_asset = assets / "old.png"
    old_asset.write_bytes(b"old NOK asset")
    kwargs = dict(output_path=target, assets_dir=assets, sections=[], source_label="NOK")
    if replace_existing:
        result = write_dashboard_safely(write_export_html_dashboard, consents=(OutputConsent.for_path(target),), **kwargs)
        assert Path(result["html_dashboard_assets_path"]).is_dir()
        assert target.read_text() != "old NOK dashboard"
    else:
        with pytest.raises(FileExistsError):
            write_dashboard_safely(write_export_html_dashboard, **kwargs)
        assert target.read_text() == "old NOK dashboard"
        assert set(tmp_path.iterdir()) == {target, assets, tmp_path / f".{target.name}.publish.lock"}
    if replace_existing:
        assert not assets.exists()
    else:
        assert old_asset.read_bytes() == b"old NOK asset"


def test_copy_avoids_sidecar_collision_as_well_as_workbook(tmp_path, dialog_host):
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "out.xlsx"
    (tmp_path / "out_dashboard.html").write_text("existing dashboard")
    (tmp_path / "out (2)_dashboard_assets").mkdir()
    request = _request("chosen.db", target, dashboard=True)
    request = ExportDialog._confirm_output_publication(dialog_host("copy", request), request)
    assert request.paths.excel_file == str(tmp_path / "out (3).xlsx")
    assert request.paths.html_dashboard_file == str(tmp_path / "out (3)_dashboard.html")


def test_cancel_during_workbook_close_keeps_old_file(tmp_path, monkeypatch):
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import OutputConsent

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"old result")
    thread = _export_thread(target)
    thread.replace_outputs = (OutputConsent.for_path(target),)
    thread.complete_workbook_close = lambda _: setattr(thread, "export_canceled", True)
    assert not ExcelExportBackend().run(thread)
    assert target.read_bytes() == b"old result"
    assert set(tmp_path.iterdir()) == {target}


def test_dashboard_cancel_after_render_keeps_old_html_and_cleans_staging(tmp_path):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting.output_publication import OutputPublicationCanceled, OutputConsent, write_dashboard_safely

    target = tmp_path / "dashboard.html"
    target.write_text("last complete NOK dashboard")
    with pytest.raises(OutputPublicationCanceled):
        write_dashboard_safely(
            write_export_html_dashboard, output_path=target,
            assets_dir=tmp_path / "dashboard_assets", sections=[],
            consents=(OutputConsent.for_path(target),), should_cancel=lambda: True,
        )
    assert target.read_text() == "last complete NOK dashboard"
    assert set(tmp_path.iterdir()) == {target}


def test_collision_consent_does_not_cover_a_file_changed_while_prompt_open(tmp_path, dialog_host):
    from metroliza.ui.export_dialog import ExportDialog
    from metroliza.exporting.export_backends import ExcelExportBackend

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"original")
    original_request = _request("selected.db", target)
    host = dialog_host("replace", original_request)

    def choose(*_):
        target.write_bytes(b"another writer during confirmation")
        return "replace"

    host._choose_output_collision = choose
    request = ExportDialog._confirm_output_publication(host, original_request)
    thread = _export_thread(target)
    thread.replace_outputs = request.replace_outputs
    with pytest.raises(FileExistsError, match="changed after confirmation"):
        ExcelExportBackend().run(thread)
    assert target.read_bytes() == b"another writer during confirmation"


def test_export_start_rechecks_collision_after_database_change(monkeypatch, tmp_path):
    from metroliza.ui import export_dialog
    from tests.test_export_dialog_behavior import _build_dialog

    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(tmp_path / "first.sqlite"))
    target = tmp_path / "existing.xlsx"
    target.write_bytes(b"last complete NOK workbook")
    prompts, starts = [], []

    def cancel(prompt):
        prompts.append(prompt.text())
        prompt.button(export_dialog.QMessageBox.StandardButton.Cancel).click()

    monkeypatch.setattr(export_dialog.QMessageBox, "exec", cancel)
    monkeypatch.setattr(export_dialog, "create_export_data_thread", lambda request: starts.append(request))
    dialog.excel_file = target
    try:
        dialog.show_loading_screen()
        dialog._update_database_context(str(tmp_path / "second.DB"))
        dialog.show_loading_screen()
        assert len(prompts) == 2
        assert "first.sqlite" in prompts[0] and "second.DB" in prompts[1]
        assert starts == []
        assert target.read_bytes() == b"last complete NOK workbook"
    finally:
        dialog.close()


def test_dashboard_target_created_after_render_is_preserved(tmp_path):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting.output_publication import write_dashboard_safely

    target = tmp_path / "dashboard.html"

    def render(**kwargs):
        result = write_export_html_dashboard(**kwargs)
        target.write_text("NOK dashboard from another operation")
        return result

    with pytest.raises(FileExistsError, match="Save a copy"):
        write_dashboard_safely(render, output_path=target, assets_dir=tmp_path / "dashboard_assets", sections=[])
    assert target.read_text() == "NOK dashboard from another operation"
    assert set(tmp_path.iterdir()) == {target, tmp_path / f".{target.name}.publish.lock"}


def test_html_only_collision_copy_keeps_existing_dashboard(tmp_path, dialog_host):
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "dashboard.html"
    target.write_text("old NOK dashboard")
    request = _request("selected.sqlite", target, html_only=True)
    result = ExportDialog._confirm_output_publication(dialog_host("copy", request), request)
    assert result.paths.excel_file is None
    assert result.paths.html_dashboard_file == str(tmp_path / "dashboard (2).html")
    assert not result.replace_outputs
    assert target.read_text() == "old NOK dashboard"


@pytest.mark.parametrize("exists", [False, True])
def test_windows_publication_uses_no_replace_rename_policy(monkeypatch, tmp_path, exists):
    from metroliza.exporting import output_publication as publication

    temporary, target = tmp_path / "staged.xlsx", tmp_path / "out.xlsx"
    temporary.write_bytes(b"complete NOK workbook")
    if exists:
        target.write_bytes(b"old result")
    calls = []
    original_rename = publication.os.rename

    def windows_rename(source, destination):
        calls.append((source, destination))
        if destination.exists():
            raise FileExistsError(str(destination))
        original_rename(source, destination)

    monkeypatch.setattr(publication, "_WINDOWS", True)
    monkeypatch.setattr(publication.os, "rename", windows_rename)
    if exists:
        with pytest.raises(FileExistsError, match="Save a copy"):
            publication.publish_output(temporary, target)
        assert target.read_bytes() == b"old result" and temporary.exists()
    else:
        publication.publish_output(temporary, target)
        assert target.read_bytes() == b"complete NOK workbook" and not temporary.exists()
    assert calls == [(temporary, target)]


def test_replacement_consent_survives_validation_and_worker_creation(tmp_path, qapplication_session, dialog_host):
    from metroliza.exporting.contracts import validate_export_request
    from metroliza.exporting.export_data_thread import ExportDataThread
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"last complete NOK workbook")
    request = _request("selected.sqlite3", target)
    request = ExportDialog._confirm_output_publication(dialog_host("replace", request), request)
    validated = validate_export_request(request)
    worker = ExportDataThread(validated)
    assert worker.replace_outputs == request.replace_outputs
    assert len(worker.replace_outputs) == 1
    assert worker.db_file == "selected.sqlite3"
    assert target.read_bytes() == b"last complete NOK workbook"


def test_locked_dashboard_replace_keeps_old_html_assets_and_cleans_new_generation(monkeypatch, tmp_path):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting import output_publication as publication

    target = tmp_path / "dashboard.html"
    assets = tmp_path / "dashboard_assets"
    target.write_text("old NOK dashboard")
    assets.mkdir()
    (assets / "old.png").write_bytes(b"old NOK asset")
    consents = (publication.OutputConsent.for_path(target),)
    original_replace = publication.os.replace

    def locked(source, destination):
        if Path(destination) == target:
            raise PermissionError("locked dashboard")
        original_replace(source, destination)

    monkeypatch.setattr(publication.os, "replace", locked)
    with pytest.raises(PermissionError, match="existing file was kept"):
        publication.write_dashboard_safely(
            write_export_html_dashboard, consents=consents,
            output_path=target, assets_dir=assets, sections=[],
        )
    assert target.read_text() == "old NOK dashboard"
    assert (assets / "old.png").read_bytes() == b"old NOK asset"
    assert set(tmp_path.iterdir()) == {target, assets, tmp_path / f".{target.name}.publish.lock"}


def test_dashboard_assets_transient_windows_permission_error_is_retried(monkeypatch, tmp_path):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting import output_publication as publication

    target = tmp_path / "dashboard.html"
    rename = publication.os.rename
    attempts = []

    def temporarily_locked(source, destination):
        if Path(source).is_dir():
            attempts.append(Path(destination))
            if len(attempts) == 1:
                raise PermissionError(5, "simulated AV directory handle")
        return rename(source, destination)

    monkeypatch.setattr(publication.os, "rename", temporarily_locked)
    result = publication.write_dashboard_safely(
        write_export_html_dashboard, output_path=target,
        assets_dir=tmp_path / "dashboard_assets", sections=[], source_label="NOK",
    )
    assert target.is_file() and Path(result["html_dashboard_assets_path"]).is_dir()
    assert len(attempts) == 2
    assert "NOK" in target.read_text()


@pytest.mark.parametrize("kernel_noreplace", [True, False])
@pytest.mark.parametrize("error_number", [errno.EPERM, errno.EMLINK, errno.ENOTSUP, errno.EOPNOTSUPP])
def test_publication_without_hardlink_support_is_atomic_and_no_clobber(monkeypatch, tmp_path, error_number, kernel_noreplace):
    from metroliza.exporting import output_publication as publication

    temporary, target = tmp_path / "stage.xlsx", tmp_path / "output.xlsx"
    temporary.write_bytes(b"complete NOK workbook")
    monkeypatch.setattr(publication, "_WINDOWS", False)

    def unsupported(*_):
        raise OSError(error_number, "hard links unsupported")

    monkeypatch.setattr(publication.os, "link", unsupported)
    if not kernel_noreplace:
        monkeypatch.setattr(publication, "_rename_noreplace", lambda *_: False)
    open_file = Path.open

    def never_write_final_name(path, mode="r", *args, **kwargs):
        assert not (Path(path) == target and any(flag in mode for flag in "wxa")), "final name must not receive partial content"
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", never_write_final_name)
    moves = []
    real_rename, real_noreplace = publication.os.rename, publication._rename_noreplace
    monkeypatch.setattr(publication.os, "rename", lambda src, dst: moves.append(("rename", Path(src), Path(dst))) or real_rename(src, dst))
    if kernel_noreplace:
        monkeypatch.setattr(publication, "_rename_noreplace", lambda src, dst: moves.append(("noreplace", Path(src), Path(dst))) or real_noreplace(src, dst))
    publication.publish_output(temporary, target)
    # The final name is only ever produced by one whole-file rename of the complete staged file.
    assert [(src, dst) for _kind, src, dst in moves] == [(temporary, target)]
    assert target.read_bytes() == b"complete NOK workbook"
    assert not temporary.exists()
    temporary.write_bytes(b"other workbook")
    with pytest.raises(FileExistsError, match="Save a copy"):
        publication.publish_output(temporary, target)
    assert target.read_bytes() == b"complete NOK workbook"
    assert temporary.read_bytes() == b"other workbook"


def test_unsupported_hardlinks_do_not_blame_excel_for_folder_permissions(monkeypatch, tmp_path):
    from metroliza.exporting import output_publication as publication

    temporary, target = tmp_path / "stage.xlsx", tmp_path / "output.xlsx"
    temporary.write_bytes(b"complete NOK workbook")

    def denied(*_args, **_kwargs):
        raise PermissionError(13, "folder write denied")

    monkeypatch.setattr(publication, "_WINDOWS", False)
    monkeypatch.setattr(publication.os, "link", lambda *_: (_ for _ in ()).throw(PermissionError(1, "unsupported")))
    monkeypatch.setattr(publication, "_rename_noreplace", lambda *_: False)
    monkeypatch.setattr(publication.os, "rename", denied)
    with pytest.raises(OSError) as error:
        publication.publish_output(temporary, target)
    assert "Excel" not in str(error.value)
    assert temporary.read_bytes() == b"complete NOK workbook"
    assert not target.exists()


@pytest.mark.parametrize("dashboard", [False, True])
def test_save_copy_retries_publication_race_and_reports_actual_workbook(tmp_path, qapplication_session, dashboard, dialog_host):
    from metroliza.exporting.contracts import validate_export_request
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.export_data_thread import ExportDataThread
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"last complete NOK workbook")
    request = _request("selected.db", target, dashboard=dashboard)
    request = ExportDialog._confirm_output_publication(dialog_host("copy", request), request)
    worker = ExportDataThread(validate_export_request(request))
    first_copy = Path(worker.excel_file)
    worker.run_export_pipeline = _export_thread(first_copy, race=True).run_export_pipeline
    assert ExcelExportBackend().run(worker)
    actual = tmp_path / "out (3).xlsx"
    assert Path(worker.excel_file) == actual
    assert Path(worker._primary_output_file) == actual
    assert worker.completion_metadata["published_output_path"] == str(actual)
    assert worker.completion_metadata["local_xlsx_path"] == str(actual)
    assert actual.is_file()
    assert first_copy.read_bytes() == b"created by another operation"
    assert target.read_bytes() == b"last complete NOK workbook"
    if dashboard:
        assert Path(worker.html_dashboard_file) == tmp_path / "out (3)_dashboard.html"
        from metroliza.charts.export_html_dashboard import resolve_html_dashboard_assets_dir
        assert Path(worker.html_dashboard_assets_dir) == resolve_html_dashboard_assets_dir(worker.html_dashboard_file)


def test_save_copy_html_only_retries_race_after_render(tmp_path, qapplication_session, monkeypatch, dialog_host):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting import export_data_thread
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "dashboard.html"
    target.write_text("last complete NOK dashboard")
    request = _request("selected.db", target, html_only=True)
    request = ExportDialog._confirm_output_publication(dialog_host("copy", request), request)
    worker = export_data_thread.ExportDataThread(request)
    occupied = tmp_path / "dashboard (2).html"
    calls = []

    def render(**kwargs):
        result = write_export_html_dashboard(**kwargs)
        calls.append(result)
        if len(calls) == 1:
            occupied.write_text("NOK dashboard from another operation")
        return result

    monkeypatch.setattr(export_data_thread, "_write_export_html_dashboard", render)
    worker._write_html_dashboard_if_requested()
    actual = tmp_path / "dashboard (3).html"
    assert Path(worker.completion_metadata["html_dashboard_path"]) == actual
    assert Path(worker._primary_output_file) == actual
    assert actual.is_file()
    assert f"<h1>{actual.name}</h1>" in actual.read_text()
    assert target.read_text() == "last complete NOK dashboard"
    assert occupied.read_text() == "NOK dashboard from another operation"
    assert len(calls) == 2


@pytest.mark.parametrize("error_type,expected_attempts", [(PermissionError, 10), (OSError, 1)])
def test_dashboard_directory_move_retry_is_bounded_and_cleans_staging(monkeypatch, tmp_path, error_type, expected_attempts):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting import output_publication as publication

    target = tmp_path / "dashboard.html"
    target.write_text("last complete NOK dashboard")
    attempts, delays = [], []

    def locked(source, destination):
        attempts.append((source, destination))
        raise error_type("directory cannot move")

    monkeypatch.setattr(publication.os, "rename", locked)
    monkeypatch.setattr(time, "sleep", delays.append)
    with pytest.raises(error_type):
        publication.write_dashboard_safely(
            write_export_html_dashboard, output_path=target,
            assets_dir=tmp_path / "dashboard_assets", sections=[],
            consents=(publication.OutputConsent.for_path(target),),
        )
    assert len(attempts) == expected_attempts
    assert len(delays) == expected_attempts - 1 and sum(delays) < 2
    assert target.read_text() == "last complete NOK dashboard"
    assert set(tmp_path.iterdir()) == {target, tmp_path / f".{target.name}.publish.lock"}


def test_hardlink_fallback_failure_leaves_no_final_file(monkeypatch, tmp_path):
    from metroliza.exporting import output_publication as publication

    temporary, target = tmp_path / "stage.xlsx", tmp_path / "output.xlsx"
    temporary.write_bytes(b"next NOK workbook")
    monkeypatch.setattr(publication, "_WINDOWS", False)
    monkeypatch.setattr(publication.os, "link", lambda *_: (_ for _ in ()).throw(PermissionError(1, "unsupported")))
    monkeypatch.setattr(publication, "_rename_noreplace", lambda *_: (_ for _ in ()).throw(OSError(errno.ENOSPC, "simulated full disk")))
    with pytest.raises(OSError, match="full disk"):
        publication.publish_output(temporary, target)
    assert not target.exists()
    assert temporary.read_bytes() == b"next NOK workbook"


def test_save_copy_publication_stops_after_twenty_races_without_replacing(monkeypatch, tmp_path, qapplication_session, dialog_host):
    from metroliza.exporting import export_backends
    from metroliza.exporting.export_data_thread import ExportDataThread
    from metroliza.ui.export_dialog import ExportDialog

    target = tmp_path / "out.xlsx"
    target.write_bytes(b"last complete NOK workbook")
    request = _request("selected.db", target)
    request = ExportDialog._confirm_output_publication(dialog_host("copy", request), request)
    worker = ExportDataThread(request)
    worker.run_export_pipeline = _export_thread(target).run_export_pipeline
    calls = []

    def race(temporary, candidate, **kwargs):
        calls.append(candidate)
        candidate.write_bytes(b"NOK concurrent writer")
        raise FileExistsError("simulated publication collision")

    monkeypatch.setattr(export_backends, "publish_output", race)
    with pytest.raises(FileExistsError):
        export_backends.ExcelExportBackend().run(worker)
    assert len(calls) == len(set(calls)) == 20
    assert target.read_bytes() == b"last complete NOK workbook"
    assert all(path.read_bytes() == b"NOK concurrent writer" for path in calls)
    assert set(tmp_path.iterdir()) == {target, *calls}


@pytest.mark.parametrize("terminal", ["finished", "canceled"])
def test_copy_completion_dialog_links_to_actual_published_workbook(monkeypatch, tmp_path, qapplication_session, terminal):
    from metroliza.ui import export_dialog
    from tests.test_export_dialog_behavior import _build_dialog

    dialog = _build_dialog(monkeypatch, tmp_path, db_file="selected.db")
    dialog.excel_file = tmp_path / "out (2).xlsx"
    actual = tmp_path / "out (3).xlsx"
    actual.write_bytes(b"complete NOK workbook")
    dialog.export_thread = SimpleNamespace(
        export_target="excel_xlsx", completion_metadata={"published_output_path": str(actual)},
    )
    seen = []
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: seen.append(kwargs))
    try:
        getattr(dialog, f"on_export_{terminal}")()
        assert seen and Path(seen[0]["excel_file"]) == actual
    finally:
        dialog.export_thread = None
        dialog.close()


@pytest.mark.parametrize(("error_number", "supported"), [
    (errno.EINVAL, False), (errno.ENOSYS, False), (errno.ENOTSUP, False), (errno.EOPNOTSUPP, False),
    (errno.EEXIST, None), (errno.EACCES, None),
])
def test_rename_noreplace_errno_mapping(monkeypatch, tmp_path, error_number, supported):
    import ctypes
    from metroliza.exporting import output_publication as publication

    def renameat2(*_args):
        return -1

    fake_libc = type("FakeLibc", (), {})()
    fake_libc.renameat2 = renameat2
    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_k: fake_libc)
    monkeypatch.setattr(ctypes, "get_errno", lambda: error_number)
    if supported is False:
        assert publication._rename_noreplace(tmp_path / "a", tmp_path / "b") is False
    else:
        expected = FileExistsError if error_number == errno.EEXIST else PermissionError
        with pytest.raises(expected):
            publication._rename_noreplace(tmp_path / "a", tmp_path / "b")


def test_rename_noreplace_missing_symbol_falls_back(monkeypatch, tmp_path):
    import ctypes
    from metroliza.exporting import output_publication as publication

    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_k: object())
    assert publication._rename_noreplace(tmp_path / "a", tmp_path / "b") is False


def test_hardlink_exdev_fallback_never_copies_into_final_name(monkeypatch, tmp_path):
    from metroliza.exporting import output_publication as publication

    temporary, target = tmp_path / "stage.xlsx", tmp_path / "output.xlsx"
    temporary.write_bytes(b"complete NOK workbook")
    monkeypatch.setattr(publication, "_WINDOWS", False)
    monkeypatch.setattr(publication.os, "link", lambda *_: (_ for _ in ()).throw(OSError(errno.EXDEV, "cross-device")))
    publication.publish_output(temporary, target)
    assert target.read_bytes() == b"complete NOK workbook" and not temporary.exists()


def test_html_only_dashboard_creates_missing_output_directory(tmp_path):
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting.output_publication import write_dashboard_safely

    target = tmp_path / "new" / "nested" / "dashboard.html"
    result = write_dashboard_safely(
        write_export_html_dashboard, output_path=target,
        assets_dir=target.with_name("dashboard_assets"), sections=[],
    )
    assert Path(result["html_dashboard_path"]) == target
    assert target.is_file()
    assert not [path for path in target.parent.iterdir() if path.name.startswith(".metroliza-export-")]


def test_google_fallback_dashboard_cancel_reports_cancellation(tmp_path, monkeypatch):
    from metroliza.exporting import export_data_thread as module
    from metroliza.exporting.google_drive_export import GoogleDriveExportError
    from metroliza.exporting.output_publication import OutputPublicationCanceled
    from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

    request = ExportRequest(
        paths=AppPaths(db_file=str(tmp_path / "reports.db"), excel_file=str(tmp_path / "out.xlsx")),
        options=ExportOptions(export_target="google_sheets_drive_convert", generate_html_dashboard=True),
    )
    thread = module.ExportDataThread(request)

    def publish_workbook(worker):
        Path(worker.excel_file).write_bytes(b"synthetic workbook publication")
        return True

    thread.get_export_backend = lambda: SimpleNamespace(run=publish_workbook)

    def upload_fails(*_args, **_kwargs):
        raise GoogleDriveExportError("NOK upload failed")

    def dashboard_canceled():
        thread.export_canceled = True
        raise OutputPublicationCanceled()

    monkeypatch.setattr(module, "upload_and_convert_workbook", upload_fails)
    thread._write_html_dashboard_if_requested = dashboard_canceled
    canceled, completed, errors = [], [], []
    thread.canceled.connect(lambda: canceled.append(True))
    thread.completed.connect(lambda: completed.append(True))
    thread.error_occurred.connect(errors.append)

    thread.run()

    assert canceled == [True]
    assert completed == []
    assert errors == []


@pytest.mark.parametrize("stem", ["R" * 235, "測" * 70], ids=["long-ascii", "unicode-bytes"])
@pytest.mark.parametrize("mode", ["reject", "replace", "locked", "copy", "changed-consent"])
def test_bounded_dashboard_assets_preserve_publication_policy(tmp_path, monkeypatch, stem, mode):
    from metroliza.charts.export_html_dashboard import (
        resolve_html_dashboard_assets_dir, write_export_html_dashboard,
    )
    from metroliza.exporting import output_publication as publication

    target = tmp_path / f"{stem}.html"
    original = publication.write_dashboard_safely(
        write_export_html_dashboard, output_path=target,
        assets_dir=resolve_html_dashboard_assets_dir(target),
        sections=[{"header": "old", "charts": [{
            "chart_type": "histogram", "image_buffer": b"last complete image",
        }]}],
    )
    old_html = target.read_bytes()
    old_generation = Path(original["html_dashboard_assets_path"])
    old_names = {path.name for path in tmp_path.iterdir()}
    consent = publication.OutputConsent.for_path(target)
    kwargs = dict(
        output_path=target, assets_dir=resolve_html_dashboard_assets_dir(target), sections=[],
        consents=() if mode in {"reject", "copy"} else (consent,),
        copy_from=target if mode == "copy" else None,
    )
    if mode == "locked":
        def locked(*args, **kwargs):
            raise PermissionError("locked")
        monkeypatch.setattr(publication, "_publish_new_output", locked)
        monkeypatch.setattr(publication.os, "replace", locked)
    if mode == "changed-consent":
        target.write_bytes(b"another operation changed the dashboard")
        old_html = target.read_bytes()
    if mode in {"reject", "locked", "changed-consent"}:
        with pytest.raises(PermissionError if mode == "locked" else FileExistsError):
            publication.write_dashboard_safely(write_export_html_dashboard, **kwargs)
        assert {path.name for path in tmp_path.iterdir()} == old_names
    else:
        result = publication.write_dashboard_safely(write_export_html_dashboard, **kwargs)
        assert Path(result["html_dashboard_assets_path"]).is_dir()
        assert Path(result["html_dashboard_path"]).read_bytes() != old_html
        assert old_generation.exists() == (mode == "copy")
        if mode == "replace":
            assert Path(result["html_dashboard_path"]) == target
    if mode != "replace":
        assert target.read_bytes() == old_html
        assert next(old_generation.glob("*.png")).read_bytes() == b"last complete image"
    assert not list(tmp_path.glob(".metroliza-export-*"))


@pytest.mark.parametrize("stem", ["測定", "sample[1]"], ids=["unicode", "literal-glob"])
def test_copy_detects_bounded_or_legacy_asset_generation_without_html(tmp_path, stem):
    from metroliza.charts.export_html_dashboard import resolve_html_dashboard_assets_dir
    from metroliza.exporting.output_publication import conflicting_outputs, free_copy_path

    target = tmp_path / f"{stem}.html"
    legacy = target.with_name(f"{target.stem}_assets.generation-legacy")
    legacy.mkdir()
    (legacy / "kept.png").write_bytes(b"unowned legacy generation")
    assert legacy in conflicting_outputs((target,))
    assert free_copy_path(target, html_only=True) != target
    bounded = resolve_html_dashboard_assets_dir(target)
    current = bounded.with_name(f"{bounded.name}.generation-current")
    current.mkdir()
    assert current in conflicting_outputs((target,))
    assert (legacy / "kept.png").read_bytes() == b"unowned legacy generation"


def test_replacing_legacy_unicode_dashboard_retains_unowned_assets(tmp_path):
    from metroliza.charts.export_html_dashboard import (
        resolve_html_dashboard_assets_dir, write_export_html_dashboard,
    )
    from metroliza.exporting.output_publication import OutputConsent, write_dashboard_safely

    target = tmp_path / "測定.html"
    legacy = target.with_name(f"{target.stem}_assets")
    legacy.mkdir()
    (legacy / "old.png").write_bytes(b"legacy image")
    target.write_text(f'<img src="{legacy.name}/old.png">', encoding="utf-8")
    result = write_dashboard_safely(
        write_export_html_dashboard, output_path=target,
        assets_dir=resolve_html_dashboard_assets_dir(target), sections=[],
        consents=(OutputConsent.for_path(target),),
    )
    assert Path(result["html_dashboard_assets_path"]).is_dir()
    assert (legacy / "old.png").read_bytes() == b"legacy image"


@pytest.mark.parametrize('stem', ['x' * 245, '測' * 81 + 'ø'], ids=['ascii-bytes', 'unicode-bytes'])
@pytest.mark.parametrize('mode', ['complete', 'cancel', 'error', 'locked'])
def test_main_workbook_long_selected_name_keeps_atomic_policy(tmp_path, monkeypatch, stem, mode):
    from metroliza.charts.export_html_dashboard import _output_lock_path
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import OutputConsent

    target = tmp_path / (stem + '.xlsx')
    target.write_bytes(b'last complete workbook')
    thread = _export_thread(target, cancel=mode == 'cancel')
    thread.replace_outputs = (OutputConsent.for_path(target),)
    if mode == 'error':
        def fail(_writer):
            raise RuntimeError('pipeline failed')
        thread.run_export_pipeline = fail
    backend = ExcelExportBackend()
    if mode == 'locked':
        def locked(*_args):
            raise PermissionError('locked')
        monkeypatch.setattr(backend, 'replace_workbook', locked)
    if mode in {'error', 'locked'}:
        with pytest.raises(RuntimeError if mode == 'error' else PermissionError):
            backend.run(thread)
    else:
        assert bool(backend.run(thread)) == (mode == 'complete')
    if mode == 'complete':
        with zipfile.ZipFile(target) as package:
            assert package.testzip() is None
            assert b'12.5' in package.read('xl/worksheets/sheet1.xml')
    else:
        assert target.read_bytes() == b'last complete workbook'
    expected = {target}
    if mode in {"complete", "locked"}:
        lock_path = _output_lock_path(target)
        assert len(lock_path.name.encode("utf-8")) <= 80
        expected.add(lock_path)
    assert set(tmp_path.iterdir()) == expected


@pytest.mark.parametrize('stem', ['x' * 245, '測' * 81 + 'ø'], ids=['ascii-bytes', 'unicode-bytes'])
def test_generated_main_sidecar_and_copy_share_canonical_names(tmp_path, stem):
    from metroliza.charts.export_html_dashboard import resolve_html_dashboard_path, resolve_html_dashboard_assets_dir
    from metroliza.exporting.export_backends import ExcelExportBackend
    from metroliza.exporting.output_publication import free_copy_path, output_paths

    target = tmp_path / (stem + '.xlsx')
    target.write_bytes(b'last complete workbook')
    sidecar = resolve_html_dashboard_path(target)
    assert output_paths(target, dashboard=True) == (target, sidecar)
    assert len(sidecar.name.encode()) <= 180
    first_copy = free_copy_path(target, dashboard=True)
    first_sidecar = resolve_html_dashboard_path(first_copy)
    first_sidecar.write_bytes(b'existing sidecar from another operation')
    selected_copy = free_copy_path(target, dashboard=True)
    assert selected_copy != first_copy
    assert len(selected_copy.name.encode()) <= 180
    assert selected_copy == free_copy_path(target, dashboard=True)
    thread = _export_thread(target)
    thread.copy_output_from = target
    thread.html_dashboard_file = str(sidecar)
    thread.completion_metadata = {'local_xlsx_path': str(target)}
    assert ExcelExportBackend().run(thread)
    assert Path(thread.excel_file) == selected_copy
    assert Path(thread.html_dashboard_file) == resolve_html_dashboard_path(selected_copy)
    assert Path(thread.html_dashboard_assets_dir) == resolve_html_dashboard_assets_dir(thread.html_dashboard_file)
    assert target.read_bytes() == b'last complete workbook'
    assert first_sidecar.read_bytes() == b'existing sidecar from another operation'
    assert thread.completion_metadata['local_xlsx_path'] == str(selected_copy)
    assert first_copy not in set(tmp_path.iterdir())
    from metroliza.charts.export_html_dashboard import write_export_html_dashboard
    from metroliza.exporting.output_publication import write_dashboard_safely
    dashboard = Path(thread.html_dashboard_file)
    result = write_dashboard_safely(
        write_export_html_dashboard, output_path=dashboard,
        assets_dir=resolve_html_dashboard_assets_dir(dashboard), sections=[],
    )
    assert Path(result['html_dashboard_path']) == dashboard
    assert dashboard.is_file()
    assert Path(result['html_dashboard_assets_path']).is_dir()
