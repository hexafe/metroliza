from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from PyQt6.QtCore import QByteArray, QCoreApplication, QEvent, QSettings, Qt
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from metroliza.ui.ui_outcomes import (
    SafeQtOutcomePresenter,
    UiArtifact,
    UiIssue,
    UiOutcome,
    UiOutcomeStatus,
)
from metroliza.ui.ui_preferences import UiPreferenceKeyError, UiPreferences
from metroliza.ui.ui_tasks import UiTaskClosePolicy, UiTaskController, UiTaskState
from metroliza.ui.window_coordinator import (
    ModelessWindowSpec,
    WindowContextPolicy,
    WindowCoordinator,
)
from metroliza.ui.workspace_context import WorkspaceContext, WorkspaceField


_APP = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    _APP = QApplication.instance() or _APP or QApplication([])
    return _APP


def _flush_deferred_deletes(app: QApplication) -> None:
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_workspace_context_emits_one_immutable_versioned_snapshot_per_update(tmp_path) -> None:
    context = WorkspaceContext()
    initial = context.snapshot
    snapshots: list[tuple[object, object]] = []
    source_changes: list[tuple[object, int]] = []
    database_changes: list[tuple[object, int]] = []
    context.snapshot_changed.connect(lambda current, previous: snapshots.append((current, previous)))
    context.source_directory_changed.connect(
        lambda value, version: source_changes.append((value, version))
    )
    context.database_file_changed.connect(
        lambda value, version: database_changes.append((value, version))
    )

    source = tmp_path / "reports"
    database = tmp_path / "reports.db"
    current = context.update(source_directory=source, database_file=database)

    assert current.version == 1
    assert current.source_directory == str(source)
    assert current.database_file == str(database)
    assert current.changed_fields(initial) == {
        WorkspaceField.SOURCE_DIRECTORY,
        WorkspaceField.DATABASE_FILE,
    }
    assert snapshots == [(current, initial)]
    assert source_changes == [(str(source), 1)]
    assert database_changes == [(str(database), 1)]
    with pytest.raises(FrozenInstanceError):
        current.version = 10  # type: ignore[misc]

    assert context.update(source_directory=source, database_file=database) is current
    assert len(snapshots) == 1

    cleared = context.clear()
    assert cleared.version == 2
    assert cleared.source_directory is None
    assert cleared.database_file is None


def test_workspace_context_rejects_non_path_values() -> None:
    context = WorkspaceContext()

    with pytest.raises(TypeError, match="Workspace paths"):
        context.set_database_file(123)  # type: ignore[arg-type]


def test_ui_task_controller_cancels_and_completes_exactly_once() -> None:
    controller = UiTaskController(close_policy=UiTaskClosePolicy.CANCEL_AND_DEFER)
    state_changes: list[tuple[UiTaskState, UiTaskState]] = []
    cancellation_requests: list[None] = []
    deferred_requests: list[None] = []
    terminal_outcomes: list[UiOutcome[object]] = []
    close_ready: list[None] = []
    controller.state_changed.connect(
        lambda current, previous: state_changes.append((current, previous))
    )
    controller.cancel_requested.connect(lambda: cancellation_requests.append(None))
    controller.close_deferred.connect(lambda: deferred_requests.append(None))
    controller.terminal.connect(terminal_outcomes.append)
    controller.close_ready.connect(lambda: close_ready.append(None))

    controller.start()
    assert controller.state is UiTaskState.RUNNING
    assert controller.request_close() is False
    assert controller.request_close() is False
    assert controller.state is UiTaskState.CANCEL_REQUESTED
    assert controller.cancellation_requested is True
    assert cancellation_requests == [None]
    assert deferred_requests == [None]

    assert controller.cancel(message="Stopped safely.") is True
    assert controller.cancel(message="Duplicate terminal signal.") is False
    assert controller.succeed("late result") is False
    assert controller.state is UiTaskState.CANCELLED
    assert controller.outcome is terminal_outcomes[0]
    assert controller.outcome is not None
    assert controller.outcome.message == "Stopped safely."
    assert close_ready == [None]
    assert [change[0] for change in state_changes] == [
        UiTaskState.RUNNING,
        UiTaskState.CANCEL_REQUESTED,
        UiTaskState.CANCELLED,
    ]

    controller.reset()
    assert controller.state is UiTaskState.IDLE
    controller.start()
    issue = UiIssue(
        code="validation_failed",
        title="Invalid request",
        message="Review the selected inputs.",
    )
    assert controller.fail(issue) is True
    assert controller.outcome is not None
    assert controller.outcome.status is UiOutcomeStatus.FAILED


def test_ui_task_close_policies_do_not_infer_cancellation() -> None:
    blocked = UiTaskController(close_policy=UiTaskClosePolicy.BLOCK)
    blocked_requests: list[None] = []
    blocked.cancel_requested.connect(lambda: blocked_requests.append(None))
    blocked.start()
    assert blocked.request_close() is False
    assert blocked.state is UiTaskState.RUNNING
    assert blocked_requests == []

    detached = UiTaskController(close_policy=UiTaskClosePolicy.DETACH)
    detached.start()
    assert detached.request_close() is True
    assert detached.state is UiTaskState.RUNNING
    assert detached.succeed("result") is True

    with pytest.raises(RuntimeError, match="terminal"):
        blocked.reset()


def test_ui_outcomes_are_typed_and_require_failed_issue(tmp_path) -> None:
    artifact = UiArtifact(kind="workbook", label="Workbook", path=tmp_path / "report.xlsx")
    outcome = UiOutcome.succeeded(
        {"rows": 12},
        message="Workbook created.",
        artifacts=(artifact,),
    )

    assert outcome.status is UiOutcomeStatus.SUCCEEDED
    assert outcome.artifacts == (artifact,)
    with pytest.raises(ValueError, match="failed UI outcome"):
        UiOutcome(status=UiOutcomeStatus.FAILED)
    with pytest.raises(ValueError, match="either path or uri"):
        UiArtifact(kind="workbook", label="Workbook")


def test_safe_qt_presenter_never_interpolates_exception_copy(qapplication_session, monkeypatch, caplog) -> None:
    raw_exception_copy = "database password TOP-SECRET-RAW"
    issue = UiIssue.unexpected(
        RuntimeError(raw_exception_copy),
        operation="export",
        message="Export could not be completed safely.",
    )
    presented: list[tuple[object, str, str]] = []

    def capture(box):
        from PyQt6.QtWidgets import QLabel

        assert box.findChild(QLabel, "troubleshootingLink")
        presented.append((box.parent(), box.windowTitle(), box.text()))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", capture)

    SafeQtOutcomePresenter().present_issue(issue)

    assert len(presented) == 1
    _parent, title, primary_copy = presented[0]
    assert title == "Could not complete export"
    assert "Export could not be completed safely." in primary_copy
    assert issue.diagnostic_id in primary_copy
    assert raw_exception_copy not in title
    assert raw_exception_copy not in primary_copy
    assert raw_exception_copy not in caplog.text
    assert "cause_type=RuntimeError" in caplog.text


def _settings(path: Path) -> QSettings:
    return QSettings(str(path), QSettings.Format.IniFormat)


def test_ui_preferences_round_trip_typed_ui_only_values(tmp_path) -> None:
    settings_path = tmp_path / "ui.ini"
    preferences = UiPreferences(_settings(settings_path), schema_version=2)
    geometry = QByteArray(b"window-geometry")

    assert preferences.schema_healthy is True
    assert preferences.set("windows/main/geometry", geometry) is True
    assert preferences.set("theme/mode", "system") is True
    assert preferences.set("accessibility/reduce_motion", True) is True

    reloaded = UiPreferences(_settings(settings_path), schema_version=2)
    assert reloaded.get(
        "windows/main/geometry",
        QByteArray(),
        expected_type=QByteArray,
    ) == geometry
    assert reloaded.get("theme/mode", "light", expected_type=str) == "system"
    assert reloaded.get("accessibility/reduce_motion", False, expected_type=bool) is True

    with pytest.raises(UiPreferenceKeyError, match="Sensitive"):
        reloaded.set("presentation/token", "never-store-this")
    with pytest.raises(UiPreferenceKeyError, match="must start"):
        reloaded.set("database/last_path", "not-ui-state")


@pytest.mark.parametrize("schema_marker", ["broken", "²", "8" * 4500], ids=["text", "superscript", "oversized"])
def test_ui_preferences_use_safe_fallback_for_corrupt_schema_and_values(tmp_path, schema_marker) -> None:
    settings_path = tmp_path / "corrupt-ui.ini"
    raw = _settings(settings_path)
    raw.beginGroup("metroliza_ui")
    raw.setValue("_schema_version", schema_marker)
    raw.setValue("v3/theme/mode", {"unexpected": "mapping"})
    raw.setValue("v9/theme/mode", "light")
    raw.endGroup()
    raw.setValue("domain/value", "preserve-me")
    raw.sync()

    preferences = UiPreferences(_settings(settings_path), schema_version=3)
    assert preferences.schema_healthy is False
    assert preferences.stored_schema_version is None
    assert preferences.get("theme/mode", "light", expected_type=str) == "light"

    assert preferences.set("theme/mode", "dark") is True
    assert preferences.schema_healthy is True
    assert preferences.stored_schema_version == 3
    assert preferences.get("theme/mode", "light", expected_type=str) == "dark"
    assert _settings(settings_path).value("metroliza_ui/v9/theme/mode") == "light"
    assert preferences.reset() is True
    assert _settings(settings_path).value("domain/value") == "preserve-me"


def test_ui_preferences_fall_back_on_wrong_value_type(tmp_path) -> None:
    settings_path = tmp_path / "wrong-type.ini"
    UiPreferences(_settings(settings_path))
    raw = _settings(settings_path)
    raw.setValue("metroliza_ui/v1/theme/mode", 42)
    raw.sync()

    reloaded = UiPreferences(_settings(settings_path))
    assert reloaded.get("theme/mode", "system", expected_type=str) == "system"
    assert reloaded.corrupt_keys == ("theme/mode",)



def test_ui_preferences_preserve_an_empty_list_reopened_from_ini(tmp_path):
    settings_path = tmp_path / "empty-favorites.ini"
    # Qt writes empty lists as @Invalid() in an INI file. Start with those
    # real serialized bytes to avoid the same-process QSettings value cache.
    key = "presentation/recipes/favorites_v2"
    settings_path.write_text(
        "[metroliza_ui]\n_schema_version=1\nv1\\presentation\\recipes\\favorites_v2=@Invalid()\n",
        encoding="utf-8",
    )
    preferences = UiPreferences(_settings(settings_path))

    assert preferences.get(key, ["built-in"], expected_type=list) == []
    assert preferences.corrupt_keys == ()


def test_ui_preferences_protect_a_newer_schema_from_write_remove_and_reset(tmp_path):
    settings_path = tmp_path / "newer.ini"
    raw = _settings(settings_path)
    raw.setValue("metroliza_ui/_schema_version", 9)
    raw.setValue("metroliza_ui/v9/theme/mode", "dark")
    raw.setValue("metroliza_ui/v1/theme/mode", "light")
    raw.sync()
    before = settings_path.read_bytes()

    preferences = UiPreferences(_settings(settings_path))
    assert preferences.schema_is_newer and not preferences.schema_healthy
    assert preferences.stored_schema_version == 9
    assert "newer" in preferences.last_error
    assert preferences.get("theme/mode", "system") == "system"
    assert not preferences.set("theme/mode", "system")
    assert not preferences.remove("theme/mode")
    assert not preferences.reset()
    assert settings_path.read_bytes() == before


@pytest.mark.parametrize(("operation", "args"), [
    ("set", ("theme/mode", "system")),
    ("remove", ("theme/mode",)),
    ("reset", ()),
])
def test_ui_preferences_recheck_schema_after_another_instance_upgrades(tmp_path, operation, args):
    settings_path = tmp_path / "upgraded.ini"
    older = UiPreferences(_settings(settings_path), schema_version=1)
    assert older.set("theme/mode", "light")
    newer = UiPreferences(_settings(settings_path), schema_version=2)
    assert newer.set("theme/mode", "dark")
    before = settings_path.read_bytes()

    assert not getattr(older, operation)(*args)
    assert older.schema_is_newer and not older.schema_healthy
    assert older.stored_schema_version == 2
    assert "newer" in older.last_error
    assert older.get("theme/mode", "system") == "system"
    assert settings_path.read_bytes() == before
    assert UiPreferences(_settings(settings_path), schema_version=2).get("theme/mode", "system") == "dark"


def test_ui_preferences_reset_clears_only_the_current_schema(tmp_path):
    settings_path = tmp_path / "reset-ui.ini"
    older = UiPreferences(_settings(settings_path), schema_version=1)
    assert older.set("theme/mode", "light")
    settings = _settings(settings_path)
    settings.setValue("domain/value", "preserve-me")
    settings.sync()
    preferences = UiPreferences(_settings(settings_path), schema_version=2)
    assert preferences.set("theme/mode", "dark")

    assert preferences.reset()
    assert preferences.schema_healthy
    assert preferences.get("theme/mode", "system") == "system"
    reopened = _settings(settings_path)
    assert reopened.value("metroliza_ui/_schema_version", type=int) == 2
    assert reopened.value("metroliza_ui/v1/theme/mode") == "light"
    assert reopened.value("domain/value") == "preserve-me"


_MALFORMED_RECENT_SECTION = b"[metroliza_recent]\n_schema_version=1\ninvalid entry\n"


@pytest.mark.parametrize("outer_group", ["", "session"], ids=["root", "grouped"])
def test_ui_preferences_leaves_marker_absent_in_file_with_malformed_sibling_section(tmp_path, outer_group):
    settings_path = tmp_path / "malformed-recent.ini"
    settings_path.write_bytes(_MALFORMED_RECENT_SECTION)
    settings = _settings(settings_path)
    if outer_group:
        settings.beginGroup(outer_group)

    preferences = UiPreferences(settings)

    assert settings.group() == outer_group
    assert settings_path.read_bytes() == _MALFORMED_RECENT_SECTION
    assert not preferences.schema_healthy
    assert preferences.stored_schema_version is None
    assert "FormatError" in preferences.last_error


@pytest.mark.parametrize(("operation", "args"), [
    ("set", ("theme/mode", "system")),
    ("remove", ("theme/mode",)),
    ("reset", ()),
])
def test_ui_preferences_preserves_a_malformed_sibling_section_on_mutation(tmp_path, operation, args):
    settings_path = tmp_path / "malformed-recent.ini"
    preferences = UiPreferences(_settings(settings_path))
    assert preferences.set("theme/mode", "dark")
    original = settings_path.read_bytes() + b"\n" + _MALFORMED_RECENT_SECTION
    settings_path.write_bytes(original)

    changed = getattr(preferences, operation)(*args)

    assert settings_path.read_bytes() == original
    assert not changed
    assert not preferences.schema_healthy
    assert "FormatError" in preferences.last_error
    assert preferences.get("theme/mode", "system") == "system"


def test_ui_preferences_remembers_grouped_format_error_on_retry(tmp_path):
    settings_path = tmp_path / "malformed-retry.ini"
    settings = _settings(settings_path)
    settings.beginGroup("session")
    preferences = UiPreferences(settings)
    assert preferences.set("theme/mode", "dark")
    original = settings_path.read_bytes() + b"\n" + _MALFORMED_RECENT_SECTION
    settings_path.write_bytes(original)

    for _ in range(2):
        assert not preferences.set("theme/mode", "light")
        assert preferences.last_error == "QSettings status is FormatError."
        assert settings_path.read_bytes() == original


@pytest.mark.parametrize("outer_group", ["", "session"], ids=["root", "grouped"])
def test_ui_preferences_remembers_format_error_in_fresh_store_owner(tmp_path, outer_group):
    settings_path = tmp_path / "malformed-reopened.ini"
    original = b"[metroliza_ui]\n_schema_version=1\nv1\\theme\\mode=dark\n\n" + _MALFORMED_RECENT_SECTION
    settings_path.write_bytes(original)
    first = UiPreferences(_settings(settings_path))
    assert first.last_error == "QSettings status is FormatError."
    alias_parent = tmp_path / "folder"
    alias_parent.mkdir()
    settings = _settings(alias_parent / ".." / settings_path.name)
    if outer_group:
        settings.beginGroup(outer_group)

    reopened = UiPreferences(settings)

    assert settings_path.read_bytes() == original
    assert not reopened.set("theme/mode", "light")
    assert not reopened.remove("theme/mode")
    assert not reopened.reset()
    assert not reopened.schema_healthy
    assert reopened.last_error == "QSettings status is FormatError."
    assert reopened.get("theme/mode", "system") == "system"
    assert settings_path.read_bytes() == original

    other_store = UiPreferences(_settings(tmp_path / "healthy.ini"))
    assert other_store.set("theme/mode", "dark")
    assert other_store.get("theme/mode", "system") == "dark"


@pytest.mark.parametrize("owner_already_observed_error", [False, True], ids=["isolated-scan", "owner-error"])
def test_ui_preferences_attributes_fallback_format_error_to_the_right_store(tmp_path, owner_already_observed_error):
    settings_format = QSettings.Format.IniFormat
    scope = QSettings.Scope.UserScope
    organization = tmp_path.name
    settings = QSettings(settings_format, scope, organization, "Metroliza")
    primary_path = Path(settings.fileName())
    fallback_path = Path(QSettings(settings_format, scope, organization, "").fileName())
    primary_path.parent.mkdir(parents=True, exist_ok=True)
    primary_path.write_bytes(b"[metroliza_ui]\n_schema_version=1\nv1\\theme\\mode=dark\n")
    fallback_contents = b"[metroliza_ui]\nv1\\theme\\contrast=high\n\n" + _MALFORMED_RECENT_SECTION
    fallback_path.write_bytes(fallback_contents)
    if owner_already_observed_error:
        settings.sync()
        settings.allKeys()
        assert settings.status() is QSettings.Status.FormatError

    preferences = UiPreferences(settings)

    if owner_already_observed_error:
        assert not preferences.set("theme/mode", "light")
        assert preferences.last_error == "QSettings status is FormatError."
    else:
        assert preferences.get("theme/mode", "system") == "dark"
        assert preferences.get("theme/contrast", "standard") == "high"
        assert preferences.set("theme/mode", "light")

    explicit_primary = _settings(primary_path)
    explicit_primary.setFallbacksEnabled(False)
    primary = UiPreferences(explicit_primary)
    assert primary.get("theme/mode", "system") == ("dark" if owner_already_observed_error else "light")
    assert primary.set("theme/mode", "system")
    assert fallback_path.read_bytes() == fallback_contents

    if not owner_already_observed_error:
        fallback = UiPreferences(_settings(fallback_path))
        for _ in range(2):
            assert not fallback.set("theme/mode", "dark")
            assert fallback.last_error == "QSettings status is FormatError."
            assert fallback_path.read_bytes() == fallback_contents


@pytest.mark.parametrize("marker", [b"_schema_version=1\n", b""], ids=["valid-marker", "missing-marker"])
def test_main_window_keeps_malformed_preferences_on_disk(tmp_path, qapplication_session, marker):
    from metroliza.ui.main_window import MainWindow

    settings_path = tmp_path / "malformed.ini"
    original = b"[metroliza_ui]\n" + marker + b"v1\\theme\\mode=dark\ninvalid entry\n"
    settings_path.write_bytes(original)
    preferences = UiPreferences(_settings(settings_path))

    assert settings_path.read_bytes() == original
    assert not preferences.schema_healthy
    assert "FormatError" in preferences.last_error
    assert preferences.get("theme/mode", "system") == "system"
    assert not preferences.set("theme/mode", "light")
    assert not preferences.remove("theme/mode")
    assert not preferences.reset()

    window = MainWindow("synthetic", None, ui_preferences=preferences)
    try:
        window.show()
        qapplication_session.processEvents()
        assert window.workspace_notice_label.isVisible()
        assert "could not be restored" in window.workspace_notice_label.text()
        assert window.theme_actions["system"].isChecked()
        assert window.close()
        assert settings_path.read_bytes() == original
    finally:
        window.close()
        window.deleteLater()
        _flush_deferred_deletes(qapplication_session)


@pytest.mark.parametrize(("schema_marker", "notice"), [
    ("²", "could not be restored"), ("8" * 4500, "could not be restored"), (9, "newer version"),
], ids=["superscript", "oversized", "newer"])
def test_main_window_starts_with_defaults_and_does_not_persist_unsafe_preferences(
    tmp_path, qapplication_session, schema_marker, notice,
):
    from metroliza.ui.main_window import MainWindow

    settings_path = tmp_path / "window.ini"
    raw = _settings(settings_path)
    raw.setValue("metroliza_ui/_schema_version", schema_marker)
    raw.setValue("metroliza_ui/v1/theme/mode", "dark")
    raw.setValue("metroliza_ui/v1/presentation/navigation/page", "reports")
    raw.setValue("metroliza_ui/v9/theme/mode", "light")
    raw.setValue("metroliza_recent/_schema_version", 1)
    raw.setValue("metroliza_recent/v1/databases", [str(tmp_path / "private-synthetic.sqlite")])
    raw.sync()
    before = settings_path.read_bytes()

    window = MainWindow("synthetic", None, ui_preferences=UiPreferences(_settings(settings_path)))
    try:
        window.show()
        qapplication_session.processEvents()
        assert window.isVisible() and window.workspace_notice_label.isVisible()
        assert notice in window.workspace_notice_label.text()
        assert "private-synthetic" not in window.workspace_notice_label.text()
        assert window.theme_actions["system"].isChecked()
        assert window.navigation_combo.currentData() == "home"

        window._show_workspace_page("tools")
        assert window.navigation_combo.currentData() == "tools"
        assert window.close()
        assert settings_path.read_bytes() == before
    finally:
        window.close()
        window.deleteLater()
        _flush_deferred_deletes(qapplication_session)


def test_window_coordinator_reuses_and_cleans_modeless_windows(
    qapp: QApplication,
) -> None:
    context = WorkspaceContext(database_file="first.db")
    coordinator = WindowCoordinator(context)
    created: list[QDialog] = []
    opened: list[str] = []
    reused: list[str] = []
    closed: list[str] = []
    coordinator.window_opened.connect(lambda window_id, _widget: opened.append(window_id))
    coordinator.window_reused.connect(lambda window_id, _widget: reused.append(window_id))
    coordinator.window_closed.connect(closed.append)

    def factory(snapshot):
        dialog = QDialog()
        dialog.setProperty("opened_database", snapshot.database_file)
        created.append(dialog)
        return dialog

    coordinator.register_modeless(
        ModelessWindowSpec(
            window_id="export",
            factory=factory,
            context_policy=WindowContextPolicy.CLOSE,
            context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
        )
    )

    first = coordinator.open_modeless("export")
    assert first.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    assert first.property("opened_database") == "first.db"
    assert coordinator.open_modeless("export") is first
    assert len(created) == 1
    assert opened == ["export"]
    assert reused == ["export"]

    context.set_source_directory("reports")
    assert coordinator.get("export") is first
    context.set_database_file("second.db")
    _flush_deferred_deletes(qapp)
    assert coordinator.get("export") is None
    assert closed == ["export"]

    second = coordinator.open_modeless("export")
    assert second is not first
    assert second.property("opened_database") == "second.db"
    assert coordinator.unregister("export") is False
    assert coordinator.close("export") is True
    _flush_deferred_deletes(qapp)
    assert coordinator.unregister("export") is True


def test_window_coordinator_updates_relevant_context_and_reports_failures(
    qapp: QApplication,
) -> None:
    context = WorkspaceContext(database_file="first.db")
    coordinator = WindowCoordinator(context)
    updated_versions: list[int] = []
    update_failures: list[tuple[str, object]] = []
    coordinator.context_update_failed.connect(
        lambda window_id, error: update_failures.append((window_id, error))
    )

    def update_context(widget, snapshot) -> None:
        widget.setProperty("database", snapshot.database_file)
        updated_versions.append(snapshot.version)

    coordinator.open_modeless(
        "monitor",
        lambda _snapshot: QDialog(),
        context_policy=WindowContextPolicy.UPDATE,
        context_fields=frozenset({WorkspaceField.DATABASE_FILE}),
        context_updater=update_context,
    )
    monitor = coordinator.get("monitor")
    assert monitor is not None
    context.set_source_directory("reports")
    assert updated_versions == []
    context.set_database_file("second.db")
    assert monitor.property("database") == "second.db"
    assert updated_versions == [2]

    def fail_update(_widget, _snapshot) -> None:
        raise RuntimeError("update failed")

    coordinator.open_modeless(
        "broken",
        lambda _snapshot: QDialog(),
        context_policy=WindowContextPolicy.UPDATE,
        context_updater=fail_update,
    )
    context.set_database_file("third.db")
    assert len(update_failures) == 1
    assert update_failures[0][0] == "broken"
    assert isinstance(update_failures[0][1], RuntimeError)
    assert coordinator.close_all() == ()
    _flush_deferred_deletes(qapp)
    assert coordinator.open_window_ids == ()
