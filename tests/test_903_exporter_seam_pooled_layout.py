"""Pin the #934 pooled layout independently of the #903 provenance calculation."""

import json

from tests.test_903_exporter_seam_characterization import BASELINE


def test_baseline_includes_pooled_fit_and_risk_before_pairwise_results():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    group = next(sheet for sheet in baseline["workbook"] if sheet["name"] == "Group Analysis")

    # Seven fit/risk columns follow the five statistics. The note now occupies
    # row 25, so the pairwise header and the end of the sheet move down one row.
    assert group["tables"] == {
        "A5:O6": [2, 15],
        "A18:O20": [3, 15],
        "A23:L24": [2, 12],
        "A28:O29": [2, 15],
    }
    assert group["shape"] == [33, 15]
