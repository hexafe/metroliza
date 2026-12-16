"""Regression cases for the #940 independent review, with synthetic sources only."""

from contextlib import closing
from dataclasses import replace
import sqlite3
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

from metroliza.industrial import industrial_analytics_workflow as workflow, industrial_workers as workers
from metroliza.industrial import industrial_source_config as config, oznak_adapter as adapter
from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.industrial.industrial_tabular_bridge import load_industrial_cache_tabular_result
from metroliza.industrial.realtime.oznak_source_adapter import OznakRealtimeSourceAdapter
from metroliza.industrial.realtime.stream_config import RealtimeStreamConfigError
from metroliza.tabular.tabular_typed_filter import prepare_tabular_typed_filter
from metroliza.ui.industrial_data_dialog import IndustrialDataDialog
from metroliza.ui.industrial_source_profiles_dialog import IndustrialSourceProfilesDialog
from metroliza.ui.industrial_sync_dialog import IndustrialSyncDialog
from tests.test_industrial_acceptance_940 import profile, read
from tests.test_realtime_oznak_source_adapter import _config


@pytest.mark.parametrize("staging", [0, 60])
def test_query_timeout_restarts_for_each_remote_batch(monkeypatch, staging):
    clock = [0]
    monkeypatch.setattr(adapter, "perf_counter", lambda: clock[0])
    saved = []

    def fetch(request, **kwargs):
        assert request.timeout_seconds == 30
        clock[0] += 18
        return SimpleNamespace(data=[{"id": clock[0]}])

    def stage(records):
        saved.extend(records)
        clock[0] += staging

    result = read(profile(), fetch, timeout_seconds=30, reference_batch_size=1, reference_values=("A", "B"),
                  record_batch_callback=stage, allow_unbounded=True)
    assert not result.error
    assert len(saved) == 2


def test_sql_stream_staging_does_not_consume_query_timeout(monkeypatch):
    clock = [0]
    monkeypatch.setattr(adapter, "perf_counter", lambda: clock[0])

    def fetch(request, **kwargs):
        for i in range(2):
            clock[0] += 5
            kwargs["record_batch_callback"](({"id": i},))
        return SimpleNamespace(data=[], row_count=2, streamed_to_callback=True)

    def stage(records):
        clock[0] += 40

    result = read(profile(), fetch, sql=True, timeout_seconds=30, allow_unbounded=True, record_batch_callback=stage)
    assert not result.error and result.row_count == 2


@pytest.mark.parametrize("column", ["created", "event_id", "reference"])
def test_profile_implicit_filter_columns_do_not_expand_projection(column):
    source = replace(profile(), allowed_columns=("station",), timestamp_column="created",
                     default_pagination_column="event_id")
    requests = []

    def fetch(request, **kwargs):
        requests.append(request)
        return SimpleNamespace(data=[])

    result = read(source, fetch, limit=1, query_filters=[{"column": column, "operator": "=", "value": "a"}])
    assert not result.error
    assert requests[0].columns == ("station",)
    assert column in requests[0].profiles[0].allowed_columns


def test_hidden_timestamp_filter_keeps_original_profile_for_dispatch(tmp_path, qapplication_session):
    source = replace(profile(), timestamp_column="created")
    path = tmp_path / "sources.yaml"
    config.upsert_source_profile_in_config(path, source)
    repo = IndustrialDataRepository(str(tmp_path / "local.db"))
    saved = config.import_source_profiles_to_repository(path, repo)[0]
    state = workers.IndustrialFilterState(query_filters=(
        adapter.IndustrialQueryFilter(column="created", operator=">=", values=("2026-01-01",)),
    ))
    dialog = IndustrialSyncDialog(db_file=repo.database, config_path=path, filter_state=state)
    try:
        assert dialog._profile_for_current_filter(saved) == saved
    finally:
        dialog.close()


def test_long_realtime_timeout_supported_by_adapter():
    seen = []

    def fetch(request, **kwargs):
        seen.append(request.timeout_seconds)
        return SimpleNamespace(data=[])

    result = read(profile(), fetch, sql=True, limit=10, timeout_seconds=86400)
    assert not result.error
    assert seen == [86400]


def test_realtime_rejects_timeout_above_ui_maximum():
    with pytest.raises(RealtimeStreamConfigError, match="86400"):
        replace(_config(1), timeout_seconds=86401, polling_interval_seconds=86401).validated()


def test_short_username_does_not_damage_diagnostics():
    message = "Rows saved in sample database. username=sa password=private mysql://sa:private@db"
    safe = adapter._session_safe(message, ("private", "sa"))
    assert safe.startswith("Rows saved in sample database.")
    assert "private" not in safe and "=sa" not in safe and "//sa:" not in safe


@pytest.mark.parametrize("extra", [{"user": "fake"}, {"login": "fake"}, {"host": "mysql://u:fake@db"}])
def test_bad_entry_does_not_disable_an_unrelated_approved_source(tmp_path, extra):
    path = tmp_path / "sources.yaml"
    config.upsert_source_profile_in_config(path, profile())
    text = path.read_text()
    bad = {**config.source_profile_to_config_entry(profile()), **extra}
    path.write_text(text + "  legacy:\n" + "".join("    " + line for line in yaml.safe_dump(bad).splitlines(True)))
    issues = []
    assert [s.profile_key for s in config.load_source_profiles_from_config(path, entry_errors=issues)
            if s.is_enabled] == ["line"]
    assert "legacy" in issues[0] and "credential" in issues[0] and "fake" not in issues[0]


def test_noncredential_labels_are_not_connection_strings(tmp_path):
    path = tmp_path / "sources.yaml"
    source = replace(profile(), profile_name="uid=part;token=station")
    config.upsert_source_profile_in_config(path, source)
    assert config.load_source_profiles_from_config(path)[0].profile_name == source.profile_name


def test_new_source_and_legacy_database_entry_need_deliberate_approval(tmp_path, qapplication_session):
    repo = IndustrialDataRepository(str(tmp_path / "local.db"))
    config.upsert_source_profile_to_repository(repo, profile())
    dialog = IndustrialSourceProfilesDialog(db_file=repo.database, config_path=tmp_path / "sources.yaml")
    try:
        assert not dialog.approval_checkbox.isChecked()
        dialog.profile_combo.setCurrentIndex(1)
        assert not dialog.approval_checkbox.isChecked()
        assert "review and approve" in dialog.status_label.text().lower()
    finally:
        dialog.close()


def test_legacy_fetch_dialog_explains_required_review(tmp_path, qapplication_session):
    repo = IndustrialDataRepository(str(tmp_path / "local.db"))
    config.upsert_source_profile_to_repository(repo, profile())
    dialog = IndustrialSyncDialog(db_file=repo.database, config_path=tmp_path / "sources.yaml")
    try:
        assert "review and approve" in (dialog.status_label.text() + dialog.stage_label.text()).lower()
    finally:
        dialog.close()


@pytest.mark.parametrize("path_kind", ["missing", "implicit"])
def test_database_only_sync_cannot_contact_connector(tmp_path, monkeypatch, path_kind):
    path = tmp_path / "missing.yaml"
    monkeypatch.setattr(config, "DEFAULT_INDUSTRIAL_SOURCE_CONFIG_PATH", path)
    repo = IndustrialDataRepository(str(tmp_path / "local.db"))
    saved = config.upsert_source_profile_to_repository(repo, profile())
    calls = []
    monkeypatch.setattr(workers, "get_oznak_adapter_status", lambda: adapter.OznakAdapterStatus(available=False))
    monkeypatch.setattr(workers, "fetch_oznak_records_for_source_profile", lambda *a, **k: calls.append(True))
    worker = workers.IndustrialOznakSyncThread(
        profile=saved, config_path=path if path_kind == "missing" else None, db_file=repo.database,
        username="reader", password="secret", limit=1, timeout_seconds=30,
        reference_filter_column=None, reference_values=(), test_only=False,
    )
    errors = []
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not calls and errors and "review and approve" in errors[0].lower()


def test_realtime_checks_approval_each_poll_before_credentials(tmp_path, monkeypatch):
    from metroliza.industrial.realtime import oznak_source_adapter as realtime

    path = tmp_path / "sources.yaml"
    monkeypatch.setattr(config, "DEFAULT_INDUSTRIAL_SOURCE_CONFIG_PATH", path)
    calls = []
    def credentials(key):
        calls.append(key)
        return SimpleNamespace(username="reader", password="secret")
    monkeypatch.setattr(realtime, "fetch_oznak_records_for_source_sql", lambda *a, **k: SimpleNamespace(
        diagnostics={}, records=(), row_count=0, error=None))
    source = replace(profile(), id=1)
    request = SimpleNamespace(profile=source, config=_config(1), query=SimpleNamespace(
        sql_text="SELECT id FROM events", parameters=(), limit=1, timeout_seconds=30))
    reader = OznakRealtimeSourceAdapter(credential_loader=credentials)
    assert "review and approve" in (reader.fetch_rows(request).error or "").lower()
    assert not calls
    config.upsert_source_profile_in_config(path, source)
    assert not reader.fetch_rows(request).error
    config.upsert_source_profile_in_config(path, replace(source, is_enabled=False))
    assert reader.fetch_rows(request).error
    assert calls == ["line"]


def test_status_import_is_read_only_for_unchanged_wal_profile(tmp_path):
    path = tmp_path / "profile.yaml"
    config.upsert_source_profile_in_config(path, profile())
    repo = IndustrialDataRepository(str(tmp_path / "cache.sqlite"))
    with closing(sqlite3.connect(repo.database)) as keeper:
        keeper.execute("PRAGMA journal_mode=WAL")
        source = config.import_source_profiles_to_repository(path, repo)[0]
        repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line",
                                                rows=[{"record_key": 1, "station": "A"}])
        loaded = load_industrial_cache_tabular_result(repo.database)
        try:
            scope = prepare_tabular_typed_filter(loaded, 'station = "A"')
            first = scope.preview()
            IndustrialDataDialog._load_cache_status(SimpleNamespace(config_path=path), repo)
            assert scope.preview() == first
            repo.upsert_industrial_records_from_rows(source_profile_id=source.id, source_db_alias="line",
                                                    rows=[{"record_key": 2, "station": "A"}])
            with pytest.raises(ValueError):
                scope.preview()
        finally:
            loaded.sqlite_store.cleanup()


def test_data_through_vectorizes_canonical_values_and_preserves_utc(monkeypatch):
    calls = []
    parse = workflow.canonical_utc_timestamp
    def counted(value):
        calls.append(value)
        return parse(value)
    monkeypatch.setattr(workflow, "canonical_utc_timestamp", counted)
    frame = pd.DataFrame({"process_timestamp": ["2026-04-04T00:00:00.123456Z"] * 1000 +
                          ["2026-04-03T23:00:00-03:00", "bad", None, "2026-02-31T12:00:00.000000Z"]})
    assert "2026-04-04T02:00:00.000000Z" in workflow._cache_data_through(frame)
    assert len(calls) < 10


def test_mixed_config_surfaces_unsafe_alias_in_status_without_disabling_good_one(tmp_path):
    path = tmp_path / "sources.yaml"
    config.upsert_source_profile_in_config(path, profile())
    path.write_text(path.read_text() + "  legacy:\n    username: forbidden_user\n")
    repo = IndustrialDataRepository(str(tmp_path / "cache.db"))
    _, profiles, _, problem = IndustrialDataDialog._load_cache_status(SimpleNamespace(config_path=path), repo)
    assert [p.profile_key for p in profiles if p.is_enabled] == ["line"]
    assert "legacy" in problem and "credential" in problem and "forbidden_user" not in problem


def test_label_exception_never_permits_embedded_password():
    with pytest.raises(config.IndustrialSourceConfigError):
        config.source_profile_to_config_entry(replace(profile(), profile_name="uid=user;pwd=secret"))


def test_nonconnection_metadata_does_not_block_safe_profile_save(tmp_path):
    path = tmp_path / "sources.yaml"
    entry = config.source_profile_to_config_entry(profile())
    entry["metadata"] = {"description": "uid=part;token=station"}
    path.write_text(yaml.safe_dump({"databases": {"line": entry}}))
    config.upsert_source_profile_in_config(path, profile())
    assert config.load_source_profiles_from_config(path)[0].is_enabled


def test_realtime_worker_uses_selected_config_for_approval(tmp_path, monkeypatch):
    path = tmp_path / "selected.yaml"
    monkeypatch.setattr(workers, "get_oznak_adapter_status", lambda: adapter.OznakAdapterStatus(available=False))
    worker = workers.RealtimeMonitorPollThread(db_file=str(tmp_path / "cache.db"), configs=(), config_path=path)
    assert worker._default_adapter().config_path == path


def test_data_through_vectorizes_driver_iso_timestamps(monkeypatch):
    values = [f"2026-01-02T10:00:{second:02d}" for second in range(60)]
    values.extend(["2026-01-02T10:00:59Z", "2026-01-02 10:00:59.4", "2026-01-02T10:00:59.123456+00:00"])
    calls = []
    parse = workflow.canonical_utc_timestamp

    def counted(value):
        calls.append(value)
        return parse(value)

    monkeypatch.setattr(workflow, "canonical_utc_timestamp", counted)
    result = workflow._cache_data_through(pd.DataFrame({"process_timestamp": values}))
    assert "2026-01-02T10:00:59.400000Z" in result
    assert len(calls) < 10


def test_password_echo_remains_redacted_without_word_boundaries():
    safe = adapter._session_safe("sample connector echo_prefix_dummy_secret_suffix", ("dummy_secret", "sa"))
    assert safe == "sample connector echo_prefix_<redacted>_suffix"
