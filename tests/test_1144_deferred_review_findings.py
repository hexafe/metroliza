"""Regressions for the four deferred RC1 review findings in issue #1144."""

import json
import sqlite3

import pytest

from metroliza.parsing.source_inspection import (
    SourceChangedAfterInspectionError,
    SourceInspectionContext,
)
from metroliza.reports import db
from metroliza.reports.import_persist_profile import ImportPersistProfile
from metroliza.reports.report_repository import ReportImportDisposition, ReportRepository
from scripts import qualify_package_identity as qualification
from tests.test_atomic_report_import import _payload


def test_unexpected_qualification_exception_is_redacted_in_table_and_json(tmp_path):
    source = tmp_path / "synthetic-onedir"
    source.mkdir()
    sentinel = "synthetic private exception message"

    def fail_smoke(*_args):
        raise OSError(sentinel)

    context = qualification.Context(
        source=source, work=tmp_path / "work", package=qualification.load_package_module(),
        run_smoke=fail_smoke,
    )
    results = qualification.run_scenarios(context, selected={"supervised_smoke"})
    table = qualification.format_table(results)
    receipt_json = json.dumps(qualification.build_receipt(results, metadata={}))
    outputs = {"table": table, "json": receipt_json}
    assert [name for name, output in outputs.items() if sentinel in output] == []
    assert "error: scenario_failed" in table
    result, = json.loads(receipt_json)["scenarios"]
    assert (result["status"], result["detail"]) == ("error", "scenario_failed")


@pytest.mark.parametrize("selected", [False, True], ids=["unbound-database", "selected-database"])
def test_rejected_first_report_does_not_create_lazy_database(tmp_path, selected):
    source = tmp_path / "source.report"
    source.write_bytes(b"reviewed")
    inspection = SourceInspectionContext.from_path(source)
    digest = inspection.sha256
    source.write_bytes(b"tampered")

    database = tmp_path / "reports.sqlite3"
    binding = db.SQLiteFileBinding.capture(database) if selected else None
    with db.lazy_sqlite_connection_scope(str(database), selected_database=binding) as connection:
        repository = ReportRepository(str(database), connection=connection)
        with pytest.raises(SourceChangedAfterInspectionError):
            repository.import_report_if_absent(
                source_path=source, source_sha256=digest,
                source_digest_verifier=inspection.verified_sha256, **_payload("reviewed"),
            )
        assert not database.exists()

    assert list(tmp_path.iterdir()) == [source]
    source.write_bytes(b"reviewed")
    with db.lazy_sqlite_connection_scope(str(database), selected_database=binding) as connection:
        assert ReportRepository(str(database), connection=connection).import_report_if_absent(
            source_path=source, source_sha256=digest,
            source_digest_verifier=inspection.verified_sha256, **_payload("reviewed"),
        ) is ReportImportDisposition.IMPORTED


def test_receipt_attributes_the_explicit_tail_checkpoint_separately_from_close(tmp_path, monkeypatch):
    database = str(tmp_path / "reports.sqlite3")
    profile = ImportPersistProfile()
    stages_at_close = []
    close = db.close_persist_connection

    def record_stages_at_close(connection):
        stages_at_close.append((profile.calls["checkpoint"], profile.calls["checkpoint_close"]))
        close(connection)

    monkeypatch.setattr(db, "close_persist_connection", record_stages_at_close)
    monkeypatch.setattr(db, "IMPORT_CHECKPOINT_SECONDS", float("inf"))
    with profile.activate(), db.lazy_sqlite_connection_scope(database) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
        connection.commit()
        db.run_transaction_with_retry(
            database, lambda cursor: cursor.execute("INSERT INTO sample VALUES (1)"),
            connection=connection,
        )
        assert profile.calls["checkpoint"] == 0

    assert stages_at_close == [(1, 0)]
    receipt = profile.receipt()
    for stage in ("checkpoint", "checkpoint_close"):
        assert receipt["calls"][stage] == 1
        assert receipt["seconds"][stage] >= 0
    checkpoint, = receipt["passive_checkpoints"]
    assert checkpoint["wal_frames"] == checkpoint["checkpointed_frames"] > 0
    assert receipt["checkpoint_accounting"] == (
        "explicit checkpoints (including tail) are measured in checkpoint, "
        "SQLite close in checkpoint_close, and auto-checkpoints in commit"
    )


@pytest.mark.parametrize("recover", [True, False], ids=["recovers", "exhausts"])
def test_repeated_lazy_open_failures_use_the_transaction_retry_budget(tmp_path, monkeypatch, recover):
    database = str(tmp_path / "reports.sqlite3")
    original_connect = db.connect_sqlite
    open_attempts = []
    events = []

    def connect(*args, **kwargs):
        error = sqlite3.OperationalError(f"unable to open database file: attempt {len(open_attempts) + 1}")
        open_attempts.append(error)
        events.append("open")
        if not recover or len(open_attempts) <= 2:
            raise error
        return original_connect(*args, **kwargs)

    def operation(cursor):
        events.append("operation")
        return cursor.execute("SELECT 1").fetchone()

    monkeypatch.setattr(db, "connect_sqlite", connect)
    monkeypatch.setattr(db.time, "sleep", events.append)
    with db.lazy_sqlite_connection_scope(database) as connection:
        if recover:
            assert db.run_transaction_with_retry(database, operation, connection=connection) == (1,)
        else:
            with pytest.raises(sqlite3.OperationalError) as error:
                db.run_transaction_with_retry(database, operation, connection=connection)
            assert error.value is open_attempts[-1]

    assert events == ["open", 0.05, "open", 0.05, "open"] + (["operation"] if recover else [])
