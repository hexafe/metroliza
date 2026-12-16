"""Regression contracts for comparison and parser parity (#918)."""

import os
from pathlib import Path

import numpy as np
import pytest
import yaml

from metroliza.analytics.comparison_stats import ComparisonStatsConfig, compute_metric_pairwise_stats
from metroliza.native_bridges import comparison_stats_native as bridge
from scripts.benchmark_comparison_stats import _compiled_native_available

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {"B": [2.0, 3.0, 4.0, 5.0], "A": [1.0, 2.0, 3.0, 4.0]}


@pytest.fixture
def compiled_comparison():
    if not _compiled_native_available():
        if os.environ.get("METROLIZA_REQUIRE_NATIVE_PARITY") == "1":
            pytest.fail("Compiled comparison extension required for parity")
        assert not bridge.native_backend_available(), "Comparison bridge is not bound to a compiled extension"
        pytest.skip("Optional comparison extension is absent")


@pytest.mark.parametrize(
    ("level", "iterations", "message"),
    [
        (0.0, 10, "ci_level"),
        (1.0, 10, "ci_level"),
        (float("nan"), 10, "ci_level"),
        (float("inf"), 10, "ci_level"),
        (0.95, 0, "ci_bootstrap_iterations"),
        (0.95, -2, "ci_bootstrap_iterations"),
        (0.95, 1.5, "ci_bootstrap_iterations"),
        (0.95, True, "ci_bootstrap_iterations"),
    ],
)
def test_invalid_ci_settings_raise_the_same_error_before_backend_selection(monkeypatch, level, iterations, message):
    config = ComparisonStatsConfig(
        include_effect_size_ci=True, ci_level=level, ci_bootstrap_iterations=iterations,
    )
    errors = []
    for mode in ("python", "auto", "native"):
        monkeypatch.setenv("METROLIZA_COMPARISON_STATS_BACKEND", mode)
        monkeypatch.setenv("METROLIZA_COMPARISON_STATS_CI_BACKEND", mode)
        with pytest.raises(ValueError, match=message) as error:
            compute_metric_pairwise_stats("metric", GROUPS, config=config)
        errors.append(error.value.args)
    assert errors[0] == errors[1] == errors[2]


def test_disabled_intervals_ignore_unused_settings(monkeypatch):
    monkeypatch.setenv("METROLIZA_COMPARISON_STATS_CI_BACKEND", "native")
    config = ComparisonStatsConfig(include_effect_size_ci=False, ci_level=0.0, ci_bootstrap_iterations=0)
    rows = compute_metric_pairwise_stats("metric", GROUPS, config=config)
    assert len(rows) == 1
    assert "effect_size_ci" not in rows[0]


def test_empty_group_preserves_other_pair_intervals(compiled_comparison, monkeypatch):
    groups = {"B": GROUPS["B"], "missing": [np.nan], "A": GROUPS["A"]}
    config = ComparisonStatsConfig(include_effect_size_ci=True, ci_bootstrap_iterations=60)
    results = []
    for mode in ("python", "native"):
        monkeypatch.setenv("METROLIZA_COMPARISON_STATS_BACKEND", mode)
        monkeypatch.setenv("METROLIZA_COMPARISON_STATS_CI_BACKEND", mode)
        rows = compute_metric_pairwise_stats("metric", groups, config=config)
        assert [(row["group_a"], row["group_b"]) for row in rows] == [
            ("B", "missing"), ("B", "A"), ("missing", "A"),
        ]
        for row in (rows[0], rows[2]):
            assert row["effect_size"] is None
            assert "effect_size_ci" not in row
        assert "effect_size_ci" in rows[1], mode
        results.append(rows[1]["effect_size_ci"])
    assert results[1] == pytest.approx(results[0], abs=1e-12)


@pytest.mark.parametrize("kernel", ["cohen_d", "cliffs_delta"])
def test_native_batch_handles_empty_samples_per_pair(compiled_comparison, monkeypatch, kernel):
    monkeypatch.setenv("METROLIZA_COMPARISON_STATS_CI_BACKEND", "native")
    options = dict(effect_kernel=kernel, level=0.95, iterations=60, seed=42)
    left, right = GROUPS.values()
    expected = bridge.bootstrap_percentile_ci_native(groups=[left, right], **options)
    assert expected is not None
    actual = bridge.bootstrap_percentile_ci_batch_native(
        groups=[left, [], right], pairs=[(0, 1), (0, 2), (1, 2)], **options,
    )
    assert actual == [None, expected, None]


@pytest.mark.parametrize(("pair", "reason"), [((1, 1), "different"), ((1, 3), "out of range")])
def test_missing_group_cannot_mask_invalid_pair_indices(compiled_comparison, monkeypatch, pair, reason):
    monkeypatch.setenv("METROLIZA_COMPARISON_STATS_CI_BACKEND", "native")
    with pytest.raises(ValueError, match=reason):
        bridge.bootstrap_percentile_ci_batch_native(
            effect_kernel="cohen_d", groups=[GROUPS["B"], [], GROUPS["A"]],
            pairs=[(0, 2), pair], level=0.95, iterations=10, seed=42,
        )


def test_comparison_benchmark_preserves_pair_seed_offsets(compiled_comparison):
    from scripts import benchmark_comparison_stats as benchmark

    # Three groups exercise distinct seeds through both the observer and timed calls.
    assert benchmark.main([
        "--require-native", "--groups", "3", "--samples", "12",
        "--ci-iterations", "20", "--marshal-repeats", "2",
    ]) == 0


def test_native_job_requires_compiled_parity():
    workflow = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["native-artifacts"]
    matches = [
        step for step in job["steps"]
        if step.get("env", {}).get("METROLIZA_REQUIRE_NATIVE_PARITY") == "1"
    ]
    assert len(matches) == 1
    step = matches[0]
    assert "continue-on-error" not in job
    assert "if" not in step and "continue-on-error" not in step
    assert job["steps"].index(step) > next(
        index for index, value in enumerate(job["steps"]) if "pip install dist/native/" in value.get("run", "")
    )
    assert "tests/test_comparison_stats.py" in step["run"]
    assert f"tests/{Path(__file__).name}" in step["run"]


def test_pinned_parser_comparison_detects_missing_native_blocks(monkeypatch):
    from metroliza.native_bridges import cmm_native_parser as cmm
    from tests import test_cmm_parser_parity as parity

    monkeypatch.setenv("METROLIZA_CMM_PARSER_BACKEND", "auto")
    monkeypatch.setattr(cmm, "_native_parse_blocks", lambda lines: [])
    fixture = {"raw_lines": ["#FEATURE", "DIM", "X 10 0.2 -0.2 10.1 0.1 0", "#END"]}
    assert parity.parse_raw_lines_to_blocks(fixture["raw_lines"])
    with pytest.raises(AssertionError):
        parity.test_native_parser_parity_with_python_backend(fixture)


def test_cmm_normalizer_parity_runs_without_legacy_writer(monkeypatch):
    from metroliza.native_bridges import cmm_native_parser as cmm
    from tests import test_cmm_parser_parity as parity

    calls = []

    def normalize(*args):
        calls.append(args)
        return []

    monkeypatch.setattr(cmm, "_native_normalize_measurement_rows", normalize)
    monkeypatch.setattr(cmm, "_native_persist_measurement_rows", None)
    try:
        with pytest.raises(AssertionError):
            parity.test_measurement_row_normalization_parity_python_vs_native_when_available()
    except pytest.skip.Exception:
        pytest.fail("The normalization comparison depends on the retired writer")
    assert len(calls) == 1


@pytest.mark.parametrize("measurement", [
    "TP RFS 0.2 0 0.344 0.344 0.144",
    "PA 20 20.1 0.1",
    "PR 12 0.1 -0.1 12.05 0.05 0",
    "DF 12 0.1 -0.1 12.05 0.05 0",
    "A 12 0.1 -0.1 12.05 0.05 0",
])
def test_parser_preserves_default_field_types(measurement):
    import json

    from metroliza.cmm.block_parser import parse_raw_lines_to_blocks
    from metroliza.native_bridges import cmm_native_parser as cmm

    if not cmm.native_backend_available():
        if os.environ.get("METROLIZA_REQUIRE_NATIVE_PARITY") == "1":
            pytest.fail("Native wheel job requires the compiled CMM parser")
        pytest.skip("Optional CMM parser is absent")
    lines = ["#FEATURE", "DIM", measurement, "#END"]
    expected = parse_raw_lines_to_blocks(lines)
    assert expected[0][1]
    assert json.dumps(cmm._native_parse_blocks(lines)) == json.dumps(expected)
