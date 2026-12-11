"""Batch classifications agree across Reports CLI and desktop source fetches."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from metroliza.app import cli
from metroliza.shared.batch_outcomes import BatchItemStatus, BatchStatus, classify_batch
from metroliza.ui import industrial_sync_dialog


@pytest.mark.parametrize(
    "jobs, sources, expected_status, expected_code, desktop_prefix",
    [
        ((("ready", 0), ("descriptive_only", 0)), ("succeeded", "succeeded"),
         "ready", 0, "Batch fetch complete:"),
        ((("ready", 0), ("descriptive_only", 0)), ("succeeded", "completed_with_warnings"),
         "ready", 0, "Batch fetch completed with warnings:"),
        ((("ready", 0), ("invalid", 2)), ("succeeded", "failed"),
         "partial", 3, "Batch fetch completed with 1 failed source(s):"),
        ((("invalid", 2), ("error", 1)), ("failed", "failed"),
         "invalid", 2, "Batch fetch failed for all 2 source(s):"),
        ((("error", 1), ("error", 1)), ("failed", "failed"),
         "error", 1, "Batch fetch failed for all 2 source(s):"),
        ((("ready", 0), ("cancelled", 130), ("not_run", None)), ("succeeded", "cancelled"),
         "cancelled", 130, "Batch fetch interrupted."),
    ],
)
def test_cli_and_desktop_batch_outcomes(
    monkeypatch, capsysbinary, jobs, sources, expected_status, expected_code, desktop_prefix,
):
    results = iter(jobs)
    classified = []

    def analyze_job(_path, *, include_statistics):
        status, code = next(results)
        assert code is not None, "A pending job must stay unstarted after interruption."
        return status, "", code, {"summary": None}

    def observe_classification(items, *, interrupted):
        outcome = classify_batch(items, interrupted=interrupted)
        classified.append(outcome)
        return outcome

    monkeypatch.setattr(cli, "_analyze_reports", analyze_job)
    monkeypatch.setattr(cli, "classify_batch", observe_classification)
    monkeypatch.setattr(industrial_sync_dialog, "classify_batch", observe_classification)
    args = ["analyze-reports-batch", *(f"job-{index}.json" for index in range(len(jobs))), "--json"]
    assert cli.main(args) == expected_code
    expected_json = {
        "schema_version": 1,
        "command": "analyze-reports-batch",
        "status": expected_status,
        "items": [
            {"item": index, "status": status, "exit_code": code, "summary": None}
            for index, (status, code) in enumerate(jobs, 1)
        ],
        "summary": {status: sum(item[0] == status for item in jobs) for status, _ in jobs},
    }
    assert capsysbinary.readouterr() == ((json.dumps(expected_json) + "\n").encode(), b"")
    assert next(results, None) == (("not_run", None) if expected_code == 130 else None)

    results = iter(jobs)
    assert cli.main(args[:-1]) == expected_code
    heading = {
        "ready": "Reports analysis batch complete.",
        "partial": "Reports analysis batch partially succeeded.",
        "invalid": "No Reports analysis jobs succeeded.",
        "error": "Unexpected errors prevented all Reports analysis jobs from succeeding.",
        "cancelled": "Reports analysis batch cancelled.",
    }[expected_status]
    lines = [heading, *(f"Job {index}: {status}" for index, (status, _) in enumerate(jobs, 1))]
    lines.append(", ".join(f"{status}: {count}" for status, count in expected_json["summary"].items()))
    text = ("\n".join(lines) + "\n").encode()
    assert capsysbinary.readouterr() == ((text, b"") if expected_code == 0 else (b"", text))

    label = Mock()
    dialog = SimpleNamespace(
        status_label=label,
        _batch_results=[{"status": status, "profile_name": f"Source {index}"}
                        for index, status in enumerate(sources, 1)],
        _bugreport_sync_batch_truncated=False,
    )
    monkeypatch.setattr(industrial_sync_dialog, "set_status_variant", Mock())
    industrial_sync_dialog.IndustrialSyncDialog._show_batch_result_status(dialog)
    assert label.setText.call_args.args[0].startswith(desktop_prefix)

    expected_batch_status = {
        "ready": BatchStatus.ALL_SUCCEEDED,
        "partial": BatchStatus.PARTIAL,
        "invalid": BatchStatus.ALL_FAILED,
        "error": BatchStatus.ALL_FAILED,
        "cancelled": BatchStatus.INTERRUPTED,
    }[expected_status]
    assert classified == [expected_batch_status] * 3


@pytest.mark.parametrize(
    "items, interrupted, expected",
    [
        ((), False, BatchStatus.ALL_FAILED),
        ((BatchItemStatus.PARTIAL,), False, BatchStatus.PARTIAL),
        ((BatchItemStatus.SUCCEEDED, BatchItemStatus.NOT_RUN), False, BatchStatus.INTERRUPTED),
        ((BatchItemStatus.SUCCEEDED,), True, BatchStatus.INTERRUPTED),
    ],
)
def test_batch_classifier_handles_incomplete_and_unstarted_items(items, interrupted, expected):
    assert classify_batch(iter(items), interrupted=interrupted) is expected


def test_desktop_reports_interrupt_when_first_source_finishes_after_stop(
    monkeypatch, tmp_path, qapplication_session,
):
    dialog = industrial_sync_dialog.IndustrialSyncDialog(
        db_file=str(tmp_path / "industrial.sqlite"),
        config_path=tmp_path / "sources.yaml",
    )
    try:
        # Stop dropped the queued sources, leaving one active source that still returned success.
        dialog._active_batch_total = 1
        dialog._active_operation = SimpleNamespace(
            test_only=False, profile=SimpleNamespace(profile_key="line-a", profile_name="Line A"),
        )
        dialog._bugreport_sync_batch_mode = True
        dialog._bugreport_sync_batch_truncated = True
        monkeypatch.setattr(dialog, "_record_bugreport_sync_outcome", Mock())

        dialog.on_oznak_result(
            {"status": "succeeded", "test_only": False, "row_count": 1, "upsert_summary": {"processed": 1}},
        )

        assert dialog.status_label.text() == "Batch fetch interrupted. 1 row(s) saved from completed sources."
        assert dialog._batch_final_status_variant() == "warning"
    finally:
        dialog.close()
