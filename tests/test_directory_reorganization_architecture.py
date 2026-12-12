from __future__ import annotations

import ast
import importlib
import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_MODULES = REPO_ROOT / "modules"
SRC_PACKAGE = REPO_ROOT / "src" / "metroliza"
IMPLEMENTATION_IMPORT_ROOTS = (
    SRC_PACKAGE,
    REPO_ROOT / "scripts",
    REPO_ROOT / "packaging",
)
# #905 baseline: 927 references. The analytics slice removes 44, including its test dependencies.
TEST_LEGACY_REFERENCE_BUDGET_BY_AREA = {
    "analytics": 0,
    "app": 5,
    "charts": 20,
    "exporting": 114,
    "industrial": 75,
    "native_bridges": 0,
    "parsing": 84,
    "reports": 3,
    "resources": 0,
    "shared": 114,
    "tabular": 14,
    "ui": 141,
}
# Remaining #905 migration debt. Files absent from this budget must stay at zero.
TEST_LEGACY_REFERENCE_BUDGET_BY_FILE = {
    "industrial_analytics_fixtures.py": 1,
    "test_about_window_gif_lifetime.py": 6,
    "test_analytics_exporting_boundary.py": 1,
    "test_base_report_parser.py": 1,
    "test_bom_manager_delete.py": 1,
    "test_bom_manager_parent_selection.py": 1,
    "test_bootstrap_startup.py": 2,
    "test_characteristic_mapping_dialog.py": 34,
    "test_chart_render_service.py": 1,
    "test_csv_summary_utils.py": 1,
    "test_data_grouping_delete_key.py": 3,
    "test_data_grouping_error_paths.py": 3,
    "test_data_grouping_filter_query.py": 11,
    "test_data_grouping_layout.py": 1,
    "test_data_grouping_service.py": 2,
    "test_dialog_parent_none_safety.py": 15,
    "test_env_utils.py": 1,
    "test_export_backends.py": 2,
    "test_export_chart_payload_helpers.py": 1,
    "test_export_chart_writer.py": 1,
    "test_export_data_thread_group_analysis.py": 10,
    "test_export_dialog_layout.py": 9,
    "test_export_group_analysis_annotation_service.py": 1,
    "test_export_group_comparison_sheet.py": 1,
    "test_export_grouping_and_sorting.py": 5,
    "test_export_histogram_layout.py": 1,
    "test_export_industrial_context.py": 1,
    "test_export_plot_helpers.py": 11,
    "test_export_presets.py": 4,
    "test_export_query_service.py": 3,
    "test_export_row_aggregation_utils.py": 1,
    "test_export_sheet_writer.py": 2,
    "test_export_summary_composition_service.py": 1,
    "test_export_thread_label_helpers.py": 4,
    "test_export_workbook_equivalence.py": 3,
    "test_export_workbook_output.py": 3,
    "test_export_workbook_planning_helpers.py": 2,
    "test_filter_dialog_delete_key.py": 2,
    "test_filter_dialog_layout.py": 1,
    "test_filter_dialog_metadata.py": 2,
    "test_filter_state.py": 1,
    "test_group_analysis_writer.py": 1,
    "test_grouping_filter_core.py": 1,
    "test_header_ocr_backend.py": 11,
    "test_header_ocr_corrections.py": 1,
    "test_header_ocr_geometry.py": 2,
    "test_help_menu.py": 6,
    "test_hexafe_plotstats_adapter.py": 1,
    "test_industrial_analytics_dashboard.py": 9,
    "test_industrial_analytics_dialog.py": 23,
    "test_industrial_analytics_service.py": 8,
    "test_industrial_analytics_state.py": 1,
    "test_industrial_analytics_workbook_charts.py": 2,
    "test_industrial_analytics_workers.py": 5,
    "test_industrial_analytics_workflow.py": 4,
    "test_industrial_data_dialog.py": 12,
    "test_industrial_data_schema_repository.py": 2,
    "test_industrial_error_redaction.py": 4,
    "test_industrial_export_dialog.py": 8,
    "test_industrial_export_service.py": 6,
    "test_industrial_grouping_dialog.py": 2,
    "test_industrial_join_service.py": 2,
    "test_industrial_linking_dialog.py": 3,
    "test_industrial_source_config.py": 3,
    "test_industrial_sync_dialog.py": 6,
    "test_industrial_workers_access_check.py": 6,
    "test_main_window_metadata_ui.py": 1,
    "test_matplotlib_distribution_geometry.py": 2,
    "test_matplotlib_runtime.py": 1,
    "test_measurement_chart_labels.py": 1,
    "test_metadata_enrichment_thread.py": 2,
    "test_modifydb_schema_loading.py": 3,
    "test_modifydb_shift_range_selection.py": 2,
    "test_native_chart_parity_fixtures.py": 2,
    "test_native_chart_renderer_smoke.py": 2,
    "test_oznak_adapter.py": 2,
    "test_packaged_pdf_parser_validation.py": 8,
    "test_parser_plugin_contracts.py": 3,
    "test_parser_plugin_repair_loop.py": 2,
    "test_parser_plugin_scripts.py": 8,
    "test_parser_plugin_validation.py": 3,
    "test_parser_plugin_wizard.py": 1,
    "test_parser_resolution_diagnostics_script.py": 5,
    "test_phase0_hotfixes.py": 4,
    "test_phase2_db_migrated_behaviors.py": 2,
    "test_phase4_integration_happy_path.py": 6,
    "test_pymupdf_backend_resolution.py": 1,
    "test_replay_industrial_stream.py": 1,
    "test_report_parser_factory.py": 15,
    "test_report_query_service.py": 1,
    "test_runtime_backend_policy.py": 1,
    "test_schema_index_query_plans.py": 2,
    "test_shared_shift_range_toggle_selection.py": 11,
    "test_startup_performance_guards.py": 1,
    "test_stats_number_formatting.py": 1,
    "test_summary_plot_palette_accessibility.py": 1,
    "test_tabular_analytics_service.py": 8,
    "test_tabular_column_selection.py": 1,
    "test_thread_flow_helpers.py": 156,
    "test_ui_theme_tokens.py": 1,
    "test_wave0_export_publication.py": 1,
    "test_worker_cancellation.py": 1,
    "test_worker_progress_dialog.py": 2,
    "test_xlsx_chart_utils.py": 1,
}
CYCLIC_CANONICAL_PACKAGE_BUDGET = 4
TEST_LEGACY_REFERENCE_EXCLUDED_FILES = {
    "tests/test_bom_manager_compatibility.py",
    "tests/test_directory_reorganization_architecture.py",
    "tests/test_legacy_shim_compatibility.py",
    "tests/test_packaging_spec_hiddenimports.py",
}
POWERSHELL_LEGACY_REFERENCE_ALLOWLIST = {
    "packaging/build_native_and_package.ps1": {
        "modules.chart_renderer",
        "modules.cmm_native_parser",
        "modules.comparison_stats_native",
        "modules.distribution_fit_native",
        "modules.group_stats_native",
    },
    "packaging/build_nuitka.ps1": {
        "modules.cmm_report_parser",
        "modules.header_ocr_backend",
        "modules.header_ocr_corrections",
        "modules.header_ocr_geometry",
        "modules.pdf_backend",
        "modules.report_parser_factory",
    },
}
LEGACY_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+modules(?:\.|\s+import)|import\s+modules\.|importlib\.import_module\([\"']modules\.)",
    flags=re.MULTILINE,
)
LEGACY_DOTTED_REFERENCE_RE = re.compile(r"\bmodules\.[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
TEST_LEGACY_DOTTED_REFERENCE_RE = re.compile(r"(?<![.-])" + LEGACY_DOTTED_REFERENCE_RE.pattern)
EMBEDDED_LEGACY_FROM_IMPORT_RE = re.compile(r"\bfrom\s+modules\s+import\s+\(?\s*(\w+)")
SHIM_TARGET_RE = re.compile(r"_alias_module\([^,]+,\s*[\"'](?P<target>metroliza(?:\.[^\"']+)*)[\"']\)")
RUST_LEGACY_IMPORT_RE = re.compile(r"PyModule::import(?:_bound)?\([^,\n]+,\s*[\"']modules\.")
METROLIZA_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+metroliza\.(?P<from_pkg>\w+)|import\s+metroliza\.(?P<import_pkg>\w+))",
    flags=re.MULTILINE,
)
PYQT_IMPORT_RE = re.compile(r"^\s*(?:from\s+PyQt6\b|import\s+PyQt6\b|from\s+PyQt6\.|import\s+PyQt6\.)", re.MULTILINE)

SHARED_FEATURE_IMPORT_ALLOWLIST: set[str] = set()
NON_UI_PACKAGE_UI_COMPATIBILITY_ALIAS_ALLOWLIST = {
    "shared/bom_manager.py",
}
QT_IMPORT_ALLOWLIST = {
    "exporting/export_data_thread.py",
    "industrial/industrial_workers.py",
    "parsing/metadata_enrichment_thread.py",
    "parsing/parse_reports_thread.py",
    "shared/custom_logger.py",
    "shared/list_selection_utils.py",
    "tabular/tabular_column_selection.py",
}


def _legacy_shim_files() -> list[Path]:
    return [
        path
        for path in sorted(LEGACY_MODULES.rglob("*.py"))
        if path.name != "compat.py" and "__pycache__" not in path.parts
    ]


def _canonical_target_exists(canonical_name: str) -> bool:
    relative_parts = canonical_name.removeprefix("metroliza.").split(".")
    candidate = SRC_PACKAGE.joinpath(*relative_parts)
    return candidate.with_suffix(".py").is_file() or (candidate / "__init__.py").is_file()


def _drop_leaked_stub_modules() -> None:
    for module_name in (
        "PyQt6",
        "PyQt6.QtCore",
        "PyQt6.QtGui",
        "PyQt6.QtWidgets",
        "modules.custom_logger",
        "metroliza.shared.custom_logger",
        "modules.cmm_report_parser",
        "metroliza.parsing.cmm_report_parser",
    ):
        module = sys.modules.get(module_name)
        if module is not None and getattr(module, "__file__", None) is None:
            sys.modules.pop(module_name, None)


def test_canonical_source_package_exists() -> None:
    expected_packages = {
        "analytics",
        "app",
        "charts",
        "cmm",
        "exporting",
        "industrial",
        "integrations",
        "native",
        "native_bridges",
        "parsing",
        "reports",
        "resources",
        "shared",
        "storage",
        "tabular",
        "ui",
        "workers",
    }

    discovered = {path.name for path in SRC_PACKAGE.iterdir() if path.is_dir()}

    assert expected_packages <= discovered


def test_legacy_modules_are_alias_shims_with_existing_canonical_targets() -> None:
    violations: list[str] = []

    for module_file in _legacy_shim_files():
        text = module_file.read_text(encoding="utf-8")
        match = SHIM_TARGET_RE.search(text)
        if match is None:
            violations.append(str(module_file.relative_to(REPO_ROOT)))
            continue
        canonical_name = match.group("target")
        if not _canonical_target_exists(canonical_name):
            violations.append(f"{module_file.relative_to(REPO_ROOT)} -> {canonical_name}")

    assert not violations, "Legacy modules must alias canonical implementations: " + ", ".join(violations)


def test_legacy_imports_resolve_to_canonical_module_objects() -> None:
    _drop_leaked_stub_modules()
    pairs: dict[str, str] = {}
    for module_file in _legacy_shim_files():
        text = module_file.read_text(encoding="utf-8")
        match = SHIM_TARGET_RE.search(text)
        assert match is not None, f"{module_file.relative_to(REPO_ROOT)} is not an alias shim"
        legacy_parts = module_file.relative_to(REPO_ROOT).with_suffix("").parts
        if legacy_parts[-1] == "__init__":
            legacy_parts = legacy_parts[:-1]
        legacy_name = ".".join(legacy_parts)
        pairs[legacy_name] = match.group("target")

    for legacy_name, canonical_name in pairs.items():
        legacy = importlib.import_module(legacy_name)
        canonical = importlib.import_module(canonical_name)
        assert legacy is canonical


def test_canonical_imports_work_from_outside_repository_root(tmp_path) -> None:
    modules_to_import = [
        "metroliza.parsing.parse_reports_thread",
        "metroliza.exporting.export_data_thread",
        "metroliza.reports.report_repository",
        "metroliza.charts.chart_renderer",
        "metroliza.native_bridges.cmm_native_parser",
        "metroliza.native_bridges.group_stats_native",
        "metroliza.native_bridges.comparison_stats_native",
        "metroliza.native_bridges.distribution_fit_native",
    ]
    script = "\n".join(
        [
            "import importlib",
            f"modules = {modules_to_import!r}",
            "for name in modules:",
            "    importlib.import_module(name)",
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


def test_implementation_code_uses_canonical_metroliza_imports() -> None:
    violations: list[str] = []

    for root in IMPLEMENTATION_IMPORT_ROOTS:
        for path in sorted(root.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if LEGACY_IMPORT_RE.search(text):
                violations.append(str(path.relative_to(REPO_ROOT)))

    assert not violations, "Implementation code must not import legacy modules.* paths: " + ", ".join(violations)


def _test_legacy_references(path: Path) -> Iterator[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "modules":
                for alias in node.names:
                    yield alias.lineno, f"modules.{alias.name}"
            elif node.module.startswith("modules."):
                yield node.lineno, node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "modules" or alias.name.startswith("modules."):
                    yield alias.lineno, alias.name
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # Include patch targets, dynamic import names and dotted paths in embedded scripts.
            for match in TEST_LEGACY_DOTTED_REFERENCE_RE.finditer(node.value):
                yield node.lineno, match.group(0)
            for match in EMBEDDED_LEGACY_FROM_IMPORT_RE.finditer(node.value):
                yield node.lineno, f"modules.{match[1]}"


def _legacy_test_references_by_area() -> dict[str, list[str]]:
    shim_areas = {}
    for path in _legacy_shim_files():
        match = SHIM_TARGET_RE.search(path.read_text(encoding="utf-8"))
        if match is not None:
            legacy_module = path.relative_to(LEGACY_MODULES).parts[0].removesuffix(".py")
            shim_areas[legacy_module] = match.group("target").split(".")[1]

    references: defaultdict[str, list[str]] = defaultdict(list)
    for path in sorted((REPO_ROOT / "tests").rglob("*.py")):
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative in TEST_LEGACY_REFERENCE_EXCLUDED_FILES:
            continue
        for line_number, name in _test_legacy_references(path):
            legacy_module = name.split(".", 2)[1] if "." in name else ""
            area = shim_areas.get(legacy_module, "unmapped")
            references[area].append(f"{relative}:{line_number}: {name}")
    return dict(references)


def test_behavior_test_legacy_module_references_stay_within_burn_down_budget() -> None:
    references = _legacy_test_references_by_area()
    references_by_file: defaultdict[str, list[str]] = defaultdict(list)
    for sites in references.values():
        for site in sites:
            path = site.split(":", 1)[0].removeprefix("tests/")
            references_by_file[path].append(site)

    excess = [
        f"{area}: {len(sites)} references exceed budget {budget}. Sample: {sites[:5]}"
        for area, sites in sorted(references.items())
        if len(sites) > (budget := TEST_LEGACY_REFERENCE_BUDGET_BY_AREA.get(area, 0))
    ]
    excess.extend(
        f"{path}: {len(sites)} references exceed file budget {budget}. Sites: {sites}"
        for path, sites in sorted(references_by_file.items())
        if len(sites) > (budget := TEST_LEGACY_REFERENCE_BUDGET_BY_FILE.get(path, 0))
    )
    assert not excess, (
        "Use canonical metroliza.* paths in behavior tests. Legacy reference budget exceeded:\n"
        + "\n".join(excess)
    )


def test_legacy_test_reference_scan_counts_imports_and_patch_targets(tmp_path: Path) -> None:
    source = tmp_path / "test_synthetic_imports.py"
    source.write_text(
        "import os, modules.comparison_stats as stats\n"
        "from modules import (\n"
        "    distribution_fit_service as fit_service,\n"
        ")\n"
        "from modules.group_stats_tests import preprocess_group\n"
        "patch('modules.distribution_shape_analysis.fit_measurement_distribution')\n"
        "importlib.import_module('modules.group_analysis_service')\n"
        "sys.modules.pop('metroliza.analytics.group_analysis_service')\n"
        "script = 'from modules import env_utils'\n",
        encoding="utf-8",
    )

    assert sorted(_test_legacy_references(source)) == [
        (1, "modules.comparison_stats"),
        (3, "modules.distribution_fit_service"),
        (5, "modules.group_stats_tests"),
        (6, "modules.distribution_shape_analysis.fit_measurement_distribution"),
        (7, "modules.group_analysis_service"),
        (9, "modules.env_utils"),
    ]


def _canonical_package_graph() -> dict[str, set[str]]:
    package_names = {
        path.name for path in SRC_PACKAGE.iterdir() if (path / "__init__.py").is_file()
    }
    graph = {package_name: set() for package_name in package_names}
    for path in sorted(SRC_PACKAGE.rglob("*.py")):
        relative = path.relative_to(SRC_PACKAGE)
        if len(relative.parts) < 2:
            continue
        source_package = relative.parts[0]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            imported_modules: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.append(node.module)
            elif isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            for module_name in imported_modules:
                parts = module_name.split(".")
                if len(parts) < 2 or parts[0] != "metroliza":
                    continue
                target_package = parts[1]
                if target_package in package_names and target_package != source_package:
                    graph[source_package].add(target_package)
    return graph


def _strongly_connected_components(graph: dict[str, set[str]]) -> list[set[str]]:
    index = 0
    indexes: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[set[str]] = []

    def visit(node: str) -> None:
        nonlocal index
        indexes[node] = index
        lowlinks[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for target in graph[node]:
            if target not in indexes:
                visit(target)
                lowlinks[node] = min(lowlinks[node], lowlinks[target])
            elif target in on_stack:
                lowlinks[node] = min(lowlinks[node], indexes[target])
        if lowlinks[node] != indexes[node]:
            return
        component: set[str] = set()
        while stack:
            member = stack.pop()
            on_stack.remove(member)
            component.add(member)
            if member == node:
                break
        components.append(component)

    for node in sorted(graph):
        if node not in indexes:
            visit(node)
    return components


def test_canonical_package_cycle_does_not_exceed_reviewed_ratchet() -> None:
    graph = _canonical_package_graph()
    cyclic_components = [component for component in _strongly_connected_components(graph) if len(component) > 1]
    cyclic_package_count = sum(len(component) for component in cyclic_components)

    assert cyclic_package_count <= CYCLIC_CANONICAL_PACKAGE_BUDGET, (
        f"Canonical package cycle grew to {cyclic_package_count} packages: "
        f"{sorted(sorted(component) for component in cyclic_components)}"
    )


def test_shared_package_has_no_static_outbound_package_dependencies() -> None:
    graph = _canonical_package_graph()

    assert graph["shared"] == set(), (
        "The neutral shared package must not import feature packages: "
        f"{sorted(graph['shared'])}"
    )


def test_powershell_packaging_legacy_modules_are_explicitly_allowlisted() -> None:
    violations: list[str] = []

    for path in sorted(REPO_ROOT.rglob("*.ps1")):
        relative = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        discovered = set(LEGACY_DOTTED_REFERENCE_RE.findall(text))
        allowed = POWERSHELL_LEGACY_REFERENCE_ALLOWLIST.get(relative, set())
        unexpected = sorted(discovered - allowed)
        if unexpected:
            violations.append(f"{relative}: {unexpected}")

    assert not violations, "PowerShell legacy modules.* references require an explicit allowlist: " + "; ".join(
        violations
    )


def test_non_ui_packages_do_not_import_ui_package() -> None:
    violations: list[str] = []

    for path in sorted(SRC_PACKAGE.rglob("*.py")):
        relative = path.relative_to(SRC_PACKAGE).as_posix()
        if (
            relative.startswith(("ui/", "app/"))
            or relative in NON_UI_PACKAGE_UI_COMPATIBILITY_ALIAS_ALLOWLIST
        ):
            continue
        text = path.read_text(encoding="utf-8")
        if "metroliza.ui" in text:
            violations.append(relative)

    assert not violations, "Non-UI packages must not depend on metroliza.ui: " + ", ".join(violations)


def test_shared_feature_imports_are_explicit_burn_down_items() -> None:
    violations: list[str] = []

    for path in sorted((SRC_PACKAGE / "shared").glob("*.py")):
        relative = path.relative_to(SRC_PACKAGE).as_posix()
        text = path.read_text(encoding="utf-8")
        imported_packages = {
            match.group("from_pkg") or match.group("import_pkg")
            for match in METROLIZA_IMPORT_RE.finditer(text)
        }
        feature_imports = imported_packages - {"shared", "resources"}
        if feature_imports and relative not in SHARED_FEATURE_IMPORT_ALLOWLIST:
            violations.append(f"{relative}: {sorted(feature_imports)}")

    assert not violations, "New shared package feature imports require explicit architecture review: " + ", ".join(violations)


def test_canonical_features_import_contracts_from_owning_packages() -> None:
    violations = []
    facade_import = "metroliza.shared.contracts"

    for path in sorted(SRC_PACKAGE.rglob("*.py")):
        relative = path.relative_to(SRC_PACKAGE).as_posix()
        if relative == "shared/contracts.py":
            continue
        if facade_import in path.read_text(encoding="utf-8"):
            violations.append(relative)

    assert not violations, (
        "Canonical feature code must import contracts from owning packages: "
        + ", ".join(violations)
    )


def test_qt_imports_are_limited_to_ui_app_or_worker_boundary_allowlist() -> None:
    violations: list[str] = []

    for path in sorted(SRC_PACKAGE.rglob("*.py")):
        relative = path.relative_to(SRC_PACKAGE).as_posix()
        if relative.startswith(("ui/", "app/", "workers/")) or relative in QT_IMPORT_ALLOWLIST:
            continue
        if PYQT_IMPORT_RE.search(path.read_text(encoding="utf-8")):
            violations.append(relative)

    assert not violations, "Qt imports outside UI/app/workers require explicit allowlist: " + ", ".join(violations)


def test_native_rust_code_uses_canonical_metroliza_imports() -> None:
    violations: list[str] = []

    for path in sorted((SRC_PACKAGE / "native").rglob("*.rs")):
        text = path.read_text(encoding="utf-8")
        if RUST_LEGACY_IMPORT_RE.search(text):
            violations.append(str(path.relative_to(REPO_ROOT)))

    assert not violations, "Native Rust code must not import legacy modules.* paths: " + ", ".join(violations)
