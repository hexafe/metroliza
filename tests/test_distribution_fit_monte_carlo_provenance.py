import json
from unittest import mock

import numpy as np
import pytest

from metroliza.analytics import distribution_fit_service as service
from metroliza.native_bridges import distribution_fit_native as native_bridge


MEASUREMENTS = [-1.4, -0.9, -0.7, -0.6, -0.3, -0.1, 0.1, 0.2, 0.5, 0.8, 1.0, 1.3]


@pytest.fixture
def python_fit(monkeypatch):
    monkeypatch.setattr(service, 'estimate_ad_pvalue_monte_carlo_native', lambda **kwargs: None)
    monkeypatch.setattr(service, 'compute_ad_ks_statistics_native', lambda **kwargs: None)

    def fit(measurements=MEASUREMENTS, **options):
        return service.fit_measurement_distribution(measurements, candidate_kernel_mode='python', **options)

    return fit


def test_fit_and_monte_carlo_caches_already_separate_explicit_seeds(python_fit):
    cache = {}
    options = dict(monte_carlo_gof_samples=20, memoization_cache=cache)
    with mock.patch.object(
        service, '_estimate_ad_pvalue_monte_carlo', side_effect=lambda **kwargs: kwargs['random_seed'] / 100,
    ) as estimate:
        first = python_fit(monte_carlo_seed=17, **options)
        estimate.assert_called()
        estimate.reset_mock()

        same_fit = python_fit(monte_carlo_seed=17, **options)
        same_bootstrap = python_fit(monte_carlo_seed=17, point_count=32, **options)
        estimate.assert_not_called()
        assert first['gof_metrics']['ad_pvalue'] == same_fit['gof_metrics']['ad_pvalue'] == 0.17
        assert same_bootstrap['gof_metrics']['ad_pvalue'] == 0.17
        assert len(same_bootstrap['selected_model_pdf']['x']) == 32

        different_seed = python_fit(monte_carlo_seed=23, **options)
        estimate.assert_called()
        assert all(call.kwargs['random_seed'] == 23 for call in estimate.call_args_list)
        assert different_seed['gof_metrics']['ad_pvalue'] == 0.23


def test_python_seeded_fit_records_effective_configuration_and_repeats_exactly(python_fit):
    options = dict(monte_carlo_gof_samples=np.int64(40), monte_carlo_seed=np.int64(17), gof_max_sample_size=8)
    first = python_fit(**options)
    repeat = python_fit(**options)

    assert first['status'] == 'ok'
    assert first['gof_metrics']['ad_pvalue'] is not None
    metadata = first['monte_carlo']
    assert json.loads(json.dumps(metadata, allow_nan=False)) == metadata == {
        'seed': 17,
        'iterations': 40,
        'sample_policy': 'subsampled',
        'status': 'ran',
        'reason': None,
    }
    np.testing.assert_equal(first, repeat)


def test_generated_seed_replays_and_survives_fit_cache_hits(python_fit):
    cache = {}
    first = python_fit(monte_carlo_gof_samples=40, memoization_cache=cache)
    metadata = first['monte_carlo'].copy()
    assert type(metadata['seed']) is int
    assert 0 <= metadata['seed'] < 2**64
    first['monte_carlo']['seed'] = -1

    with mock.patch.object(service, '_fit_candidate', side_effect=AssertionError('unexpected refit')) as fit_candidate:
        cached = python_fit(monte_carlo_gof_samples=40, memoization_cache=cache)
    fit_candidate.assert_not_called()
    assert cached['monte_carlo'] == metadata
    cached['monte_carlo']['seed'] = -2
    assert python_fit(monte_carlo_gof_samples=40, memoization_cache=cache)['monte_carlo'] == metadata

    replay = python_fit(monte_carlo_gof_samples=40, monte_carlo_seed=metadata['seed'])
    first['monte_carlo'] = metadata
    np.testing.assert_equal(first, replay)


@pytest.mark.parametrize(
    ('measurements', 'iterations', 'reason'),
    [
        (MEASUREMENTS, 0, 'disabled'),
        ([1.0, 2.0], 40, 'insufficient_measurements'),
        ([1.0, 1.0, 1.0], 40, 'constant_measurements'),
    ],
)
def test_skipped_monte_carlo_records_reason(python_fit, measurements, iterations, reason):
    with mock.patch.object(service, '_estimate_ad_pvalue_monte_carlo') as estimate:
        result = python_fit(measurements, monte_carlo_gof_samples=iterations, monte_carlo_seed=17)
    estimate.assert_not_called()
    assert result['monte_carlo'] == {
        'seed': None,
        'iterations': 0,
        'sample_policy': None,
        'status': 'skipped',
        'reason': reason,
    }


def test_monte_carlo_skipped_when_no_candidate_can_be_fitted(python_fit, monkeypatch):
    def fail_fit(*args, **kwargs):
        raise ValueError('synthetic candidate failure')

    monkeypatch.setattr(service, '_fit_candidate', fail_fit)
    result = python_fit(monte_carlo_gof_samples=40, monte_carlo_seed=17)

    assert result['status'] == 'failed'
    assert result['monte_carlo']['status'] == 'skipped'
    assert result['monte_carlo']['reason'] == 'no_fitted_candidates'


@pytest.mark.skipif(
    not native_bridge.native_monte_carlo_backend_available(),
    reason='native distribution-fit Monte Carlo kernel is unavailable',
)
def test_native_fit_repeats_with_recorded_seed():
    options = dict(monte_carlo_gof_samples=500, monte_carlo_seed=77, candidate_kernel_mode='python')
    kernel = native_bridge._native_estimate_ad_pvalue_monte_carlo
    with mock.patch.object(native_bridge, '_native_estimate_ad_pvalue_monte_carlo', wraps=kernel) as native:
        first = service.fit_measurement_distribution(MEASUREMENTS, **options)
        native.assert_called()
        native.reset_mock()
        repeat = service.fit_measurement_distribution(MEASUREMENTS, **options)
        native.assert_called()

    assert first['monte_carlo'] == repeat['monte_carlo']
    assert first['monte_carlo']['seed'] == 77
    assert first['selected_model'] == repeat['selected_model']
    for left, right in zip(first['ranking_metrics'], repeat['ranking_metrics'], strict=True):
        assert left['model'] == right['model']
        assert abs(left['ad_pvalue'] - right['ad_pvalue']) < 0.03
