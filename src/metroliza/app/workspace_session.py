"""Editable workspace configuration and explicit save/recovery operations, independent of Qt."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from metroliza.app.workspace_file import PreparedWorkspace, write_workspace
from metroliza.shared.filter_state import FilterState

if TYPE_CHECKING:
    from metroliza.exporting.contracts import ExportOptions
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_grouping_rules import ReportGroupingPreset


class WorkspaceEditTracker:
    """Track location and preset edits independently of the saved analysis document."""

    def __init__(self) -> None:
        super().__init__()
        self._locations_changed_at = 0
        self._workspace_dirty = False
        self._preset_dirty = False

    @property
    def is_dirty(self) -> bool:
        return self._workspace_dirty or self._preset_dirty

    @property
    def preset_dirty(self) -> bool:
        return self._preset_dirty

    def _locations_edited(self, version: int) -> bool:
        self._locations_changed_at = version
        changed = not self._workspace_dirty
        self._workspace_dirty = True
        return changed

    def _preset_edited(self, *, stored: bool) -> bool:
        if stored or self._preset_dirty:
            return False
        self._preset_dirty = True
        return True

    def _locations_saved(self, saved_version: int, current_version: int) -> bool:
        # A concurrent preset edit advances the version without changing locations.
        # A later location edit, even a round trip, must survive the old save.
        if not self._workspace_dirty or not self._locations_changed_at <= saved_version <= current_version:
            return False
        self._workspace_dirty = False
        return True

    def _preset_saved(self, saved: object, current: object) -> bool:
        if saved is not current or not self._preset_dirty:
            return False
        self._preset_dirty = False
        return True


@dataclass(frozen=True)
class WorkspaceConfiguration:
    page: str = "home"
    source_directory: str | None = None
    database_file: str | None = None
    report_grouping_draft: ReportGroupingPreset | None = None
    report_filter: FilterState | None = None
    export_options: ExportOptions | None = None


class WorkspaceSession:
    """Track configuration changes against the last successfully published document."""

    def __init__(self, configuration=WorkspaceConfiguration(), *, database_binding: SQLiteFileBinding | None = None):
        self.configuration = configuration
        self.database_binding = database_binding
        self.filename: Path | None = None
        self._saved = WorkspaceConfiguration()
        self._inputs_changed = False

    @classmethod
    def from_prepared(cls, prepared: PreparedWorkspace):
        if prepared.unresolved:
            raise ValueError("Relink the unresolved workspace inputs before using this configuration.")
        if prepared.database_binding is not None:
            prepared.database_binding.require(prepared.database)
        state = prepared.state
        original = WorkspaceConfiguration(
            state.page, state.source.path if state.source else None, state.database.path if state.database else None,
            state.report_grouping_draft, state.report_filter, state.export_options,
        )
        current = replace(
            original, source_directory=str(prepared.source) if prepared.source else None,
            database_file=str(prepared.database) if prepared.database else None,
        )
        session = cls(current, database_binding=prepared.database_binding)
        session.filename = prepared.filename
        session._saved = deepcopy(original)
        session._inputs_changed = bool(prepared.accepted_changes)
        return session

    @property
    def dirty(self) -> bool:
        return self.is_dirty(self.configuration)

    def is_dirty(self, configuration: WorkspaceConfiguration | None) -> bool:
        """A shell may pass None for an incomplete edit that cannot be saved yet."""
        return self._inputs_changed or configuration != self._saved

    def report_options(self, selection, draft, read_options, *, pending_preview):
        """Preserve saved intent while restored rules await an explicit preview.

        A filter-only document does not own the editor's local defaults. Previewing
        and applying rules makes the newly selected analysis settings authoritative.
        """
        previous = self.configuration.export_options
        if pending_preview and previous is None:
            return None
        if not selection.ax_values and draft is None and not pending_preview:
            return None
        options = read_options()
        if pending_preview and draft is not None and draft == self.configuration.report_grouping_draft:
            return replace(options, group_analysis_level=previous.group_analysis_level,
                           group_analysis_scope=previous.group_analysis_scope)
        return options

    def update(self, **changes) -> None:
        updated = replace(self.configuration, **changes)
        if updated.database_file != self.configuration.database_file:
            self.database_binding = None
        self.configuration = updated

    def _publish(self, path, consents):
        # Snapshot mutable dashboard choices too. An edit during publication stays dirty.
        config = deepcopy(self.configuration)
        target = write_workspace(
            path, config, config.page, consents, config.report_grouping_draft,
            self.database_binding, config.report_filter, config.export_options,
        )
        return target.absolute(), config

    def save(self, path=None, *, consents=()) -> Path:
        """Supply a path for Save As. Replacement always requires operation-specific consent."""
        target = self.filename if path is None else path
        if target is None:
            raise ValueError("Choose where to save this workspace.")
        self.filename, self._saved = self._publish(target, consents)
        self._inputs_changed = False
        return self.filename

    def save_recovery(self, path) -> Path:
        """Write a separate, new recovery copy on request, preserving the dirty state."""
        if self.filename is not None and Path(path).resolve() == self.filename.resolve():
            raise ValueError("Choose a separate recovery file.")
        target, _ = self._publish(path, ())
        return target


def save_workspace(path, configuration, consents=(), database_binding=None) -> WorkspaceSession:
    """Worker entry point. Return a clean session only after publication succeeds."""
    session = WorkspaceSession(configuration, database_binding=database_binding)
    session.save(path, consents=consents)
    return session
