"""Headless Metroliza tools, including local job automation."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import PackageNotFoundError, distribution
from io import TextIOBase
import json
import logging
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

from metroliza.app.workspace_file import inspect_workspace, read_workspace
from metroliza.shared.batch_outcomes import BatchItemStatus, BatchStatus, classify_batch

if TYPE_CHECKING:
    from metroliza.parsing.preflight import ParsePreflightResult


class _RedactedArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error("Invalid command-line arguments.")


class _DiscardDiagnostics(TextIOBase):
    def write(self, text: str) -> int:
        return len(text)


def _scan_builtin_source(source: Path) -> ParsePreflightResult:
    if "pymupdf" in sys.modules or "fitz" in sys.modules:
        # A caller's existing PDF backend can direct diagnostics to arbitrary streams.
        raise RuntimeError("Report preflight requires a fresh PDF backend.")

    # PyMuPDF can open log files and import an alternate backend from environment
    # settings during import. Its default streams are captured during import too.
    pdf_overrides = {
        name: os.environ[name]
        for name in ("PYMUPDF_MESSAGE", "PYMUPDF_LOG", "MUPDF_CPPYY")
        if name in os.environ
    }
    previous_log_level = logging.root.manager.disable
    previous_bytecode = sys.dont_write_bytecode
    previous_stdout = sys.stdout
    try:
        for name in pdf_overrides:
            del os.environ[name]
        logging.disable(logging.CRITICAL)
        sys.dont_write_bytecode = True
        sink = _DiscardDiagnostics()
        with redirect_stdout(sink), redirect_stderr(sink):
            from metroliza.parsing.preflight import ParsePreflightService

            return ParsePreflightService().scan_builtin_source(source)
    finally:
        try:
            backend = sys.modules.get("pymupdf")
            if backend is not None:
                # A cold import captured the quiet stream in both diagnostic targets.
                backend.set_messages(stream=previous_stdout)
                backend.set_log(stream=previous_stdout)
        finally:
            sys.dont_write_bytecode = previous_bytecode
            logging.disable(previous_log_level)
            os.environ.update(pdf_overrides)


def _preflight_status(result: ParsePreflightResult) -> tuple[str, str, int]:
    if result.cancelled:
        return "cancelled", "Report preflight cancelled.", 130
    if not result.files:
        return "empty", "No supported report files found.", 2
    if any(item.status.value not in {"ready", "duplicate"} for item in result.files):
        return "issues", "Report preflight found files that need review.", 2
    return "ready", "Report preflight complete.", 0


def _run_preflight(source: Path, *, as_json: bool) -> int:
    counts = None
    try:
        result = _scan_builtin_source(source)
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Report preflight cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error during report preflight.", 1
    else:
        status, message, exit_code = _preflight_status(result)
        counts = {category.value: count for category, count in result.status_counts.items()}

    if as_json:
        sys.stdout.write(json.dumps({
            "schema_version": 1,
            "command": "preflight",
            "status": status,
            "counts": counts,
        }) + "\n")
    else:
        stream = sys.stdout if exit_code == 0 else sys.stderr
        stream.write(message + "\n")
        if counts is not None:
            stream.write(", ".join(f"{category}: {count}" for category, count in counts.items()) + "\n")
    return exit_code


def _run_diagnostics(*, as_json: bool) -> int:
    details = None
    status, message, exit_code = "ok", "Runtime metadata checked.", 0
    try:
        from metroliza.app.build_provenance import runtime_mode, source_build_provenance

        version = source_build_provenance()
        mode = runtime_mode()
        try:
            distribution("PyMuPDF")
        except PackageNotFoundError:
            pdf_metadata = "missing"
            status, message, exit_code = "issues", "PyMuPDF package metadata is missing.", 2
        else:
            pdf_metadata = "present"
        details = {
            "metroliza_version": version.release_label,
            "python_version": version.python_version,
            "platform": sys.platform,
            "mode": mode,
            "pymupdf_metadata": pdf_metadata,
        }
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Runtime diagnostics cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error while checking runtime metadata.", 1

    if as_json:
        sys.stdout.write(json.dumps({
            "schema_version": 1,
            "command": "diagnostics",
            "status": status,
            "runtime": details,
        }) + "\n")
    else:
        stream = sys.stdout if exit_code == 0 else sys.stderr
        stream.write(message + "\n")
        if details is not None:
            stream.write(
                f"Metroliza {details['metroliza_version']} ({details['mode']}), "
                f"Python {details['python_version']} on {details['platform']}.\n"
                f"PyMuPDF package metadata: {details['pymupdf_metadata']}.\n"
            )
    return exit_code


def _write_result(command, status, message, exit_code, *, as_json, **extra):
    if as_json:
        result = {"schema_version": 1, "command": command, "status": status, **extra}
        if command == "job":
            result["message"] = message
        sys.stdout.write(json.dumps(result) + "\n")
    else:
        stream = sys.stdout if exit_code == 0 else sys.stderr
        stream.write(message + "\n")
    return exit_code


def _run_inspection(workspace: Path, *, as_json: bool) -> int:
    format_version = None
    try:
        inspection = inspect_workspace(workspace)
    except (OSError, ValueError):
        status, message, exit_code = "invalid", "Could not inspect a Metroliza workspace.", 2
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Workspace inspection cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error while inspecting the workspace.", 1
    else:
        format_version, exit_code = inspection.version, 0
        if inspection.has_reader:
            status, outcome = "supported", "has a reader in this Metroliza"
        else:
            status, outcome = "newer", "is newer than this Metroliza can open"
        message = (
            f"Workspace format version {format_version} {outcome}. "
            "Inspection covers the format metadata."
        )
    return _write_result(
        "inspect-workspace", status, message, exit_code, as_json=as_json, format_version=format_version,
    )


def _run_bundle_verification(bundle: Path, *, as_json: bool) -> int:
    try:
        from metroliza.app.analysis_history import BundleVerification, verify_results_bundle

        status = verify_results_bundle(bundle)
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Results bundle verification cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error while verifying the results bundle.", 1
    else:
        message, exit_code = {
            BundleVerification.VERIFIED: ("Results bundle matches its manifest.", 0),
            BundleVerification.INVALID: ("Could not read a valid Metroliza results bundle.", 2),
            BundleVerification.UNSUPPORTED: ("The results bundle uses an unsupported manifest version.", 2),
            BundleVerification.MEMBER_MISMATCH: ("The results bundle contains missing or unexpected files.", 2),
            BundleVerification.HASH_MISMATCH: ("A results bundle file does not match its saved checksum.", 2),
        }[status]
    return _write_result("verify-results-bundle", status, message, exit_code, as_json=as_json)


def _empty_reports_details(include_statistics: bool) -> dict:
    return {"summary": None, "statistics": None} if include_statistics else {"summary": None}


def _analyze_reports(
    job: Path, *, include_statistics: bool, database: Path | None = None, include_measurements: bool = False,
    evidence=None,
) -> tuple[str, str, int, dict]:
    options = {} if evidence is None else {"evidence": evidence}
    details = _empty_reports_details(include_statistics)
    if include_measurements:
        details["measurements"] = None
    previous_log_level = logging.root.manager.disable
    previous_bytecode = sys.dont_write_bytecode
    try:
        logging.disable(logging.CRITICAL)
        sys.dont_write_bytecode = True
        sink = _DiscardDiagnostics()
        with redirect_stdout(sink), redirect_stderr(sink):
            from metroliza.analytics.group_analysis_service import GroupAnalysisCancelled
            from metroliza.app.report_analysis_cli import (
                InvalidReportAnalysisJob, analyze_reports_database, analyze_reports_job,
            )

            try:
                if database is None:
                    result = analyze_reports_job(job, include_statistics=include_statistics, **options)
                else:
                    result = analyze_reports_database(
                        database, job, include_statistics=include_statistics,
                        include_measurements=include_measurements, **options,
                    )
            except InvalidReportAnalysisJob:
                status, message, exit_code = "invalid", "Could not read a valid Reports analysis job.", 2
                if database is not None:
                    message = "Check the closed Reports snapshot, axis and group assignments."
            except GroupAnalysisCancelled:
                status, message, exit_code = "cancelled", "Reports analysis cancelled.", 130
            else:
                status = result.pop("status")
                details = result
                message, exit_code = {
                    "ready": ("Reports Group Analysis complete.", 0),
                    "descriptive_only": ("Reports Group Analysis completed with descriptive statistics.", 0),
                    "skipped": ("Reports Group Analysis found no metrics to describe.", 2),
                    "numerical_unavailable": ("Numerical overflow prevented a Reports Group Analysis result.", 2),
                }[status]
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Reports analysis cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error during Reports analysis.", 1
    finally:
        logging.disable(previous_log_level)
        sys.dont_write_bytecode = previous_bytecode

    return status, message, exit_code, details


def _reports_item(job, *, manifest, **options):
    if not manifest:
        return _analyze_reports(job, **options)
    from metroliza.app.run_manifest import RunStart

    start = RunStart()
    evidence = {"input_sha256": None, "config_sha256": None}
    status, message, code, details = _analyze_reports(job, evidence=evidence, **options)
    workflow = "snapshot" if options.get("database") is not None else "selection"
    summary = details.get("summary") or {}
    record = start.finish(workflow, status, warning_count=summary.get("warning_count"), **evidence)
    record["counts"] = {
        key: summary[key] for key in ("descriptive_metric_count", "pairwise_eligible_metric_count",
                                      "group_count", "reference_count") if type(summary.get(key)) is int
    }
    details["manifest"] = record
    return status, message, code, details


def _run_reports_analysis(
    job: Path, *, as_json: bool, include_statistics: bool,
    database: Path | None = None, include_measurements: bool = False, manifest=False,
) -> int:
    status, message, exit_code, details = _reports_item(
        job, manifest=manifest, include_statistics=include_statistics, database=database,
        include_measurements=include_measurements,
    )
    if not as_json and details["summary"] is not None:
        summary = details["summary"]
        message += (
            f" Descriptive metrics: {summary['descriptive_metric_count']},"
            f" eligible for pairwise analysis: {summary['pairwise_eligible_metric_count']},"
            f" groups: {summary['group_count']},"
            f" references: {summary['reference_count']}, warnings: {summary['warning_count']}."
        )
    command = "analyze-reports" if database is None else "analyze-reports-db"
    return _write_result(command, status, message, exit_code, as_json=as_json, **details)


def _reports_batch_outcome(exit_codes: set[int | None], *, cancelled: bool) -> tuple[str, str, int]:
    item_statuses = {
        0: BatchItemStatus.SUCCEEDED,
        1: BatchItemStatus.FAILED,
        2: BatchItemStatus.FAILED,
        130: BatchItemStatus.INTERRUPTED,
        None: BatchItemStatus.NOT_RUN,
    }
    outcome = classify_batch((item_statuses[code] for code in exit_codes), interrupted=cancelled)
    if outcome is BatchStatus.ALL_FAILED and exit_codes == {1}:
        return "error", "Unexpected errors prevented all Reports analysis jobs from succeeding.", 1
    return {
        BatchStatus.ALL_SUCCEEDED: ("ready", "Reports analysis batch complete.", 0),
        BatchStatus.PARTIAL: ("partial", "Reports analysis batch partially succeeded.", 3),
        BatchStatus.ALL_FAILED: ("invalid", "No Reports analysis jobs succeeded.", 2),
        BatchStatus.INTERRUPTED: ("cancelled", "Reports analysis batch cancelled.", 130),
    }[outcome]


def _run_reports_batch(jobs: Sequence[str], *, as_json: bool, include_statistics: bool, manifest=False) -> int:
    command = "analyze-reports-batch"
    paths = [Path(job) for job in jobs]
    if len(set(paths)) != len(paths):
        return _write_result(
            command, "invalid", "Duplicate Reports analysis job paths.", 2, as_json=as_json, items=[], summary={},
        )

    items = []
    cancelled = False
    try:
        for job, path in zip(jobs, paths, strict=True):
            status, _, exit_code, details = _reports_item(path, manifest=manifest, include_statistics=include_statistics)
            items.append({"item": len(items) + 1, "status": status, "exit_code": exit_code, **details})
            if exit_code == 130:
                cancelled = True
                break
    except KeyboardInterrupt:
        cancelled = True

    # Items are numbered by argument position; paths are not echoed, like the single-job commands.
    for _ in jobs[len(items):]:
        items.append({
            "item": len(items) + 1, "status": "not_run", "exit_code": None, **_empty_reports_details(include_statistics),
        })

    summary = dict(Counter(item["status"] for item in items))
    status, message, exit_code = _reports_batch_outcome({item["exit_code"] for item in items}, cancelled=cancelled)
    if not as_json:
        lines = [f"Job {item['item']}: {item['status']}" for item in items]
        counts = ", ".join(f"{name}: {count}" for name, count in summary.items())
        message = "\n".join([message, *lines, counts])
    return _write_result(command, status, message, exit_code, as_json=as_json, items=items, summary=summary)


def _open_workspace(args):
    from metroliza.app.workspace_file import prepare_workspace
    from metroliza.app.workspace_session import WorkspaceSession

    prepared = prepare_workspace(args.workspace, builtin_only=True)
    replacements = {key: value for key, value in (("source", args.source), ("database", args.database)) if value}
    accepted = []
    issues = []
    codes = {}
    for issue in prepared.diagnostics:
        if not issue.requires_relink or issue.field in replacements:
            continue
        codes[issue.field] = issue.code
        if issue.code == "changed" and args.accept_changed_inputs:
            accepted.append(issue.field)
            continue
        action = f"{issue.field} ({issue.code}). {issue.action} Use --{issue.field} PATH to locate another copy."
        if issue.code == "changed":
            action += " Use --accept-changed-inputs to confirm the current content."
        issues.append(action)
    scope = " Folder checks cover built-in PDF reports." if prepared.state.source and prepared.state.source.directory else ""
    scope += "".join(f" {notice}" for notice in prepared.state.notices)
    if issues:
        return "unresolved", " ".join(issues) + scope, 2, codes
    if replacements or accepted:
        prepared = prepared.relink(replacements, accept_changed_inputs=accepted)
    WorkspaceSession.from_prepared(prepared)
    if accepted:
        return "accepted", (
            f"Using current content for {', '.join(accepted)}. Results may differ. "
            "The next workspace save will record the new identity. No file was written."
        ) + scope, 0, codes
    return "verified", "Workspace opened with verified inputs. No file was written." + scope, 0, codes


def _run_workspace_open(args):
    from metroliza.reports.db import DatabaseSourceChanged

    codes = {}
    try:
        with redirect_stdout(_DiscardDiagnostics()), redirect_stderr(_DiscardDiagnostics()):
            status, message, exit_code, codes = _open_workspace(args)
    except (OSError, ValueError, DatabaseSourceChanged):
        status, message, exit_code = "invalid", "Cannot open the workspace. Check the file and input choices.", 2
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Workspace open cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error while opening the workspace.", 1
    return _write_result(
        "open-workspace", status, message, exit_code, as_json=args.json, guidance=message, diagnostics=codes,
    )


def _run_validation(workspace: Path, *, as_json: bool) -> int:
    try:
        read_workspace(workspace)
    except (OSError, ValueError):
        status, message, exit_code = "invalid", "Could not read a supported Metroliza workspace.", 2
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Workspace validation cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error while validating the workspace.", 1
    else:
        status, message, exit_code = "valid", "Workspace format is valid.", 0

    return _write_result("validate-workspace", status, message, exit_code, as_json=as_json)


def _build_parser() -> argparse.ArgumentParser:
    """Build the headless command-line parser."""
    from metroliza.app.local_jobs import JOB_ACTIONS

    parser = _RedactedArgumentParser(prog="python -m metroliza.app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    job = commands.add_parser("job", allow_abbrev=False, help="Poll or manage a local Reports job.")
    job.add_argument("action", choices=JOB_ACTIONS)
    job.add_argument("job", type=Path, help="Local job definition JSON file.")
    job.add_argument("--item", help="Full item ID from inspect, required for retry and dismiss.")
    job.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    validate = commands.add_parser("validate-workspace", help="Check saved workspace format.")
    validate.add_argument("workspace", type=Path, help="A saved .metroliza-workspace file.")
    validate.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    open_command = commands.add_parser("open-workspace", help="Open and check inputs without saving or running an analysis.")
    open_command.add_argument("workspace", type=Path, help="A saved .metroliza-workspace file.")
    open_command.add_argument("--source", type=Path, help="Absolute path to an unchanged report folder or archive.")
    open_command.add_argument("--database", type=Path, help="Absolute path to an unchanged database copy.")
    open_command.add_argument(
        "--accept-changed-inputs", action="store_true",
        help="Use changed content at the saved locations for this open only. Results may differ.",
    )
    open_command.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    inspect_command = commands.add_parser("inspect-workspace", help="Inspect only the saved workspace format version.")
    inspect_command.add_argument("workspace", type=Path, help="A saved .metroliza-workspace file.")
    inspect_command.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    preflight = commands.add_parser("preflight", help="Check a report source with built-in parsers.")
    preflight.add_argument("source", type=Path, help="A report file, folder or supported archive.")
    preflight.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    diagnostics = commands.add_parser("diagnostics", help="Check runtime and PDF package metadata.")
    diagnostics.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    verify = commands.add_parser("verify-results-bundle", help="Check the files in a Metroliza results ZIP.")
    verify.add_argument("bundle", type=Path, help="A results ZIP created by Metroliza.")
    verify.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    analysis = commands.add_parser("analyze-reports", help="Analyze an explicit Reports measurement selection.")
    analysis.add_argument("job", type=Path, help="A versioned Reports analysis job JSON file.")
    snapshot = commands.add_parser(
        "analyze-reports-db", allow_abbrev=False, help="Analyze one axis or a report fingerprint in a closed Reports snapshot.",
    )
    snapshot.add_argument("database", type=Path, help="A standalone Reports database with no active writers or sidecars.")
    snapshot.add_argument("job", type=Path, help="A versioned group or single-report selection JSON file.")
    snapshot.add_argument(
        "--include-measurements", action="store_true", help="Include sensitive measurement rows and labels in JSON.",
    )
    batch = commands.add_parser("analyze-reports-batch", help="Analyze multiple Reports jobs independently.")
    batch.add_argument("jobs", metavar="JOB", nargs="+", help="Versioned Reports analysis job JSON files.")
    for reports_command in (analysis, snapshot, batch):
        reports_command.set_defaults(database=None, include_measurements=False)
        reports_command.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
        reports_command.add_argument(
            "--manifest", action="store_true", help="Include a run manifest per attempted job in JSON.",
        )
        statistics_help = "Include group counts and means in JSON."
        if reports_command is snapshot:
            statistics_help = "Include group counts, means and pairwise test results in JSON."
        reports_command.add_argument(
            "--include-statistics", action="store_true", help=statistics_help,
        )
    return parser


def _job_result(args):
    """Execute the parsed CLI action with parser diagnostics kept off the result streams."""
    from metroliza.app.local_jobs import execute_job

    level = logging.root.manager.disable
    overrides = {k: os.environ.pop(k) for k in ("PYMUPDF_MESSAGE", "PYMUPDF_LOG", "MUPDF_CPPYY") if k in os.environ}
    try:
        logging.disable(logging.CRITICAL)
        sink = _DiscardDiagnostics()
        with redirect_stdout(sink), redirect_stderr(sink):
            result = execute_job(args.job, args.action, item=args.item)
    except KeyboardInterrupt:
        result = {"status": "cancelled"}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        result = {"status": "invalid"}
    except Exception:
        result = {"status": "error"}
    finally:
        logging.disable(level)
        os.environ.update(overrides)
    return result


def _run_local_job(args):
    result = _job_result(args)
    status = result.pop("status")
    result.pop("version", None)  # The persisted run manifest has its own version.
    code = {"cancelled": 130, "error": 1, "invalid": 2, "failed": 2, "busy": 2, "partial": 3}.get(status, 0)
    message = f"Local job {args.action} returned {status}."
    if result.get("reason"):
        message += f" Reason: {result['reason']}."
    if not args.json:
        for entry in result.get("items", ()):
            message += f"\n{entry['id']}  {entry['status']}  {entry.get('reason', '')}  {entry['sha256'] or '-'}"
    return _write_result("job", status, message, code, as_json=args.json, action=args.action, **result)


def main(argv: Sequence[str] | None = None) -> int:
    """Run one headless Metroliza command."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "job":
        return _run_local_job(args)
    if args.command == "preflight":
        return _run_preflight(args.source, as_json=args.json)
    if args.command == "diagnostics":
        return _run_diagnostics(as_json=args.json)
    if args.command == "inspect-workspace":
        return _run_inspection(args.workspace, as_json=args.json)
    if args.command == "open-workspace":
        return _run_workspace_open(args)
    if args.command == "verify-results-bundle":
        return _run_bundle_verification(args.bundle, as_json=args.json)
    if args.command == "validate-workspace":
        return _run_validation(args.workspace, as_json=args.json)
    return _dispatch_reports(parser, args)


def _dispatch_reports(parser, args):
    if not args.json and (args.include_statistics or args.include_measurements or args.manifest):
        parser.error("Analysis details require JSON output.")
    if args.command == "analyze-reports-batch":
        return _run_reports_batch(
            args.jobs, as_json=args.json, include_statistics=args.include_statistics, manifest=args.manifest,
        )
    return _run_reports_analysis(
        args.job, as_json=args.json, include_statistics=args.include_statistics,
        database=args.database, include_measurements=args.include_measurements, manifest=args.manifest,
    )


if __name__ == "__main__":
    raise SystemExit(main())
