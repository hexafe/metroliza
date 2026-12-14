"""Verify an explicitly selected local results bundle away from the GUI thread."""

from metroliza.ui.help_menu import attach_help_menu_to_layout
from PyQt6.QtCore import QThread, Qt
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QProgressBar, QVBoxLayout

from metroliza.app.analysis_history import BundleVerification, verify_results_bundle
from metroliza.ui.local_file_task import LocalFileTask
from metroliza.ui.ui_foundation import apply_metroliza_theme


def _verify_bundle(path):
    return verify_results_bundle(path, cancelled=QThread.currentThread().isInterruptionRequested)


class BundleVerificationDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Verify results bundle"))
        self._task = None
        self._dismissed = False
        self.status = QLabel(self.tr("Checking the files against the bundle manifest…"))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        attach_help_menu_to_layout(layout, self, [("Verify results", "verify_bundle")])
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.buttons)
        apply_metroliza_theme(self)

    def verify(self, path, owner, on_finished):
        task = LocalFileTask(_verify_bundle, path)
        self._task = task
        task.succeeded.connect(self._show_result)
        task.failed.connect(self._show_failure)
        task.finished.connect(self._forget_task)
        task.start_owned(owner, on_finished)

    def done(self, result):
        self._dismissed = True
        if self._task is not None:
            self._task.requestInterruption()
            self._forget_task()
        super().done(result)

    def _forget_task(self):
        self._task = None

    def _show_result(self, result):
        messages = {
            BundleVerification.VERIFIED: self.tr("Results bundle matches its manifest."),
            BundleVerification.INVALID: self.tr("Could not read a valid Metroliza results bundle."),
            BundleVerification.UNSUPPORTED: self.tr("The results bundle uses an unsupported manifest version."),
            BundleVerification.MEMBER_MISMATCH: self.tr("The results bundle contains missing or unexpected files."),
            BundleVerification.HASH_MISMATCH: self.tr("A results bundle file does not match its saved checksum."),
        }
        if result is not BundleVerification.CANCELLED:
            self._show_message(messages[result])

    def _show_failure(self, _error):
        self._show_message(self.tr("Could not verify the results bundle."))

    def _show_message(self, message):
        if not self._dismissed:
            self.status.setText(message)
            self.progress.hide()
            self.buttons.setStandardButtons(QDialogButtonBox.StandardButton.Close)
