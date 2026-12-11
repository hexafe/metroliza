"""Read capability and distribution-fit method provenance from Reports exports."""

import pytest
from openpyxl import load_workbook

from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.shared.capability_provenance import CAPABILITY_METHOD_VERSION
from tests.test_1089_acceptance_analytics import _fixture_db


@pytest.fixture(scope="module")
def reports_outputs(tmp_path_factory):
    root = tmp_path_factory.mktemp("capability-method-version")
    database = _fixture_db(root)
    workbook = root / "reports.xlsx"
    ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=str(database), excel_file=str(workbook)),
        options=ExportOptions(generate_html_dashboard=True),
    )).run()
    return workbook, root / "reports_dashboard.html"


def test_xlsx_report_scope_includes_capability_method_version(reports_outputs):
    workbook_path, _ = reports_outputs
    workbook = load_workbook(workbook_path, read_only=True)
    try:
        scope = dict(workbook["REPORT SCOPE"].values)
    finally:
        workbook.close()

    assert scope["Analysis method version"] == "1"
    assert scope["Capability method version"] == str(CAPABILITY_METHOD_VERSION) == "1"


def test_html_report_scope_includes_capability_method_version(reports_outputs):
    _, dashboard_path = reports_outputs
    content = dashboard_path.read_text(encoding="utf-8")

    assert "<dt>Analysis method version</dt><dd>1</dd>" in content
    assert "<dt>Capability method version</dt><dd>1</dd>" in content
