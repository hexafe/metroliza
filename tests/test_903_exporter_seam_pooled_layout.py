"""Pin the #934 pooled layout independently of the #903 provenance calculation."""

import json

from tests.test_903_exporter_seam_characterization import BASELINE


def test_baseline_includes_pooled_fit_and_risk_before_pairwise_results():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    group = next(sheet for sheet in baseline["workbook"] if sheet["name"] == "Group Analysis")

    # Seven fit/risk columns follow the five statistics, and the note has its own
    # row, so the pairwise header moves down one row (#934, PR #1414). The #933
    # Warning details section (PR #1431) adds five rows before the metric
    # sections, so every later table starts five rows lower.
    assert group["tables"] == {
        "A5:O6": [2, 15],
        "A23:O25": [3, 15],
        "A28:L29": [2, 12],
        "A33:O34": [2, 15],
    }
    assert group["shape"] == [38, 15]
