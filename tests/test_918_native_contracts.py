"""Cross-check real extension entry points against pinned Python references."""

import json
import os
import sys
from importlib.machinery import ExtensionFileLoader
from pathlib import Path
from types import BuiltinFunctionType

import numpy as np
import pytest
import yaml
from scipy.stats import norm

from metroliza.analytics.comparison_stats import ComparisonStatsConfig, compute_metric_pairwise_stats
from metroliza.charts import chart_renderer, native_chart_compositor
from metroliza.native_bridges import cmm_native_parser as cmm
from metroliza.native_bridges import distribution_fit_candidate_native as fit
from metroliza.native_bridges import group_stats_native as group


def _compiled(function, name):
    if function is None:
        if os.environ.get("METROLIZA_REQUIRE_NATIVE_PARITY") == "1":
            pytest.fail(f"Compiled {name} required for native parity")
        pytest.skip(f"Optional {name} is absent")
    assert isinstance(function, BuiltinFunctionType)
    module = function.__self__
    assert isinstance(module.__spec__.loader, ExtensionFileLoader)
    assert module.__name__ in {name, f"{name}.{name}"}
    assert getattr(module, function.__name__) is function
    return function


def _error(call):
    with pytest.raises(Exception) as caught:
        call()
    return type(caught.value), caught.value.args


def test_native_ci_includes_fixture_and_error_parity():
    workflow = yaml.load(Path(".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)
    step, = [s for s in workflow["jobs"]["native-artifacts"]["steps"]
             if s.get("env", {}).get("METROLIZA_REQUIRE_NATIVE_PARITY") == "1"]
    for path in ("tests/test_cmm_parser_parity.py", f"tests/{Path(__file__).name}"):
        assert path in step["run"].split()


@pytest.mark.parametrize("iterations", [sys.maxsize + 1, 2**64, np.uint64(2**63)])
def test_unrepresentable_iterations_fail_before_dispatch(monkeypatch, iterations):
    config = ComparisonStatsConfig(include_effect_size_ci=True, ci_bootstrap_iterations=iterations)
    for mode in ("python", "native"):
        monkeypatch.setenv("METROLIZA_COMPARISON_STATS_CI_BACKEND", mode)
        # One group supplies no eligible pairs, so even the old code cannot allocate a huge sample.
        with pytest.raises(ValueError, match="ci_bootstrap_iterations"):
            compute_metric_pairwise_stats("metric", {"A": [1., 2., 3.]}, config=config)


def test_group_coercion_success_and_conversion_failure(monkeypatch):
    _compiled(group._native_coerce_sequence_to_float64, "_metroliza_group_stats_native")
    values = [None, "bad", "2.5", b"3.25", -0.0, np.nan, 7]
    results, errors = [], []
    for mode in ("python", "native"):
        monkeypatch.setenv("METROLIZA_GROUP_STATS_BACKEND", mode)
        assert group._runtime_backend_choice() == mode
        result = group.coerce_sequence_to_float64(values)
        assert result.flags.c_contiguous and result.dtype == np.float64 and np.signbit(result[4])
        results.append(result)
        errors.append(_error(lambda: group.coerce_sequence_to_float64([1, 10**400])))
    np.testing.assert_array_equal(results[0], results[1])
    assert errors[0] == errors[1] and errors[0][0] is OverflowError


def test_distribution_batch_preserves_fit_and_failure_reasons():
    _compiled(fit._native_compute_candidate_fit_params_batch, "_metroliza_distribution_fit_native")
    request = fit.build_batch_fit_input(
        distributions=["norm", "unsupported", "norm"],
        sample_values_batch=[[1., 2., 4., 5.], [1., 3.], [1., np.inf]],
        force_loc_zero_batch=[False] * 3,
    )
    raw = fit.compute_candidate_fit_batch_native(request)
    assert raw.error_flags[0] == fit.ERROR_NONE
    assert raw.fitted_params_batch[0] is not None
    reference, native = [
        fit.compute_candidate_fit_batch(request, mode=mode, fitters_by_distribution={"norm": norm.fit})
        for mode in ("python", "native")
    ]
    assert reference.error_flags == (fit.ERROR_NONE, fit.ERROR_UNSUPPORTED_DISTRIBUTION, fit.ERROR_FIT_FAILURE)
    assert native.error_flags == reference.error_flags
    np.testing.assert_array_equal(native.fitted_params_batch[0], raw.fitted_params_batch[0])
    assert native.fitted_params_batch[1:] == reference.fitted_params_batch[1:] == (None, None)
    np.testing.assert_allclose(native.fitted_params_batch[0], reference.fitted_params_batch[0], rtol=1e-12)


@pytest.mark.parametrize("kind", ["histogram", "distribution", "iqr", "trend"])
def test_chart_compositor_success_and_error(kind):
    symbol = f"render_{kind}_png"
    reference = getattr(native_chart_compositor, symbol)
    native = _compiled(getattr(chart_renderer, f"_native_{symbol}"), "_metroliza_chart_native")
    values = [1., 2., 2.5, 3., 9.]
    payload = {"values": values, "series": [values], "labels": ["A"],
               "x_values": list(range(len(values))), "y_values": values}
    expected = reference(payload)
    assert expected.startswith(b"\x89PNG") and native(payload) == expected
    for invalid in ({}, {**payload, "canvas": {"dpi": "invalid"}}):
        assert _error(lambda: native(invalid)) == _error(lambda: reference(invalid))


@pytest.mark.parametrize("item", [None, 42, b"not a text line"])
def test_cmm_parser_success_and_malformed_line(monkeypatch, item):
    _compiled(cmm._native_parse_blocks, "_metroliza_cmm_native")
    valid = ["#FEATURE", "DIM", "X 10 0.2 -0.2 10.1 0.1 0", "#END"]
    results, errors = [], []
    for mode in ("python", "native"):
        monkeypatch.setenv("METROLIZA_CMM_PARSER_BACKEND", mode)
        result = cmm.parse_blocks_with_backend_and_telemetry(valid)
        assert result.backend == mode
        results.append(json.dumps(result.blocks))
        errors.append(_error(lambda: cmm.parse_blocks_with_backend([*valid, item])))
    assert results[0] == results[1]
    assert errors[0] == errors[1]


def test_normalized_rows_preserve_integer_and_float_types(monkeypatch):
    _compiled(cmm._native_normalize_measurement_rows, "_metroliza_cmm_native")
    blocks = [[["Feature"], [["TP", 10.0, 0.1, 0, 0.0, 10.01, 0.01, 0.0]]]]
    meta = dict(reference="R", fileloc="synthetic", filename="case.pdf", date="2026-01-01", sample_number="1")
    rows = []
    for mode in ("python", "native"):
        monkeypatch.setenv("METROLIZA_CMM_PERSIST_BACKEND", mode)
        assert cmm.resolve_cmm_normalization_backend() == mode
        rows.append(cmm.normalize_measurement_rows(blocks, **meta))
    assert json.dumps(rows[0]) == json.dumps(rows[1])


def test_distribution_error_and_metrics_after_native_rejection():
    from metroliza.analytics import distribution_fit_service as service

    _compiled(fit._native_compute_candidate_metrics, "_metroliza_distribution_fit_native")
    model = service._CandidateDistribution("norm", "Normal", norm, norm.fit)
    sample = np.array([0.3, 0.6, 0.8, 1.2, 1.4, 1.6])
    metrics = fit.compute_candidate_metrics_native(fit.build_kernel_input(
        sample_values=sample, distribution="norm", fitted_params=norm.fit(sample),
    ))
    assert metrics.error_flags == fit.ERROR_NONE and metrics.nll is not None
    results, errors = [], []
    for mode in ("python", "native"):
        assert fit.resolve_kernel_mode(mode) == mode
        results.append(service._fit_candidate(model, sample, kernel_mode=mode))
        with np.errstate(divide="ignore", invalid="ignore"):
            errors.append(_error(lambda: service._fit_candidate(model, np.ones(5), kernel_mode=mode)))
    assert results[1]["metrics"]["nll"] == metrics.nll
    assert results[0]["metrics"] == pytest.approx(results[1]["metrics"], rel=1e-10)
    for field in ("ad_statistic", "ks_statistic"):
        assert results[0]["gof"][field] == pytest.approx(results[1]["gof"][field], abs=1e-9)
    assert errors[0] == errors[1] == (ValueError, ("logpdf returned invalid values",))


def test_crossing_samples_compare_actual_results_before_acceptance():
    from scripts import benchmark_native_crossing as bench

    expected = [([["x"]], [[0]])]
    args = (["#synthetic"],)
    sample = bench.trial(lambda lines: expected, lambda args: (expected, 1, 2, 3), args, expected, "cmm", 1, False)
    assert sample[:3] == [1, 2, 3]
    assert sample[3] > 0 and sample[4] > 0
    drift = [([["x"]], [[0.0]])]
    with pytest.raises(AssertionError):
        bench.trial(lambda lines: drift, lambda args: (expected, 1, 2, 3), args, expected, "cmm", 1, True)
    with pytest.raises(AssertionError):
        bench.trial(lambda lines: expected, lambda args: (drift, 1, 2, 3), args, expected, "cmm", 1, False)


def test_crossing_uses_matched_trial_ratios_and_separate_wall_times():
    from scripts import benchmark_native_crossing as bench

    samples = [[1, 20, 2, 60, 33], [2, 40, 4, 60, 52], [10, 10, 10, 80, 31]]
    assert bench.summarize(samples) == {
        "median_ns": [2, 20, 4, 60, 33],
        "median_conversion_percent": 10.0,
    }


def test_cmm_fixture_suite_requires_native_when_requested(monkeypatch):
    from tests import test_cmm_parser_parity as parity

    monkeypatch.setenv("METROLIZA_REQUIRE_NATIVE_PARITY", "1")
    monkeypatch.setattr(cmm, "_native_parse_blocks", None)
    with pytest.raises(pytest.fail.Exception, match="required"):
        try:
            parity.test_native_parser_parity_with_python_backend({"raw_lines": []})
        except pytest.skip.Exception:
            raise AssertionError("Native fixture suite silently skipped")


@pytest.mark.parametrize("bins", [20, 1000])
def test_histogram_keeps_positive_bins_smaller_than_one_pixel(bins):
    payload = {"values": [0.0] * 15000 + [1.0], "bin_count": bins,
               "canvas": {"width_px": 960, "height_px": 540}}
    expected = native_chart_compositor.render_histogram_png(payload)
    assert expected.startswith(b"\x89PNG")
    native = _compiled(chart_renderer._native_render_histogram_png, "_metroliza_chart_native")
    assert native(payload) == expected
