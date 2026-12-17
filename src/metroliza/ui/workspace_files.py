"""File menu commands for saving and restoring the active Reports workspace."""

from pathlib import Path

from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from metroliza.app.workspace_file import (
    WORKSPACE_FILTER,
    prepare_workspace as _prepare_workspace,
    supports_workspace_filter,
    workspace_filter_query,
)
from metroliza.app.workspace_session import (
    WorkspaceConfiguration,
    WorkspaceSession,
    save_workspace as write_workspace,
)
from metroliza.exporting.export_preset_utils import legacy_surface_name
from metroliza.reports.db import DatabaseSourceChanged
from metroliza.shared.sqlite_paths import SQLITE_FILE_FILTER
from metroliza.ui.analysis_history_dialog import collect_output_consent
from metroliza.ui.confirmations import confirm_change
from metroliza.ui.control_state import set_available
from metroliza.ui.local_file_task import LocalFileTask


class WorkspaceFiles(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.task = None
        self.save_action = window.save_workspace_action
        self.open_action = window.open_workspace_action
        self.saving_snapshot = None
        self.context_at_open = None
        self.filter_at_open = None
        self.session = WorkspaceSession()

    def _start(self, operation, callback, *args):
        set_available(self.open_action, False, "Wait for the current workspace file operation to finish.")
        set_available(self.save_action, False, "Wait for the current workspace file operation to finish.")
        self.task = LocalFileTask(operation, *args)
        self.task.succeeded.connect(callback)
        self.task.failed.connect(self._error)
        self.task.start_owned(self, WorkspaceFiles._finished)

    def _error(self, message):
        self.window.statusBar().clearMessage()
        QMessageBox.warning(self.window, "Workspace file", message)

    def _finished(self, task):
        if self.task is task:
            self.task = None
            set_available(self.open_action, True)
            set_available(self.save_action, True)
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
        if consents is None:
            return
        snapshot = self.window.workspace_context.snapshot
        try:
            config = self._configuration(snapshot)
        except ValueError as exc:
            self._error(str(exc))
            return
        binding = None
        if config.report_grouping_draft is not None or config.report_filter is not None:
            export = self._export_for_database(config.database_file)
            source = getattr(export, "workspace_filter_source", None) if config.report_filter is not None else None
            binding = source or self.window._database_source_binding(config.database_file)
        if config.report_grouping_draft is not None and (
            binding is None or binding.identity is None
            or self.window.get_report_grouping_draft(config.database_file) is None
        ):
            self._error("Select the Reports database again before saving its grouping draft.")
            return
        self.saving_snapshot = snapshot
        self._start(write_workspace, self._saved, path, config, consents, binding)

    def _configuration(self, snapshot):
        draft = self.window.report_grouping_draft
        selection = self._report_filter_for_save(snapshot.database_file)
        options = None
        if selection is not None:
            export = self._export_for_database(snapshot.database_file)
            options = self.session.report_options(
                selection, draft, export.workspace_export_options,
                pending_preview=export.workspace_filter_source is not None and export.workspace_preview_pending,
            )
        saved_page = self.session.configuration.page
        page = saved_page if legacy_surface_name(saved_page) else self.window.navigation_combo.currentData()
        return WorkspaceConfiguration(
            page, snapshot.source_directory, snapshot.database_file,
            draft, selection, options,
        )

    @property
    def dirty(self):
        try:
            config = self._configuration(self.window.workspace_context.snapshot)
        except ValueError:
            config = None
        return self.session.is_dirty(config)

    def _remember(self, session):
        self.session = session
        self.window.recent_locations.record("workspaces", session.filename)
        self.window._refresh_recent_menus()

    def _saved(self, session):
        self.window.workspace_context.mark_saved(self.saving_snapshot)
        self._remember(session)
        notice = " Newer changes are unsaved." if self.dirty else ""
        self.window.statusBar().showMessage(f"Workspace saved to {session.filename}.{notice}", 8000)

    def open(self, selected=None):
        if self.task is not None:
            self.window.statusBar().showMessage("Wait for the current workspace operation to finish.", 5000)
            return
        if not self.window._report_context_change_allowed():
            return
        if selected is None:
            selected, _ = QFileDialog.getOpenFileName(self.window, "Open workspace", "", WORKSPACE_FILTER)
        if selected:
            if self.session.filename is not None and self.dirty and QMessageBox.question(
                self.window, "Open workspace", "Discard unsaved workspace changes and open this file?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            self.context_at_open = self._report_context_token()
            self.filter_at_open = self._export_filter_token(self.window.export_dialog)
            self.window.statusBar().showMessage("Checking workspace inputs…")
            self._start(_prepare_workspace, self._restore, selected)

    def _report_context_token(self):
        return self.window.workspace_context.snapshot.version, self.window.report_grouping_draft

    def _export_for_database(self, database):
        export = self.window.export_dialog
        return export if database and getattr(export, "db_file", None) == database else None

    @staticmethod
    def _export_filter_token(export):
        scope_mode = getattr(export, "_scope_mode", None)
        signature = getattr(export, "_export_draft_signature", None)
        return (id(export), getattr(export, "filter_state", None), getattr(export, "filter_query", None),
                scope_mode() if callable(scope_mode) else None, signature() if callable(signature) else None)

    def _report_filter_for_save(self, database):
        export = self._export_for_database(database)
        selection = getattr(export, "filter_state", None)
        if not supports_workspace_filter(selection):
            return None
        from metroliza.ui.export_dialog import _WHOLE_DATABASE

        if export._scope_mode() == _WHOLE_DATABASE and export.get_filter_query() == workspace_filter_query(selection):
            return selection
        return None

    @staticmethod
    def _filter_restore_blocked(export):
        return export.has_open_scope_editors() or export.df_for_grouping is not None

    def _restore_filter(self, state, source):
        self.window.launch_export_dialog()
        export = self._export_for_database(self.window.db_file)
        if export is None:
            self._error("Could not open Export for the saved database. Open the workspace again to restore the filter.")
            return False
        try:
            export.restore_workspace_filter(workspace_filter_query(state.report_filter), state.report_filter, source)
            if state.export_options is not None:
                export.restore_workspace_options(state.export_options)
        except (DatabaseSourceChanged, OSError, ValueError) as exc:
            self._error(str(exc))
            return False
        return True

    def _restore(self, prepared):
        self.window.statusBar().clearMessage()
        if not prepared.unresolved:
            self._apply(prepared)
            return
        chosen = {}
        accepted = []
        for issue in prepared.diagnostics:
            if not issue.requires_relink:
                continue
            self.window.statusBar().showMessage(f"{issue.name} ({issue.code}). {issue.action}", 10000)
            if issue.code == "changed":
                choice = self._changed_input_choice(issue)
                if choice == "current":
                    accepted.append(issue.field)
                    continue
                if choice != "locate":
                    return
            candidate = self._relink(issue.field, getattr(prepared.state, issue.field))
            if not candidate:
                return
            chosen[issue.field] = candidate
        self._start(prepared.relink, self._apply, chosen, tuple(accepted))

    def _changed_input_choice(self, issue):
        box = QMessageBox(self.window)
        box.setWindowTitle("Workspace input changed")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"The {issue.field} “{issue.name}” has changed since the workspace was saved.\n\n{issue.action}")
        current = box.addButton("Use current content", QMessageBox.ButtonRole.AcceptRole)
        locate = box.addButton("Locate another copy", QMessageBox.ButtonRole.ActionRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        return "current" if clicked is current else "locate" if clicked is locate else "cancel"

    def _relink(self, field, location):
        name = location.name
        if location.directory:
            return QFileDialog.getExistingDirectory(self.window, f"Locate report folder: {name}")
        file_filter = SQLITE_FILE_FILTER if field == "database" else "Report archives (*.zip *.7z *.tar *.gz);;All files (*)"
        selected, _ = QFileDialog.getOpenFileName(self.window, f"Locate {name}", "", file_filter)
        return selected

    def _workspace_unchanged(self):
        version, draft = self._report_context_token()
        opening_version, opening_draft = self.context_at_open
        if version != opening_version or draft is not opening_draft:
            self._error("The current workspace changed while this file was opening. Open it again to apply it.")
            return False
        return True

    def _apply(self, prepared):
        if not self._workspace_unchanged():
            return
        snapshot = self.window.workspace_context.snapshot
        if snapshot.database_file or snapshot.source_directory or self.window.report_grouping_draft is not None:
            if not confirm_change(
                self.window, "Replace current workspace?",
                "Opening this workspace replaces the selected source, database and unsaved grouping draft. "
                "A saved filter replaces the current export filter. The original files stay unchanged.",
            ) or not self._workspace_unchanged():
                return
        state = prepared.state
        database_binding = prepared.database_binding
        if state.report_filter is not None and not self._can_restore_filter(prepared.database, database_binding):
            return
        try:
            session = WorkspaceSession.from_prepared(prepared)
        except (DatabaseSourceChanged, OSError, ValueError) as exc:
            self._error(str(exc))
            return
        use_snapshot = state.report_filter is not None or "database" in prepared.accepted_changes
        settings = {"verified_workspace_source": database_binding} if use_snapshot else {}
        page = "home" if legacy_surface_name(state.page) else state.page
        if self.window.restore_workspace_locations(
            prepared.database, prepared.source, page, report_grouping_draft=state.report_grouping_draft,
            **settings,
        ):
            if state.report_filter is not None and not self._restore_filter(state, database_binding):
                return
            self._remember(session)
            notice = " ".join(f"{issue.name}. {issue.action}" for issue in prepared.diagnostics)
            if prepared.accepted_changes:
                notice += " Results may differ. Save the workspace to keep the current input identities and locations."
            elif session.dirty:
                notice += " Save the workspace to keep relinked locations."
            else:
                context = self.window.workspace_context
                context.mark_saved(context.snapshot)
            notice = " ".join((*state.notices, notice)).strip()
            self.window.statusBar().showMessage(f"Workspace restored. {notice}".strip(), 8000)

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
