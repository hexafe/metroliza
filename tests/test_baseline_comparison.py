import json
from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from metroliza.analytics import baseline_comparison as bc
from metroliza.analytics import baseline_manifest as bm


@pytest.fixture
def inputs():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    chars = tuple(bm.BaselineCharacteristic(name, "mm", "map") for name in ("A", "B"))
    draft = bm.create_draft(
        creator="author", data_mode="reference_only", dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64, characteristics=chars, analysis_method="mean",
        analysis_method_version=1, baseline_id="c" * 32, now=now,
    )
    return bc.ComparisonInputs(
        bm.approve(draft, approver="reviewer", now=now), bm.DatasetDescriptor(chars), "d" * 64,
        (bc.CharacteristicStatistics("A", bc.SampleStatistics(2, 0, 10), bc.SampleStatistics(2, 2, 10), 1),
         bc.CharacteristicStatistics("B", bc.SampleStatistics(20, 0, 1), bc.SampleStatistics(50, .5, .2), 1)),
    )


def test_engineering_and_statistics_are_independent(inputs):
    a, b = bc.compare_baseline(inputs).compared
    assert (a.engineering.verdict, a.statistical.label) == ("outside_band", "no_difference_detected")
    assert (b.engineering.verdict, b.statistical.label) == ("within_band", "difference_detected_at_alpha")
    assert (a.engineering.band, a.engineering.shift, a.unit) == (1, 2, "mm")
    assert a.statistical.shift_in_baseline_sd == pytest.approx(.2)
    assert b.statistical.p_value == pytest.approx(0.0385074601815)
    without_band = replace(inputs, statistics=(replace(inputs.statistics[0], band=None), *inputs.statistics[1:]))
    replayed_a = bc.compare_baseline(without_band).compared[0]
    assert replayed_a.engineering is None
    assert replayed_a.statistical == a.statistical
    assert replayed_a.shift == 2
    assert (replayed_a.baseline, replayed_a.current) == (inputs.statistics[0].baseline, inputs.statistics[0].current)
    strict = bc.compare_baseline(replace(inputs, alpha=.01)).compared[1]
    assert strict.statistical.label == "no_difference_detected"
    assert strict.engineering == b.engineering


@pytest.mark.parametrize(("baseline_changes", "current_changes"), [
    ({"n": 1}, {}), ({}, {"n": 1}), ({"sd": None}, {}), ({}, {"sd": None}), ({"sd": 0}, {"sd": 0}),
])
def test_unassessable_statistics_preserve_engineering(inputs, baseline_changes, current_changes):
    a, b = inputs.statistics
    a = replace(a, baseline=replace(a.baseline, **baseline_changes), current=replace(a.current, **current_changes))
    compared = bc.compare_baseline(replace(inputs, statistics=(a, b))).compared[0]
    assert compared.engineering.verdict == "outside_band"
    assert compared.statistical.label == "not_assessable"
    assert compared.statistical.p_value is None


@pytest.mark.parametrize(("field", "value"), [
    ("n", 0), ("n", -1), ("n", True), ("n", "2"), ("n", 2.0),
    ("mean", float("nan")), ("mean", float("inf")), ("mean", True), ("mean", "1"),
    pytest.param("mean", 10**400, id="overflowing-mean"),
    ("sd", float("nan")), ("sd", float("inf")), ("sd", -1), ("sd", True), ("sd", "1"),
])
def test_invalid_sample_statistics_raise_validation_error(field, value):
    fields = {"n": 2, "mean": 0, "sd": 1}
    fields[field] = value
    with pytest.raises(bm.BaselineValidationError, match="Sample"):
        bc.SampleStatistics(**fields)


def test_numeric_spellings_have_identical_canonical_json(inputs):
    a, b = inputs.statistics
    a = replace(a, band=0, baseline=bc.SampleStatistics(2, 0, 0))
    candidate = replace(inputs, statistics=(a, b))
    stored = bc.compare_baseline(candidate).to_json_bytes()
    for zero in (0.0, -0.0):
        equivalent = replace(candidate, alpha=Fraction(1, 20), statistics=(
            replace(a, band=zero, baseline=bc.SampleStatistics(2, zero, zero),
                    current=bc.SampleStatistics(2, 2.0, 10.0)),
            replace(b, band=1.0, baseline=bc.SampleStatistics(20, zero, 1.0)),
        ))
        assert bc.compare_baseline(equivalent).to_json_bytes() == stored
        bc.verify_comparison(stored, equivalent)


def test_each_issue_needs_resolution_and_exclusion_wins(inputs):
    a, b = inputs.manifest.characteristics
    dataset = bm.DatasetDescriptor((replace(a, unit="cm", mapping_id="a-new"), replace(b, mapping_id="b-new")))
    candidate = replace(inputs, dataset=dataset)
    unit, a_mapping, b_mapping = bm.check_compatibility(inputs.manifest, dataset).issues
    exclude = bc.IssueResolution(unit, "exclude", "Unit changed")
    accept_a = bc.IssueResolution(a_mapping, "accept_as_equivalent", "Same A measurement")
    accept_b = bc.IssueResolution(b_mapping, "accept_as_equivalent", "Same B measurement")
    with pytest.raises(bc.UnresolvedCompatibilityError) as error:
        bc.compare_baseline(replace(candidate, resolutions=(exclude,)))
    assert error.value.issues == (a_mapping, b_mapping)
    approved = replace(candidate, resolutions=(accept_b, accept_a, exclude))
    result = bc.compare_baseline(approved)
    assert result.excluded == ("A",)
    assert result.excluded_resolutions == (exclude, accept_a)
    assert [row.characteristic for row in result.compared] == ["B"]
    assert result.compared[0].resolutions == (accept_b,)
    stored = result.to_json_bytes()
    assert json.loads(stored)["compared"][0]["resolutions"] == [{
        "issue": {"characteristic": "B", "kind": "mapping_changed", "baseline_value": "map", "current_value": "b-new"},
        "decision": "accept_as_equivalent",
        "reason": "Same B measurement",
    }]
    bc.verify_comparison(stored, replace(approved, resolutions=approved.resolutions[::-1]))
    with pytest.raises(bm.BaselineValidationError, match="Stale"):
        bc.compare_baseline(replace(inputs, resolutions=(exclude,)))
    changed = replace(approved, resolutions=(replace(accept_b, reason="Same source"), accept_a, exclude))
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(stored, changed)


def test_unit_change_requires_exclusion(inputs):
    a, b = inputs.dataset.characteristics
    dataset = bm.DatasetDescriptor((replace(a, unit="cm"), b))
    (issue,) = bm.check_compatibility(inputs.manifest, dataset).issues
    resolution = bc.IssueResolution(issue, "accept_as_equivalent", "Assume same measurement")
    with pytest.raises(bc.UnitChangeResolutionError, match="Unit change.*must be excluded"):
        bc.compare_baseline(replace(inputs, dataset=dataset, resolutions=(resolution,)))


def test_missing_characteristic_requires_exclusion(inputs):
    dataset = bm.DatasetDescriptor((inputs.dataset.characteristics[1],))
    (issue,) = bm.check_compatibility(inputs.manifest, dataset).issues
    resolution = bc.IssueResolution(issue, "accept_as_equivalent", "Assume same measurement")
    candidate = replace(inputs, dataset=dataset, statistics=inputs.statistics[1:])
    with pytest.raises(bm.BaselineValidationError, match="Missing characteristic A must be excluded"):
        bc.compare_baseline(replace(candidate, resolutions=(resolution,)))
    exclude = replace(resolution, decision="exclude", reason="Missing measurement")
    result = bc.compare_baseline(replace(candidate, resolutions=(exclude,)))
    assert result.excluded == ("A",)
    assert result.excluded_resolutions == (exclude,)


@pytest.mark.parametrize("reason", ["", "   "])
def test_resolution_requires_nonempty_reason(reason):
    issue = bm.CompatibilityIssue("A", bm.CompatibilityIssueKind.MAPPING_CHANGED, "map", "new")
    with pytest.raises(bm.BaselineValidationError, match="resolution reason must be non-empty"):
        bc.IssueResolution(issue, "accept_as_equivalent", reason)


def test_dataset_extras_are_reported_but_statistics_must_name_baseline_characteristics(inputs):
    extra = bm.BaselineCharacteristic("Extra", "mm", "map")
    dataset = bm.DatasetDescriptor((*inputs.dataset.characteristics, extra))
    candidate = replace(inputs, dataset=dataset)
    assert bc.compare_baseline(candidate).extra_characteristics == ("Extra",)
    extra_statistics = replace(inputs.statistics[0], characteristic="Extra")
    with pytest.raises(bm.BaselineValidationError, match="Statistics must name unique baseline characteristics"):
        bc.compare_baseline(replace(candidate, statistics=(*inputs.statistics, extra_statistics)))


def test_statistics_are_required_for_compared_characteristics(inputs):
    with pytest.raises(bm.BaselineValidationError, match="Missing statistics for: B"):
        bc.compare_baseline(replace(inputs, statistics=inputs.statistics[:1]))


def test_replay_checks_identity_inputs_method_and_output(inputs, monkeypatch):
    result = bc.compare_baseline(inputs)
    stored = result.to_json_bytes()
    assert result.alpha == .05
    assert len(result.fingerprint) == 64
    bc.verify_comparison(stored, replace(inputs, statistics=inputs.statistics[::-1]))
    a, b = inputs.statistics
    dataset = bm.DatasetDescriptor((*inputs.dataset.characteristics, bm.BaselineCharacteristic("Extra", "mm", "map")))
    for changed in (replace(inputs, alpha=.01), replace(inputs, current_provenance_digest="e" * 64),
                    replace(inputs, dataset=dataset),
                    replace(inputs, statistics=(replace(a, band=2), b)),
                    replace(inputs, statistics=(replace(a, current=replace(a.current, n=3)), b))):
        with pytest.raises(bc.ComparisonMismatchError):
            bc.verify_comparison(stored, changed)
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(replace(result, excluded=("A",)).to_json_bytes(), inputs)
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(replace(result, fingerprint="0" * 64).to_json_bytes(), inputs)
    monkeypatch.setattr(bc, "COMPARISON_METHOD_VERSION", result.method_version + 1)
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(stored, inputs)


def test_manifest_must_be_verified_and_approved_or_superseded(inputs):
    manifest = inputs.manifest
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    draft = bm.revise(manifest, creator="author", now=now)
    for invalid in (draft, bm.retire(manifest, now=now)):
        with pytest.raises(bm.BaselineTransitionError):
            bc.compare_baseline(replace(inputs, manifest=invalid))
    successor = bm.approve(draft, approver="reviewer", now=now)
    superseded = bm.mark_superseded(manifest, successor=successor)
    assert bc.compare_baseline(replace(inputs, manifest=superseded)) == bc.compare_baseline(inputs)
    corrupt = replace(manifest)
    object.__setattr__(corrupt, "content_digest", "0" * 64)
    with pytest.raises(bm.BaselineValidationError, match="digest"):
        bc.compare_baseline(replace(inputs, manifest=corrupt))
