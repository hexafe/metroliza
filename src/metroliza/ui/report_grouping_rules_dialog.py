"""Edit and preview reusable grouping rules in the Reports workflow."""

from pathlib import Path

from PyQt6.QtCore import QIODeviceBase, QSaveFile, QSignalBlocker, QThread, Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHeaderView, QHBoxLayout, QLabel, QLineEdit,
    QMenuBar, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from metroliza.reports.report_grouping_rules import (
    MAX_LABEL_CHARS, MAX_PRESET_BYTES, ReportGroupingDraft,
    ReportGroupingSource, dump_grouping_preset, load_grouping_preset, preview_grouping_preset,
)
from metroliza.ui import detached_threads
from metroliza.ui.local_file_task import LocalFileTask
from metroliza.ui.shortcuts import MAIN_SHORTCUTS, bind_shortcut
from metroliza.ui.ui_foundation import apply_metroliza_theme, configure_window_size

_JSON_FILTER = "Grouping presets (*.json)"


def _run_rule_preview(preset, database, filter_query):
    source = ReportGroupingSource.capture(database, filter_query)
    return preview_grouping_preset(preset, source, should_cancel=QThread.currentThread().isInterruptionRequested)


class ReportGroupingRulesDialog(QDialog):
    def __init__(self, parent, database, filter_query, palette, *, draft=None):
        super().__init__(parent)
        self.setWindowTitle("Report grouping rules")
        self._database = database
        self._filter_query = filter_query
        self._palette = tuple(palette)
        self._preview_task = None
        self._preview = None
        self._preview_preset = None
        self.accepted_preview = None
        self.kept_preset = None

        self.name_input = QLineEdit()
        self.name_input.setMaxLength(MAX_LABEL_CHARS * 2)
        name_label = QLabel("&Preset name")
        name_label.setBuddy(self.name_input)

        self.rules_table = QTableWidget(0, 3)
        self.rules_table.setAccessibleName("Ordered grouping rules")
        self.rules_table.setHorizontalHeaderLabels(("Group name", "Color", "Typed rule"))
        self.rules_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.rules_table.setColumnWidth(0, 155)
        self.rules_table.setColumnWidth(1, 90)

        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setAccessibleName("Grouping rule status")
        self.preview_output = QPlainTextEdit()
        self.preview_output.setReadOnly(True)
        self.preview_output.setAccessibleName("Grouping rule preview")
        self.preview_output.setMaximumHeight(150)
        self.default_checkbox = QCheckBox("Assign remaining reports to POPULATION")
        self.preview_button = self._button("Preview", self._preview_rules)
        self.apply_button = self._button("Use rule grouping", self._apply)
        self.apply_button.setEnabled(False)

        layout = QVBoxLayout(self)
        menu_bar = QMenuBar(self)
        help_menu = menu_bar.addMenu("Help")
        help_action = QAction("Grouping rule help", self)
        bind_shortcut(help_action, MAIN_SHORTCUTS["manual"][0])
        help_action.triggered.connect(self._show_rule_help)
        self.addAction(help_action)
        help_menu.addAction(help_action)
        layout.setMenuBar(menu_bar)
        layout.addLayout(self._row(name_label, self.name_input))
        layout.addWidget(self.rules_table)
        layout.addLayout(self._row(
            self._button("Add group", self._add_group), self._button("Remove", self._remove_group),
            self._button("Up", lambda: self._move_group(-1)),
            self._button("Down", lambda: self._move_group(1)),
            self._button("Open preset…", self._open_preset),
            self._button("Save preset…", self._save_preset),
        ))
        hint = QLabel(
            'Use Reference, Part, Revision, Template, Sample or Date. '
            'Try Reference="001" AND Date>=2026-01-01. Using rules replaces the current grouping.'
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addWidget(self.preview_output)
        layout.addWidget(self.feedback)
        layout.addWidget(self.default_checkbox)
        layout.addLayout(self._row(
            self.preview_button, self._button("Cancel", self.reject),
            self._button("Keep draft", self._keep_draft),
            self.apply_button,
        ))

        if draft is None:
            self._draft = ReportGroupingDraft()
            self._add_group()
        else:
            self._load_preset(draft)
        self.name_input.textChanged.connect(self._invalidate_preview)
        self.rules_table.itemChanged.connect(self._edit_group)
        self.default_checkbox.toggled.connect(self._update_apply_button)
        self.finished.connect(self._invalidate_preview)
        self._invalidate_preview()
        apply_metroliza_theme(self)
        configure_window_size(self, minimum=(660, 480), initial=(820, 570), screen_margin=44)

    def _show_rule_help(self):
        QMessageBox.information(
            self,
            "Grouping rules",
            "Write rules for reports in the current filter scope. Use Reference, Part, Revision, "
            "Template, Sample or Date.\n\n"
            'Try Reference="001" AND Date>=2026-01-01\n\n'
            "Preview shows group counts, overlaps and unassigned reports. Resolve overlaps before applying. "
            "With POPULATION checked, unassigned reports join POPULATION. With it unchecked, every "
            "report must match a rule before applying. Use rule grouping replaces the grouping for this export.",
        )

    @staticmethod
    def _row(*widgets):
        layout = QHBoxLayout()
        for widget in widgets:
            layout.addWidget(widget)
        return layout

    @staticmethod
    def _button(label, callback):
        button = QPushButton(label)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        return button

    def _add_group(self):
        row = self.rules_table.rowCount()
        color = self._palette[row % len(self._palette)] if self._palette else "#DAE9F6"
        try:
            self._draft.add_group("", color, "")
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self._render_groups(row)

    def _render_groups(self, selected):
        table = self.rules_table
        groups = self._draft.groups
        with QSignalBlocker(table):
            table.setRowCount(len(groups))
            for row, group in enumerate(groups):
                for column, value in enumerate((group.label, group.color, group.expression)):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(Qt.ItemDataRole.UserRole, group.group_id)
                    table.setItem(row, column, item)
            if groups:
                table.setCurrentCell(min(selected, len(groups) - 1), 0)
        self._invalidate_preview()

    def _group_id(self, row):
        return self.rules_table.item(row, 0).data(Qt.ItemDataRole.UserRole)

    def _edit_group(self, item):
        field = ("label", "color", "expression")[item.column()]
        self._draft.edit_group(self._group_id(item.row()), **{field: item.text()})
        self._invalidate_preview()

    def _remove_group(self):
        row = self.rules_table.currentRow()
        if row >= 0:
            self._draft.remove_group(self._group_id(row))
            self._render_groups(row)

    def _move_group(self, offset):
        table = self.rules_table
        row = table.currentRow()
        target = row + offset
        if row >= 0 and 0 <= target < table.rowCount():
            self._draft.move_group(self._group_id(row), target)
            self._render_groups(target)

    def _read_draft(self):
        return self._draft.snapshot(self.name_input.text())

    def _invalidate_preview(self):
        if self._preview_task is not None:
            self._preview_task.requestInterruption()
        self._preview = None
        self._preview_preset = None
        self.preview_output.clear()
        self.feedback.setText("Preview before using these rules. Applying rules replaces the current grouping.")
        self._update_apply_button()

    def _update_apply_button(self):
        preview = self._preview
        include_population = self.default_checkbox.isChecked()
        self.apply_button.setEnabled(bool(
            preview and not preview.overlap_count
            and (not preview.unassigned_count or include_population)
        ))
        if preview is None:
            return
        if preview.overlap_count:
            self.feedback.setText("Edit the rules to resolve overlaps before using this grouping.")
        elif preview.unassigned_count and not include_population:
            self.feedback.setText(
                "Choose POPULATION or edit the rules. Every report must be assigned before applying."
            )
        elif preview.unassigned_count:
            self.feedback.setText(
                "Unassigned reports will be included in POPULATION. Applying rules replaces the current grouping."
            )
        else:
            self.feedback.setText("Review the preview. Applying rules replaces the current grouping.")

    def _preview_rules(self):
        if self._preview_task is not None:
            return
        self._invalidate_preview()
        try:
            preset = self._read_draft()
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return

        task = LocalFileTask(_run_rule_preview, preset, self._database, self._filter_query)
        self._preview_task = task
        self._preview_preset = preset
        self.preview_button.setEnabled(False)
        self.feedback.setText("Previewing grouping rules…")
        task.succeeded.connect(self._show_rule_preview)
        task.failed.connect(self._rule_preview_failed)
        try:
            task.start_owned(self, ReportGroupingRulesDialog._finish_rule_preview)
        except RuntimeError:
            detached_threads.discard(task)
            self._rule_preview_failed("Could not start the grouping preview. Try again.")
            self._finish_rule_preview(task)
            task.deleteLater()
        else:
            # Keep cleanup independent of the dialog, which may close during the read.
            detached_threads.run_when_finished((task,), task.deleteLater)

    def _finish_rule_preview(self, task):
        if self._preview_task is task:
            self._preview_task = None
            self.preview_button.setEnabled(True)

    def _rule_preview_failed(self, message):
        if self._preview_preset is not None:
            self._preview_preset = None
            self.feedback.setText(message)

    def _show_rule_preview(self, preview):
        # Edits and dismissal invalidate even a result already queued for the GUI.
        if self._preview_preset is None:
            return
        lines = [f"{label} · {count:,} reports" for label, count in preview.counts]
        for label, count, sample in (
            ("Overlaps", preview.overlap_count, preview.overlap_sample),
            ("Unassigned", preview.unassigned_count, preview.unassigned_sample),
        ):
            detail = "   (report IDs " + ", ".join(map(str, sample)) + ")" if sample else ""
            lines.append(f"{label} · {count:,}{detail}")
        self.preview_output.setPlainText("\n".join(lines))
        self._preview = preview
        self._update_apply_button()

    def _apply(self):
        if not self.apply_button.isEnabled() or self._preview is None:
            return
        try:
            self._preview.source.require_current(self._database, self._filter_query, exact_stamp=True)
        except (OSError, ValueError) as exc:
            self._invalidate_preview()
            self.feedback.setText(str(exc))
            return
        self.accepted_preview = self._preview
        self.kept_preset = self._preview_preset
        self.accept()

    def _keep_draft(self):
        try:
            self.kept_preset = self._read_draft()
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self.accept()

    def _open_preset(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open grouping preset", "", _JSON_FILTER)
        if not path:
            return
        try:
            file_path = Path(path)
            if not file_path.is_file():
                raise ValueError("Choose a regular grouping preset file.")
            with file_path.open("rb") as stream:
                preset = load_grouping_preset(stream.read(MAX_PRESET_BYTES + 1))
        except (OSError, ValueError) as exc:
            self.feedback.setText(f"Could not open grouping preset. {exc}")
            return
        self._load_preset(preset)

    def _load_preset(self, preset):
        self._draft = ReportGroupingDraft(preset)
        self.name_input.setText(preset.name)
        self._render_groups(0)
        self.default_checkbox.setChecked(False)

    def _save_preset(self):
        try:
            raw = dump_grouping_preset(self._read_draft())
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save grouping preset", "Grouping.json", _JSON_FILTER)
        if not path:
            return
        if Path(path).suffix.lower() != ".json":
            self.feedback.setText("Use a .json file name for the grouping preset.")
            return
        save = QSaveFile(path)
        save.setDirectWriteFallback(False)
        if not save.open(QIODeviceBase.OpenModeFlag.WriteOnly):
            self.feedback.setText(f"Could not save grouping preset. {save.errorString()}")
            return
        if save.write(raw) != len(raw):
            save.cancelWriting()
            self.feedback.setText(f"Could not save grouping preset. {save.errorString()}")
            return
        if not save.commit():
            self.feedback.setText(f"Could not save grouping preset. {save.errorString()}")
            return
        self.feedback.setText("Grouping preset saved.")
