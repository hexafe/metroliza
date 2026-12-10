"""Group Analysis warning messages in the XLSX diagnostics sheet and the Reports warning count (#934)."""

from types import SimpleNamespace

from openpyxl import load_workbook
from xlsxwriter import Workbook

from metroliza.analytics import group_analysis_service
from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.exporting.group_analysis_writer import write_group_analysis_diagnostics_sheet
from metroliza.exporting.report_group_analysis import analyze_report_groups
from metroliza.exporting.xlsx_writer_policy import xlsxwriter_workbook_options

EXCEL_CELL_LIMIT = 32767


def _sheet_rows(tmp_path, diagnostics):
    path = tmp_path / 'diagnostics.xlsx'
    with Workbook(path, xlsxwriter_workbook_options()) as workbook:
        worksheet = XlsxWorkbookAdapter(workbook).add_worksheet('Group Analysis Diagnostics')
        write_group_analysis_diagnostics_sheet(worksheet, diagnostics)
    saved = load_workbook(path, read_only=True)
    try:
        return [tuple(cell for cell in row) for row in saved['Group Analysis Diagnostics'].values]
    finally:
        saved.close()


def _diagnostics(messages, *, count=None):
    return {
        'warning_summary': {
            'count': len(messages) if count is None else count,
            'messages': list(messages),
            'skip_reason_counts': {},
        },
    }


def test_each_warning_message_gets_its_own_row_and_none_is_lost_to_the_cell_limit(tmp_path):
    messages = [f'M{index:03d}: excluded 3 measurements (2 missing, 1 non-finite) before analysis. ' + 'x' * 80
                for index in range(500)]
    assert len('; '.join(messages)) > EXCEL_CELL_LIMIT

    rows = _sheet_rows(tmp_path, _diagnostics(messages))

    written = [row[1] for row in rows if row and row[0] == 'Message']
    assert written == messages
    assert all(len(str(cell)) <= EXCEL_CELL_LIMIT for row in rows for cell in row if cell is not None)


def test_no_messages_still_reads_none(tmp_path):
    rows = _sheet_rows(tmp_path, _diagnostics([]))

    assert ('Messages', 'none') in [tuple(row[:2]) for row in rows if row]
    assert not [row for row in rows if row and row[0] == 'Message']


def test_reports_scope_warnings_add_to_the_count_without_dropping_skipped_metrics(monkeypatch):
    def fake_payload(*_args, **_kwargs):
        # One message plus two skipped metrics, as the service counts them.
        return {
            'status': 'ready',
            'metric_rows': [{'metric': 'DIA'}],
            'diagnostics': {'warning_summary': {'count': 3, 'messages': ['DIA: excluded 1 measurement']}},
        }

    monkeypatch.setattr(group_analysis_service, 'build_group_analysis_payload', fake_payload)
    prepared = SimpleNamespace(
        has_unmatched_assignments=False,
        measurements=None,
        requested_scope='auto',
        analysis_level='standard',
        default_group_label='POPULATION',
        has_missing_reference=True,
    )

    payload, warnings = analyze_report_groups(prepared)

    summary = payload['diagnostics']['warning_summary']
    assert len(warnings) == 1
    assert summary['messages'] == ['DIA: excluded 1 measurement', *warnings]
    assert summary['count'] == 4
