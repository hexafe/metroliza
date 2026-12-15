from __future__ import annotations

from tests.industrial_approval import approved_file

from pathlib import Path
from types import SimpleNamespace
import time

import pytest

try:
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QComboBox, QMessageBox, QWidget  # noqa: F401

    from metroliza.ui import industrial_data_dialog
    from metroliza.ui import industrial_source_profiles_dialog
    from metroliza.industrial import industrial_workers
    from metroliza.ui.industrial_data_dialog import (
        IndustrialDataDialog,
    )
    from metroliza.ui.industrial_export_dialog import IndustrialExportDialog
    from metroliza.ui.industrial_source_profiles_dialog import IndustrialSourceProfilesDialog
    from metroliza.ui.industrial_sync_dialog import IndustrialSyncDialog
    from metroliza.industrial.industrial_workers import IndustrialOznakSyncThread
    from metroliza.industrial.industrial_workflow_state import (
        IndustrialFilterState,
        IndustrialGroupingState,
        parse_reference_values,
    )
except Exception as exc:  # pragma: no cover - depends on local Qt runtime availability.
    QApplication = None
    industrial_data_dialog = None
    industrial_source_profiles_dialog = None
    industrial_workers = None
    IndustrialDataDialog = None
    IndustrialExportDialog = None
    IndustrialSourceProfilesDialog = None
    IndustrialSyncDialog = None
    IndustrialOznakSyncThread = None
    IndustrialFilterState = None
    IndustrialGroupingState = None
    parse_reference_values = None
    PYQT_IMPORT_ERROR = exc
else:
    PYQT_IMPORT_ERROR = None
from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.reports.db import sqlite_connection_scope
from metroliza.industrial.industrial_source_config import build_source_profile, upsert_source_profile_in_config
from metroliza.industrial.oznak_adapter import OznakAdapterFetchResult, OznakAdapterStatus


pytestmark = pytest.mark.skipif(
    QApplication is None,
    reason=f"PyQt6 industrial dialog widgets are not available: {PYQT_IMPORT_ERROR}",
)
_QT_APP = None


def _app():
    global _QT_APP
    _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


def test_wide_cache_reports_source_rows_without_grouping_growth(tmp_path, monkeypatch):
    from metroliza.industrial import industrial_analytics_workflow as workflow
    from metroliza.industrial.industrial_analytics_state import (
        ProductionAggregationState, ProductionChartSelection, ProductionMetricSelection,
    )
    from metroliza.industrial.industrial_tabular_bridge import load_industrial_cache_tabular_result
    from metroliza.tabular.tabular_analytics_service import apply_tabular_grouping
    from metroliza.ui.tabular_analytics_grouping_dialog import TabularAnalyticsGroupingDialog

    _app()
    monkeypatch.setattr(industrial_data_dialog, "default_industrial_source_config_path",
                        lambda: tmp_path / "sources.yaml")
    dialog = IndustrialDataDialog()
    repository = IndustrialDataRepository(dialog.db_file)
    profile = repository.upsert_source_profile(
        profile_key="wide", profile_name="Wide synthetic", source_db_alias="wide",
        database_type="sqlite", source_object_name="events",
    )
    repository.upsert_industrial_records_from_rows(
        source_profile_id=profile.id, source_db_alias=profile.source_db_alias,
        rows=(
            {"source_record_key": f"row-{i}", **{f"metric_{j}": j for j in range(162)}}
            for i in range(128)
        ),
    )
    before = industrial_data_dialog.disposable_cache_counts(dialog.db_file)
    assert before["industrial_records"] == 128
    assert before["industrial_record_values"] == 20736
    assert sum(before.values()) == 20865
    loaded = load_industrial_cache_tabular_result(dialog.db_file)
    after_summary = industrial_data_dialog.disposable_cache_counts(dialog.db_file)
    grouping = TabularAnalyticsGroupingDialog(
        dataframe=loaded.dataframe, column_mapping=loaded.column_mapping,
        sqlite_store=loaded.sqlite_store,
    )
    try:
        dialog._refresh_storage_lifecycle()
        assert "128 cached source row(s)" in dialog.storage_lifecycle_label.text()
        grouping._apply_group_assignments({1: ("Selected", "#123456")})
        assignments = grouping._materialize_grouping_dataframe()
        for _attempt in range(3):
            frame = loaded.sqlite_store.read_dataframe(columns=("source_row_number", "metric_0"))
            grouped = apply_tabular_grouping(frame, assignments)
            assert len(grouped.dataframe) == 128
            assert grouped.dataframe["GROUP"].tolist().count("Selected") == 1
        assert industrial_data_dialog.disposable_cache_counts(dialog.db_file) == after_summary
        dialog._refresh_storage_lifecycle()
        assert "128 cached source row(s)" in dialog.storage_lifecycle_label.text()
        prompts = []

        def discard(_parent, _title, message, *_args):
            prompts.append(message)
            return QMessageBox.StandardButton.Discard

        monkeypatch.setattr(QMessageBox, "question", discard)
        assert dialog._resolve_temporary_cache_before_discard(dialog.cache_target)
        assert "128 cached source row(s)" in prompts[0]

        def fail_export(**kwargs):
            Path(kwargs["output_file"]).write_bytes(b"partial workbook")
            raise OSError("synthetic workbook failure")

        # Keep the full request/materialization/export path; rendering is not
        # relevant to storage accounting and is covered by the artifact tests.
        monkeypatch.setattr(workflow, "_write_dashboard", lambda **_kwargs: {})
        monkeypatch.setattr(workflow, "export_tabular_analytics_workbook", fail_export)
        with pytest.raises(OSError, match="synthetic workbook failure"):
            workflow.run_tabular_file_analytics(
                input_file=dialog.db_file, tabular_load_result=loaded,
                output_dashboard_file=str(tmp_path / "failed.html"),
                output_workbook_file=str(tmp_path / "failed.xlsx"),
                grouping_df=assignments,
                metric_selection=(ProductionMetricSelection("metric_0"),),
                aggregation_state=ProductionAggregationState(time_bucket="none"),
                chart_selection=ProductionChartSelection(groupstats=False),
            )
        assert not list(tmp_path.glob(".*.tmp.xlsx"))
        assert not (tmp_path / "failed.xlsx").exists()
        assert industrial_data_dialog.disposable_cache_counts(dialog.db_file) == after_summary
    finally:
        assignment_store = grouping._sqlite_grouping_assignment_store()
        grouping.reject()
        assert assignment_store._connection is None
        view_name = loaded.sqlite_store.table_name
        loaded.sqlite_store.cleanup()
        with sqlite_connection_scope(dialog.db_file) as connection:
            assert connection.execute(
                "SELECT name FROM sqlite_master WHERE name = ?", (view_name,),
            ).fetchall() == []
        monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Discard)
        cache_path = Path(dialog.db_file)
        dialog.close()
        assert not cache_path.exists()


def test_temporary_cache_without_source_rows_still_warns_about_stored_configuration(tmp_path, monkeypatch):
    _app()
    monkeypatch.setattr(industrial_data_dialog, "default_industrial_source_config_path",
                        lambda: tmp_path / "sources.yaml")
    dialog = IndustrialDataDialog()
    repository = IndustrialDataRepository(dialog.db_file)
    repository.upsert_source_profile(
        profile_key="synthetic", profile_name="Synthetic", source_db_alias="synthetic",
        database_type="sqlite", source_object_name="events",
    )
    prompts = []

    def discard(_parent, _title, message, *_args):
        prompts.append(message)
        return QMessageBox.StandardButton.Discard

    monkeypatch.setattr(QMessageBox, "question", discard)
    dialog._refresh_storage_lifecycle()
    assert "stored configuration" in dialog.storage_lifecycle_label.text()
    dialog.close()
    assert "stored configuration" in prompts[0]
    assert not Path(dialog.db_file).exists()


def _populate_industrial_cache(database: str) -> None:
    repository = IndustrialDataRepository(database)
    profile = repository.upsert_source_profile(
        profile_key="line_a",
        profile_name="Line A",
        source_db_alias="line_a",
        database_type="sqlite",
        source_object_name="events",
    )
    repository.upsert_industrial_records_from_rows(
        source_profile_id=profile.id,
        source_db_alias=profile.source_db_alias,
        rows=({"source_record_key": "row-1", "measurement": 12.5},),
    )


def test_dialog_saves_non_secret_source_metadata_without_credentials(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    config_path = tmp_path / "industrial_sources.yaml"
    dialog = IndustrialSourceProfilesDialog(db_file=db_path, config_path=config_path)

    dialog.source_name_edit.setText("Assembly MES")
    dialog.alias_edit.setText("assembly_mes")
    dialog.host_edit.setText("mes.example.invalid")
    dialog.port_spin.setValue(1433)
    dialog.database_edit.setText("plantdb")
    dialog.table_edit.setText("events")
    dialog.columns_edit.setText("event_id, event_at, reference, station")
    dialog.record_key_edit.setText("event_id")
    dialog.timestamp_column_edit.setText("event_at")
    dialog.order_by_checkbox.setChecked(False)

    dialog.save_source()
    profiles = IndustrialDataRepository(db_path).list_source_profiles(include_disabled=True)

    assert len(profiles) == 1
    assert profiles[0].profile_key == "assembly_mes"
    assert profiles[0].host == "mes.example.invalid"
    assert profiles[0].port == 1433
    assert profiles[0].database_name == "plantdb"
    assert profiles[0].source_object_name == "events"
    assert profiles[0].allowed_columns == ("event_id", "event_at", "reference", "station")
    assert profiles[0].order_by_enabled is False
    assert "assembly_mes:" in config_path.read_text(encoding="utf-8")
    assert "order_by_enabled: false" in config_path.read_text(encoding="utf-8")
    assert not hasattr(dialog, "password_edit")
    dialog.close()


def test_source_dialog_saves_copy_pasted_csv_header_columns(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    config_path = tmp_path / "industrial_sources.yaml"
    dialog = IndustrialSourceProfilesDialog(db_file=db_path, config_path=config_path)

    dialog.source_name_edit.setText("Assembly MES")
    dialog.alias_edit.setText("assembly_mes")
    dialog.host_edit.setText("mes.example.invalid")
    dialog.database_edit.setText("plantdb")
    dialog.table_edit.setText("events")
    dialog.columns_edit.setText('"TimeStamp","OP100RetestNumber3"')

    dialog.save_source()
    profiles = IndustrialDataRepository(db_path).list_source_profiles(include_disabled=True)

    assert profiles[0].allowed_columns == ("TimeStamp", "OP100RetestNumber3")
    assert "allowed_columns:" in config_path.read_text(encoding="utf-8")
    dialog.close()


@pytest.mark.parametrize("columns_text", ["", "   ", "*"])
def test_source_dialog_keeps_empty_or_star_columns_unrestricted(tmp_path, columns_text):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    config_path = tmp_path / "industrial_sources.yaml"
    dialog = IndustrialSourceProfilesDialog(db_file=db_path, config_path=config_path)

    dialog.source_name_edit.setText("Assembly MES")
    dialog.alias_edit.setText("assembly_mes")
    dialog.host_edit.setText("mes.example.invalid")
    dialog.database_edit.setText("plantdb")
    dialog.table_edit.setText("events")
    dialog.columns_edit.setText(columns_text)
    dialog.record_key_edit.setText("OP100RetestNumber3")
    dialog.timestamp_column_edit.setText("TimeStamp")

    dialog.save_source()
    profiles = IndustrialDataRepository(db_path).list_source_profiles(include_disabled=True)

    assert profiles[0].allowed_columns == ()
    assert "allowed_columns" not in config_path.read_text(encoding="utf-8")
    dialog.close()


def test_source_dialog_can_configure_file_before_metroliza_database_is_selected(tmp_path):
    _app()
    config_path = tmp_path / "industrial_sources.yaml"
    dialog = IndustrialSourceProfilesDialog(db_file=None, config_path=config_path)

    dialog.source_name_edit.setText("Assembly MES")
    dialog.alias_edit.setText("assembly_mes")
    dialog.host_edit.setText("mes.example.invalid")
    dialog.database_edit.setText("plantdb")
    dialog.table_edit.setText("events")
    dialog.columns_edit.setText("event_id, station")
    dialog.record_key_edit.setText("event_id")

    dialog.save_source()

    assert config_path.exists()
    config_text = config_path.read_text(encoding="utf-8")
    assert "assembly_mes:" in config_text
    assert "reference" not in config_text
    assert "order_by_enabled" not in config_text
    assert "password" not in config_text.lower()
    assert "Fetch to CSV Summary" in dialog.status_label.text()
    assert "local cache" in dialog.status_label.text()
    dialog.close()


def test_source_dialog_form_helpers_and_config_browse(monkeypatch, tmp_path):
    _app()
    selected_path = tmp_path / "plant_sources"
    monkeypatch.setattr(
        industrial_source_profiles_dialog.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(selected_path), "YAML config (*.yaml *.yml)"),
    )
    dialog = IndustrialSourceProfilesDialog(db_file=None, config_path=tmp_path / "initial.yaml")

    dialog.browse_config_file()
    dialog.source_name_edit.setText("123 Assembly MES")
    dialog.alias_edit.clear()
    dialog.db_type_combo.setCurrentIndex(dialog.db_type_combo.findData("mysql"))
    dialog.host_edit.setText("mes.example.invalid")
    dialog.database_edit.setText("plantdb")
    dialog.table_edit.setText("events")
    dialog.columns_edit.setText("reference, station")
    dialog.record_key_edit.setText("event_id")
    dialog.timestamp_column_edit.setText("event_at")
    profile = dialog.profile_from_form()

    assert dialog.config_path == selected_path.with_suffix(".yaml")
    assert dialog.port_spin.value() == 3306
    assert profile.profile_key == "source_123_assembly_mes"
    assert profile.allowed_columns == ("reference", "station", "event_id", "event_at")

    dialog.clear_form()

    assert dialog.source_name_edit.text() == ""
    assert dialog.order_by_checkbox.isChecked()
    assert "New production source" in dialog.status_label.text()
    dialog.close()


@pytest.mark.parametrize("exit_action", ("reject", "escape", "close", "close_button"))
def test_source_dialog_guards_unsaved_draft_on_every_native_exit(
    monkeypatch,
    tmp_path,
    exit_action,
):
    app = _app()
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: answers.pop(0),
    )
    dialog = IndustrialSourceProfilesDialog(
        db_file=None,
        config_path=tmp_path / "industrial_sources.yaml",
    )
    dialog.show()
    app.processEvents()
    dialog.source_name_edit.setText("Unsaved production source")

    def request_exit():
        if exit_action == "reject":
            dialog.reject()
        elif exit_action == "escape":
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        elif exit_action == "close_button":
            dialog.close_button.click()
        else:
            dialog.close()
        app.processEvents()

    request_exit()

    assert dialog.isVisible()
    assert dialog.source_name_edit.text() == "Unsaved production source"

    request_exit()

    assert not dialog.isVisible()
    assert dialog.source_name_edit.text() == ""
    assert answers == []


def test_sync_thread_upserts_rows_and_finishes_sync_run(monkeypatch, tmp_path):
    db_path = str(tmp_path / "metroliza.db")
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

    monkeypatch.setattr(
        industrial_workers,
        "get_oznak_adapter_status",
        lambda: status,
    )
    monkeypatch.setattr(
        industrial_workers,
        "create_oznak_cancellation_token",
        lambda: SimpleNamespace(cancel=lambda: None),
    )
    monkeypatch.setattr(
        industrial_workers,
        "fetch_oznak_records_for_source_profile",
        lambda *args, **kwargs: result,
    )
    monkeypatch.setattr(
        industrial_workers,
        "materialize_industrial_report_links",
        lambda _db: SimpleNamespace(accepted_links=0, ambiguous_reports=0, unmatched_reports=0),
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
    )
    emitted = []
    thread.result_ready.connect(emitted.append)

    thread.run()
    counts = repository.summarize_counts(source_profile_id=profile.id)

    assert emitted
    assert emitted[0]["status"] == "succeeded"
    assert emitted[0]["row_count"] == 1
    assert emitted[0]["upsert_summary"]["processed"] == 1
    assert counts.sync_runs == 1
    assert counts.records == 1


def test_sync_thread_test_only_does_not_persist_rows(monkeypatch, tmp_path):
    db_path = str(tmp_path / "metroliza.db")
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
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=({"source_primary_key": "ROW-1", "raw_record": {"event_id": "ROW-1"}},),
        row_count=1,
        implemented=True,
        diagnostics={"stage": "mapped"},
    )
    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(
        industrial_workers,
        "create_oznak_cancellation_token",
        lambda: SimpleNamespace(cancel=lambda: None),
    )
    fetch_kwargs = {}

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
        reference_filter_column=None,
        reference_values=(),
        test_only=True,
    )
    emitted = []
    thread.result_ready.connect(emitted.append)

    thread.run()
    counts = repository.summarize_counts(source_profile_id=profile.id)

    assert emitted[0]["status"] == "succeeded"
    assert emitted[0]["test_only"] is True
    assert emitted[0]["access_check_method"] == "bounded_fetch"
    assert fetch_kwargs["limit"] == 1
    assert counts.sync_runs == 0
    assert counts.records == 0


def test_sync_thread_records_sanitized_failed_sync_run(monkeypatch, tmp_path):
    db_path = str(tmp_path / "metroliza.db")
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
    thread.result_ready.connect(emitted.append)

    thread.run()

    assert emitted[0]["status"] == "failed"
    assert emitted[0]["error"] == "database rejected password=<redacted>"
    with sqlite_connection_scope(db_path) as conn:
        status_row = conn.execute(
            "SELECT status, error_summary FROM industrial_sync_runs"
        ).fetchone()
    assert status_row == ("failed", "database rejected password=<redacted>")


def test_sync_thread_reports_partial_success_as_completed_with_warnings(monkeypatch, tmp_path):
    db_path = str(tmp_path / "metroliza.db")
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
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=({"source_primary_key": "ROW-1", "raw_record": {"event_id": "ROW-1"}},),
        row_count=1,
        implemented=True,
        diagnostics={
            "stage": "mapped",
            "partial_success": True,
            "completed_with_warnings": True,
            "warnings": ("secondary source timed out password=<redacted>",),
        },
    )
    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(
        industrial_workers,
        "fetch_oznak_records_for_source_profile",
        lambda *args, **kwargs: result,
    )
    monkeypatch.setattr(
        industrial_workers,
        "materialize_industrial_report_links",
        lambda _db: SimpleNamespace(accepted_links=0, ambiguous_reports=0, unmatched_reports=0),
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
    )
    emitted = []
    thread.result_ready.connect(emitted.append)

    thread.run()

    assert emitted[0]["status"] == "completed_with_warnings"
    assert emitted[0]["error"] == "secondary source timed out password=<redacted>"
    assert emitted[0]["upsert_summary"]["processed"] == 1
    with sqlite_connection_scope(db_path) as conn:
        status_row = conn.execute(
            "SELECT status, error_summary FROM industrial_sync_runs"
        ).fetchone()
    assert status_row == ("completed_with_warnings", "secondary source timed out password=<redacted>")


def test_sync_thread_records_cancelled_run_without_upserting_rows(monkeypatch, tmp_path):
    db_path = str(tmp_path / "metroliza.db")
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
    )
    status = OznakAdapterStatus(available=True, version="0.1.0", fetch_available=True)
    result = OznakAdapterFetchResult(
        status=status,
        records=({"source_primary_key": "ROW-1", "raw_record": {"event_id": "ROW-1"}},),
        row_count=1,
        implemented=True,
        diagnostics={"stage": "mapped"},
    )
    monkeypatch.setattr(industrial_workers, "get_oznak_adapter_status", lambda: status)
    monkeypatch.setattr(industrial_workers, "create_oznak_cancellation_token", lambda: None)
    monkeypatch.setattr(
        industrial_workers,
        "fetch_oznak_records_for_source_profile",
        lambda *args, **kwargs: result,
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
    )
    emitted = []
    thread.result_ready.connect(emitted.append)
    thread.cancel()

    thread.run()
    counts = repository.summarize_counts(source_profile_id=profile.id)

    assert emitted[0]["status"] == "cancelled"
    assert emitted[0]["error"] == "Sync cancelled by user."
    assert counts.records == 0
    with sqlite_connection_scope(db_path) as conn:
        status_row = conn.execute(
            "SELECT status, error_summary FROM industrial_sync_runs"
        ).fetchone()
    assert status_row == ("cancelled", "Sync cancelled by user.")


def test_dialog_requires_reference_scope_for_sync_but_not_connection_test(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    dialog = IndustrialDataDialog(db_file=db_path)

    with pytest.raises(ValueError, match="at least one reference"):
        dialog.sync_filter_state.validate_for_sync()
    dialog.set_sync_filter_state(
        IndustrialFilterState(reference_column="reference", references=("REF-1",))
    )
    dialog.sync_filter_state.validate_for_sync()
    dialog.close()


def test_launcher_dialog_keeps_connection_fields_out_of_main_surface(tmp_path):
    _app()
    dialog = IndustrialDataDialog(db_file=str(tmp_path / "metroliza.db"))

    assert not hasattr(dialog, "source_name_edit")
    assert not hasattr(dialog, "password_edit")
    assert dialog.use_temp_button.text() == "Temp"
    assert dialog.select_database_button.text() == "Open..."
    assert dialog.create_database_button.text() == "Create..."
    assert dialog.sources_button.text() == "Configure sources [Ctrl+D]"
    assert dialog.sync_button.text() == "Fetch to cache [Ctrl+R]"
    assert "Fetch rows" in dialog.sync_button.toolTip()
    assert dialog.links_button.text() == "Production links..."
    assert dialog.export_button.text() == "Export workbook [Ctrl+E]"
    assert dialog.analyze_button.text() == "Analyze cache [Ctrl+S]"
    assert dialog.diagnostics_button.text() == "Diagnostics..."
    assert dialog.initialize_button.isHidden()
    assert "Source -> Access -> Cache -> CSV Summary" in dialog.workflow_label.text()
    assert "Last sync/cache outcome" in dialog.sync_summary_label.text()
    # The persistent lifecycle/status rows are part of the safety contract;
    # keep the launcher compact enough for a 720 px working area without
    # forcing those rows into overlays or transient messages.
    assert dialog.sizeHint().height() <= 640
    dialog.close()


def test_launcher_status_content_is_full_height_and_scroll_reachable(tmp_path):
    app = _app()
    dialog = IndustrialDataDialog(db_file=str(tmp_path / "metroliza.db"))
    dialog.show()
    app.processEvents()
    try:
        scroll = dialog.content_scroll
        status_labels = (
            dialog.storage_lifecycle_label,
            dialog.workflow_label,
            dialog.sync_summary_label,
            dialog.cache_label,
            dialog.sync_filter_label,
            dialog.analytics_status_label,
            dialog.status_label,
        )
        assert scroll.verticalScrollBar().maximum() > 0
        assert all(label.height() >= label.sizeHint().height() for label in status_labels)

        scroll.ensureWidgetVisible(dialog.status_label)
        app.processEvents()
        top_left = dialog.status_label.mapTo(scroll.viewport(), QPoint(0, 0))
        assert 0 <= top_left.y()
        assert top_left.y() + dialog.status_label.height() <= scroll.viewport().height()

        dialog.sync_button.setFocus()
        QTest.keyClick(dialog.sync_button, Qt.Key.Key_Tab)
        focused = QApplication.focusWidget()
        assert focused is not None
        assert focused.isVisibleTo(dialog)
        assert focused.isEnabled()
    finally:
        dialog.close()
        app.processEvents()


def test_source_profile_status_and_form_are_scroll_reachable(tmp_path):
    app = _app()
    dialog = IndustrialSourceProfilesDialog(
        db_file=str(tmp_path / "metroliza.db"),
        config_path=tmp_path / "industrial_sources.yaml",
    )
    dialog.show()
    app.processEvents()
    try:
        scroll = dialog.form_scroll
        assert dialog.status_label.height() >= dialog.status_label.sizeHint().height()
        assert scroll.verticalScrollBar().maximum() > 0

        scroll.ensureWidgetVisible(dialog.timestamp_column_edit)
        app.processEvents()
        top_left = dialog.timestamp_column_edit.mapTo(scroll.viewport(), QPoint(0, 0))
        assert 0 <= top_left.y()
        assert top_left.y() + dialog.timestamp_column_edit.height() <= scroll.viewport().height()

        dialog.timestamp_column_edit.setFocus()
        QTest.keyClick(dialog.timestamp_column_edit, Qt.Key.Key_Tab)
        focused = QApplication.focusWidget()
        assert focused is not None
        assert focused.isVisibleTo(dialog)
        assert focused.isEnabled()
    finally:
        dialog.close()
        app.processEvents()


def test_sync_dialog_labels_bounded_access_check_clearly(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    IndustrialDataRepository(db_path).upsert_source_profile(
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

    dialog = IndustrialSyncDialog(db_file=db_path)

    assert dialog.test_connection_button.text() == "Check access [Ctrl+R]"
    assert "one production row" in dialog.test_connection_button.toolTip()
    assert dialog.sync_now_button.text() == "Fetch to cache [Ctrl+S]"
    assert "saves them in the local industrial cache" in dialog.sync_now_button.toolTip()
    assert dialog.edit_filter_button.text() == "Edit filters..."
    dialog.close()


def test_launcher_analytics_uses_csv_summary_tabular_cache_workflow(monkeypatch, tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    repository = IndustrialDataRepository(db_path)
    profile = repository.upsert_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="events",
    )
    repository.upsert_industrial_records_from_rows(
        source_profile_id=profile.id,
        source_db_alias=profile.source_db_alias,
        rows=({"source_record_key": "row-1", "reference": "REF-1", "length_mm": "12.5"},),
    )
    launched = {}

    class FakeAnalyticsDialog:
        def __init__(
            self,
            parent,
            *,
            db_file,
            source_kind,
            tabular_load_result=None,
            input_file=None,
            source_label_override=None,
            presentation_mode=None,
        ):
            launched["parent"] = parent
            launched["db_file"] = db_file
            launched["source_kind"] = source_kind
            launched["tabular_load_result"] = tabular_load_result
            launched["input_file"] = input_file
            launched["source_label_override"] = source_label_override
            launched["presentation_mode"] = presentation_mode
            self.executed = False

        def exec(self):
            launched["executed"] = True

    monkeypatch.setattr(industrial_data_dialog, "IndustrialAnalyticsDialog", FakeAnalyticsDialog)
    dialog = IndustrialDataDialog(db_file=db_path)
    source_index = dialog.analysis_source_combo.findData(profile.id)
    assert source_index >= 0
    dialog.analysis_source_combo.setCurrentIndex(source_index)

    dialog.open_analytics_dialog()
    # The cache view is built in a background thread; the analytics dialog opens when it is ready.
    deadline = time.monotonic() + 20
    while "executed" not in launched and time.monotonic() < deadline:
        _app().processEvents()
        time.sleep(0.01)

    assert launched["parent"] is dialog
    assert launched["db_file"] == db_path
    assert launched["source_kind"] == "tabular_file"
    assert launched["tabular_load_result"].row_count == 1
    assert launched["input_file"] == db_path
    assert launched["presentation_mode"] == "industrial_cache"
    assert "Industrial cache for CSV Summary" in launched["source_label_override"]
    assert "Assembly MES" in launched["source_label_override"]
    assert launched["executed"] is True
    dialog.close()


def test_launcher_keeps_source_configuration_available_without_database(tmp_path):
    _app()
    dialog = IndustrialDataDialog(db_file=None)
    dialog.config_path = tmp_path / "industrial_sources.yaml"
    dialog.refresh_status()
    cache_path = Path(dialog.db_file)

    assert dialog.sources_button.isEnabled()
    assert dialog.sync_button.isEnabled()
    assert not dialog.links_button.isEnabled()
    assert dialog.export_button.isEnabled()
    assert dialog.initialize_button.isEnabled()
    assert not dialog.analysis_source_combo.isEnabled()
    assert "needs fetched rows" in dialog.analytics_status_label.text()
    assert dialog.select_database_button.isEnabled()
    assert dialog.create_database_button.isEnabled()
    assert dialog.report_db_file is None
    assert "Temporary cache" in dialog.database_field.text()
    assert cache_path.exists()
    dialog.close()
    assert not cache_path.exists()


def test_launcher_keeps_cache_actions_enabled_when_source_config_exists_without_database(tmp_path):
    _app()
    config_path = tmp_path / "industrial_sources.yaml"
    upsert_source_profile_in_config(
        config_path,
        build_source_profile(
            profile_key="assembly_mes",
            profile_name="Assembly MES",
            source_db_alias="assembly_mes",
            database_type="mssql",
            host="mes.example.invalid",
            port=1433,
            database_name="plantdb",
            source_object_name="events",
            allowed_columns=("event_id", "station"),
            default_pagination_column="event_id",
        ),
    )
    dialog = IndustrialDataDialog(db_file=None)
    dialog.config_path = config_path
    dialog.refresh_status()

    assert dialog.sources_button.isEnabled()
    assert dialog.export_button.isEnabled()
    assert dialog.sync_button.isEnabled()
    assert not dialog.links_button.isEnabled()
    assert dialog.initialize_button.isEnabled()
    assert not dialog.refresh_links_button.isEnabled()
    assert dialog.analyze_button.isEnabled()
    assert not dialog.analysis_source_combo.isEnabled()
    assert "needs fetched rows" in dialog.analytics_status_label.text()
    assert "Fetch selected production rows" in dialog.status_label.text()
    dialog.close()


def test_launcher_fetch_uses_temporary_cache_without_metroliza_database(monkeypatch, tmp_path):
    _app()
    launched = {}
    warnings = []

    class FakeSyncDialog:
        def __init__(
            self,
            parent,
            *,
            db_file,
            report_db_file,
            config_path,
            access_only,
            filter_state,
        ):
            launched["parent"] = parent
            launched["db_file"] = db_file
            launched["report_db_file"] = report_db_file
            launched["config_path"] = config_path
            launched["access_only"] = access_only
            launched["filter_state"] = filter_state

        def exec(self):
            launched["executed"] = True

    monkeypatch.setattr(industrial_data_dialog, "IndustrialSyncDialog", FakeSyncDialog)
    monkeypatch.setattr(industrial_data_dialog.QMessageBox, "warning", lambda *args: warnings.append(args))
    dialog = IndustrialDataDialog(db_file=None)
    dialog.config_path = tmp_path / "industrial_sources.yaml"
    temp_cache = dialog.db_file

    dialog.open_sync_dialog()

    assert launched["parent"] is dialog
    assert launched["db_file"] == temp_cache
    assert launched["report_db_file"] is None
    assert launched["access_only"] is False
    assert warnings == []
    dialog.close()


def test_launcher_export_uses_temporary_cache_without_metroliza_database(monkeypatch, tmp_path):
    _app()
    launched = {}
    warnings = []

    class FakeExportDialog:
        def __init__(
            self,
            parent,
            *,
            db_file,
            report_db_file,
            filter_state,
            grouping_state,
            include_plots,
            config_path,
        ):
            launched["parent"] = parent
            launched["db_file"] = db_file
            launched["report_db_file"] = report_db_file
            launched["config_path"] = config_path
            launched["filter_state"] = filter_state
            launched["grouping_state"] = grouping_state
            launched["include_plots"] = include_plots

        def exec(self):
            launched["executed"] = True

    monkeypatch.setattr(industrial_data_dialog, "IndustrialExportDialog", FakeExportDialog)
    monkeypatch.setattr(industrial_data_dialog.QMessageBox, "warning", lambda *args: warnings.append(args))
    dialog = IndustrialDataDialog(db_file=None)
    dialog.config_path = tmp_path / "industrial_sources.yaml"
    temp_cache = dialog.db_file

    dialog.open_export_dialog()

    assert launched["parent"] is dialog
    assert launched["db_file"] == temp_cache
    assert launched["report_db_file"] is None
    assert warnings == []
    dialog.close()


def test_launcher_can_select_metroliza_database_and_enable_oznak_actions(monkeypatch, tmp_path):
    from metroliza.reports.report_schema import ensure_report_schema

    _app()
    db_path = tmp_path / "metroliza.db"
    ensure_report_schema(str(db_path))

    class ParentWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.selected_db_file = None

        def set_db_file(self, db_file):
            self.selected_db_file = db_file

    parent = ParentWindow()
    dialog = IndustrialDataDialog(parent=parent, db_file=None)
    monkeypatch.setattr(
        industrial_data_dialog.QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (str(db_path), "SQLite database (*.db *.sqlite *.sqlite3)"),
    )

    dialog.select_database_file()

    assert parent.selected_db_file == str(db_path)
    assert dialog.db_file == str(db_path)
    assert dialog.sync_button.isEnabled()
    assert dialog.initialize_button.isEnabled()
    assert dialog.links_button.isEnabled()
    assert dialog.export_button.isEnabled()
    assert "Industrial cache empty" in dialog.status_label.text()
    assert "needs fetched rows" in dialog.analytics_status_label.text()
    dialog.close()
    parent.close()


def test_launcher_can_create_persistent_industrial_cache_without_report_context(monkeypatch, tmp_path):
    _app()
    db_path = tmp_path / "industrial_cache.sqlite"

    class ParentWindow(QWidget):
        def __init__(self):
            super().__init__()
            self.selected_db_file = None

        def set_db_file(self, db_file):
            self.selected_db_file = db_file

    parent = ParentWindow()
    dialog = IndustrialDataDialog(parent=parent, db_file=None)
    monkeypatch.setattr(
        industrial_data_dialog.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(db_path), "SQLite database (*.db *.sqlite *.sqlite3)"),
    )

    dialog.create_database_file()

    assert parent.selected_db_file is None
    assert dialog.db_file == str(db_path)
    assert dialog.report_db_file is None
    assert dialog.sync_button.isEnabled()
    assert dialog.export_button.isEnabled()
    assert dialog.initialize_button.isEnabled()
    assert not dialog.links_button.isEnabled()
    assert not dialog.refresh_links_button.isEnabled()
    with sqlite_connection_scope(str(db_path)) as conn:
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert "industrial_records" in tables
    assert "report_metadata" not in tables
    dialog.close()
    parent.close()


def test_launcher_rejects_extension_normalized_existing_destination(monkeypatch, tmp_path):
    _app()
    selected = tmp_path / "existing-cache"
    destination = Path(f"{selected}.db")
    destination.write_bytes(b"preserve existing destination")
    warnings = []
    monkeypatch.setattr(
        industrial_data_dialog.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(selected), "SQLite database (*.db *.sqlite *.sqlite3)"),
    )
    monkeypatch.setattr(
        industrial_data_dialog.QMessageBox,
        "warning",
        lambda _parent, _title, message: warnings.append(str(message)),
    )
    dialog = IndustrialDataDialog(db_file=None)
    source = Path(dialog.db_file)
    _populate_industrial_cache(dialog.db_file)
    try:
        dialog.create_database_file()

        assert dialog.cache_target.is_temporary
        assert dialog.db_file == str(source)
        assert source.exists()
        assert destination.read_bytes() == b"preserve existing destination"
        assert warnings and "already exists" in warnings[0]
    finally:
        monkeypatch.setattr(
            industrial_data_dialog.QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Discard,
        )
        dialog.close()


def test_non_temporary_create_uses_no_clobber_backend_for_destination_race(
    monkeypatch,
    tmp_path,
):
    _app()
    active = tmp_path / "active.db"
    IndustrialDataRepository(str(active)).ensure_schema()
    destination = tmp_path / "raced.db"
    raced_bytes = b"appeared after the file picker returned"
    warnings = []
    dialog = IndustrialDataDialog(db_file=str(active))
    monkeypatch.setattr(
        industrial_data_dialog.QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(destination), "SQLite database"),
    )
    monkeypatch.setattr(
        industrial_data_dialog.QMessageBox,
        "warning",
        lambda _parent, _title, message: warnings.append(str(message)),
    )
    real_persist = industrial_data_dialog.persist_temporary_industrial_cache

    def persist_after_race(target, final_destination, **kwargs):
        destination.write_bytes(raced_bytes)
        return real_persist(target, final_destination, **kwargs)

    monkeypatch.setattr(
        industrial_data_dialog,
        "persist_temporary_industrial_cache",
        persist_after_race,
    )
    try:
        dialog.create_database_file()

        assert dialog.db_file == str(active)
        assert destination.read_bytes() == raced_bytes
        assert warnings and "already exists" in warnings[0]
    finally:
        dialog.close()


def test_launcher_initializes_cache_and_opens_owned_child_dialogs(monkeypatch, tmp_path):
    _app()
    opened = []

    class FakeSourcesDialog:
        def __init__(self, parent, *, db_file, config_path):
            opened.append(("sources", parent, db_file, config_path))
            self.config_path = tmp_path / "new_sources.yaml"

        def exec(self):
            opened.append(("sources_exec",))

    class FakeLinkingDialog:
        def __init__(self, parent, *, db_file):
            opened.append(("links", parent, db_file))

        def exec(self):
            opened.append(("links_exec",))

    monkeypatch.setattr(industrial_data_dialog, "IndustrialSourceProfilesDialog", FakeSourcesDialog)
    monkeypatch.setattr(industrial_data_dialog, "IndustrialLinkingDialog", FakeLinkingDialog)
    db_path = str(tmp_path / "metroliza.db")
    dialog = IndustrialDataDialog(db_file=None)
    initial_config_path = dialog.config_path

    dialog.initialize_cache()
    dialog.update_db_file(db_path)
    dialog.initialize_cache()
    dialog.open_sources_dialog()
    dialog.open_links_dialog()

    assert "Industrial cache empty" in dialog.status_label.text()
    assert opened[0] == ("sources", dialog, db_path, initial_config_path)
    assert opened[1] == ("sources_exec",)
    assert dialog.config_path == tmp_path / "new_sources.yaml"
    assert opened[2] == ("links", dialog, db_path)
    assert opened[3] == ("links_exec",)
    dialog.close()


def test_launcher_refresh_links_thread_states(monkeypatch, tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    next_db_path = str(tmp_path / "next-metroliza.db")
    started = []

    class Signal:
        def connect(self, callback):
            self.callback = callback

    class FakeLinkRefreshThread:
        def __init__(self, db_file):
            self.db_file = db_file
            self.summary_ready = Signal()
            self.error_occurred = Signal()
            self.finished = Signal()
            started.append(self)

        def start(self):
            self.started = True

        def isRunning(self):
            return False

    monkeypatch.setattr(industrial_data_dialog, "IndustrialLinkRefreshThread", FakeLinkRefreshThread)
    warnings = []
    monkeypatch.setattr(industrial_data_dialog.QMessageBox, "warning", lambda *args: warnings.append(args))
    dialog = IndustrialDataDialog(db_file=db_path)

    dialog.refresh_links()
    assert started[0].db_file == db_path
    assert started[0].started is True
    assert not dialog.initialize_button.isEnabled()
    assert not dialog.select_database_button.isEnabled()
    assert not dialog.create_database_button.isEnabled()
    assert not dialog.use_temp_button.isEnabled()

    assert dialog.update_db_file(next_db_path) is False
    assert dialog.db_file == db_path
    assert dialog.report_db_file == db_path

    dialog.use_temporary_cache()
    assert dialog.db_file == db_path
    assert dialog.report_db_file == db_path
    assert "finish before changing storage" in dialog.status_label.text()

    summary = SimpleNamespace(accepted_links=2, ambiguous_reports=1, unmatched_reports=3)
    dialog.on_link_refresh_finished(summary)
    assert "2 accepted, 1 ambiguous, 3 unmatched" in dialog.status_label.text()
    assert not dialog.select_database_button.isEnabled()

    dialog.on_link_refresh_error("boom")
    assert "Could not refresh links: boom" in warnings[0][2]
    assert not dialog.select_database_button.isEnabled()

    dialog.on_link_refresh_thread_stopped()
    assert dialog.link_refresh_thread is None
    assert dialog.initialize_button.isEnabled()
    assert dialog.select_database_button.isEnabled()
    assert dialog.update_db_file(next_db_path) is True
    assert dialog.db_file == next_db_path
    dialog.close()


def test_launcher_reports_ready_state_when_cache_has_synced_rows(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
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
    )
    sync_run_id = repository.create_sync_run(source_profile_id=profile.id)
    repository.upsert_industrial_records_from_rows(
        source_profile_id=profile.id,
        source_db_alias=profile.source_db_alias,
        rows=({"source_primary_key": "ROW-1", "raw_record": {"event_id": "ROW-1"}},),
        sync_run_id=sync_run_id,
    )
    repository.finish_sync_run(sync_run_id=sync_run_id, status="succeeded", row_count=1)

    dialog = IndustrialDataDialog(db_file=db_path)

    assert "Industrial cache ready" in dialog.status_label.text()
    assert "CSV Summary ready" in dialog.analytics_status_label.text()
    assert "Source -> Access -> Cache -> CSV Summary" in dialog.workflow_label.text()
    assert "Source: 1 configured" in dialog.workflow_label.text()
    assert "Access: last passed" in dialog.workflow_label.text()
    assert "Cache: 1 row" in dialog.workflow_label.text()
    assert "CSV Summary: ready" in dialog.workflow_label.text()
    assert "Last sync/cache outcome: Assembly MES succeeded, 1 row" in (
        dialog.sync_summary_label.text()
    )
    assert dialog.cache_label.accessibleName() == "Industrial cache readiness"
    assert dialog.workflow_label.accessibleName() == "Industrial workflow status"
    assert dialog.sync_summary_label.accessibleName() == "Industrial last cache outcome"
    assert dialog.analytics_status_label.accessibleName() == "Industrial CSV Summary readiness"
    assert dialog.sync_button.accessibleName() == "Fetch industrial rows into cache"
    dialog.close()


def test_launcher_reports_last_sync_warning_from_cached_diagnostics(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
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
    )
    sync_run_id = repository.create_sync_run(source_profile_id=profile.id)
    repository.finish_sync_run(
        sync_run_id=sync_run_id,
        status="failed",
        row_count=0,
        error_summary="fetch failed password=super-secret",
        diagnostics={"warnings": ["timeout password=also-secret"]},
    )

    dialog = IndustrialDataDialog(db_file=db_path)

    assert "Access: failed" in dialog.workflow_label.text()
    assert "fetch failed password=<redacted>" in dialog.sync_summary_label.text()
    assert "super-secret" not in dialog.sync_summary_label.text()
    assert "also-secret" not in dialog.sync_summary_label.text()
    dialog.close()


def test_industrial_workflow_dialogs_fit_their_initial_heights(tmp_path):
    _app()
    db_path = str(tmp_path / "metroliza.db")
    IndustrialDataRepository(db_path).upsert_source_profile(
        profile_key="assembly_mes",
        profile_name="Assembly MES",
        source_db_alias="assembly_mes",
        database_type="mssql",
        source_object_name="events",
        host="mes.example.invalid",
        port=1433,
        database_name="plantdb",
        allowed_columns=("event_id", "reference", "station"),
    )

    dialogs = [
        IndustrialDataDialog(db_file=db_path),
        IndustrialSourceProfilesDialog(db_file=db_path, config_path=tmp_path / "industrial_sources.yaml"),
        IndustrialSyncDialog(
            db_file=db_path,
            filter_state=IndustrialFilterState(reference_column="reference", references=("REF-1",)),
        ),
        IndustrialExportDialog(
            db_file=db_path,
            filter_state=IndustrialFilterState(reference_column="reference", references=("REF-1",)),
            grouping_state=IndustrialGroupingState(fields=("station",)),
        ),
    ]
    try:
        available = _app().primaryScreen().availableGeometry()
        for dialog in dialogs:
            assert dialog.sizeHint().height() <= dialog.height()
            assert dialog.width() <= available.width()
    finally:
        for dialog in dialogs:
            dialog.close()


def test_reference_paste_parser_accepts_common_user_formats():
    assert parse_reference_values("REF1, REF2;REF3\nREF4 REF5\tREF6") == (
        "REF1",
        "REF2",
        "REF3",
        "REF4",
        "REF5",
        "REF6",
    )
    assert parse_reference_values("REF1 REF1,REF2") == ("REF1", "REF2")


def test_unreadable_temporary_cache_reports_unknown_contents_and_requires_decision(tmp_path, monkeypatch):
    _app()
    monkeypatch.setattr(industrial_data_dialog, "default_industrial_source_config_path",
                        lambda: tmp_path / "sources.yaml")
    dialog = IndustrialDataDialog()
    prompts = []

    def unreadable(_path):
        raise OSError("synthetic unreadable cache")

    def cancel(_parent, _title, message, *_args):
        prompts.append(message)
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(industrial_data_dialog, "disposable_cache_counts", unreadable)
    monkeypatch.setattr(QMessageBox, "question", cancel)
    try:
        dialog._refresh_storage_lifecycle()
        assert not dialog._resolve_temporary_cache_before_discard(dialog.cache_target)
        assert "temporary cache could not be read" in prompts[0]
        assert "temporary cache could not be read" in dialog.storage_lifecycle_label.text()
        assert Path(dialog.db_file).exists()
    finally:
        monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Discard)
        dialog.close()
