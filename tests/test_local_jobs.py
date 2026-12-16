"""Synthetic source-only acceptance journeys for #943."""

from dataclasses import replace
from hashlib import sha256
import json
import subprocess
import sys

import pytest

from metroliza.app import analysis_history
from metroliza.reports.db import sqlite_readonly_connection_scope
from tests.report_analysis_fixtures import write_reference_pdf


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(analysis_history, "history_recording_enabled", lambda: True)
    paths = {key: tmp_path / key for key in ("input", "store", "output")}
    for path in paths.values():
        path.mkdir()
    definition = tmp_path / "job.json"
    definition.write_text(json.dumps({
        "version": 1, "preset": "cmm-descriptive-v1", "stable_seconds": 10, "interval_seconds": 60,
        **{key: str(path) for key, path in paths.items()},
    }))
    return definition


def invoke(job, now, action="run", item=None):
    from metroliza.app.local_jobs import execute_job

    return execute_job(job, action, now=now, item=item)


def pdf(job, name="private.pdf"):
    path = job.parent / "input" / name
    write_reference_pdf(path, 1, "10.05", "0.05")
    return path


def rows(job):
    with sqlite_readonly_connection_scope(str(job.parent / "store/reports.sqlite")) as db:
        return db.execute("SELECT meas FROM report_measurements").fetchall()


def test_job_stability_and_history(job):
    path = pdf(job)
    assert invoke(job, 0)["items"][0]["status"] == "waiting"
    path.write_bytes(path.read_bytes() + b"\n")
    assert invoke(job, 10)["items"][0]["status"] == "waiting"
    assert invoke(job, 19)["items"][0]["status"] == "waiting"
    assert not (job.parent / "store/reports.sqlite").exists()
    result = invoke(job, 20)
    output = job.parent / "output"
    manifest = json.loads((output / f"run-{result['run_id']}.json").read_bytes())
    assert result == manifest
    assert manifest["version"] == 1 and manifest["application_version"]
    assert len(manifest["configuration_sha256"]) == 64
    entry, = manifest["items"]
    digest = sha256(path.read_bytes()).hexdigest()
    assert entry["sha256"] == digest
    assert entry["status"] == "generated" and entry["import"] == "imported"
    target = output / f"cmm-descriptive-v1-{digest}.html"
    assert "10.05" in target.read_text()
    assert entry["artifact"] == {"name": target.name, "sha256": sha256(target.read_bytes()).hexdigest()}
    receipt, = analysis_history.recent_analyses(directory=output / ".metroliza-job/history")
    assert receipt["run_id"] == entry["history_id"]
    assert receipt["settings"]["job_run_id"] == result["run_id"]
    assert "private.pdf" not in json.dumps(manifest)
    assert invoke(job, 21)["items"][0]["status"] == "skipped"
    assert rows(job) == [(10.05,)]


def test_job_restart_after_commit_and_missing_queue_item(job, monkeypatch):
    from metroliza.parsing.cmm_report_parser import CMMReportParser

    path = pdf(job, "a.pdf")
    queued = pdf(job, "b.pdf")
    invoke(job, 0)
    original = CMMReportParser.import_prepared_report_if_absent

    def interrupt(parser):
        original(parser)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(CMMReportParser, "import_prepared_report_if_absent", interrupt)
        with pytest.raises(KeyboardInterrupt):
            invoke(job, 10)
    assert rows(job) == [(10.05,)]
    path.unlink()
    moved = queued.rename(job.parent / "away.pdf")
    result = invoke(job, 11)
    assert result["status"] == "partial"
    assert {e["status"] for e in result["items"]} == {"generated", "failed"}
    assert next(e for e in result["items"] if e["status"] == "generated")["import"] == "recovered"
    assert any(e.get("reason") == "missing" for e in result["items"])
    assert any(json.loads(p.read_bytes())["status"] == "cancelled"
               for p in (job.parent / "output").glob("run-*.json"))
    moved.rename(queued)
    failed = next(e for e in result["items"] if e["status"] == "failed")
    invoke(job, 12, "retry", failed["id"])
    invoke(job, 22)
    assert rows(job) == [(10.05,), (10.05,)]


def test_job_ambiguity_and_unsupported_stay_quarantined(job, monkeypatch):
    from metroliza.parsing.preflight import ParsePreflightService, ParsePreflightStatus

    original = ParsePreflightService.scan_builtin_source

    def ambiguous(*args, **kwargs):
        review = original(*args, **kwargs)
        return replace(review, files=(replace(review.files[0], status=ParsePreflightStatus.AMBIGUOUS),))

    pdf(job)
    (job.parent / "input/unrecognized.txt").write_text("no")
    invoke(job, 0)
    with monkeypatch.context() as patch:
        patch.setattr(ParsePreflightService, "scan_builtin_source", ambiguous)
        result = invoke(job, 10)
    assert {e["reason"] for e in result["items"]} == {"ambiguous", "unsupported"}
    assert all(e["status"] == "quarantined" for e in invoke(job, 20)["items"])
    assert not (job.parent / "store/reports.sqlite").exists()
    failed = next(e for e in result["items"] if e["reason"] == "ambiguous")
    assert invoke(job, 21, "retry", failed["id"])["status"] == "partial"
    assert rows(job) == [(10.05,)]


def test_job_pause_schedule_no_clobber_and_retry(job):
    path = pdf(job)
    assert invoke(job, 0, "tick")["status"] == "waiting"
    assert invoke(job, 10, "tick")["status"] == "not_due"
    invoke(job, 11, "pause")
    assert invoke(job, 60)["status"] == "paused"
    invoke(job, 61, "resume")
    target = job.parent / "output" / f"cmm-descriptive-v1-{sha256(path.read_bytes()).hexdigest()}.html"
    target.write_bytes(b"last complete output")
    assert invoke(job, 62)["status"] == "failed"
    failed, = invoke(job, 63, "inspect")["items"]
    assert failed["reason"] == "output_conflict"
    assert target.read_bytes() == b"last complete output"
    target.rename(target.with_suffix(".saved"))
    assert invoke(job, 64, "retry", failed["id"])["status"] == "ready"
    assert rows(job) == [(10.05,)]
    invoke(job, 65, "disable")
    assert invoke(job, 200, "tick")["status"] == "disabled"


@pytest.mark.parametrize("change", [
    {"password": "dummy-password"}, {"preset": "arbitrary"}, {"stable_seconds": False},
    {"input": "https://user:dummy-password@example.invalid"}, {"interval_seconds": 0}, {"version": True},
])
def test_job_strict_definition(job, change):
    job.write_text(json.dumps({**json.loads(job.read_bytes()), **change}))
    with pytest.raises(ValueError) as error:
        invoke(job, 0)
    assert "dummy-password" not in str(error.value)
    assert not list((job.parent / "output").iterdir())


def test_job_store_lock_excludes_other_job(job):
    from metroliza.shared.exclusive_file_lock import exclusive_file_lock

    pdf(job)
    invoke(job, 0)
    with exclusive_file_lock(job.parent / "store/.metroliza.lock", timeout_seconds=0):
        assert invoke(job, 10)["status"] == "busy"
    assert invoke(job, 11)["status"] == "ready"
    assert rows(job) == [(10.05,)]


def test_job_command_is_headless_and_redacted(job):
    pdf(job)
    result = subprocess.run(
        [sys.executable, "-m", "metroliza.app.local_jobs", "run", str(job)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "waiting"
    assert str(job.parent) not in result.stdout and not result.stderr


def test_job_same_content_two_names_and_history_opt_out(job, monkeypatch):
    monkeypatch.setattr(analysis_history, "history_recording_enabled", lambda: False)
    first = pdf(job)
    first.with_name("copy.pdf").write_bytes(first.read_bytes())
    invoke(job, 0)
    result = invoke(job, 10)
    assert result["status"] == "ready"
    assert {e["import"] for e in result["items"]} == {"duplicate", "imported"}
    assert len({e["id"] for e in result["items"]}) == 2
    assert {e["history_id"] for e in result["items"]} == {None}
    assert rows(job) == [(10.05,)]
    assert len(list((job.parent / "output").glob("*.html"))) == 1


def test_job_cooperative_cancel_and_resume(job, monkeypatch):
    from metroliza.parsing.cmm_report_parser import CMMReportParser

    pdf(job)
    invoke(job, 0)
    original = CMMReportParser.prepare_for_two_stage_pipeline

    def request_cancel(parser):
        original(parser)
        assert invoke(job, 10, "cancel")["status"] == "cancel_requested"

    with monkeypatch.context() as patch:
        patch.setattr(CMMReportParser, "prepare_for_two_stage_pipeline", request_cancel)
        assert invoke(job, 10)["status"] == "cancelled"
    assert not (job.parent / "store/reports.sqlite").exists()
    assert invoke(job, 11)["status"] == "ready"
    assert rows(job) == [(10.05,)]


def test_job_metadata_conflict_is_never_accepted(job, monkeypatch):
    from metroliza.parsing.cmm_report_parser import CMMReportParser
    from metroliza.reports.report_metadata_models import MetadataWarning

    pdf(job)
    invoke(job, 0)
    original = CMMReportParser.prepare_for_two_stage_pipeline

    def conflict(parser):
        original(parser)
        warning = MetadataWarning("header_reference_conflicts_with_filename", "reference", "warning", "private")
        parser.canonical_metadata = replace(parser.canonical_metadata, warnings=(warning,))

    monkeypatch.setattr(CMMReportParser, "prepare_for_two_stage_pipeline", conflict)
    entry, = invoke(job, 10)["items"]
    assert entry["status"] == "quarantined" and entry["reason"] == "metadata_conflict"
    assert not (job.parent / "store/reports.sqlite").exists()


def test_job_source_change_after_review_cannot_commit(job, monkeypatch):
    from metroliza.parsing.preflight import ParsePreflightService

    path = pdf(job)
    invoke(job, 0)
    original = ParsePreflightService.scan_builtin_source

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        path.write_bytes(path.read_bytes() + b"\n")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(ParsePreflightService, "scan_builtin_source", change)
        assert invoke(job, 10)["status"] == "failed"
    assert not (job.parent / "store/reports.sqlite").exists()
    assert invoke(job, 11)["status"] == "waiting"
    assert invoke(job, 21)["status"] == "ready"


def test_job_reconciles_unfinished_manifest_without_import_replay(job, monkeypatch):
    from metroliza.app import local_job_reports

    class Interruption(BaseException):
        pass

    def interrupt(*args):
        raise Interruption()

    pdf(job)
    invoke(job, 0)
    with monkeypatch.context() as patch:
        patch.setattr(local_job_reports, "publish_job_report", interrupt)
        with pytest.raises(Interruption):
            invoke(job, 10)
    interrupted_id = invoke(job, 11, "inspect")["run_id"]
    assert interrupted_id
    assert invoke(job, 12)["status"] == "ready"
    manifest = job.parent / "output" / f"run-{interrupted_id}.json"
    assert json.loads(manifest.read_bytes())["reason"] == "interrupted"
    assert rows(job) == [(10.05,)]


def test_job_rejects_repeated_fields_and_overlapping_paths(job):
    spec = job.read_text()
    job.write_text('{"version":1,' + spec[1:])
    with pytest.raises(ValueError):
        invoke(job, 0)
    job.write_text(json.dumps({**json.loads(spec), "store": json.loads(spec)["input"]}))
    with pytest.raises(ValueError):
        invoke(job, 0)


def test_job_does_not_follow_links_or_admit_orphan_sidecars(job):
    path = pdf(job)
    link = path.with_name("alias.pdf")
    link.symlink_to(path)
    assert any(e.get("reason") == "unsafe_or_oversize" for e in invoke(job, 0)["items"])
    sidecar = job.parent / "store/reports.sqlite-wal"
    sidecar.write_bytes(b"keep")
    result = invoke(job, 10)
    assert result["status"] == "failed" and result["reason"] == "scan_or_store_failed"
    assert sidecar.read_bytes() == b"keep"
    assert not (job.parent / "store/reports.sqlite").exists()


def test_job_second_process_observes_store_lock(job):
    from metroliza.shared.exclusive_file_lock import exclusive_file_lock

    pdf(job)
    with exclusive_file_lock(job.parent / "store/.metroliza.lock", timeout_seconds=0):
        result = subprocess.run(
            [sys.executable, "-m", "metroliza.app.local_jobs", "run", str(job)],
            capture_output=True, text=True, timeout=30,
        )
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "busy"
    assert not list((job.parent / "output").glob("run-*.json"))


def test_job_tampered_output_requires_review_even_after_success(job):
    pdf(job)
    invoke(job, 0)
    assert invoke(job, 10)["status"] == "ready"
    target, = (job.parent / "output").glob("*.html")
    target.write_bytes(b"manual change")
    result = invoke(job, 11)
    assert result["status"] == "failed" and result["items"][0]["reason"] == "output_conflict"
    assert target.read_bytes() == b"manual change"


def test_job_failed_retry_is_bound_to_the_selected_version(job):
    path = job.parent / "input/report.pdf"
    path.write_bytes(b"not a report")
    invoke(job, 0)
    failure, = invoke(job, 10)["items"]
    assert failure["status"] == "quarantined"
    pdf(job).replace(path)
    result = invoke(job, 11, "retry", failure["id"])
    assert result["status"] == "failed" and result["reason"] == "retry_input_changed"
    assert not (job.parent / "store/reports.sqlite").exists()


def test_job_replaced_queued_revision_is_accounted_for(job):
    path = pdf(job)
    first, = invoke(job, 0)["items"]
    path.write_bytes(path.read_bytes() + b"\n")
    result = invoke(job, 20)
    assert result["superseded"] == [first["id"]]
    assert result["status"] == "waiting"
    assert result["items"][0]["id"] != first["id"]
    assert not (job.parent / "store/reports.sqlite").exists()


def test_job_repeated_failure_held_for_review_without_reimport(job):
    path = pdf(job)
    invoke(job, 0)
    target = job.parent / "output" / f"cmm-descriptive-v1-{sha256(path.read_bytes()).hexdigest()}.html"
    target.write_bytes(b"keep")
    first = invoke(job, 10)
    entry, = first["items"]
    assert entry["status"] == "failed"
    retried, = invoke(job, 11, "retry", entry["id"])["items"]
    assert retried["status"] == "quarantined" and retried["failures"] == 2
    assert retried["import"] == "recovered"
    assert retried["reason"] == "output_conflict"
    assert rows(job) == [(10.05,)]
    assert target.read_bytes() == b"keep"


def test_job_configuration_change_cannot_claim_old_queue(job):
    pdf(job)
    invoke(job, 0)
    spec = json.loads(job.read_bytes())
    spec["stable_seconds"] = 1
    job.write_text(json.dumps(spec))
    with pytest.raises(ValueError):
        invoke(job, 1)
    assert not (job.parent / "store/reports.sqlite").exists()


def test_job_headless_cli_generates_a_real_result(job):
    pdf(job)
    invoke(job, 0)
    script = """
import sys
class RejectQt:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] == "PyQt6":
            raise AssertionError("Unexpected Qt import")
sys.meta_path.insert(0, RejectQt())
from metroliza.app.local_jobs import local_job_command
raise SystemExit(local_job_command(["tick", sys.argv[1]]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(job)], capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert json.loads(result.stdout)["items"][0]["status"] == "generated"
    assert not result.stderr and "private.pdf" not in result.stdout
    assert rows(job) == [(10.05,)]
