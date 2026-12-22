"""Exercise the migration command with synthetic legacy SQLite files."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from metroliza.app import legacy_bom_export


@pytest.fixture
def source(tmp_path):
    source = tmp_path / "legacy # części.db"
    with closing(sqlite3.connect(source)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            """
            CREATE TABLE bom (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_reference TEXT,
                description TEXT,
                part_reference TEXT,
                part_description TEXT,
                parent_id INTEGER,
                FOREIGN KEY (parent_id) REFERENCES bom(id)
            )
            """
        )
        connection.executemany(
            "INSERT INTO bom VALUES (?, ?, ?, ?, ?, ?)",
            [(50, "Łódź 1", "Zespół", None, None, None),
             (20, None, None, "∅-2", "Śruba", 50)],
        )
    return source


def test_source_command_exports_sorted_rows_and_leaves_the_database_unchanged(source):
    output = source.with_name("migration result.json")
    original_data = source.read_bytes()
    original_mtime = source.stat().st_mtime_ns
    checkout = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-B", "-m", "metroliza.app.legacy_bom_export", str(source), str(output)],
        cwd=checkout,
        env={**os.environ, "PYTHONPATH": str(checkout / "src")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Legacy BOM export complete.\n"
    assert result.stderr == ""
    content = output.read_text(encoding="utf-8")
    assert "Łódź 1" in content
    assert json.loads(content) == {
        "schema_version": 1,
        "rows": [
            {"id": 20, "product_reference": None, "description": None, "part_reference": "∅-2",
             "part_description": "Śruba", "parent_id": 50},
            {"id": 50, "product_reference": "Łódź 1", "description": "Zespół",
             "part_reference": None, "part_description": None, "parent_id": None},
        ],
    }
    assert source.read_bytes() == original_data
    assert source.stat().st_mtime_ns == original_mtime
    assert set(output.parent.iterdir()) == {source, output}


@pytest.mark.parametrize("existing_content", [b'{"schema_version":1,"rows":[]}', "sqlite"])
def test_preserves_existing_destination(source, existing_content, capsys):
    output = source.with_name("existing.json")
    before = source.read_bytes()
    content = before if existing_content == "sqlite" else existing_content
    output.write_bytes(content)

    assert legacy_bom_export.main([str(source), str(output)]) == 2

    assert output.read_bytes() == content
    assert source.read_bytes() == before
    assert "already exists" in capsys.readouterr().err
    assert set(output.parent.iterdir()) == {source, output}


@pytest.mark.parametrize("invalid", ["text", "sqlite", "malformed-row"])
def test_rejects_bad_source_without_publishing_or_exposing_data(source, invalid, capsys):
    placeholder = "internal product reference"
    if invalid == "text":
        source.write_text(placeholder, encoding="utf-8")
    elif invalid == "sqlite":
        with closing(sqlite3.connect(source)) as connection, connection:
            connection.execute("ALTER TABLE bom RENAME TO unrelated")
    else:
        with closing(sqlite3.connect(source)) as connection, connection:
            connection.execute(
                "UPDATE bom SET description = ? WHERE id = 50", (placeholder.encode(),),
            )
    before = source.read_bytes()
    output = source.with_name("new.json")

    assert legacy_bom_export.main([str(source), str(output)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "legacy BOM" in captured.err
    assert placeholder not in captured.err
    assert str(source) not in captured.err
    assert source.read_bytes() == before
    assert set(output.parent.iterdir()) == {source}


def test_file_created_just_before_publication_wins(source, monkeypatch, capsys):
    output = source.with_name("race.json")
    original_publish = legacy_bom_export.atomic_publish_no_replace
    competing_content = b"created by another writer"

    def publish_after_collision(stage, target, *, platform):
        assert json.loads(stage.read_text(encoding="utf-8"))["schema_version"] == 1
        target.write_bytes(competing_content)
        original_publish(stage, target, platform=platform)

    monkeypatch.setattr(legacy_bom_export, "atomic_publish_no_replace", publish_after_collision)

    assert legacy_bom_export.main([str(source), str(output)]) == 2

    assert output.read_bytes() == competing_content
    assert "already exists" in capsys.readouterr().err
    assert set(output.parent.iterdir()) == {source, output}


def test_export_reads_committed_rows_from_wal(source):
    output = source.with_name("wal.json")
    wal = source.with_name(f"{source.name}-wal")
    with closing(sqlite3.connect(source)) as writer:
        assert writer.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        with writer:
            writer.execute("INSERT INTO bom (id, description) VALUES (60, 'Committed in WAL')")
        original_database = source.read_bytes()
        original_wal = wal.read_bytes()

        assert legacy_bom_export.main([str(source), str(output)]) == 0

        last_row = json.loads(output.read_text(encoding="utf-8"))["rows"][-1]
        assert last_row["id"] == 60
        assert last_row["description"] == "Committed in WAL"
        assert source.read_bytes() == original_database
        assert wal.read_bytes() == original_wal


@pytest.mark.parametrize("persistent", [False, True])
def test_export_succeeds_after_publication_if_cleanup_fails(source, persistent, monkeypatch, capsys):
    output = source.with_name("published.json")
    cleanup = legacy_bom_export.tempfile.TemporaryDirectory.cleanup
    scratch_found = []

    def interrupted_cleanup(scratch):
        scratch_found.append(scratch)
        assert [row["id"] for row in json.loads(output.read_text(encoding="utf-8"))["rows"]] == [20, 50]
        if persistent or len(scratch_found) == 1:
            raise PermissionError(scratch.name)
        cleanup(scratch)

    monkeypatch.setattr(legacy_bom_export.tempfile.TemporaryDirectory, "cleanup", interrupted_cleanup)
    try:
        assert legacy_bom_export.main([str(source), str(output)]) == 0

        captured = capsys.readouterr()
        assert captured.out == "Legacy BOM export complete.\n"
        assert len(scratch_found) == 2
        if persistent:
            assert captured.err == "Warning: Could not remove temporary BOM export files.\n"
            assert Path(scratch_found[0].name).is_dir()
        else:
            assert captured.err == ""
            assert set(output.parent.iterdir()) == {source, output}
    finally:
        if scratch_found:
            cleanup(scratch_found[0])
    assert set(output.parent.iterdir()) == {source, output}


@pytest.mark.parametrize(
    ("error", "exit_code", "message"),
    [(OSError, 2, "Could not save the export"), (KeyboardInterrupt, 130, "Legacy BOM export interrupted")],
)
def test_cleanup_error_preserves_failure_before_publication(source, monkeypatch, capsys, error, exit_code, message):
    output = source.with_name("unpublished.json")
    cleanup = legacy_bom_export.tempfile.TemporaryDirectory.cleanup

    def cleanup_then_report_error(scratch):
        cleanup(scratch)
        raise PermissionError(scratch.name)

    def fail_before_publication(_fd):
        raise error

    monkeypatch.setattr(legacy_bom_export.tempfile.TemporaryDirectory, "cleanup", cleanup_then_report_error)
    monkeypatch.setattr(legacy_bom_export.os, "fsync", fail_before_publication)

    assert legacy_bom_export.main([str(source), str(output)]) == exit_code

    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err
    assert str(output.parent) not in captured.err
    assert set(output.parent.iterdir()) == {source}


def test_inaccessible_source_reports_the_source_problem(source, monkeypatch, capsys):
    output = source.with_name("unpublished.json")
    is_file = legacy_bom_export.path_is_file

    def inaccessible(path):
        if path == source:
            raise PermissionError(str(path))
        return is_file(path)

    monkeypatch.setattr(legacy_bom_export, "path_is_file", inaccessible)

    assert legacy_bom_export.main([str(source), str(output)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Check the source path and permissions." in captured.err
    assert str(source) not in captured.err
    assert set(output.parent.iterdir()) == {source}


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="Requires POSIX search permissions to deny access to the staging directory",
)
def test_export_warns_if_destination_folder_becomes_inaccessible(source, monkeypatch, capsys):
    destination = source.with_name("destination")
    destination.mkdir()
    output = destination / "published.json"
    publish = legacy_bom_export.atomic_publish_no_replace
    scratch_found = []

    def publish_then_deny_access(stage, target, *, platform):
        publish(stage, target, platform=platform)
        scratch_found.append(stage.parent)
        destination.chmod(0)

    monkeypatch.setattr(
        legacy_bom_export, "atomic_publish_no_replace", publish_then_deny_access,
    )
    try:
        assert legacy_bom_export.main([str(source), str(output)]) == 0
    finally:
        destination.chmod(0o700)

    captured = capsys.readouterr()
    assert captured.out == "Legacy BOM export complete.\n"
    assert scratch_found[0].is_dir()
    assert captured.err == "Warning: Could not remove temporary BOM export files.\n"
    assert [row["id"] for row in json.loads(output.read_text(encoding="utf-8"))["rows"]] == [20, 50]


@pytest.mark.skipif(os.name != "posix", reason="Requires removal of a process's current directory")
def test_relative_source_with_removed_cwd_reports_source_problem(source):
    vanished_cwd = source.with_name("removed cwd")
    vanished_cwd.mkdir()
    output = source.with_name("unpublished.json")
    checkout = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable, "-B", "-c",
            "import os, sys; from metroliza.app.legacy_bom_export import main; "
            "os.chdir(sys.argv[1]); os.rmdir(sys.argv[1]); raise SystemExit(main(sys.argv[2:]))",
            str(vanished_cwd), f"../{source.name}", str(output),
        ],
        cwd=checkout,
        env={**os.environ, "PYTHONPATH": str(checkout / "src")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "Check the source path and permissions." in result.stderr
    assert str(source.parent) not in result.stderr
    assert set(output.parent.iterdir()) == {source}


def test_source_changed_to_symlink_loop_has_safe_diagnostic(source, monkeypatch, capsys):
    selected = source.with_name("private source name.db")
    try:
        selected.symlink_to(source)
    except (NotImplementedError, OSError):
        pytest.skip("Symbolic link creation is unavailable")
    output = source.with_name("unpublished.json")
    is_file = legacy_bom_export.path_is_file

    def change_source_after_probe(path):
        result = is_file(path)
        if path == selected:
            assert result
            selected.unlink()
            selected.symlink_to(selected.name)
        return result

    monkeypatch.setattr(legacy_bom_export, "path_is_file", change_source_after_probe)

    assert legacy_bom_export.main([str(selected), str(output)]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Check the source path and permissions." in captured.err
    assert str(selected) not in captured.err
    assert set(output.parent.iterdir()) == {source, selected}
