"""File menu commands for saving and restoring the active Reports workspace."""

from pathlib import Path

from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from metroliza.app.workspace_file import (
    REPORT_NOK_FILTER,
    WORKSPACE_FILTER,
    prepare_workspace as _prepare_workspace,
    verify_workspace_relinks as _verify_relinks,
    write_workspace,
)
from metroliza.reports.db import DatabaseSourceChanged
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.shared.sqlite_paths import SQLITE_FILE_FILTER
from metroliza.ui.analysis_history_dialog import collect_output_consent
from metroliza.ui.local_file_task import LocalFileTask


_NOK_FILTER_QUERY = build_measurement_filter_query(status_code_values=REPORT_NOK_FILTER.status_code_values)


class WorkspaceFiles(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.task = None
        self.save_action = window.save_workspace_action
        self.open_action = window.open_workspace_action
        self.context_at_open = None
        self.filter_at_open = None

    def _start(self, operation, callback, *args):
        self.open_action.setEnabled(False)
        self.save_action.setEnabled(False)
        self.task = LocalFileTask(operation, *args)
        self.task.succeeded.connect(callback)
        self.task.failed.connect(self._error)
        self.task.start_owned(self, WorkspaceFiles._finished)

    def _error(self, message):
        QMessageBox.warning(self.window, "Workspace file", message)

    def _finished(self, task):
        if self.task is task:
            self.task = None
            self.open_action.setEnabled(True)
            self.save_action.setEnabled(True)
        task.deleteLater()

    def save(self):
        selected, _ = QFileDialog.getSaveFileName(
            self.window, "Save workspace", "", WORKSPACE_FILTER,
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not selected:
            return
        path = Path(selected)
        if path.suffix.lower() != ".metroliza-workspace":
            path = path.with_suffix(".metroliza-workspace")
        try:
            consents = collect_output_consent(self.window, path)
        except OSError as exc:
            self._error(str(exc))
            return
        if consents is not None:
            snapshot = self.window.workspace_context.snapshot
            draft = self.window.report_grouping_draft
            report_filter = self._report_filter_for_save(snapshot.database_file)
            binding = None
            if draft is not None or report_filter is not None:
                export = self._export_for_database(snapshot.database_file)
                source = getattr(export, "workspace_filter_source", None) if report_filter is not None else None
                binding = source or self.window._database_source_binding(snapshot.database_file)
            if draft is not None and (
                binding is None or binding.identity is None
                or self.window.get_report_grouping_draft(snapshot.database_file) is None
            ):
                self._error("Select the Reports database again before saving its grouping draft.")
                return
            self._start(write_workspace, self._saved, path, snapshot,
                        self.window.navigation_combo.currentData(), consents, draft, binding, report_filter)

    def _saved(self, path):
        self.window.statusBar().showMessage(f"Workspace saved to {path}", 8000)

    def open(self):
        if not self.window._report_context_change_allowed():
            return
        selected, _ = QFileDialog.getOpenFileName(self.window, "Open workspace", "", WORKSPACE_FILTER)
        if selected:
            self.context_at_open = self._report_context_token()
            self.filter_at_open = self._export_filter_token(self.window.export_dialog)
            self._start(_prepare_workspace, self._restore, selected)

    def _report_context_token(self):
        return self.window.workspace_context.snapshot.version, self.window.report_grouping_draft

    def _export_for_database(self, database):
        export = self.window.export_dialog
        return export if database and getattr(export, "db_file", None) == database else None

    @staticmethod
    def _export_filter_token(export):
        scope_mode = getattr(export, "_scope_mode", None)
        return (id(export), getattr(export, "filter_state", None), getattr(export, "filter_query", None),
                scope_mode() if callable(scope_mode) else None)

    def _report_filter_for_save(self, database):
        export = self._export_for_database(database)
        if getattr(export, "filter_state", None) != REPORT_NOK_FILTER:
            return None
        from metroliza.ui.export_dialog import _WHOLE_DATABASE

        if export._scope_mode() == _WHOLE_DATABASE and export.get_filter_query() == _NOK_FILTER_QUERY:
            return REPORT_NOK_FILTER
        return None

    @staticmethod
    def _filter_restore_blocked(export):
        return export.has_open_scope_editors() or export.df_for_grouping is not None

    def _restore_filter(self, report_filter, source):
        self.window.launch_export_dialog()
        export = self._export_for_database(self.window.db_file)
        if export is None:
            self._error("Could not open Export for the saved database. Open the workspace again to restore the filter.")
            return False
        try:
            export.restore_workspace_filter(_NOK_FILTER_QUERY, report_filter, source)
        except (DatabaseSourceChanged, OSError, ValueError) as exc:
            self._error(str(exc))
            return False
        return True

    def _restore(self, prepared):
        state, missing, database_binding = prepared
        if not missing:
            self._apply(self._locations(state), state, database_binding)
            return
        chosen = self._locations(state)
        for field in missing:
            location = getattr(state, field)
            candidate = self._relink(field, location)
            if not candidate:
                return
            chosen[field] = candidate
        self._start(_verify_relinks, self._apply_verified, state, chosen)

    @staticmethod
    def _locations(state):
        return {
            name: location.local_path if location else None
            for name, location in (("source", state.source), ("database", state.database))
        }

    def _relink(self, field, location):
        name = location.name
        if location.directory:
            return QFileDialog.getExistingDirectory(self.window, f"Locate report folder: {name}")
        file_filter = SQLITE_FILE_FILTER if field == "database" else "Report archives (*.zip *.7z *.tar *.gz);;All files (*)"
        selected, _ = QFileDialog.getOpenFileName(self.window, f"Locate {name}", "", file_filter)
        return selected

    def _apply_verified(self, result):
        self._apply(*result)

    def _apply(self, selected, state, database_binding):
        version, draft = self._report_context_token()
        opening_version, opening_draft = self.context_at_open
        if version != opening_version or draft is not opening_draft:
            self._error("The current workspace changed while this file was opening. Open it again to apply it.")
            return
        if state.report_filter is not None and not self._can_restore_filter(selected["database"], database_binding):
            return
        if database_binding is not None:
            try:
                database_binding.require(selected["database"])
            except (DatabaseSourceChanged, OSError, ValueError) as exc:
                self._error(str(exc))
                return
        settings = {"verified_workspace_source": database_binding} if state.report_filter is not None else {}
        if self.window.restore_workspace_locations(
            selected["database"], selected["source"], state.page, report_grouping_draft=state.report_grouping_draft,
            **settings,
        ):
            if state.report_filter is not None and not self._restore_filter(state.report_filter, database_binding):
                return
            self.window.statusBar().showMessage("Workspace restored", 6000)

    def _can_restore_filter(self, database, binding):
        if binding is None:
            self._error("The saved Reports filter requires a verified database.")
            return False
        export = self._export_for_database(database)
        if export is None:
            if self.window.export_dialog is None:
                return True
            self._error("Close Export for the other database, then open the workspace again to restore its filter.")
            return False
        if self._export_filter_token(export) != self.filter_at_open:
            self._error("The Reports filter changed while this file was opening. Open it again to apply it.")
            return False
        if self._filter_restore_blocked(export):
            self._error("Close the Report Filters or Grouping editor and clear applied grouping before opening this workspace.")
            return False
        return True
