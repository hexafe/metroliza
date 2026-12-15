"""Browse local run receipts and package the previously published files."""

from datetime import datetime
from functools import partial
from pathlib import Path

from PyQt6.QtCore import QDate, QSignalBlocker, QThread, Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDateEdit, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from metroliza.app.analysis_history import (
    analysis_is_stale, bundle_analysis, has_report_folder_revision, load_recent_analyses,
    plan_results_bundle, result_still_matches,
)
from metroliza.app.evidence_bundle import EXTRACT_LABEL, has_bundle_identity
from metroliza.exporting.output_publication import OutputConsent
from metroliza.ui.control_state import set_available
from metroliza.ui.help_menu import attach_help_menu_to_layout
from metroliza.ui.local_file_task import LocalFileTask
from metroliza.ui.result_actions import LastResultRow


def collect_output_consent(parent, path):
    """Bind explicit replacement consent to the file the user actually saw."""
    try:
        existing = OutputConsent.for_path(path)
    except FileNotFoundError:
        return ()
    answer = QMessageBox.question(
        parent, "Replace existing file?", f"Replace {Path(path).name}? Saving overwrites its previous contents.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return (existing,) if answer == QMessageBox.StandardButton.Yes else None


def _load_history(_generation, day):
    cancelled = QThread.currentThread().isInterruptionRequested
    return load_recent_analyses(day=day, cancelled=cancelled)


def _check_report_source(receipt, _generation):
    return analysis_is_stale(receipt, cancelled=QThread.currentThread().isInterruptionRequested)


def _source_status(stale):
    if stale is None:
        return "Published · source freshness unavailable"
    return "Source changed · run again to refresh" if stale else "Published"


class BundlePreviewDialog(QDialog):
    """Prepare a fresh, reviewable snapshot whenever the sender changes the selection."""

    def __init__(self, parent, run):
        super().__init__(parent)
        self.setWindowTitle("Review results before sharing")
        self.resize(760, 600)
        self._run = run
        self._extract = None
        self._task = None
        self.plan = None
        self.outputs = QListWidget()
        self.outputs.setAccessibleName("Published outputs to share")
        self.outputs.setMaximumHeight(110)
        for path in run["files"]:
            item = QListWidgetItem(Path(path).name, self.outputs)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setCheckState(Qt.CheckState.Checked)
            item.setToolTip(path)
        self.include_data = QCheckBox(EXTRACT_LABEL)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("ZIP contents and shared identifiers")
        self.continue_button = QPushButton("Choose ZIP location…")
        self.continue_button.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Select outputs. Required dashboard resources are included automatically."))
        layout.addWidget(self.outputs)
        layout.addWidget(self.include_data)
        layout.addWidget(self.preview)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.continue_button)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self.outputs.itemChanged.connect(self._refresh)
        self.include_data.toggled.connect(self._select_extract)
        self._refresh()

    def _select_extract(self, checked):
        self._extract = None
        if checked:
            path, _ = QFileDialog.getOpenFileName(
                self, "Select a separately sanitized CSV", "", "Sanitized UTF-8 data (*.csv)",
            )
            if not path:
                with QSignalBlocker(self.include_data):
                    self.include_data.setChecked(False)
            else:
                self._extract = Path(path)
        self._refresh()

    def _refresh(self):
        self.plan = None
        reason = "Wait for the selected outputs and dashboard resources to be checked."
        set_available(self.continue_button, False, reason)
        set_available(self.outputs, False, reason)
        set_available(self.include_data, False, reason)
        self.preview.setPlainText("Checking output hashes and offline resources…")
        items = (self.outputs.item(index) for index in range(self.outputs.count()))
        selected = tuple(item.data(Qt.ItemDataRole.UserRole) for item in items
                         if item.checkState() == Qt.CheckState.Checked)
        planner = partial(plan_results_bundle, outputs=selected, sanitized_data=self._extract)
        self._task = LocalFileTask(planner, self._run)
        self._task.succeeded.connect(self._ready)
        self._task.failed.connect(self._plan_failed)
        self._task.start_owned(self, BundlePreviewDialog._finished)

    def _plan_failed(self, message):
        self.preview.setPlainText(message)
        set_available(self.continue_button, False, "Resolve the issue shown in the ZIP preview before continuing.")

    def _ready(self, plan):
        self.plan = plan
        self.preview.setPlainText(plan.preview)
        set_available(self.continue_button, True)

    def _finished(self, task):
        self._task = None
        set_available(self.outputs, True)
        set_available(self.include_data, True)
        task.deleteLater()


class AnalysisHistoryDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Analysis history")
        self.resize(690, 520)

        self.date_filter = QCheckBox("Filter by date")
        self.history_date = QDateEdit(QDate.currentDate(), calendarPopup=True)
        self.history_date.setDisplayFormat("yyyy-MM-dd")
        self.history_date.setAccessibleName("Analysis date")
        set_available(self.history_date, False, "Check Filter by date to choose a day.")
        self.runs = QListWidget()
        self.runs.setAccessibleName("Saved analyses")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Analysis settings")
        self.result = LastResultRow(self, "Saved result")
        self.pack = QPushButton("Create ZIP of results…")
        self.reload_button = QPushButton("Refresh list")
        self.close_button = QPushButton("Close")
        self.listing_notice = QLabel()
        self.listing_notice.setTextFormat(Qt.TextFormat.PlainText)
        self.listing_notice.setWordWrap(True)
        self.listing_notice.setAccessibleName("Saved analyses listing status")
        self.status = QPlainTextEdit()
        self.status.setReadOnly(True)
        self.status.setMaximumHeight(54)
        self.status.setAccessibleName("Analysis history status")

        layout = QVBoxLayout(self)
        attach_help_menu_to_layout(layout, self, [("Analysis history", "analysis_history")])
        filters = QHBoxLayout()
        filters.addWidget(self.date_filter)
        filters.addWidget(self.history_date)
        filters.addStretch(1)
        layout.addLayout(filters)
        layout.addWidget(self.runs)
        layout.addWidget(self.listing_notice)
        layout.addWidget(self.details)
        layout.addWidget(self.result)
        controls = QHBoxLayout()
        for button in (self.pack, self.reload_button, self.close_button):
            controls.addWidget(button)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        self.pack.clicked.connect(self._package)
        self.reload_button.clicked.connect(self.reload)
        self.close_button.clicked.connect(self.close)
        self.date_filter.toggled.connect(
            lambda checked: set_available(self.history_date, checked, "Check Filter by date to choose a day.")
        )
        self.date_filter.toggled.connect(self.reload)
        self.history_date.dateChanged.connect(self.reload)
        self.runs.currentItemChanged.connect(self._selection_changed)
        self._task = None
        self._listing_task = None
        self._listing_generation = 0
        self._listing_requested = False
        self._source_task = None
        self._source_pending = None
        self._source_generation = 0
        self.finished.connect(self._cancel_source_check)
        self.finished.connect(self._cancel_listing)
        self.reload()

    def reload(self):
        self._cancel_listing()
        self._listing_requested = True
        with QSignalBlocker(self.runs):
            self.runs.clear()
        self._selection_changed(None)
        self.listing_notice.setText("Reading saved analyses…")
        self.listing_notice.show()
        self._start_listing()

    def _cancel_listing(self):
        self._listing_generation += 1
        self._listing_requested = False
        if self._listing_task is not None:
            self._listing_task.requestInterruption()

    def _start_listing(self):
        if self._listing_task is not None or not self._listing_requested:
            return
        self._listing_requested = False
        day = self.history_date.date().toPyDate() if self.date_filter.isChecked() else None
        self._listing_task = LocalFileTask(_load_history, self._listing_generation, day)
        self._listing_task.succeeded.connect(self._show_listing)
        self._listing_task.failed.connect(self._listing_failed)
        self._listing_task.start_owned(self, AnalysisHistoryDialog._listing_finished)

    def _listing_is_current(self, task):
        return task is not None and task is self._listing_task and task.args[0] == self._listing_generation

    def _show_listing(self, listing):
        if not self._listing_is_current(self.sender()):
            return
        with QSignalBlocker(self.runs):
            for run in listing.receipts:
                at = datetime.fromisoformat(run["at"]).astimezone().strftime("%Y-%m-%d %H:%M")
                label = {"recipe": "Recipe", "csv": "CSV Summary", "reports": "Reports", "industrial": "Industrial"}.get(
                    run["kind"], run["kind"],
                )
                item = QListWidgetItem(f"{at} · {label} · {Path(run['files'][0]).name}")
                item.setData(Qt.ItemDataRole.UserRole, run)
                self.runs.addItem(item)
            self.runs.setCurrentRow(0)
        self._selection_changed(self.runs.currentItem())
        if listing.partial:
            self.listing_notice.setText("Partial history list. Some saved analyses may be missing.")
        elif not listing.receipts:
            notice = (
                "No saved analyses for this date." if self.date_filter.isChecked()
                else "Completed exports will appear here."
            )
            self.listing_notice.setText(notice)
        else:
            self.listing_notice.hide()

    def _listing_failed(self, _error):
        if self._listing_is_current(self.sender()):
            self.listing_notice.setText("Could not read the analysis history. Saved receipts are retained.")

    def _listing_finished(self, task):
        self._listing_task = None
        task.deleteLater()
        self._start_listing()

    def refresh_database_source(self, database):
        """Recheck the displayed run after a committed edit to its input database."""
        current = self.runs.currentItem()
        if current is None:
            return
        source = current.data(Qt.ItemDataRole.UserRole).get("source")
        if not isinstance(source, str) or not source:
            return
        try:
            same_source = Path(source).resolve() == Path(database).resolve()
        except (OSError, RuntimeError, ValueError):
            return
        if same_source:
            self._selection_changed(current)

    def _update_pack_availability(self, run):
        if run is None:
            set_available(self.pack, False, "Select a saved run to create a ZIP.")
        elif self._task is not None:
            set_available(self.pack, False, "Wait for the current ZIP to finish.")
        elif not has_bundle_identity(run):
            set_available(self.pack, False, "Run the analysis again to create a verifiable bundle")
        else:
            set_available(self.pack, True)

    def _selection_changed(self, current, _previous=None):
        self._cancel_source_check()
        run = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self._update_pack_availability(run)
        if run is None:
            self.details.clear()
            self.result.clear()
            return
        self.details.setPlainText(self._describe(run))
        validate = partial(result_still_matches, run)
        available = [path for path in run["files"] if validate(path)]
        if len(available) < len(run["files"]):
            outcome = "One or more output files were moved or replaced."
            set_available(
                self.pack, False,
                "An output moved or changed. Run the analysis again to package fresh results.",
            )
        elif has_report_folder_revision(run):
            outcome = "Published · checking report sources…"
            self._source_pending = run
            self._start_source_check()
        else:
            outcome = _source_status(analysis_is_stale(run))
        self.result.set_result(outcome, available, validate=validate)

    def _cancel_source_check(self):
        self._source_generation += 1
        self._source_pending = None
        if self._source_task is not None:
            self._source_task.requestInterruption()

    def _start_source_check(self):
        if self._source_task is not None or self._source_pending is None:
            return
        run, self._source_pending = self._source_pending, None
        self._source_task = LocalFileTask(_check_report_source, run, self._source_generation)
        self._source_task.succeeded.connect(self._show_source_check)
        self._source_task.failed.connect(self._source_check_failed)
        self._source_task.start_owned(self, AnalysisHistoryDialog._source_check_finished)

    def _source_check_failed(self, _error):
        self._show_source_check(None)

    def _show_source_check(self, stale):
        task = self.sender()
        if task is not self._source_task or task.args[1] != self._source_generation:
            return
        run = task.args[0]
        validate = partial(result_still_matches, run)
        available = [path for path in run["files"] if validate(path)]
        outcome = _source_status(stale)
        if len(available) < len(run["files"]):
            outcome = "One or more output files were moved or replaced."
            set_available(
                self.pack, False,
                "An output moved or changed. Run the analysis again to package fresh results.",
            )
        self.result.set_result(outcome, available, validate=validate)

    def _source_check_finished(self, task):
        self._source_task = None
        task.deleteLater()
        self._start_source_check()

    def _describe(self, run):
        source = run.get("source")
        lines = [f"Input: {source}"] if source else []
        for field, value in run["settings"].items():
            if isinstance(value, (tuple, list)):
                value = ", ".join(map(str, value))
            lines.append(f"{field}: {value}")
        return "\n".join(lines) or "No additional settings were recorded for this run."

    def _package(self):
        current = self.runs.currentItem()
        if current is None or not self.pack.isEnabled():
            return
        run = current.data(Qt.ItemDataRole.UserRole)
        review = BundlePreviewDialog(self, run)
        try:
            if review.exec() != QDialog.DialogCode.Accepted or review.plan is None:
                return
            plan = review.plan
        finally:
            review.deleteLater()
        first_file = plan.files[0].path
        proposed = first_file.with_name(f"{first_file.stem}_results.zip")
        selected, _ = QFileDialog.getSaveFileName(
            self, "Create ZIP of published results", str(proposed), "ZIP archive (*.zip)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not selected:
            return
        path = Path(selected)
        if path.suffix.lower() != ".zip":
            path = path.with_suffix(".zip")
        try:
            consents = collect_output_consent(self, path)
        except OSError as exc:
            self.status.setPlainText(str(exc))
            return
        if consents is not None:
            self.status.setPlainText("Writing and verifying the reviewed results ZIP…")
            self._task = LocalFileTask(bundle_analysis, plan, path, consents)
            self._update_pack_availability(run)
            self._task.succeeded.connect(self._packaged)
            self._task.failed.connect(self.status.setPlainText)
            self._task.start_owned(self, AnalysisHistoryDialog._task_finished)

    def _packaged(self, path):
        self.status.setPlainText(f"Verified ZIP saved to {path}")

    def _task_finished(self, task):
        self._task = None
        self._selection_changed(self.runs.currentItem())
        task.deleteLater()
