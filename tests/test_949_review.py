"""Review regressions for private Reports history and the terminal Qt paths."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
from time import monotonic
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidgetItem

from metroliza.app import analysis_history as history, cli
from metroliza.app.run_manifest import compare_runs
from metroliza.app.version import VERSION_LABEL
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.reports.report_repository import ReportRepository
from metroliza.reports.report_schema import ensure_report_schema
from metroliza.ui import analysis_history_dialog as ui, export_dialog
from tests.test_1089_acceptance_analytics import _persist_report
from tests.test_analysis_run_manifest import _desktop
from tests.test_export_dialog_behavior import _build_dialog
from tests.test_report_planner_integration import wait_until
from tests.test_results_evidence_bundle import _finish


@pytest.mark.parametrize("args", [
    ["analyze-reports", "job"], ["analyze-reports-db", "database", "job"],
    ["analyze-reports-batch", "job", "another"],
])
def test_manifest_requires_json(args, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([*args, "--manifest"])
    assert exc.value.code == 2
    assert "Invalid command-line arguments." in capsys.readouterr().err


def test_private_scope_survives_history_details(tmp_path, monkeypatch, qapplication_session):
    root = tmp_path / "history"
    monkeypatch.setattr(history, "_history_directory", lambda: root)
    saved = _desktop(tmp_path)
    settings = {
        "Parser IDs": "cmm, plugin-v2", "Metroliza version": VERSION_LABEL,
        "Data through (report date)": "2026-07-12", "Analysed measurement rows": 5,
        "Report scope": "Selected database", "Chart type": "Line", "Analysis method version": 1,
        "Filters": "password=secret", "Grouping": "secret", "Token": "secret",
        "Preset": "password=secret",
    }
    history.record_analysis({"kind": "reports", "source": saved["source"], "artifacts": saved["files"],
                             "manifest": saved["manifest"], "settings": settings})
    dialog = ui.AnalysisHistoryDialog(None)
    try:
        _finish(dialog._listing_task, qapplication_session)
        details = dialog.details.toPlainText()
        for key, value in settings.items():
            if "secret" not in str(value):
                assert f"{key}: {value}" in details
        assert "secret" not in details
        assert all("secret" not in file.read_text() for file in root.glob("*.json"))
    finally:
        dialog.close()


def test_desktop_rerun_compares_content_across_copy_touch_and_edit(tmp_path, monkeypatch, qapplication_session):
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: None)
    database = tmp_path / "reports.sqlite"
    ensure_report_schema(str(database))
    repo = ReportRepository(str(database))
    for number in range(1, 4):
        _persist_report(repo, tmp_path, number=number, reference="SYNTHETIC", meas=10 + number / 10)

    def export(source, name):
        output = tmp_path / name
        dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(source))
        records = []
        dialog.analysis_completed.connect(records.append)
        try:
            request = ExportRequest(AppPaths(str(source), str(output)), ExportOptions(),
                                    application_version=VERSION_LABEL)
            dialog._start_export_worker(request, monotonic())
            wait_until(qapplication_session, lambda: dialog.export_thread is None)
            record, = records
            assert output.is_file() and record["manifest"]["outcome"] == "complete"
            saved = history.record_analysis(record, directory=tmp_path / "history")
            assert record["manifest"]["input_sha256"] == saved["manifest"]["input_sha256"]
            return saved
        finally:
            dialog.close()

    first = export(database, "one.xlsx")
    copy = tmp_path / "copy.sqlite"
    shutil.copyfile(database, copy)
    os.utime(copy, (1000000000, 1000000000))
    second = export(copy, "two.xlsx")
    with closing(sqlite3.connect(copy)) as conn:
        conn.execute("UPDATE report_measurements SET meas = meas + 0.01")
        conn.commit()
    third = export(copy, "three.xlsx")
    assert compare_runs(first["manifest"], second["manifest"]) == "equivalent"
    assert compare_runs(second["manifest"], third["manifest"]) == "changed-input"
    legacy = dict(first["manifest"])
    legacy.pop("input_basis")
    assert compare_runs(legacy, first["manifest"]) == "unavailable"
    os.utime(database, (1000000000, 1000000000))
    assert "equivalent" in ui.AnalysisHistoryDialog._describe(SimpleNamespace(_reference=second["manifest"]), first)
    monkeypatch.setattr(history, "_history_directory", lambda: tmp_path / "history")
    viewer = ui.AnalysisHistoryDialog(None)
    try:
        _finish(viewer._listing_task, qapplication_session)
        viewer.runs.setCurrentRow(1)
        viewer.compare_button.click()
        viewer.runs.setCurrentRow(2)
        assert "equivalent" in viewer.details.toPlainText()
        assert "metadata changed" in viewer.result.summary.text()
    finally:
        viewer.close()


def test_snapshot_tracks_alias_content_and_fails_closed():
    from metroliza.exporting.report_export_context import report_snapshot_digest

    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript("""
            CREATE TEMP TABLE chosen (meas);
            INSERT INTO chosen VALUES (12.2);
            CREATE TABLE characteristic_aliases (id, alias_name, canonical_name, scope_type, scope_value);
            INSERT INTO characteristic_aliases VALUES (1, 'a', 'b', 'global', NULL);
        """)

        def digest(cancel=False):
            return report_snapshot_digest(connection, "SELECT * FROM temp.chosen", cancelled=lambda: cancel)

        original = digest()
        assert original and digest(True) is None
        connection.execute("UPDATE characteristic_aliases SET canonical_name = 'c'")
        assert digest() and digest() != original
        connection.execute("INSERT INTO chosen VALUES (X'12')")
        assert digest() is None


@pytest.mark.parametrize("terminal", ["on_export_canceled", "on_export_finished"])
def test_closing_dialog_skips_retention_and_notification(terminal, monkeypatch, tmp_path, qapplication_session):
    dialog = _build_dialog(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(dialog, "_retain_export_result", calls.append)
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(dialog, "log_and_exit", calls.append)
    try:
        dialog._close_requested = True
        getattr(dialog, terminal)()
        assert calls == []
    finally:
        dialog.close()


def test_manifest_error_preserves_success_and_safe_receipt(tmp_path, monkeypatch, qapplication_session):
    def fail(*args):
        raise RuntimeError("secret")

    output = tmp_path / "result.xlsx"
    output.write_bytes(b"synthetic")
    dialog = _build_dialog(monkeypatch, tmp_path)
    records, messages, errors = [], [], []
    dialog.analysis_completed.connect(records.append)
    monkeypatch.setattr(export_dialog, "export_manifest", fail)
    monkeypatch.setattr(export_dialog, "show_export_result_message", lambda *args, **kwargs: messages.append(kwargs))
    monkeypatch.setattr(dialog, "log_and_exit", errors.append)
    try:
        dialog._submitted_export_request = ExportRequest(
            AppPaths(str(tmp_path / "input.db"), str(output)), ExportOptions(), filter_description="password=secret",
        )
        dialog.export_thread = SimpleNamespace(completion_metadata={
            "published_output_path": str(output), "local_export_outcome": "completed",
        })
        dialog.on_export_finished()
        assert not errors and len(messages) == 1 and len(records) == 1
        assert records[0]["manifest"] is None and records[0]["artifacts"] == [str(output)]
        saved = history.record_analysis(records[0], directory=tmp_path / "history")
        assert "secret" not in json.dumps(saved)
    finally:
        dialog.export_thread = None
        dialog.close()


@pytest.mark.parametrize("change", ["presentation", "replacement", "bytes"])
def test_delete_binds_file_and_bytes_across_qt(change, tmp_path, qapplication_session):
    saved = _desktop(tmp_path)
    root = tmp_path / "history"
    path, = root.glob("*.json")
    receipt, = history.recent_analyses(directory=root)
    item = QListWidgetItem()
    item.setData(Qt.ItemDataRole.UserRole, receipt)
    selected = item.data(Qt.ItemDataRole.UserRole)
    if change == "presentation":
        selected["settings"]["Analysed measurement rows"] = "5"
        history.delete_analysis(selected, directory=root)
        assert not path.exists()
    else:
        if change == "replacement":
            replacement = tmp_path / "same.json"
            shutil.copyfile(path, replacement)
            os.replace(replacement, path)
        else:
            path.write_bytes(path.read_bytes() + b"\n")
        with pytest.raises(ValueError):
            history.delete_analysis(selected, directory=root)
        assert path.is_file()
    assert Path(saved["source"]).is_file() and Path(saved["files"][0]).is_file()


def test_untrusted_or_changed_input_cannot_supply_a_manifest_digest(tmp_path):
    from metroliza.app.run_manifest import RunStart, export_manifest
    from metroliza.exporting.export_outcomes import ExportRunResult, ExportRunStatus

    source = tmp_path / "source.db"
    source.write_bytes(b"old")
    stamp = history.capture_source_stamp(source)
    request = ExportRequest(AppPaths(str(source), str(tmp_path / "report.xlsx")), ExportOptions())
    result = ExportRunResult(ExportRunStatus.COMPLETE, (), ())
    source.write_bytes(b"new")
    os.utime(source, (1000000000, 1000000000))
    for metadata in ({}, {"report_snapshot_sha256": "password=secret"}):
        manifest = export_manifest(RunStart(), request, stamp, result, None, metadata, {})
        assert manifest["input_sha256"] is None
        assert "secret" not in json.dumps(manifest)
