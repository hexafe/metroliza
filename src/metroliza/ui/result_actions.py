"""In-session result access shared by Export and CSV Summary."""

import logging
from datetime import datetime
from functools import partial
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QLabel, QMessageBox, QPushButton, QHBoxLayout, QVBoxLayout, QWidget

from metroliza.shared.path_checks import path_is_dir, path_is_file


logger = logging.getLogger(__name__)

COPY_PATHS_LABEL = "Copy paths"


def existing_result_files(paths):
    """Accept only explicitly produced local workbook/dashboard files."""
    return tuple(dict.fromkeys(
        Path(path) for path in paths if path and Path(path).suffix.lower() in {".xlsx", ".html", ".htm"}
        and path_is_file(path)
    ))


def export_result_files(result):
    return existing_result_files(
        artifact.location for artifact in result.artifacts
        if artifact.artifact_id in {"workbook", "html_dashboard"}
        and artifact.status.value in {"complete", "partial"}
    )


def _result_file_is_current(parent, path, validate=None):
    """Warn and return False unless the file still exists and passes its replacement check."""
    if not path_is_file(path):
        QMessageBox.warning(parent, "Output unavailable", f"{path}\nThis file was moved or deleted. Locate it or run again.")
        return False
    if validate is not None and not validate(path):
        QMessageBox.warning(parent, "Output changed", "This file was replaced after the analysis. Open its newer run or run again.")
        return False
    return True


def activate_result_file(parent, path, _checked=False, *, reveal=None, validate=None):
    """Revalidate at every click; never substitute a different output."""
    path = Path(path)
    try:
        if not _result_file_is_current(parent, path, validate):
            return
        if reveal is not None:
            reveal(path)
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
            QMessageBox.warning(parent, "Unable to open output", f"Could not open {path}. Check its associated application and try again.")
    except Exception as exc:
        # Called from Qt slots: an escaping exception (e.g. a failed shell reveal,
        # subprocess.CalledProcessError) would abort the process.
        logger.warning("Opening result %s failed: %s", path, type(exc).__name__)
        # A nested native dialog may have destroyed the owner.
        if parent is None or not sip.isdeleted(parent):
            QMessageBox.warning(parent, "Unable to open output", f"Could not open {path}. Check that it exists and try again.\n{type(exc).__name__}")


def copy_result_paths(parent, paths, _checked=False, *, validate=None):
    """Copy all displayed paths or none: every file must pass the click-time checks first."""
    from PyQt6.QtWidgets import QApplication

    paths = tuple(Path(path) for path in paths)
    try:
        if paths and all(_result_file_is_current(parent, path, validate) for path in paths):
            QApplication.clipboard().setText("\n".join(str(path.absolute()) for path in paths))
    except Exception as exc:
        logger.warning("Copying result paths failed: %s", type(exc).__name__)
        if parent is None or not sip.isdeleted(parent):
            QMessageBox.warning(parent, "Unable to copy paths", f"Could not copy the output paths.\n{type(exc).__name__}")


def open_local_link(parent, path):
    """Open a local link target: folders as folders, files with the click-time checks."""
    path = Path(path)
    if path_is_dir(path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
            QMessageBox.warning(parent, "Unable to open folder", f"Could not open {path}.")
        return
    activate_result_file(parent, path)


def _reveal(path):
    from metroliza.ui.export_dialog import reveal_file_in_explorer

    reveal_file_in_explorer(path)


def _result_file_stamp(path):
    try:
        entry = path.stat()
    except OSError:
        return None
    return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


def add_result_actions(parent, paths, add_button, *, labels=("Open workbook", "Open dashboard", "Show in folder"),
                       validate=None, copy_label=None):
    """Use the same labels, URLs and safety checks in messages and retained rows.

    A non-empty copy_label opts in to one button that copies the displayed paths.
    """
    paths = existing_result_files(paths)
    for suffixes, label in (({".xlsx"}, labels[0]), ({".html", ".htm"}, labels[1])):
        for path in paths:
            if path.suffix.lower() in suffixes:
                button = add_button(label)
                button.setAccessibleName(label)
                button.setToolTip(str(path))
                button.clicked.connect(partial(activate_result_file, parent, path, validate=validate))
    if paths:
        button = add_button(labels[2])
        button.setAccessibleName(labels[2])
        button.setToolTip(str(paths[0]))
        button.clicked.connect(partial(activate_result_file, parent, paths[0], reveal=_reveal, validate=validate))
        if copy_label:
            button = add_button(copy_label)
            button.setAccessibleName(copy_label)
            button.setToolTip("\n".join(str(path) for path in paths))
            displayed_stamps = {path: _result_file_stamp(path) for path in paths}

            def validate_copy_path(path):
                displayed = displayed_stamps[path]
                return (
                    displayed is not None
                    and (validate is None or validate(path))
                    and _result_file_stamp(path) == displayed
                )

            button.clicked.connect(partial(copy_result_paths, parent, paths, validate=validate_copy_path))


def compact_context(context):
    """Use basenames in small surfaces and keep the original paths in details."""
    parts = []
    for line in context.splitlines():
        key, separator, value = line.partition(": ")
        if key in {"Source", "Database", "Cache"}:
            value = Path(value).name or value
        parts.append((key + separator + value)[:120])
    return " · ".join(parts)


class LastResultRow(QWidget):
    """Compact, window-local result summary; cleared only when a new run starts."""

    def __init__(self, parent, label):
        super().__init__(parent)
        self.label = label
        self.setAccessibleName(label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.summary = QLabel(self)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setAccessibleName(f"{label} summary")
        layout.addWidget(self.summary)
        self.actions = QHBoxLayout()
        layout.addLayout(self.actions)
        self.clear()

    def clear(self):
        while self.actions.count():
            item = self.actions.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.summary.clear()
        self.setAccessibleDescription("")
        self.summary.setToolTip("")
        self.summary.setAccessibleDescription("")
        self.hide()

    def show_outcome(self, outcome, *, counts="", preview=""):
        """Keep submitted inputs with the result and the exact group preview last."""
        context = compact_context(outcome.context)
        lines = " · ".join(filter(None, (context, counts, preview)))
        self.set_result(outcome.completion_label, outcome.paths, counts=lines, accessible_description=preview)
        if outcome.context:
            details = "\n".join(filter(None, (outcome.context, self.summary.toolTip())))
            self.summary.setToolTip(details)
            self.setAccessibleDescription(details)
            if not preview:
                self.summary.setAccessibleDescription("\n".join(filter(None, (counts, details))))

    def mark_source_changed(self):
        notice = " · Source changed. Run again to refresh."
        current = self.summary.text()
        if current and not current.endswith(notice):
            self.summary.setText(current + notice)

    def set_result(self, outcome, paths=(), *, counts="", validate=None, accessible_description=""):
        self.clear()
        paths = existing_result_files(paths)
        parts = [self.label, outcome, datetime.now().strftime("%H:%M")]
        parts.extend(path.name for path in paths)
        if counts:
            parts.append(counts)
        self.summary.setText(" · ".join(parts))
        self.summary.setAccessibleDescription(accessible_description)
        self.summary.setToolTip("\n".join(str(path) for path in paths))

        def add_button(label):
            button = QPushButton(label, self)
            button.setAutoDefault(False)
            self.actions.addWidget(button)
            return button

        add_result_actions(self.window(), paths, add_button, validate=validate, copy_label=COPY_PATHS_LABEL)
        self.actions.addStretch(1)
        self.show()
