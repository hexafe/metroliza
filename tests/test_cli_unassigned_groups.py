"""analyze-reports group rules match Reports: unassigned reports and reserved names (#942)."""

import json

import pytest

from metroliza.app import cli
from metroliza.app.report_analysis_cli import InvalidReportAnalysisJob, _validate_assignments
from metroliza.shared.grouping_labels import DEFAULT_GROUP_LABEL


def _assign(*groups):
    return [{"REPORT_ID": report_id, "GROUP": group} for report_id, group in enumerate(groups, 1)]


def _validate(*groups):
    return _validate_assignments(_assign(*groups), set(range(1, len(groups) + 1)))


def test_one_named_group_and_unassigned_reports_are_compared_as_in_reports():
    assert _validate("Line A", None, "Line A", None) == {"Line A": 1, DEFAULT_GROUP_LABEL: 2}


def test_twelve_named_groups_plus_unassigned_reports_are_allowed_and_thirteen_are_not():
    named = [f"G{index}" for index in range(12)]
    assert len(_validate(*named, None)) == 13
    with pytest.raises(InvalidReportAnalysisJob):
        _validate(*named, "G12", None)


@pytest.mark.parametrize("groups", [(None, None), ("Line A", "Line A")])
def test_a_single_compared_group_is_refused(groups):
    with pytest.raises(InvalidReportAnalysisJob):
        _validate(*groups)


@pytest.mark.parametrize("label", [DEFAULT_GROUP_LABEL.lower(), "Ungrouped", "population points", "ＵＮＧＲＯＵＰＥＤ"])
def test_names_reports_reserves_are_refused(label):
    with pytest.raises(InvalidReportAnalysisJob):
        _validate(label, "Line A")


def test_one_named_group_against_unassigned_reports_runs_end_to_end(tmp_path, capsys):
    job = {
        "version": 1,
        "analysis_level": "light",
        "reference_scope": "single_reference",
        "measurements": [
            dict(REPORT_ID=report_id, REFERENCE="ref", HEADER="DIA", AX="X", MEAS=measurement, NOM=10,
                 **{"+TOL": 2, "-TOL": -2})
            for report_id, measurement in enumerate((9.0, 9.5, 10.5, 11.0), 1)
        ],
        "assignments": _assign("Line A", "Line A", None, None),
    }
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job), encoding="utf-8")

    assert cli.main(["analyze-reports", str(path), "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    result = json.loads(stdout)
    assert not stderr
    assert result["status"] == "ready"
    assert result["summary"]["group_count"] == 2


@pytest.mark.parametrize("other", ["line a", "LINE A", "Ｌｉｎｅ Ａ"])
def test_names_that_differ_only_in_case_or_unicode_form_are_refused(other):
    with pytest.raises(InvalidReportAnalysisJob):
        _validate("Line A", other)


def test_the_same_spelling_repeated_is_one_group():
    assert _validate("Line A", "Line B", "Line A") == {"Line A": 1, "Line B": 2}
