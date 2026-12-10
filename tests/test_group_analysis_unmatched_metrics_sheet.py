"""Possible unmatched metrics in the Group Analysis XLSX diagnostics sheet, one row per metric (#934)."""

from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.exporting.group_analysis_writer import write_group_analysis_diagnostics_sheet
from metroliza.exporting.xlsx_writer_policy import xlsxwriter_workbook_options

EXCEL_CELL_LIMIT = 32767


def _sheet_rows(tmp_path, diagnostics):
    path = tmp_path / 'diagnostics.xlsx'
    with Workbook(path, xlsxwriter_workbook_options()) as workbook:
        worksheet = XlsxWorkbookAdapter(workbook).add_worksheet('Group Analysis Diagnostics')
        write_group_analysis_diagnostics_sheet(worksheet, diagnostics)
    saved = load_workbook(path, read_only=True)
    try:
        return [tuple(row) for row in saved['Group Analysis Diagnostics'].values]
    finally:
        saved.close()


def _unmatched_section(rows):
    """Rows of the unmatched-metrics section, up to the next section's title."""
    start = next(
        index for index, row in enumerate(rows) if row and row[0] == 'Possible unmatched metrics across references'
    )
    end = next(index for index, row in enumerate(rows) if row and row[0] == 'Metric coverage')
    return [tuple(row[:2]) for row in rows[start + 1:end] if row and row[0] is not None]


def _diagnostics(metrics):
    return {'unmatched_metrics_summary': {'count': len(metrics), 'metrics': list(metrics)}}


def test_each_unmatched_metric_gets_its_own_row_and_none_is_lost_to_the_cell_limit(tmp_path):
    references = [f'REFERENCE-{index:02d}-' + 'r' * 40 for index in range(12)]
    metrics = [
        {'metric': f'M{index:04d}', 'present_references': references[:6], 'missing_references': references[6:]}
        for index in range(120)
    ]
    expected = [
        f"M{index:04d}: present=[{', '.join(references[:6])}] missing=[{', '.join(references[6:])}]"
        for index in range(120)
    ]
    assert len('; '.join(expected)) > EXCEL_CELL_LIMIT

    rows = _sheet_rows(tmp_path, _diagnostics(metrics))

    assert [value for field, value in _unmatched_section(rows) if field == 'Metric'] == expected
    assert all(len(str(cell)) <= EXCEL_CELL_LIMIT for row in rows for cell in row if cell is not None)


def test_no_unmatched_metrics_still_reads_none(tmp_path):
    section = _unmatched_section(_sheet_rows(tmp_path, _diagnostics([])))

    assert ('Metrics', 'none') in section
    assert not [row for row in section if row[0] == 'Metric']
