"""Read-only command-line checks for workspaces, report sources, results and runtime setup."""

from __future__ import annotations

import argparse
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


def main(argv: Sequence[str] | None = None) -> int:
    """Run one read-only workspace, source, results, or runtime check."""
    parser = _RedactedArgumentParser(prog="python -m metroliza.app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate-workspace", help="Check saved workspace format.")
    validate.add_argument("workspace", type=Path, help="A saved .metroliza-workspace file.")
    validate.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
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
    args = parser.parse_args(argv)
    if args.command == "preflight":
        return _run_preflight(args.source, as_json=args.json)
    if args.command == "diagnostics":
        return _run_diagnostics(as_json=args.json)
    if args.command == "inspect-workspace":
        return _run_inspection(args.workspace, as_json=args.json)
    if args.command == "verify-results-bundle":
        return _run_bundle_verification(args.bundle, as_json=args.json)

    try:
        read_workspace(args.workspace)
    except (OSError, ValueError):
        status, message, exit_code = "invalid", "Could not read a supported Metroliza workspace.", 2
    except KeyboardInterrupt:
        status, message, exit_code = "cancelled", "Workspace validation cancelled.", 130
    except Exception:
        status, message, exit_code = "error", "Unexpected error while validating the workspace.", 1
    else:
        status, message, exit_code = "valid", "Workspace format is valid.", 0

    return _write_result(args.command, status, message, exit_code, as_json=args.json)


if __name__ == "__main__":
    raise SystemExit(main())
