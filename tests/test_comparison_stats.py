import math
import importlib
import json
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import mannwhitneyu

from metroliza.native_bridges import comparison_stats_native
from metroliza.analytics.comparison_stats import (
    ComparisonStatsConfig,
    _adjust_pvalues,
    _bootstrap_effect_percentile_ci,
    _cliffs_delta,
    compute_metric_pairwise_stats,
)

PAIRWISE_FIXTURE_PATH = Path('tests/fixtures/comparison_stats/pairwise_edge_cases.json')


def _load_pairwise_edge_fixtures():
    return json.loads(PAIRWISE_FIXTURE_PATH.read_text())


def _is_monotone_non_decreasing(values):
    return all(left <= right for left, right in zip(values, values[1:]))


def test_holm_correction_monotonicity_in_sorted_order():
    raw = [0.03, 0.001, 0.02, 0.04]
    adjusted = _adjust_pvalues(raw, 'holm')

    by_raw = sorted(zip(raw, adjusted), key=lambda item: item[0])
    sorted_adjusted = [item[1] for item in by_raw]
    assert _is_monotone_non_decreasing(sorted_adjusted)


def test_bh_correction_monotonicity_in_sorted_order():
    raw = [0.03, 0.001, 0.02, 0.04]
    adjusted = _adjust_pvalues(raw, 'bh')

    by_raw = sorted(zip(raw, adjusted), key=lambda item: item[0])
    sorted_adjusted = [item[1] for item in by_raw]
    assert _is_monotone_non_decreasing(sorted_adjusted)


def test_effect_size_for_two_group_parametric_fixture_matches_cohen_d():
    grouped_values = {
        'A': [1.0, 2.0, 3.0],
        'B': [4.0, 5.0, 6.0],
    }

    rows = compute_metric_pairwise_stats('metric_x', grouped_values)

    assert len(rows) == 1
    row = rows[0]
    assert row['test_used'] in {'Student t-test', 'Welch t-test'}
    assert math.isclose(row['effect_size'], -3.0, rel_tol=1e-9)


def test_effect_size_for_two_group_non_parametric_fixture_matches_cliffs_delta():
    grouped_values = {
        'A': [0.0, 0.0, 0.0, 10.0, 10.0],
        'B': [1.0, 1.0, 1.0, 11.0, 11.0],
    }

    rows = compute_metric_pairwise_stats('metric_y', grouped_values)

    assert len(rows) == 1
    row = rows[0]
    assert row['test_used'] == 'Mann-Whitney U'
    assert math.isclose(row['effect_size'], -0.52, rel_tol=1e-9)


def test_multi_group_rows_include_distinct_pairwise_and_omnibus_effect_sizes():
    grouped_values = {
        'A': [0.0, 0.1, -0.1, 0.05, -0.05],
        'B': [0.4, 0.5, 0.45, 0.55, 0.5],
        'C': [2.0, 2.1, 1.9, 2.05, 1.95],
    }

    rows = compute_metric_pairwise_stats(
        'metric_z',
        grouped_values,
        config=ComparisonStatsConfig(correction_method='bh', include_effect_size_ci=True, ci_bootstrap_iterations=200),
    )

    assert len(rows) == 3
    pairwise_effects = {}
    omnibus_effects = set()
    for row in rows:
        assert set([
            'group_a',
            'group_b',
            'test_used',
            'pairwise_test_name',
            'p_value',
            'adjusted_p_value',
            'effect_size',
            'effect_type',
            'pairwise_effect_type',
            'omnibus_effect_size',
            'omnibus_effect_type',
            'effect_types',
            'significant',
            'normality_check_used',
            'variance_test_used',
            'omnibus_test_used',
            'omnibus_test_name',
            'post_hoc_strategy',
            'correction_policy',
            'assumption_outcomes',
            'selection_detail',
        ]).issubset(row.keys())
        assert row['normality_check_used'] == 'Shapiro-Wilk'
        assert row['post_hoc_strategy'] in {
            'pairwise t-tests + Benjamini-Hochberg',
            'pairwise Welch t-tests + Benjamini-Hochberg',
            'pairwise Mann-Whitney + Benjamini-Hochberg',
        }
        assert row['correction_method'] == 'Benjamini-Hochberg'
        assert row['correction_policy'] == 'Exploratory false-discovery-rate control (Benjamini-Hochberg/FDR)'
        assert row['effect_type'] in {'cohen_d', 'cliffs_delta'}
        assert row['pairwise_effect_type'] == row['effect_type']
        assert row['effect_size'] is not None
        assert row['effect_size_ci'] is not None
        assert row['omnibus_effect_size'] is not None
        assert row['omnibus_effect_type'] in {'eta_squared', 'omega_squared', 'cliffs_delta'}
        assert row['effect_types']['pairwise'] == row['pairwise_effect_type']
        assert row['effect_types']['omnibus'] == row['omnibus_effect_type']
        assert row['omnibus_effect_size_ci'] is not None
        assert row['pairwise_test_name'] == row['test_used']
        assert row['omnibus_test_name'] == row['omnibus_test_used']
        assert row['selection_detail']
        assert row['assumption_outcomes']['selection_mode'] in {
            'parametric_equal_variance',
            'parametric_unequal_variance',
            'non_parametric',
        }
        pairwise_effects[(row['group_a'], row['group_b'])] = row['effect_size']
        omnibus_effects.add(row['omnibus_effect_size'])

    assert len(omnibus_effects) == 1
    assert not math.isclose(pairwise_effects[('A', 'B')], pairwise_effects[('A', 'C')], rel_tol=1e-9)
    assert not math.isclose(pairwise_effects[('A', 'B')], pairwise_effects[('B', 'C')], rel_tol=1e-9)
    assert not math.isclose(pairwise_effects[('A', 'B')], next(iter(omnibus_effects)), rel_tol=1e-9)




def test_multi_group_parametric_fixture_uses_pair_specific_effects_and_shared_strategy():
    grouped_values = {
        'A': [0.0, 0.1, -0.1, 0.0, 0.05],
        'B': [0.2, 0.3, 0.25, 0.35, 0.3],
        'C': [1.4, 1.5, 1.45, 1.55, 1.6],
    }

    rows = compute_metric_pairwise_stats('metric_pair_specific', grouped_values)

    assert len(rows) == 3
    assert {row['post_hoc_strategy'] for row in rows} == {'pairwise t-tests + Holm'}
    pair_effects = {(row['group_a'], row['group_b']): row['effect_size'] for row in rows}

    assert pair_effects[('A', 'B')] != pair_effects[('A', 'C')]
    assert pair_effects[('A', 'B')] != pair_effects[('B', 'C')]
    assert pair_effects[('A', 'C')] != pair_effects[('B', 'C')]
    assert all(row['pairwise_effect_type'] == 'cohen_d' for row in rows)
    assert all(row['omnibus_effect_type'] == 'eta_squared' for row in rows)

def test_pairwise_rows_include_holm_adjustment_for_all_pairs():
    grouped_values = {
        'A': [1.0, 1.1, 1.2, 1.3, 1.4],
        'B': [1.0, 1.05, 1.1, 1.2, 1.25],
        'C': [2.0, 2.1, 2.2, 2.1, 2.0],
    }

    rows = compute_metric_pairwise_stats('metric_holm', grouped_values)

    assert len(rows) == 3
    assert all(row['adjusted_p_value'] is not None for row in rows)
    assert all(row['adjusted_p_value'] >= row['p_value'] for row in rows if row['p_value'] is not None)


def test_pairwise_stats_handles_unequal_group_sizes_and_sets_sample_specific_test():
    grouped_values = {
        'A': [1.0, 1.2, 1.1, 1.3, 1.4, 1.5],
        'B': [2.0, 2.2, 2.1],
    }

    rows = compute_metric_pairwise_stats('metric_unequal_n', grouped_values)

    assert len(rows) == 1
    assert rows[0]['group_a'] == 'A'
    assert rows[0]['group_b'] == 'B'
    assert rows[0]['test_used'] in {'Student t-test', 'Welch t-test', 'Mann-Whitney U'}


def test_pairwise_rows_include_method_traceability_for_non_parametric_path():
    grouped_values = {
        'A': [0.0, 0.0, 0.0, 10.0, 10.0],
        'B': [1.0, 1.0, 1.0, 11.0, 11.0],
    }

    rows = compute_metric_pairwise_stats('metric_trace', grouped_values)

    assert len(rows) == 1
    row = rows[0]
    assert row['normality_check_used'] == 'Shapiro-Wilk'
    assert row['variance_test_used'] in {'Levene', 'Brown-Forsythe'}
    assert row['omnibus_test_used'] == 'Mann-Whitney U'
    assert row['omnibus_test_name'] == 'Mann-Whitney U'
    assert row['post_hoc_strategy'] == 'pairwise Mann-Whitney + Holm'
    assert row['correction_method'] == 'Holm'
    assert row['correction_policy'] == 'Strict family-wise error control (Holm)'
    assert row['assumption_outcomes']['normality'] == 'failed'


def _legacy_cliffs_delta(sample_a, sample_b):
    greater = 0
    lesser = 0
    for left in sample_a:
        greater += int(np.sum(left > sample_b))
        lesser += int(np.sum(left < sample_b))
    return float((greater - lesser) / (sample_a.size * sample_b.size))


def test_cliffs_delta_rank_based_path_matches_legacy_loop_with_ties():
    rng = np.random.default_rng(1234)
    sample_a = rng.integers(-3, 4, size=257).astype(float)
    sample_b = rng.integers(-3, 4, size=211).astype(float)

    effect_size = _cliffs_delta(sample_a, sample_b)
    legacy_effect_size = _legacy_cliffs_delta(sample_a, sample_b)

    assert effect_size is not None
    assert math.isclose(effect_size, legacy_effect_size, rel_tol=1e-12, abs_tol=1e-12)


def test_pairwise_edge_fixtures_documented_expectations_hold():
    for fixture in _load_pairwise_edge_fixtures():
        if fixture['kind'] == 'cliffs_delta':
            effect_size = _cliffs_delta(
                np.asarray(fixture['sample_a'], dtype=float),
                np.asarray(fixture['sample_b'], dtype=float),
            )
            assert effect_size is not None, fixture['rationale']
            assert math.isclose(effect_size, fixture['expected'], abs_tol=fixture['abs_tol']), fixture['rationale']
            continue

        rows = compute_metric_pairwise_stats(fixture['metric'], fixture['grouped_values'])
        assert len(rows) == 1, fixture['rationale']
        row = rows[0]
        assert row['test_used'] == fixture['expected_test_used'], fixture['rationale']
        assert row['effect_size'] is not None, fixture['rationale']
        assert math.isclose(
            row['effect_size'],
            fixture['expected_effect_size'],
            abs_tol=fixture['effect_abs_tol'],
        ), fixture['rationale']


def test_effect_size_ci_is_deterministic_with_seeded_sampling(monkeypatch):
    grouped_values = {
        'A': [0.0, 0.1, -0.1, 0.0, 0.05],
        'B': [0.2, 0.3, 0.25, 0.35, 0.3],
        'C': [1.4, 1.5, 1.45, 1.55, 1.6],
    }
    config = ComparisonStatsConfig(include_effect_size_ci=True, ci_bootstrap_iterations=150)
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    module = importlib.reload(comparison_stats_native)

    rows_first = compute_metric_pairwise_stats('metric_seeded_ci', grouped_values, config=config)
    rows_second = compute_metric_pairwise_stats('metric_seeded_ci', grouped_values, config=config)

    assert module.native_backend_available() in {True, False}
    ci_first = {(row['group_a'], row['group_b']): row['effect_size_ci'] for row in rows_first}
    ci_second = {(row['group_a'], row['group_b']): row['effect_size_ci'] for row in rows_second}
    assert ci_first == ci_second


def test_native_and_python_bootstrap_ci_are_nearly_equal(monkeypatch):
    if not comparison_stats_native.native_backend_available():
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
        importlib.reload(comparison_stats_native)
        return

    rng = np.random.default_rng(2026)
    groups_pairwise = [rng.normal(0.0, 1.0, size=64), rng.normal(0.3, 1.1, size=59)]
    groups_multi = [
        rng.normal(0.0, 1.0, size=55),
        rng.normal(0.4, 1.0, size=61),
        rng.normal(0.8, 0.9, size=57),
    ]

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    importlib.reload(comparison_stats_native)
    pairwise_python = _bootstrap_effect_percentile_ci(
        effect_kernel='cohen_d',
        groups=groups_pairwise,
        level=0.95,
        iterations=400,
    )
    multi_python = _bootstrap_effect_percentile_ci(
        effect_kernel='eta_squared',
        groups=groups_multi,
        level=0.95,
        iterations=400,
    )

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    importlib.reload(comparison_stats_native)
    pairwise_native = _bootstrap_effect_percentile_ci(
        effect_kernel='cohen_d',
        groups=groups_pairwise,
        level=0.95,
        iterations=400,
    )
    multi_native = _bootstrap_effect_percentile_ci(
        effect_kernel='eta_squared',
        groups=groups_multi,
        level=0.95,
        iterations=400,
    )

    assert pairwise_python is not None
    assert multi_python is not None
    assert pairwise_native is not None
    assert multi_native is not None
    assert math.isclose(pairwise_python[0], pairwise_native[0], rel_tol=3e-2, abs_tol=3e-2)
    assert math.isclose(pairwise_python[1], pairwise_native[1], rel_tol=3e-2, abs_tol=3e-2)
    assert math.isclose(multi_python[0], multi_native[0], rel_tol=3e-2, abs_tol=3e-2)
    assert math.isclose(multi_python[1], multi_native[1], rel_tol=3e-2, abs_tol=3e-2)


def test_pairwise_native_backend_selector_python_fallback(monkeypatch):
    grouped_values = {
        'A': [1.0, 2.0, 3.0, np.nan],
        'B': [2.0, 3.0, 4.0],
    }
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
    rows = compute_metric_pairwise_stats('metric_selector', grouped_values)
    assert len(rows) == 1
    assert rows[0]['pairwise_test_name'] in {'Student t-test', 'Welch t-test', 'Mann-Whitney U'}


def test_pairwise_native_and_python_parity_on_deterministic_edge_cases(monkeypatch):
    if not comparison_stats_native.native_backend_available():
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
        importlib.reload(comparison_stats_native)
        return

    datasets = {
        'small_n': {
            'A': [1.0, 1.1],
            'B': [1.2, 1.3],
            'C': [0.9, 1.0],
        },
        'ties': {
            'A': [1.0, 1.0, 2.0, 2.0, 3.0],
            'B': [1.0, 2.0, 2.0, 3.0, 3.0],
            'C': [1.0, 1.0, 1.0, 2.0, 2.0],
        },
        'nan_heavy': {
            'A': [np.nan, np.nan, 2.0, 2.1, 2.2],
            'B': [np.nan, 2.4, 2.5, np.nan, 2.6],
            'C': [2.8, np.nan, np.nan, 2.9, 3.0],
        },
        'all_constant_groups': {
            'A': [5.0, 5.0, 5.0, 5.0],
            'B': [5.0, 5.0, 5.0, 5.0],
            'C': [5.0, 5.0, 5.0, 5.0],
        },
    }

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    importlib.reload(comparison_stats_native)

    python_rows = {
        name: compute_metric_pairwise_stats(f'metric_{name}', grouped_values)
        for name, grouped_values in datasets.items()
    }

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'native')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    importlib.reload(comparison_stats_native)
    native_rows = {
        name: compute_metric_pairwise_stats(f'metric_{name}', grouped_values)
        for name, grouped_values in datasets.items()
    }

    for dataset_name in datasets:
        assert len(native_rows[dataset_name]) == len(python_rows[dataset_name])
        for py_row, native_row in zip(python_rows[dataset_name], native_rows[dataset_name]):
            assert set(py_row.keys()) == set(native_row.keys())
            for stable_key in ('group_a', 'group_b', 'test_used', 'pairwise_test_name', 'effect_type', 'pairwise_effect_type'):
                assert native_row[stable_key] == py_row[stable_key]
            for numeric_key in ('p_value', 'adjusted_p_value', 'effect_size'):
                py_value = py_row[numeric_key]
                native_value = native_row[numeric_key]
                if py_value is None or native_value is None:
                    assert py_value == native_value
                else:
                    assert math.isclose(native_value, py_value, rel_tol=2e-2, abs_tol=2e-2)
            assert native_row['significant'] == py_row['significant']


def test_pairwise_native_full_path_accepts_list_and_ndarray_grouped_values(monkeypatch):
    if not comparison_stats_native.native_backend_available():
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
        importlib.reload(comparison_stats_native)
        return

    grouped_values_list = {
        'A': [0.1, 0.2, 0.3, 0.4, 0.5],
        'B': [0.4, 0.5, 0.6, 0.7, 0.8],
        'C': [0.9, 1.0, 1.1, 1.2, 1.3],
    }
    grouped_values_ndarray = {
        label: np.asarray(values, dtype=np.float64)
        for label, values in grouped_values_list.items()
    }

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'native')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    importlib.reload(comparison_stats_native)

    config = ComparisonStatsConfig(include_effect_size_ci=True, ci_bootstrap_iterations=120, correction_method='holm')
    rows_from_lists = compute_metric_pairwise_stats('metric_native_list', grouped_values_list, config=config)
    rows_from_ndarrays = compute_metric_pairwise_stats('metric_native_ndarray', grouped_values_ndarray, config=config)

    assert len(rows_from_lists) == len(rows_from_ndarrays)
    for list_row, ndarray_row in zip(rows_from_lists, rows_from_ndarrays):
        assert list_row['group_a'] == ndarray_row['group_a']
        assert list_row['group_b'] == ndarray_row['group_b']
        for key in ('test_used', 'pairwise_test_name', 'effect_type', 'pairwise_effect_type', 'omnibus_effect_type'):
            assert list_row.get(key) == ndarray_row.get(key)
        for key in ('p_value', 'adjusted_p_value', 'effect_size'):
            list_value = list_row.get(key)
            ndarray_value = ndarray_row.get(key)
            if list_value is None or ndarray_value is None:
                assert list_value == ndarray_value
            else:
                assert math.isclose(list_value, ndarray_value, rel_tol=1e-12, abs_tol=1e-12)
        assert list_row.get('effect_size_ci') == ndarray_row.get('effect_size_ci')
        assert list_row.get('omnibus_effect_size_ci') == ndarray_row.get('omnibus_effect_size_ci')
        assert list_row['significant'] == ndarray_row['significant']


def test_comparison_native_wrapper_normalizes_list_and_ndarray_inputs_equivalently(monkeypatch):
    captured_bootstrap_groups = []
    captured_bootstrap_batch_groups = []
    captured_bootstrap_batch_pairs = []
    captured_pairwise_groups = []

    def _stub_bootstrap(effect_kernel, groups, level, iterations, seed):
        del effect_kernel, level, iterations, seed
        captured_bootstrap_groups.append(groups)
        return (0.1, 0.9)

    def _stub_pairwise(labels, groups, alpha, correction_method, non_parametric, equal_var):
        del labels, alpha, correction_method, non_parametric, equal_var
        captured_pairwise_groups.append(groups)
        return [{'group_a': 'A', 'group_b': 'B', 'p_value': 0.5, 'effect_size': 0.0, 'adjusted_p_value': 0.5, 'significant': False, 'test_used': 'Student t-test'}]

    def _stub_bootstrap_batch(effect_kernel, groups, pairs, level, iterations, seed):
        del effect_kernel, level, iterations, seed
        captured_bootstrap_batch_groups.append(groups)
        captured_bootstrap_batch_pairs.append(pairs)
        return [(0.2, 0.8) for _ in pairs]

    monkeypatch.setattr(comparison_stats_native, '_native_bootstrap_percentile_ci', _stub_bootstrap)
    monkeypatch.setattr(comparison_stats_native, '_native_bootstrap_percentile_ci_batch', _stub_bootstrap_batch)
    monkeypatch.setattr(comparison_stats_native, '_native_pairwise_stats', _stub_pairwise)
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'native')

    list_groups = [[1, 2, 3], [4, 5, 6]]
    ndarray_groups = [
        np.array([1, 2, 3], dtype=np.float64),
        np.array([4, 5, 6], dtype=np.float64),
    ]

    bootstrap_from_lists = comparison_stats_native.bootstrap_percentile_ci_native(
        effect_kernel='cohen_d',
        groups=list_groups,
        level=0.95,
        iterations=50,
        seed=7,
    )
    bootstrap_from_arrays = comparison_stats_native.bootstrap_percentile_ci_native(
        effect_kernel='cohen_d',
        groups=ndarray_groups,
        level=0.95,
        iterations=50,
        seed=7,
    )
    assert bootstrap_from_lists == bootstrap_from_arrays

    rows_from_lists = comparison_stats_native.pairwise_stats_native(
        labels=['A', 'B'],
        groups=list_groups,
        alpha=0.05,
        correction_method='holm',
        non_parametric=False,
        equal_var=True,
    )
    rows_from_arrays = comparison_stats_native.pairwise_stats_native(
        labels=['A', 'B'],
        groups=ndarray_groups,
        alpha=0.05,
        correction_method='holm',
        non_parametric=False,
        equal_var=True,
    )
    assert rows_from_lists == rows_from_arrays

    batch_from_lists = comparison_stats_native.bootstrap_percentile_ci_batch_native(
        effect_kernel='cohen_d',
        groups=list_groups,
        pairs=[(0, 1)],
        level=0.95,
        iterations=50,
        seed=7,
    )
    batch_from_arrays = comparison_stats_native.bootstrap_percentile_ci_batch_native(
        effect_kernel='cohen_d',
        groups=ndarray_groups,
        pairs=[(0, 1)],
        level=0.95,
        iterations=50,
        seed=7,
    )
    assert batch_from_lists == batch_from_arrays

    assert captured_bootstrap_groups[1][0] is ndarray_groups[0]
    assert captured_bootstrap_groups[1][1] is ndarray_groups[1]
    assert captured_pairwise_groups[1][0] is ndarray_groups[0]
    assert captured_pairwise_groups[1][1] is ndarray_groups[1]
    assert captured_bootstrap_batch_groups[1][0] is ndarray_groups[0]
    assert captured_bootstrap_batch_groups[1][1] is ndarray_groups[1]
    assert captured_bootstrap_batch_pairs[0] == [(0, 1)]
    assert captured_bootstrap_batch_pairs[1] == [(0, 1)]

    for call_groups in captured_bootstrap_groups + captured_bootstrap_batch_groups + captured_pairwise_groups:
        for group in call_groups:
            assert isinstance(group, np.ndarray)
            assert group.dtype == np.float64
            assert group.flags['C_CONTIGUOUS']


def test_pairwise_native_matches_python_for_small_untied_samples(monkeypatch):
    if not comparison_stats_native.native_backend_available():
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
        importlib.reload(comparison_stats_native)
        return

    groups = {
        'A': [1.0, 2.0],
        'B': [3.0, 4.0],
    }
    expected = float(mannwhitneyu(groups['A'], groups['B'], alternative='two-sided').pvalue)

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'native')
    importlib.reload(comparison_stats_native)
    native_rows = compute_metric_pairwise_stats('metric_native_exact_small_sample', groups)

    assert len(native_rows) == 1
    assert native_rows[0]['test_used'] == 'Mann-Whitney U'
    assert math.isclose(native_rows[0]['p_value'], expected, rel_tol=1e-12, abs_tol=1e-12)


def test_pairwise_effect_ci_batch_native_and_python_parity(monkeypatch):
    if not comparison_stats_native.native_backend_available():
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
        monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
        importlib.reload(comparison_stats_native)
        return

    grouped_values = {
        'A': [0.1, 0.2, 0.3, 0.0, -0.1, 0.25],
        'B': [0.4, 0.35, 0.5, 0.55, 0.6, 0.45],
        'C': [1.0, 1.1, 0.9, 1.2, 1.15, 1.05],
    }
    config = ComparisonStatsConfig(include_effect_size_ci=True, ci_bootstrap_iterations=300, correction_method='holm')

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'python')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    importlib.reload(comparison_stats_native)
    python_rows = compute_metric_pairwise_stats('metric_ci_parity', grouped_values, config=config)

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_BACKEND', 'native')
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    importlib.reload(comparison_stats_native)
    native_rows = compute_metric_pairwise_stats('metric_ci_parity', grouped_values, config=config)

    assert len(native_rows) == len(python_rows)
    for py_row, native_row in zip(python_rows, native_rows):
        assert native_row['group_a'] == py_row['group_a']
        assert native_row['group_b'] == py_row['group_b']
        assert native_row['significant'] == py_row['significant']
        py_ci = py_row.get('effect_size_ci')
        native_ci = native_row.get('effect_size_ci')
        assert (py_ci is None) == (native_ci is None)
        if py_ci is not None and native_ci is not None:
            assert math.isclose(native_ci[0], py_ci[0], rel_tol=3e-2, abs_tol=3e-2)
            assert math.isclose(native_ci[1], py_ci[1], rel_tol=3e-2, abs_tol=3e-2)


@pytest.mark.parametrize(('effect_kernel', 'scale', 'offset', 'iterations'), [
    ('cohen_d', 1.0, 0.0, 401),
    ('cliffs_delta', 1.0, 0.0, 401),
    ('eta_squared', 1e-12, 0.0, 401),
    ('omega_squared', 1e-12, 0.0, 401),
    ('cohen_d', 1.0, 1e15, 401),
    ('eta_squared', 1.0, 1e15, 401),
    ('omega_squared', 1.0, 1e15, 401),
    ('eta_squared', 1.0, 1e16, 1),
    ('omega_squared', 1.0, 1e16, 1),
])
def test_native_bootstrap_matches_reference_draw_order_and_reductions(monkeypatch, effect_kernel, scale, offset, iterations):
    if not comparison_stats_native.native_backend_available():
        pytest.skip('compiled comparison stats extension required')

    rng = np.random.default_rng(2026)
    group_count = 16 if iterations == 1 else 3
    groups = [
        rng.normal(loc=index / 3, size=(85, 97, 103)[index % 3]) * scale + offset
        for index in range(group_count)
    ]
    pairwise = effect_kernel in {'cohen_d', 'cliffs_delta'}
    if effect_kernel == 'cliffs_delta':
        groups = [np.round(group, 1) for group in groups]
    options = dict(effect_kernel=effect_kernel, level=0.93, iterations=iterations, seed=7)
    single_groups = groups[:2] if pairwise else groups
    pairs = [(2, 0), (0, 1), (2, 0)] if pairwise else []

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    expected = _bootstrap_effect_percentile_ci(groups=single_groups, **options)
    expected_batch = [_bootstrap_effect_percentile_ci(groups=[groups[a], groups[b]], **options) for a, b in pairs]
    assert expected is not None

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    actual = comparison_stats_native.bootstrap_percentile_ci_native(groups=single_groups, **options)
    assert actual == pytest.approx(expected, rel=1e-11, abs=1e-12)
    if pairwise:
        actual_batch = comparison_stats_native.bootstrap_percentile_ci_batch_native(groups=groups, pairs=pairs, **options)
        assert actual_batch is not None
        for actual_ci, expected_ci in zip(actual_batch, expected_batch, strict=True):
            assert expected_ci is not None
            assert actual_ci == pytest.approx(expected_ci, rel=1e-11, abs=1e-12)


@pytest.mark.parametrize(('effect_kernel', 'scale'), [
    ('cohen_d', 4e-163),
    ('eta_squared', 1e-162),
    ('omega_squared', 1e-162),
])
def test_native_bootstrap_matches_reference_for_subnormal_variance(monkeypatch, effect_kernel, scale):
    if not comparison_stats_native.native_backend_available():
        pytest.skip('compiled comparison stats extension required')

    groups = [np.array([0, 1, 2, 3, 5]) * scale, np.array([3, 3, 5, 4, 8, 12, 16]) * scale]
    options = dict(effect_kernel=effect_kernel, level=0.93, iterations=101, seed=7)

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    expected = _bootstrap_effect_percentile_ci(groups=groups, **options)
    assert expected is not None

    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'native')
    actual = comparison_stats_native.bootstrap_percentile_ci_native(groups=groups, **options)
    actual_batch = comparison_stats_native.bootstrap_percentile_ci_batch_native(groups=groups, pairs=[(0, 1)], **options)
    expected_ci = pytest.approx(expected, rel=1e-11, abs=1e-12)
    assert actual == expected_ci
    assert actual_batch == [expected_ci]


def test_bootstrap_ci_runs_for_group_count_and_iterations(monkeypatch):
    cases = [
        (2, 200),
        (3, 200),
        (4, 400),
    ]
    rng = np.random.default_rng(777)
    monkeypatch.setenv('METROLIZA_COMPARISON_STATS_CI_BACKEND', 'python')
    importlib.reload(comparison_stats_native)

    observed_cases = []
    for group_count, iterations in cases:
        groups = [rng.normal(loc=i * 0.25, scale=1.0, size=120).astype(float) for i in range(group_count)]
        kernel = 'cohen_d' if group_count == 2 else 'eta_squared'
        ci = _bootstrap_effect_percentile_ci(
            effect_kernel=kernel,
            groups=groups[:2] if kernel == 'cohen_d' else groups,
            level=0.95,
            iterations=iterations,
        )
        observed_cases.append((group_count, iterations))
        assert ci is not None

    assert observed_cases == cases
