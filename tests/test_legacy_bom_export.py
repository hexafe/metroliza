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
