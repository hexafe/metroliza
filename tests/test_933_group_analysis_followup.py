"""Regression cases for the #933 comparison and reporting review."""

from dataclasses import replace
from itertools import combinations
from time import perf_counter
import tracemalloc

import pytest

from metroliza.analytics import comparison_stats, group_analysis_service
from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric
from metroliza.exporting import report_group_analysis as reports
from tests import test_933_group_analysis_workflow as workflow


@pytest.mark.parametrize('backend', ['python', 'native'])
def test_rank_singleton_does_not_consume_a_pair_seed(monkeypatch, backend):
    from hexafe_groupstats.core import engine
    from hexafe_groupstats.domain.enums import SelectionMode

    if backend == 'native':
        workflow._require_pair_seed_offsets()

    # Both automatic selectors decline an omnibus test for n=1. Select the same
    # rank family explicitly, leaving pair tests, effects and CIs to each engine.
    assess = engine.assess_assumptions
    monkeypatch.setattr(engine, 'assess_assumptions', lambda *args, **kwargs: replace(
        assess(*args, **kwargs), selection_mode=SelectionMode.NON_PARAMETRIC,
    ))
    monkeypatch.setattr(comparison_stats, 'select_group_stat_test', lambda **kwargs: {'test_name': 'Kruskal-Wallis'})
    groups = {'A': [1, 1, 1, 2, 9], 'B': [2], 'C': [1, 1, 2, 2, 8], 'D': [2, 2, 2, 3, 10]}
    package = analyze_group_metric(
        'Width', groups, spec_records=[dict(lsl=-5, nominal=0, usl=5)], backend='python',
        posthoc_method='legacy', include_effect_size_ci=True, ci_bootstrap_iterations=32,
    )
    expected = package['pairwise_rows']
    assert package['backend_used'] == 'python'
    assert [(row['group_a'], row['group_b']) for row in expected] == list(combinations(groups, 2))
    for row in expected:
        assert row['effect_type'] == 'cliffs_delta'
        if 'B' in (row['group_a'], row['group_b']):
            assert row['test_used'] == 'insufficient_n'
            assert row['effect_size'] is row['effect_size_ci'] is None
        else:
            assert row['test_used'] == 'Mann-Whitney U' and row['effect_size_ci'] is not None

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', backend)
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', backend)
    actual = comparison_stats.compute_metric_pairwise_stats('Width', groups, config=workflow.CONFIG)
    for row, reference in zip(actual, expected, strict=True):
        for key in ('group_a', 'group_b', 'test_used', 'effect_type', 'significant'):
            assert row.get(key) == reference.get(key), key
        # Rust and NumPy interpolate bootstrap percentiles with different lerp
        # formulas, so native effect values can differ in the last digit.
        for key in ('effect_size', 'effect_size_ci'):
            if reference.get(key) is None or backend == 'python':
                assert row.get(key) == reference.get(key), key
            else:
                assert row.get(key) == pytest.approx(reference[key], rel=1e-12, abs=1e-12), key
        # Tied Mann-Whitney uses statrs in Rust and SciPy in Python. Use the
        # crate's tied-sample tolerance only for native p-values.
        for key in ('p_value', 'adjusted_p_value'):
            if reference[key] is None or backend == 'python':
                assert row[key] == reference[key], key
            else:
                assert row[key] == pytest.approx(reference[key], rel=0, abs=1e-10), key


@pytest.mark.parametrize('consumer', ['html', 'sheet', 'diagnostics', 'payload'])
def test_blocked_distribution_tests_explain_the_missing_results(tmp_path, consumer):
    rows = workflow._rows('Depth', {workflow.A: [1, 2], workflow.B: [1, 3]})
    rows[0]['NOMINAL'] = 1
    payload = workflow._result(rows)
    metric, = payload['metric_rows']
    assert not metric['pairwise_allowed'] and metric['spec_status'] == 'NOM_MISMATCH'
    assert metric['distribution_difference'] is None and metric['distribution_pairwise_rows'] == []
    coverage, = payload['diagnostics']['metric_diagnostics_rows']
    html, sheet, diagnostics = workflow._outputs(payload, tmp_path)
    if consumer == 'html':
        visible = html
    elif consumer == 'payload':
        visible = coverage['comment']
    else:
        output = sheet if consumer == 'sheet' else diagnostics
        visible = '\n'.join(str(cell) for row in output for cell in row if cell)
    assert 'Distribution tests skipped because pairwise comparisons are disabled' in visible
    assert 'nominal' in visible.lower() and 'pairwise' in visible.lower()


def test_distribution_reasons_distinguish_disabled_diagnostics_from_an_empty_family(monkeypatch):
    rows = workflow._rows('Depth', {workflow.A: [1, 2], workflow.B: [1, 3]})
    disabled, = workflow._result(rows, distribution_diagnostics=False)['metric_rows']
    assert disabled['pairwise_rows'] and 'turned off' in disabled['distribution_skip_reason']

    def no_eligible_pairs(*args, **kwargs):
        return {**analyze_group_metric(*args, **kwargs), 'pairwise_rows': []}

    monkeypatch.setattr(group_analysis_service, 'analyze_group_metric', no_eligible_pairs)
    empty, = workflow._result(rows)['metric_rows']
    assert empty['pairwise_allowed'] and not empty['pairwise_rows']
    assert empty['distribution_difference'] is None and empty['distribution_pairwise_rows'] == []
    assert 'no group pairs were eligible' in empty['distribution_skip_reason']


def test_distribution_holm_uses_only_the_two_accepted_pairs(monkeypatch):
    def two_pairs(*args, **kwargs):
        package = analyze_group_metric(*args, **kwargs)
        return {**package, 'pairwise_rows': package['pairwise_rows'][:2]}

    monkeypatch.setattr(group_analysis_service, 'analyze_group_metric', two_pairs)
    rows = workflow._rows('Depth', {workflow.A: range(6), workflow.B: range(8, 14), workflow.C: range(3, 9)})
    metric, = workflow._result(rows)['metric_rows']
    first, second = sorted(metric['distribution_pairwise_rows'], key=lambda row: row['raw p-value'])
    assert 0 < first['raw p-value'] * 2 < second['raw p-value'] < 1
    assert first['adjusted p-value'] == pytest.approx(first['raw p-value'] * 2)
    assert second['adjusted p-value'] == pytest.approx(second['raw p-value'])
    assert metric['distribution_difference'] and not metric['distribution_skip_reason']


def test_forty_manual_groups_report_the_complete_pair_family(tmp_path):
    groups = {f'g{i:02}': [i, i + 1] for i in range(40)}
    prepared = workflow._prepared(workflow._rows('Width', groups))
    # Broad regression bounds for this synthetic light export, including shape tests.
    already_tracing = tracemalloc.is_tracing()
    if not already_tracing:
        tracemalloc.start()
    _, initial_peak = tracemalloc.get_traced_memory()
    try:
        started = perf_counter()
        result = reports.run_report_group_analysis(prepared)
        elapsed = perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if not already_tracing:
            tracemalloc.stop()
    assert result.payload['status'] == 'ready' and not result.warnings
    metric, = result.payload['metric_rows']
    coverage, = result.payload['diagnostics']['metric_diagnostics_rows']
    assert (coverage['groups'], coverage['pairwise_comparisons']) == (40, 780)
    pairs = list(combinations(groups, 2))
    assert [(r['group_a'], r['group_b']) for r in metric['pairwise_rows']] == pairs
    assert [(r['Group A'], r['Group B']) for r in metric['distribution_pairwise_rows']] == pairs
    assert elapsed < 60
    assert peak - initial_peak < 128 * 1024**2
    html, _, diagnostics = workflow._outputs(result.payload, tmp_path)
    assert len(workflow._html_rows(html, 'Pairwise comparisons')) == 780
    saved, = workflow._sheet_rows(diagnostics, 'Metric coverage', 1)
    assert (saved[0], saved[1], saved[3]) == ('Width', 40, 780)
