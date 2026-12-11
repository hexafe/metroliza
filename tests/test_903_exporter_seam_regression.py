"""Regression coverage for the #903 characterization baseline."""

import json

import pytest

from tests.test_903_exporter_seam_characterization import BASELINE, _characterize_summary_warning


@pytest.mark.parametrize("grouped", (True, False), ids=("grouped", "isolated"))
def test_exporter_seam_preserves_workbook_after_summary_warning(
    tmp_path, monkeypatch, qapplication_session, grouped,
):
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    observed = _characterize_summary_warning(tmp_path, monkeypatch, grouped=grouped)

    artifacts = {"workbook": "complete", "summary_charts": "partial"}
    if grouped:
        artifacts["group_analysis"] = "partial"
    assert observed["outcome"] == {
        "local_outcome": "completed",
        "status": "complete_with_omissions",
        "signals": ["completed"],
        "artifacts": artifacts,
        "locations": {"workbook": "<workbook>"},
        "warnings": {
            "summary_sheet_warnings": [
                "Summary chart SMOKE FEATURE - X (iqr) could not be generated; other charts continued."
            ],
            # The grouped control already warns about the report without a reference.
            "group_analysis_warnings": baseline["completed"]["warnings"]["group_analysis_warnings"] if grouped else [],
            "html_dashboard_warnings": [],
            "conversion_warnings": [],
        },
        "summary_sheet_warning_details": [{
            "chart": "iqr",
            "exception_class": "ValueError",
            "exception_message": "Synthetic IQR payload failure",
            "header": "SMOKE FEATURE - X",
        }],
    }

    expected_workbook = baseline["workbook"]
    if not grouped:
        expected_workbook = [
            sheet for sheet in expected_workbook if sheet["name"] not in {"Group Analysis", "Group Analysis Plots"}
        ]
    for sheet in expected_workbook:
        if sheet["name"] == "REF-SHARED_summary":
            sheet["embedded_images"] -= 1
        if sheet["name"] == "REPORT SCOPE":
            # The warning adds one row. With grouping off, the scope and warning for Group Analysis are absent.
            rows, columns = sheet["shape"]
            rows += 1 if grouped else -1
            sheet["shape"] = [rows, columns]
            sheet["tables"] = {f"A1:B{rows}": [rows, columns]}
    assert observed["workbook"] == expected_workbook
