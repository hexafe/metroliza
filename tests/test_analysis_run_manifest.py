"""One private Reports history entry and the read-only CLI share #949 provenance."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from metroliza.app import analysis_history as history, cli
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.report_export_context import REPORT_SCOPE_KEY, freeze_report_export_scope
from metroliza.ui.export_dialog import ExportDialog
from tests.test_workspace_cli import _reports_analysis_job


def _finish_desktop_export(dialog, *, excel_file, export_target, completion_metadata, cancelled, run_result=None):
    dialog.excel_file = excel_file
    dialog.export_error_message = None
    dialog.export_thread = SimpleNamespace(
        export_target=export_target, completion_metadata=completion_metadata, export_run_result=run_result,
    )
    evidence = ExportDialog._export_completion_evidence(dialog, cancelled)
    _, outcome = ExportDialog._complete_export_task(dialog, evidence)
    ExportDialog._retain_export_result(dialog, evidence, outcome)
    return outcome


def _desktop(tmp_path, *, cancelled=False, fallback=False, query="private-filter", publish=True,
             terminal_metadata=None):
    source = tmp_path / "private-source.db"
    if not source.exists():
        source.write_bytes(b"synthetic")
    output = tmp_path / "private-result.xlsx"
    target = "google_sheets_drive_convert" if fallback else "excel_xlsx"
    request = ExportRequest(AppPaths(str(source), str(output)), ExportOptions(export_target=target),
                            filter_query=query, filter_description="password=private-filter")
    records = []
    dialog = SimpleNamespace(
        _submitted_export_request=request, _submitted_source_stamp=history.capture_source_stamp(source),
        last_result_row=SimpleNamespace(show_outcome=lambda *a, **k: None),
        analysis_completed=SimpleNamespace(emit=records.append),
    )
    dialog._record_completed_analysis = ExportDialog._record_completed_analysis.__get__(dialog)
    metadata = dict(terminal_metadata or {})
    scope_metadata = metadata if terminal_metadata is not None else {"summary_sheet_warnings": ["private-warning"]}
    metadata[REPORT_SCOPE_KEY] = freeze_report_export_scope(
        request, scope_metadata, measurement_rows=5,
        effective_group_scope="auto", selection=(("Data through (report date)", "2026-07-12"),
                                                ("Parser IDs", "private-parser")),
    )
    if publish:
        output.write_bytes(b"private-measurement")
        metadata.update(published_output_path=str(output), local_export_outcome="completed")
    if fallback:
        metadata.update(fallback_message="private-failure", local_xlsx_path=str(output))
    _finish_desktop_export(dialog, excel_file=str(output), export_target=target,
                           completion_metadata=metadata, cancelled=cancelled)
    assert len(records) == 1
    return history.record_analysis(records[0], directory=tmp_path / "history")


def test_reports_terminal_manifest_is_durable_and_private(tmp_path):
    saved = _desktop(tmp_path)
    stored, = history.recent_analyses(directory=tmp_path / "history")
    manifest = stored["manifest"]
    assert manifest == saved["manifest"]
    assert manifest["schema_version"] == 1 and manifest["run_id"] == stored["run_id"]
    assert manifest["data_through"] == "2026-07-12"
    assert manifest["analysis_finished_at"].endswith("+00:00")
    assert manifest["artifacts"][0]["generated_at"].endswith("+00:00")
    assert manifest["artifacts"][0]["sha256"] == next(iter(stored["artifact_sha256"].values()))
    assert manifest["warning_count"] == 1
    assert "private-" not in json.dumps(manifest)
    assert "password=" not in json.dumps(stored)


@pytest.mark.parametrize(("metadata", "expected"), [
    ({}, 0),
    ({"html_dashboard_warnings": ["private-dashboard"]}, 1),
    ({"conversion_warnings": ["private-google"], "conversion_warning_details": [{"message": "private-google"}]}, 1),
    ({"summary_sheet_warnings": [f"private-chart-{i}" for i in range(12)]}, 12),
    ({"summary_sheet_warnings": ["private-chart", "private-chart"],
      "group_analysis_warnings": ["private-group"], "group_analysis_completed": True,
      "html_dashboard_warnings": ["private-dashboard"], "conversion_warnings": ["private-google"]}, 5),
])
def test_reports_manifest_counts_all_terminal_warnings_without_text(tmp_path, metadata, expected):
    from metroliza.ui.analysis_history_dialog import AnalysisHistoryDialog

    saved = _desktop(tmp_path, fallback="conversion_warnings" in metadata, terminal_metadata=metadata)
    manifest = saved["manifest"]
    assert manifest["warning_count"] == expected
    assert "private-" not in json.dumps(manifest)
    assert f"Warnings: {expected} ·" in AnalysisHistoryDialog._describe(SimpleNamespace(_reference=None), saved)


def test_frozen_warning_count_survives_abbreviation_and_late_dashboard_warning():
    from metroliza.exporting.report_export_context import terminal_warning_count

    request = ExportRequest(AppPaths("source.db", "report.xlsx"), ExportOptions())
    scope = freeze_report_export_scope(
        request, {"summary_sheet_warnings": [f"private-chart-{i}" for i in range(12)]},
        measurement_rows=5, effective_group_scope="auto",
    )
    assert len(scope.warnings) == 9
    metadata = {"html_dashboard_warnings": ["private-dashboard"]}
    assert terminal_warning_count(metadata, scope) == 13
    assert terminal_warning_count(metadata, None) == 1
    assert terminal_warning_count({}, None) is None


@pytest.mark.parametrize("publish", [False, True])
def test_cancelled_run_survives_without_inventing_an_output(tmp_path, publish):
    _desktop(tmp_path, cancelled=True, publish=publish)
    run, = history.recent_analyses(directory=tmp_path / "history")
    assert run["manifest"]["outcome"] == "cancelled"
    assert len(run["manifest"]["artifacts"]) == len(run["files"]) == int(publish)


def test_partial_local_fallback_records_no_remote_secrets(tmp_path):
    saved = _desktop(tmp_path, fallback=True)
    manifest = saved["manifest"]
    assert manifest["outcome"] == "complete_with_omissions"
    assert manifest["fallback"] and manifest["artifacts"][0]["type"] == "xlsx"
    assert "private-" not in json.dumps(manifest)


def test_cli_manifest_and_rerun_classification(tmp_path, capsys):
    path = tmp_path / "private-job.json"
    job = _reports_analysis_job()

    def run():
        path.write_text(json.dumps(job))
        assert cli.main(["analyze-reports", str(path), "--json", "--manifest"]) == 0
        return json.loads(capsys.readouterr().out)["manifest"]

    original = run()
    from metroliza.app.run_manifest import compare_runs

    again = run()
    assert original["run_id"] != again["run_id"]
    assert compare_runs(original, again) == "equivalent"
    assert "private-" not in json.dumps(original) and "MEAS" not in json.dumps(original)
    assert compare_runs(original, {}) == "unavailable"
    assert compare_runs(original, dict(again, method_version=2)) == "changed-method"
    job["analysis_level"] = "standard"
    assert compare_runs(original, run()) == "changed-config"
    job["measurements"][0]["MEAS"] = 9.5
    assert compare_runs(original, run()) == "changed-input"


def test_delete_rechecks_receipt_and_never_uses_payload_paths(tmp_path):
    saved = _desktop(tmp_path)
    root = tmp_path / "history"
    receipt, = root.glob("*.json")
    before = receipt.read_bytes()
    receipt.write_text("{}")
    with pytest.raises(ValueError):
        history.delete_analysis(saved, directory=root)
    assert receipt.exists()
    receipt.write_bytes(before)
    history.delete_analysis(saved, directory=root)
    assert not receipt.exists()
    assert Path(saved["source"]).read_bytes() == b"synthetic"
    assert Path(saved["files"][0]).read_bytes() == b"private-measurement"


def test_history_dialog_compares_runs_and_confirms_receipt_only(tmp_path, monkeypatch, qapplication_session):
    from metroliza.ui import analysis_history_dialog as ui
    from tests.test_results_evidence_bundle import _finish

    root = tmp_path / "history"
    monkeypatch.setattr(history, "_history_directory", lambda: root)
    first = _desktop(tmp_path)
    second = _desktop(tmp_path, query="different-filter")
    _desktop(tmp_path, cancelled=True, publish=False)
    dialog = ui.AnalysisHistoryDialog(None)
    try:
        _finish(dialog._listing_task, qapplication_session)
        assert dialog.runs.count() == 3
        assert "cancelled" in dialog.result.summary.text().lower()
        assert "Published" not in dialog.result.summary.text()
        assert not dialog.pack.isEnabled()
        dialog.runs.setCurrentRow(2)
        assert first["run_id"] in dialog.details.toPlainText()
        dialog.compare_button.click()
        dialog.runs.setCurrentRow(1)
        assert "changed-config" in dialog.details.toPlainText()
        assert second["run_id"] in dialog.details.toPlainText()
        monkeypatch.setattr(ui, "confirm_change", lambda *_: False)
        dialog.delete_button.click()
        assert len(list(root.glob("*.json"))) == 3
        monkeypatch.setattr(ui, "confirm_change", lambda *_: True)
        dialog.delete_button.click()
        _finish(dialog._listing_task, qapplication_session)
        assert dialog.runs.count() == 2
        assert Path(first["source"]).exists() and Path(second["files"][0]).exists()
    finally:
        dialog.close()


def test_snapshot_and_interrupted_batch_share_bounded_manifest(tmp_path, monkeypatch, capsys):
    from metroliza.app import report_analysis_cli
    from tests.test_cli_reports_database import JOB
    from tests.report_analysis_fixtures import build_headless_report_analysis_fixture

    database, _ = build_headless_report_analysis_fixture(tmp_path)
    capsys.readouterr()  # Discard fixture setup diagnostics before observing CLI streams.
    before = set(tmp_path.iterdir())
    assert cli.main(["analyze-reports-db", database, str(JOB), "--json", "--manifest"]) == 0
    result = json.loads(capsys.readouterr().out)
    manifest = result["manifest"]
    assert manifest["workflow"] == "snapshot"
    assert manifest["input_sha256"] and manifest["config_sha256"]
    assert manifest["warning_count"] == result["summary"]["warning_count"]
    assert manifest["artifacts"] == [] and set(tmp_path.iterdir()) == before

    def cancel(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(report_analysis_cli, "analyze_reports_job", cancel)
    assert cli.main(["analyze-reports-batch", "private-one", "private-two", "--json", "--manifest"]) == 130
    batch = json.loads(capsys.readouterr().out)
    assert batch["items"][0]["manifest"]["outcome"] == "cancelled"
    assert "manifest" not in batch["items"][1]
    assert "private-" not in json.dumps(batch)


def test_delete_rejects_replaced_links_and_traversal(tmp_path):
    saved = _desktop(tmp_path)
    root = tmp_path / "history"
    receipt, = root.glob("*.json")
    outside = tmp_path / "elsewhere.json"
    receipt.rename(outside)
    receipt.symlink_to(outside)
    with pytest.raises(ValueError):
        history.delete_analysis(saved, directory=root)
    with pytest.raises(ValueError):
        history.delete_analysis(dict(saved, run_id="../elsewhere"), directory=root)
    assert outside.is_file() and receipt.is_symlink()


def test_database_method_versions_bound_without_user_text():
    import sqlite3
    from contextlib import closing

    from metroliza.exporting.report_export_context import report_selection_from_snapshot

    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript("""
            CREATE TEMP TABLE chosen (REPORT_ID, DATE, PARSER_ID);
            INSERT INTO chosen VALUES (1, '2026-07-12', 'cmm');
            CREATE TABLE parsed_reports (id, parser_id, parser_version);
            INSERT INTO parsed_reports VALUES (1, 'cmm', '1.0');
            CREATE TABLE report_metadata (report_id, metadata_profile_id, metadata_profile_version);
            INSERT INTO report_metadata VALUES (1, 'private-profile', 'private-version');
        """)
        before = dict(report_selection_from_snapshot(connection, "chosen"))
        connection.execute("UPDATE report_metadata SET metadata_profile_version = 'private-next'")
        after = dict(report_selection_from_snapshot(connection, "chosen"))
    assert before["Import versions SHA-256"] != after["Import versions SHA-256"]
    assert "private-" not in json.dumps(before)


def test_missing_method_or_unavailable_source_cannot_establish_equivalence(tmp_path):
    from metroliza.app.run_manifest import compare_runs

    run = _desktop(tmp_path)["manifest"]
    assert compare_runs(run, dict(run, implementation_sha256=None)) == "unavailable"
    assert compare_runs(run, dict(run, source_changed_during_run=True)) == "unavailable"
    assert compare_runs(run, dict(run, schema_version=True)) == "unavailable"
    assert compare_runs(run, dict(run, outcome="cancelled")) == "unavailable"


def test_receipt_identity_flows_to_baseline_bundle_and_derived_run(tmp_path):
    from zipfile import ZipFile

    from metroliza.app.run_manifest import RunStart
    from tests.test_baseline_manifest import draft

    saved = _desktop(tmp_path)
    manifest = saved["manifest"]
    baseline = draft(run_receipt_id=manifest["run_receipt_id"])
    assert baseline.run_receipt_id == next((tmp_path / "history").glob("*.json")).stem
    bundle = history.bundle_analysis(saved, tmp_path / "results.zip")
    with ZipFile(bundle) as archive:
        projection = json.loads(archive.read("run-manifest.json"))
    assert projection["run_id"] == manifest["run_id"]
    derived = RunStart(parent_run_id=manifest["run_id"])
    assert derived.run_id != derived.parent_run_id == projection["run_id"]
    with pytest.raises(ValueError):
        RunStart(parent_run_id="private-value")


def test_partial_cli_batch_has_distinct_attempts_and_no_implicit_history(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    job = tmp_path / "job.json"
    job.write_text(json.dumps(_reports_analysis_job()))
    before = set(tmp_path.iterdir())
    assert cli.main(["analyze-reports-batch", str(job), "private-missing", "--json", "--manifest"]) == 3
    batch = json.loads(capsys.readouterr().out)
    first, second = (item["manifest"] for item in batch["items"])
    assert batch["status"] == "partial"
    assert (first["outcome"], second["outcome"]) == ("ready", "invalid")
    assert first["run_id"] != second["run_id"]
    assert second["input_sha256"] is None
    assert "private-" not in json.dumps(batch)
    assert set(tmp_path.iterdir()) == before


def test_ui_no_longer_suggests_equivalence_after_source_disappears(tmp_path):
    from metroliza.ui.analysis_history_dialog import AnalysisHistoryDialog

    saved = _desktop(tmp_path)
    viewed = SimpleNamespace(_reference=saved["manifest"])
    assert "equivalent" in AnalysisHistoryDialog._describe(viewed, saved)
    Path(saved["source"]).unlink()
    assert "unavailable" in AnalysisHistoryDialog._describe(viewed, saved)


def test_late_cancel_overrides_completed_worker_and_preserves_partial_artifacts(tmp_path):
    from metroliza.exporting.export_outcomes import derive_export_run_result

    output = tmp_path / "saved.xlsx"
    output.write_bytes(b"synthetic")
    request = ExportRequest(AppPaths(str(tmp_path / "source"), str(output)), ExportOptions())
    records = []
    dialog = SimpleNamespace(
        _submitted_export_request=request,
        last_result_row=SimpleNamespace(show_outcome=lambda *a, **k: None),
        analysis_completed=SimpleNamespace(emit=records.append),
    )
    dialog._record_completed_analysis = ExportDialog._record_completed_analysis.__get__(dialog)
    supplied = {"excel_file": output, "export_target": "excel_xlsx",
                "completion_metadata": {"published_output_path": str(output), "local_export_outcome": "completed"}}
    finished = derive_export_run_result(**supplied)
    outcome = _finish_desktop_export(dialog, **supplied, run_result=finished, cancelled=True)
    assert outcome.status.value == "cancelled" and outcome.paths == (output,)
    assert records[0]["manifest"]["outcome"] == "cancelled"
    assert records[0]["artifacts"] == [str(output)]


def test_bad_identity_and_inconsistent_status_fail_closed(tmp_path):
    from metroliza.app.run_manifest import compare_runs

    run = _desktop(tmp_path)["manifest"]
    for change in ({"run_id": "not-an-id"}, {"outcome": "ready"}, {"build": {"git_sha": "unknown"}},
                   {"source_schema": False}, {"config_sha256": 0}):
        suspect = {**run, **change}
        assert compare_runs(suspect, suspect) == "unavailable"
