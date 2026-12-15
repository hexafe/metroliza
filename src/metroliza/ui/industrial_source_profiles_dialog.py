"""Source-profile editor for Oznak production-line database connections."""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from metroliza.industrial.industrial_data_repository import IndustrialDataRepository, IndustrialSourceProfile
from metroliza.industrial.industrial_source_config import (
    IndustrialSourceConfigError,
    build_source_profile,
    default_industrial_source_config_path,
    import_source_profiles_to_repository,
    load_source_profiles_from_config,
    normalize_source_columns,
    source_profile_configuration_signature,
    upsert_source_profile_in_config,
    upsert_source_profile_to_repository,
)
from metroliza.reports.db import DatabaseSourceChanged, sqlite_selected_reports_connection_scope
from metroliza.shared.safe_bugreport import BugReportAction, recorder as _bugreport_recorder
from metroliza.ui.shortcuts import install_button_commands
from metroliza.ui.confirmations import confirm_change
from metroliza.ui.help_menu import attach_help_menu_to_layout
from metroliza.ui.ui_foundation import (
    apply_metroliza_theme,
    configure_dialog_button_roles,
    configure_window_size,
    finalize_window_size,
    path_field,
    section_label,
    status_chip,
    update_path_field,
)


@dataclass(frozen=True)
class _SourceFormSnapshot:
    profile_key: str | None
    source_name: str
    alias: str
    database_type: str
    host: str
    port: int
    database_name: str
    source_object_name: str
    columns: str
    record_key: str
    timestamp_column: str
    order_by_enabled: bool
    is_enabled: bool

    def draft_values(self) -> tuple[object, ...]:
        """Return editable values without the profile-navigation key."""

        return (
            self.source_name,
            self.alias,
            self.database_type,
            self.host,
            self.port,
            self.database_name,
            self.source_object_name,
            self.columns,
            self.record_key,
            self.timestamp_column,
            self.order_by_enabled,
            self.is_enabled,
        )


class IndustrialSourceProfilesDialog(QDialog):
    """Create and edit non-secret production-line source profile metadata."""

    profile_saved = pyqtSignal(object)

    def __init__(
        self,
        parent=None,
        db_file: str | None = None,
        config_path: str | Path | None = None,
        *,
        source_binding=None,
    ):
        super().__init__(parent)
        self.db_file = db_file
        self._database_source_binding = source_binding
        self.config_path = Path(config_path or default_industrial_source_config_path()).expanduser()
        self._loading_profile = False
        self._committed_form_snapshot: _SourceFormSnapshot | None = None
        self._discard_gate_active = False
        self.setWindowTitle("Production line sources")
        configure_window_size(self, minimum=(620, 420), initial=(760, 600))

        self.status_label = status_chip("Select or create a production line source.", "neutral")
        self.config_path_field = path_field(str(self.config_path), empty_text="No config file selected")
        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self.on_profile_selected)

        self.source_name_edit = QLineEdit()
        self.alias_edit = QLineEdit()
        self.db_type_combo = QComboBox()
        self.db_type_combo.addItem("Microsoft SQL Server", "mssql")
        self.db_type_combo.addItem("MySQL", "mysql")
        self.db_type_combo.currentIndexChanged.connect(self.on_database_type_changed)
        self.host_edit = QLineEdit()
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(1433)
        self.database_edit = QLineEdit()
        self.table_edit = QLineEdit()
        self.columns_edit = QLineEdit()
        self.record_key_edit = QLineEdit()
        self.timestamp_column_edit = QLineEdit()
        self.approval_checkbox = QCheckBox("Approve read-only access on save")
        self.order_by_checkbox = QCheckBox("Use server-side ORDER BY")
        self.order_by_checkbox.setChecked(True)
        self.order_by_checkbox.setToolTip(
            "Sorts limited production reads on the SQL server. Turn this off if SQL Server fails "
            "with low-memory sort errors; fetched rows may then be unordered."
        )

        self.source_name_edit.setPlaceholderText("Assembly line MES")
        self.alias_edit.setPlaceholderText("assembly_mes")
        self.host_edit.setPlaceholderText("production database host")
        self.database_edit.setPlaceholderText("production database name")
        self.table_edit.setPlaceholderText("production table or view name")
        self.columns_edit.setPlaceholderText(
            "id, part_number, revision, serial, station, line, status"
        )
        self.record_key_edit.setPlaceholderText("id")
        self.timestamp_column_edit.setPlaceholderText("process_timestamp")

        self.new_source_button = QPushButton("New source")
        self.browse_config_button = QPushButton("Browse...")
        self.reload_config_button = QPushButton("Reload config")
        self.save_source_button = QPushButton("Save source")
        self.close_button = QPushButton("Close")
        self.new_source_button.clicked.connect(self.clear_form)
        self.browse_config_button.clicked.connect(self.browse_config_file)
        self.reload_config_button.clicked.connect(self._request_reload_profiles)
        self.save_source_button.clicked.connect(self.save_source)
        self.close_button.clicked.connect(self.close)
        configure_dialog_button_roles(
            primary=self.save_source_button,
            secondary=(self.new_source_button, self.close_button),
            quiet=(self.browse_config_button, self.reload_config_button),
        )

        self._build_layout()
        install_button_commands(self, "industrial_sources")
        self.reload_profiles()
        apply_metroliza_theme(self)
        self.status_label.setMinimumHeight(self.status_label.sizeHint().height())
        finalize_window_size(self)

    def _build_layout(self) -> None:
        body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(4, 4, 4, 4)
        form.setSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.addRow("Saved production source", self.profile_combo)
        form.addRow("Source name", self.source_name_edit)
        form.addRow("Source alias", self.alias_edit)
        form.addRow("Production DB type", self.db_type_combo)
        form.addRow("Production host", self.host_edit)
        form.addRow("Production port", self.port_spin)
        form.addRow("Production database", self.database_edit)
        form.addRow("Production table/view", self.table_edit)
        form.addRow("Production columns", self.columns_edit)
        form.addRow("Record key / paging column", self.record_key_edit)
        form.addRow("Timestamp column", self.timestamp_column_edit)
        form.addRow("Server ordering", self.order_by_checkbox)
        form.addRow("Source approval", self.approval_checkbox)

        self.form_scroll = QScrollArea()
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setWidget(body)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Ignored,
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        attach_help_menu_to_layout(layout, self, [("Industrial Data manual", "industrial_sources")])
        layout.addWidget(section_label("Production line database configuration"))
        layout.addWidget(section_label("Production source config file"))
        config_controls = QHBoxLayout()
        config_controls.setContentsMargins(0, 0, 0, 0)
        config_controls.setSpacing(8)
        config_controls.addWidget(self.config_path_field, 1)
        config_controls.addWidget(self.browse_config_button)
        config_controls.addWidget(self.reload_config_button)
        layout.addLayout(config_controls)
        layout.addWidget(self.status_label)
        layout.addWidget(self.form_scroll, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        actions.addWidget(self.new_source_button)
        actions.addStretch(1)
        actions.addWidget(self.close_button)
        actions.addWidget(self.save_source_button)
        layout.addLayout(actions)

    def browse_config_file(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Production line source config",
            str(self.config_path),
            "YAML config (*.yaml *.yml);;All files (*)",
        )
        if not filename:
            return
        if not self._discard_draft_if_allowed(
            title="Discard source changes?",
            message=(
                "Changing the source config file will discard source-profile changes "
                "you have not saved."
            ),
        ):
            return
        selected = Path(filename).expanduser()
        if selected.suffix.lower() not in {".yaml", ".yml"}:
            selected = selected.with_suffix(".yaml")
        self.config_path = selected
        update_path_field(
            self.config_path_field,
            str(self.config_path),
            empty_text="No config file selected",
        )
        self.reload_profiles()

    def _request_reload_profiles(self) -> None:
        if not self._discard_draft_if_allowed(
            title="Discard source changes?",
            message=(
                "Reloading the source config will discard source-profile changes "
                "you have not saved."
            ),
        ):
            return
        self.reload_profiles()

    @contextmanager
    def _cache_repository(self):
        with sqlite_selected_reports_connection_scope(self.db_file, self._database_source_binding) as connection:
            if connection is None:
                yield IndustrialDataRepository(self.db_file)
            else:
                yield IndustrialDataRepository(self.db_file, connection=connection)

    def reload_profiles(self) -> None:
        if self._loading_profile:
            return
        current_key = self.current_profile_key()
        self._loading_profile = True
        self.profile_combo.clear()
        self.profile_combo.addItem("New source", None)
        profiles_by_key: "OrderedDict[str, IndustrialSourceProfile]" = OrderedDict()
        loaded_from_config = 0
        config_error = ""
        try:
            config_profiles = load_source_profiles_from_config(self.config_path)
            loaded_from_config = len(config_profiles)
            if self.db_file and config_profiles:
                _bugreport_recorder.record(
                    BugReportAction.INDUSTRIAL_SOURCE_PROFILE_IMPORT_STARTED
                )
                try:
                    with self._cache_repository() as repository:
                        imported = import_source_profiles_to_repository(self.config_path, repository)
                except Exception:
                    _bugreport_recorder.record(
                        BugReportAction.INDUSTRIAL_SOURCE_PROFILE_IMPORT_FAILED
                    )
                    raise
                _bugreport_recorder.record(
                    BugReportAction.INDUSTRIAL_SOURCE_PROFILE_IMPORT_FINISHED
                )
                for profile in imported:
                    profiles_by_key[profile.profile_key] = profile
            else:
                for profile in config_profiles:
                    profiles_by_key[profile.profile_key] = profile
        except IndustrialSourceConfigError as exc:
            config_error = str(exc)
        except Exception as exc:
            config_error = f"Could not load config file: {exc}"

        db_profiles: list[IndustrialSourceProfile] = []
        if self.db_file:
            try:
                with self._cache_repository() as repository:
                    db_profiles = repository.list_source_profiles(include_disabled=True)
            except Exception as exc:
                if config_error:
                    config_error = (
                        f"{config_error} Also could not load cached production sources "
                        f"from the active local cache: {exc}"
                    )
                else:
                    config_error = (
                        "Could not load cached production sources from the active local cache: "
                        f"{exc}"
                    )
        for profile in db_profiles:
            profiles_by_key.setdefault(profile.profile_key, profile)

        selected_index = 0
        for profile in profiles_by_key.values():
            self.profile_combo.addItem(profile.profile_name, profile)
            if profile.profile_key == current_key:
                selected_index = self.profile_combo.count() - 1
        self.profile_combo.setCurrentIndex(selected_index)
        self._loading_profile = False
        if config_error:
            self.status_label.setText(config_error)
        elif profiles_by_key:
            suffix = (
                " and synchronized with the active local cache"
                if self.db_file
                else ""
            )
            self.status_label.setText(
                f"Loaded {len(profiles_by_key)} production source(s) from config file/cache{suffix}."
            )
        elif loaded_from_config == 0:
            self.status_label.setText(
                "No production sources yet. Create one and save it to the config file."
            )
        self._populate_selected_profile()
        self._capture_committed_form_state()

    def _select_profile_key(self, profile_key: str) -> None:
        for index in range(self.profile_combo.count()):
            profile = self.profile_combo.itemData(index)
            if isinstance(profile, IndustrialSourceProfile) and profile.profile_key == profile_key:
                self.profile_combo.setCurrentIndex(index)
                return

    def current_profile_key(self) -> str | None:
        profile = self.profile_combo.currentData()
        if isinstance(profile, IndustrialSourceProfile):
            return profile.profile_key
        alias = self.alias_edit.text().strip()
        return alias or None

    def on_profile_selected(self) -> None:
        if self._loading_profile:
            return
        target_index = self.profile_combo.currentIndex()
        if not self._discard_draft_if_allowed(
            title="Discard source changes?",
            message=(
                "Selecting another production source will discard source-profile changes "
                "you have not saved."
            ),
        ):
            self._restore_committed_profile_selection()
            return
        self._loading_profile = True
        try:
            self.profile_combo.setCurrentIndex(target_index)
        finally:
            self._loading_profile = False
        self._populate_selected_profile()
        self._capture_committed_form_state()

    def _populate_selected_profile(self) -> None:
        profile = self.profile_combo.currentData()
        if not isinstance(profile, IndustrialSourceProfile):
            self._populate_new_source_form()
            return
        self.source_name_edit.setText(profile.profile_name)
        self.alias_edit.setText(profile.source_db_alias)
        db_type_index = self.db_type_combo.findData(profile.database_type)
        if db_type_index >= 0:
            self.db_type_combo.setCurrentIndex(db_type_index)
        self.host_edit.setText(profile.host or "")
        if profile.port:
            self.port_spin.setValue(profile.port)
        self.database_edit.setText(profile.database_name or "")
        self.table_edit.setText(profile.source_object_name)
        self.columns_edit.setText(", ".join(profile.allowed_columns))
        self.record_key_edit.setText(profile.default_pagination_column or "")
        self.timestamp_column_edit.setText(profile.timestamp_column or "")
        self.order_by_checkbox.setChecked(profile.order_by_enabled)
        self.approval_checkbox.setChecked(profile.is_enabled)
        self.status_label.setText(f"Editing production source: {profile.profile_name}")

    def on_database_type_changed(self) -> None:
        selected_type = self.db_type_combo.currentData()
        if selected_type == "mysql" and self.port_spin.value() == 1433:
            self.port_spin.setValue(3306)
        elif selected_type == "mssql" and self.port_spin.value() == 3306:
            self.port_spin.setValue(1433)

    def clear_form(self) -> None:
        if not self._discard_draft_if_allowed(
            title="Discard source changes?",
            message=(
                "Creating a new production source will discard source-profile changes "
                "you have not saved."
            ),
        ):
            return
        self._loading_profile = True
        try:
            self.profile_combo.setCurrentIndex(0)
        finally:
            self._loading_profile = False
        self._populate_new_source_form()
        self._capture_committed_form_state()

    def _populate_new_source_form(self) -> None:
        for widget in (
            self.source_name_edit,
            self.alias_edit,
            self.host_edit,
            self.database_edit,
            self.table_edit,
            self.columns_edit,
            self.record_key_edit,
            self.timestamp_column_edit,
        ):
            widget.clear()
        self.port_spin.setValue(1433 if self.db_type_combo.currentData() == "mssql" else 3306)
        self.order_by_checkbox.setChecked(True)
        self.approval_checkbox.setChecked(True)
        self.status_label.setText("New production source. Review before saving or clear approval to save a disabled draft.")

    def save_source(self) -> None:
        try:
            profile = self.profile_from_form()
            previous = (self.profile_combo.itemData(i) for i in range(1, self.profile_combo.count()))
            existing = next((saved for saved in previous if saved.profile_key == profile.profile_key), None)
            if existing and source_profile_configuration_signature(existing) != source_profile_configuration_signature(profile):
                before = self.config_path, self.db_file, self._form_snapshot()
                if not confirm_change(
                    self, "Replace production source?",
                    "This replaces the saved connection and column settings for this source. "
                    "Future fetches will use the new settings.",
                ) or before != (self.config_path, self.db_file, self._form_snapshot()):
                    return
            _bugreport_recorder.record(BugReportAction.INDUSTRIAL_SOURCE_PROFILE_SAVE_STARTED)
            _bugreport_recorder.record(
                BugReportAction.OPTION_INDUSTRIAL_SOURCE_ORDER_BY,
                enabled=profile.order_by_enabled,
            )
            if self.db_file:
                with self._cache_repository() as repository:
                    upsert_source_profile_in_config(self.config_path, profile)
                    saved_profile = upsert_source_profile_to_repository(repository, profile)
            else:
                saved_profile = profile
                upsert_source_profile_in_config(self.config_path, profile)
        except (IndustrialSourceConfigError, DatabaseSourceChanged, ValueError) as exc:
            _bugreport_recorder.record(BugReportAction.INDUSTRIAL_SOURCE_PROFILE_SAVE_FAILED)
            QMessageBox.warning(self, "Production line source", str(exc))
            return
        except Exception:
            _bugreport_recorder.record(BugReportAction.INDUSTRIAL_SOURCE_PROFILE_SAVE_FAILED)
            raise
        _bugreport_recorder.record(BugReportAction.INDUSTRIAL_SOURCE_PROFILE_SAVE_FINISHED)
        self.profile_saved.emit(saved_profile)
        parent = self.parent()
        if parent is not None and hasattr(parent, "refresh_status"):
            parent.refresh_status()
        self.reload_profiles()
        self._select_profile_key(saved_profile.profile_key)
        self._capture_committed_form_state()
        self.status_label.setText(self._saved_source_status(saved_profile))

    def _form_snapshot(self) -> _SourceFormSnapshot:
        profile = self.profile_combo.currentData()
        profile_key = profile.profile_key if isinstance(profile, IndustrialSourceProfile) else None
        return _SourceFormSnapshot(
            profile_key=profile_key,
            source_name=self.source_name_edit.text(),
            alias=self.alias_edit.text(),
            database_type=str(self.db_type_combo.currentData() or ""),
            host=self.host_edit.text(),
            port=self.port_spin.value(),
            database_name=self.database_edit.text(),
            source_object_name=self.table_edit.text(),
            columns=self.columns_edit.text(),
            record_key=self.record_key_edit.text(),
            timestamp_column=self.timestamp_column_edit.text(),
            order_by_enabled=self.order_by_checkbox.isChecked(),
            is_enabled=self.approval_checkbox.isChecked(),
        )

    def _capture_committed_form_state(self) -> None:
        self._committed_form_snapshot = self._form_snapshot()

    def _is_dirty(self) -> bool:
        committed = self._committed_form_snapshot
        if committed is None:
            return False
        current = self._form_snapshot()
        return current.draft_values() != committed.draft_values()

    def _restore_committed_profile_selection(self) -> None:
        committed = self._committed_form_snapshot
        if committed is None:
            return
        selected_index = 0
        if committed.profile_key is not None:
            for index in range(self.profile_combo.count()):
                profile = self.profile_combo.itemData(index)
                if (
                    isinstance(profile, IndustrialSourceProfile)
                    and profile.profile_key == committed.profile_key
                ):
                    selected_index = index
                    break
        self._loading_profile = True
        try:
            self.profile_combo.setCurrentIndex(selected_index)
        finally:
            self._loading_profile = False

    def _restore_committed_form_state(self) -> None:
        committed = self._committed_form_snapshot
        if committed is None:
            return
        self._restore_committed_profile_selection()
        self.source_name_edit.setText(committed.source_name)
        self.alias_edit.setText(committed.alias)
        database_type_index = self.db_type_combo.findData(committed.database_type)
        if database_type_index >= 0:
            self.db_type_combo.setCurrentIndex(database_type_index)
        self.host_edit.setText(committed.host)
        self.port_spin.setValue(committed.port)
        self.database_edit.setText(committed.database_name)
        self.table_edit.setText(committed.source_object_name)
        self.columns_edit.setText(committed.columns)
        self.record_key_edit.setText(committed.record_key)
        self.timestamp_column_edit.setText(committed.timestamp_column)
        self.order_by_checkbox.setChecked(committed.order_by_enabled)
        self.approval_checkbox.setChecked(committed.is_enabled)

    def _discard_draft_if_allowed(self, *, title: str, message: str) -> bool:
        if self._discard_gate_active:
            return False
        if not self._is_dirty():
            return True
        if self.isVisible():
            self._discard_gate_active = True
            try:
                answer = QMessageBox.question(
                    self,
                    title,
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
            finally:
                self._discard_gate_active = False
            if answer != QMessageBox.StandardButton.Yes:
                return False
        self._restore_committed_form_state()
        return True

    def reject(self) -> None:
        if not self._discard_draft_if_allowed(
            title="Discard source changes?",
            message="Closing will discard source-profile changes you have not saved.",
        ):
            return
        super().reject()

    def closeEvent(self, event) -> None:
        if not self._discard_draft_if_allowed(
            title="Discard source changes?",
            message="Closing will discard source-profile changes you have not saved.",
        ):
            event.ignore()
            return
        super().closeEvent(event)

    def _saved_source_status(self, profile: IndustrialSourceProfile) -> str:
        next_step = (
            "Use Fetch to cache in the Industrial data window to check access or fetch rows."
            if self.db_file
            else (
                "Select, create, or skip a local cache in the Industrial data window, then use "
                "Fetch to cache or Fetch to CSV Summary."
            )
        )
        if not profile.is_enabled:
            next_step = "Disabled. Review and enable before live access. " + next_step
        return f"Saved production source: {profile.profile_name}. {next_step}"

    def profile_from_form(self) -> IndustrialSourceProfile:
        profile_name = self.source_name_edit.text().strip()
        alias = self.alias_edit.text().strip() or _slug_identifier(profile_name)
        columns = self._columns_from_form()

        return build_source_profile(
            profile_key=alias,
            profile_name=profile_name,
            source_db_alias=alias,
            database_type=str(self.db_type_combo.currentData()),
            source_object_name=self.table_edit.text().strip(),
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            database_name=self.database_edit.text().strip(),
            allowed_columns=columns,
            timestamp_column=self.timestamp_column_edit.text().strip() or None,
            default_pagination_column=self.record_key_edit.text().strip() or None,
            order_by_enabled=self.order_by_checkbox.isChecked(),
            is_enabled=self.approval_checkbox.isChecked(),
        )

    def _columns_from_form(self) -> tuple[str, ...]:
        columns = list(normalize_source_columns(self.columns_edit.text()))
        if not columns:
            return ()
        for required_column in (
            self.record_key_edit.text().strip(),
            self.timestamp_column_edit.text().strip(),
        ):
            if required_column and required_column not in columns:
                columns.append(required_column)
        return tuple(dict.fromkeys(columns))


def _slug_identifier(value: str) -> str:
    slug = re.sub(r"\W+", "_", value.strip().lower()).strip("_")
    if not slug:
        return ""
    if slug[0].isdigit():
        slug = f"source_{slug}"
    return slug
