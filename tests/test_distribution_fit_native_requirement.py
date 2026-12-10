import runpy
import unittest
from pathlib import Path
from unittest import mock

from metroliza.native_bridges import distribution_fit_candidate_native as candidate_native_bridge


def test_required_native_fit_fails_instead_of_skipping_when_backend_is_missing():
    parity_suite_path = Path(__file__).with_name('test_distribution_fit_native_parity.py')
    with mock.patch.dict('os.environ', {'METROLIZA_REQUIRE_NATIVE_FIT': '1'}), mock.patch.object(
        candidate_native_bridge, '_native_compute_candidate_fit_params_batch', None
    ):
        parity_suite = runpy.run_path(str(parity_suite_path))
        test = parity_suite['TestDistributionFitNativeParity'](
            'test_native_fit_batch_supports_foldnorm_and_johnsonsu_candidates'
        )
        result = test.run(unittest.TestResult())

    assert not result.skipped, result.skipped
    assert not result.errors, result.errors
    assert len(result.failures) == 1
    assert 'METROLIZA_REQUIRE_NATIVE_FIT' in result.failures[0][1]
