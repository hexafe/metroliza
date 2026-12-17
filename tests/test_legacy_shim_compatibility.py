from __future__ import annotations

import importlib
import os
from pathlib import Path
import unittest

from tests.test_directory_reorganization_architecture import _legacy_test_references_by_area


def test_cmm_parser_shim_is_isolated_from_behavior_tests() -> None:
    references = _legacy_test_references_by_area()
    violations = [
        site
        for sites in references.values()
        for site in sites
        if site.rpartition(".")[2] == "cmm_parsing"
    ]
    assert not violations, "\n".join(violations)


def test_cmm_parser_compatibility_module_identities_are_preserved() -> None:
    core = importlib.import_module("metroliza.cmm.block_parser")
    canonical = importlib.import_module("metroliza.parsing.cmm_parsing")
    legacy = importlib.import_module("modules.cmm_parsing")

    assert legacy is canonical
    assert canonical.parse_raw_lines_to_blocks is core.parse_raw_lines_to_blocks
    assert canonical.add_tolerances_to_blocks is core.add_tolerances_to_blocks
    assert legacy.MEASUREMENT_STATUS_TOKENS is core.MEASUREMENT_STATUS_TOKENS


def test_backend_diagnostics_compatibility_paths_share_module_identity() -> None:
    canonical = importlib.import_module("metroliza.exporting.backend_diagnostics")
    app_alias = importlib.import_module("metroliza.app.backend_diagnostics")
    legacy_alias = importlib.import_module("modules.backend_diagnostics")

    assert app_alias is canonical
    assert legacy_alias is canonical
    assert app_alias.build_backend_diagnostic_summary is canonical.build_backend_diagnostic_summary
    assert legacy_alias.format_backend_diagnostic_lines is canonical.format_backend_diagnostic_lines


def test_parser_factory_compatibility_paths_share_registry_identity() -> None:
    canonical = importlib.import_module("metroliza.parsing.report_parser_factory")
    former_canonical = importlib.import_module("metroliza.reports.report_parser_factory")
    legacy = importlib.import_module("modules.report_parser_factory")

    assert former_canonical is canonical
    assert legacy is canonical
    assert former_canonical.PARSER_MAP is canonical.PARSER_MAP
    assert "cmm" in canonical.PARSER_MAP


def test_header_correction_compatibility_paths_share_module_identity() -> None:
    canonical = importlib.import_module("metroliza.reports.header_ocr_corrections")
    former_canonical = importlib.import_module("metroliza.parsing.header_ocr_corrections")
    legacy = importlib.import_module("modules.header_ocr_corrections")

    assert former_canonical is canonical
    assert legacy is canonical
    assert canonical.canonicalize_header_label("PARTNAME") == "PART NAME"


class TestContractOwnership(unittest.TestCase):
    def test_compatibility_aliases_preserve_owner_object_identity(self):
        legacy = importlib.import_module("modules.contracts")
        shared = importlib.import_module("metroliza.shared.contracts")
        exporting = importlib.import_module("metroliza.exporting.contracts")
        industrial = importlib.import_module("metroliza.industrial.contracts")
        tabular = importlib.import_module("metroliza.tabular.contracts")
        grouping = importlib.import_module("metroliza.shared.grouping_contracts")

        self.assertIs(legacy, shared)
        self.assertIs(shared.AppPaths, exporting.AppPaths)
        self.assertIs(shared.ExportOptions, exporting.ExportOptions)
        self.assertIs(shared.ExportRequest, exporting.ExportRequest)
        self.assertIs(shared.validate_export_request, exporting.validate_export_request)
        self.assertIs(shared.IndustrialAnalyticsRequest, industrial.IndustrialAnalyticsRequest)
        self.assertIs(
            shared.validate_industrial_analytics_request,
            industrial.validate_industrial_analytics_request,
        )
        self.assertIs(shared.GroupingAssignment, grouping.GroupingAssignment)
        self.assertIs(tabular.GroupingAssignment, grouping.GroupingAssignment)
        self.assertIs(shared.GroupingAssignments, grouping.GroupingAssignments)
        self.assertIs(tabular.GroupingAssignments, grouping.GroupingAssignments)
        self.assertIs(shared.validate_grouping_df, tabular.validate_grouping_df)


def test_header_corrections_package_import_resolves_to_report_rules() -> None:
    from metroliza.reports import header_ocr_corrections as rules
    from modules import header_ocr_corrections as legacy

    assert legacy is rules


def test_deferred_export_factory_preserves_legacy_callable_identity(tmp_path) -> None:
    from tests.test_analytics_exporting_boundary import _run_gui_export_factory_probe

    _run_gui_export_factory_probe(tmp_path, """
# Request the original callable through both supported import paths.
from metroliza.analytics.distribution_fit_service import fit_measurement_distribution
from metroliza.exporting import export_data_thread
from modules import export_data_thread as legacy

assert legacy is export_data_thread
assert legacy.fit_measurement_distribution is fit_measurement_distribution
""")


def test_legacy_reporting_aliases_resolve_directly_without_a_second_shim():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-c", """
import sys
from modules import bom_manager, export_group_comparison_writer
from metroliza.ui import bom_manager as ui
from metroliza.exporting import export_group_comparison_writer as writer
assert bom_manager is ui
assert export_group_comparison_writer is writer
assert "metroliza.shared.bom_manager" not in sys.modules
assert writer.prepare_group_comparison_payload is export_group_comparison_writer.prepare_group_comparison_payload
assert writer.write_group_comparison_sheet is export_group_comparison_writer.write_group_comparison_sheet
"""], check=True, timeout=30, cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHONPATH": f"src{os.pathsep}."})


def test_legacy_callers_get_release_guidance_from_both_entry_points(qapplication_session, tmp_path, monkeypatch):
    import pytest
    from modules import bom_manager, export_group_comparison_writer as writer

    for module in (bom_manager, writer):
        monkeypatch.setattr(module, "_DEPRECATION_WARNING_EMITTED", False)
    with pytest.warns(DeprecationWarning, match="final supported version will be announced"):
        assert writer.prepare_group_comparison_payload([])["pairwise_rows"] == []
    with pytest.warns(DeprecationWarning, match="final supported version will be announced"):
        editor = bom_manager.BOMManager(str(tmp_path / "bom.db"))
        editor.close()
