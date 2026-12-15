from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from tests.stubbed_imports import fresh_module


class TestDataGroupingErrorPaths(unittest.TestCase):
    def test_read_data_to_df_reraises_unexpected_errors(self):
        qtcore = types.ModuleType('PyQt6.QtCore')
        qtcore.Qt = types.SimpleNamespace(
            ItemDataRole=types.SimpleNamespace(UserRole=0),
        )
        qtwidgets = types.ModuleType('PyQt6.QtWidgets')
        qtwidgets.QDialog = type('QDialog', (), {})
        qtwidgets.QGridLayout = object
        qtwidgets.QLabel = object
        qtwidgets.QLineEdit = object
        qtwidgets.QListWidget = object
        qtwidgets.QListWidgetItem = object
        qtwidgets.QPushButton = object
        qtwidgets.QInputDialog = object
        qtwidgets.QMessageBox = object
        qtwidgets.QAbstractItemView = types.SimpleNamespace(SelectionMode=types.SimpleNamespace(MultiSelection=2))
        qtgui = types.ModuleType('PyQt6.QtGui')
        qtgui.QColor = object
        qtgui.QBrush = object

        pyqt6 = types.ModuleType('PyQt6')
        pyqt6.QtCore = qtcore
        pyqt6.QtWidgets = qtwidgets
        pyqt6.QtGui = qtgui

        with patch.dict(sys.modules, {
            'PyQt6': pyqt6,
            'PyQt6.QtCore': qtcore,
            'PyQt6.QtWidgets': qtwidgets,
            'PyQt6.QtGui': qtgui,
        }), fresh_module('metroliza.ui.data_grouping') as data_grouping_module:
            DataGrouping = data_grouping_module.DataGrouping

            dialog = types.SimpleNamespace()
            dialog.parent = lambda: None
            root = self.enterContext(tempfile.TemporaryDirectory())
            dialog.db_file = str(Path(root) / 'test.db')

            captured = {}

            def _log_and_exit(exc, *, reraise=False):
                captured['reraise'] = reraise
                if reraise:
                    raise exc

            dialog.log_and_exit = _log_and_exit

            with patch.object(data_grouping_module, 'load_grouping_dataframe', side_effect=RuntimeError('boom'), create=True):
                with self.assertRaises(RuntimeError):
                    DataGrouping.read_data_to_df(dialog)

            self.assertTrue(captured.get('reraise'))


if __name__ == '__main__':
    unittest.main()
