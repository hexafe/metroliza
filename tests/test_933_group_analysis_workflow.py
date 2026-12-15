"""One group-analysis result, its consumers and its optional backends (#933)."""

from importlib.util import find_spec
from itertools import combinations
from math import inf, nan
from xml.etree import ElementTree

import numpy as np
from openpyxl import load_workbook
import pytest
from xlsxwriter import Workbook

from metroliza.analytics import group_analysis_service as service
from metroliza.analytics.comparison_stats import ComparisonStatsConfig, compute_metric_pairwise_stats
from metroliza.analytics.grouping_labels import GroupDescriptor
from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric
from metroliza.analytics.row_table import RowTable
from metroliza.charts.export_html_dashboard import (
    _normalize_group_analysis_manifest,
    _render_group_analysis,
)
from metroliza.exporting import report_group_analysis as reports
from metroliza.exporting.export_backends import XlsxWorkbookAdapter
from metroliza.exporting.group_analysis_writer import (
    write_group_analysis_diagnostics_sheet,
    write_group_analysis_sheet,
)
from metroliza.exporting.xlsx_writer_policy import xlsxwriter_workbook_options
from metroliza.native_bridges import comparison_stats_native, group_stats_native
from metroliza.reports.report_grouping_rules import MAX_GROUPS, ReportGroupRule, ReportGroupingPreset

# Descriptor order differs from both input and pair order. A label is not an ID.
GROUPS = (
    GroupDescriptor('003', 'C', None, 'rule'),
    GroupDescriptor('001', 'A & <one>', None, 'rule'),
    GroupDescriptor('002', 'B', None, 'rule'),
)
A, B, C = 'A & <one>', 'B', 'C'


def _rows(metric, groups, reference='R1'):
    return [
        dict(REFERENCE=reference, HEADER=metric, GROUP=group, MEAS=value, LSL=-5, NOMINAL=0, USL=5)
        for group, values in groups.items() for value in values
    ]


def _result(rows, **kwargs):
    return service.build_group_analysis_payload(
        rows, backend='python', group_descriptors=GROUPS, include_chart_payloads=False,
        include_pooled_descriptive_stats=True, distribution_fit_policy={'mode': 'never'}, **kwargs,
    )


def _outputs(payload, tmp_path):
    html = _render_group_analysis(_normalize_group_analysis_manifest(payload, None, asset_directory=tmp_path))
    path = tmp_path / 'evidence.xlsx'
    with Workbook(path, xlsxwriter_workbook_options()) as book:
        adapter = XlsxWorkbookAdapter(book)
        write_group_analysis_sheet(adapter.add_worksheet('Group Analysis'), payload)
        write_group_analysis_diagnostics_sheet(adapter.add_worksheet('Diagnostics'), payload['diagnostics'])
    saved = load_workbook(path, read_only=True)
    try:
        return html, list(saved['Group Analysis'].values), list(saved['Diagnostics'].values)
    finally:
        saved.close()


def _html_rows(markup, title, *, exact=False):
    fragment = markup.split(f'>{title}</', 1)[1].split('<table', 1)[1].split('</table>', 1)[0]
    table = ElementTree.fromstring(f'<table{fragment}</table>')
    headers = [cell.text for cell in table.findall('thead/tr/th')]
    return [
        dict(zip(headers, (cell.get('title', cell.text) if exact else cell.text for cell in row), strict=True))
        for row in table.findall('tbody/tr')
    ]


def _sheet_rows(rows, title, size):
    start = next(i for i, row in enumerate(rows) if row[0] == title) + 2
    return rows[start:start + size]


def _numbers(*values):
    return tuple(None if v in (None, '') else float(v) for v in values)


def _xlsx_pair(rows):
    row, evidence, interval = rows
    assert (evidence[0], evidence[5], evidence[8], evidence[13], interval[0]) == (
        'Group A ID', 'N A', 'Group B ID', 'N B', 'Effect size CI',
    )
    return (row[0], evidence[1], row[1], evidence[9], _numbers(evidence[6], evidence[14], *row[2:5]),
            row[5], row[6], row[7], interval[2])


def _html_pair(row):
    return (row['Group A'], row['Group A ID'], row['Group B'], row['Group B ID'],
            _numbers(row['N A'], row['N B'], row['Adj p'], row['Effect size'], row['Delta mean']),
            row['Difference Label'], row['Flags'], row['Test Used'], row['Effect size CI'])


@pytest.mark.parametrize('groups', [
    {B: [1, 2, 3, 4, 5], A: [-3, -2, -1, 0, 1], C: [2, 3, 3.5, 6, 8]},
    {A: [1], B: [2]}, {A: [1] * 5, B: [1] * 5, C: [1] * 5},
], ids=['three-pairs-with-intervals', 'unavailable', 'tied-dunn'])
@pytest.mark.filterwarnings('ignore:invalid value encountered in scalar divide:RuntimeWarning')
def test_same_result_in_desktop_rows_rendered_html_and_workbook(tmp_path, groups):
    payload = _result(_rows('Width', groups), include_effect_size_ci=True, ci_bootstrap_iterations=32)
    metric, = payload['metric_rows']
    html, sheet, _ = _outputs(payload, tmp_path)
    preview = reports.project_report_group_analysis_preview(payload, workbook_sheet_name='Group Analysis')
    assert preview and 'Width' in preview.text
    pair = metric['pairwise_rows'][0]
    if pair['adjusted_p_value'] is None:
        assert 'unresolved' in preview.text
        assert 'NO DIFFERENCE' not in _sheet_rows(sheet, 'Pairwise comparisons', 1)[0][5]
        assert 'NO DIFFERENCE' not in _html_rows(html, 'Pairwise comparisons')[0].values()

    assert pair['test_used'] in preview.text
    view, = reports.iter_report_group_analysis_rows(payload)
    assert view.metric == metric['metric'] == 'Width'
    assert len(view.pairs) == len(groups) * (len(groups) - 1) // 2
    assert f"{pair['group_a']} (N={pair['n_a']}) vs {pair['group_b']} (N={pair['n_b']})" in preview.text
    desktop = [
        (r['group_a'], r['group_a_id'], r['group_b'], r['group_b_id'],
         _numbers(r['n_a'], r['n_b'], r['adjusted_p_value'], r['effect_size'], r['delta_mean']),
         r['difference_label'], r['flags'], r['test_used'], r['effect_size_ci'])
        for r in view.pairs
    ]
    sheet_pairs = _sheet_rows(sheet, 'Pairwise comparisons', len(desktop) * 3)
    assert desktop == [_html_pair(row) for row in _html_rows(html, 'Pairwise comparisons')]
    assert desktop == [_xlsx_pair(sheet_pairs[i:i + 3]) for i in range(0, len(sheet_pairs), 3)]
    if pair['adjusted_p_value'] is not None:
        assert any(row[-1].startswith('95% CI') for row in desktop)
    else:
        assert all(row[5] == 'UNRESOLVED' for row in desktop)

    desktop_groups = [(r['group'], _numbers(r['n'], r['mean'], r['std'], r['median'], r['iqr'], r['min'], r['max']))
                      for r in view.groups]
    assert desktop_groups == [(r[0], _numbers(*r[1:8])) for r in _sheet_rows(sheet, 'Descriptive stats', len(groups))]
    assert desktop_groups == [
        (r['Group'], _numbers(r['N'], r['Mean'], r['Std dev'], r['Median'], r['Iqr'], r['Min'], r['Max']))
        for r in _html_rows(html, 'Descriptive stats')
    ]
    pooled = _numbers(*(view.pooled[key] for key in ('n', 'mean', 'std', 'min', 'max')))
    combined, = _html_rows(html, 'Combined sample', exact=True)
    expected = pytest.approx(pooled, rel=1e-14, abs=0)
    assert _numbers(*_sheet_rows(sheet, 'Combined sample', 1)[0][:5]) == expected
    assert _numbers(*(combined[k] for k in ('N', 'Mean', 'Sample SD', 'Min', 'Max'))) == expected


SAMPLES = [
    pytest.param({A: [1, 2, 3, 4, 5], B: [4, 5, 6, 7, 8]}, id='balanced'),
    pytest.param({A: [-1, 0, 1], B: [-20, -14, -8, 0, 8, 14, 20]}, id='imbalanced'),
    pytest.param({A: [1, 1, 1, 2, 9], B: [1, 1, 2, 2, 8]}, id='tied'),
    pytest.param({A: [1, 1, 1], B: [1, 1, 1]}, id='constant'),
    pytest.param({A: [1], B: [1, 2, 3]}, id='insufficient'),
    pytest.param({A: [None, nan, 1, 2], B: [3, 4, nan]}, id='missing'),
    pytest.param({A: [1, 2, 3, 4, 5], B: [2, 3, 4, 5, 6], C: [7, 8, 9, 10, 11]}, id='holm-family'),
    pytest.param({A: [1, 1, 1, 2, 9], B: [1, 1, 2, 2, 8], C: [1, 2, 2, 2, 8]}, id='rank-family'),
    pytest.param({A: [1], B: [1, 1, 1, 2, 9], C: [1, 2, 2, 2, 8], 'D': [2, 2, 2, 3, 10]}, id='mixed-family'),
]
CONFIG = ComparisonStatsConfig(include_effect_size_ci=True, ci_bootstrap_iterations=32)


def _python_pairs(monkeypatch, groups):
    for setting in ('GROUP_STATS', 'COMPARISON_STATS', 'COMPARISON_STATS_CI'):
        monkeypatch.setenv(f'METROLIZA_{setting}_BACKEND', 'python')
    return compute_metric_pairwise_stats('Width', groups, config=CONFIG)


def _compare_pairs(actual, expected):
    for left, right in zip(actual, expected, strict=True):
        for key in ('group_a', 'group_b', 'test_used', 'effect_type', 'significant'):
            assert left[key] == right[key], key
        for key in ('p_value', 'adjusted_p_value', 'effect_size', 'effect_size_ci'):
            target = right.get(key)
            if target is None:
                assert left.get(key) is None, key
            else:
                assert left.get(key) == pytest.approx(target, rel=1e-12, abs=1e-12), key


@pytest.mark.parametrize('groups', SAMPLES)
def test_python_reference_and_pinned_package_agree(monkeypatch, groups):
    expected = _python_pairs(monkeypatch, groups)
    assert [(r['group_a'], r['group_b']) for r in expected] == list(combinations(groups, 2))
    # Compare like methods. The local helper implements pairwise Holm, not Tukey or Dunn.
    package = analyze_group_metric(
        'Width', groups, spec_records=[dict(lsl=-5, nominal=0, usl=5)], backend='python',
        posthoc_method='legacy', include_effect_size_ci=True, ci_bootstrap_iterations=32,
    )
    assert package['backend_used'] == 'python'
    for ref, row in zip(service.compute_group_descriptive_stats(groups), package['descriptive_stats'], strict=True):
        assert (ref['group'], ref['n']) == (row['group'], row['n'])
        for key in ('mean', 'std', 'min', 'max'):
            assert row[key] == (None if ref[key] is None else round(ref[key], 3))
    _compare_pairs(package['pairwise_rows'], expected)


@pytest.mark.parametrize('values', [
    [None, 'bad', ' 3 ', b'1.5', nan, inf, -inf, -0.0], [], np.arange(10.0)[::-2],
    np.array([[1.25, None], ['2.0', 'invalid']], dtype=object),
], ids=['mixed', 'empty', 'noncontiguous', 'object-matrix'])
def test_native_group_coercion_matches_python(monkeypatch, values):
    if find_spec('_metroliza_group_stats_native') is None:
        pytest.skip('optional group-stats extension absent')
    assert group_stats_native.native_backend_available()
    monkeypatch.setenv('METROLIZA_GROUP_STATS_BACKEND', 'python')
    reference = group_stats_native.coerce_sequence_to_float64(values)
    monkeypatch.setenv('METROLIZA_GROUP_STATS_BACKEND', 'native')
    actual = group_stats_native.coerce_sequence_to_float64(values)
    assert actual.dtype == np.float64 and actual.flags.c_contiguous
    np.testing.assert_array_equal(actual, reference)
    np.testing.assert_array_equal(np.signbit(actual[actual == 0]), np.signbit(reference[reference == 0]))


def _require_pair_seed_offsets():
    extension = pytest.importorskip('_metroliza_comparison_stats_native')
    if not getattr(extension, 'SUPPORTS_PAIR_SEED_OFFSETS', False):
        pytest.skip('installed comparison extension predates pair seed offsets')
    assert comparison_stats_native.native_backend_available()


@pytest.mark.parametrize('groups', SAMPLES)
def test_native_comparisons_and_intervals_match_python(monkeypatch, groups):
    _require_pair_seed_offsets()
    reference = _python_pairs(monkeypatch, groups)
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'native')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    actual = compute_metric_pairwise_stats('Width', groups, config=CONFIG)
    _compare_pairs(actual, reference)


def test_legacy_native_batch_falls_back_to_scalar_with_explicit_pair_seeds(monkeypatch):
    groups = {A: [1, 2, 3, 4, 5], B: [3, 4, 5, 6, 7], C: [7, 8, 9, 10, 11]}
    seeds = []

    def scalar(kernel, values, level, iterations, seed):
        if kernel == 'cohen_d':
            seeds.append(seed)
        return (0.0, 1.0)

    def old_batch(*args, **kwargs):
        pytest.fail('A single-seed batch cannot reproduce the pinned package intervals')

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    monkeypatch.setattr(comparison_stats_native, '_native_module', None, raising=False)
    monkeypatch.setattr(comparison_stats_native, '_native_bootstrap_percentile_ci', scalar)
    monkeypatch.setattr(comparison_stats_native, '_native_bootstrap_percentile_ci_batch', old_batch)
    compute_metric_pairwise_stats('Width', groups, config=CONFIG)
    assert seeds == [42, 43, 44]


def _warning_result():
    rows = _rows('Width', {A: [1, 2], B: [1, 2, 3, 4, 5, 6], C: [inf, None]})
    rows += _rows('Height', {B: [1, 2, 3]})
    rows += _rows('Width', {A: [1, 2], B: [3, 4]}, 'R2')
    rows[-1]['USL'] = 7
    return _result(rows)


def test_every_counted_warning_keeps_the_affected_scope_even_when_no_group_survives():
    summary = _warning_result()['diagnostics']['warning_summary']
    assert summary['count'] == 5
    assert len(summary['details']) == summary['count']
    assert [(d['code'], d['scopes']) for d in summary['details']] == [
        ('excluded_measurements', [{'metric': 'R1 :: Width', 'groups': [{'group': C, 'group_id': '003'}]}]),
        ('metric_flags', [{'metric': 'R1 :: Width', 'groups': [
            {'group': A, 'group_id': '001'}, {'group': B, 'group_id': '002'},
        ]}]),
        ('interpretation_limits', [{'metric': 'R2 :: Width', 'groups': [
            {'group': A, 'group_id': '001'}, {'group': B, 'group_id': '002'},
        ]}]),
        ('metric_flags', [{'metric': 'R2 :: Width', 'groups': [
            {'group': A, 'group_id': '001'}, {'group': B, 'group_id': '002'},
        ]}]),
        ('insufficient_groups', [{'metric': 'R1 :: Height', 'groups': [{'group': B, 'group_id': '002'}]}]),
    ]


@pytest.mark.parametrize('consumer', ['html', 'sheet', 'diagnostics'])
def test_visible_warning_rows_keep_metric_labels_and_literal_group_ids(tmp_path, consumer):
    payload = _warning_result()
    html, sheet, diagnostics = _outputs(payload, tmp_path)
    if consumer == 'html':
        rows = [tuple(row[k] for k in ('Warning', 'Characteristic', 'Group', 'Group ID'))
                for row in _html_rows(html, 'Warning details')]
    else:
        output = sheet if consumer == 'sheet' else diagnostics
        rows = [(r[0], r[7], r[11], r[13]) for r in _sheet_rows(output, 'Warning details', 8)]
    assert len(rows) == 8
    assert rows[0][1:] == ('R1 :: Width', C, '003') and 'excluded 2' in rows[0][0]
    assert rows[-1][1:] == ('R1 :: Height', B, '002') and 'fewer than 2' in rows[-1][0]
    assert [r[1:] for r in rows[1:3]] == [('R1 :: Width', A, '001'), ('R1 :: Width', B, '002')]
    assert all(r[1] == 'R2 :: Width' for r in rows[3:7])
    assert all(r[0] and r[2:] in {(A, '001'), (B, '002')} for r in rows[1:])


def _prepared(rows):
    return reports.prepare_report_group_analysis(
        RowTable(rows=[tuple(row.values()) for row in rows], columns=tuple(rows[0])),
        None, analysis_level='light', requested_scope='auto',
    )


def test_reports_warnings_identify_only_the_affected_characteristics_and_groups():
    data = _rows('Known', {A: [1, 2], B: [3, 4]}) + _rows('Length', {C: [2]}, reference=None)
    result = reports.run_report_group_analysis(_prepared(data), group_descriptors=GROUPS)
    summary = result.payload['diagnostics']['warning_summary']
    assert summary['count'] == 1
    assert summary['details'] == [{
        'code': 'reports_missing_reference', 'message': result.warning_messages[0],
        'scopes': [{'metric': 'Length', 'groups': [{'group': C, 'group_id': '003'}]}],
    }]


def test_mid_run_cancellation_cannot_publish_the_first_completed_metric():
    prepared = _prepared(_rows('Height', {A: [1, 2], B: [2, 3]}) + _rows('Width', {A: [1], B: [2]}))
    progress = []
    published = []
    with pytest.raises(service.GroupAnalysisCancelled):
        published.append(reports.run_report_group_analysis(
            prepared, group_descriptors=GROUPS, progress_callback=progress.append,
            should_cancel=lambda: 'Completed metric 1/2: Height' in progress,
        ))
    assert 'Completed metric 1/2: Height' in progress
    assert not published and not any('2/2' in msg for msg in progress)


@pytest.mark.parametrize(('group_count', 'checkpoint'), [
    (2, 'Completed metric 1/2: Height'),
    (40, 'Building pairwise rows 1/2: Height'),
])
def test_desktop_cancellation_keeps_previous_outputs_and_emits_no_completion(
    tmp_path, qapplication_session, monkeypatch, group_count, checkpoint,
):
    from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
    from metroliza.exporting.export_data_thread import ExportDataThread
    from metroliza.exporting.export_outcomes import ExportRunStatus
    from metroliza.exporting.output_publication import OutputConsent
    from tests.report_analysis_fixtures import build_headless_report_analysis_fixture

    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    workbook, dashboard = tmp_path / 'last.xlsx', tmp_path / 'last.html'
    workbook.write_bytes(b'last complete workbook')
    dashboard.write_bytes(b'last complete dashboard')
    worker = ExportDataThread(ExportRequest(
        paths=AppPaths(db_file=database, excel_file=str(workbook), html_dashboard_file=str(dashboard)),
        options=ExportOptions(group_analysis_level='light', generate_html_dashboard=True),
        grouping_df=assignments, replace_outputs=tuple(OutputConsent.for_path(p) for p in (workbook, dashboard)),
    ))
    # Supply two comparable characteristics at the input boundary and let the real worker and engine run.
    groups = {f'g{i:02}': [i, i + 1] for i in range(group_count)}
    prepared = _prepared(_rows('Height', groups) + _rows('Width', {A: [1], B: [2]}))
    monkeypatch.setattr(reports, 'prepare_report_group_analysis', lambda *args, **kwargs: prepared)
    events = []

    def cancel_at_checkpoint(message):
        if checkpoint in message:
            events.append('height')
            worker.stop_exporting()
        elif 'Completed metric' in message:
            events.append('unexpected completion')

    worker.update_label.connect(cancel_at_checkpoint)
    worker.canceled.connect(lambda: events.append('cancelled'))
    worker.completed.connect(lambda: events.append('completed'))
    worker.run()
    assert events == ['height', 'cancelled']
    assert worker.export_run_result.status is ExportRunStatus.CANCELLED
    assert not worker.completion_metadata.get('group_analysis_completed')
    assert worker._report_group_analysis_preview is None and worker._html_group_analysis_payload is None
    assert workbook.read_bytes() == b'last complete workbook'
    assert dashboard.read_bytes() == b'last complete dashboard'


def test_rule_presets_still_limit_rules_and_allow_a_residual_population():
    rules = tuple(
        ReportGroupRule(f'{i:032x}', f'G{i}', '#DAE9F6', f'Reference = "{i}"')
        for i in range(13)
    )
    assert MAX_GROUPS == 12
    with pytest.raises(ValueError, match='1–12 groups'):
        ReportGroupingPreset('Too many rules', rules)
    preset = ReportGroupingPreset('Full preset', rules[:MAX_GROUPS])
    descriptors = tuple(GroupDescriptor(r.group_id, r.label, r.color, 'rule') for r in preset.rules)
    descriptors += (GroupDescriptor('population', 'POPULATION', None, 'population'),)
    groups = {group.label: [i, i + 1] for i, group in enumerate(descriptors)}
    result = reports.run_report_group_analysis(_prepared(_rows('Width', groups)), group_descriptors=descriptors)
    metric, = result.payload['metric_rows']
    assert len(metric['pairwise_rows']) == 78
    assert sum('population' in (row['group_a_id'], row['group_b_id']) for row in metric['pairwise_rows']) == 12


def test_capability_and_distribution_consume_accepted_identity_and_leave_pairs_intact(monkeypatch):
    data = _rows('Width', {B: [1, 3, 4, inf], A: [-6, -2, 0], C: [1, 2, 7]})
    calls = []

    def observe(metric, values, **kwargs):
        calls.append((metric, {key: tuple(value) for key, value in values.items()}))
        return analyze_group_metric(metric, values, **kwargs)

    monkeypatch.setattr(service, 'analyze_group_metric', observe)
    metric, = _result(data)['metric_rows']
    assert calls == [('Width', {A: (-6, -2, 0), B: (1, 3, 4), C: (1, 2, 7)})]
    accepted = [(r['group'], r['group_id'], r['n']) for r in metric['descriptive_stats']]
    assert [(r['group'], r['group_id'], r['n']) for r in metric['capability_rows']] == accepted
    by_label = {label: gid for label, gid, _ in accepted}
    assert metric['capability']['group_id'] == by_label[metric['capability']['group']]
    assert metric['pooled_descriptive_stats']['n'] == sum(row[2] for row in accepted) == 9
    assert metric['pooled_fit_risk']['observed_count'] == 2 and 'group_id' not in metric['pooled_fit_risk']
    assert [(r['group_a_id'], r['group_b_id']) for r in metric['distribution_pairwise_rows']] == [
        (r['group_a_id'], r['group_b_id']) for r in metric['pairwise_rows']
    ]


def test_core_analysis_needs_no_downstream_distribution_or_risk_run(monkeypatch):
    data = _rows('Width', {B: [1, 3, 4, inf], A: [-6, -2, 0], C: [1, 2, 7]})
    metric, = _result(data)['metric_rows']

    def reject_extension(*args, **kwargs):
        pytest.fail('A core-only analysis must not require distribution comparisons or risk fits')

    monkeypatch.setattr('metroliza.analytics.distribution_shape_analysis.build_pooled_fit_risk', reject_extension)
    monkeypatch.setattr(service, 'compute_distribution_difference', reject_extension)
    core, = _result(data, distribution_diagnostics=False)['metric_rows']
    assert core['pairwise_rows'] == metric['pairwise_rows']
    assert core['pooled_descriptive_stats'] == metric['pooled_descriptive_stats']
    assert not core['distribution_pairwise_rows'] and 'pooled_fit_risk' not in core


def test_invalid_and_nonfinite_values_are_excluded_before_package_comparison(monkeypatch):
    raw = {A: ['invalid', -inf, 1, 2, nan], B: [None, 3, 4, inf]}
    expected, = _python_pairs(monkeypatch, {A: [1, 2], B: [3, 4]})
    metric, = _result(_rows('Depth', raw))['metric_rows']
    pair, = metric['pairwise_rows']
    assert (pair['n_a'], pair['n_b']) == (2, 2)
    assert pair['test_used'] == expected['test_used']
    assert pair['p_value'] == pytest.approx(expected['p_value'])
    assert pair['adjusted_p_value'] == round(expected['adjusted_p_value'], 4)
    assert pair['effect_size'] == round(expected['effect_size'], 3)


def test_skipped_reports_and_unmatched_assignments_have_warning_scopes():
    from dataclasses import replace

    prepared = _prepared(_rows('Depth', {C: [2, 3]}))
    for unmatched in (False, True):
        result = reports.run_report_group_analysis(
            replace(prepared, has_unmatched_assignments=unmatched), group_descriptors=GROUPS,
        )
        summary = result.payload['diagnostics']['warning_summary']
        assert summary['count'] == 1
        detail, = summary['details']
        assert detail['message'] == result.warning_messages[0]
        scope, = detail['scopes']
        assert scope['metric'] == 'Depth'
        if unmatched:
            assert scope['groups'] == [{'group': 'Unmatched assignments', 'group_id': None}]
        else:
            assert scope['groups'] == [{'group': C, 'group_id': '003'}]


def test_distribution_consumer_takes_the_accepted_pair_family(monkeypatch):
    def one_permitted_pair(*args, **kwargs):
        package = analyze_group_metric(*args, **kwargs)
        package['pairwise_rows'] = package['pairwise_rows'][1:2]
        return package

    monkeypatch.setattr(service, 'analyze_group_metric', one_permitted_pair)
    metric, = _result(_rows('Depth', {C: [1, 3], B: [1, 2], A: [3, 5]}))['metric_rows']
    pair, = metric['pairwise_rows']
    assert [(r['Group A'], r['Group B']) for r in metric['distribution_pairwise_rows']] == [
        (pair['group_a'], pair['group_b']),
    ]
    assert pair['test_used'] == 'Dunn'
    assert metric['distribution_pairwise_rows'][0]['distribution test used'].startswith('Kolmogorov-Smirnov')
    blocked = _rows('Depth', {A: [1, 2], B: [1, 3]})
    blocked[0]['NOMINAL'] = 1
    descriptive, = _result(blocked)['metric_rows']
    assert not descriptive['pairwise_allowed']
    assert descriptive['pairwise_rows'] == descriptive['distribution_pairwise_rows'] == []


def test_compact_html_pooled_cells_also_expose_the_full_workbook_values(tmp_path):
    rows = _rows('Depth', {A: [10.1, 10.12, 10.08], B: [10.42, 10.39, 10.41]})
    payload = _result(rows, distribution_diagnostics=False)
    html, sheet, _ = _outputs(payload, tmp_path)
    shown, = _html_rows(html, 'Combined sample')
    exact, = _html_rows(html, 'Combined sample', exact=True)
    assert (shown['Mean'], shown['Sample SD']) == ('10.2533', '0.168721')
    numbers = _numbers(exact['Mean'], exact['Sample SD'])
    assert numbers == pytest.approx(_sheet_rows(sheet, 'Combined sample', 1)[0][1:3], rel=1e-14)


def test_html_does_not_round_away_fractions_on_a_large_common_offset(tmp_path):
    base = 1_000_000_000
    rows = _rows('Length', {A: [base + .125, base + .375], B: [base + .375, base + .625]})
    payload = _result(rows, distribution_diagnostics=False)
    html, sheet, _ = _outputs(payload, tmp_path)
    xlsx_means = [row[2] for row in _sheet_rows(sheet, 'Descriptive stats', 2)]
    assert xlsx_means == [base + .25, base + .5]
    assert [float(row['Mean']) for row in _html_rows(html, 'Descriptive stats')] == xlsx_means
    combined, = _html_rows(html, 'Combined sample')
    assert float(combined['Mean']) == _sheet_rows(sheet, 'Combined sample', 1)[0][1] == base + .375
    view, = reports.iter_report_group_analysis_rows(payload)
    assert [r['mean'] for r in view.groups] == xlsx_means and view.pooled['mean'] == base + .375


def test_manual_group_labels_are_literal_in_pair_rows_and_warnings(tmp_path):
    label = 'A Plotly chart <sample>'
    data = _rows('Depth', {label: [1, nan], B: [2, 3]})
    payload = service.build_group_analysis_payload(data, distribution_diagnostics=False)
    html, sheet, _ = _outputs(payload, tmp_path)
    pair, = _html_rows(html, 'Pairwise comparisons')
    preview = reports.project_report_group_analysis_preview(payload, workbook_sheet_name='Group Analysis')
    assert label in preview.text and _sheet_rows(sheet, 'Pairwise comparisons', 1)[0][0] == label
    assert pair['Group A'] == label == _html_rows(html, 'Descriptive stats')[0]['Group']
    detail = _html_rows(html, 'Warning details')[0]
    assert detail['Group'] == label and detail['Group ID'] is None


def test_core_can_load_without_the_distribution_extension_and_without_capability_results(monkeypatch):
    from importlib.util import module_from_spec, spec_from_file_location
    import sys

    monkeypatch.setitem(sys.modules, 'metroliza.analytics.distribution_shape_analysis', None)
    spec = spec_from_file_location('isolated_group_analysis', service.__file__)
    core = module_from_spec(spec)
    spec.loader.exec_module(core)

    def descriptive_only_engine(*args, **kwargs):
        package = analyze_group_metric(*args, **kwargs)
        package.pop('capability')
        package.pop('capability_rows')
        return package

    monkeypatch.setattr(core, 'analyze_group_metric', descriptive_only_engine)
    metric, = core.build_group_analysis_payload(
        _rows('Depth', {A: [1, 2], B: [3, 4]}), group_descriptors=GROUPS,
        include_pooled_descriptive_stats=True, distribution_diagnostics=False,
    )['metric_rows']
    assert metric['pooled_descriptive_stats']['n'] == 4
    pair, = metric['pairwise_rows']
    assert (pair['group_a_id'], pair['group_b_id'], pair['delta_mean']) == ('001', '002', -2)


def test_skipped_workbook_still_shows_affected_characteristics(tmp_path, qapplication_session):
    from metroliza.reports.report_query_service import build_measurement_filter_query
    from tests.report_analysis_fixtures import build_headless_report_analysis_fixture
    from tests.test_report_group_analysis_structured_diagnostics import _export_at_completion

    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    path = tmp_path / 'skipped.xlsx'
    _export_at_completion(
        database, path, assignments, 'multi_reference', build_measurement_filter_query(reference_values=('REF-SHARED',)),
    )
    workbook = load_workbook(path, read_only=True)
    try:
        rows = list(workbook['Group Analysis'].values)
    finally:
        workbook.close()
    assert rows[1][0].startswith('Multi-reference group analysis skipped')
    details = _sheet_rows(rows, 'Warning details', 2)
    assert {r[11] for r in details} == {'Batch A', 'Batch B'}
    assert all('SMOKE FEATURE - X' in row[7] for row in details)
