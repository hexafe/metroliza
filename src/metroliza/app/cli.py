"""Read-only command-line entry point for checking a saved workspace."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

from metroliza.app.workspace_file import read_workspace


def main(argv: Sequence[str] | None = None) -> int:
    """Validate a workspace with the same reader that the desktop uses."""
    parser = argparse.ArgumentParser(prog="python -m metroliza.app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate-workspace", help="Check saved workspace format.")
    validate.add_argument("workspace", type=Path, help="A saved .metroliza-workspace file.")
    validate.add_argument("--json", action="store_true", help="Write a versioned JSON result.")
    args = parser.parse_args(argv)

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
