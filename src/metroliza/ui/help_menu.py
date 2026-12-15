"""Helpers for attaching dialog/main-window Help menus to build-specific offline manuals."""

from __future__ import annotations

from pathlib import Path
import types

from metroliza.app.offline_manual import local_manual, manual_link_options
from metroliza.ui.shortcuts import MAIN_SHORTCUTS, bind_shortcut

from metroliza.shared.docs_links import (
    DEFAULT_RELEASE_DOCS_REF,
    current_release_docs_ref,
    github_blob_url as _github_blob_url,
    is_immutable_docs_ref,
)

GITHUB_RENDERED_DOCS_REF = current_release_docs_ref()


def github_blob_url(path: str | Path) -> str:
    """Return a rendered repository URL using the current environment ref."""
    if Path(path).as_posix().lstrip("/").startswith("docs/user_manual/"):
        return _github_blob_url(path, **manual_link_options())
    return _github_blob_url(path)


try:
    import PyQt6.QtCore as QtCore
    import PyQt6.QtGui as QtGui
    import PyQt6.QtWidgets as QtWidgets
except (ImportError, OSError, RuntimeError):
    QtCore = types.SimpleNamespace()
    QtGui = types.SimpleNamespace()
    QtWidgets = types.SimpleNamespace()


REPO_ROOT = Path(__file__).resolve().parents[3]
USER_MANUAL_ROOT = REPO_ROOT / 'docs' / 'user_manual'
MANUAL_RELATIVE_PATHS = {
    'main_window': 'docs/user_manual/main_window.md',
    'parsing': 'docs/user_manual/parsing.md',
    'recipes': 'docs/user_manual/recipes.md',
    'help_startup_and_license': 'docs/user_manual/help_startup_and_license.md',
    'modify_database': 'docs/user_manual/modify_database.md',
    'export_overview': 'docs/user_manual/export_overview.md',
    'export_filtering': 'docs/user_manual/export_filtering.md',
    'export_grouping': 'docs/user_manual/export_grouping.md',
    'csv_summary': 'docs/user_manual/csv_summary.md',
    'characteristic_name_matching': 'docs/user_manual/characteristic_name_matching.md',
    'industrial_data': 'docs/user_manual/industrial_data.md',
    'realtime_industrial_monitoring': 'docs/user_manual/realtime_industrial_monitoring.md',
    'diagnostic_incidents': 'docs/user_manual/diagnostic_incidents.md',
    'dashboard_visuals': 'docs/user_manual/dashboard_visuals.md',
    'parser_profiles': 'docs/user_manual/parser_profiles.md',
    'metadata_enrichment': 'docs/user_manual/main_window.md',
    'database_copy': 'docs/user_manual/main_window.md',
    'analysis_history': 'docs/user_manual/main_window.md',
    'verify_bundle': 'docs/user_manual/main_window.md',
    'recipe_editor': 'docs/user_manual/recipes.md',
    'grouping_rules': 'docs/user_manual/export_grouping.md',
    'group_analysis': 'docs/user_manual/group_analysis/user_manual.md',
    'csv_filter': 'docs/user_manual/csv_summary.md',
    'csv_grouping': 'docs/user_manual/csv_grouping_controls.md',
    'csv_metrics': 'docs/user_manual/csv_summary.md',
    'industrial_sources': 'docs/user_manual/industrial_data.md',
    'industrial_sql': 'docs/user_manual/industrial_data.md',
    'industrial_sync': 'docs/user_manual/industrial_data.md',
    'industrial_filters': 'docs/user_manual/industrial_data.md',
    'industrial_grouping': 'docs/user_manual/industrial_data.md',
    'industrial_export': 'docs/user_manual/industrial_data.md',
    'industrial_links': 'docs/user_manual/industrial_data.md',
    'production_filters': 'docs/user_manual/industrial_data.md',
    'production_analysis': 'docs/user_manual/industrial_data.md',
    'troubleshooting': 'docs/user_manual/diagnostic_incidents.md',
    'diagnostic_zip': 'docs/user_manual/diagnostic_incidents.md',
}
MANUAL_ANCHORS = {
    'main_window': 'choose-a-workflow',
    'parsing': 'review-and-select',
    'recipes': 'quick-report-flows',
    'help_startup_and_license': 'startup-and-license-checks',
    'modify_database': 'what-this-tool-changes',
    'export_overview': 'before-you-start',
    'export_filtering': 'what-filtering-does',
    'export_grouping': 'what-grouping-is-for',
    'csv_summary': 'full-workflow',
    'characteristic_name_matching': 'main-dialog-overview',
    'industrial_data': 'when-to-use-industrial-data',
    'realtime_industrial_monitoring': 'using-the-monitor-dialog',
    'diagnostic_incidents': 'diagnostic-incidents',
    'dashboard_visuals': 'what-the-dialog-is-for',
    'parser_profiles': 'before-you-start',
    'metadata_enrichment': 'tools--enrich-existing-database-metadata',
    'database_copy': 'database-copies',
    'analysis_history': 'analysis-history',
    'verify_bundle': 'verify-a-results-bundle',
    'recipe_editor': 'your-own-recipes',
    'grouping_rules': 'reusing-grouping-rules',
    'group_analysis': 'how-to-read-group-comparisons',
    'csv_filter': '2-filter-rows',
    'csv_grouping': 'csv--excel-grouping-controls',
    'csv_metrics': '3-review-and-choose-metrics',
    'industrial_sources': 'set-up-a-production-source',
    'industrial_sql': 'sql-query',
    'industrial_sync': 'fetch-rows-to-the-local-cache',
    'industrial_filters': 'guided-filters',
    'industrial_grouping': 'cached-workbook-export',
    'industrial_export': 'cached-workbook-export',
    'industrial_links': 'manual-production-links',
    'production_filters': 'filter-cached-rows',
    'production_analysis': 'open-cached-rows-in-csv-summary',
    'troubleshooting': 'troubleshooting',
    'diagnostic_zip': 'save-the-current-preview',
}
# The immutable source fallback precedes these new local sections. Use the closest
# existing headings there. Packaged builds point directly at their own commit.
PINNED_SECTION_FALLBACKS = {
    "main_window": "what-this-window-is",
    "database_copy": "menu-actions",
    "analysis_history": "report-preparation-and-output",
    "verify_bundle": "verify-a-results-zip-from-the-command-line",
    "production_filters": "guided-filters",
    "troubleshooting": "diagnostic-incidents",
}
WORKSPACE_MANUALS = {
    'home': 'main_window',
    'reports': 'parsing',
    'csv_summary': 'csv_summary',
    'industrial_data': 'industrial_data',
    'realtime_monitor': 'realtime_industrial_monitoring',
    'parser_profiles': 'parser_profiles',
    'tools': 'metadata_enrichment',
    'receptury': 'recipes',
}
MANUAL_PATHS = {key: REPO_ROOT / relative_path for key, relative_path in MANUAL_RELATIVE_PATHS.items()}

class _FallbackAction:
    def __init__(self, *_args, **_kwargs):
        self.triggered = types.SimpleNamespace(connect=lambda *_a, **_k: None)


class _FallbackMenu:
    def __init__(self):
        self.actions = []

    def addAction(self, action):
        self.actions.append(action)


class _FallbackMenuBar:
    def __init__(self, *_args, **_kwargs):
        self.menus = []

    def addMenu(self, _title):
        menu = _FallbackMenu()
        self.menus.append(menu)
        return menu


class _FallbackMessageBox:
    @staticmethod
    def warning(*_args, **_kwargs):
        return None


class _FallbackDesktopServices:
    @staticmethod
    def openUrl(*_args, **_kwargs):
        return False


class _FallbackUrl:
    def __init__(self, url=''):
        self._url = str(url or '')

    @classmethod
    def fromLocalFile(cls, local_file):
        return cls(local_file)

    def toLocalFile(self):
        return self._url

    def toString(self):
        return self._url


QAction = getattr(QtGui, 'QAction', _FallbackAction)
QDesktopServices = getattr(QtGui, 'QDesktopServices', _FallbackDesktopServices)
QMenuBar = getattr(QtWidgets, 'QMenuBar', _FallbackMenuBar)
QMessageBox = getattr(QtWidgets, 'QMessageBox', _FallbackMessageBox)
QUrl = getattr(QtCore, 'QUrl', _FallbackUrl)


def manual_path(manual_key: str) -> Path:
    """Return the local manual path for a known manual key."""
    return MANUAL_PATHS[manual_key]


def manual_url(manual_key: str) -> str:
    """Return the browser fallback, including the release identity and section."""
    path = MANUAL_RELATIVE_PATHS[manual_key]
    options = manual_link_options(source_ref=GITHUB_RENDERED_DOCS_REF)
    options["ref"] = options["ref"] or current_release_docs_ref()
    anchor = MANUAL_ANCHORS[manual_key]
    if options["ref"] == DEFAULT_RELEASE_DOCS_REF:
        anchor = PINNED_SECTION_FALLBACKS.get(manual_key, anchor)
    return f"{_github_blob_url(path, **options)}#{anchor}"


def open_manual(parent, manual_key: str) -> bool:
    """Open this build's manual first. Never substitute checkout files for a frozen build."""
    if manual_key not in MANUAL_RELATIVE_PATHS:
        QMessageBox.warning(parent, 'Manual not found', f'Unknown user manual key: {manual_key}')
        return False
    if hasattr(QtWidgets, "QApplication") and isinstance(QtWidgets.QApplication.instance(), QtWidgets.QApplication):
        from metroliza.ui.offline_manual_dialog import OfflineManualDialog

        manual = local_manual()
        if manual is not None:
            page = MANUAL_RELATIVE_PATHS[manual_key].removeprefix("docs/user_manual/")
            dialog = OfflineManualDialog(parent, manual)
            try:
                if dialog.show_section(page, MANUAL_ANCHORS[manual_key]):
                    dialog.exec()
                    return True
            finally:
                from PyQt6 import sip

                if not sip.isdeleted(dialog):
                    dialog.deleteLater()
    url = manual_url(manual_key)
    if QDesktopServices.openUrl(QUrl(url)):
        return True
    QMessageBox.warning(
        parent,
        'Could not open manual',
        'Metroliza could not open the manual in your default browser. '
        f'Open this link manually:\n\n{url}',
    )
    return False


def build_help_menu(parent, entries, *, menu_bar=None, f1_manual=None):
    """Create a Help menu with one action per manual entry.

    Args:
        parent: Dialog or window owning the menu.
        entries: Iterable of ``(label, manual_key)`` tuples.
        menu_bar: Existing menu bar to attach to. When omitted, a new ``QMenuBar``
            is created for layout-based dialogs.
        f1_manual: Manual key that F1 opens; defaults to the first entry. Set it when
            the window's own manual is not listed first.
    """
    resolved_menu_bar = menu_bar or QMenuBar(parent)
    help_menu = resolved_menu_bar.addMenu('Help')
    if hasattr(parent, "installEventFilter"):
        from metroliza.ui.troubleshooting import attach_error_help

        attach_error_help(parent)
    entries = list(entries)
    f1_key = f1_manual if f1_manual is not None else (entries[0][1] if entries else None)
    for label, manual_key in entries:
        action = QAction(label, parent)
        if hasattr(action, "setData"):
            action.setData(manual_key)
            action.triggered.connect(lambda _checked=False, item=action: open_manual(parent, item.data()))
        else:
            action.triggered.connect(lambda _checked=False, key=manual_key: open_manual(parent, key))
        help_menu.addAction(action)
        # Embedded Reports shares the shell's F1. A dialog owns its own manual.
        if manual_key == f1_key and hasattr(action, 'setShortcut') and parent.isWindow():
            f1_key = None  # bind once
            bind_shortcut(action, MAIN_SHORTCUTS['manual'][0])
            parent.addAction(action)
    return resolved_menu_bar, help_menu


def attach_help_menu_to_layout(layout, parent, entries, *, f1_manual=None):
    """Attach a Help menu to a dialog layout when the layout supports menu bars."""
    dialog_menu_bar, help_menu = build_help_menu(parent, entries, f1_manual=f1_manual)
    if hasattr(layout, 'setMenuBar'):
        layout.setMenuBar(dialog_menu_bar)
    return dialog_menu_bar, help_menu


__all__ = [
    'DEFAULT_RELEASE_DOCS_REF',
    'GITHUB_RENDERED_DOCS_REF',
    'current_release_docs_ref',
    'is_immutable_docs_ref',
    'MANUAL_ANCHORS',
    'PINNED_SECTION_FALLBACKS',
    'WORKSPACE_MANUALS',
    'MANUAL_PATHS',
    'MANUAL_RELATIVE_PATHS',
    'USER_MANUAL_ROOT',
    'attach_help_menu_to_layout',
    'build_help_menu',
    'github_blob_url',
    'manual_path',
    'manual_url',
    'open_manual',
]
