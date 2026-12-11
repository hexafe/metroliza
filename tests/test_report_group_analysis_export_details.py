"""Exercise structured Group Analysis diagnostics at export error and GUI boundaries."""

import json

import pytest
from PyQt6.QtWidgets import QMessageBox

from metroliza.exporting import report_group_analysis
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.reports.report_grouping_rules import ReportGroupingSourceChanged
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.reports.report_typed_filter import ReportTypedViewError
from metroliza.ui import export_dialog
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


@pytest.fixture
def analysis_worker(tmp_path, qapplication_session):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    return ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(tmp_path / 'reports.xlsx')),
        options=ExportOptions(group_analysis_level='light', group_analysis_scope='multi_reference'),
        filter_query=build_measurement_filter_query(reference_values=('REF-SHARED',)),
        grouping_df=assignments,
    ))


@pytest.mark.parametrize(('error_type', 'source_attr'), [
    (ReportGroupingSourceChanged, '_grouping_rule_source'),
    (ReportTypedViewError, '_typed_report_scope'),
], ids=['grouping-source-changed', 'typed-view-error'])
def test_group_analysis_diagnostics_exclude_exception_text(monkeypatch, analysis_worker, error_type, source_attr):
    def fail_analysis(*args, **kwargs):
        # Enable the scoped error copy after the worker's source preparation.
        monkeypatch.setattr(analysis_worker, source_attr, object())
        if error_type is ReportGroupingSourceChanged:
            # Its constructor takes no message. Inject text into the same exception type.
            error = ReportGroupingSourceChanged()
            error.args = ('secret detail',)
            raise error
        raise ReportTypedViewError('secret detail')

    errors = []
    analysis_worker.error_occurred.connect(lambda message: errors.append((
        message, json.dumps(analysis_worker.completion_metadata['group_analysis_diagnostics']),
    )))
    monkeypatch.setattr(report_group_analysis, 'run_report_group_analysis', fail_analysis)
    analysis_worker.run()

    (message, diagnostics), = errors
    assert message == 'secret detail'
    assert 'group_analysis_failed' in diagnostics
    assert 'secret' not in diagnostics


@pytest.mark.parametrize(('failed', 'title', 'codes'), [
    (False, 'Export complete with omissions', ('forced_multi_reference_scope_mismatch', 'no_comparable_metrics')),
    (True, 'Export failed', ('group_analysis_failed',)),
], ids=['warning', 'failure'])
def test_group_analysis_codes_reach_export_dialog_details(monkeypatch, analysis_worker, failed, title, codes):
    def fail_analysis(*args, **kwargs):
        raise RuntimeError('secret detail')

    def unexpected_modal(*args, **kwargs):
        pytest.fail('The export result must use the modeless details box')

    shown = []
    monkeypatch.setattr(QMessageBox, 'show', lambda box: shown.append((
        box.windowTitle(), box.text(), box.detailedText(),
    )))
    for method in ('exec', 'warning', 'information', 'critical'):
        monkeypatch.setattr(QMessageBox, method, unexpected_modal)
    monkeypatch.setattr(export_dialog.ExportDialog, '_load_dialog_config', lambda self: {})
    monkeypatch.setattr(export_dialog.ExportDialog, '_save_dialog_config', lambda self: None)
    if failed:
        monkeypatch.setattr(report_group_analysis, 'run_report_group_analysis', fail_analysis)

    dialog = export_dialog.ExportDialog(parent=None)
    dialog.excel_file = analysis_worker._primary_output_file
    dialog.export_thread = analysis_worker
    dialog.loading_label = None
    errors = []
    completed = []
    analysis_worker.error_occurred.connect(errors.append)
    analysis_worker.completed.connect(lambda: completed.append(True))
    try:
        analysis_worker.run()
        if failed:
            error, = errors
            assert not completed
            dialog.on_export_error(error)
            dialog.on_export_thread_stopped()
        else:
            assert completed == [True]
            assert not errors
            dialog.on_export_finished()
        (shown_title, message, details), = shown
        assert shown_title == title
        assert 'secret' not in details
        for code in codes:
            assert code in details
            assert code not in message
    finally:
        dialog.export_thread = None
        dialog.close()
