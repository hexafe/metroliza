import pytest

from metroliza.analytics.hexafe_groupstats_adapter import analyze_group_metric


def test_groupstats_adapter_preserves_legacy_capability_fallback_overflow() -> None:
    with pytest.raises(OverflowError):
        analyze_group_metric(
            'Width', {'A': [-1e155], 'B': [1e155]},
            spec_records=[], backend='python', distribution_diagnostics=False,
        )


def test_groupstats_adapter_exposes_rc3_summary_and_row_adapters() -> None:
    payload = analyze_group_metric(
        "Length",
        {
            "Line A": [99.8, 99.9, 100.0, 100.1, 100.2, 100.3],
            "Line B": [100.8, 100.9, 101.0, 101.1, 101.2, 101.3],
            "Line C": [99.0, 99.1, 99.2, 99.3, 99.4, 99.5],
        },
        spec_records=[{"lsl": 98.5, "nominal": 100.0, "usl": 101.5}],
        backend="python",
        capability_benchmark=1.25,
    )

    assert payload["metric_summary"]["metric"] == "Length"
    assert "pooled_descriptive_stats" not in payload
    assert payload["correction_method"] == "Holm"
    assert payload["correction_policy"]
    assert payload["backend_requested"] == "python"
    assert payload["backend_used"] == "python"
    assert payload["capability_benchmark"] == 1.25
    assert payload["posthoc_rows"]
    assert payload["capability_rows"]

    pairwise = payload["pairwise_rows"][0]
    assert {
        "effect_type",
        "method_family",
        "comparison_estimate",
        "comparison_estimate_label",
        "comparison_ci",
        "effect_size_ci",
        "warnings",
    }.issubset(pairwise)


def test_groupstats_adapter_confidence_level_changes_bootstrap_bounds() -> None:
    groups = {
        "A": [1.0, 3.1, 4.5, 6.0, 8.6, 9.0, 10.1, 12.0],
        "B": [4.1, 6.4, 8.0, 8.1, 10.9, 12.3, 14.6, 15.0],
    }
    bounds = []
    for level in (0.90, 0.95):
        payload = analyze_group_metric(
            "Width", groups, spec_records=[], backend="python",
            include_effect_size_ci=True, ci_level=level, ci_bootstrap_iterations=1000,
        )
        pair, = payload["pairwise_rows"]
        assert (pair["group_a"], pair["group_b"]) == ("A", "B")
        assert pair["effect_size_ci_level"] == level
        assert pair["effect_size_ci_method"] == "percentile_bootstrap"
        bounds.append(pair["effect_size_ci"])

    (lower_90, upper_90), (lower_95, upper_95) = bounds
    assert lower_95 < lower_90 < upper_90 < upper_95


def test_groupstats_adapter_passes_optional_simulation_validation() -> None:
    payload = analyze_group_metric(
        "Length",
        {
            "Line A": [99.8, 99.9, 100.0, 100.1, 100.2, 100.3],
            "Line B": [100.8, 100.9, 101.0, 101.1, 101.2, 101.3],
            "Line C": [99.0, 99.1, 99.2, 99.3, 99.4, 99.5],
        },
        spec_records=[],
        backend="python",
        simulation_validation_iterations=2,
        simulation_random_seed=7,
    )

    validation = payload["simulation_validation"]
    assert validation["iterations"] == 2
    assert validation["seed"] == 7
    assert "pairwise_stability" in validation


def test_bilateral_capability_payload_names_lowest_capability_group() -> None:
    payload = analyze_group_metric(
        "Width",
        {
            "Narrow": [9.97, 9.99, 10.0, 10.01, 10.03],
            "Wide": [10.1, 10.35, 10.6, 10.85, 10.9],
        },
        spec_records=[{"lsl": 9.0, "nominal": 10.0, "usl": 11.0}] * 2,
        backend="python",
        distribution_diagnostics=False,
    )

    per_group = {row["group"]: row for row in payload["descriptive_stats"]}
    assert per_group["Narrow"]["capability"] == pytest.approx(14.907, abs=1e-3)
    assert per_group["Wide"]["capability"] == pytest.approx(0.434, abs=1e-3)

    capability = payload["capability"]
    assert capability["group"] == "Wide"
    assert capability["capability_type"] == "Cpk"
    assert capability["capability"] == per_group["Wide"]["capability"]
    assert capability["cpk"] == capability["capability"]
    assert capability["cp"] == pytest.approx(0.986, abs=1e-3)
    assert capability["capability_mode"] == "bilateral"


@pytest.mark.parametrize(("limit_name", "direction", "index_name", "capability_type"), [
    ("usl", 1, "cpu", "Cpk+"),
    ("lsl", -1, "cpl", "Cpk-"),
])
def test_geometric_capability_respects_group_spec_comparability(
    limit_name, direction, index_name, capability_type,
):
    groups = {
        "A": [direction * value for value in (0.10, 0.11, 0.12, 0.13)],
        "B": [direction * value for value in (0.16, 0.17, 0.18, 0.19)],
    }
    spec = {"lsl": 0.0, "nominal": 0.0, "usl": 0.0}
    spec[limit_name] = direction * 0.50
    other = {**spec, limit_name: direction * 0.75}

    compatible = analyze_group_metric(
        "Geometric", groups, spec_records=[spec, spec], backend="python",
        distribution_diagnostics=False,
    )
    assert compatible["spec_status"] == "EXACT_MATCH"
    assert compatible["analysis_policy"]["allow_capability"]
    assert compatible["capability"]["capability_type"] == capability_type
    assert compatible["capability"]["group"] == "B"
    assert compatible["capability"]["capability"] == pytest.approx(8.391464, abs=5e-4)
    assert compatible["capability"]["cp"] is None
    assert [row[index_name] for row in compatible["capability_rows"]] == pytest.approx(
        [9.940657, 8.391464],
    )
    assert compatible["capability"]["capability_ci"]["cpk"] is not None

    incompatible = analyze_group_metric(
        "Geometric", groups, spec_records=[spec, other], backend="python",
        distribution_diagnostics=False,
    )
    assert incompatible["spec_status"] == "LIMIT_MISMATCH"
    assert incompatible["analysis_policy"]["allow_pairwise"]
    assert not incompatible["analysis_policy"]["allow_capability"]
    assert not incompatible["capability_rows"]
    assert incompatible["capability"]["status"] == "not_applicable"
    assert incompatible["capability"]["capability"] is None
    assert "group" not in incompatible["capability"]
    assert incompatible["capability"]["capability_ci"] == {"cp": None, "cpk": None}
    assert [row["group"] for row in incompatible["descriptive_stats"]] == ["A", "B"]
    assert all(
        row["capability"] is None and row["capability_type"] is None
        for row in incompatible["descriptive_stats"]
    )
    assert incompatible["pairwise_rows"] == compatible["pairwise_rows"]
