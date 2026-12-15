"""Typed application workspace state shared by modeless UI surfaces."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from enum import Enum
from typing import TypeAlias

from PyQt6.QtCore import QObject, pyqtSignal

from metroliza.app.workspace_session import WorkspaceEditTracker


PathInput: TypeAlias = str | os.PathLike[str] | None
_UNSET = object()


class WorkspaceField(str, Enum):
    """Fields whose changes may affect an open modeless window."""

    SOURCE_DIRECTORY = "source_directory"
    DATABASE_FILE = "database_file"
    EXPORT_PRESET = "export_preset"


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    """Immutable, monotonically versioned application workspace state."""

    version: int = 0
    source_directory: str | None = None
    database_file: str | None = None
    preset_revision: int = 0

    def changed_fields(self, previous: WorkspaceSnapshot) -> frozenset[WorkspaceField]:
        changed: set[WorkspaceField] = set()
        if self.source_directory != previous.source_directory:
            changed.add(WorkspaceField.SOURCE_DIRECTORY)
        if self.database_file != previous.database_file:
            changed.add(WorkspaceField.DATABASE_FILE)
        if self.preset_revision != previous.preset_revision:
            changed.add(WorkspaceField.EXPORT_PRESET)
        return frozenset(changed)


class WorkspaceContext(QObject, WorkspaceEditTracker):
    """Own workspace state and emit one coherent snapshot per real change."""

    snapshot_changed = pyqtSignal(object, object)
    dirty_changed = pyqtSignal(bool)
    workspace_dirty_changed = pyqtSignal(bool)
    preset_dirty_changed = pyqtSignal(bool)
    source_directory_changed = pyqtSignal(object, int)
    database_file_changed = pyqtSignal(object, int)

    def __init__(
        self,
        *,
        source_directory: PathInput = None,
        database_file: PathInput = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._snapshot = WorkspaceSnapshot(
            version=0,
            source_directory=_normalize_optional_path(source_directory),
            database_file=_normalize_optional_path(database_file),
        )

    @property
    def snapshot(self) -> WorkspaceSnapshot:
        return self._snapshot

    def mark_saved(self, snapshot: WorkspaceSnapshot) -> None:
        """Workspace files acknowledge locations only, even if Export is open."""
        if self._locations_saved(snapshot.version, self._snapshot.version):
            self.workspace_dirty_changed.emit(False)
            if not self.is_dirty:
                self.dirty_changed.emit(False)

    def mark_preset_saved(self, snapshot: WorkspaceSnapshot) -> None:
        if self._preset_saved(snapshot, self._snapshot):
            self.preset_dirty_changed.emit(False)
            if not self.is_dirty:
                self.dirty_changed.emit(False)

    def mark_preset_changed(self, *, stored=False) -> WorkspaceSnapshot:
        """A stored profile revision does not change the active draft's save state."""
        return self._publish(replace(self._snapshot, preset_revision=self._snapshot.preset_revision + 1),
                             stored=stored)

    def update(
        self,
        *,
        source_directory: PathInput | object = _UNSET,
        database_file: PathInput | object = _UNSET,
    ) -> WorkspaceSnapshot:
        """Apply multiple workspace changes under one version increment."""

        previous = self._snapshot
        next_source = (
            previous.source_directory
            if source_directory is _UNSET
            else _normalize_optional_path(source_directory)
        )
        next_database = (
            previous.database_file
            if database_file is _UNSET
            else _normalize_optional_path(database_file)
        )
        if (
            next_source == previous.source_directory
            and next_database == previous.database_file
        ):
            return previous

        return self._publish(replace(previous, source_directory=next_source, database_file=next_database))

    def _publish(self, snapshot: WorkspaceSnapshot, *, stored=False) -> WorkspaceSnapshot:
        previous = self._snapshot
        was_dirty = self.is_dirty
        current = replace(snapshot, version=previous.version + 1)
        self._snapshot = current
        if current.preset_revision != previous.preset_revision:
            if self._preset_edited(stored=stored):
                self.preset_dirty_changed.emit(True)
        elif self._locations_edited(current.version):
            self.workspace_dirty_changed.emit(True)
        if not was_dirty and self.is_dirty:
            self.dirty_changed.emit(True)
        self.snapshot_changed.emit(current, previous)
        if current.source_directory != previous.source_directory:
            self.source_directory_changed.emit(current.source_directory, current.version)
        if current.database_file != previous.database_file:
            self.database_file_changed.emit(current.database_file, current.version)
        return current

    def set_source_directory(self, source_directory: PathInput) -> WorkspaceSnapshot:
        return self.update(source_directory=source_directory)

    def set_database_file(self, database_file: PathInput) -> WorkspaceSnapshot:
        return self.update(database_file=database_file)

    def clear(self) -> WorkspaceSnapshot:
        return self.update(source_directory=None, database_file=None)


def _normalize_optional_path(value: PathInput | object) -> str | None:
    if value is None:
        return None
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str):
        raise TypeError("Workspace paths must be strings, path-like values, or None.")
    return value if value.strip() else None


__all__ = ["PathInput", "WorkspaceContext", "WorkspaceField", "WorkspaceSnapshot"]
