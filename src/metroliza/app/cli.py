"""Read-only command-line checks for saved workspaces and report sources."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from contextlib import redirect_stderr, redirect_stdout
from io import TextIOBase
import json
import logging
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

from metroliza.app.workspace_file import read_workspace

if TYPE_CHECKING:
    from metroliza.parsing.preflight import ParsePreflightResult


class _PreflightArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error("Invalid report preflight arguments.")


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


def main(argv: Sequence[str] | None = None) -> int:
    """Run a read-only command using the desktop's workspace reader or report scanner."""
    arguments = sys.argv[1:] if argv is None else argv
    # Select redaction before argparse can report misplaced options or extra values.
    command_hint = next(
        (argument for argument in arguments if argument in ("validate-workspace", "preflight")),
        None,
    )
    parser_cls = (
        _PreflightArgumentParser if command_hint == "preflight" else argparse.ArgumentParser
    )
    parser = parser_cls(prog="python -m metroliza.app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate-workspace", help="Check saved workspace format.")
    validate.add_argument("workspace", type=Path, help="A saved .metroliza-workspace file.")
    validate.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    preflight = commands.add_parser("preflight", help="Check a report source with built-in parsers.")
    preflight.add_argument("source", type=Path, help="A report file, folder or supported archive.")
    preflight.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    args = parser.parse_args(arguments)
    if args.command == "preflight":
        return _run_preflight(args.source, as_json=args.json)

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

    if args.json:
        sys.stdout.write(json.dumps({"schema_version": 1, "command": args.command, "status": status}) + "\n")
    else:
        stream = sys.stdout if exit_code == 0 else sys.stderr
        stream.write(message + "\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
