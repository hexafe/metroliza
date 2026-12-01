"""Helpers for attaching dialog/main-window Help menus to GitHub-rendered manuals."""

from __future__ import annotations

from pathlib import Path
import types

from metroliza.ui.shortcuts import MAIN_SHORTCUTS, bind_shortcut

from metroliza.shared.docs_links import (
    DEFAULT_RELEASE_DOCS_REF,
    GITHUB_REPOSITORY_BASE_URL,
    current_release_docs_ref,
    github_blob_url as _github_blob_url,
    is_immutable_docs_ref,
)

GITHUB_RENDERED_DOCS_REF = current_release_docs_ref()


def github_blob_url(path: str | Path) -> str:
    """Return a rendered repository URL using the current environment ref."""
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
    """Return the GitHub rendered-file URL for a known manual key.

    GitHub's normal HTML page for a repository file uses a ``/blob/<ref>/...``
    path segment. That page is what gives the browser-friendly rendered Markdown
    view instead of downloading raw file contents.
    """
    relative_path = MANUAL_RELATIVE_PATHS[manual_key].lstrip("/")
    return f"{GITHUB_REPOSITORY_BASE_URL}/blob/{GITHUB_RENDERED_DOCS_REF}/{relative_path}"



def open_manual(parent, manual_key: str) -> bool:
    """Open a user manual in the default browser via GitHub."""
    try:
        url = manual_url(manual_key)
    except KeyError:
        QMessageBox.warning(parent, 'Manual not found', f'Unknown user manual key: {manual_key}')
        return False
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
    entries = list(entries)
    f1_key = f1_manual if f1_manual is not None else (entries[0][1] if entries else None)
    for label, manual_key in entries:
        action = QAction(label, parent)
        action.triggered.connect(lambda _checked=False, key=manual_key, owner=parent: open_manual(owner, key))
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
