"""Export the legacy BOM Manager database to a new, versioned JSON file."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from contextlib import suppress
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from typing import IO, Never

from metroliza.reports.db import sqlite_readonly_connection_scope
from metroliza.shared.path_checks import path_is_file
from metroliza.shared.staging_directories import staging_directory
from metroliza.shared.sqlite_snapshot import (
    SQLiteSnapshotPublicationError,
    atomic_publish_no_replace,
)


class LegacyBomExportError(Exception):
    """A migration failure safe to display without local paths or BOM data."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        super().error("Invalid command-line arguments.")


def _write_bom_json(source: Path, stream: IO[str]) -> None:
    try:
        with sqlite_readonly_connection_scope(str(source), resolve_path=False) as connection:
            connection.execute("BEGIN")
            table = connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'bom' COLLATE NOCASE AND type = 'table'"
            ).fetchone()
            if table is None:
                raise LegacyBomExportError("The source database has no legacy BOM table.")

            rows = connection.execute(
                "SELECT id, product_reference, description, part_reference, part_description, "
                "parent_id FROM bom ORDER BY id"
            )
            fields = tuple(column[0].lower() for column in rows.description)
            stream.write('{"schema_version":1,"rows":[')
            separator = "\n"
            for row in rows:
                payload = json.dumps(dict(zip(fields, row, strict=True)), ensure_ascii=False, allow_nan=False)
                stream.write(separator + payload)
                separator = ",\n"
            stream.write("\n]}\n")
    except sqlite3.Error as exc:
        raise LegacyBomExportError("Could not read the legacy BOM table from the source database.") from exc
    except (TypeError, ValueError) as exc:
        raise LegacyBomExportError("The legacy BOM table contains data that cannot be exported as JSON.") from exc


def _cleanup_scratch(scratch: tempfile.TemporaryDirectory[str]) -> None:
    # Cleanup must not change the result of publication or hide an earlier error.
    path = Path(scratch.name)
    for _ in range(2):
        with suppress(OSError):
            scratch.cleanup()
        # TemporaryDirectory may skip a path it cannot stat. Only absence is success.
        try:
            path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            continue
    with suppress(OSError):
        sys.stderr.write("Warning: Could not remove temporary BOM export files.\n")


def _export(source: Path, output: Path) -> None:
    if output.suffix.lower() != ".json":
        raise LegacyBomExportError("Choose a new output filename ending in .json.")
    if os.path.lexists(output):
        raise FileExistsError
    try:
        source = source.absolute()
        if not path_is_file(source):
            raise LegacyBomExportError("Choose an existing legacy BOM database file.")
        source = source.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise LegacyBomExportError(
            "Could not access the database. Check the source path and permissions."
        ) from exc

    scratch = staging_directory(output.parent, prefix=".metroliza-bom-")
    try:
        # Keep the stage on the destination filesystem, with private file permissions.
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=scratch.name, delete=False
        ) as staged:
            _write_bom_json(source, staged.file)
            staged.flush()
            os.fsync(staged.fileno())
        atomic_publish_no_replace(Path(staged.name), output, platform=os.name)
    finally:
        _cleanup_scratch(scratch)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="existing legacy BOM Manager SQLite database")
    parser.add_argument("output", type=Path, help="new .json file in an existing folder")
    args = parser.parse_args(argv)
    try:
        _export(args.source, args.output)
    except KeyboardInterrupt:
        sys.stderr.write("Legacy BOM export interrupted.\n")
        return 130
    except FileExistsError:
        sys.stderr.write("The export filename already exists. Choose a new .json filename.\n")
    except LegacyBomExportError as exc:
        sys.stderr.write(f"{exc}\n")
    except (OSError, SQLiteSnapshotPublicationError):
        sys.stderr.write("Could not save the export. Check the destination folder and filesystem.\n")
    else:
        sys.stdout.write("Legacy BOM export complete.\n")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
