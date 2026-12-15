from __future__ import annotations

from tests.industrial_approval import approved_file

import json
from types import SimpleNamespace

from metroliza.industrial import industrial_workers
from metroliza.reports.db import sqlite_connection_scope
from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.industrial.industrial_source_config import build_source_profile
from metroliza.industrial.industrial_workers import IndustrialOznakAccessCheckThread, IndustrialOznakSyncThread
from metroliza.industrial.industrial_workflow_state import IndustrialFetchState, IndustrialQueryFilter
from metroliza.industrial.oznak_adapter import OznakAdapterFetchResult, OznakAdapterStatus


def _capture_signal(signal, values: list[object]) -> None:
    if hasattr(signal, "connect"):
        signal.connect(values.append)
    else:
        signal.emit = values.append


def test_access_check_thread_uses_bounded_fetch_without_local_repository(monkeypatch, tmp_path):
    profile = build_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        host="mes.example.invalid",
        port=1433,
        database_name="plantdb",
        source_object_name="events",
        allowed_columns=("event_id", "reference"),
        default_pagination_column="event_id",
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=({"source_primary_key": "ROW-1", "raw_record": {"event_id": "ROW-1"}},),
        row_count=1,
        implemented=True,
        diagnostics={"stage": "mapped"},
    )
    fetch_kwargs = {}

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(
        industrial_workers,
        "create_oznak_cancellation_token",
        lambda: SimpleNamespace(cancel=lambda: None),
    )

    def fake_fetch(*args, **kwargs):
        fetch_kwargs.update(kwargs)
        return result

    monkeypatch.setattr(industrial_workers, "fetch_oznak_records_for_source_profile", fake_fetch)
    monkeypatch.setattr(
        industrial_workers,
        "IndustrialDataRepository",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("repository must not be created")),
    )

    thread = IndustrialOznakAccessCheckThread(
        config_path=approved_file(tmp_path, profile),
        profile=profile,
        username="operator",
        password="secret-password",
        timeout_seconds=30,
    )
    emitted = []
    _capture_signal(thread.result_ready, emitted)

    thread.run()

    assert emitted
    assert emitted[0]["test_only"] is True
    assert emitted[0]["access_check_method"] == "bounded_fetch"
    assert emitted[0]["status"] == "succeeded"
    assert emitted[0]["row_count"] == 1
    assert emitted[0]["upsert_summary"] == {}
    assert emitted[0]["link_summary"] is None
    assert fetch_kwargs["limit"] == 1
    assert fetch_kwargs["reference_filter_column"] is None
    assert fetch_kwargs["reference_values"] == ()


def test_access_check_thread_forwards_explicit_reference_filter(monkeypatch, tmp_path):
    profile = build_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        host="mes.example.invalid",
        port=1433,
        database_name="plantdb",
        source_object_name="events",
        allowed_columns=("event_id", "serial_number"),
        default_pagination_column="event_id",
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=({"source_primary_key": "ROW-1", "raw_record": {"event_id": "ROW-1"}},),
        row_count=1,
        implemented=True,
        diagnostics={"stage": "mapped"},
    )
    fetch_kwargs = {}

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)

    def fake_fetch(*args, **kwargs):
        fetch_kwargs.update(kwargs)
        return result

    monkeypatch.setattr(industrial_workers, "fetch_oznak_records_for_source_profile", fake_fetch)

    thread = IndustrialOznakAccessCheckThread(
        config_path=approved_file(tmp_path, profile),
        profile=profile,
        username="operator",
        password="secret-password",
        timeout_seconds=30,
        reference_filter_column="serial_number",
        reference_values=("SN-1",),
    )
    emitted = []
    _capture_signal(thread.result_ready, emitted)

    thread.run()

    assert emitted[0]["status"] == "succeeded"
    assert fetch_kwargs["reference_filter_column"] == "serial_number"
    assert fetch_kwargs["reference_values"] == ("SN-1",)


def test_access_check_thread_redacts_failed_error(monkeypatch, tmp_path):
    profile = build_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        host="mes.example.invalid",
        port=1433,
        database_name="plantdb",
        source_object_name="events",
        default_pagination_column="event_id",
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=(),
        row_count=0,
        implemented=True,
        diagnostics={"stage": "fetch_call"},
        error="database rejected password=super-secret",
    )

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(
        industrial_workers,
        "fetch_oznak_records_for_source_profile",
        lambda *args, **kwargs: result,
    )

    thread = IndustrialOznakAccessCheckThread(
        config_path=approved_file(tmp_path, profile),
        profile=profile,
        username="operator",
        password="secret-password",
        timeout_seconds=30,
    )
    emitted = []
    _capture_signal(thread.result_ready, emitted)

    thread.run()

    assert emitted[0]["status"] == "failed"
    assert emitted[0]["error"] == "database rejected password=<redacted>"


def test_sync_thread_deduplicates_reference_query_filter_before_fetch_and_metadata(
    monkeypatch,
    tmp_path,
):
    db_path = str(tmp_path / "industrial.db")
    repository = IndustrialDataRepository(db_path)
    profile = repository.upsert_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="events",
        host="mes.example.invalid", port=1433, database_name="plantdb",
        allowed_columns=("event_id", "reference", "station"),
        default_pagination_column="event_id",
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=(
            {
                "source_primary_key": "ROW-1",
                "reference": "REF-1",
                "station": "S1",
                "raw_record": {"event_id": "ROW-1", "reference": "REF-1", "station": "S1"},
            },
        ),
        row_count=1,
        implemented=True,
        diagnostics={"stage": "mapped"},
    )
    fetch_kwargs = {}

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(
        industrial_workers,
        "materialize_industrial_report_links",
        lambda _db: SimpleNamespace(accepted_links=0, ambiguous_reports=0, unmatched_reports=0),
    )

    def fake_fetch(*args, **kwargs):
        fetch_kwargs.update(kwargs)
        return result

    monkeypatch.setattr(industrial_workers, "fetch_oznak_records_for_source_profile", fake_fetch)
    thread = IndustrialOznakSyncThread(
        config_path=approved_file(tmp_path, profile),
        db_file=db_path,
        profile=profile,
        username="operator",
        password="secret-password",
        limit=50,
        timeout_seconds=30,
        reference_filter_column="reference",
        reference_values=("REF-1",),
        test_only=False,
        fetch_state=IndustrialFetchState(
            filters=(
                IndustrialQueryFilter("reference", "IN", ("REF-1",)),
                IndustrialQueryFilter("station", "=", ("S1",)),
            ),
            limit_rows=50,
        ),
    )
    emitted = []
    _capture_signal(thread.result_ready, emitted)

    thread.run()

    assert emitted[0]["status"] == "succeeded"
    assert emitted[0]["upsert_summary"]["processed"] == 1
    assert emitted[0]["cache_summary"]["records"] == 1
    assert emitted[0]["cache_summary"]["sync_runs"] == 1
    assert fetch_kwargs["query_filters"] == (IndustrialQueryFilter("station", "=", ("S1",)),)
    with sqlite_connection_scope(db_path) as conn:
        filters_json = conn.execute("SELECT filters_json FROM industrial_sync_runs").fetchone()[0]
    filters_payload = json.loads(filters_json)
    assert filters_payload["query_filters"] == [
        {"column": "station", "operator": "=", "value_count": 1}
    ]
    assert filters_payload["deduplicated_reference_query_filter_count"] == 1


def test_sync_thread_fetches_sql_rows_and_records_only_sql_metadata(monkeypatch, tmp_path):
    db_path = str(tmp_path / "industrial.db")
    repository = IndustrialDataRepository(db_path)
    profile = repository.upsert_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="events",
        host="mes.example.invalid",
        port=1433,
        database_name="plantdb",
        allowed_columns=("event_id", "reference"),
    )
    status = OznakAdapterStatus(available=True, version="0.2.0rc2", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=(
            {
                "source_primary_key": "ROW-SQL-1",
                "reference": "REF-SQL-1",
                "station": "S1",
                "raw_record": {"event_id": "ROW-SQL-1", "reference": "REF-SQL-1", "station": "S1"},
            },
        ),
        row_count=1,
        implemented=True,
        diagnostics={"stage": "mapped", "fetch_mode": "sql", "sql_hash": "abc123"},
    )
    fetch_kwargs = {}

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(
        industrial_workers,
        "materialize_industrial_report_links",
        lambda _db: SimpleNamespace(accepted_links=0, ambiguous_reports=0, unmatched_reports=0),
    )

    def fake_fetch_sql(*args, **kwargs):
        fetch_kwargs.update(kwargs)
        return result

    monkeypatch.setattr(industrial_workers, "fetch_oznak_records_for_source_sql", fake_fetch_sql)
    thread = IndustrialOznakSyncThread(
        config_path=approved_file(tmp_path, profile),
        db_file=db_path,
        profile=profile,
        username="operator",
        password="secret-password",
        limit=50,
        timeout_seconds=30,
        reference_filter_column=None,
        reference_values=(),
        test_only=False,
        fetch_state=IndustrialFetchState.from_sql(
            "SELECT event_id, reference, station FROM events WHERE token = 'raw-sql-secret'",
            limit_rows=50,
            sql_preview_limit=5,
            sql_recipe_path="/tmp/sql_recipes/line.sql",
        ),
    )
    emitted = []
    _capture_signal(thread.result_ready, emitted)

    thread.run()

    assert emitted[0]["status"] == "succeeded"
    assert emitted[0]["upsert_summary"]["processed"] == 1
    assert (
        fetch_kwargs["sql_text"]
        == "SELECT event_id, reference, station FROM events WHERE token = 'raw-sql-secret'"
    )
    assert fetch_kwargs["limit"] == 50
    assert fetch_kwargs["mode"] == "fetch"
    with sqlite_connection_scope(db_path) as conn:
        filters_json = conn.execute("SELECT filters_json FROM industrial_sync_runs").fetchone()[0]
        diagnostics_json = conn.execute(
            "SELECT diagnostics_json FROM industrial_sync_runs"
        ).fetchone()[0]
        station_value = conn.execute(
            """
            SELECT station
            FROM industrial_records
            WHERE source_record_key = 'ROW-SQL-1'
            """
        ).fetchone()[0]
    filters_payload = json.loads(filters_json)
    assert filters_payload["mode"] == "sql"
    assert filters_payload["sql_recipe"] == "line.sql"
    assert filters_payload["sql_preview_limit"] == 5
    assert filters_payload["sql_hash"]
    assert "SELECT" not in filters_json
    assert "raw-sql-secret" not in filters_json
    diagnostics_payload = json.loads(diagnostics_json)
    assert diagnostics_payload["sql_hash"] == "abc123"
    assert diagnostics_payload["query_summary"] == "raw SQL fetch on assembly_mes (mssql, limit 50)"
    assert "SELECT" not in diagnostics_json
    assert "raw-sql-secret" not in diagnostics_json
    assert station_value == "S1"


def test_sync_thread_promotes_streamed_batches_only_after_fetch_completes(monkeypatch, tmp_path):
    db_path = str(tmp_path / "industrial-streamed.db")
    repository = IndustrialDataRepository(db_path)
    profile = repository.upsert_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="events",
        host="mes.example.invalid", port=1433, database_name="plantdb",
        allowed_columns=("event_id", "reference"),
    )
    status = OznakAdapterStatus(available=True, version="0.2.0", fetch_available=True)
    visibility_during_fetch = {}

    def fake_fetch(*_args, **kwargs):
        kwargs["record_batch_callback"](
            (
                {"source_primary_key": "ROW-1", "reference": "REF-1"},
                {"source_primary_key": "ROW-2", "reference": "REF-2"},
            )
        )
        with sqlite_connection_scope(db_path) as connection:
            visibility_during_fetch["records"] = connection.execute(
                "SELECT COUNT(*) FROM industrial_records"
            ).fetchone()[0]
            visibility_during_fetch["staging"] = connection.execute(
                "SELECT COUNT(*) FROM industrial_sync_staging_records"
            ).fetchone()[0]
        return OznakAdapterFetchResult(
            status=status,
            records=(),
            row_count=2,
            implemented=True,
            diagnostics={"stage": "mapped", "streamed_to_callback": True},
        )

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(industrial_workers, "fetch_oznak_records_for_source_profile", fake_fetch)
    thread = IndustrialOznakSyncThread(
        config_path=approved_file(tmp_path, profile),
        db_file=db_path,
        profile=profile,
        username="operator",
        password="secret-password",
        limit=50,
        timeout_seconds=30,
        reference_filter_column="reference",
        reference_values=("REF-1",),
        test_only=False,
    )
    emitted = []
    _capture_signal(thread.result_ready, emitted)

    thread.run()

    assert visibility_during_fetch == {"records": 0, "staging": 2}
    assert emitted[0]["status"] == "succeeded"
    assert emitted[0]["upsert_summary"]["inserted"] == 2
    with sqlite_connection_scope(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM industrial_records").fetchone()[0] == 2
        assert connection.execute(
            "SELECT COUNT(*) FROM industrial_sync_staging_records"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT status FROM industrial_sync_runs"
        ).fetchone()[0] == "succeeded"


def test_streamed_sync_reports_post_persist_link_failure_as_persisted_warning(
    monkeypatch,
    tmp_path,
):
    db_path = str(tmp_path / "industrial-streamed-warning.db")
    repository = IndustrialDataRepository(db_path)
    profile = repository.upsert_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="events",
        host="mes.example.invalid", port=1433, database_name="plantdb",
        allowed_columns=("event_id", "reference"),
    )
    status = OznakAdapterStatus(available=True, version="0.2.0", fetch_available=True)

    def fake_fetch(*_args, **kwargs):
        kwargs["record_batch_callback"](
            ({"source_primary_key": "ROW-1", "reference": "REF-1"},)
        )
        return OznakAdapterFetchResult(
            status=status,
            records=(),
            row_count=1,
            implemented=True,
            diagnostics={"stage": "mapped", "streamed_to_callback": True},
        )

    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(industrial_workers, "fetch_oznak_records_for_source_profile", fake_fetch)
    monkeypatch.setattr(
        industrial_workers,
        "materialize_industrial_report_links",
        lambda _db: (_ for _ in ()).throw(RuntimeError("link password=raw-secret")),
    )
    thread = IndustrialOznakSyncThread(
        config_path=approved_file(tmp_path, profile),
        db_file=db_path,
        profile=profile,
        username="operator",
        password="secret-password",
        limit=50,
        timeout_seconds=30,
        reference_filter_column="reference",
        reference_values=("REF-1",),
        test_only=False,
        report_db_file=db_path,
    )
    results = []
    errors = []
    _capture_signal(thread.result_ready, results)
    _capture_signal(thread.error_occurred, errors)

    thread.run()

    assert errors == []
    assert results[0]["status"] == "completed_with_warnings"
    assert results[0]["error"] == "Industrial report-link refresh failed: link password=<redacted>"
    with sqlite_connection_scope(db_path) as connection:
        run = connection.execute(
            "SELECT status, error_summary FROM industrial_sync_runs"
        ).fetchone()
        record_count = connection.execute("SELECT COUNT(*) FROM industrial_records").fetchone()[0]
    assert run == (
        "completed_with_warnings",
        "Industrial report-link refresh failed: link password=<redacted>",
    )
    assert record_count == 1
