"""Exercise Reports Group Analysis diagnostics at the desktop completion boundary."""

import pytest
from openpyxl import load_workbook

from metroliza.exporting import report_group_analysis
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.exporting.export_dialog_service import build_export_completion_message
from metroliza.exporting.export_outcomes import ExportRunStatus, build_export_run_message
from metroliza.reports.report_query_service import build_measurement_filter_query
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


def _export_at_completion(database, workbook_path, assignments, scope, query):
    worker = ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(workbook_path)),
        options=ExportOptions(group_analysis_level='light', group_analysis_scope=scope),
        filter_query=query,
        grouping_df=assignments,
    ))
    completed = []
    worker.completed.connect(lambda: completed.append(worker.completion_metadata.copy()))
    worker.run()
    metadata, = completed
    return metadata


@pytest.mark.parametrize('unmatched', [True, False], ids=['unmatched-assignments', 'scope-mismatch'])
def test_group_analysis_skip_reaches_desktop_completion(tmp_path, qapplication_session, unmatched):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    workbook_path = tmp_path / 'reports.xlsx'
    if unmatched:
        assignments = [{'REPORT_ID': 999, 'GROUP': 'Unmatched'}]
        scope = 'single_reference'
        code = 'grouping_not_applied'
        skip_message = (
            'Group Analysis skipped: grouping assignments could not be matched '
            'to the exported measurement rows.'
        )
        context = {'requested_scope': scope}
        legacy_warning = skip_message
    else:
        scope = 'multi_reference'
        code = 'forced_multi_reference_scope_mismatch'
        skip_message = 'Multi-reference group analysis skipped: grouped rows span only one reference.'
        context = {'requested_scope': scope, 'effective_scope': scope, 'reference_count': 1}
        legacy_warning = (
            'Group Analysis has no metric with measurements from two groups '
            'in the selected reference scope; review group assignments.'
        )

    metadata = _export_at_completion(
        database, workbook_path, assignments, scope,
        build_measurement_filter_query(reference_values=('REF-SHARED',)),
    )
    assert metadata['group_analysis_warnings'] == [legacy_warning]
    result = metadata['export_run_result']
    assert result.status is ExportRunStatus.COMPLETE_WITH_OMISSIONS
    _, _, message = build_export_run_message(result)
    assert (
        '- Group Analysis: Some grouped comparisons need two groups within one reference or '
        'completed reference metadata; review Group Analysis warnings.'
    ) in message.splitlines()
    with workbook_path.open('rb') as stream:
        workbook = load_workbook(stream, read_only=True)
        try:
            assert workbook['Group Analysis']['A2'].value == skip_message
        finally:
            workbook.close()
    expected = [{'code': code, 'message': skip_message, 'context': context}]
    if not unmatched:
        expected.append({
            'code': 'no_comparable_metrics', 'message': legacy_warning, 'context': {'requested_scope': scope},
        })
    assert metadata['group_analysis_diagnostics'] == expected


def test_missing_reference_warning_reaches_desktop_completion(tmp_path, qapplication_session):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    metadata = _export_at_completion(
        database, tmp_path / 'reports.xlsx', assignments, 'auto', build_measurement_filter_query(ax_values=('X',)),
    )
    warning = (
        'Reports without a reference remain in measurement charts, but '
        'reference-specific Group Analysis cannot compare them; complete '
        'reference metadata to include those reports in grouped comparisons.'
    )
    assert metadata['group_analysis_warnings'] == [warning]
    assert metadata['group_analysis_diagnostics'] == [
        {'code': 'reports_missing_reference', 'message': warning, 'context': {'requested_scope': 'auto'}},
    ]


@pytest.mark.parametrize('unmatched', [False, True], ids=['matched', 'unmatched'])
def test_group_analysis_failure_reaches_desktop_error(tmp_path, qapplication_session, monkeypatch, unmatched):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    if unmatched:
        assignments = [{'REPORT_ID': 999, 'GROUP': 'Unmatched'}]
    workbook_path = tmp_path / 'reports.xlsx'
    scope = 'single_reference'
    calls = []

    def fail_analysis(prepared, **kwargs):
        calls.append((prepared.requested_scope, prepared.has_unmatched_assignments))
        raise RuntimeError('secret detail /path')

    monkeypatch.setattr(report_group_analysis, 'run_report_group_analysis', fail_analysis)
    worker = ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(workbook_path)),
        options=ExportOptions(group_analysis_level='light', group_analysis_scope=scope),
        filter_query=build_measurement_filter_query(reference_values=('REF-SHARED',)),
        grouping_df=assignments,
    ))
    errors = []
    completed = []

    def capture_error(message):
        metadata = worker.completion_metadata.copy()
        metadata['group_analysis_diagnostics'] = list(metadata['group_analysis_diagnostics'])
        errors.append((message, metadata))

    worker.error_occurred.connect(capture_error)
    worker.completed.connect(lambda: completed.append(True))
    worker.run()

    assert calls == [(scope, unmatched)]
    assert not completed
    assert not workbook_path.exists()
    (message, metadata), = errors
    result = metadata['export_run_result']
    assert result.status is ExportRunStatus.FAILED
    failure = metadata['export_failure']
    expected_message = (
        'Failed stage: local output. An unexpected error occurred. Try exporting to a new local '
        f'folder; if it repeats, share the diagnostic ID. Diagnostic ID: {failure.exception.correlation_id.hex}.'
    )
    if not failure.recorder_connected:
        expected_message += ' Incident recording is unavailable; copy these details before closing.'
    assert message == expected_message
    _, _, display_message = build_export_completion_message(
        excel_file=workbook_path, export_target=worker.export_target, completion_metadata=metadata,
        run_result=result, terminal_failure=message,
    )
    assert expected_message in display_message.splitlines()
    assert 'secret detail' not in repr(metadata)
    assert '/path' not in repr(metadata)
    assert metadata['group_analysis_diagnostics'] == [{
        'code': 'group_analysis_failed',
        'message': expected_message,
        'context': {'requested_scope': scope, 'exception_type': 'RuntimeError'},
    }]
