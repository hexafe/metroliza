"""Built-in CMM descriptive preset for unattended, local Reports jobs."""

from collections import defaultdict
import hashlib
from html import escape
import math
import os
from pathlib import Path

from metroliza.app import analysis_history
from metroliza.app.local_job_files import PRESET, checked_directory, observed_file, plain_file, write_job_file
from metroliza.parsing.cmm_report_parser import CMMReportParser
from metroliza.parsing.preflight import ParsePreflightService, ParsePreflightStatus
from metroliza.parsing.report_batch import parse_new_reports
from metroliza.reports.db import sqlite_readonly_connection_scope
from metroliza.reports.report_repository import ReportImportPolicy
from metroliza.reports.report_schema import ensure_report_schema, is_report_schema_ready


def check_job_store(job):
    """Admit only a new database or an existing current Reports store. Never migrate."""
    exists = os.path.lexists(job.database)
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar = Path(f"{job.database}{suffix}")
        if os.path.lexists(sidecar):
            plain_file(sidecar)
            if not exists:
                raise ValueError("Orphan database sidecar.")
    if exists:
        plain_file(job.database)
        with sqlite_readonly_connection_scope(str(job.database)) as connection:
            if not is_report_schema_ready(connection):
                raise ValueError("Not a current Reports database.")


def committed_report(job, digest):
    if not job.database.exists():
        return None
    with sqlite_readonly_connection_scope(str(job.database)) as connection:
        row = connection.execute(
            "SELECT pr.id FROM source_files sf JOIN parsed_reports pr ON pr.source_file_id = sf.id "
            "WHERE sf.sha256 = ? AND sf.is_active = 1", (digest,),
        ).fetchone()
    return row[0] if row else None


def check_job_artifact(job, entry):
    """Do not declare a previous result usable based on the queue alone."""
    target = job.output / f"{PRESET}-{entry['sha256']}.html"
    if committed_report(job, entry["sha256"]) is None:
        entry.update(status="failed", reason="missing_import")
        return
    try:
        digest, _ = observed_file(target)
    except (OSError, ValueError):
        digest = None
    if digest != entry["artifact"]["sha256"]:
        entry.update(status="failed", reason="output_conflict")


def review_job_input(path, entry):
    if path.suffix.casefold() != ".pdf":
        return "unsupported"
    result = ParsePreflightService().scan_builtin_source(path)
    if result.cancelled or len(result.files) != 1:
        return "unreadable"
    review = result.files[0]
    if review.status != ParsePreflightStatus.READY:
        return review.status.value
    if review.parser_id != "cmm" or review.competing_parser_ids:
        return "ambiguous"
    if review.fingerprint != "sha256:" + entry["sha256"]:
        return "changed"
    return None


def import_job_report(job, path, entry, cancelled):
    def parser_factory(source, *, source_inspection):
        if source_inspection.sha256 != entry["sha256"]:
            raise ValueError("Changed source.")
        parser = CMMReportParser(str(source), str(job.database), metadata_parsing_mode="light")
        parser.report_import_policy = ReportImportPolicy(metadata_parsing_mode="light", preserve_existing=True)
        return parser

    def persist(parser):
        if any("conflict" in warning.code for warning in parser.canonical_metadata.warnings):
            entry.update(status="quarantined", reason="metadata_conflict")
            raise ValueError("Requires review.")
        if observed_file(path) != (entry["sha256"], entry["stamp"]):
            raise ValueError("Changed source.")
        if not job.database.exists():
            ensure_report_schema(str(job.database))
        return parser.import_prepared_report_if_absent()

    batch = parse_new_reports(
        [path], set(), parser_factory=parser_factory, persist_report=persist, should_cancel=cancelled,
        require_typed_persistence_outcome=True, log_file_failures=False,
    )
    if batch.imported_files == 1:
        entry["import"] = "imported"
    elif batch.already_present_files == 1:
        entry["import"] = "duplicate"
    elif entry["status"] != "quarantined" and not cancelled():
        entry.update(status="failed", reason="import_failed")


def _descriptive_html(database, report_id):
    from metroliza.analytics.group_analysis_service import compute_group_descriptive_stats

    groups = defaultdict(list)
    with sqlite_readonly_connection_scope(str(database)) as connection:
        rows = connection.execute(
            "SELECT header, ax, nominal, tol_plus, tol_minus, meas FROM report_measurements "
            "WHERE report_id = ? ORDER BY row_order LIMIT 10001", (report_id,),
        ).fetchall()
    if not rows or len(rows) > 10000:
        raise ValueError("Review measurement count.")
    for *key, value in rows:
        if value is None or not math.isfinite(value):
            raise ValueError("Review nonnumeric measurement.")
        groups[tuple("" if part is None else str(part) for part in key)].append(value)
    lines = [
        '<!doctype html><meta charset="utf-8"><title>CMM descriptive summary</title>',
        '<h1>CMM descriptive summary</h1><p>Light metadata. Review before use.</p>',
        '<table><tr><th>Characteristic<th>Axis<th>Nominal<th>+Tol<th>-Tol<th>N<th>Mean<th>Sample SD<th>Min<th>Max</tr>',
    ]
    for row in compute_group_descriptive_stats(groups):
        numbers = [row[key] for key in ("n", "mean", "std", "min", "max")]
        if not all(value is None or math.isfinite(value) for value in numbers):
            raise ValueError("Unavailable statistic.")
        values = [*row["group"], *numbers]
        lines.append("<tr>" + "".join(f"<td>{escape(str(v)) if v is not None else '—'}</td>" for v in values) + "</tr>")
    return ("\n".join(lines) + "</table>\n").encode()


def publish_job_report(job, entry, run_id):
    report_id = committed_report(job, entry["sha256"])
    if report_id is None:
        raise ValueError("Missing import.")
    content = _descriptive_html(job.database, report_id)
    target = job.output / f"{PRESET}-{entry['sha256']}.html"
    try:
        created = write_job_file(target, content)
    except FileExistsError:
        entry.update(status="failed", reason="output_conflict")
        return
    entry["artifact"] = {"name": target.name, "sha256": hashlib.sha256(content).hexdigest()}
    history = job.private / "history"
    history.mkdir(exist_ok=True, mode=0o700)
    receipt = analysis_history.record_analysis({
        "kind": PRESET, "source": str(job.database), "artifacts": [target],
        "settings": {"job_run_id": run_id, "source_sha256": entry["sha256"], "configuration_sha256": job.digest},
    }, directory=checked_directory(history))
    entry["history_id"] = receipt["run_id"] if receipt else None
    entry["status"] = "generated" if created else "skipped"
