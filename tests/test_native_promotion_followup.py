"""Issue #908 regression checks for explicit dispatch and the native CI guards."""

from unittest.mock import Mock

import numpy as np
import pytest

from metroliza.analytics import distribution_fit_service as service
from metroliza.exporting import backend_diagnostics
from metroliza.native_bridges import distribution_fit_candidate_native as candidate
from metroliza.native_bridges import distribution_fit_native as fit
from tests import test_native_promotion_gates as gates


@pytest.fixture
def fit_sample(monkeypatch):
    monkeypatch.delenv("METROLIZA_DISTRIBUTION_FIT_KERNEL", raising=False)
    return np.array([-1.0, -0.5, 0.1, 0.4, 1.2, 1.7])


@pytest.fixture
def native_kernels(monkeypatch):
    single = Mock(return_value=(9.0, 22.0, 21.6, None, None, 0))
    batch = Mock(side_effect=lambda names, *_: tuple([value] * len(names) for value in single.return_value))
    stats = Mock(return_value=(0.5, 0.2))
    monte_carlo = Mock(return_value=(0.42, 8))
    monkeypatch.setattr(candidate, "_native_compute_candidate_metrics", single)
    monkeypatch.setattr(candidate, "_native_compute_candidate_metrics_batch", batch)
    monkeypatch.setattr(candidate, "_native_compute_candidate_fit_params_batch", None)
    monkeypatch.setattr(fit, "_native_compute_ad_ks_statistics", stats)
    monkeypatch.setattr(fit, "_native_estimate_ad_pvalue_monte_carlo", monte_carlo)
    return single, batch, stats, monte_carlo


@pytest.mark.parametrize("mode", ["native", "auto"])
@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_explicit_mode_selects_all_distribution_kernels(fit_sample, native_kernels, mode, batch):
    options = dict(candidate_kernel_mode=mode, monte_carlo_gof_samples=8, monte_carlo_seed=12)
    single_metrics, batch_metrics, stats, monte_carlo = native_kernels
    if batch:
        result = service.fit_measurement_distribution_batch(
            {"group": fit_sample}, candidate_fit_batch_mode="legacy", **options,
        )["group"]
        metrics = batch_metrics
    else:
        result = service.fit_measurement_distribution(fit_sample, **options)
        metrics = single_metrics

    assert result["status"] == "ok"
    assert result["monte_carlo"]["status"] == "ran"
    if mode == "native":
        assert metrics.called
        assert stats.called, "explicit native must reach the native AD/KS kernel"
        assert monte_carlo.called, "explicit native must reach the native Monte Carlo kernel"
    else:
        for kernel in native_kernels:
            kernel.assert_not_called()


def test_explicit_native_monte_carlo_after_cached_auto_fit(fit_sample, native_kernels):
    options = dict(memoization_cache={}, monte_carlo_gof_samples=8, monte_carlo_seed=12)
    service.fit_measurement_distribution_batch({"group": fit_sample}, candidate_kernel_mode="auto", **options)
    service.fit_measurement_distribution_batch({"group": fit_sample}, candidate_kernel_mode="native", **options)
    assert native_kernels[-1].called, "native must not reuse a cached Python result"


def test_explicit_native_raises_without_extension(monkeypatch, fit_sample):
    monkeypatch.setattr(candidate, "_native_compute_candidate_metrics", None)
    monkeypatch.setattr(candidate, "_native_compute_candidate_metrics_batch", None)
    monkeypatch.setattr(candidate, "_native_compute_candidate_fit_params_batch", None)
    monkeypatch.setattr(fit, "_native_compute_ad_ks_statistics", None)
    monkeypatch.setattr(fit, "_native_estimate_ad_pvalue_monte_carlo", None)

    with pytest.raises(RuntimeError, match="[Nn]ative.*unavailable"):
        service.fit_measurement_distribution_batch(
            {"group": fit_sample}, candidate_kernel_mode="native", monte_carlo_gof_samples=8,
        )


def test_distribution_diagnostics_show_requested_auto_and_effective_python(monkeypatch, native_kernels):
    monkeypatch.setenv("METROLIZA_DISTRIBUTION_FIT_KERNEL", "auto")
    summary = backend_diagnostics.build_backend_diagnostic_summary()
    for name in ("distribution_fit", "distribution_fit_candidate"):
        assert summary[name]["available"] is True
        assert summary[name]["selected_mode"] == "auto"
        assert summary[name]["effective_backend"] == "python"


def test_reproducibility_gate_rejects_commented_out_comparison(monkeypatch, tmp_path):
    source = gates.CI.read_text(encoding="utf-8")
    comparison = '    if hashes[0] != hashes[1]:\n        raise SystemExit("CMM extension differs between clean builds")'
    # Keep both markers as comments while disabling the comparison body in the workflow.
    comparison = "\n".join(f"      {line}" for line in comparison.splitlines())
    assert comparison in source
    commented = "\n".join(f"          # {line.strip()}" for line in comparison.splitlines())
    workflow = tmp_path / "ci.yml"
    workflow.write_text(source.replace(comparison, commented, 1), encoding="utf-8")
    monkeypatch.setattr(gates, "CI", workflow)

    with pytest.raises(AssertionError, match="mismatch"):
        gates.test_native_ci_requires_clean_binary_rebuild()


def test_lock_gate_rejects_a_scan_with_no_commands(monkeypatch):
    monkeypatch.setattr(gates, "_build_commands", lambda *_: iter(()))

    with pytest.raises(AssertionError, match="No.*commands"):
        gates.test_tracked_crates_and_dependency_resolving_commands_are_locked()


@pytest.mark.parametrize("suffix", ["yml", "yaml"])
def test_lock_gate_rejects_unlocked_command_in_another_workflow(monkeypatch, tmp_path, suffix):
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    workflow = workflows / f"extra.{suffix}"
    workflow.write_text("jobs:\n  native:\n    steps:\n      - run: cargo build\n", encoding="utf-8")
    ci = workflows / "ci.yml"
    ci.write_text("jobs:\n  native:\n    steps:\n      - run: cargo test --locked\n", encoding="utf-8")
    monkeypatch.setattr(gates, "ROOT", tmp_path)
    monkeypatch.setattr(gates, "CI", ci)
    monkeypatch.setattr(gates.subprocess, "check_output", lambda *_, **__: "crate/Cargo.toml\0crate/Cargo.lock\0")

    with pytest.raises(AssertionError, match=workflow.name):
        gates.test_tracked_crates_and_dependency_resolving_commands_are_locked()
