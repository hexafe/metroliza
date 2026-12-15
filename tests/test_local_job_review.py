"""Regression cases for independent review of the local job runner."""

import json
import os
from hashlib import sha256
from pathlib import Path
import subprocess
import sys

import pytest

from metroliza.app import cli, local_jobs, report_analysis_cli
from metroliza.reports.db import sqlite_connection_scope
from tests.test_local_jobs import invoke, job as job, pdf, rows


def test_dismiss_removed_quarantine_releases_queue_and_records_decision(job):
    source = job.parent / "input/report.txt"
    source.write_text("unsupported")
    invoke(job, 0)
    item, = invoke(job, 10)["items"]
    assert item["status"] == "quarantined"
    archive = source.rename(job.parent / "archived.txt")
    missing, = invoke(job, 20)["items"]
    assert missing["reason"] == "missing"
    invoke(job, 21, "pause")
    result = invoke(job, 22, "dismiss", item["id"])
    assert result["status"] == "dismissed"
    manifest = job.parent / "output" / f"run-{result['run_id']}.json"
    assert json.loads(manifest.read_bytes())["dismissed"] == missing
    assert invoke(job, 23, "inspect")["items"] == []
    assert archive.read_text() == "unsupported"
    invoke(job, 24, "resume")
    assert invoke(job, 80, "tick")["status"] == "ready"


def test_acknowledged_items_never_fill_the_queue(job, monkeypatch):
    monkeypatch.setattr(local_jobs, "_LIMIT", 1)
    for i in range(4):
        source = job.parent / "input" / f"input-{i}.txt"
        source.write_text("unrecognized")
        invoke(job, 20 * i)
        entry, = invoke(job, 20 * i + 10)["items"]
        assert entry["status"] == "quarantined"
        invoke(job, 20 * i + 11, "dismiss", entry["id"])
        assert source.exists()
        assert invoke(job, 20 * i + 12)["items"] == []
        source.rename(job.parent / source.name)
    pdf(job)
    assert invoke(job, 90)["status"] == "waiting"
    assert invoke(job, 100)["status"] == "ready"


def test_job_inspect_is_read_only_even_before_setup(job):
    assert invoke(job, 0, "inspect")["items"] == []
    assert not list((job.parent / "output").iterdir())


@pytest.mark.parametrize("with_queue", [False, True])
def test_job_recovers_partial_initialization(job, with_queue):
    private = job.parent / "output/.metroliza-job"
    if with_queue:
        invoke(job, 0, "resume")
        (private / "control.json").unlink()
    else:
        private.mkdir()
    assert invoke(job, 1)["status"] == "ready"


def test_state_replace_and_read_survive_sharing_violations(job, monkeypatch):
    invoke(job, 0)
    original_open = Path.open
    original_replace = os.replace
    denied = set()

    def deny_once(operation, path):
        pair = operation, path.name
        if path.name in {"queue.json", "control.json"} and pair not in denied:
            denied.add(pair)
            raise PermissionError("sharing violation")

    def flaky_open(path, *args, **kwargs):
        deny_once("read", path)
        return original_open(path, *args, **kwargs)

    def flaky_replace(source, target):
        deny_once("replace", Path(target))
        return original_replace(source, target)

    monkeypatch.setattr(Path, "open", flaky_open)
    monkeypatch.setattr(os, "replace", flaky_replace)
    assert invoke(job, 1, "pause")["status"] == "paused"
    invoke(job, 2, "resume")
    assert invoke(job, 3)["status"] == "ready"
    assert len(denied) == 4


def test_item_checkpoint_failure_does_not_abort_remaining_work(job, monkeypatch):
    pdf(job, "first.pdf")
    pdf(job, "second.pdf")
    invoke(job, 0)
    save = local_jobs._save
    denied = []

    def fail_one_checkpoint(spec, state):
        if not denied and any(e["status"] == "generated" for e in state["queue"].values()):
            denied.append(True)
            raise PermissionError("checkpoint failed")
        save(spec, state)

    monkeypatch.setattr(local_jobs, "_save", fail_one_checkpoint)
    result = invoke(job, 10)
    assert denied and result["status"] == "partial"
    assert {e["status"] for e in result["items"]} == {"generated", "failed"}
    assert any(e.get("reason") == "checkpoint_failed" for e in result["items"])
    assert rows(job) == [(10.05,), (10.05,)]


def test_job_cli_envelope_and_single_report_analysis_parity(job, monkeypatch, capsys):
    source = pdf(job)
    digest = sha256(source.read_bytes()).hexdigest()
    invoke(job, 0)
    original = report_analysis_cli.analyze_reports_database
    calls = []

    def record(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result.copy())
        return result

    monkeypatch.setattr(report_analysis_cli, "analyze_reports_database", record)
    assert cli.main(["job", "run", str(job), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "job" and payload["schema_version"] == 1
    assert payload["message"] and payload["status"] == "ready"
    assert "private.pdf" not in str(payload) and "10.05" not in str(payload)
    assert len(calls) == 1 and calls[0]["status"] == "descriptive_only"
    selection = job.parent / "selection.json"
    selection.write_text(json.dumps({"version": 1, "preset": "cmm-descriptive-v1", "source_sha256": digest}))
    args = ["analyze-reports-db", str(job.parent / "store/reports.sqlite"), str(selection), "--json"]
    assert cli.main(args + ["--include-statistics", "--include-measurements"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["statistics"] == calls[0]["statistics"]
    assert data["summary"] == calls[0]["summary"] and data["statistics"][0]["mean"] == 10.05
    assert cli.main(args) == 0
    redacted = capsys.readouterr().out
    assert "10.05" not in redacted and "SMOKE FEATURE" not in redacted
    assert cli.main(["job", "inspect", str(job)]) == 0
    assert payload["items"][0]["id"] in capsys.readouterr().out


def test_job_preserves_import_disposition_and_releases_archived_output(job):
    source = pdf(job)
    invoke(job, 0)
    first, = invoke(job, 10)["items"]
    later, = invoke(job, 20)["items"]
    assert later["status"] == "skipped" and later["import"] == first["import"] == "imported"
    target = job.parent / "output" / first["artifact"]["name"]
    target.rename(job.parent / "archived.html")
    failed, = invoke(job, 30)["items"]
    assert failed["reason"] == "output_conflict"
    invoke(job, 31, "dismiss", failed["id"])
    assert invoke(job, 32)["status"] == "ready"
    assert source.exists() and not target.exists()


def test_job_recovers_stale_publication_link_only(job):
    pdf(job)
    invoke(job, 0)
    entry, = invoke(job, 10)["items"]
    target = job.parent / "output" / entry["artifact"]["name"]
    stale = target.with_name(".job-abc12345")
    os.link(target, stale)
    keep = target.with_name(".job-different")
    keep.write_text("unrelated")
    assert invoke(job, 20)["status"] == "ready"
    assert target.is_file() and not stale.exists()
    assert keep.read_text() == "unrelated"


def test_two_real_job_processes_contend_for_one_store(job, monkeypatch):
    from metroliza.app import local_job_reports

    other = job.parent / "other.json"
    output = job.parent / "other-output"
    output.mkdir()
    other.write_text(json.dumps({**json.loads(job.read_bytes()), "output": str(output)}))
    pdf(job)
    invoke(job, 0)
    invoke(other, 0)
    original = local_job_reports.import_job_report
    results = []

    def compete(*args):
        results.append(subprocess.run(
            [sys.executable, "-m", "metroliza.app.cli", "job", "run", str(other), "--json"],
            capture_output=True, text=True, timeout=60,
        ))
        return original(*args)

    with monkeypatch.context() as patch:
        patch.setattr(local_job_reports, "import_job_report", compete)
        assert invoke(job, 10)["status"] == "ready"
    result, = results
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "busy"
    assert invoke(other, 11)["items"][0]["import"] == "duplicate"
    assert rows(job) == [(10.05,)]


def test_dismiss_is_terminal_only_and_does_not_hide_replacements(job):
    source = job.parent / "input/report.pdf"
    source.write_bytes(b"bad")
    entry, = invoke(job, 0)["items"]
    with pytest.raises(ValueError):
        invoke(job, 1, "dismiss", entry["id"])
    assert invoke(job, 10)["status"] == "failed"
    invoke(job, 11, "dismiss", entry["id"])
    pdf(job).replace(source)
    pending, = invoke(job, 12)["items"]
    assert pending["id"] != entry["id"] and pending["status"] == "waiting"
    assert invoke(job, 22)["status"] == "ready"


def test_full_queue_can_drain_without_a_scan(job, monkeypatch):
    monkeypatch.setattr(local_jobs, "_LIMIT", 1)
    for i in range(2):
        missing = job.parent / "input" / f"missing-{i}.txt"
        missing.write_text("test")
        invoke(job, i * 2)
        missing.unlink()
        invoke(job, i * 2 + 1)
    pdf(job)
    assert invoke(job, 10)["reason"] == "scan_or_store_failed"
    items = invoke(job, 11, "inspect")["items"]
    assert len(items) == 2 and all(e["reason"] == "missing" for e in items)
    for entry in items:
        assert invoke(job, 12, "dismiss", entry["id"])["status"] == "dismissed"
    assert invoke(job, 13)["status"] == "waiting"
    assert invoke(job, 23)["status"] == "ready"


def test_job_missing_control_does_not_reset_a_used_queue(job):
    pdf(job)
    invoke(job, 0)
    private = job.parent / "output/.metroliza-job"
    before = (private / "queue.json").read_bytes()
    (private / "control.json").unlink()
    with pytest.raises(ValueError):
        invoke(job, 10)
    assert (private / "queue.json").read_bytes() == before
    assert not (private / "control.json").exists()


def test_job_checkpoint_retry_is_bounded_and_preserves_old_control(job, monkeypatch):
    from metroliza.app import local_job_files

    invoke(job, 0, "pause")
    attempts = []

    def denied(*args):
        attempts.append(True)
        raise PermissionError("locked")

    with monkeypatch.context() as patch:
        patch.setattr(local_job_files.time, "sleep", lambda delay: None)
        patch.setattr(os, "replace", denied)
        with pytest.raises(PermissionError):
            invoke(job, 1, "resume")
    assert len(attempts) == 10
    assert invoke(job, 2, "inspect")["status"] == "paused"


def test_job_manifest_link_replay_after_publish_before_clear(job, monkeypatch):
    class Interruption(BaseException):
        pass

    original = local_jobs.write_job_file
    stale = job.parent / "output/.job-xyz_5678"

    def interrupt(target, data, **options):
        result = original(target, data, **options)
        if target.name.startswith("run-"):
            os.link(target, stale)
            raise Interruption
        return result

    with monkeypatch.context() as patch:
        patch.setattr(local_jobs, "write_job_file", interrupt)
        with pytest.raises(Interruption):
            invoke(job, 0)
    before = stale.read_bytes()
    assert invoke(job, 2)["status"] == "ready"
    assert not stale.exists()
    assert any(p.read_bytes() == before for p in (job.parent / "output").glob("run-*.json"))


def test_digest_selection_rejects_bad_binding_and_sidecars(job, capsys):
    digest = sha256(pdf(job).read_bytes()).hexdigest()
    invoke(job, 0)
    assert invoke(job, 10)["status"] == "ready"
    selection = job.parent / "analysis.json"
    db = job.parent / "store/reports.sqlite"
    args = ["analyze-reports-db", str(db), str(selection), "--json", "--include-statistics"]
    spec = {"version": 1, "preset": "cmm-descriptive-v1", "source_sha256": digest}
    for change in ({"source_sha256": "0" * 64}, {"source_sha256": 1}, {"preset": "other"}, {"extra": True}):
        selection.write_text(json.dumps({**spec, **change}))
        assert cli.main(args) == 2
        assert json.loads(capsys.readouterr().out)["statistics"] is None
    selection.write_text(json.dumps(spec))
    assert cli.main(args) == 0
    statistics, = json.loads(capsys.readouterr().out)["statistics"]
    assert "group" not in statistics and statistics["n"] == 1
    with sqlite_connection_scope(str(db)) as reader:
        reader.execute("SELECT COUNT(*) FROM parsed_reports").fetchone()
        assert Path(f"{db}-wal").exists()
        assert cli.main(args) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "invalid"
        # The locked job can recover a committed result against an open WAL.
        target, = (job.parent / "output").glob("*.html")
        target.rename(job.parent / "stored.html")
        entry, = invoke(job, 11)["items"]
        assert invoke(job, 12, "retry", entry["id"])["status"] == "ready"
        assert target.read_bytes() == (job.parent / "stored.html").read_bytes()
