"""Saved Reports presets must recover after a read lock without a database change."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3

import pytest

from metroliza.reports.report_typed_filter import _database_stamp
from metroliza.ui import export_dialog
from tests.test_recipe_real_flows import _seed_export_scope
from tests.test_report_planner_integration import wait_until
from tests.test_report_preset_contract import _LEGACY, dialog as dialog


@pytest.mark.parametrize("columns", [(), ("REVISION",)], ids=["sort", "group"])
@pytest.mark.parametrize("retry", ["reselect", "apply"])
def test_locked_preset_can_retry_without_stamp_change(dialog, monkeypatch, qapplication_session, columns, retry):
    database = Path(dialog.db_file)
    _seed_export_scope(database)
    profile = replace(_LEGACY, grouping_columns=columns)
    dialog._store_option_profile(profile, "Save")
    combo = dialog.preset_combobox
    index = combo.findData(profile.profile_id)
    active = dialog._active_preset()
    snapshot = dialog.workspace_context.snapshot
    reader = export_dialog.read_preset_source
    reads = []

    def counted(*args):
        result = reader(*args)
        reads.append(result)
        return result

    monkeypatch.setattr(export_dialog, "read_preset_source", counted)
    with closing(sqlite3.connect(database)) as writer:
        # WAL allows concurrent readers even with BEGIN EXCLUSIVE.
        assert writer.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        stamp = _database_stamp(database)
        writer.execute("BEGIN EXCLUSIVE")
        try:
            combo.setCurrentIndex(index)
            wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
            assert len(reads) == 1 and reads[0].conflicts
            assert dialog._preset_preview.conflicts and "Incompatible" in dialog.preset_preview_label.text()
            assert dialog._preset_preview.retryable and "retry" in dialog.preset_preview_label.text()
            assert not dialog._preset_sources
            assert dialog._active_preset() == active and dialog.workspace_context.snapshot is snapshot
        finally:
            writer.rollback()
    assert _database_stamp(database) == stamp
    if retry == "reselect":
        combo.setCurrentIndex(combo.findData("full_report"))
        combo.setCurrentIndex(index)
    else:
        dialog.apply_preset_button.click()
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert len(reads) == 2
    assert not reads[-1].conflicts and not dialog._preset_preview.conflicts
    assert dialog._active_preset() == active and dialog.workspace_context.snapshot is snapshot
    dialog.apply_preset_button.click()
    assert dialog._active_preset()[1] == profile and dialog.workspace_context.preset_dirty
    assert len(reads) == 2


def test_stable_projection_conflict_survives_reselection_and_apply(dialog, qapplication_session):
    _seed_export_scope(Path(dialog.db_file))
    dialog.set_filter_query("SELECT report_id FROM vw_measurement_export")
    dialog._store_option_profile(_LEGACY, "Save")
    snapshot = dialog.workspace_context.snapshot
    combo = dialog.preset_combobox
    index = combo.findData(_LEGACY.profile_id)
    combo.setCurrentIndex(index)
    wait_until(qapplication_session, dialog.apply_preset_button.isEnabled)
    assert "Missing or ambiguous source columns: SAMPLE_NUMBER" in dialog.preset_preview_label.text()
    assert not dialog._preset_preview.retryable
    combo.setCurrentIndex(combo.findData("full_report"))
    combo.setCurrentIndex(index)
    assert dialog.apply_preset_button.isEnabled() and dialog._preset_task is None
    dialog.apply_preset_button.click()
    assert "not applied" in dialog.preset_preview_label.text()
    assert dialog._preset_task is None and dialog.workspace_context.snapshot is snapshot


def test_extended_locked_code_is_retryable(dialog, monkeypatch):
    from metroliza.reports import report_query_service

    database = Path(dialog.db_file)
    _seed_export_scope(database)

    def locked(*_args):
        error = sqlite3.OperationalError("synthetic message without SQLite keywords")
        error.sqlite_errorcode = sqlite3.SQLITE_LOCKED_SHAREDCACHE
        raise error

    monkeypatch.setattr(report_query_service, "require_export_columns", locked)
    result = export_dialog.read_preset_source(_LEGACY, database, None, ())
    assert result.conflicts and result.retryable
