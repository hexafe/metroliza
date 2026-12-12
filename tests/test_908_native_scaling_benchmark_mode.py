"""The native scaling benchmark must request the native kernel explicitly (#908)."""

from scripts import benchmark_distribution_fit_batch as bench


def test_native_scaling_worker_requests_native_mode(monkeypatch):
    monkeypatch.delenv("METROLIZA_DISTRIBUTION_FIT_KERNEL", raising=False)
    modes = []

    def fake_estimate(**kwargs):
        modes.append(kwargs.get("mode"))
        return (0.5, kwargs["iterations"]) if kwargs.get("mode") == "native" else None

    monkeypatch.setattr(bench, "estimate_ad_pvalue_monte_carlo_native", fake_estimate)

    elapsed = bench._run_native_monte_carlo_once(iterations=10, sample_size=5, seed=1, reps=2)

    assert elapsed >= 0
    assert modes == ["native", "native"]
