import re
from pathlib import Path

from metroliza.exporting.export_data_thread import _build_distribution_fit_table_rows


MANUAL = Path(__file__).resolve().parents[1] / "docs/user_manual/group_analysis/user_manual.md"
SECTION_HEADING = "### Capability, distribution and risk inventory"


def test_histogram_fit_fields_have_manual_definitions():
    fitted_model = {
        "selected_model": {"display_name": "Normal"},
        "fit_quality": {"label": "strong"},
        "gof_metrics": {"ad_pvalue": 0.2, "ks_pvalue": 0.2},
        "risk_estimates": {
            "spec_type": "bilateral",
            "below_lsl_probability": 0.01,
            "above_usl_probability": 0.02,
            "nok_percent": 3.0,
            "ppm_nok": 30_000.0,
            "yield_percent": 97.0,
        },
    }
    failed_fit = {"fit_quality": {"label": "unreliable"}}
    fit_labels = {
        label
        for fit, sample_size, lsl, usl in (
            (fitted_model, 30, -1.0, 1.0),
            (fitted_model, 15, -1.0, 1.0),
            (fitted_model, 5, -1.0, 1.0),
            (failed_fit, 2, None, None),
        )
        for label, _ in _build_distribution_fit_table_rows(
            fit, lsl=lsl, usl=usl, summary_stats={"sample_size": sample_size}
        )
    }

    _, _, manual_after_heading = MANUAL.read_text(encoding="utf-8").partition(
        f"\n{SECTION_HEADING}\n"
    )
    section = re.split(r"^#{1,3} ", manual_after_heading, maxsplit=1, flags=re.MULTILINE)[0]
    documented_labels = {
        label.strip().strip("`*").strip()
        for first_cell in re.findall(r"^\| ([^|\n]+) \|[ \t]*[^|\s-]", section, flags=re.MULTILINE)
        for label in first_cell.split(", ")
    }

    missing = sorted(fit_labels - documented_labels)
    assert not missing, f"Histogram fit fields missing definitions in {SECTION_HEADING}: {missing}"
