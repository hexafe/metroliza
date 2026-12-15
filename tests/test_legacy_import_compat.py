"""Legacy import handling at the boundary of stubbed behavior tests."""

from __future__ import annotations

from contextlib import nullcontext
import importlib
from pathlib import Path
import sys
import types

import pytest

from tests import test_directory_reorganization_architecture as architecture


def test_previously_budgeted_behavior_file_rejects_a_legacy_stub(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "tests" / "test_thread_flow_helpers.py"
    source.parent.mkdir()
    source.write_text("sys.modules['modules.export_data_thread'] = fake\n", encoding="utf-8")
    monkeypatch.setattr(architecture, "REPO_ROOT", tmp_path)

    with pytest.raises(AssertionError, match=r"test_thread_flow_helpers\.py:1: modules\.export_data_thread"):
        architecture.test_behavior_test_legacy_module_references_stay_within_burn_down_budget()


@pytest.mark.parametrize('raises', [False, True])
@pytest.mark.parametrize('attribute_present', [False, True])
def test_stub_scope_restores_native_module_and_parent_identity(raises, attribute_present):
    from PyQt6.QtWidgets import QMessageBox
    from tests.test_dialog_parent_none_safety import _import_fresh, _qt_stubbed_imports

    package = importlib.import_module('metroliza.ui')
    canonical = importlib.import_module('metroliza.ui.modify_db')
    legacy_package = importlib.import_module('modules')
    legacy = importlib.import_module('modules.modify_db')
    assert canonical.QMessageBox is QMessageBox
    if not attribute_present:
        vars(package).pop('modify_db', None)
    added_name = 'metroliza.ui.__stub_scope_added__'
    assert '__stub_scope_added__' not in vars(package)
    try:
        with pytest.raises(RuntimeError, match='scope failure') if raises else nullcontext():
            with _qt_stubbed_imports('modules'):
                sys.modules.pop('metroliza.ui.modify_db', None)
                reloaded = _import_fresh('modules.modify_db')
                assert package.modify_db is reloaded
                added = types.ModuleType(added_name)
                sys.modules[added_name] = added
                package.__stub_scope_added__ = added
                if raises:
                    raise RuntimeError('scope failure')
        assert sys.modules['metroliza.ui.modify_db'] is canonical
        assert sys.modules['modules.modify_db'] is legacy
        assert legacy_package.modify_db is legacy
        assert canonical.QMessageBox is QMessageBox
        if attribute_present:
            assert package.modify_db is canonical
        else:
            assert 'modify_db' not in vars(package)
        assert '__stub_scope_added__' not in vars(package)
        assert added_name not in sys.modules
    finally:
        package.modify_db = canonical


@pytest.mark.parametrize("preloaded", [True, False], ids=["preloaded", "first-import"])
def test_export_preset_stub_cleanup_restores_import_state(monkeypatch, preloaded):
    from PyQt6 import QtWidgets
    from tests.test_export_presets import _ExportPresetFlowStubCase

    canonical_name = "metroliza.ui.export_dialog"
    legacy_name = "modules.export_dialog"
    real_module = importlib.import_module(canonical_name)
    assert importlib.import_module(legacy_name) is real_module
    packages = {
        canonical_name: importlib.import_module("metroliza.ui"),
        legacy_name: importlib.import_module("modules"),
    }
    # Register the starting state so even a failing cleanup regression cannot
    # poison later tests in this process.
    for name, package in packages.items():
        monkeypatch.setitem(sys.modules, name, real_module)
        monkeypatch.setattr(package, "export_dialog", real_module)
        if not preloaded:
            monkeypatch.delitem(sys.modules, name)
            monkeypatch.delattr(package, "export_dialog")

    class Probe(_ExportPresetFlowStubCase):
        dialog_modules = (canonical_name, legacy_name)

    Probe.setUpClass()
    try:
        stub_module = importlib.import_module(legacy_name)
        assert stub_module is not real_module
        assert stub_module.QDialog is object
        assert stub_module.QFileDialog is object
        assert stub_module.QMenu is object
    finally:
        Probe.tearDownClass()

    assert sys.modules["PyQt6.QtWidgets"] is QtWidgets
    for name, package in packages.items():
        if preloaded:
            assert sys.modules[name] is real_module
            assert vars(package)["export_dialog"] is real_module
        else:
            assert name not in sys.modules
            assert "export_dialog" not in vars(package)
    if preloaded:
        from metroliza.ui import export_dialog

        assert export_dialog.QDialog is QtWidgets.QDialog
        assert export_dialog.QFileDialog is QtWidgets.QFileDialog
        assert export_dialog.QMenu is QtWidgets.QMenu
