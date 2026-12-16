"""Canonical Group Analysis result, from the Reports fixture and the real engine."""

import json

import pytest

from metroliza.analytics import group_analysis_service as service
from metroliza.analytics.grouping_labels import GroupDescriptor
from metroliza.analytics.row_table import RowTable
from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import load_measurement_export_dataframe
from metroliza.exporting.report_group_analysis import prepare_report_group_analysis, run_report_group_analysis
from metroliza.reports.report_query_service import build_measurement_filter_query
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


def test_reference_journey_binds_values_assumptions_and_recovery(tmp_path):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    rows = load_measurement_export_dataframe(database, build_measurement_filter_query(ax_values=('X',)))
    prepared = prepare_report_group_analysis(
        rows, prepare_grouping_dataframe(assignments), analysis_level='light', requested_scope='auto',
    )
    report = run_report_group_analysis(prepared)
    assert len(rows) == 5
    assert report.payload['metric_rows'][0]['pairwise_rows'][0]['flags'] == 'LOW N'
    result = report.payload['analysis_result']
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result['schema_version'] == 1
    assert result['status'] == 'ready'
    assert result['configuration']['effective_scope'] == 'single_reference'
    assert result['configuration']['method'] == 'reports.group_analysis'
    assert result['configuration']['method_version'] == 1
    assert result['configuration']['options']['alpha'] == 0.05
    assert result['configuration']['options']['correction_method'] == 'holm'
    assert len(result['configuration_id']) == 64
    assert 'reports_missing_reference' in [item['code'] for item in result['issues']]
    assert result['excluded_measurements']['count'] == 2
    metric, = result['metrics']
    assert metric['reference'] == 'REF-SHARED'
    assert (metric['metric'], metric['spec_status']) == ('SMOKE FEATURE - X', 'EXACT_MATCH')
    assert [(g['key'], g['n'], g['mean']) for g in metric['groups']] == [
        ('Batch A', 1, 10.01), ('Batch B', 1, 10.07),
    ]
    assert metric['selection_mode'] == 'unavailable'
    assert metric['variance']['p_value'] is None and metric['variance']['passed'] is None
    for group in metric['groups']:
        assert group['normality'] == {'status': 'skipped_n_lt_3', 'p_value': None, 'passed': None}
        assert {'code': 'skipped_n_lt_3', 'severity': 'info', 'recovery': 'at_least_3_per_group'} in group['issues']
    pair, = metric['pairs']
    assert (pair['group_a'], pair['group_b'], pair['n_a'], pair['n_b']) == ('Batch A', 'Batch B', 1, 1)
    assert pair['delta_mean'] == pytest.approx(-0.06)
    assert pair['test_used'] == 'insufficient_n'
    assert pair['p_value'] is pair['adjusted_p_value'] is pair['effect_size'] is None
    assert pair['issues'] == [{'code': 'insufficient_n', 'severity': 'warning', 'recovery': 'at_least_2_per_group'}]


def _calculate(*, offset=0, **options):
    rows = RowTable(
        columns=('REPORT_ID', 'MEASUREMENT_ID', 'REFERENCE', 'GROUP', 'HEADER', 'MEAS', 'LSL', 'NOMINAL', 'USL'),
        rows=tuple(
            (j, offset + 10 * j + i, 'R', name, 'Width', 10.00001 + i + j / 3, 5, 10, 15)
            for j, name in enumerate('ABC', start=1) for i in range(5)
        ),
    )
    descriptors = tuple(GroupDescriptor(name.lower(), name, None, 'rule') for name in 'CBA')
    return service.build_group_analysis_payload(
        rows, group_descriptors=descriptors, distribution_fit_policy={'mode': 'never'}, backend='python', **options,
    )['analysis_result']


def test_resolved_configuration_and_local_input_identity_are_separate():
    original = _calculate()
    same = _calculate(include_chart_payloads=False, correction_method='holm_bonferroni')
    assert original == same
    changed = _calculate(correction_method='bh', alpha=0.01)
    assert changed['configuration_id'] != original['configuration_id']
    assert changed['configuration']['options']['correction_method'] == 'bh'
    assert _calculate(simulation_random_seed=3)['configuration_id'] != original['configuration_id']
    relinked = _calculate(offset=500)
    assert relinked['configuration_id'] == original['configuration_id']
    assert relinked['metrics'][0]['input_digest'] != original['metrics'][0]['input_digest']


def test_real_assumptions_group_order_and_signed_pairs_are_preserved():
    metric, = _calculate()['metrics']
    assert metric['backend'] == 'python'
    assert metric['omnibus']['p_value'] is not None
    assert metric['variance']['passed'] is True
    assert [g['key'] for g in metric['groups']] == ['c', 'b', 'a']
    assert metric['groups'][0]['mean'] == pytest.approx(13.00001, abs=1e-10)
    for group in metric['groups']:
        assert group['normality']['passed'] is True
        assert group['normality']['p_value'] > 0.05
    assert [(p['group_a'], p['group_b']) for p in metric['pairs']] == [('b', 'c'), ('a', 'c'), ('a', 'b')]
    assert metric['pairs'][0]['delta_mean'] == pytest.approx(-1/3)
    assert metric['pairs'][0]['adjusted_p_value'] is not None


def test_skipped_result_keeps_reason_without_inventing_assumptions():
    result = _calculate(requested_scope='multi_reference')
    assert result['status'] == 'skipped'
    assert result['configuration']['requested_scope'] == 'multi_reference'
    assert result['metrics'] == []
    assert [item['code'] for item in result['issues']] == ['forced_multi_reference_scope_mismatch']


def test_engine_exception_text_stays_internal(monkeypatch):
    analyze = service.analyze_group_metric

    def warn(*args, **kwargs):
        package = analyze(*args, **kwargs)
        package['warnings'] = ['zero_variance', 'test_error:private detail', 'zero_variance']
        return package

    monkeypatch.setattr(service, 'analyze_group_metric', warn)
    result = _calculate()
    assert 'private detail' not in json.dumps(result, allow_nan=False)
    assert [item['code'] for item in result['metrics'][0]['issues']] == ['test_error', 'zero_variance']


def test_unmatched_report_grouping_has_one_recoverable_skip(tmp_path):
    database, _ = build_headless_report_analysis_fixture(tmp_path)
    rows = load_measurement_export_dataframe(database, build_measurement_filter_query(ax_values=('X',)))
    prepared = prepare_report_group_analysis(
        rows, prepare_grouping_dataframe([{'REPORT_ID': 999, 'GROUP': 'Unmatched'}]),
        analysis_level='light', requested_scope='auto',
    )
    result = run_report_group_analysis(prepared).payload['analysis_result']
    assert result['status'] == 'skipped' and result['metrics'] == []
    assert result['issues'] == [
        {'code': 'grouping_not_applied', 'severity': 'warning', 'recovery': 'review_grouping'},
    ]


def test_skipped_metric_preserves_the_reason_and_excluded_counts():
    table = RowTable(
        columns=('REFERENCE', 'GROUP', 'HEADER', 'MEAS'),
        rows=(('R', 'A', 'Width', 2), ('R', 'B', 'Width', None), ('R', 'B', 'Height', 9)),
    )
    result = service.build_group_analysis_payload(table)['analysis_result']
    assert result['metrics'] == []
    assert result['excluded_measurements']['by_metric']['Width']['missing'] == 1
    assert [(m['metric'], m['issues'][0]['code']) for m in result['skipped_metrics']] == [
        ('Height', 'insufficient_groups'), ('Width', 'insufficient_groups'),
    ]
