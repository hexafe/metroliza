"""Manage parent/child BOM relationships in the desktop UI.

This standalone legacy editor owns a separate SQLite hierarchy. Reports grouping
does not consume it. Keep the database when exporting metadata to JSON.
"""

from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, DatabaseError, OperationalError
import warnings

from PyQt6.QtWidgets import (
    QMainWindow,
    QLabel,
    QWidget,
    QVBoxLayout,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QMessageBox,
    QComboBox,
)
from PyQt6.QtCore import Qt

from metroliza.ui.control_state import set_available
from metroliza.reports.db import (
    execute_many_with_retry,
    execute_select_with_columns,
)


DEPRECATION_NOTICE = (
    "BOM Manager has been deprecated since 2026.06 RC2. Keep the SQLite database. "
    "From a source checkout with PYTHONPATH set to src, export JSON with "
    "python -m metroliza.app.legacy_bom_export SOURCE OUTPUT.json. "
    "The final supported version will be announced in the release notes."
)
_DEPRECATION_WARNING_EMITTED = False


def _warn_deprecated_bom_manager() -> None:
    global _DEPRECATION_WARNING_EMITTED
    if _DEPRECATION_WARNING_EMITTED:
        return
    _DEPRECATION_WARNING_EMITTED = True
    warnings.warn(DEPRECATION_NOTICE, DeprecationWarning, stacklevel=3)


def _database_busy(error):
    if not isinstance(error, OperationalError):
        return False
    # SQLite extended result codes carry the primary code in the low byte.
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in {SQLITE_BUSY, SQLITE_LOCKED}
    return str(error).casefold().startswith((
        "database is busy", "database is locked", "database table is locked", "database schema is locked",
    ))


class _WriteResult:
    def __init__(self, lastrowid=None):
        self.lastrowid = lastrowid


def _qt_user_role():
    return getattr(getattr(Qt, "ItemDataRole", Qt), "UserRole")


class BOMManager(QMainWindow):
    """Legacy editor for callers with an existing BOM database."""

    def __init__(self, database_path='bom.db'):
        _warn_deprecated_bom_manager()
        super().__init__()
        self.setWindowTitle("BOM Manager")
        self.setGeometry(200, 200, 600, 400)
        self.database_path = database_path

        self._table_ready = False

        # Create the main widget and layout
        self.main_widget = QWidget(self)
        self.setCentralWidget(self.main_widget)
        self.layout = QVBoxLayout(self.main_widget)
        self.deprecation_label = QLabel(DEPRECATION_NOTICE)
        self.deprecation_label.setWordWrap(True)
        self.deprecation_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout.addWidget(self.deprecation_label)
        self.retry_button = QPushButton("Try again")
        self.retry_button.clicked.connect(self.refresh_table)
        self.layout.addWidget(self.retry_button)

        # Create the input widgets
        self.create_input_widgets()

        # Create the parent combo box
        self.create_parent_combo_box()

        # Create the buttons
        self.create_buttons()

        # Create the table to display the BOM
        self.create_bom_table_widget()

        # Create the save button
        self.create_save_button()

        # Track whether a row is being modified
        self.modifying_row = False
        self.selected_entry_id = None
        self.refresh_table()

    def _execute_write(self, query, params=()):
        result = execute_many_with_retry(self.database_path, [(query, params)])
        if str(query or "").lstrip().casefold().startswith("insert "):
            rows = self._execute_read("SELECT MAX(id) FROM bom")
            return _WriteResult(rows[0][0] if rows and rows[0] else None)
        return result

    def _execute_read(self, query, params=()):
        rows, _ = execute_select_with_columns(self.database_path, query, params)
        return rows

    def create_bom_table(self):
        # Create a BOM table in the database if it doesn't exist
        """Handle `create_bom_table` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self._execute_write('''CREATE TABLE IF NOT EXISTS bom (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            product_reference TEXT,
                            description TEXT,
                            part_reference TEXT,
                            part_description TEXT,
                            parent_id INTEGER,
                            FOREIGN KEY (parent_id) REFERENCES bom(id)
                        )''')

    def create_input_widgets(self):
        # Create the input widgets
        """Handle `create_input_widgets` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.product_reference_label = QLabel("Product Reference:")
        self.product_reference_input = QLineEdit()
        self.description_label = QLabel("Description:")
        self.description_input = QLineEdit()
        self.part_reference_label = QLabel("Part Reference:")
        self.part_reference_input = QLineEdit()
        self.part_description_label = QLabel("Part Description:")
        self.part_description_input = QLineEdit()

        # Add the input widgets to the layout
        self.layout.addWidget(self.product_reference_label)
        self.layout.addWidget(self.product_reference_input)
        self.layout.addWidget(self.description_label)
        self.layout.addWidget(self.description_input)
        self.layout.addWidget(self.part_reference_label)
        self.layout.addWidget(self.part_reference_input)
        self.layout.addWidget(self.part_description_label)
        self.layout.addWidget(self.part_description_input)

    def create_parent_combo_box(self):
        # Create the parent combo box
        """Handle `create_parent_combo_box` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.parent_label = QLabel("Parent Entry:")
        self.parent_combo_box = QComboBox()

        # Add the parent combo box to the layout
        self.layout.addWidget(self.parent_label)
        self.layout.addWidget(self.parent_combo_box)

    def create_buttons(self):
        # Create the buttons
        """Handle `create_buttons` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.add_button = QPushButton("Add")
        self.add_button.clicked.connect(self.add_bom_entry)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self.delete_bom_entry)
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self.clear_inputs)

        # Add the buttons to the layout
        self.layout.addWidget(self.add_button)
        self.layout.addWidget(self.delete_button)
        self.layout.addWidget(self.clear_button)

    def create_bom_table_widget(self):
        # Create the table to display the BOM
        """Handle `create_bom_table_widget` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.bom_table = QTableWidget()
        self.bom_table.setColumnCount(5)
        self.bom_table.setHorizontalHeaderLabels(
        ['Product Reference', 'Description', 'Part Reference', 'Part Description', 'Parent Reference']
        )
        self.bom_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.bom_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.bom_table.cellDoubleClicked.connect(self.modify_bom_entry)
        # Add the BOM table widget to the layout
        self.layout.addWidget(self.bom_table)

    def create_save_button(self):
        # Create the save button
        """Handle `create_save_button` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.save_button = QPushButton("Save")
        self.save_button.clicked.connect(self.save_modified_bom_entry)
        set_available(self.save_button, False, "Edit a BOM entry before saving.")  # Initially disabled

        # Add the save button to the layout
        self.layout.addWidget(self.save_button)

    def _read_hierarchy(self):
        rows = self._execute_read(
            "SELECT id, product_reference, description, part_reference, part_description, parent_id FROM bom ORDER BY id"
        )
        for row in rows:
            if not isinstance(row[0], int) or (row[5] is not None and not isinstance(row[5], int)):
                raise ValueError("Invalid BOM identifier.")
            if any(value is not None and not isinstance(value, str) for value in row[1:5]):
                raise ValueError("Invalid BOM text.")
        return rows

    def _show_load_failure(self, error):
        busy = _database_busy(error)
        if busy:
            message = "The database is busy. Try again."
        else:
            message = (
                "Could not load the complete BOM. Editing is disabled. Keep the original database "
                "and open a copy with the version that created it."
            )
            self.bom_table.setRowCount(0)
            self.parent_combo_box.clear()
        self.deprecation_label.setText(f"{message}\n{DEPRECATION_NOTICE}")
        self.retry_button.setVisible(busy)
        for control in (self.bom_table, self.add_button, self.delete_button, self.save_button):
            set_available(control, False, message)

    def refresh_table(self):
        """Display existing rows and parent links from one snapshot before allowing edits."""
        try:
            if not self._table_ready:
                self.create_bom_table()
                self._table_ready = True
            bom_entries = self._read_hierarchy()
        except (DatabaseError, ValueError) as error:
            self._show_load_failure(error)
            return

        self.retry_button.hide()
        self.deprecation_label.setText(DEPRECATION_NOTICE)
        for control in (self.bom_table, self.add_button, self.delete_button):
            set_available(control, True)
        parent = self.parent_combo_box.currentData()
        # Parents may sort after their children.
        parent_references = {row[0]: row[3] for row in bom_entries}
        self.bom_table.setRowCount(0)
        self.parent_combo_box.clear()

        # Populate the table with the BOM entries
        for row_data in bom_entries:
            entry_id, product_reference, description, part_reference, part_description, parent_id = row_data
            self.parent_combo_box.addItem(f"{entry_id} - {product_reference}", entry_id)

            # Create a new row in the table
            row_num = self.bom_table.rowCount()
            self.bom_table.insertRow(row_num)

            # Set the item data for each column in the row
            item_product_reference = QTableWidgetItem(product_reference)
            item_product_reference.setData(_qt_user_role(), row_data)
            item_description = QTableWidgetItem(description)
            item_description.setData(_qt_user_role(), row_data)
            item_part_reference = QTableWidgetItem(part_reference)
            item_part_reference.setData(_qt_user_role(), row_data)
            item_part_description = QTableWidgetItem(part_description)
            item_part_description.setData(_qt_user_role(), row_data)
            item_parent_reference = QTableWidgetItem(parent_references.get(parent_id, "None"))
            item_parent_reference.setData(_qt_user_role(), row_data)

            self.bom_table.setItem(row_num, 0, item_product_reference)
            self.bom_table.setItem(row_num, 1, item_description)
            self.bom_table.setItem(row_num, 2, item_part_reference)
            self.bom_table.setItem(row_num, 3, item_part_description)
            self.bom_table.setItem(row_num, 4, item_parent_reference)

        editing = self.modifying_row and self.selected_entry_id in parent_references
        if editing:
            self.parent_combo_box.setCurrentIndex(self.find_parent_index_by_id(parent))
        set_available(self.save_button, editing, "Edit a BOM entry before saving.")

    def get_parent_reference(self, parent_id):
        # Retrieve the parent reference based on the parent_id
        """Handle `get_parent_reference` for `BOMManager`.

        Args:
            parent_id (object): Method input value.

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        parent_rows = self._execute_read("SELECT part_reference FROM bom WHERE id = ?", (parent_id,))
        if parent_rows:
            return parent_rows[0][0]
        else:
            return "None"

    def get_bom_entries(self):
        # Retrieve the BOM entries from the database
        """Handle `get_bom_entries` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        bom_entries = self._execute_read("SELECT id, product_reference FROM bom")

        # Format the entries as strings for the combo box
        entries = []
        for entry in bom_entries:
            entry_id = entry[0]
            product_reference = entry[1]
            entries.append(f"{entry_id} - {product_reference}")

        return entries

    def populate_parent_combo_box(self):
        """Handle `populate_parent_combo_box` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.parent_combo_box.clear()
        for entry_id, product_reference in self._execute_read("SELECT id, product_reference FROM bom"):
            self.parent_combo_box.addItem(f"{entry_id} - {product_reference}", entry_id)

    def find_parent_index_by_id(self, parent_id):
        """Handle `find_parent_index_by_id` for `BOMManager`.

        Args:
            parent_id (object): Method input value.

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        if parent_id is None:
            return -1

        for index in range(self.parent_combo_box.count()):
            if self.parent_combo_box.itemData(index, Qt.ItemDataRole.UserRole) == parent_id:
                return index

        return -1

    def add_bom_entry(self):
        """Handle `add_bom_entry` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        product_reference = self.product_reference_input.text()
        description = self.description_input.text()
        part_reference = self.part_reference_input.text()
        part_description = self.part_description_input.text()
        parent_id = self.parent_combo_box.currentData(Qt.ItemDataRole.UserRole)

        # Insert the BOM entry into the database
        self._execute_write(
            "INSERT INTO bom (product_reference, description, part_reference, part_description, parent_id) VALUES (?, ?, ?, ?, ?)",
            (product_reference, description, part_reference, part_description, parent_id)
        )

        # Refresh the table and clear the input fields
        self.refresh_table()
        self.clear_inputs()

    def save_modified_bom_entry(self):
        # Get the modified data from the input fields
        """Handle `save_modified_bom_entry` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        product_reference = self.product_reference_input.text()
        description = self.description_input.text()
        part_reference = self.part_reference_input.text()
        part_description = self.part_description_input.text()
        parent_id = self.parent_combo_box.currentData(Qt.ItemDataRole.UserRole)

        # Update the modified BOM entry in the database
        self._execute_write(
            "UPDATE bom SET product_reference = ?, description = ?, part_reference = ?, part_description = ?, parent_id = ? WHERE id = ?",
            (product_reference, description, part_reference, part_description, parent_id, self.selected_entry_id)
        )

        # Refresh the table, clear the input fields, and reset the state
        self.refresh_table()
        self.clear_inputs()
        set_available(self.save_button, False, "Edit a BOM entry before saving.")
        self.modifying_row = False
        self.selected_entry_id = None

    def delete_bom_entry(self):
        """Handle `delete_bom_entry` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        selection_model = self.bom_table.selectionModel()
        selected_row_indexes = selection_model.selectedRows() if selection_model else []

        if selected_row_indexes:
            selected_rows = sorted({index.row() for index in selected_row_indexes})
        else:
            selected_rows = sorted({item.row() for item in self.bom_table.selectedItems()})

        if not selected_rows:
            QMessageBox.warning(self, "No Selection", "Please select a row to delete.")
            return

        # Confirm the deletion with the user
        dialog_parent = self if isinstance(self, QWidget) else None
        confirm_dialog = QMessageBox.question(
            dialog_parent, "Delete BOM rows?",
            f"Permanently delete {len(selected_rows)} selected BOM row(s) from this database?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if confirm_dialog == QMessageBox.StandardButton.Yes:
            # Delete the selected BOM entries from the database
            delete_statements = []
            for row in selected_rows:
                entry_id = self.bom_table.item(row, 0).data(_qt_user_role())[0]
                delete_statements.append(("DELETE FROM bom WHERE id = ?", (entry_id,)))

            if hasattr(self, "database_path"):
                execute_many_with_retry(self.database_path, delete_statements)
            else:
                for query, params in delete_statements:
                    self._execute_write(query, params)

            # Refresh the table and clear the input fields
            self.refresh_table()
            self.clear_inputs()

    def clear_inputs(self):
        # Clear the input fields
        """Handle `clear_inputs` for `BOMManager`.

        Args:

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        self.product_reference_input.clear()
        self.description_input.clear()
        self.part_reference_input.clear()
        self.part_description_input.clear()
        self.parent_combo_box.setCurrentIndex(0)

    def modify_bom_entry(self, row, column):
        # Get the data of the selected row
        """Handle `modify_bom_entry` for `BOMManager`.

        Args:
            row (object): Method input value.
            column (object): Method input value.

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        selected_data = self.bom_table.item(row, 0).data(_qt_user_role())
        if selected_data:
            self.modifying_row = True
            self.selected_entry_id = selected_data[0]

            # Set the input fields with the selected data
            self.product_reference_input.setText(selected_data[1])
            self.description_input.setText(selected_data[2])
            self.part_reference_input.setText(selected_data[3])
            self.part_description_input.setText(selected_data[4])

            # Set the selected parent in the combo box
            parent_index = self.find_parent_index_by_id(selected_data[5])
            self.parent_combo_box.setCurrentIndex(parent_index)

            # Enable the save button
            set_available(self.save_button, True)

    def closeEvent(self, event):
        # No persistent database handle is maintained; call the parent handler.
        """Handle `closeEvent` for `BOMManager`.

        Args:
            event (object): Method input value.

        Returns:
            object | None: Method result for caller workflows.

        Side Effects:
            May update UI state, database rows, or in-memory export context.
        """

        super().closeEvent(event)
