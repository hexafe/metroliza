"""Review regressions for #926. All input changes use disposable synthetic files."""

from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import sqlite3
import subprocess
import sys
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QFileDialog, QMessageBox
import pytest

from metroliza.app import workspace_file as files
from metroliza.app.workspace_session import WorkspaceConfiguration, WorkspaceSession
from metroliza.exporting.contracts import ExportOptions, validate_export_options
from metroliza.exporting.output_publication import OutputConsent
from metroliza.reports.db import DatabaseSourceChanged
from metroliza.ui import export_dialog
from tests.test_report_workspace_shell import (
    _create_workspace_reports, _open_workspace_menu, _saved_nok_workspace,
    app as app, wait_until, window as window,
)
from tests.test_workspace_cli import _READ_ONLY_CLI_SUBPROCESS


FIXTURES = Path(__file__).parent / "fixtures" / "workspaces"


def _synthetic_database(path):
    # Recreate the two 512-byte pages used by the frozen historical writers.
    # SQLite stores the last writer's library version at offset 96 in the header.
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "PRAGMA page_size=512; PRAGMA auto_vacuum=NONE; "
            "CREATE TABLE reports(id INTEGER PRIMARY KEY); INSERT INTO reports VALUES (1);"
        )
    with path.open("r+b") as stream:
        stream.seek(96)
        stream.write((3_053_001).to_bytes(4, "big"))
    return path


def _legacy_reports(tmp_path):
    source = tmp_path / "reports"
    (source / "batch").mkdir(parents=True)
    for name in ("batch/1.pdf", "batch.pdf", "a.pdf", "Z.pdf"):
        (source / name).write_bytes(name.encode("ascii"))
    return source


def _append(database):
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS arrivals(id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO arrivals DEFAULT VALUES")


def _count_reads(monkeypatch):
    reads = Counter()
    digest = files._file_digest

    def counted(path):
        reads[path] += 1
        return digest(path)

    monkeypatch.setattr(files, "_file_digest", counted)
    return reads


def test_database_growth_needs_consent_and_only_a_successful_save_updates_identity(tmp_path, monkeypatch):
    database = _synthetic_database(tmp_path / "live.sqlite")
    document = _saved_nok_workspace(tmp_path, database)
    original = document.read_bytes()
    _append(database)
    reads = _count_reads(monkeypatch)
    prepared = files.prepare_workspace(document)
    issue, = prepared.diagnostics
    assert issue.code == "changed" and prepared.database is None and prepared.database_binding is None
    with pytest.raises(ValueError, match="Relink"):
        WorkspaceSession.from_prepared(prepared)
    assert "results may differ" in issue.action.lower() and "unchanged copy" in issue.action
    with pytest.raises(ValueError, match="did not match"):
        prepared.relink({"database": database})
    accepted = prepared.relink({}, accept_changed_inputs=("database",))
    session = WorkspaceSession.from_prepared(accepted)
    assert session.dirty and session.configuration.database_file == str(database)
    assert session.configuration.report_filter == files.REPORT_NOK_FILTER
    session.database_binding.require(database)
    assert reads == {database: 1}
    with pytest.raises(FileExistsError):
        session.save()
    assert session.dirty and document.read_bytes() == original
    session.save(consents=(OutputConsent.for_path(document),))
    assert not session.dirty and document.read_bytes() != original
    assert not files.prepare_workspace(document).diagnostics
    _append(database)
    with pytest.raises(DatabaseSourceChanged):
        session.database_binding.require(database)


def test_relink_does_not_read_an_already_verified_database_again(tmp_path, monkeypatch):
    database = _synthetic_database(tmp_path / "data.sqlite")
    source = tmp_path / "input"
    source.mkdir()
    (source / "reading.pdf").write_bytes(b"report")
    document = WorkspaceSession(WorkspaceConfiguration("reports", str(source), str(database))).save(
        tmp_path / "run.metroliza-workspace",
    )
    moved = source.rename(tmp_path / "moved")
    reads = _count_reads(monkeypatch)
    opened = files.prepare_workspace(document).relink({"source": moved})
    assert not opened.unresolved and opened.database == str(database)
    assert reads == {database: 1, moved / "reading.pdf": 1}


@pytest.mark.parametrize("version", [1, 2])
def test_old_writer_frozen_inputs_across_native_folder_orders(tmp_path, monkeypatch, version):
    # Unmodified write_workspace from ab914aa5 (v1) and 488b8d03 (v2, with
    # grouping) on POSIX. Only redirect their machine-specific absolute paths.
    raw = json.loads((FIXTURES / f"v{version}.metroliza-workspace").read_bytes())
    assert raw["version"] == version
    source = _legacy_reports(tmp_path)
    database = _synthetic_database(tmp_path / "reports.sqlite")
    raw["state"]["source"]["path"] = str(source)
    raw["state"]["database"]["path"] = str(database)
    document = tmp_path / "copied.metroliza-workspace"
    document.write_text(json.dumps(raw), encoding="utf-8")
    # Component order differs from sorting slash-separated text (batch vs
    # batch.pdf). Windows also folds case. Exercise the latter on Linux.
    monkeypatch.setattr(type(source), "__lt__", lambda a, b: PureWindowsPath(a) < PureWindowsPath(b))
    reads = _count_reads(monkeypatch)
    prepared = files.prepare_workspace(document)
    assert not prepared.unresolved
    assert (WorkspaceSession.from_prepared(prepared).configuration.report_grouping_draft is not None) == (version == 2)
    assert reads == {p: 1 for p in (database, *source.rglob("*.pdf"))}
    (source / "batch/1.pdf").write_bytes(b"edited")
    _append(database)
    changed = files.prepare_workspace(document)
    assert [(d.field, d.code) for d in changed.diagnostics] == [("source", "changed"), ("database", "changed")]
    assert changed.database is changed.source is None


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_foreign_paths_can_be_relinked_but_never_probed(tmp_path, version):
    raw = json.loads((FIXTURES / f"v{version}.metroliza-workspace").read_bytes())
    if os.name != "nt":
        raw["state"]["source"]["path"] = r"C:\archive\reports"
        raw["state"]["database"]["path"] = r"C:\archive\reports.sqlite"
    document = tmp_path / "legacy.metroliza-workspace"
    document.write_text(json.dumps(raw), encoding="utf-8")
    prepared = files.prepare_workspace(document)
    assert prepared.unresolved == ["source", "database"]
    assert all(issue.code == "machine_specific" for issue in prepared.diagnostics)
    source = _legacy_reports(tmp_path)
    choices = {"source": source, "database": _synthetic_database(tmp_path / "reports.sqlite")}
    assert prepared.relink(choices).locations == choices
    (source / "batch/1.pdf").write_bytes(b"edited")
    with pytest.raises(ValueError, match="did not match the saved source"):
        prepared.relink(choices)


@pytest.mark.parametrize("changed_again", ["source", "database"])
def test_confirmation_is_bound_to_the_checked_folder_and_wal(tmp_path, monkeypatch, changed_again):
    database = _synthetic_database(tmp_path / "live.sqlite")
    source = tmp_path / "reports"
    source.mkdir()
    report = source / "original.pdf"
    report.write_bytes(b"one")
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        document = WorkspaceSession(WorkspaceConfiguration("reports", str(source), str(database))).save(
            tmp_path / "input.metroliza-workspace",
        )
        with connection:
            connection.execute("INSERT INTO reports DEFAULT VALUES")
        report.write_bytes(b"two")
        reads = _count_reads(monkeypatch)
        prepared = files.prepare_workspace(document)
        assert prepared.unresolved == ["source", "database"]
        with pytest.raises(ValueError, match="Choose the source"):
            prepared.relink({}, accept_changed_inputs=("database",))
        accepted = prepared.relink({}, accept_changed_inputs=("source", "database"))
        assert WorkspaceSession.from_prepared(accepted).dirty
        if changed_again == "source":
            (source / "another.pdf").write_bytes(b"three")
        else:
            with connection:
                connection.execute("INSERT INTO reports DEFAULT VALUES")
        with pytest.raises(ValueError, match="changed while"):
            prepared.relink({}, accept_changed_inputs=("source", "database"))
        assert reads == {report: 1, database: 1, Path(str(database) + "-wal"): 1}


@pytest.mark.parametrize("reason", ["wrong_kind", "unavailable", "unstable"])
def test_failed_checks_are_not_acceptable_content_changes(tmp_path, monkeypatch, reason):
    database = _synthetic_database(tmp_path / "live.sqlite")
    document = _saved_nok_workspace(tmp_path, database)
    if reason == "wrong_kind":
        database.unlink()
        database.mkdir()
    elif reason == "unavailable":
        def denied(path):
            raise PermissionError("private")
        monkeypatch.setattr(files, "_file_digest", denied)
    else:
        digest = files.hashlib.file_digest

        def concurrent_edit(stream, algorithm):
            result = digest(stream, algorithm)
            _append(database)
            return result
        monkeypatch.setattr(files.hashlib, "file_digest", concurrent_edit)
    prepared = files.prepare_workspace(document)
    issue, = prepared.diagnostics
    assert issue.code == reason and issue.requires_relink
    assert "private" not in issue.action
    with pytest.raises(ValueError):
        prepared.relink({}, accept_changed_inputs=("database",))


def test_cli_folder_checks_are_read_only_and_do_not_start_plugins(tmp_path):
    source = tmp_path / "private"
    source.mkdir()
    (source / "reading.pdf").write_bytes(b"report")
    document = WorkspaceSession(WorkspaceConfiguration("reports", str(source))).save(
        tmp_path / "analysis.metroliza-workspace",
    )
    moved = source.rename(tmp_path / "private-copy")
    plugin = tmp_path / "configured.py"
    plugin.write_text("from pathlib import Path\nPath('plugin-ran').touch()\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-B", "-c", _READ_ONLY_CLI_SUBPROCESS, "open-workspace",
         str(document), "--source", str(moved), "--json"],
        cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False,
        env={
            **os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
            "PYMUPDF_LOG": f"path:{tmp_path / 'unexpected-log'}",
            "PARSER_EXTERNAL_PLUGIN_PATHS": str(plugin),
        },
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr and "private" not in result.stdout
    assert json.loads(result.stdout)["status"] == "verified"


def test_cli_can_open_the_canonical_saved_analysis_without_a_parser_registry(tmp_path):
    from tests.test_workspace_lifecycle import _reference_session

    document = _reference_session(tmp_path).save(tmp_path / "canonical.metroliza-workspace")
    result = subprocess.run(
        [sys.executable, "-B", "-c", _READ_ONLY_CLI_SUBPROCESS, "open-workspace", str(document), "--json"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert json.loads(result.stdout)["status"] == "verified"


def test_cli_open_requires_explicit_consent_or_verified_replacement(tmp_path):
    database = _synthetic_database(tmp_path / "private.sqlite")
    document = _saved_nok_workspace(tmp_path, database)
    copy = shutil.copyfile(database, tmp_path / "original.sqlite")
    _append(database)
    before = document.read_bytes()

    def run(*options):
        return subprocess.run(
            [sys.executable, "-B", "-m", "metroliza.app.cli", "open-workspace", str(document), *options],
            capture_output=True, text=True, timeout=30, check=False,
        )

    refused = run()
    assert refused.returncode == 2 and "--accept-changed-inputs" in refused.stderr
    assert "results may differ" in refused.stderr.lower() and "--database" in refused.stderr
    accepted = run("--accept-changed-inputs")
    assert accepted.returncode == 0 and "results may differ" in accepted.stdout.lower()
    assert "private" not in accepted.stdout and document.read_bytes() == before
    assert run("--database", str(database), "--accept-changed-inputs").returncode == 2
    database.unlink()
    missing = run("--accept-changed-inputs", "--json")
    assert missing.returncode == 2 and json.loads(missing.stdout)["diagnostics"] == {"database": "missing"}
    assert run("--database", str(copy)).returncode == 0


@pytest.mark.parametrize("version", [3, 4, 5, 6, 99])
def test_gui_explains_newer_or_unreadable_analysis_before_open(window, app, tmp_path, monkeypatch, version):
    database = _synthetic_database(tmp_path / "live.sqlite")
    document = _saved_nok_workspace(tmp_path, database)
    wire = json.loads(document.read_bytes())
    wire["version"] = version
    wire["state"]["report_analysis"] = {"unknown": "private"}
    document.write_text(json.dumps(wire), encoding="utf-8")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    _open_workspace_menu(window, app, monkeypatch, document)
    message, = warnings
    assert "newer" in message.lower() and "Metroliza" in message and "private" not in message
    assert not window.db_file


def test_busy_recent_workspace_reports_why_it_cannot_open(window, tmp_path, monkeypatch):
    document = WorkspaceSession().save(tmp_path / "recent.metroliza-workspace")
    window.recent_locations.record("workspaces", document)
    window._refresh_recent_menus()
    commands = window._workspace_files()
    with monkeypatch.context() as patch:
        patch.setattr(commands, "task", object())
        window.statusBar().clearMessage()
        window.recent_workspace_menu.actions()[0].trigger()
        assert "finish" in window.statusBar().currentMessage().lower()
        assert commands.session.filename is None


@pytest.mark.parametrize("choice", ["Use current content", "Locate another copy", "Cancel"])
def test_gui_explicitly_offers_current_data_another_copy_and_cancel(window, app, tmp_path, monkeypatch, choice):
    database = _create_workspace_reports(tmp_path, "live.sqlite", ("A",))
    document = _saved_nok_workspace(tmp_path, database)
    copy = shutil.copyfile(database, tmp_path / "copy.sqlite")
    _append(database)
    original = document.read_bytes()
    prompts = []
    execute = QMessageBox.exec

    def confirm(box):
        labels = {button.text(): button for button in box.buttons()}
        prompts.append((box.text(), set(labels), box.defaultButton().text()))
        button = labels.get(choice, box.defaultButton())
        QTimer.singleShot(0, button.click)
        return execute(box)

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(copy), ""))
    commands = window._workspace_files()
    commands.open(str(document))
    wait_until(app, lambda: commands.task is None)
    (text, labels, default), = prompts
    assert "results may differ" in text.lower() and "save" in text.lower()
    assert {"Use current content", "Locate another copy", "Cancel"} == labels and default == "Cancel"
    assert document.read_bytes() == original
    if choice == "Cancel":
        assert not window.db_file and commands.session.filename is None and window.export_dialog is None
        return
    assert window.db_file == str(copy if choice == "Locate another copy" else database) and commands.dirty
    assert window.export_dialog.filter_state == files.REPORT_NOK_FILTER


def test_confirming_a_replaced_open_database_rebinds_its_grouping_draft(window, app, tmp_path, monkeypatch):
    from tests.test_workspace_lifecycle import _draft

    database = _create_workspace_reports(tmp_path, "same.sqlite", ("A",))
    assert window.set_db_file(str(database))
    document = tmp_path / "draft.metroliza-workspace"
    files.write_workspace(
        document, window.workspace_context.snapshot, "reports", report_grouping_draft=_draft(),
        database_binding=window._database_source_binding(database),
    )
    replacement = _create_workspace_reports(tmp_path, "new.sqlite", ("A", "B"))
    replacement.replace(database)
    commands = window._workspace_files()
    monkeypatch.setattr(commands, "_changed_input_choice", lambda _issue: "current")
    _open_workspace_menu(window, app, monkeypatch, document)
    assert commands.session.filename == document and commands.dirty
    assert window.get_report_grouping_draft(str(database)) == _draft()
    window._database_source_binding(database).require(database)


def test_restore_without_optional_checkbox_preserves_chart_values_and_preferences(window, monkeypatch):
    writes = []
    monkeypatch.setattr(export_dialog, "save_export_dialog_config", lambda *args: writes.append(args))
    monkeypatch.setattr(export_dialog.ExportDialog, "_load_dialog_config", lambda _: {"selected_preset": "fast_diagnostics"})
    dialog = export_dialog.ExportDialog(window)
    monkeypatch.setattr(dialog, "_store_option_profile", lambda *args: writes.append(args))
    writes.clear()
    before = dialog.config.copy()
    options = validate_export_options(ExportOptions(
        preset="full_report", export_type="scatter", violin_plot_min_samplesize=17,
        summary_plot_scale=4, generate_summary_sheet=True,
    ))
    with monkeypatch.context() as patch:
        patch.delattr(dialog, "include_industrial_context_checkbox")
        dialog.restore_workspace_options(options)
        assert not dialog._preset_pending()
        assert dialog.violin_plot_min_samplesize.text() == "17" and dialog.summary_plot_scale.text() == "4"
        assert dialog.workspace_export_options() == options
        assert not writes and dialog.config == before


def test_sweep_only_this_writers_older_staging_files(tmp_path, monkeypatch):
    target = tmp_path / "a[1].metroliza-workspace"
    staged = []

    def interrupted(path, *_args, **_kwargs):
        staged.append(path)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(files, "publish_output", interrupted)
        for document in (target, target, tmp_path / "other.metroliza-workspace"):
            with pytest.raises(InterruptedError):
                WorkspaceSession().save(document)
    orphan, later, other = staged
    unrelated = tmp_path / "tmp12345678"
    near = orphan.with_name(orphan.name + ".bak")
    now = time.time()
    for path in (orphan, later, other, unrelated, near):
        path.write_bytes(b"partial")
        stamp = now + (60 if path == later else -60)
        os.utime(path, (stamp, stamp))
    WorkspaceSession().save(target)
    assert not orphan.exists()
    assert all(path.read_bytes() == b"partial" for path in (later, other, unrelated, near))
    assert files.read_workspace(target).page == "home"
