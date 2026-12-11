"""Batch Reports analysis preserves the single-job command contract."""

import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from metroliza.app import cli, report_analysis_cli
from tests.test_workspace_cli import _reports_analysis_job


BATCH = "analyze-reports-batch"


@pytest.mark.parametrize("invalid_job, expected_code", [(True, 3), (False, 0)])
def test_batch_uses_shared_analysis_in_argument_order(tmp_path, monkeypatch, capsys, invalid_job, expected_code):
    monkeypatch.chdir(tmp_path)
    ready = _reports_analysis_job()
    descriptive = _reports_analysis_job()
    for row in descriptive["measurements"]:
        row.update({"NOM": None, "+TOL": None, "-TOL": None})
    Path("ready.json").write_text(json.dumps(ready), encoding="utf-8")
    Path("descriptive.json").write_text(json.dumps(descriptive), encoding="utf-8")
    paths = ["./descriptive.json", "ready.json"]
    statuses = ["descriptive_only", "ready"]
    if invalid_job:
        paths.insert(1, "missing.json")
        statuses.insert(1, "invalid")

    assert cli.main([BATCH, *paths, "--json", "--include-statistics"]) == expected_code
    stdout, stderr = capsys.readouterr()
    result = json.loads(stdout)
    assert stderr == "" and "private-" not in stdout
    assert (result["schema_version"], result["command"], result["status"]) == (
        1, BATCH, "partial" if invalid_job else "ready",
    )
    assert result["summary"] == dict.fromkeys(statuses, 1)
    assert [item["item"] for item in result["items"]] == list(range(1, len(paths) + 1))
    assert not any("path" in item for item in result["items"])
    assert not any(path.strip("./") in json.dumps(result) for path in paths)
    for item, status, path in zip(result["items"], statuses, paths, strict=True):
        assert item["status"] == status
        assert item["exit_code"] == cli.main(["analyze-reports", path, "--json", "--include-statistics"])
        single = json.loads(capsys.readouterr().out)
        assert {key: item[key] for key in ("status", "summary", "statistics")} == {
            key: single[key] for key in ("status", "summary", "statistics")
        }


@pytest.mark.parametrize("jobs, expected_code, statuses", [
    (("invalid", "invalid"), 2, ("invalid", "invalid")),
    (("error", "error"), 1, ("error", "error")),
    (("invalid", "error"), 2, ("invalid", "error")),
    (("error", "ready"), 3, ("error", "ready")),
    (("ready", "interrupt", "unreachable"), 130, ("ready", "cancelled", "not_run")),
])
def test_batch_failure_codes_and_cancellation(tmp_path, monkeypatch, capsys, jobs, expected_code, statuses):
    paths = [tmp_path / f"{job}-{index}.json" for index, job in enumerate(jobs)]
    analyze_job = report_analysis_cli.analyze_reports_job
    calls = []

    def run_job(path, *, include_statistics):
        calls.append(path)
        if path.name.startswith(("error", "interrupt")):
            sys.stderr.write("private stderr\n")
            failure = KeyboardInterrupt if path.name.startswith("interrupt") else RuntimeError
            raise failure("private failure")
        return analyze_job(path, include_statistics=include_statistics)

    for path in paths:
        if path.name.startswith("ready"):
            path.write_text(json.dumps(_reports_analysis_job()), encoding="utf-8")
    monkeypatch.setattr(report_analysis_cli, "analyze_reports_job", run_job)
    assert cli.main([BATCH, *map(str, paths), "--json"]) == expected_code
    stdout, stderr = capsys.readouterr()
    assert stderr == "" and "private" not in stdout
    result = json.loads(stdout)
    assert result["status"] == {1: "error", 2: "invalid", 3: "partial", 130: "cancelled"}[expected_code]
    assert [item["status"] for item in result["items"]] == list(statuses)
    assert result["summary"] == {status: statuses.count(status) for status in statuses}
    assert all("statistics" not in item for item in result["items"])
    assert calls == (paths[:-1] if expected_code == 130 else paths)


def test_batch_rejects_duplicate_paths_before_running_any_job(monkeypatch, capsys):
    analyze = Mock()
    monkeypatch.setattr(report_analysis_cli, "analyze_reports_job", analyze)
    assert cli.main([BATCH, "./private-job.json", "private-job.json", "--json"]) == 2
    stdout, stderr = capsys.readouterr()
    assert stderr == "" and "private" not in stdout
    result = json.loads(stdout)
    assert (result["status"], result["items"], result["summary"]) == ("invalid", [], {})
    analyze.assert_not_called()


@pytest.mark.parametrize("args", [[], ["private-job.json", "--include-statistics"]])
def test_batch_argument_errors_use_redacted_argparse(capsys, args):
    with pytest.raises(SystemExit) as exc:
        cli.main([BATCH, *args])
    stdout, stderr = capsys.readouterr()
    assert exc.value.code == 2 and stdout == ""
    assert "Invalid command-line arguments." in stderr and "private-job" not in stderr


def test_batch_text_lists_job_numbers_and_counts_without_paths(capsys):
    assert cli.main([BATCH, "./missing one.json", "missing\ntwo.json"]) == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert stderr.splitlines() == [
        "No Reports analysis jobs succeeded.", "Job 1: invalid", "Job 2: invalid", "invalid: 2",
    ]


def test_single_job_output_bytes_match_baseline(tmp_path, capsysbinary):
    path = tmp_path / "job.json"
    path.write_text(json.dumps(_reports_analysis_job()), encoding="utf-8")
    args = ["analyze-reports", str(path)]
    assert cli.main(args) == 0
    assert capsysbinary.readouterr() == (
        b"Reports Group Analysis complete. Descriptive metrics: 1, eligible for pairwise analysis: 1,"
        b" groups: 2, references: 1, warnings: 0.\n", b"",
    )
    assert cli.main([*args, "--json", "--include-statistics"]) == 0
    assert capsysbinary.readouterr() == (
        b'{"schema_version": 1, "command": "analyze-reports", "status": "ready", "summary": '
        b'{"effective_scope": "single_reference", "descriptive_metric_count": 1, "pairwise_eligible_metric_count": 1, '
        b'"group_count": 2, "reference_count": 1, "warning_count": 0}, "statistics": '
        b'[{"pairwise_eligible": true, "groups": [{"group_number": 1, "n": 2, "mean": 9.5, '
        b'"mean_status": "available"}, {"group_number": 2, "n": 2, "mean": 11.5, "mean_status": "available"}]}]}\n',
        b"",
    )
