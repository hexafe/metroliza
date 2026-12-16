"""Offline acceptance checks for the cache-first production workflow."""

from contextlib import closing
from dataclasses import replace
import sqlite3
from types import SimpleNamespace

import pytest
import yaml

from metroliza.industrial import industrial_source_config as config, oznak_adapter as adapter
from metroliza.industrial.industrial_cache_target import (
    cleanup_temporary_industrial_cache, create_temporary_industrial_cache_target,
    persist_temporary_industrial_cache,
)
from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.industrial.industrial_tabular_bridge import load_industrial_cache_tabular_result
from metroliza.shared.typed_filter import FilterPreview, load_typed_filter
from metroliza.tabular.tabular_analytics_service import materialize_tabular_dataframe
from metroliza.tabular.tabular_typed_filter import (
    _compile_tabular_typed_filter, _field_bindings, prepare_tabular_typed_filter,
    supports_tabular_typed_filter,
)
from metroliza.ui.industrial_data_dialog import IndustrialDataDialog
from metroliza.ui.industrial_sync_dialog import IndustrialSyncDialog
from tests.typed_filter_conformance import GROUPED_CASE, OPERATOR_CASES, ROWS, condition, document


def profile(**options):
    return config.build_source_profile(
        profile_key="line", profile_name="Line", source_db_alias="line", database_type="mysql",
        host="line.example.invalid", port=3306, database_name="factory", source_object_name="events",
        allowed_columns=("id", "reference", "station"), **options,
    )


def test_disabled_profile_round_trips_and_cannot_check_access(tmp_path, qapplication_session):
    path = tmp_path / "sources.yaml"
    config.upsert_source_profile_in_config(path, profile(is_enabled=False))
    loaded, = config.load_source_profiles_from_config(path)
    assert not loaded.is_enabled
    dialog = IndustrialSyncDialog(db_file=None, config_path=path, access_only=True)
    try:
        assert dialog.profile_combo.count() == 0
    finally:
        dialog.close()


@pytest.mark.parametrize("key,value", [("reviewed", False), ("enabled", False), ("is_enabled", False)])
def test_withdrawn_approval_survives_import(tmp_path, key, value):
    path = tmp_path / "sources.yaml"
    entry = config.source_profile_to_config_entry(profile())
    path.write_text(yaml.safe_dump({"databases": {"line": {**entry, key: value}}}))
    repository = IndustrialDataRepository(str(tmp_path / "local.db"))
    config.upsert_source_profile_to_repository(repository, profile())
    config.import_source_profiles_to_repository(path, repository)
    assert repository.list_source_profiles() == []
    path.write_text(yaml.safe_dump({"databases": {"line": {**entry, key: "false"}}}))
    with pytest.raises(config.IndustrialSourceConfigError):
        config.load_source_profiles_from_config(path)


@pytest.mark.parametrize("extra", [{"username": "synthetic"}, {"settings": {"login": "synthetic"}},
                                   {"host": "mysql://fake:synthetic@line.example.invalid"}])
def test_config_refuses_to_republish_other_credentials(tmp_path, extra):
    path = tmp_path / "sources.yaml"
    entry = config.source_profile_to_config_entry(profile())
    path.write_text(yaml.safe_dump({"databases": {"other": {**entry, **extra}}}))
    before = path.read_bytes()
    with pytest.raises(config.IndustrialSourceConfigError) as error:
        config.upsert_source_profile_in_config(path, profile())
    assert "synthetic" not in str(error.value)
    assert path.read_bytes() == before


def connector(fetch, **overrides):
    options = dict(DatabaseProfile=SimpleNamespace, FetchRequest=SimpleNamespace, FetchResult=object,
                   MappingCredentialProvider=dict, QueryFilter=SimpleNamespace, RawSqlRequest=SimpleNamespace,
                   fetch_records=fetch, fetch_raw_sql_records=fetch)
    return lambda name: SimpleNamespace(**{**options, **overrides})


def read(source, fetch, *, sql=False, imports=None, **options):
    function = adapter.fetch_oznak_records_for_source_sql if sql else adapter.fetch_oznak_records_for_source_profile
    return function(source, username="fake_reader", password="fake_password", import_module=imports or connector(fetch),
                    **({"sql_text": "SELECT id FROM events"} if sql else {}), **options)


@pytest.mark.parametrize("sql", [False, True])
@pytest.mark.parametrize("reason", ["disabled", "cancelled", "timeout", "unsupported"])
def test_preflight_stops_before_connector_execution(sql, reason):
    calls = []
    def fetch(request, **kwargs):
        calls.append(request)
        return SimpleNamespace(data=[])

    def cancelled():
        raise RuntimeError("cancelled")

    source = profile(is_enabled=reason != "disabled")
    if reason == "unsupported":
        source = replace(source, database_type="unknown")
    result = read(source, fetch, sql=sql, limit=2, timeout_seconds=0 if reason == "timeout" else 10,
                  cancellation_token=SimpleNamespace(raise_if_cancelled=cancelled) if reason == "cancelled" else None)
    assert not calls
    assert result.error and not result.records


@pytest.mark.parametrize("sql", [False, True])
def test_connector_must_support_requested_limit(sql):
    calls = []
    def fetch(request, **kwargs):
        calls.append(request)
        return SimpleNamespace(data=[])

    def old_request(profiles=None, profile=None, sql=None):
        return SimpleNamespace()

    result = read(profile(), fetch, sql=sql, limit=1, imports=connector(
        fetch, FetchRequest=old_request, RawSqlRequest=old_request,
    ))
    assert not calls
    assert "limit" in result.error.lower()


def test_malformed_filter_never_disappears_into_a_broader_read():
    with pytest.raises(ValueError, match="filter"):
        adapter.deduplicate_reference_query_filters([object()], reference_filter_column=None, reference_values=())


@pytest.mark.parametrize("stream", [False, True])
def test_sql_connector_cannot_overrun_preview_or_staging_budget(stream):
    saved = []
    def fetch(request, **kwargs):
        rows = ({"id": 1}, {"id": 2})
        if stream:
            for row in rows:
                kwargs["record_batch_callback"]((row,))
        return SimpleNamespace(data=rows, row_count=2, streamed_to_callback=stream)

    result = read(profile(), fetch, sql=True, limit=1, record_batch_callback=saved.extend if stream else None)
    assert len(saved) <= 1 and len(result.records) <= 1 and result.row_count <= 1
    assert result.error or result.diagnostics.get("completed_with_warnings")


@pytest.mark.parametrize("sql", [False, True])
def test_bare_session_secrets_never_reach_diagnostics(sql):
    def fetch(request, **kwargs):
        raise RuntimeError("Denied fake_reader with fake_password")
    result = read(profile(), fetch, sql=sql, limit=2)
    assert result.error and "fake_reader" not in result.error and "fake_password" not in result.error


def _start_signal_batch(tmp_path, monkeypatch, *sources):
    from metroliza.industrial.industrial_workers import IndustrialOznakSyncThread

    path = tmp_path / "sources.yaml"
    repo = IndustrialDataRepository(str(tmp_path / "cache.db"))
    profiles = [replace(profile(), profile_name=name, profile_key=key, source_db_alias=key)
                for name, key in sources]
    config.save_source_profiles_to_config(path, profiles)
    config.import_source_profiles_to_repository(path, repo)
    started = []
    # Keep real Qt signal wiring, but schedule no external work.
    monkeypatch.setattr(IndustrialOznakSyncThread, "start", lambda thread: started.append(thread))
    dialog = IndustrialSyncDialog(db_file=repo.database, config_path=path, report_db_file=None)
    dialog.username_edit.setText("fake_reader")
    dialog.password_edit.setText("fake_password")
    dialog.batch_use_current_credentials_checkbox.setChecked(True)
    dialog.select_all_sources()
    dialog.sync_now()
    assert len(started) == 1
    return dialog, started


def _emit_saved(worker, count, status="succeeded"):
    worker.result_ready.emit(dict(status=status, test_only=False, row_count=9, upsert_summary={"processed": count}))
    worker.finished.emit()


def test_batch_shows_each_commit_including_failures_and_warnings(tmp_path, qapplication_session, monkeypatch):
    dialog, started = _start_signal_batch(
        tmp_path, monkeypatch, ("First", "First"), ("Second", "Second"), ("Third", "Third"),
    )
    try:
        _emit_saved(started[0], 3)
        _emit_saved(started[1], 4, "completed_with_warnings")
        started[2].error_occurred.emit("password=synthetic")
        started[2].finished.emit()
        assert "7 row(s) saved" in dialog.status_label.text()
        text = dialog.batch_details.toPlainText()
        assert "First · succeeded · 3" in text
        assert "Second · completed with warnings · 4" in text
        assert "Third · failed · 0" in text
        assert "synthetic" not in text
    finally:
        dialog.close()


def test_industrial_only_target_stays_link_free_after_save_and_analysis(tmp_path):
    target = create_temporary_industrial_cache_target()
    try:
        repo = IndustrialDataRepository(target.cache_db_file)
        source = config.upsert_source_profile_to_repository(repo, profile())
        repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line",
                                                rows=[{"record_key": "one", "metric": 1}])
        durable = persist_temporary_industrial_cache(target, tmp_path / "saved.sqlite")
    finally:
        cleanup_temporary_industrial_cache(target)
    loaded = load_industrial_cache_tabular_result(durable.cache_db_file)
    try:
        assert loaded.row_count == 1
        assert loaded.csv_config["cache_summary"]["link_candidates"] == 0
    finally:
        loaded.sqlite_store.cleanup()
    with closing(sqlite3.connect(durable.cache_db_file)) as connection:
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not tables.intersection({"parsed_reports", "industrial_join_rules", "industrial_link_candidates"})


def test_freshness_uses_real_utc_order_and_excludes_invalid_dates(tmp_path):
    repo = IndustrialDataRepository(str(tmp_path / "cache.db"))
    source = config.upsert_source_profile_to_repository(repo, profile())
    repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line", rows=[
        {"record_key": i, "process_timestamp": ts}
        for i, ts in enumerate(("2026-03-16T00:00:00+05:00", "2026-03-15T23:00:00Z", "unknown"))
    ])
    scope = IndustrialDataDialog._cached_scope_by_profile(repo)
    assert scope[source.id][2] == scope[None][2] == "2026-03-15T23:00:00.000000Z"
    assert scope[None][3] and scope[None][3] != scope[None][2]


@pytest.fixture(scope="module")
def canonical_cache(tmp_path_factory):
    repo = IndustrialDataRepository(str(tmp_path_factory.mktemp("industrial") / "cache.db"))
    source = config.upsert_source_profile_to_repository(repo, profile())
    repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line", rows=[
        {"record_key": i, "n": n, "process_timestamp": d, "label": label} for i, n, d, label in ROWS
    ])
    loaded = load_industrial_cache_tabular_result(repo.database)
    try:
        yield loaded
    finally:
        loaded.sqlite_store.cleanup()


@pytest.mark.parametrize("rule,expected", [
    pytest.param(document(condition(field, kind, op, *values)), expected, id=f"{field}-{op}")
    for field, kind, op, values, expected in OPERATOR_CASES
] + [pytest.param(*GROUPED_CASE, id="nested")])
def test_industrial_cache_matches_931_preview_and_execution(canonical_cache, rule, expected):
    loaded = canonical_cache
    assert supports_tabular_typed_filter(loaded)
    bindings = {item.field_id: (item, column) for item, column in _field_bindings(loaded)}
    remap = {column: item.field_id for item, column in bindings.values()}
    remap["d"] = remap["process_datetime"]
    expression = load_typed_filter(rule, (item for item, _ in bindings.values()), remap=remap)
    scope = _compile_tabular_typed_filter(loaded, bindings, expression, text="")
    assert scope.preview() == FilterPreview(len(expected), tuple(expected))
    frame = materialize_tabular_dataframe(loaded, typed_scope=scope, required_columns=("source_row_number",))
    assert tuple(frame.dataframe["source_row_number"]) == tuple(expected)


def test_scoped_cache_filters_and_group_previews_beyond_preview_window(tmp_path):
    repo = IndustrialDataRepository(str(tmp_path / "scale.db"))
    source = config.upsert_source_profile_to_repository(repo, profile())
    for start in range(0, 20000, 1000):
        repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line", rows=(
            {"record_key": i, "station": f"S{i % 4}", "torque": i} for i in range(start, start + 1000)
        ))
    loaded = load_industrial_cache_tabular_result(repo.database, source_profile_ids=[source.id])
    try:
        assert len(loaded.dataframe) < loaded.row_count == 20000
        assert loaded.sqlite_store.preview_group_rows(("station",), limit=4)[0][0]["row_count"] == 5000
        scope = prepare_tabular_typed_filter(loaded, 'torque >= 19995')
        assert scope.preview() == FilterPreview(5, tuple(range(19996, 20001)))
        result = materialize_tabular_dataframe(loaded, typed_scope=scope, required_columns=("station",))
        assert list(result.dataframe["station"]) == ["S3", "S0", "S1", "S2", "S3"]
    finally:
        loaded.sqlite_store.cleanup()


def test_unreviewed_or_edited_yaml_needs_explicit_reapproval(tmp_path):
    path = tmp_path / "sources.yaml"
    entry = config.source_profile_to_config_entry(profile())
    path.write_text(yaml.safe_dump({"databases": {"line": entry}}))
    assert not config.load_source_profiles_from_config(path)[0].is_enabled
    config.upsert_source_profile_in_config(path, profile())
    assert config.load_source_profiles_from_config(path)[0].is_enabled
    path.write_text(path.read_text().replace("line.example.invalid", "new.example.invalid"))
    assert not config.load_source_profiles_from_config(path)[0].is_enabled
    config.upsert_source_profile_in_config(path, replace(profile(), profile_key="other", source_db_alias="other"))
    by_key = {p.profile_key: p.is_enabled for p in config.load_source_profiles_from_config(path)}
    assert by_key == {"line": False, "other": True}


@pytest.mark.parametrize("reason", ["revoked", "changed", "cancelled"])
def test_worker_rechecks_saved_approval_before_live_call(tmp_path, monkeypatch, reason):
    from metroliza.industrial import industrial_workers as workers

    repo = IndustrialDataRepository(str(tmp_path / "cache.db"))
    source = config.upsert_source_profile_to_repository(repo, profile())
    path = tmp_path / "sources.yaml"
    config.upsert_source_profile_in_config(path, source)
    worker = workers.IndustrialOznakSyncThread(
        config_path=path, db_file=repo.database, profile=source, username="fake_reader", password="fake_password",
        limit=2, timeout_seconds=30, reference_filter_column=None, reference_values=(), test_only=False,
    )
    if reason == "cancelled":
        worker.cancel()
    else:
        replacement = replace(source, is_enabled=False) if reason == "revoked" else replace(source, host="new.invalid")
        config.upsert_source_profile_to_repository(repo, replacement)
    calls = []
    status = adapter.OznakAdapterStatus(available=True)
    monkeypatch.setattr(workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(workers, "create_oznak_cancellation_token", lambda: None)
    def fetch(*args, **kwargs):
        calls.append(True)
        return adapter.OznakAdapterFetchResult(status=status, implemented=True)
    monkeypatch.setattr(workers, "fetch_oznak_records_for_source_profile", fetch)
    worker.run()
    assert not calls
    assert repo.summarize_counts().records == 0


def test_deadline_stops_further_reference_batches(monkeypatch):
    clock = [0]
    calls = []
    monkeypatch.setattr(adapter, "perf_counter", lambda: clock[0])
    def fetch(request, **kwargs):
        calls.append(request)
        clock[0] += 2
        return SimpleNamespace(data=[{"id": 1}])
    result = read(profile(), fetch, timeout_seconds=1, limit=2, reference_batch_size=1, reference_values=("A", "B"))
    assert len(calls) == 1
    assert result.error and not result.records


def test_unsupported_guided_column_rejected_before_fetch():
    calls = []
    def fetch(request, **kwargs):
        calls.append(request)
        return SimpleNamespace(data=[])
    result = read(profile(), fetch, limit=2, query_filters=[{"column": "private", "operator": "=", "value": "a"}])
    assert not calls
    assert "column" in result.error.lower()


def test_cache_presentation_offers_shared_group_rule(canonical_cache, qapplication_session):
    from metroliza.ui.industrial_analytics_dialog import IndustrialAnalyticsDialog
    dialog = IndustrialAnalyticsDialog(
        db_file=canonical_cache.source_file, input_file=canonical_cache.source_file, source_kind="tabular_file",
        tabular_load_result=canonical_cache, presentation_mode="industrial_cache",
    )
    try:
        assert not dialog.group_field_combo.isHidden()
        index = dialog.group_field_combo.findData("label")
        assert index >= 0
        dialog.group_field_combo.setCurrentIndex(index)
        assert dialog._aggregation_state().group_fields == ("label",)
    finally:
        dialog.tabular_load_result = None
        dialog.close()


def test_dashboard_dates_describe_selected_rows_not_generation(tmp_path):
    from metroliza.industrial.industrial_analytics_state import ProductionAggregationState
    from metroliza.industrial.industrial_analytics_workflow import run_tabular_file_analytics

    repo = IndustrialDataRepository(str(tmp_path / "source.sqlite"))
    source = config.upsert_source_profile_to_repository(repo, profile())
    repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line", rows=[
        {"record_key": i, "station": "A" if i <= 4 else "B", "line": f"L{i % 2}", "torque": i,
         "process_timestamp": f"2026-03-0{i}T08:00:00Z", "password": "dummy_secret"}
        for i in range(1, 7)
    ])
    loaded = load_industrial_cache_tabular_result(repo.database)
    output = tmp_path / "result.html"
    try:
        scope = prepare_tabular_typed_filter(loaded, 'station = "A"')
        result = run_tabular_file_analytics(
            input_file=repo.database, output_dashboard_file=str(output), tabular_load_result=loaded,
            tabular_typed_filter=scope, aggregation_state=ProductionAggregationState(group_fields=("line",)),
        )
        assert result.row_count == 4
        html = output.read_text(encoding="utf-8")
        assert "dummy_secret" not in html
        assert "Data through (UTC): 2026-03-04" in html
        assert "Data through (UTC): 2026-03-06" not in html
    finally:
        loaded.sqlite_store.cleanup()


def test_source_contract_does_not_translate_typed_rules_to_database_collation():
    calls = []
    def fetch(request, **kwargs):
        calls.append(request)
        return SimpleNamespace(data=[])
    for field, kind, op, values, _expected in OPERATOR_CASES:
        rule = document(condition(field, kind, op, *values))
        result = read(profile(), fetch, limit=1, query_filters=[rule])
        assert result.error and "CSV Summary" in result.error
    assert not calls


def test_previously_approved_config_cannot_reenable_cache_after_veto(tmp_path, qapplication_session):
    path = tmp_path / "sources.yaml"
    repo = IndustrialDataRepository(str(tmp_path / "cache.db"))
    config.upsert_source_profile_in_config(path, profile())
    config.import_source_profiles_to_repository(path, repo)
    config.upsert_source_profile_in_config(path, profile(is_enabled=False))
    dialog = IndustrialSyncDialog(db_file=repo.database, config_path=path)
    try:
        assert dialog.profile_combo.count() == 0
    finally:
        dialog.close()


@pytest.mark.parametrize("operation", ["access", "sync", "export"])
@pytest.mark.parametrize("change", ["disabled", "removed", "widened"])
def test_worker_rechecks_file_approval_at_dispatch(tmp_path, monkeypatch, operation, change):
    from metroliza.industrial import industrial_workers as workers

    path = tmp_path / "source.yaml"
    config.upsert_source_profile_in_config(path, profile())
    repo = IndustrialDataRepository(str(tmp_path / "cache.db"))
    source = config.upsert_source_profile_to_repository(repo, profile())
    if change == "disabled":
        config.upsert_source_profile_in_config(path, profile(is_enabled=False))
    elif change == "removed":
        path.unlink()
    else:
        source = replace(source, allowed_columns=(*source.allowed_columns, "private"))
    credentials = dict(config_path=path, profile=source, username="fake_reader", password="fake_password", timeout_seconds=30)
    if operation == "access":
        worker = workers.IndustrialOznakAccessCheckThread(**credentials)
    elif operation == "sync":
        worker = workers.IndustrialOznakSyncThread(
            **credentials, db_file=repo.database, limit=1, reference_filter_column=None,
            reference_values=(), test_only=False,
        )
    else:
        worker = workers.IndustrialLiveExportThread(
            **credentials, limit=1, output_file=str(tmp_path / "book.xlsx"),
            filter_state=workers.IndustrialFilterState(), grouping_state=workers.IndustrialGroupingState(),
            include_charts=False,
        )
    calls = []
    status = adapter.OznakAdapterStatus(available=True)
    monkeypatch.setattr(workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(workers, "create_oznak_cancellation_token", lambda: None)

    def fetch(*args, **kwargs):
        calls.append(True)
        return adapter.OznakAdapterFetchResult(status=status, implemented=True)

    monkeypatch.setattr(workers, "fetch_oznak_records_for_source_profile", fetch)
    monkeypatch.setattr(workers, "export_live_industrial_workbook", fetch)
    errors = []
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not calls
    assert errors and "approval" in errors[0].lower()


def test_unreported_batch_result_is_neither_failure_nor_zero_saved(tmp_path, qapplication_session, monkeypatch):
    dialog, started = _start_signal_batch(tmp_path, monkeypatch, ("First", "First"), ("Line", "line"))
    try:
        _emit_saved(started[0], 3)
        started[1].finished.emit()
        assert "First · succeeded · 3" in dialog.batch_details.toPlainText()
        assert "Line (line) · unknown · saved rows unknown" in dialog.batch_details.toPlainText()
        assert "unknown" in dialog.status_label.text()
        assert "failed" not in dialog.status_label.text()
    finally:
        dialog.close()


@pytest.mark.parametrize("endpoint", ["mysql://user:fake_password@db", "db;UID=user;PWD=fake_password"])
def test_profile_mapping_never_exports_embedded_credentials(endpoint):
    with pytest.raises(config.IndustrialSourceConfigError) as error:
        config.source_profile_to_config_entry(replace(profile(), host=endpoint))
    assert "fake_password" not in str(error.value)


def test_stopped_batch_keeps_source_identity_for_queued_result(tmp_path, qapplication_session, monkeypatch):
    dialog, started = _start_signal_batch(tmp_path, monkeypatch, ("Line", "line"), ("Line", "two"))
    try:
        dialog.cancel_sync()
        _emit_saved(started[0], 3)
        assert len(started) == 1
        assert "Line (line) · succeeded · 3" in dialog.batch_details.toPlainText()
        assert "Line (two) · not run" in dialog.batch_details.toPlainText()
    finally:
        dialog.close()
