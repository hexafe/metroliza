from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys

from metroliza.analytics.grouping_labels import (
    normalize_default_group_label,
    normalize_group_labels,
)
from metroliza.analytics.row_table import RowTable, coerce_to_row_table
from metroliza.exporting import export_grouping_utils, export_query_service
from metroliza.analytics import grouping_labels as legacy_grouping_labels
from metroliza.shared import grouping_labels


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PACKAGE = REPO_ROOT / "src" / "metroliza"

EXPECTED_EXPORTING_TO_ANALYTICS_EDGES = {
    # Type-only import (TYPE_CHECKING) of the comparison result it formats.
    ("exporting/baseline_comparison_rows.py", "metroliza.analytics.baseline_comparison"),
    ("exporting/contracts.py", "metroliza.analytics.baseline_comparison"),
    ("exporting/export_data_thread.py", "metroliza.analytics.group_analysis_service"),
    ("exporting/export_data_thread.py", "metroliza.analytics.distribution_fit_service"),
    ("exporting/export_group_comparison_writer.py", "metroliza.analytics.comparison_stats"),
    (
        "exporting/export_group_comparison_writer.py",
        "metroliza.analytics.distribution_shape_analysis",
    ),
    ("exporting/export_grouping_utils.py", "metroliza.analytics.grouping_labels"),
    ("exporting/export_query_service.py", "metroliza.analytics.row_table"),
    ("exporting/export_summary_utils.py", "metroliza.analytics.distribution_fit_service"),
    ("exporting/group_analysis_writer.py", "metroliza.analytics.group_analysis_service"),
    ("exporting/report_group_analysis.py", "metroliza.analytics.group_analysis_service"),
    ("exporting/report_group_analysis.py", "metroliza.analytics.row_table"),
}


def _static_package_edges(source: str, target: str) -> set[tuple[str, str]]:
    edges: set[tuple[str, str]] = set()
    target_prefix = f"metroliza.{target}"
    for path in sorted((SRC_PACKAGE / source).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            imported_modules: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.append(node.module)
            elif isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            for module_name in imported_modules:
                if module_name == target_prefix or module_name.startswith(f"{target_prefix}."):
                    edges.add((path.relative_to(SRC_PACKAGE).as_posix(), module_name))
    return edges


def test_analytics_exporting_dependency_is_one_way_and_explicit() -> None:
    assert _static_package_edges("analytics", "exporting") == set()
    assert (
        _static_package_edges("exporting", "analytics")
        == EXPECTED_EXPORTING_TO_ANALYTICS_EDGES
    )


def test_export_helpers_preserve_row_table_and_group_label_compatibility() -> None:
    assert export_query_service.RowTable is RowTable
    assert export_query_service._coerce_to_row_table is coerce_to_row_table
    assert export_grouping_utils.normalize_default_group_label is normalize_default_group_label
    assert export_grouping_utils.normalize_group_labels is normalize_group_labels
    assert normalize_default_group_label is grouping_labels.normalize_default_group_label
    assert normalize_group_labels is grouping_labels.normalize_group_labels
    assert legacy_grouping_labels.GroupDescriptor is grouping_labels.GroupDescriptor
    assert legacy_grouping_labels.group_definition_rows is grouping_labels.group_definition_rows

    table = export_query_service.build_export_dataframe(
        [("A", 1.0), ("B", 2.0)],
        ["GROUP", "MEAS"],
    )
    assert isinstance(table, RowTable)
    assert table["GROUP"].tolist() == ["A", "B"]
    assert normalize_default_group_label("  ") == "POPULATION"
    assert normalize_group_labels(
        ["A", None, "  "],
        missing_label="POPULATION",
        normalize_blank=True,
    ) == ["A", "POPULATION", "POPULATION"]


def test_cold_analytics_import_does_not_load_exporting_or_pandas(tmp_path: Path) -> None:
    script = "\n".join(
        [
            "import sys",
            "import metroliza.analytics.row_table",
            "import metroliza.analytics.group_analysis_service",
            "assert 'pandas' not in sys.modules",
            "assert not any(name.startswith('metroliza.exporting') for name in sys.modules)",
        ]
    )
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": f"{REPO_ROOT / 'src'}{os.pathsep}{REPO_ROOT}",
        },
    )


def test_gui_export_factory_defers_scientific_imports(tmp_path: Path) -> None:
    script = """
import importlib.abc
import importlib.util
import sys

from PyQt6.QtWidgets import QApplication
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.ui.export_dialog import create_export_data_thread

deferred = {
    'scipy.stats',
    'seaborn',
    'metroliza.analytics.distribution_fit_service',
    'metroliza.analytics.group_analysis_service',
    'metroliza.exporting.group_analysis_writer',
}
assert not deferred.intersection(sys.modules)
attempts = []

class DeferredImportGuard(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in deferred:
            return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        attempts.append(module.__name__)
        raise ImportError(module.__name__)

guard = DeferredImportGuard()
sys.meta_path.insert(0, guard)
app = QApplication([])
request = ExportRequest(AppPaths('reports.sqlite', 'export.xlsx'), ExportOptions())
worker = create_export_data_thread(request)
assert worker.thread() is app.thread()
assert not attempts, attempts
assert not deferred.intersection(sys.modules)
sys.meta_path.remove(guard)

# Request the original callable through both supported import paths.
from metroliza.analytics.distribution_fit_service import fit_measurement_distribution
from metroliza.exporting import export_data_thread
from modules import export_data_thread as legacy

assert legacy is export_data_thread
assert legacy.fit_measurement_distribution is fit_measurement_distribution
"""
    env = {
        **os.environ,
        "MPLCONFIGDIR": str(tmp_path / "mpl"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{REPO_ROOT / 'src'}{os.pathsep}{REPO_ROOT}",
        "QT_QPA_PLATFORM": "offscreen",
    }
    env.pop("QT_QPA_PLATFORMTHEME", None)
    subprocess.run([sys.executable, "-c", script], check=True, cwd=tmp_path, env=env, timeout=30)
