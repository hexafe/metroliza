"""Export dialog UI, export option builders, and completion message helpers."""

from time import monotonic
from dataclasses import replace
from datetime import date

from metroliza.ui.confirmations import confirm_output_replacement
from metroliza.ui.control_state import set_available
from metroliza.app.run_manifest import RunStart, export_manifest
from metroliza.app.version import VERSION_LABEL
from metroliza.shared.progress_status import build_three_line_status
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
from metroliza.shared.sqlite_paths import SQLITE_FILE_FILTER, sqlite_database_path
from metroliza.ui.filter_dialog import FilterDialog
from metroliza.ui.data_grouping import DataGrouping
from metroliza.ui.detached_threads import native_thread_done_now
import metroliza.shared.custom_logger as custom_logger
from metroliza.exporting.export_dialog_service import (
    build_export_completion_diagnostics,
    build_export_completion_message,
    build_export_directory_link_line as build_export_directory_link_line,
    build_export_folder_link_line as build_export_folder_link_line,
    build_export_options_payload as build_export_options_payload,
    build_validated_export_request,
    normalize_excel_export_path,
    normalize_html_dashboard_export_path,
)
from metroliza.exporting.export_outcomes import sanitize_export_diagnostics, derive_export_run_result
from metroliza.exporting.report_export_context import REPORT_SCOPE_KEY, ReportExportScope, export_settings
from metroliza.ui.result_actions import (
    COPY_PATHS_LABEL, LastResultRow, add_result_actions, export_result_files, open_local_link,
)
from metroliza.exporting.output_publication import (
    OutputConsent, conflicting_outputs, free_copy_path, output_paths,
)
from metroliza.exporting.export_preset_utils import (
    build_export_options_for_preset,
    ExportPresetPreview,
    preview_export_preset,
    read_preset_source,
    typed_preset_conflicts,
    get_export_preset_description,
    get_export_preset_id_for_label,
    get_export_preset_ids,
    get_export_preset_label,
    legacy_surface_name,
    load_export_dialog_config,
    migrate_export_dialog_config,
    save_export_dialog_config,
)
from metroliza.charts.dashboard_visual_options import (
    dashboard_visual_group_names_from_grouping_frame,
    dashboard_visual_settings_summary,
    dashboard_visual_swatch_palette,
    normalize_dashboard_visual_settings,
    load_dashboard_visual_settings,
)
from metroliza.shared.path_checks import path_exists, path_is_dir, path_is_file
from PyQt6 import sip
from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import(
    QApplication,
    QDialog,
    QFileDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QComboBox,
    QCheckBox,
    QHBoxLayout,
    QWidget,
    QScrollArea,
    QSizePolicy,
)
import html
import inspect
import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path


try:
    from metroliza.ui.worker_progress_dialog import (
        create_delayed_worker_progress_dialog as create_worker_progress_dialog,
        dismiss_worker_progress_dialog,
    )
except ImportError:  # pragma: no cover - compatibility with lightweight test stubs.
    from metroliza.ui.worker_progress_dialog import create_worker_progress_dialog as _create_worker_progress_dialog

    def create_worker_progress_dialog(parent, *, window_title, initial_status_text, on_cancel, **_kwargs):
        return _create_worker_progress_dialog(
            parent, window_title=window_title, initial_status_text=initial_status_text, on_cancel=on_cancel,
        )

    def dismiss_worker_progress_dialog(dialog, *, rejected: bool = False) -> None:
        if dialog is None:
            return
        close_method = getattr(dialog, "reject" if rejected else "accept", None)
        if callable(close_method):
            close_method()
            return
        close = getattr(dialog, "close", None)
        if callable(close):
            close()
from metroliza.ui.help_menu import attach_help_menu_to_layout, open_manual
from metroliza.shared.safe_bugreport_context import OptionSnapshotKind
from metroliza.ui.shortcuts import apply_dialog_mnemonics, install_button_commands, plain_text, set_mnemonic, visible_shortcut
from metroliza.ui.output_request_summary import (
    assignment_summary, install_output_commands, output_summary, set_output_summary,
    verify_grouping_after_consent,
)
from metroliza.reports.report_query_service import build_measurement_export_query
from metroliza.shared.filter_state import NOT_APPLIED_LABEL, summarize_filter_state
from metroliza.ui.ui_foundation import (
    apply_metroliza_theme,
    configure_accessibility,
    configure_dialog_button_roles,
    configure_window_size,
    info_button,
    path_field,
    section_label,
    separator,
    set_status_variant,
    status_chip,
    update_path_field,
    workflow_action,
)


def _record_export_action(action, *, enabled=None) -> None:
    try:
        _bugreport_recorder.record(action, enabled=enabled)
    except Exception:
        # A local diagnostic must never change export behavior.
        return


def _record_export_option_states(options, *, filters_applied=False, grouping_applied=False) -> None:
    """Best-effort option evidence, restricted to fixed boolean fields."""
    try:
        for action, enabled in (
            (BugReportAction.OPTION_EXPORT_CLOUD, getattr(options, "backend_target", None) == "google"),
            (BugReportAction.OPTION_EXPORT_HTML, bool(getattr(options, "generate_html_dashboard", False))),
            (BugReportAction.OPTION_EXPORT_CONTEXT, bool(getattr(options, "include_industrial_context", False))),
            (BugReportAction.OPTION_HIDE_OK, bool(getattr(options, "hide_ok_results", False))),
            (BugReportAction.OPTION_EXPORT_FILTERS_APPLIED, bool(filters_applied)),
            (BugReportAction.OPTION_EXPORT_GROUPING_APPLIED, bool(grouping_applied)),
            (BugReportAction.OPTION_EXPORT_DASHBOARD_VISUALS_ENABLED,
             bool(getattr(options, "generate_html_dashboard", False))),
        ):
            _bugreport_recorder.record(action, enabled=enabled)
    except Exception:
        # Diagnostics cannot alter whether the requested export starts.
        return


def _record_export_request_options(request):
    """Keep the accepted request's closed flags outside the recent action ring."""
    try:
        options = request.options
        return _bugreport_recorder.record_option_snapshot(
            OptionSnapshotKind.REPORT_EXPORT,
            {
                "cloud": options.backend_target == "google",
                "html": bool(options.generate_html_dashboard),
                "workbook": options.export_target != "html_dashboard",
                "industrial_context": bool(options.include_industrial_context),
                "hide_ok": bool(options.hide_ok_results),
                "summary_sheet": bool(options.generate_summary_sheet),
                "allow_chart_skipping": bool(options.allow_non_essential_chart_skipping),
                "chart_line": options.export_type == "line",
                "chart_scatter": options.export_type == "scatter",
                "filters_applied": bool(getattr(request, "typed_report_scope", None)
                                        or request.filter_query and request.filter_query != DEFAULT_FILTER_QUERY),
                "grouping_applied": request.grouping_df is not None,
                "group_analysis_light": options.group_analysis_level == "light",
                "group_analysis_standard": options.group_analysis_level == "standard",
                "group_scope_single_reference": options.group_analysis_scope == "single_reference",
                "group_scope_multi_reference": options.group_analysis_scope == "multi_reference",
                "preset_fast_diagnostics": options.preset == "fast_diagnostics",
                "preset_full_report": options.preset == "full_report",
                "preset_html_dashboard_only": options.preset == "html_dashboard_only",
            },
        )
    except Exception:
        # Snapshot collection is best effort and does not control the export.
        return


_URL_PATTERN = re.compile(r"((?:https?|file)://[^\s]+)")
DEFAULT_FILTER_QUERY = build_measurement_export_query()
_WHOLE_DATABASE = "whole"
_LAST_IMPORT = "batch"
_STALE_IMPORT = "stale"


def create_export_data_thread(export_request):
    """Create the export worker only when an export actually starts."""
    from metroliza.exporting.export_data_thread import ExportDataThread

    return ExportDataThread(export_request=export_request)


def _reject_progress_dialog_as_terminal(dialog) -> None:
    """Dismiss a worker progress dialog after the worker has already stopped."""
    dismiss_worker_progress_dialog(dialog, rejected=True)


def _batch_scope_label(count):
    return f"Ostatni import ({count})"


def format_message_with_clickable_links(message):
    """Convert plain-text message into rich text with clickable URLs."""
    safe_message = html.escape(str(message or ""))

    def link(match):
        url = match.group(0)
        parsed = QUrl(html.unescape(url))
        label = html.escape(Path(parsed.toLocalFile()).name) if parsed.isLocalFile() else url
        tooltip = f' title="{url}"' if parsed.isLocalFile() else ""
        return f'<a href="{url}"{tooltip}>{label}</a>'

    return _URL_PATTERN.sub(link, safe_message).replace("\n", "<br>")


def handle_export_result_link(parent, url, excel_file=None):
    """Open the named local file; preserve remote/Google link handling."""
    parsed = QUrl(str(url or ""))
    if parsed.isLocalFile():
        open_local_link(parent, parsed.toLocalFile())
    else:
        QDesktopServices.openUrl(parsed)


def _configure_export_result_dialog(dialog, *, level, title, message, diagnostics, report_scope_text=""):
    icon = {
        "error": QMessageBox.Icon.Critical,
        "warning": QMessageBox.Icon.Warning,
    }.get(level, QMessageBox.Icon.Information)
    dialog.setIcon(icon)
    dialog.setWindowTitle(title)
    rendered = format_message_with_clickable_links(message)
    if report_scope_text:
        scope_markup = html.escape(report_scope_text).replace("\n", "<br>")
        rendered = f"{rendered}<br><br>{scope_markup}"
    dialog.setText(rendered)
    if hasattr(dialog, "setTextFormat") and hasattr(Qt, "TextFormat"):
        dialog.setTextFormat(Qt.TextFormat.RichText)
    if hasattr(dialog, "setTextInteractionFlags") and hasattr(Qt, "TextInteractionFlag"):
        dialog.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    if hasattr(dialog, "setStandardButtons"):
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
    if hasattr(dialog, "setEscapeButton"):
        dialog.setEscapeButton(QMessageBox.StandardButton.Ok)
    if diagnostics and hasattr(dialog, "setDetailedText"):
        dialog.setDetailedText(str(diagnostics))


def _add_export_result_actions(dialog, *, excel_file, diagnostics, artifacts=None, show_diagnostic_guide=False):
    button_role = getattr(QMessageBox, "ButtonRole", None)
    if button_role is None or not hasattr(dialog, "addButton"):
        return None, None
    paths = (excel_file,) if artifacts is None else artifacts
    parent = dialog.parent()
    add_result_actions(
        parent, paths, lambda text: dialog.addButton(text, button_role.ActionRole), copy_label=COPY_PATHS_LABEL,
    )
    copy_button = (
        dialog.addButton("Copy diagnostics", button_role.ActionRole)
        if diagnostics
        else None
    )
    if show_diagnostic_guide:
        help_button = dialog.addButton("Diagnostic incidents guide", button_role.ActionRole)
        help_button.clicked.connect(lambda: open_manual(parent, "diagnostic_incidents"))
    return None, copy_button


def _connect_export_result_links(dialog, *, parent, excel_file):
    message_label = (
        dialog.findChild(QLabel, "qt_msgbox_label")
        if hasattr(dialog, "findChild")
        else None
    )
    if not message_label or not hasattr(message_label, "setOpenExternalLinks"):
        return
    message_label.setOpenExternalLinks(False)
    if hasattr(message_label, "linkActivated"):
        message_label.linkActivated.connect(
            lambda link: _open_export_result_link(parent, link, excel_file)
        )


def _name_export_result_controls(dialog):
    if not hasattr(dialog, "buttons"):
        return
    from PyQt6.QtWidgets import QTextEdit

    # Qt owns the localized OK and Show/Hide Details captions.
    details = dialog.findChild(QTextEdit)
    if details is not None:
        details.setAccessibleName("Export diagnostic details")


def _handle_export_result_action(
    dialog,
    *,
    parent,
    excel_file,
    diagnostics,
    open_output_button,
    copy_diagnostics_button,
):
    clicked_button = dialog.clickedButton() if hasattr(dialog, "clickedButton") else None
    if clicked_button is copy_diagnostics_button and diagnostics:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(diagnostics))


def _completed_report_message_kwargs(metadata, run_result, terminal_failure):
    if run_result is None or terminal_failure or run_result.status.value not in {"complete", "complete_with_omissions"}:
        return {}
    scope = metadata.get(REPORT_SCOPE_KEY)
    return {"report_scope_text": scope.completion_text()} if isinstance(scope, ReportExportScope) else {}


def _group_preview_text(preview, paths):
    if preview is None:
        return ""
    suffixes = {path.suffix.lower() for path in paths}
    if suffixes.intersection({".html", ".htm"}):
        return f"{preview.text}\nOpen dashboard and choose Group comparison for full evidence."
    if preview.workbook_sheet_name and ".xlsx" in suffixes:
        return f"{preview.text}\nOpen workbook and go to {preview.workbook_sheet_name} for full evidence."
    return ""


def show_export_result_message(
    parent,
    level,
    title,
    message,
    excel_file=None,
    diagnostics="",
    artifacts=None,
    *,
    modeless=False,
    report_scope_text="",
):
    """Display an export outcome with copyable diagnostics and output actions."""
    diagnostics = sanitize_export_diagnostics(diagnostics)
    show_diagnostic_guide = bool(diagnostics) and level in {"warning", "error"}
    if show_diagnostic_guide:
        message = f"{message}\n\nFor a diagnostic ZIP, use Help > Report a problem… in the main window."
    dialog = QMessageBox(parent)
    _configure_export_result_dialog(
        dialog,
        level=level,
        title=title,
        message=message,
        diagnostics=diagnostics,
        report_scope_text=report_scope_text,
    )
    open_output_button, copy_diagnostics_button = _add_export_result_actions(
        dialog,
        excel_file=excel_file,
        diagnostics=diagnostics,
        artifacts=artifacts,
        show_diagnostic_guide=show_diagnostic_guide,
    )
    if level in {"warning", "error"} and hasattr(dialog, "layout"):
        from metroliza.ui.troubleshooting import add_troubleshooting_link

        add_troubleshooting_link(dialog)
    _connect_export_result_links(dialog, parent=parent, excel_file=excel_file)
    _name_export_result_controls(dialog)
    if modeless:
        from metroliza.ui.workflow_accessibility import return_focus_on_close

        return_focus_on_close(dialog, getattr(parent, "export_button", None))
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        if copy_diagnostics_button is not None:
            copy_diagnostics_button.clicked.connect(lambda: QApplication.clipboard().setText(str(diagnostics)))
        dialog.show()
        return
    dialog.exec()
    if isinstance(dialog, QDialog) and sip.isdeleted(dialog):
        return
    _handle_export_result_action(
        dialog,
        parent=parent,
        excel_file=excel_file,
        diagnostics=diagnostics,
        open_output_button=open_output_button,
        copy_diagnostics_button=copy_diagnostics_button,
    )


def _open_export_result_link(parent, link, excel_file):
    try:
        handle_export_result_link(parent, link, excel_file=excel_file)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("Unable to open export location; error_type=%s", type(exc).__name__)
        try:
            QMessageBox.warning(
                parent,
                "Unable to open file location",
                "Could not open the export location. Check that the output still exists and "
                "try again.",
            )
        except (RuntimeError, TypeError) as warning_error:
            _log_exception(warning_error, context="show export link failure warning", reraise=False)
    except Exception as exc:
        _log_exception(exc, context="open export result link", reraise=False)
        raise


def reveal_file_in_explorer(file_path):
    """Open OS file explorer and highlight exported file when possible."""
    target_path = Path(file_path)
    if not path_exists(target_path):
        raise FileNotFoundError(f"Exported file does not exist: {target_path}")

    if sys.platform.startswith('win'):
        # Windows explorer may return 1 even when the folder opens and the file is selected.
        # Treat 0 and 1 as success to avoid showing a false error dialog.
        completed = subprocess.run(["explorer", "/select,", str(target_path)], check=False)
        if completed.returncode not in (0, 1):
            raise subprocess.CalledProcessError(completed.returncode, completed.args)
        return

    if sys.platform == 'darwin':
        subprocess.run(["open", "-R", str(target_path)], check=True)
        return

    folder = target_path.parent
    opener = shutil.which('xdg-open')
    if opener:
        subprocess.run([opener, str(folder)], check=True)
        return
    raise OSError("Unable to open file explorer on this platform.")




logger = logging.getLogger(__name__)


def _log_exception(exception, *, context, reraise=False):
    if hasattr(custom_logger, "handle_exception") and hasattr(custom_logger, "LOG_ONLY"):
        custom_logger.handle_exception(
            exception,
            behavior=custom_logger.LOG_ONLY,
            logger_name=logger.name,
            context=context,
            reraise=reraise,
        )
        return
    logger.exception("Unhandled exception during %s: %s", context, exception)
    if reraise:
        raise exception


class _InvalidChartFieldError(ValueError):
    def __init__(self, field: QLineEdit):
        self.field = field
        super().__init__(field.accessibleDescription())


class ExportDialog(QDialog):
    """Dialog that gathers export settings and runs export work in a thread.

    Key state includes selected database/output files, optional filter/grouping
    selections, and persisted preset preferences stored in a user config file.
    """

    close_deferral_cancelled = pyqtSignal()
    operation_state_changed = pyqtSignal()
    analysis_completed = pyqtSignal(object)
    database_change_allowed = None
    operation_start_allowed = None
    database_context_transition_active = False

    def __init__(self, parent=None, db_file="", *, workspace_context=None):
        from metroliza.ui.export_option_profiles import ExportOptionProfiles
        from metroliza.ui.workspace_context import WorkspaceContext

        super().__init__(parent)

        self.setWindowTitle("Export")
        if parent is not None and hasattr(parent, "windowIcon"):
            self.setWindowIcon(parent.windowIcon())
        configure_window_size(self, minimum=(700, 430), initial=(760, 700))

        self.db_file = db_file
        self.excel_file = ""
        self._chosen_output_paths = {}
        self._shown_output_path = ""
        self._html_dashboard_preference = False
        self._html_dashboard_forced = False
        self._chart_profile_loaded = False
        self.filter_query = DEFAULT_FILTER_QUERY
        self.filter_state = None
        self._typed_report_scope = None
        self.workspace_filter_source = None
        self.workspace_preview_pending = False
        self.df_for_grouping = None
        self._grouping_rule_source = None
        self._report_grouping_draft = None

        self.filter_window = None
        self.grouping_window = None
        self.export_thread = None
        self._submitted_export_request = None
        self._submitted_source_stamp = None
        self.export_error_message = None
        self._cancel_requested = False
        self._close_requested = False
        self._export_starting = False
        self._report_workspace_busy = False
        self._import_batch = None
        self._grouping_applied = False
        self.config_path = Path.home() / '.metroliza' / '.export_dialog_config.json'
        self.workspace_context = workspace_context or getattr(parent, "workspace_context", None) or WorkspaceContext()
        self._installing_preset = False
        self._preset_preview = ExportPresetPreview()
        self._preset_sources = {}
        self._uncached_preset_result = None
        self._preset_task = None
        self._waiting_for_preset = False
        self._refreshing_preset = False
        self._export_option_profiles = ExportOptionProfiles(workspace_context=self.workspace_context)
        profiles, self._profile_load_warnings = self._export_option_profiles.load_with_diagnostics()
        self.config = self._load_dialog_config()
        self._saved_presets = {profile.profile_id: profile for profile in profiles}
        self.dashboard_visual_settings = load_dashboard_visual_settings()

        self.init_widgets()
        self.init_layout()

    def _connect_preset_edit_signals(self):
        self.finished.connect(self._discard_preset_draft)
        for signal in (
            self.export_type_combobox.activated, self.sort_measurements_combobox.activated,
            self.violin_plot_min_samplesize.textEdited, self.summary_plot_scale.textEdited,
            self.hide_ok_results_checkbox.clicked, self.include_google_sheets_checkbox.clicked,
            self.include_industrial_context_checkbox.clicked, self.generate_html_dashboard_checkbox.clicked,
        ):
            signal.connect(self._preset_edited)
        self.workspace_context.preset_dirty_changed.connect(self._show_preset_dirty)

    def _show_preset_dirty(self, dirty):
        self.save_options_button.setText("Save options as… *" if dirty else "Save options as…")

    def _preference_warning(self, warning):
        if warning not in self._profile_load_warnings:
            self._profile_load_warnings = (*self._profile_load_warnings, warning)
        if hasattr(self, "preset_load_warning_label"):
            self.preset_load_warning_label.setText("\n".join(self._profile_load_warnings))
            self.preset_load_warning_label.show()

    def _read_preset_preference(self):
        """Return the configuration and whether migration is safe on open."""
        try:
            raw = load_export_dialog_config(self.config_path, strict=True)
        except (OSError, ValueError, RecursionError):
            self._preference_warning(
                "Could not read the export preference. The default preset is available. "
                "Applying a preset or exporting will save your selection."
            )
            return migrate_export_dialog_config({})[0], False
        config, changed = migrate_export_dialog_config(raw)
        preset = raw.get("selected_preset", "")
        if "selected_preset" in raw and str(preset).strip().lower() not in get_export_preset_ids():
            guidance = {
                "Group Comparison": "Use Group Analysis in Reports.",
                "BOM Manager": "Keep your database and export JSON with metroliza.app.legacy_bom_export.",
            }.get(legacy_surface_name(preset), "")
            self._preference_warning(
                f"Unrecognized export preset. The default preset is available. {guidance}".strip()
            )
            return config, False
        return config, changed

    def _persist_preference(self, config):
        try:
            save_export_dialog_config(self.config_path, config)
        except (OSError, ValueError, RecursionError):
            self._preference_warning("Could not save your export preference. Apply the preset again to retry.")

    def _load_dialog_config(self):
        config, migrate_now = self._read_preset_preference()
        if migrate_now:
            self._persist_preference(config)
        return config

    def _remember_preset(self, preset):
        # A backup may have been restored after opening the dialog.
        config, _ = self._read_preset_preference()
        self.config = {**config, "selected_preset": preset}
        self._persist_preference(self.config)

    def _save_dialog_config(self):
        """Persist currently selected preset to the user config file."""
        try:
            self._remember_preset(self._base_preset_id(self._active_preset()))
        except Exception as e:
            self.log_and_exit(e)

    def _preset_edited(self):
        if not self._installing_preset:
            self.workspace_context.mark_preset_changed()

    def _check_preset(self, preset, unknown_options=()):
        preset_id, profile = preset
        if profile is None:
            if preset_id not in get_export_preset_ids():
                return ExportPresetPreview(("Unknown base export preset.",))
            conflicts = typed_preset_conflicts(preset_id, getattr(self, "_typed_report_scope", None) is not None)
            if conflicts:
                return ExportPresetPreview(conflicts)
            google = getattr(self, "include_google_sheets_checkbox", None)
            if preset_id == "html_dashboard_only" and google is not None and google.isChecked():
                return ExportPresetPreview(notices=("HTML only turns off Google Sheets because it requires a workbook.",))
            return ExportPresetPreview()
        return preview_export_preset(
            profile, database=self.db_file, filter_query=self.filter_query,
            whole_database=self._scope_mode() == _WHOLE_DATABASE, typed_filter=self._typed_report_scope is not None,
            rule_grouping=self._grouping_rule_source is not None and self._scope_mode() == _WHOLE_DATABASE,
            grouped=self._grouping_is_applied(), editors_open=self.has_open_scope_editors(),
            unknown_options=unknown_options,
            source_reader=read_preset_source if unknown_options else self._preset_source,
        )

    def _preset_source(self, profile, database, filter_query, columns):
        from metroliza.reports.report_typed_filter import _database_stamp
        from metroliza.ui.local_file_task import LocalFileTask

        try:
            if not database or not path_is_file(database):
                return read_preset_source(profile, None, filter_query, columns)
            path = Path(database).resolve()
            key = (profile, path, _database_stamp(path), filter_query)
        except (OSError, ValueError):
            return ExportPresetPreview(("The Reports database is unavailable. Preview again.",))
        if key in self._preset_sources:
            return self._preset_sources[key]
        # One reader per dialog. Rapid selections coalesce to the latest request.
        if self._preset_task is None:
            if self._uncached_preset_result is not None and self._preset_task_key == key:
                return self._uncached_preset_result
            task = LocalFileTask(read_preset_source, profile, path, filter_query, columns)
            self._preset_task = task
            self._preset_task_key = key
            task.succeeded.connect(self._cache_preset_source)
            task.failed.connect(self._preset_read_failed)
            task.start_owned(self, ExportDialog._preset_read_finished)
        return None

    def _cache_preset_source(self, result):
        # Bound retained grouping assignments. The key includes all profile values,
        # since replacing a profile preserves its name-derived ID.
        if not self._waiting_for_preset:
            return
        if result.retryable:
            # Deliver the conflict once without evicting a valid cached preview.
            self._uncached_preset_result = result
            return
        if len(self._preset_sources) >= 8:
            self._preset_sources.pop(next(iter(self._preset_sources)))
        self._preset_sources[self._preset_task_key] = result

    def _preset_read_failed(self, _message):
        self._cache_preset_source(ExportPresetPreview(("Could not preview the Reports database.",)))

    def _preset_read_finished(self, task):
        self._preset_task = None
        task.deleteLater()
        try:
            if self._waiting_for_preset:
                # Resolve the current selection, stamp, query and UI constraints again.
                # A stale result cannot enable Apply or overwrite a newer selection.
                self._preview_selected_preset()
        finally:
            self._uncached_preset_result = None

    def _discard_preset_draft(self):
        # The coordinated Export window owns the draft until it closes.
        self.workspace_context.mark_preset_saved(self.workspace_context.snapshot)
        self._waiting_for_preset = False
        self._refreshing_preset = False
        self._preset_sources.clear()

    def apply_selected_preset(self, *, persist=True):
        """Recheck the proposed scope before changing any active option."""
        required_controls = (
            'export_type_combobox', 'sort_measurements_combobox', 'violin_plot_min_samplesize',
            'summary_plot_scale', 'hide_ok_results_checkbox',
        )
        if any(not hasattr(self, name) for name in required_controls):
            return
        try:
            preset = self._requested_preset()
            preview = self._check_preset(preset)
            if preview is None:
                self._refreshing_preset = True
                self._preview_selected_preset()
                return
            if preview.grouping and preview != self._preset_preview:
                self._preview_selected_preset(checked=preview)
                self._show_preset_feedback(
                    "Preset not applied. The grouping preview changed. Review it and apply again.\n"
                    + self.preset_preview_label.text()
                )
                return
            workspace = self.workspace_context if hasattr(self, "_applied_preset") else None
            self._installing_preset = True
            try:
                applied = preview.apply(lambda grouping: self._install_preset(preset, grouping), workspace)
            finally:
                self._installing_preset = False
            if applied:
                self._preview_selected_preset()
                if persist:
                    self._save_dialog_config()
            feedback = preview.feedback(attempted=True)
            if feedback:
                self._show_preset_feedback(feedback)
            return preview
        except Exception as e:
            self.log_and_exit(e)

    def _install_preset(self, preset, grouping):
        options = self._preset_options(preset)
        violin, scale = self._projected_chart_limits(preset, options)
        self._applied_preset = preset
        self.export_type_combobox.setCurrentText(options['export_type'].title())
        self.sort_measurements_combobox.setCurrentText('Date' if options['sorting_parameter'] == 'date' else 'Sample #')
        self.violin_plot_min_samplesize.setText(violin)
        self.summary_plot_scale.setText(scale)
        self._chart_profile_loaded = True
        self.hide_ok_results_checkbox.setChecked(bool(options['hide_ok_results']))
        self._apply_saved_output_choices(preset)
        if grouping is not None:
            self.set_df_for_grouping(grouping.assignments, rule_source=grouping)
            self.set_grouping_applied(True)
        self._sync_html_dashboard_only_state()

    def init_widgets(self):
        try:
            """Initialize the widgets"""
            self.select_db_label = QLabel("Database:")
            self.select_db_button = QPushButton("Browse")
            self.select_db_button.clicked.connect(self.select_db_file)
            self.select_db_label.setToolTip("Select the database used as the source for this export.")
            self.select_db_button.setToolTip(self.select_db_label.toolTip())

            self.scope_label = QLabel("Zakres raportów")
            self.scope_combobox = QComboBox()
            self.scope_combobox.addItem("Cała baza", _WHOLE_DATABASE)
            self.scope_combobox.setAccessibleName("Export report scope")
            self.scope_combobox.currentIndexChanged.connect(self._refresh_scope_controls)
            self.scope_label.hide()
            self.scope_combobox.hide()

            self.select_filter_label = QLabel(NOT_APPLIED_LABEL)
            self.select_filter_label.setToolTip("Optional export filters for AX, reference, header, or date range.")
            self.filter_button = QPushButton("Edit...")
            self.filter_button.clicked.connect(self.open_filter_window)
            self.filter_button.setToolTip("Edit the optional export filters.")
            self.clear_filter_button = QPushButton("Clear filters")
            self.clear_filter_button.clicked.connect(self.clear_filters)
            self.clear_filter_button.setToolTip("Reset all export filters to the default unfiltered state.")

            self.select_group_label = QLabel("Not applied")
            self.select_group_label.setToolTip("Optional group assignments for grouped export workflows.")
            self.group_button = QPushButton("Edit...")
            self.group_button.clicked.connect(self.open_grouping_window)
            self.group_button.setToolTip("Edit the optional grouping assignments.")
            self.clear_group_button = QPushButton("Clear grouping")
            self.clear_group_button.clicked.connect(self.clear_grouping)
            self.clear_group_button.setToolTip("Reset optional grouping assignments.")

            self.select_excel_label = QLabel("Output workbook:")
            self.select_excel_button = QPushButton("Browse")
            self.select_excel_button.clicked.connect(self.select_excel_file)
            self.select_excel_label.setToolTip("Choose where the exported workbook will be written.")
            self.select_excel_button.setToolTip(self.select_excel_label.toolTip())

            self.export_button = QPushButton("Export")
            set_available(self.export_button, False, "Select a database and output file.")
            self.export_button.clicked.connect(self.show_loading_screen)
            self.export_button.setToolTip("Start exporting")

            self.close_button = QPushButton("Close")
            self.close_button.clicked.connect(self.close)
            self.close_button.setToolTip("Close the export window without starting an export.")
            self.metadata_enrichment_notice_label = QLabel(
                "Metadata enrichment is running. Export will use the current database state."
            )
            self.metadata_enrichment_notice_label.setWordWrap(True)
            self.metadata_enrichment_notice_label.setVisible(False)
            self._refresh_metadata_enrichment_notice()

            self.database_text_label = self._build_path_field(self.db_file)
            self.excel_file_text_label = self._build_path_field(self.excel_file)
            self._set_path_field_value(self.database_text_label, self.db_file)
            self._set_path_field_value(self.excel_file_text_label, self.excel_file)
            self.path_readiness_label = status_chip("", "warning")
            self.request_summary_label = status_chip("", "info")
            self.request_summary_label.setWordWrap(True)
            configure_accessibility(self.request_summary_label, name="Export request scope and outputs")
            self.deliverables_summary_label = status_chip("", "warning")
            self.deliverables_summary_label.setWordWrap(True)
            self.deliverables_summary_label.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )

            # Export preset selector
            self.preset_label = QLabel("Preset:")
            self.preset_combobox = QComboBox()
            for preset_id in get_export_preset_ids():
                self.preset_combobox.addItem(get_export_preset_label(preset_id), preset_id)
            for profile in self._saved_presets.values():
                self._add_saved_preset_choice(profile)
            selected_preset = self.config.get('selected_preset', 'fast_diagnostics')
            self.preset_combobox.setCurrentText(get_export_preset_label(selected_preset))
            self.apply_preset_button = QPushButton("Apply preset")
            self.apply_preset_button.setAutoDefault(False)
            self.apply_preset_button.clicked.connect(self.apply_selected_preset)
            self.save_options_button = QPushButton("Save options as…")
            self.save_options_button.setAutoDefault(False)
            self.save_options_button.clicked.connect(self._save_option_profile)
            self.profile_files_button = QPushButton("Profiles")
            self.profile_files_button.setAutoDefault(False)
            profile_menu = QMenu(self.profile_files_button)
            profile_menu.addAction("Import preset…", self._import_option_profile)
            self.export_profile_action = profile_menu.addAction("Export saved preset…", self._export_option_profile)
            self.profile_files_button.setMenu(profile_menu)
            self.preset_preview_label = status_chip("", "info")
            self.preset_preview_label.setTextFormat(Qt.TextFormat.PlainText)
            self.preset_preview_label.setWordWrap(True)
            self.preset_preview_label.hide()
            self.preset_combobox.currentTextChanged.connect(self._preview_selected_preset)
            self.preset_label.setToolTip(
                "Main plots: exports core charts only.\n"
                "Extended plots: includes additional summary plots and statistics sheets.\n"
                "HTML dashboard only: creates the browser dashboard without an .xlsx workbook."
            )
            self.preset_combobox.setToolTip(self.preset_label.toolTip())

            self.cloud_output_label = QLabel("Cloud output:")
            self.include_google_sheets_checkbox = QCheckBox("Google Sheets")
            self.include_google_sheets_checkbox.setChecked(False)
            google_tooltip = (
                "Keep the local .xlsx workbook and also try to upload and convert it "
                "to Google Sheets."
            )
            self.cloud_output_label.setToolTip(google_tooltip)
            self.include_google_sheets_checkbox.setToolTip(google_tooltip)
            self.google_sheets_info_button = self._build_info_button(google_tooltip)
            self.include_google_sheets_checkbox.stateChanged.connect(
                lambda _state: self._refresh_deliverables_summary()
            )

            self.local_sidecar_label = QLabel("Local sidecar:")
            self.html_dashboard_label = QLabel("")
            self.generate_html_dashboard_checkbox = QCheckBox("HTML dashboard")
            self.generate_html_dashboard_checkbox.setChecked(False)
            html_dashboard_tooltip = (
                "Create a local HTML sidecar for browser-based chart review next to the workbook."
            )
            self.html_dashboard_label.setToolTip(html_dashboard_tooltip)
            self.generate_html_dashboard_checkbox.setToolTip(html_dashboard_tooltip)
            self.html_dashboard_info_button = self._build_info_button(html_dashboard_tooltip)
            self.generate_html_dashboard_checkbox.stateChanged.connect(
                self._on_html_dashboard_preference_changed
            )
            self.dashboard_visuals_label = QLabel("Dashboard style:")
            self.dashboard_visuals_summary_label = status_chip("", "neutral")
            self.dashboard_visuals_button = QPushButton("Change...")
            self.dashboard_visuals_button.setToolTip(
                "Adjust HTML dashboard colors, markers, selected-element opacity, and reference/stat lines."
            )
            self.dashboard_visuals_button.clicked.connect(self.open_dashboard_visual_options)

            self.context_output_label = QLabel("Context:")
            self.include_industrial_context_checkbox = QCheckBox("Industrial context")
            self.include_industrial_context_checkbox.setChecked(False)
            industrial_context_tooltip = (
                "Append cached production context from accepted local links to the measurement "
                "export and add a context worksheet when linked records exist."
            )
            self.context_output_label.setToolTip(industrial_context_tooltip)
            self.include_industrial_context_checkbox.setToolTip(industrial_context_tooltip)
            self.industrial_context_info_button = self._build_info_button(industrial_context_tooltip)
            self.include_industrial_context_checkbox.stateChanged.connect(
                lambda _state: self._refresh_deliverables_summary()
            )

            # Add dropdown list for chart type
            self.export_type_label = QLabel("Chart type:")
            self.export_type_combobox = QComboBox()
            self.export_type_combobox.addItem("Line")
            self.export_type_combobox.addItem("Scatter")
            self.export_type_combobox.setCurrentText("Line")
            chart_type_hint = (
                "Line charts keep sample numbers visible. "
                "Scatter charts number exported parts sequentially from 1."
            )
            self.export_type_label.setToolTip(chart_type_hint)
            self.export_type_combobox.setToolTip(chart_type_hint)

            # Add dropdown list for chart type
            self.sort_measurements_label = QLabel("Sort by:")
            self.sort_measurements_combobox = QComboBox()
            self.sort_measurements_combobox.addItem("Date")
            self.sort_measurements_combobox.addItem("Sample #")
            self.sort_measurements_combobox.setCurrentText("Date")
            self.sort_measurements_label.setToolTip("Use this menu to select how data should be sorted - by date or measurement or sample number")
            self.sort_measurements_combobox.setToolTip("Use this menu to select how data should be sorted - by date or measurement or sample number")

            # Add textbox to set min samplesize for violin plot
            self.violin_plot_min_samplesize_label = QLabel("Violin min n (whole ≥ 2):")
            self.violin_plot_min_samplesize = QLineEdit()
            self.violin_plot_min_samplesize.setPlaceholderText('Min: 2, Default: 6')
            self.violin_plot_min_samplesize_label.setToolTip(
                "Minimum sample count before violin plots are used in Extended plots."
            )
            self.violin_plot_min_samplesize.setToolTip(
                "Minimum sample count before violin plots are used in Extended plots."
            )
            self.violin_plot_min_samplesize.setMaximumWidth(96)

            # Add textbox to set scale for y-axis
            self.summary_plot_scale_label = QLabel("Y-limit x (whole ≥ 0):")
            self.summary_plot_scale = QLineEdit()
            self.summary_plot_scale.setPlaceholderText('Default: 0')
            self.summary_plot_scale_label.setToolTip(
                "Scale factor for expanding summary-plot y-axis limits in Extended plots; 0 keeps automatic limits."
            )
            self.summary_plot_scale.setToolTip(
                "Scale factor for expanding summary-plot y-axis limits in Extended plots; 0 keeps automatic limits."
            )
            self.summary_plot_scale.setMaximumWidth(96)

            self.violin_input_error = status_chip("", "danger")
            self.plot_scale_error = status_chip("", "danger")
            for label in (self.violin_input_error, self.plot_scale_error):
                label.setWordWrap(True)
                label.hide()
            self.violin_plot_min_samplesize.textChanged.connect(self.validate_violin_plot_min_samplesize_input)
            self.summary_plot_scale.textChanged.connect(self.validate_plot_scale_input)
            self.violin_plot_min_samplesize.textChanged.connect(self._preview_builtin_limits)
            self.summary_plot_scale.textChanged.connect(self._preview_builtin_limits)
            self.chart_defaults_button = QPushButton("Use chart defaults")
            self.chart_defaults_button.clicked.connect(self._use_chart_defaults)

            # Add a QCheckBox for "Hide OK results?"
            self.hide_ok_results_checkbox = QCheckBox("Hide OK results")
            self.hide_ok_results_checkbox.setChecked(False)
            self.hide_ok_results_checkbox.setToolTip(
                "When enabled, columns that contain only OK results are hidden from the workbook, not deleted."
            )

            self.advanced_options_container = QWidget()
            advanced_options_layout = QGridLayout(self.advanced_options_container)
            advanced_options_layout.setContentsMargins(0, 0, 0, 0)
            advanced_options_layout.setHorizontalSpacing(12)
            advanced_options_layout.setVerticalSpacing(6)
            advanced_options_layout.addWidget(self.violin_plot_min_samplesize_label, 0, 0)
            advanced_options_layout.addWidget(self.violin_plot_min_samplesize, 0, 1)
            advanced_options_layout.addWidget(self.summary_plot_scale_label, 0, 2)
            advanced_options_layout.addWidget(self.summary_plot_scale, 0, 3)
            advanced_options_layout.addWidget(self.violin_input_error, 1, 0, 1, 2)
            advanced_options_layout.addWidget(self.plot_scale_error, 1, 2, 1, 2)
            advanced_options_layout.addWidget(self.hide_ok_results_checkbox, 2, 0, 1, 2)
            advanced_options_layout.addWidget(self.chart_defaults_button, 2, 2, 1, 2)
            self.advanced_options_container.setVisible(False)

            self.advanced_toggle_button = QPushButton("Show advanced options")
            self.advanced_toggle_button.setCheckable(True)
            self.advanced_toggle_button.toggled.connect(self._toggle_advanced_options)
            self.advanced_toggle_button.setToolTip("Show or hide the rarely needed advanced export options.")

            self.preset_output_section_label = section_label("Source, preset, and destination")
            self.filters_grouping_section_label = section_label("Filters and grouping")
            self.chart_analysis_section_label = section_label("Export configuration")
            self.optional_outputs_section_label = section_label("Deliverables")
            self.advanced_section_label = section_label("Advanced")

            self._set_compact_row_label_widths()
            self._sync_html_dashboard_only_state()
            self._sync_dashboard_visual_controls()
            self._update_export_button_enabled_state()

            self.apply_selected_preset(persist=False)
            self._connect_preset_edit_signals()
        except Exception as e:
            self.log_and_exit(e)

    def init_layout(self):
        try:
            """Initialize the layout"""
            self.layout = QVBoxLayout()
            self.layout.setContentsMargins(8, 8, 8, 8)
            self.layout.setSpacing(8)
            attach_help_menu_to_layout(
                self.layout,
                self,
                [("Export overview manual", 'export_overview'), ("Filtering manual", 'export_filtering'), ("Grouping manual", 'export_grouping'),
                 ("Interpret Group Analysis", "group_analysis")],
            )

            self.content_widget = QWidget()
            content_layout = QGridLayout(self.content_widget)
            content_layout.setContentsMargins(4, 4, 4, 4)
            content_layout.setHorizontalSpacing(12)
            content_layout.setVerticalSpacing(8)
            content_layout.setColumnStretch(1, 1)
            content_layout.setColumnStretch(2, 0)
            content_layout.setColumnStretch(3, 0)

            row = 0
            content_layout.addWidget(self.preset_output_section_label, row, 0, 1, 4)
            row += 1
            content_layout.addWidget(self.preset_label, row, 0)
            content_layout.addWidget(self.preset_combobox, row, 1, 1, 2)
            preset_actions = QHBoxLayout()
            preset_actions.addWidget(self.apply_preset_button)
            preset_actions.addWidget(self.save_options_button)
            preset_actions.addWidget(self.profile_files_button)
            content_layout.addLayout(preset_actions, row, 3)
            row += 1
            content_layout.addWidget(self.preset_preview_label, row, 0, 1, 4)
            row += 1
            self.preset_load_warning_label = status_chip("\n".join(self._profile_load_warnings), "warning")
            self.preset_load_warning_label.setTextFormat(Qt.TextFormat.PlainText)
            content_layout.addWidget(self.preset_load_warning_label, row, 0, 1, 4)
            self.preset_load_warning_label.setVisible(bool(self._profile_load_warnings))

            row += 1
            content_layout.addWidget(self.select_db_label, row, 0)
            content_layout.addWidget(self.database_text_label, row, 1, 1, 2)
            content_layout.addWidget(self.select_db_button, row, 3)

            row += 1
            content_layout.addWidget(self.scope_label, row, 0)
            content_layout.addWidget(self.scope_combobox, row, 1, 1, 3)

            row += 1
            content_layout.addWidget(self.select_excel_label, row, 0)
            content_layout.addWidget(self.excel_file_text_label, row, 1, 1, 2)
            content_layout.addWidget(self.select_excel_button, row, 3)

            row += 1

            row += 1
            content_layout.addWidget(separator(), row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.filters_grouping_section_label, row, 0, 1, 4)

            row += 1
            content_layout.addWidget(QLabel("Filters:"), row, 0)
            content_layout.addWidget(self.select_filter_label, row, 1)
            content_layout.addWidget(self.filter_button, row, 2)
            content_layout.addWidget(self.clear_filter_button, row, 3)

            row += 1
            content_layout.addWidget(QLabel("Grouping:"), row, 0)
            content_layout.addWidget(self.select_group_label, row, 1)
            content_layout.addWidget(self.group_button, row, 2)
            content_layout.addWidget(self.clear_group_button, row, 3)

            row += 1
            content_layout.addWidget(separator(), row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.chart_analysis_section_label, row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.export_type_label, row, 0)
            content_layout.addWidget(self.export_type_combobox, row, 1)
            content_layout.addWidget(self.sort_measurements_label, row, 2)
            content_layout.addWidget(self.sort_measurements_combobox, row, 3)

            row += 1
            content_layout.addWidget(separator(), row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.optional_outputs_section_label, row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.cloud_output_label, row, 0)
            cloud_output_widget = QWidget()
            cloud_output_layout = QHBoxLayout(cloud_output_widget)
            cloud_output_layout.setContentsMargins(0, 0, 0, 0)
            cloud_output_layout.setSpacing(6)
            cloud_output_layout.addWidget(self.include_google_sheets_checkbox)
            cloud_output_layout.addWidget(self.google_sheets_info_button)
            cloud_output_layout.addStretch(1)
            content_layout.addWidget(cloud_output_widget, row, 1, 1, 3)

            row += 1
            content_layout.addWidget(self.local_sidecar_label, row, 0)
            local_sidecar_widget = QWidget()
            local_sidecar_layout = QHBoxLayout(local_sidecar_widget)
            local_sidecar_layout.setContentsMargins(0, 0, 0, 0)
            local_sidecar_layout.setSpacing(6)
            local_sidecar_layout.addWidget(self.generate_html_dashboard_checkbox)
            local_sidecar_layout.addWidget(self.html_dashboard_info_button)
            local_sidecar_layout.addSpacing(8)
            local_sidecar_layout.addWidget(self.dashboard_visuals_label)
            local_sidecar_layout.addWidget(self.dashboard_visuals_summary_label)
            local_sidecar_layout.addWidget(self.dashboard_visuals_button)
            local_sidecar_layout.addStretch(1)
            content_layout.addWidget(local_sidecar_widget, row, 1, 1, 3)

            row += 1
            content_layout.addWidget(self.context_output_label, row, 0)
            context_output_widget = QWidget()
            context_output_layout = QHBoxLayout(context_output_widget)
            context_output_layout.setContentsMargins(0, 0, 0, 0)
            context_output_layout.setSpacing(6)
            context_output_layout.addWidget(self.include_industrial_context_checkbox)
            context_output_layout.addWidget(self.industrial_context_info_button)
            context_output_layout.addStretch(1)
            content_layout.addWidget(context_output_widget, row, 1, 1, 3)

            row += 1
            content_layout.addWidget(self.deliverables_summary_label, row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.advanced_section_label, row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.advanced_toggle_button, row, 0, 1, 4)

            row += 1
            content_layout.addWidget(self.advanced_options_container, row, 0, 1, 4)
            content_layout.setRowStretch(row + 1, 1)

            self.content_scroll_area = QScrollArea()
            self.content_scroll_area.setWidgetResizable(True)
            self.content_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.content_scroll_area.setWidget(self.content_widget)
            self.content_scroll_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.layout.addWidget(self.content_scroll_area, 1)
            self.layout.addWidget(self.request_summary_label)
            self.layout.addWidget(self.path_readiness_label)
            self.layout.addWidget(self.metadata_enrichment_notice_label)
            self.last_result_row = LastResultRow(self, "Last export")
            self.layout.addWidget(self.last_result_row)

            from metroliza.ui.workflow_accessibility import action_footer

            self.save_recipe_button = QPushButton("Zapisz jako recepturę")
            self.save_recipe_button.clicked.connect(self._save_as_recipe)
            self.stop_export_button = QPushButton("Stop export")
            self.stop_export_button.clicked.connect(self._stop_active_export)
            self.stop_export_button.hide()
            self.layout.addLayout(action_footer(
                self.save_recipe_button,
                workflow_action(self.stop_export_button, "stop"),
                workflow_action(self.close_button, "close"),
                workflow_action(self.export_button, "run"),
            ))

            self.setLayout(self.layout)
            self._apply_window_size_constraints()
            apply_metroliza_theme(self)
            configure_dialog_button_roles(
                primary=self.export_button,
                secondary=(
                    self.select_db_button,
                    self.select_excel_button,
                    self.filter_button,
                    self.group_button,
                    self.dashboard_visuals_button,
                ),
                quiet=(
                    self.clear_filter_button,
                    self.clear_group_button,
                    self.advanced_toggle_button,
                    self.close_button,
                ),
            )

            self.setTabOrder(self.preset_combobox, self.apply_preset_button)
            self.setTabOrder(self.apply_preset_button, self.save_options_button)
            self.setTabOrder(self.save_options_button, self.profile_files_button)
            self.setTabOrder(self.profile_files_button, self.select_db_button)
            self.setTabOrder(self.select_db_button, self.scope_combobox)
            self.setTabOrder(self.scope_combobox, self.select_excel_button)
            self.setTabOrder(self.select_excel_button, self.filter_button)
            self.setTabOrder(self.filter_button, self.clear_filter_button)
            self.setTabOrder(self.clear_filter_button, self.group_button)
            self.setTabOrder(self.group_button, self.clear_group_button)
            self.setTabOrder(self.clear_group_button, self.export_type_combobox)
            self.setTabOrder(self.export_type_combobox, self.sort_measurements_combobox)
            self.setTabOrder(self.sort_measurements_combobox, self.include_google_sheets_checkbox)
            self.setTabOrder(self.include_google_sheets_checkbox, self.generate_html_dashboard_checkbox)
            self.setTabOrder(self.generate_html_dashboard_checkbox, self.dashboard_visuals_button)
            self.setTabOrder(self.dashboard_visuals_button, self.include_industrial_context_checkbox)
            self.setTabOrder(self.include_industrial_context_checkbox, self.advanced_toggle_button)
            self.setTabOrder(self.advanced_toggle_button, self.violin_plot_min_samplesize)
            self.setTabOrder(self.violin_plot_min_samplesize, self.summary_plot_scale)
            self.setTabOrder(self.summary_plot_scale, self.chart_defaults_button)
            self.setTabOrder(self.chart_defaults_button, self.hide_ok_results_checkbox)
            self.setTabOrder(self.hide_ok_results_checkbox, self.close_button)
            self.setTabOrder(self.close_button, self.export_button)
            apply_dialog_mnemonics(self, "export")
            install_output_commands(self, self.export_button, self._stop_active_export, self.reject, self.filter_button.click)
            visible_shortcut(self.close_button, "Ctrl+W / Esc")
            visible_shortcut(self.filter_button, "Ctrl+F")
            install_button_commands(self, "export")
            self._configure_accessibility()
        except Exception as e:
            self.log_and_exit(e)

    def _configure_accessibility(self):
        configure_accessibility(self.content_scroll_area, name="Export settings")
        configure_accessibility(self.google_sheets_info_button, name="About Google Sheets output")
        configure_accessibility(self.html_dashboard_info_button, name="About HTML dashboard output")
        configure_accessibility(self.industrial_context_info_button, name="About industrial context")
        configure_accessibility(self.preset_combobox, name="Export preset")
        configure_accessibility(self.profile_files_button, name="Profiles – import or export saved presets")
        configure_accessibility(self.preset_preview_label, name="Proposed export preset changes")
        configure_accessibility(self.select_db_button, name=f"{plain_text(self.select_db_button.text())} for export database")
        configure_accessibility(self.select_excel_button, name=self._output_picker_name())
        configure_accessibility(self.database_text_label, name="Export source database")
        configure_accessibility(self.excel_file_text_label, name=self._output_path_name())
        configure_accessibility(self.filter_button, name=f"{plain_text(self.filter_button.text())} export filters")
        configure_accessibility(self.clear_filter_button, name=f"{plain_text(self.clear_filter_button.text())} for export")
        configure_accessibility(self.group_button, name=f"{plain_text(self.group_button.text())} export grouping")
        configure_accessibility(self.clear_group_button, name=f"{plain_text(self.clear_group_button.text())} for export")
        configure_accessibility(self.export_type_combobox, name="Export chart type")
        configure_accessibility(self.sort_measurements_combobox, name="Export sort order")
        configure_accessibility(self.include_google_sheets_checkbox, name="Create Google Sheets output")
        configure_accessibility(self.generate_html_dashboard_checkbox, name="Create HTML dashboard")
        configure_accessibility(self.dashboard_visuals_button, name="Change... dashboard visuals")
        configure_accessibility(self.include_industrial_context_checkbox, name="Include industrial context")
        configure_accessibility(self.deliverables_summary_label, name="Export deliverables summary")
        configure_accessibility(self.violin_plot_min_samplesize, name="Violin plot minimum sample count")
        configure_accessibility(self.summary_plot_scale, name="Summary plot Y limit scale")

    def _refresh_metadata_enrichment_notice(self):
        if not hasattr(self, "metadata_enrichment_notice_label"):
            return False
        parent = self.parent()
        enrichment_active = (
            parent is not None
            and hasattr(parent, "is_metadata_enrichment_active")
            and parent.is_metadata_enrichment_active()
        )
        self.metadata_enrichment_notice_label.setVisible(bool(enrichment_active))
        return bool(enrichment_active)

    def _build_path_field(self, value):
        return path_field(value)

    def _set_path_field_value(self, field, value, *, empty_text="None selected"):
        if hasattr(field, "setToolTip"):
            update_path_field(field, value, empty_text=empty_text)
            label = "Database:" if field is self.database_text_label else self.select_excel_label.text()
            field.setAccessibleDescription(f"{label} {field.text()}")
            return
        text = str(value or "").strip()
        if hasattr(field, "setText"):
            field.setText(text if text else empty_text)

    def _build_info_button(self, tooltip_text):
        return info_button(tooltip_text, name="Export option information")

    def _set_compact_row_label_widths(self):
        for label in (
            self.preset_label,
            self.select_db_label,
            self.select_excel_label,
            self.export_type_label,
            self.sort_measurements_label,
            self.cloud_output_label,
            self.local_sidecar_label,
            self.context_output_label,
            self.violin_plot_min_samplesize_label,
            self.summary_plot_scale_label,
        ):
            label.setMinimumWidth(120)

    def _toggle_advanced_options(self, expanded):
        self.advanced_options_container.setVisible(bool(expanded))
        self.advanced_toggle_button.setText("Hide advanced options" if expanded else "Show advanced options")
        self.advanced_toggle_button.setAccessibleName(self.advanced_toggle_button.text())
        set_mnemonic(self.advanced_toggle_button, "a")
        self._apply_window_size_constraints()

    def _available_geometry(self):
        screen = self.screen() if hasattr(self, "screen") else None
        if screen is None:
            app = QApplication.instance()
            screen = app.primaryScreen() if app is not None and hasattr(app, "primaryScreen") else None
        if screen is None or not hasattr(screen, "availableGeometry"):
            return None
        return screen.availableGeometry()

    def _apply_window_size_constraints(self):
        size_hint = self.sizeHint()
        content_width = 0
        if hasattr(self, "content_widget") and self.content_widget is not None:
            content_width = self.content_widget.minimumSizeHint().width()
        desired_width = max(720, content_width + 44, size_hint.width())
        initial_width = min(desired_width, 900)
        initial_height = min(max(560, size_hint.height()), 860)
        minimum_width = min(max(700, content_width + 28), 900)
        available = self._available_geometry()
        if available is not None and hasattr(available, "width"):
            bounded_width = max(540, available.width() - 40)
            minimum_width = min(minimum_width, bounded_width)
            initial_width = min(initial_width, bounded_width)
        configure_window_size(
            self,
            minimum=(minimum_width, 430),
            initial=(initial_width, initial_height),
            screen_margin=40,
        )

    def _export_blocker(self, has_database, has_output):
        if not has_database:
            return "Select a database to export."
        if not has_output:
            return "Choose an output file."
        if self._settings_locked():
            return "Wait for Reports or export to finish."
        if self._scope_mode() == _STALE_IMPORT:
            return "The import changed. Choose Whole database or import again."
        if self._preset_pending():
            return "Apply the selected preset before exporting."
        return ""

    def _update_export_button_enabled_state(self):
        has_database = bool(str(getattr(self, "db_file", "") or "").strip())
        has_output = bool(str(getattr(self, "excel_file", "") or "").strip())
        if hasattr(self, "export_button"):
            blocker = self._export_blocker(has_database, has_output)
            set_available(self.export_button, not blocker, blocker)
        self._refresh_path_readiness_state(has_database=has_database, has_output=has_output)
        self._refresh_deliverables_summary(has_database=has_database, has_output=has_output)

    def _requested_preset_id(self):
        combobox = getattr(self, "preset_combobox", None)
        preset_id = getattr(combobox, "currentData", lambda: None)()
        return preset_id or get_export_preset_id_for_label(combobox.currentText() if combobox is not None else "")

    def _requested_preset(self):
        preset_id = self._requested_preset_id()
        return preset_id, self._custom_profile(preset_id)

    def _active_preset(self):
        # A saved profile can be replaced while its previous options are active.
        return getattr(self, "_applied_preset", self._requested_preset())

    def _preset_pending(self):
        return self._requested_preset() != self._active_preset()

    def _selected_preset_options(self):
        return self._preset_options(self._active_preset())

    def _custom_profile(self, preset_id):
        return getattr(self, "_saved_presets", {}).get(preset_id)

    def _base_preset_id(self, preset):
        preset_id, profile = preset
        return profile.base_preset if profile else preset_id

    def _preset_name(self, preset):
        preset_id, profile = preset
        return profile.name if profile else get_export_preset_label(preset_id)

    def _preset_options(self, preset):
        options = build_export_options_for_preset(self._base_preset_id(preset))
        _, profile = preset
        if profile:
            options.update(profile.chart_options())
            options["export_type"] = profile.export_type.strip().lower()
            options["sorting_parameter"] = profile.sorting_parameter.strip().lower()
        return options

    def _add_saved_preset_choice(self, profile):
        label = f"{profile.name} (saved)"
        index = self.preset_combobox.findData(profile.profile_id)
        if index == -1:
            self.preset_combobox.addItem(label, profile.profile_id)
        else:
            self.preset_combobox.setItemText(index, label)

    def _apply_saved_output_choices(self, preset):
        _, profile = preset
        if profile:
            self._html_dashboard_preference = profile.local_html
            self.include_google_sheets_checkbox.setChecked(profile.google_sheets)
            self.include_industrial_context_checkbox.setChecked(profile.industrial_context)

    def _projected_chart_limits(self, preset, options):
        _, profile = preset
        use_profile = not getattr(self, "_chart_profile_loaded", False) or profile is not None
        violin = self.violin_plot_min_samplesize.text()
        scale = self.summary_plot_scale.text()
        return (
            str(options["violin_plot_min_samplesize"])
            if use_profile or self._chart_integer_is_valid(violin, 2) else violin,
            str(options["summary_plot_scale"])
            if use_profile or self._chart_integer_is_valid(scale, 0) else scale,
        )

    def _show_preset_feedback(self, message):
        self.preset_preview_label.setText(message)
        self.preset_preview_label.setAccessibleDescription(message)
        self.preset_preview_label.setVisible(True)

    def _preview_builtin_limits(self):
        # A saved profile supplies its own values. Do not query its source on each keystroke.
        if self._requested_preset()[1] is None:
            self._preview_selected_preset()

    def _preview_selected_preset(self, _label=None, *, checked=None):
        preview = getattr(self, "preset_preview_label", None)
        if preview is None or self._installing_preset:
            return
        requested = self._requested_preset()
        pending = self._preset_pending()
        if _label is not None:
            self._refreshing_preset = False
        self._waiting_for_preset = False
        if pending:
            options = self._preset_options(requested)
            description = get_export_preset_description(self._base_preset_id(requested))
            sort = "Date" if options["sorting_parameter"] == "date" else "Sample number"
            hide_ok = "On" if options["hide_ok_results"] else "Off"
            violin, scale = self._projected_chart_limits(requested, options)
            limits = (f"Violin min n: {violin}. Y-limit x: {scale}."
                      if self._chart_integer_is_valid(violin, 2) and self._chart_integer_is_valid(scale, 0)
                      else "Current chart limits need correction before exporting.")
            result = checked or self._check_preset(requested)
            self._waiting_for_preset = result is None
            self._preset_preview = result or ExportPresetPreview(notices=("Checking the Reports database…",))
            feedback = self._preset_preview.feedback()
            if self._refreshing_preset and result is not None:
                self._refreshing_preset = False
                feedback = "Preset not applied. The source preview changed. Review it and apply again. " + feedback
            self._show_preset_feedback(
                f"Active preset: {self._preset_name(self._active_preset())}. {description}\n"
                f"Chart type: {options['export_type'].title()}. Sort by: {sort}. "
                f"Hide OK-only columns: {hide_ok}. {limits}"
                + self._saved_output_description(requested)
                + ("\n" + feedback if feedback else "")
            )
        else:
            preview.hide()
            self._preset_preview = ExportPresetPreview()
        set_available(
            self.apply_preset_button, pending and not self._waiting_for_preset,
            "Wait for the Reports database preview to finish." if self._waiting_for_preset else "Choose a different preset first.",
        )
        set_available(self.save_options_button, not pending, "Apply the selected preset before saving options.")
        set_available(self.export_profile_action, requested[1] is not None, "Select a saved export profile.")
        self._update_export_button_enabled_state()

    def _saved_output_description(self, preset):
        _, profile = preset
        if profile is None:
            return ""
        columns = ", ".join(profile.grouping_columns)
        grouping = self._preset_preview.grouping
        if grouping is not None:
            columns += f" ({len(grouping.group_descriptors)} groups, {len(grouping.assignments)} reports)"
        return (
            f"\nOptional HTML: {'On' if profile.local_html else 'Off'}. "
            f"Google Sheets: {'On' if profile.google_sheets else 'Off'}. "
            f"Industrial context: {'On' if profile.industrial_context else 'Off'}."
            + (f"\nGroup by: {columns}." if columns else "")
        )

    def _save_option_profile(self):
        from PyQt6.QtWidgets import QInputDialog
        from metroliza.ui.export_option_profiles import ExportOptionProfile

        invalid_field = self._first_chart_error_field()
        if invalid_field is not None:
            self.advanced_toggle_button.setChecked(True)
            invalid_field.setFocus()
            return
        name, accepted = QInputDialog.getText(self, "Save export options", "Profile name")
        if not accepted:
            return
        profile = ExportOptionProfile(
            name.strip(), self._base_preset_id(self._active_preset()),
            self.export_type_combobox.currentText().lower(),
            self.sort_measurements_combobox.currentText().lower(),
            int(self.violin_plot_min_samplesize.text()), int(self.summary_plot_scale.text()),
            self.hide_ok_results_checkbox.isChecked(), self._html_dashboard_preference,
            self.include_google_sheets_checkbox.isChecked(), self.include_industrial_context_checkbox.isChecked(),
            grouping_columns=getattr(self._grouping_rule_source, "grouping_columns", ()),
        )
        if self._store_option_profile(profile, "Save export options"):
            if self._active_preset()[0] == profile.profile_id:
                self._applied_preset = (profile.profile_id, profile)
            self._preview_selected_preset()
            self.workspace_context.mark_preset_saved(self.workspace_context.snapshot)
            self._show_preset_feedback(f"Saved profile: {profile.name}.")

    def _store_option_profile(self, profile, title, *, portable=False):
        from metroliza.ui.export_option_profiles import match_imported_export_profile_name

        try:
            saved_profiles = self._export_option_profiles.load()
            if portable:
                try:
                    profile = match_imported_export_profile_name(profile, saved_profiles)
                except ValueError as exc:
                    QMessageBox.warning(self, title, str(exc))
                    return None
            profile.validate()
            profile_id = profile.profile_id
            existing = next((saved for saved in saved_profiles if saved.profile_id == profile_id), None)
            if existing is not None and existing != profile and QMessageBox.question(
                self, "Replace profile?", "Replace the existing profile with this name? Its previous settings will be lost.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return None
            if existing != profile:
                self._export_option_profiles.save(profile)
        except ValueError as exc:
            QMessageBox.warning(self, title, str(exc))
            return None
        except OSError:
            QMessageBox.warning(self, title, "Could not save this profile. Check its name and settings.")
            return None
        self._saved_presets[profile_id] = profile
        self._add_saved_preset_choice(profile)
        return profile

    def _import_option_profile(self):
        from metroliza.ui.export_option_profiles import UnsupportedProfileOptions, read_export_option_profile

        if self._settings_locked():
            return
        title = "Import export preset"
        path, _ = QFileDialog.getOpenFileName(self, title, "", "Metroliza export profiles (*.json)")
        if not path or self._settings_locked():
            return
        try:
            profile = read_export_option_profile(path)
        except UnsupportedProfileOptions as exc:
            # Unknown fields are never imported, even if the remaining settings
            # are valid. Show the complete preview and keep the refusal visible.
            preview = self._check_preset((exc.profile.profile_id, exc.profile), exc.diagnostics)
            self._show_preset_feedback(preview.feedback())
            QMessageBox.warning(self, title, "Only supported settings can be imported. " + preview.feedback())
            self._show_preset_feedback(preview.feedback(attempted=True))
            return
        except OSError:
            QMessageBox.warning(self, title, "Could not read the export profile file.")
            return
        except ValueError as exc:
            QMessageBox.warning(self, title, str(exc))
            self._show_preset_feedback(f"Preset not applied. {exc}")
            return
        profile = self._store_option_profile(profile, title, portable=True)
        if profile is not None:
            index = self.preset_combobox.findData(profile.profile_id)
            if self.preset_combobox.currentIndex() == index:
                self._preview_selected_preset()
            else:
                self.preset_combobox.setCurrentIndex(index)
            if not self._preset_pending():
                self._show_preset_feedback("Profile is already saved.")

    def _export_option_profile(self):
        from metroliza.ui.export_option_profiles import write_export_option_profile

        if self._settings_locked():
            return
        _, profile = self._requested_preset()
        if profile is None:
            return
        title = "Export saved preset"
        path, _ = QFileDialog.getSaveFileName(
            self, title, "Export-profile.json", "Metroliza export profiles (*.json)", "",
            QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path or self._settings_locked():
            return
        if Path(path).suffix.lower() != ".json":
            QMessageBox.warning(self, title, "Use a .json file name for the export profile.")
            return
        try:
            if not confirm_output_replacement(self, path) or self._settings_locked():
                return
            write_export_option_profile(path, profile)
        except ValueError as exc:
            QMessageBox.warning(self, title, str(exc))
        except OSError:
            QMessageBox.warning(self, title, "Could not save the export profile file.")

    def _is_html_dashboard_only(self):
        return self._selected_preset_options().get("export_target") == "html_dashboard"

    def _output_path_name(self):
        return f"{self.select_excel_label.text().rstrip(':')} – export path"

    def _output_picker_name(self):
        target = "standalone HTML dashboard" if self._is_html_dashboard_only() else "output workbook"
        return f"{plain_text(self.select_excel_button.text())} for {target}"

    def _grouping_is_applied(self):
        if self._scope_mode() != _WHOLE_DATABASE:
            return False
        if bool(getattr(self, "_grouping_applied", False)):
            return True
        label = getattr(self, "select_group_label", None)
        label_text = ""
        if label is not None and hasattr(label, "text"):
            label_text = str(label.text() or "")
        elif label is not None and hasattr(label, "value"):
            label_text = str(label.value or "")
        return label_text.strip().lower() == "applied"

    def _set_output_path(self, path, *, remember=False):
        if remember:
            self._chosen_output_paths[self._is_html_dashboard_only()] = path
        self.excel_file = self._shown_output_path = path
        if hasattr(self, "excel_file_text_label"):
            self._set_path_field_value(self.excel_file_text_label, path)

    def _coerce_output_path_for_mode(self):
        if not getattr(self, "excel_file", "") and not getattr(self, "_chosen_output_paths", {}):
            return
        html_only = self._is_html_dashboard_only()
        if self.excel_file and (self.excel_file != self._shown_output_path or not self._chosen_output_paths):
            external_path = Path(self.excel_file)
            self._chosen_output_paths[external_path.suffix.lower() == ".html"] = external_path
        path = self._chosen_output_paths.get(html_only)
        other = self._chosen_output_paths.get(not html_only)
        if path is None and other is not None:
            if html_only:
                stem = other.stem if other.stem.endswith("_dashboard") else f"{other.stem}_dashboard"
                path = other.with_name(f"{stem}.html")
            else:
                path = other.with_name(f"{other.stem.removesuffix('_dashboard') or 'export'}.xlsx")
        self._set_output_path(path or "")

    def _on_html_dashboard_preference_changed(self, _state):
        if not self._html_dashboard_forced:
            self._html_dashboard_preference = self.generate_html_dashboard_checkbox.isChecked()
        self._sync_dashboard_visual_controls()
        self._refresh_deliverables_summary()

    def _sync_html_dashboard_only_state(self, _checked=None):
        html_only = self._is_html_dashboard_only()
        grouped = self._grouping_is_applied()
        if hasattr(self, "generate_html_dashboard_checkbox"):
            forced = html_only or grouped
            # Keep forced changes separate from the optional sidecar choice.
            self._html_dashboard_forced = True
            self.generate_html_dashboard_checkbox.setChecked(forced or self._html_dashboard_preference)
            self._html_dashboard_forced = forced
            if hasattr(self.generate_html_dashboard_checkbox, "setEnabled"):
                set_available(
                    self.generate_html_dashboard_checkbox, not forced,
                    "This output mode requires an HTML dashboard.",
                )
            tooltip = (
                "Grouping requires the HTML dashboard to include Group Analysis."
                if grouped and not html_only
                else "HTML-only output requires the dashboard." if html_only
                else "Create a local HTML sidecar for browser-based chart review next to the workbook."
            )
            self.generate_html_dashboard_checkbox.setToolTip(tooltip)
        if hasattr(self, "include_google_sheets_checkbox"):
            if html_only:
                self.include_google_sheets_checkbox.setChecked(False)
            if hasattr(self.include_google_sheets_checkbox, "setEnabled"):
                set_available(
                    self.include_google_sheets_checkbox, not html_only,
                    "Choose workbook output to enable Google Sheets.",
                )
        if hasattr(self, "select_excel_label"):
            self.select_excel_label.setText("Dashboard:" if html_only else "Output workbook:")
            self.select_excel_label.setToolTip(
                "Choose where the standalone HTML dashboard will be written."
                if html_only
                else "Choose where the exported workbook will be written."
            )
        if hasattr(self, "select_excel_button"):
            self.select_excel_button.setToolTip(self.select_excel_label.toolTip())
            configure_accessibility(self.select_excel_button, name=self._output_picker_name())
        self._coerce_output_path_for_mode()
        if hasattr(self, "excel_file_text_label"):
            self.excel_file_text_label.setAccessibleName(self._output_path_name())
            self.excel_file_text_label.setAccessibleDescription(
                f"{self.select_excel_label.text()} {self.excel_file_text_label.text()}"
            )
        self._sync_dashboard_visual_controls()
        self._update_export_button_enabled_state()

    def _refresh_path_readiness_state(self, *, has_database=None, has_output=None):
        label = getattr(self, "path_readiness_label", None)
        if label is None:
            return
        if self.export_thread is not None:
            label.setText("Stopping export…" if self._cancel_requested else
                          "Generating export. Use Stop export or Ctrl+Shift+S to request cancellation.")
            return
        if self._report_workspace_busy:
            label.setText("Reports is using this database. Wait for the operation to finish before exporting.")
            set_status_variant(label, "warning")
            return
        if self._scope_mode() == _STALE_IMPORT:
            label.setText("The last import changed. Choose the report scope again before exporting.")
            set_status_variant(label, "warning")
            return
        if has_database is None:
            has_database = bool(str(getattr(self, "db_file", "") or "").strip())
        if has_output is None:
            has_output = bool(str(getattr(self, "excel_file", "") or "").strip())

        output_label = "HTML dashboard" if self._is_html_dashboard_only() else "output workbook"
        if has_database and has_output and self._preset_pending():
            label.setText("Apply the selected preset to enable export.")
            set_status_variant(label, "warning")
            return
        if has_database and has_output:
            label.setText(f"Database and {output_label} selected. Ready for export.")
            set_status_variant(label, "success")
            return
        if has_database:
            label.setText(f"Select an {output_label} path to enable export.")
            set_status_variant(label, "warning")
            return
        if has_output:
            label.setText("Select a database file to enable export.")
            set_status_variant(label, "warning")
            return
        label.setText(f"Select both a database file and {output_label} path to enable export.")
        set_status_variant(label, "warning")

    def _summary_path_name(self, value, *, missing_label):
        text = str(value or "").strip()
        if not text:
            return missing_label
        try:
            return Path(text).name or text
        except (TypeError, ValueError):
            return text

    def _refresh_deliverables_summary(self, *, has_database=None, has_output=None):
        label = getattr(self, "deliverables_summary_label", None)
        if label is None:
            return
        db_file = getattr(self, "db_file", "")
        output_file = getattr(self, "excel_file", "")
        if has_database is None:
            has_database = bool(str(db_file or "").strip())
        if has_output is None:
            has_output = bool(str(output_file or "").strip())

        html_only = self._is_html_dashboard_only()
        grouped = self._grouping_is_applied()
        html_checkbox = getattr(self, "generate_html_dashboard_checkbox", None)
        google_checkbox = getattr(self, "include_google_sheets_checkbox", None)
        industrial_checkbox = getattr(self, "include_industrial_context_checkbox", None)
        html_checked = bool(html_checkbox is not None and html_checkbox.isChecked())
        google_checked = bool(google_checkbox is not None and google_checkbox.isChecked())
        industrial_checked = bool(industrial_checkbox is not None and industrial_checkbox.isChecked())

        output_kind = "Dashboard" if html_only else "Output workbook"
        db_summary = self._summary_path_name(db_file, missing_label="not selected")
        output_summary = self._summary_path_name(output_file, missing_label="not selected")
        preset_summary = self._preset_name(self._active_preset())

        if html_only:
            html_summary = "standalone"
            google_summary = "off (dashboard only)"
        else:
            html_enabled = html_checked or grouped
            html_summary = "on (grouping)" if grouped else ("on" if html_enabled else "off")
            google_summary = "on" if google_checked else "off"

        summary_parts = [
            f"Database: {db_summary}",
            f"{output_kind}: {output_summary}",
            f"Preset: {preset_summary}",
            f"HTML dashboard: {html_summary}",
            f"Google Sheets: {google_summary}",
            f"Grouping: {'on' if grouped else 'off'}",
            f"Industrial context: {'on' if industrial_checked else 'off'}",
        ]
        label.setText("Deliverables: " + "; ".join(summary_parts))
        label.setToolTip(
            "Database: {db}; output: {output}; preset: {preset}; "
            "HTML dashboard: {html}; Google Sheets: {google}; grouping: {grouping}; "
            "industrial context: {industrial}.".format(
                db=str(db_file or "not selected"),
                output=str(output_file or "not selected"),
                preset=preset_summary,
                html=html_summary,
                google=google_summary,
                grouping="on" if grouped else "off",
                industrial="on" if industrial_checked else "off",
            )
        )
        set_status_variant(label, "success" if has_database and has_output else "warning")
        self._refresh_draft_request_summary()

    def _scope_for_query(self, query):
        if (scope := getattr(self, "_typed_report_scope", None)) is not None:
            return scope.describe()
        if not query or query == DEFAULT_FILTER_QUERY:
            return "all rows"
        if query is getattr(self, "_described_filter_query", None):
            return self._filter_scope_description
        return "custom applied filter (review Filters)"

    def _scope_mode(self):
        combo = getattr(self, "scope_combobox", None)
        return combo.currentData() if combo is not None else _WHOLE_DATABASE

    def set_import_batch(self, batch, *, select=False):
        """Offer the latest committed batch while keeping an existing draft's scope explicit."""
        from PyQt6.QtCore import QSignalBlocker

        available_batch = batch if batch is not None and batch.matches_database(self.db_file) else None
        mode = self._scope_mode()
        if select:
            mode = _LAST_IMPORT if available_batch is not None else _STALE_IMPORT
        elif mode == _LAST_IMPORT and self._import_batch != available_batch:
            mode = _STALE_IMPORT
        self._import_batch = available_batch
        combo = self.scope_combobox
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItem("Cała baza", _WHOLE_DATABASE)
            if available_batch is not None:
                combo.addItem(_batch_scope_label(len(available_batch.reports)), _LAST_IMPORT)
            if mode == _STALE_IMPORT:
                combo.addItem("Wybierz zakres ponownie", _STALE_IMPORT)
            combo.setCurrentIndex(combo.findData(mode))
        self.scope_label.setVisible(combo.count() > 1)
        combo.setVisible(combo.count() > 1)
        self._refresh_scope_controls()

    def use_whole_database(self):
        self.scope_combobox.setCurrentIndex(self.scope_combobox.findData(_WHOLE_DATABASE))

    def _refresh_scope_controls(self, *_args):
        whole_database = self._scope_mode() == _WHOLE_DATABASE
        for button in (self.filter_button, self.clear_filter_button, self.group_button, self.clear_group_button):
            set_available(button, whole_database, "Choose Whole database to use filters and grouping.")
        if whole_database:
            self._refresh_filter_state_summary()
            self.select_group_label.setText("Applied" if self._grouping_applied else "Not applied")
        else:
            self.select_filter_label.setText("Whole database only")
            self.select_group_label.setText("Whole database only")
        self.scope_combobox.setToolTip("Filters and grouping are used with the whole database scope.")
        self._sync_html_dashboard_only_state()
        self._refresh_background_controls()

    def is_export_active(self):
        """Own admission, the worker and its terminal delivery as one operation."""
        return self._export_starting or self.export_thread is not None

    def _settings_locked(self):
        return self.is_export_active() or self._report_workspace_busy

    def has_open_scope_editors(self):
        return any(callable(getattr(dialog, "isVisible", None)) and dialog.isVisible()
                   for dialog in (self.filter_window, self.grouping_window))

    def set_report_workspace_busy(self, busy):
        if self._report_workspace_busy != busy:
            self._report_workspace_busy = busy
            self._refresh_background_controls()

    def _refresh_background_controls(self):
        set_available(
            self.content_widget, not self._settings_locked(),
            "Wait for the Reports or export operation to finish.",
        )
        set_available(
            self.save_recipe_button, not self._settings_locked() and self._scope_mode() == _WHOLE_DATABASE
                                          and getattr(self, "_typed_report_scope", None) is None,
            "Finish active work, choose Whole database and clear the typed filter.",
        )
        self.stop_export_button.setVisible(self.export_thread is not None)
        set_available(self.stop_export_button, not self._cancel_requested, "Cancellation is already in progress.")
        self._update_export_button_enabled_state()

    def _export_state_changed(self):
        self._refresh_background_controls()
        self.operation_state_changed.emit()

    def _export_request_summary(self, request):
        primary = request.paths.excel_file or request.paths.html_dashboard_file
        paths = output_paths(primary, html_only=request.options.export_target == "html_dashboard",
                             dashboard=request.options.generate_html_dashboard)
        return output_summary(
            source=request.paths.db_file,
            scope=_batch_scope_label(len(request.approved_report_ids)) if request.approved_report_ids
            else self._scope_for_query(request.filter_query),
            grouping=assignment_summary(request.grouping_df),
            dashboard=str(paths[-1]) if paths[-1].suffix.lower() == ".html" else "",
            workbook=request.paths.excel_file, phase="Launch request",
            extra="Google Sheets: local workbook + upload attempt" if request.options.backend_target == "google" else "",
        )

    def _refresh_draft_request_summary(self):
        if not hasattr(self, "request_summary_label") or self.export_thread is not None:
            return
        primary = getattr(self, "excel_file", None)
        html_only = self._is_html_dashboard_only()
        html = html_only or self.generate_html_dashboard_checkbox.isChecked() or self._grouping_is_applied()
        paths = output_paths(primary, html_only=html_only, dashboard=html) if primary else ()
        mode = self._scope_mode()
        frame = self.df_for_grouping if mode == _WHOLE_DATABASE else None
        if mode == _LAST_IMPORT:
            scope = _batch_scope_label(len(self._import_batch.reports))
        elif mode == _STALE_IMPORT:
            scope = "choose a new report scope"
        else:
            scope = self._scope_for_query(self.filter_query)
        set_output_summary(self.request_summary_label, output_summary(
            source=self.db_file, scope=scope,
            grouping=f"{len(frame)} assigned rows" if frame is not None else "not applied",
            dashboard=str(paths[-1]) if paths and html else "",
            workbook=str(primary) if primary and not html_only else "",
        ))

    def _stop_active_export(self):
        if self._thread_is_running(self.export_thread):
            self.stop_exporting()

    def _export_draft_signature(self):
        return (str(self.db_file), self.filter_query, id(self.df_for_grouping),
                getattr(self, "_typed_report_scope", None),
                self._scope_mode(), self._import_batch,
                self.preset_combobox.currentText(), self.export_type_combobox.currentText(),
                self.sort_measurements_combobox.currentText(), self.violin_plot_min_samplesize.text(),
                self.summary_plot_scale.text(), self.hide_ok_results_checkbox.isChecked(),
                self.generate_html_dashboard_checkbox.isChecked(), self.include_google_sheets_checkbox.isChecked(),
                self.include_industrial_context_checkbox.isChecked(), self._grouping_is_applied(),
                self._selected_group_analysis_level(), self._selected_group_analysis_scope(),
                normalize_dashboard_visual_settings(self.dashboard_visual_settings))

    def _show_database_required_warning(self, action_name):
        QMessageBox.information(
            self,
            "Database required",
            f"Select a database file before you {action_name}.",
        )

    @staticmethod
    def _chart_integer_is_valid(text, minimum):
        text = text.strip()
        try:
            return re.fullmatch(r"[+-]?[0-9]+", text) is not None and int(text) >= minimum
        except ValueError:
            return False

    @staticmethod
    def _validate_chart_integer(field, error_label, minimum):
        valid = ExportDialog._chart_integer_is_valid(field.text(), minimum)
        message = "" if valid else f"Enter a whole number of {minimum} or more."
        error_label.setText(message)
        error_label.setVisible(not valid)
        field.setAccessibleDescription(message or field.toolTip())
        return message

    def validate_violin_plot_min_samplesize_input(self):
        return self._validate_chart_integer(self.violin_plot_min_samplesize, self.violin_input_error, 2)

    def validate_plot_scale_input(self):
        return self._validate_chart_integer(self.summary_plot_scale, self.plot_scale_error, 0)

    def _first_chart_error_field(self):
        if self.validate_violin_plot_min_samplesize_input():
            return self.violin_plot_min_samplesize
        if self.validate_plot_scale_input():
            return self.summary_plot_scale
        return None

    def _use_chart_defaults(self):
        preset = self._selected_preset_options()
        limits = str(preset["violin_plot_min_samplesize"]), str(preset["summary_plot_scale"])
        if limits != (self.violin_plot_min_samplesize.text(), self.summary_plot_scale.text()):
            self.violin_plot_min_samplesize.setText(limits[0])
            self.summary_plot_scale.setText(limits[1])
            self._preset_edited()

    def select_db_file(self):
        try:
            """Open a file dialog to select a database file"""
            if self._settings_locked() or (self.database_change_allowed is not None and not self.database_change_allowed()):
                return
            filename, _ = QFileDialog.getOpenFileName(self, "Select a database file", "",
                                                    SQLITE_FILE_FILTER)
            if getattr(self, "select_db_button", None) is not None:
                from metroliza.ui.workflow_accessibility import restore_focus

                restore_focus(self.select_db_button)
            if filename:
                filename = sqlite_database_path(filename)
                logger.info("Selected database file: %s", filename)
                if not self._update_database_context(filename):
                    return
                parent = self.parent() if hasattr(self, "parent") else None
                if parent is not None and hasattr(parent, "set_db_file"):
                    parent.set_db_file(filename)
        except Exception as e:
            self.log_and_exit(e)

    def _discard_child_dialog(self, dialog_name):
        dialog = getattr(self, dialog_name, None)
        if dialog is None:
            return True
        if hasattr(dialog, 'close'):
            try:
                if dialog.close() is False:
                    return False
            except RuntimeError:
                setattr(self, dialog_name, None)
                return True
        if hasattr(dialog, 'deleteLater'):
            dialog.deleteLater()
        setattr(self, dialog_name, None)
        return True

    def _discard_child_drafts(self):
        accepted = True
        for dialog_name in ('filter_window', 'grouping_window'):
            if not self._discard_child_dialog(dialog_name):
                accepted = False
        return accepted

    def _update_database_context(self, db_file):
        if self.database_context_transition_active or self.export_thread is not None or self._report_workspace_busy:
            return False
        if self.database_change_allowed is not None and not self.database_change_allowed():
            return False
        self.database_context_transition_active = True
        try:
            if not self._discard_child_drafts():
                return False
            if self.database_change_allowed is not None and not self.database_change_allowed():
                return False
            self.db_file = db_file
            self._set_path_field_value(self.database_text_label, db_file)

            self.filter_query = DEFAULT_FILTER_QUERY
            self.filter_state = None
            self._typed_report_scope = None
            self.workspace_filter_source = None
            self.df_for_grouping = None
            self._grouping_rule_source = None
            self._report_grouping_draft = None
            self._refresh_filter_state_summary()
            self.set_grouping_applied(False)
            self.use_whole_database()
            self.set_import_batch(None)
            self._update_export_button_enabled_state()

            return True
        finally:
            self.database_context_transition_active = False

    def open_filter_window(self):
        """Open or focus the filter dialog while keeping a single dialog instance."""
        try:
            if self._settings_locked() or self._scope_mode() != _WHOLE_DATABASE:
                return
            if not str(self.db_file or "").strip():
                self._show_database_required_warning("edit filters")
                return
            # Check if export dialog is already open or visible
            if not self.filter_window:
                # Create a new export dialog if not already existing or visible
                self.filter_window = FilterDialog(self, db_file=self.db_file)
            if not self.filter_window.isVisible():
                from metroliza.ui.workflow_accessibility import return_focus_on_close

                return_focus_on_close(self.filter_window, self.filter_button)
                self.filter_window.show()
                _record_export_action(BugReportAction.WORKFLOW_EXPORT_FILTER_DIALOG_OPENED)

            # Raise the export dialog to the top and activate it
            self.filter_window.raise_()
            self.filter_window.activateWindow()
        except Exception as e:
            self.log_and_exit(e)

    def open_grouping_window(self):
        """Open/focus the grouping dialog and refresh data for reused instances."""
        try:
            if self._settings_locked() or self._scope_mode() != _WHOLE_DATABASE:
                return
            if getattr(self, "_typed_report_scope", None) is not None:
                QMessageBox.information(self, "Grouping", "Clear the typed filter before editing grouping.")
                return
            if not str(self.db_file or "").strip():
                self._show_database_required_warning("edit grouping")
                return
            # Check if grouping dialog is already open or visible
            if not self.grouping_window:
                # Create a new grouping dialog if not already existing or visible
                self.grouping_window = DataGrouping(self, db_file=self.db_file, background_load=True)
            else:
                self.grouping_window.refresh_data()
            if not self.grouping_window.isVisible():
                from metroliza.ui.workflow_accessibility import return_focus_on_close

                return_focus_on_close(self.grouping_window, self.group_button)
                self.grouping_window.show()
                _record_export_action(BugReportAction.WORKFLOW_EXPORT_GROUPING_DIALOG_OPENED)

            # Raise the grouping dialog to the top and activate it
            self.grouping_window.raise_()
            self.grouping_window.activateWindow()
        except Exception as e:
            self.log_and_exit(e)

    def set_filter_query(self, query):
        try:
            had_typed_scope = getattr(self, "_typed_report_scope", None) is not None
            self._typed_report_scope = None
            self.workspace_filter_source = None
            self.filter_query = query
            self._refresh_draft_request_summary()
            if had_typed_scope:
                self._refresh_background_controls()
        except Exception as e:
            self.log_and_exit(e)

    def set_filter_state(self, filter_state):
        try:
            self.filter_state = filter_state
            self._refresh_filter_state_summary()
            self._described_filter_query = self.filter_query
            self._filter_scope_description = self.select_filter_label.toolTip() or self.select_filter_label.text()
            self._refresh_draft_request_summary()
        except Exception as e:
            self.log_and_exit(e)

    def typed_report_filter_blocker(self):
        from metroliza.reports.report_typed_filter import REPORT_TYPED_FILTER_MODE_HINT

        compatible = (
            self._scope_mode() == _WHOLE_DATABASE
            and self._base_preset_id(self._active_preset()) == "fast_diagnostics"
            and not self._preset_pending()
            and self._selected_export_target() == "excel_xlsx"
            and not self.generate_html_dashboard_checkbox.isChecked()
            and not self.include_industrial_context_checkbox.isChecked()
            and self._selected_group_analysis_level() == "off"
            and not self._grouping_is_applied()
            and self.df_for_grouping is None
        )
        return "" if compatible else REPORT_TYPED_FILTER_MODE_HINT

    def set_typed_report_filter(self, scope):
        blocker = self.typed_report_filter_blocker()
        if blocker:
            raise ValueError(blocker)
        scope.require_current_database(self.db_file)
        self._typed_report_scope = scope
        self.workspace_filter_source = None
        self.filter_query = DEFAULT_FILTER_QUERY
        self.set_filter_state(scope.state)
        self.set_filter_applied(scope.state)
        self._refresh_background_controls()

    def set_df_for_grouping(self, df, *, rule_source=None):
        try:
            self.df_for_grouping = df
            self._grouping_rule_source = rule_source
            self._refresh_draft_request_summary()
        except Exception as e:
            self.log_and_exit(e)

    def get_report_grouping_draft(self):
        owner = self.parent()
        read = getattr(owner, "get_report_grouping_draft", None)
        if callable(read) and self.db_file == getattr(owner, "db_file", None):
            return read(self.db_file)
        return self._report_grouping_draft

    def keep_report_grouping_draft(self, preset):
        self._report_grouping_draft = preset
        remember = getattr(self.parent(), "keep_report_grouping_draft", None)
        if callable(remember):
            remember(self.db_file, preset)

    def restore_report_grouping_draft(self, preset):
        self._report_grouping_draft = preset
        if self._grouping_rule_source is not None:
            self.clear_grouping()

    def restore_workspace_filter(self, query, filter_state, source):
        if self._settings_locked() or self.has_open_scope_editors() or self.df_for_grouping is not None:
            raise ValueError("Finish the active operation, close the scope editors and clear grouping before restoring a filter.")
        source.require(self.db_file)
        self.use_whole_database()
        self.clear_filters()
        self.set_filter_query(query)
        self.set_filter_state(filter_state)
        self.set_filter_applied(filter_state)
        self.workspace_filter_source = source
        self.workspace_preview_pending = True

    def _active_workspace_filter_source(self):
        return getattr(self, "workspace_filter_source", None) if self._scope_mode() == _WHOLE_DATABASE else None

    def get_filter_query(self):
        try:
            return self.filter_query
        except Exception as e:
            self.log_and_exit(e)

    def set_filter_applied(self, filter_state=None):
        try:
            if filter_state is not None:
                self.filter_state = filter_state
            self._refresh_filter_state_summary()
            _record_export_action(BugReportAction.WORKFLOW_EXPORT_FILTER_APPLIED)
            _record_export_action(BugReportAction.OPTION_EXPORT_FILTERS_APPLIED, enabled=True)
        except Exception as e:
            self.log_and_exit(e)

    def _refresh_filter_state_summary(self):
        summary_label, details = summarize_filter_state(self.filter_state)
        if getattr(self, "_typed_report_scope", None) is not None:
            summary_label = "Typed · " + summary_label
        if hasattr(self.select_filter_label, "setText"):
            self.select_filter_label.setText(summary_label)
        if hasattr(self.select_filter_label, "setToolTip"):
            self.select_filter_label.setToolTip(details)

    def clear_filters(self):
        try:
            had_typed_scope = getattr(self, "_typed_report_scope", None) is not None
            self.filter_query = DEFAULT_FILTER_QUERY
            self.filter_state = None
            self._typed_report_scope = None
            self.workspace_filter_source = None
            self._refresh_filter_state_summary()
            self._discard_child_dialog('filter_window')
            self._refresh_draft_request_summary()
            if had_typed_scope:
                self._refresh_background_controls()
            _record_export_action(BugReportAction.OPTION_EXPORT_FILTERS_APPLIED, enabled=False)
        except Exception as e:
            self.log_and_exit(e)

    def clear_grouping(self):
        try:
            self.df_for_grouping = None
            self._grouping_rule_source = None
            self.set_grouping_applied(False)
            self._discard_child_dialog('grouping_window')
            _record_export_action(BugReportAction.WORKFLOW_EXPORT_GROUPING_CLEARED)
            _record_export_action(BugReportAction.OPTION_EXPORT_GROUPING_APPLIED, enabled=False)
        except Exception as e:
            self.log_and_exit(e)

    def set_grouping_applied(self, applied):
        try:
            self.workspace_preview_pending = False
            self._grouping_applied = bool(applied)
            if applied:
                self.select_group_label.setText("Applied")
            else:
                self.select_group_label.setText("Not applied")
            self._sync_html_dashboard_only_state()
            _record_export_action(BugReportAction.OPTION_EXPORT_GROUPING_APPLIED, enabled=bool(applied))
            if applied:
                _record_export_action(BugReportAction.WORKFLOW_EXPORT_GROUPING_APPLIED)
        except Exception as e:
            self.log_and_exit(e)

    def select_excel_file(self):
        """Prompt for an output path and avoid immediate name collisions."""
        try:
            html_only = self._is_html_dashboard_only()
            if str(self.excel_file or "").strip():
                file_path = Path(str(self.excel_file))
            else:
                database = Path(str(self.db_file)) if str(self.db_file or "").strip() else None
                directory = database.parent if database else Path.home()
                stem = database.stem if database else "export"
                suffix = "_dashboard.html" if html_only else ".xlsx"
                file_path = directory / f"{stem}_{date.today().isoformat()}{suffix}"
                base_name, extension = file_path.stem, file_path.suffix
                counter = 1
                while path_exists(file_path):
                    file_path = directory / f"{base_name}_{counter}{extension}"
                    counter += 1

            dialog_title = "Dashboard (HTML)" if html_only else "Output workbook (XLSX)"
            file_filter = "HTML dashboard (*.html);;All files (*)" if html_only else "Excel workbook (*.xlsx);;All files (*)"
            from metroliza.ui.workflow_accessibility import restore_focus

            filename, _ = QFileDialog.getSaveFileName(self, dialog_title, str(file_path), file_filter)
            restore_focus(self.select_excel_button)

            if filename:
                normalize_path = normalize_html_dashboard_export_path if html_only else normalize_excel_export_path
                file_path = Path(normalize_path(filename))
                logger.info("Selected export output file: %s", file_path)
                self._set_output_path(file_path, remember=True)
                self._update_export_button_enabled_state()
        except Exception as e:
            self.log_and_exit(e)

    def _export_option_values(self):
        violin_input = self.violin_plot_min_samplesize.text()
        summary_scale_input = self.summary_plot_scale.text()
        selected_preset = self._base_preset_id(self._active_preset())
        return dict(
            selected_preset=selected_preset,
            export_type=self.export_type_combobox.currentText(),
            export_target=self._selected_export_target(),
            sorting_parameter=self.sort_measurements_combobox.currentText(),
            violin_input=violin_input,
            summary_scale_input=summary_scale_input,
            hide_ok_results=self.hide_ok_results_checkbox.isChecked(),
            generate_html_dashboard=(
                self.generate_html_dashboard_checkbox.isChecked()
                or self._is_html_dashboard_only()
                or self._grouping_is_applied()
            ),
            include_industrial_context=(
                self.include_industrial_context_checkbox.isChecked()
                if hasattr(self, "include_industrial_context_checkbox")
                else False
            ),
            group_analysis_level=self._selected_group_analysis_level(),
            group_analysis_scope=self._selected_group_analysis_scope(),
            dashboard_visual_settings=getattr(self, "dashboard_visual_settings", None),
        )

    def workspace_export_options(self):
        """Freeze only the local options, without requiring an output filename."""
        from metroliza.exporting.contracts import validate_export_options

        if self._preset_pending() or self._first_chart_error_field() is not None:
            raise ValueError("Apply the preset and correct the chart settings before saving the workspace.")
        if self._grouping_is_applied() and self._grouping_rule_source is None:
            raise ValueError("Use grouping rules or clear manual grouping before saving this analysis.")
        return validate_export_options(build_export_options_payload(**self._export_option_values()))

    def restore_workspace_options(self, options):
        """Apply verified settings to this dialog only. Do not write user preferences."""
        self.preset_combobox.setCurrentIndex(self.preset_combobox.findData(options.preset))
        self._applied_preset = self._requested_preset()
        self.export_type_combobox.setCurrentText(options.export_type.title())
        self.sort_measurements_combobox.setCurrentText("Date" if options.sorting_parameter == "date" else "Sample #")
        self.violin_plot_min_samplesize.setText(str(options.violin_plot_min_samplesize))
        self.summary_plot_scale.setText(str(options.summary_plot_scale))
        self.hide_ok_results_checkbox.setChecked(options.hide_ok_results)
        self.include_google_sheets_checkbox.setChecked(False)
        if hasattr(self, "include_industrial_context_checkbox"):
            self.include_industrial_context_checkbox.setChecked(False)
        self._html_dashboard_preference = options.generate_html_dashboard
        self.dashboard_visual_settings = options.dashboard_visual_settings
        self._sync_html_dashboard_only_state()
        self._preview_selected_preset()

    def _build_export_request(self):
        """Freeze the selected report scope and all output settings."""
        if self._preset_pending():
            raise ValueError("Apply the selected preset or return to the active preset before exporting.")
        invalid_field = self._first_chart_error_field()
        if invalid_field is not None:
            raise _InvalidChartFieldError(invalid_field)
        mode = self._scope_mode()
        batch = self._import_batch if mode == _LAST_IMPORT else None
        if mode == _LAST_IMPORT and (batch is None or not batch.matches_database(self.db_file)):
            self.set_import_batch(None)
            mode = _STALE_IMPORT
        if mode == _STALE_IMPORT:
            raise ValueError("The last import selection expired. Choose the report scope again.")
        whole_database = mode == _WHOLE_DATABASE
        grouping_df = self.df_for_grouping if whole_database else None
        rule_source = getattr(self, "_grouping_rule_source", None) if whole_database else None
        typed = getattr(self, "_typed_report_scope", None)
        if typed is not None:
            blocker = self.typed_report_filter_blocker()
            if blocker:
                raise ValueError(blocker)
        request = build_validated_export_request(
            db_file=str(batch.database) if batch is not None else self.db_file,
            excel_file=self.excel_file,
            filter_query=self.filter_query if batch is None and typed is None else None,
            grouping_df=grouping_df,
            **self._export_option_values(),
        )
        request = replace(request, application_version=VERSION_LABEL,
                          workspace_filter_source=self._active_workspace_filter_source())
        if typed is not None or rule_source is not None:
            from metroliza.exporting.contracts import validate_export_request

            request = validate_export_request(replace(
                request, typed_report_scope=typed, grouping_rule_source=rule_source,
            ))
        if batch is None:
            description = self._scope_for_query(request.filter_query)
            if description not in {"all rows", "custom applied filter (review Filters)"}:
                request = replace(request, filter_description=description.strip()[:2000])
            return request
        return replace(
            request,
            existing_database_identity=batch.database_identity,
            approved_report_ids=tuple(report_id for report_id, _digest in batch.reports),
            approved_source_digests=tuple(digest for _report_id, digest in batch.reports),
        )

    def _build_recipe_export_request(self):
        if self._active_workspace_filter_source() is not None:
            raise ValueError("Apply the filter again before saving this selection as a recipe.")
        if getattr(self, "_typed_report_scope", None) is not None:
            raise ValueError("Clear the typed filter before saving a recipe.")
        if getattr(self, "_grouping_rule_source", None) is not None:
            raise ValueError("Save these rules as a grouping preset in the Grouping dialog.")
        if self._scope_mode() != _WHOLE_DATABASE:
            raise ValueError("Choose Whole database before saving a recipe.")
        return self._build_export_request()

    def _save_as_recipe(self):
        from metroliza.ui.recipe_workspace import open_capture_editor
        try:
            request = self._build_recipe_export_request()
            open_capture_editor(self, "reports", request, filter_state=self.filter_state)
        except _InvalidChartFieldError as exc:
            self.advanced_toggle_button.setChecked(True)
            exc.field.setFocus()
            return
        except ValueError as exc:
            message = (str(exc) if (getattr(self, "_grouping_rule_source", None) is not None
                                    or self._active_workspace_filter_source() is not None)
                       else "Review the configuration before saving it as a recipe.")
            QMessageBox.warning(self, "Recipe", message)

    def show_loading_screen(self):
        """Validate inputs, persist options, and hand work to the export thread."""
        if self._settings_locked() or not self._allow_export_start():
            return
        if self.has_open_scope_editors():
            self.path_readiness_label.setText("Close the Filters or Grouping editor to start exporting.")
            return
        invalid_field = self._first_chart_error_field()
        if invalid_field is not None:
            self.advanced_toggle_button.setChecked(True)
            invalid_field.setFocus()
            return
        action_started_at = monotonic()
        self._export_starting = True
        try:
            self._export_state_changed()
            self._refresh_metadata_enrichment_notice()
            try:
                export_request = self._build_export_request()
            except ValueError as validation_error:
                QMessageBox.warning(self, "Export validation failed", str(validation_error))
                return

            # Normalize user-visible values after validation/coercion.
            output_path = export_request.paths.excel_file or export_request.paths.html_dashboard_file
            self._set_output_path(Path(output_path))
            draft_signature = self._export_draft_signature()
            original_output = str(self.excel_file)
            export_request = self._confirm_output_publication(export_request)
            if export_request is None or self._close_requested or not self._allow_export_start():
                return
            returned_output = export_request.paths.excel_file or export_request.paths.html_dashboard_file
            expected_output = str(returned_output) if export_request.copy_output_from else original_output
            if self._export_draft_signature() != draft_signature or str(self.excel_file) != expected_output:
                QMessageBox.information(self, "Export settings changed",
                                        "Settings changed while choosing outputs. Review the scope and generate again.")
                self._refresh_draft_request_summary()
                return
            set_output_summary(self.request_summary_label, self._export_request_summary(export_request))
            self.violin_plot_min_samplesize.setText(str(export_request.options.violin_plot_min_samplesize))
            self.summary_plot_scale.setText(str(export_request.options.summary_plot_scale))

            self._remember_preset(export_request.options.preset)

            self._start_export_worker(export_request, action_started_at)
        except Exception as e:
            if not self._thread_is_running(self.export_thread):
                self._release_failed_export_start()
            self.log_and_exit(e)
        finally:
            self._export_starting = False
            self._export_state_changed()
            self._complete_deferred_close_if_idle()

    def _release_failed_export_start(self):
        from metroliza.ui.ui_outcomes import fail_workflow_start

        self._dismiss_loading_progress(rejected=True)
        thread, self.export_thread = self.export_thread, None
        if callable(getattr(thread, "deleteLater", None)):
            thread.deleteLater()
        outcome = fail_workflow_start(self, "Export")
        if outcome is not None:
            self.last_result_row.show_outcome(outcome, counts=outcome.message)
        self._submitted_export_request = self._submitted_source_stamp = None

    def _allow_export_start(self):
        source = self._active_workspace_filter_source()
        if source is not None:
            from metroliza.reports.db import DatabaseSourceChanged

            try:
                source.require(self.db_file)
            except (DatabaseSourceChanged, ValueError, OSError):
                self.path_readiness_label.setText("The saved filter's database changed. Reopen the workspace or apply a new filter.")
                return False
        return self.operation_start_allowed is None or self.operation_start_allowed(self.db_file)

    def _start_export_worker(self, request, action_started_at):
        from metroliza.app.analysis_history import capture_source_stamp

        self.last_result_row.clear()
        self.loading_dialog, self.loading_label, self.loading_bar, self.loading_gif = create_worker_progress_dialog(
            self,
            window_title="Exporting data...",
            initial_status_text=build_three_line_status("Exporting data...", "Preparing export thread", "ETA --"),
            on_cancel=self.stop_exporting,
            action_started_at=action_started_at,
        )
        set_modality = getattr(self.loading_dialog, "setWindowModality", None)
        if callable(set_modality):
            set_modality(Qt.WindowModality.NonModal)
            self.loading_dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._cancel_requested = False
        self.export_error_message = None
        self._run_start = RunStart()
        self._submitted_source_stamp = capture_source_stamp(request.paths.db_file)
        self.export_thread = create_export_data_thread(request)
        self._submitted_export_request = request
        if hasattr(self.export_thread, "metaObject"):
            from metroliza.ui.ui_tasks import bind_workflow_task

            bind_workflow_task(self, self.export_thread, f"Database: {request.paths.db_file}")
        else:  # Legacy callback-only workers have no Qt lifetime or signal sender.
            self.export_thread.update_label.connect(self.loading_label.setText)
            self.export_thread.update_progress.connect(self.loading_bar.setValue)
        self.export_thread.error_occurred.connect(self._worker_export_error)
        completion_signal = getattr(self.export_thread, 'completed', self.export_thread.finished)
        completion_signal.connect(self._worker_export_completed)
        self.export_thread.finished.connect(self._worker_stopped)
        self.export_thread.canceled.connect(self._worker_export_cancelled)
        _record_export_option_states(
            request.options,
            filters_applied=bool(request.typed_report_scope
                                 or request.filter_query and request.filter_query != DEFAULT_FILTER_QUERY),
            grouping_applied=request.grouping_df is not None,
        )
        self.export_thread._bugreport_option_token = _record_export_request_options(request)
        self.export_thread.start()
        self.loading_dialog.show()

    def _confirm_output_publication(self, request):
        """Decide afresh for every operation; never store replacement consent on the dialog."""
        html_only = request.options.export_target == "html_dashboard"
        primary = request.paths.html_dashboard_file if html_only else request.paths.excel_file
        paths = output_paths(primary, html_only=html_only, dashboard=request.options.generate_html_dashboard)
        conflicts = conflicting_outputs(paths)
        if not conflicts:
            return request
        consents = tuple(OutputConsent.for_path(path) for path in paths if path_exists(path))
        copy_path = free_copy_path(primary, html_only=html_only, dashboard=request.options.generate_html_dashboard)
        choice = self._choose_output_collision(request.paths.db_file, paths, conflicts, copy_path)
        if choice == "cancel":
            return None
        if not self._verify_publication_scope(request):
            return None
        # Check the user's destination before a legitimate copy updates this field.
        if str(self.excel_file) != str(primary):
            QMessageBox.information(self, "Export settings changed",
                                    "Settings changed while choosing outputs. Review the scope and generate again.")
            self._refresh_draft_request_summary()
            return None
        if choice == "replace":
            return replace(request, replace_outputs=consents, copy_output_from=None)
        copy_paths = output_paths(copy_path, html_only=html_only, dashboard=request.options.generate_html_dashboard)
        paths_contract = replace(
            request.paths,
            excel_file=None if html_only else str(copy_path),
            html_dashboard_file=str(copy_paths[-1]) if html_only or request.options.generate_html_dashboard else None,
        )
        self._set_output_path(copy_path, remember=True)
        return replace(request, paths=paths_contract, replace_outputs=(), copy_output_from=str(primary))

    def _verify_publication_scope(self, request):
        if normalize_dashboard_visual_settings(self.dashboard_visual_settings) != request.options.dashboard_visual_settings:
            unchanged = False
        else:
            try:
                grouping = None if request.approved_report_ids else self.df_for_grouping
                unchanged = verify_grouping_after_consent(self, grouping, request.grouping_df)
            except ValueError as exc:
                self.log_and_exit(exc)
                QMessageBox.warning(self, "Export scope verification failed", str(exc))
                return False
        if unchanged is None:
            return False
        if not unchanged:
            QMessageBox.information(self, "Export settings changed",
                                    "Settings changed while choosing outputs. Review the scope and generate again.")
            self._refresh_draft_request_summary()
        return bool(unchanged)

    def _choose_output_collision(self, database, paths, conflicts, copy_path):
        prompt = QMessageBox(self)
        prompt.setWindowTitle("Export output already exists")
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        existing_preview = "\n".join(str(path) for path in conflicts[:10])
        if len(conflicts) > 10:
            existing_preview += f"\n... {len(conflicts) - 10} more existing asset generations"
        prompt.setText(
            f"Database: {database}\nTarget: " + "\n".join(str(path) for path in paths)
            + "\nExisting outputs: " + existing_preview
            + f"\nSave a copy as: {copy_path}\nReplace applies only to this export and these files."
            + "\nReplace overwrites existing outputs. Save a copy keeps them."
        )
        copy = prompt.addButton("Save a copy", QMessageBox.ButtonRole.AcceptRole)
        overwrite = prompt.addButton("Replace", QMessageBox.ButtonRole.DestructiveRole)
        cancel = prompt.addButton(QMessageBox.StandardButton.Cancel)
        prompt.setDefaultButton(cancel)
        prompt.setEscapeButton(cancel)
        self._publication_admission_dialog = prompt
        try:
            prompt.exec()
        finally:
            self._publication_admission_dialog = None
        return "copy" if prompt.clickedButton() is copy else "replace" if prompt.clickedButton() is overwrite else "cancel"


    def _dismiss_loading_progress(self, *, rejected=False):
        dialog = getattr(self, "loading_dialog", None)
        dismiss_worker_progress_dialog(dialog, rejected=rejected)
        if callable(getattr(dialog, "deleteLater", None)):
            for name in ("loading_dialog", "loading_label", "loading_bar", "loading_gif"):
                setattr(self, name, None)

    def _set_loading_cancel_enabled(self, enabled):
        if not hasattr(self, 'loading_dialog') or self.loading_dialog is None:
            return
        if not hasattr(self.loading_dialog, 'findChildren'):
            return
        for button in self.loading_dialog.findChildren(QPushButton):
            text = button.text().strip().lower() if hasattr(button, 'text') else ''
            if text == 'cancel':
                set_available(button, bool(enabled), "Cancellation has already been requested.")

    def stop_exporting(self):
        """Request cooperative cancelation and keep UI responsive while waiting."""
        try:
            if self.export_thread is not None and self.export_thread.isRunning():
                if self._cancel_requested:
                    return
                self._cancel_requested = True
                if getattr(self, "workflow_task", None) is not None:
                    self.workflow_task.request_cancel()
                self._set_loading_cancel_enabled(False)
                self._refresh_background_controls()
                self.export_thread.stop_exporting()
                if self.loading_label is not None:
                    self.loading_label.setText(build_three_line_status("Cancel requested...", "Waiting for export thread to confirm cancellation", "ETA --"))
        except Exception as e:
            self.log_and_exit(e)


    def _current_export_signal(self):
        # QObject.sender() is meaningful only during delivery of the signal.
        return getattr(self, "workflow_task", None) is None or self.sender() is self.export_thread

    def _worker_export_completed(self):
        if self._current_export_signal():
            self.on_export_finished()

    def _worker_export_cancelled(self):
        if self._current_export_signal():
            self.on_export_canceled()

    def _worker_export_error(self, message):
        if self._current_export_signal():
            self.on_export_error(message)

    def _worker_stopped(self):
        if self._current_export_signal():
            self.on_export_thread_stopped()

    def on_export_error(self, message):
        """Keep diagnostic evidence, including cleanup errors after completion."""
        self.export_error_message = message
        if self.loading_label is not None:
            self.loading_label.setText(build_three_line_status("Export failed.", "See error details for context", "ETA --"))

    def on_export_canceled(self):
        """Finalize with worker-confirmed cancellation."""
        self._finish_export(cancelled=True)

    def on_export_finished(self):
        """Finalize one export from its authoritative domain result."""
        self._finish_export(cancelled=False)

    def _finish_export(self, *, cancelled):
        task = getattr(self, "workflow_task", None)
        if task is not None and not task.is_active:
            return
        try:
            kwargs = self._export_completion_evidence(cancelled)
            level, outcome = self._complete_export_task(kwargs)
            self._dismiss_loading_progress(rejected=cancelled)
            if not getattr(self, "_close_requested", False):
                self._retain_export_result(kwargs, outcome)
                self._present_export_outcome(outcome, level, kwargs)
            if not sip.isdeleted(self):
                self._cancel_requested = False
                self._set_loading_cancel_enabled(True)
        except Exception as e:
            self.log_and_exit(e)
        finally:
            if not sip.isdeleted(self):
                self.export_error_message = None

    def _export_completion_evidence(self, cancelled):
        target = getattr(self.export_thread, "export_target", "excel_xlsx")
        metadata = getattr(self.export_thread, "completion_metadata", {})
        result = getattr(self.export_thread, "export_run_result", None)
        path = (metadata.get("html_dashboard_path") if target == "html_dashboard"
                else metadata.get("published_output_path", self.excel_file))
        if result is not None:
            metadata = {**metadata, "export_run_result": result}
        kwargs = {"excel_file": path, "export_target": target, "completion_metadata": metadata}
        if cancelled:
            kwargs["cancelled"] = True
        elif self.export_error_message:
            kwargs["terminal_failure"] = self.export_error_message
        # A confirmed late cancellation overrides success, preserving published artifacts.
        kwargs["run_result"] = derive_export_run_result(**kwargs)
        return kwargs

    def _present_export_outcome(self, outcome, level, kwargs):
        show_kwargs = {"excel_file": kwargs["excel_file"], "artifacts": outcome.paths, "modeless": True}
        if not kwargs.get("cancelled"):
            show_kwargs.update(_completed_report_message_kwargs(
                kwargs["completion_metadata"], kwargs.get("run_result"), kwargs.get("terminal_failure"),
            ))
        diagnostics = build_export_completion_diagnostics(**kwargs)
        if diagnostics:
            show_kwargs["diagnostics"] = diagnostics
        try:
            show_export_result_message(self, level, outcome.title, outcome.message, **show_kwargs)
        except Exception:
            logger.exception("Failed to show rich export completion dialog; falling back to basic message box.")
            show = QMessageBox.warning if level in {"warning", "error"} else QMessageBox.information
            show(self, outcome.title, outcome.message)

    def _complete_export_task(self, outcome_kwargs):
        from metroliza.ui.ui_outcomes import finish_workflow

        level, title, message = build_export_completion_message(**outcome_kwargs)
        result = outcome_kwargs["run_result"]
        status = result.status.value
        outcome = finish_workflow(
            self, title, message, paths=export_result_files(result),
            failed=status == "failed", cancelled=status == "cancelled",
            warning=status == "complete_with_omissions",
        )
        return level, outcome

    def _retain_export_result(self, outcome_kwargs, outcome):
        result = outcome_kwargs["run_result"]
        paths = outcome.paths
        completed = result.status.value in {"complete", "complete_with_omissions"}
        preview = ""
        if completed and not (outcome_kwargs.get("terminal_failure") or outcome_kwargs.get("cancelled")):
            preview = _group_preview_text(getattr(self.export_thread, "_report_group_analysis_preview", None), paths)
        self.last_result_row.show_outcome(outcome, preview=preview)
        request = getattr(self, "_submitted_export_request", None)
        source_stamp = getattr(self, "_submitted_source_stamp", None)
        self._submitted_export_request = None
        self._submitted_source_stamp = None
        if request is not None:
            self._record_completed_analysis(
                request, paths, outcome_kwargs.get("completion_metadata") or {}, source_stamp=source_stamp, result=result,
            )

    def _record_completed_analysis(self, request, paths, metadata, *, source_stamp, result):
        published = {Path(metadata[key]) for key in ("published_output_path", "html_dashboard_path")
                     if metadata.get(key)}
        paths = tuple(path for path in paths if path in published)
        artifacts = [str(path) for path in paths]
        assets = metadata.get("html_dashboard_assets_path")
        if assets:
            asset_dir = Path(assets)
            if path_is_dir(asset_dir) and any(path.suffix.lower() == ".html" and path.parent == asset_dir.parent
                                          for path in paths):
                artifacts.append(str(asset_dir))
        scope = metadata.get(REPORT_SCOPE_KEY)
        try:
            manifest = export_manifest(
                getattr(self, "_run_start", None) or RunStart(), request, source_stamp, result,
                scope if isinstance(scope, ReportExportScope) else None, metadata,
                getattr(self.export_thread, "_stage_timings", {}),
            )
        except Exception:
            logger.warning("Reports manifest unavailable. Keeping the export result without run comparison.")
            manifest = None
        self.analysis_completed.emit({
            "manifest": manifest,
            "kind": "reports",
            "extensions": metadata.get("extensions", ()),
            "source": request.paths.db_file,
            "source_stamp": source_stamp,
            "artifacts": artifacts,
            "settings": dict(scope.entries) if isinstance(scope, ReportExportScope) else export_settings(request),
        })

    def _finish_stopped_export(self):
        try:
            task = getattr(self, "workflow_task", None)
            if task is not None and task.is_terminal:
                return
            if self.export_error_message:
                self.on_export_finished()
                return
            if task is not None:
                from metroliza.ui.ui_outcomes import finish_workflow

                outcome = finish_workflow(self, "Export stopped", "No completion evidence was received.", failed=True)
                self.last_result_row.show_outcome(outcome, counts=outcome.message)
            if getattr(self, 'loading_dialog', None) is not None:
                self._dismiss_loading_progress()
            self._cancel_requested = False
            self._set_loading_cancel_enabled(True)
        except Exception as e:
            self.log_and_exit(e)

    def on_export_thread_stopped(self):
        """Restore export UI when the worker stops without a success/cancel signal."""
        self._retire_export_worker(self.export_thread)

    def _retire_export_worker(self, stopped_thread):
        from PyQt6.QtCore import QThread, QTimer

        if stopped_thread is None or stopped_thread is not self.export_thread:
            return
        if isinstance(stopped_thread, QThread) and not native_thread_done_now(stopped_thread):
            # PyQt6 has no singleShot(msec, context, callback) overload.
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(timer.deleteLater)
            timer.timeout.connect(lambda: self._retire_export_worker(stopped_thread))
            timer.start(10)
            return
        try:
            self._finish_stopped_export()
        finally:
            if stopped_thread is self.export_thread:
                delete_later = getattr(stopped_thread, 'deleteLater', None)
                if callable(delete_later):
                    delete_later()
                self.export_thread = None
                self._submitted_export_request = None
                self._submitted_source_stamp = None
            self._export_state_changed()
            self._complete_deferred_close_if_idle()

    @staticmethod
    def _thread_is_running(thread):
        if thread is None:
            return False
        try:
            return bool(thread.isRunning())
        except (AttributeError, RuntimeError):
            return False

    def _defer_close_for_active_export(self):
        if not self.is_export_active():
            return False
        self._close_requested = True
        self.stop_exporting()
        return True

    def is_close_deferred(self):
        """Return whether an active export has accepted a deferred close request."""

        return bool(getattr(self, "_close_requested", False))

    def _complete_deferred_close_if_idle(self):
        if not getattr(self, "_close_requested", False):
            return
        if self.is_export_active():
            return
        self._close_requested = False
        if not self._discard_child_drafts():
            self.close_deferral_cancelled.emit()
            return
        QDialog.reject(self)

    def reject(self):
        admission = getattr(self, "_publication_admission_dialog", None)
        if admission is not None:
            admission.reject()
            return
        if self._defer_close_for_active_export():
            return
        if not self._discard_child_drafts():
            return
        QDialog.reject(self)

    def closeEvent(self, event):
        admission = getattr(self, "_publication_admission_dialog", None)
        if admission is not None:
            admission.reject()
            event.ignore()
            return
        if self._defer_close_for_active_export():
            event.ignore()
            return
        if not self._discard_child_drafts():
            event.ignore()
            return
        super().closeEvent(event)

    def log_and_exit(self, exception):
        caller = inspect.stack()[1].function
        _log_exception(exception, context=f"ExportDialog.{caller}", reraise=False)

    def _selected_export_target(self):
        if self._is_html_dashboard_only():
            return 'html_dashboard'
        if self.include_google_sheets_checkbox.isChecked():
            return 'google_sheets_drive_convert'
        return 'excel_xlsx'

    def _dashboard_visuals_enabled(self):
        if self._is_html_dashboard_only():
            return True
        if self._grouping_is_applied():
            return True
        checkbox = getattr(self, "generate_html_dashboard_checkbox", None)
        return bool(checkbox is not None and checkbox.isChecked())

    def _sync_dashboard_visual_controls(self):
        if not hasattr(self, "dashboard_visuals_button"):
            return
        enabled = self._dashboard_visuals_enabled()
        for widget in (
            getattr(self, "dashboard_visuals_label", None),
            self.dashboard_visuals_summary_label,
            self.dashboard_visuals_button,
        ):
            if widget is None:
                continue
            widget.setVisible(enabled)
            set_available(widget, enabled, "Enable HTML dashboard output first.")
        self.dashboard_visuals_button.setToolTip(
            "Adjust HTML dashboard colors, markers, selected-element opacity, and reference/stat lines."
            if enabled
            else "Enable HTML dashboard output to adjust dashboard visuals."
        )
        settings = getattr(self, "dashboard_visual_settings", None)
        summary = dashboard_visual_settings_summary(settings)
        palette = dashboard_visual_swatch_palette(settings, count=6)
        self.dashboard_visuals_summary_label.setText(summary)
        summary_tooltip = " ".join(palette)
        if not enabled:
            summary_tooltip = (
                "HTML dashboard output is currently off. Saved visual settings will be used "
                f"when it is enabled. Palette: {summary_tooltip}"
            )
        self.dashboard_visuals_summary_label.setToolTip(summary_tooltip)

    def open_dashboard_visual_options(self):
        try:
            from metroliza.ui.dashboard_visual_options_dialog import DashboardVisualOptionsDialog

            dialog = DashboardVisualOptionsDialog(
                self,
                settings=getattr(self, "dashboard_visual_settings", None),
                preview_group_names=dashboard_visual_group_names_from_grouping_frame(
                    getattr(self, "df_for_grouping", None)
                ),
            )
            _record_export_action(BugReportAction.WORKFLOW_EXPORT_DASHBOARD_VISUAL_OPTIONS_OPENED)
            if dialog.exec():
                self.dashboard_visual_settings = dialog.visual_settings()
                self._sync_dashboard_visual_controls()
                _record_export_action(
                    BugReportAction.WORKFLOW_EXPORT_DASHBOARD_VISUAL_OPTIONS_APPLIED
                )
            else:
                _record_export_action(
                    BugReportAction.WORKFLOW_EXPORT_DASHBOARD_VISUAL_OPTIONS_CANCELLED
                )
        except Exception as exc:
            QMessageBox.warning(self, "Dashboard visuals", f"Could not open dashboard visuals: {exc}")

    def _selected_group_analysis_level(self):
        return "standard" if self._grouping_is_applied() else "off"

    def _selected_group_analysis_scope(self):
        return "auto"
