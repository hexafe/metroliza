import json
from dataclasses import asdict, replace
from datetime import datetime, timezone

import pytest

from metroliza.analytics import baseline_comparison as bc
from metroliza.analytics import baseline_manifest as bm


def _inputs(name="Length"):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    characteristics = (bm.BaselineCharacteristic(name, "mm", "original-map"),)
    draft = bm.create_draft(
        creator="author", data_mode="reference_only", dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64, characteristics=characteristics, analysis_method="mean",
        analysis_method_version=1, baseline_id="c" * 32, now=now,
    )
    statistics = bc.CharacteristicStatistics(
        name, bc.SampleStatistics(10, 0, 1), bc.SampleStatistics(10, 0.5, 1),
    )
    return bc.ComparisonInputs(
        bm.approve(draft, approver="reviewer", now=now),
        bm.DatasetDescriptor(characteristics), "d" * 64, (statistics,),
    )


@pytest.mark.parametrize(("field", "value"), [
    ("schema_fingerprint", "e" * 64),
    ("analysis_method", "trimmed mean"),
    ("analysis_method_version", 2),
])
def test_dataset_provenance_change_cannot_be_excluded(field, value):
    inputs = _inputs()
    dataset = replace(inputs.dataset, **{field: value})
    (issue,) = bm.check_compatibility(inputs.manifest, dataset).issues
    resolution = bc.IssueResolution(issue, "exclude", "Skip the change")

    with pytest.raises(
        bm.BaselineValidationError,
        match=r"dataset-wide change cannot be excluded.*with a reason.*matching baseline",
    ):
        bc.compare_baseline(replace(inputs, dataset=dataset, resolutions=(resolution,)))


def test_accepted_method_change_is_visible_and_verified():
    inputs = _inputs()
    dataset = replace(
        inputs.dataset, schema_fingerprint="e" * 64,
        analysis_method="trimmed mean", analysis_method_version=2,
    )
    schema, method, version = bm.check_compatibility(inputs.manifest, dataset).issues
    expected = (
        bc.IssueResolution(method, "accept_as_equivalent", "Equivalent for these samples"),
        bc.IssueResolution(version, "accept_as_equivalent", "Calculation verified"),
        bc.IssueResolution(schema, "accept_as_equivalent", "Only unrelated columns changed"),
    )
    inputs = replace(inputs, dataset=dataset, resolutions=expected[::-1])

    result = bc.compare_baseline(inputs)

    assert result.dataset_resolutions == expected
    assert result.excluded == result.excluded_resolutions == ()
    assert result.compared[0].resolutions == ()
    stored = result.to_json_bytes()
    assert json.loads(stored)["dataset_resolutions"] == [asdict(record) for record in expected]
    bc.verify_comparison(stored, replace(inputs, resolutions=expected))

    altered = replace(result, dataset_resolutions=(replace(expected[0], reason="Other reason"), *expected[1:]))
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(altered.to_json_bytes(), inputs)


@pytest.mark.parametrize("decision", ["accept_as_equivalent", "exclude"])
def test_provenance_field_name_can_also_be_a_characteristic(decision):
    inputs = _inputs("analysis_method")
    (characteristic,) = inputs.dataset.characteristics
    dataset = replace(
        inputs.dataset, characteristics=(replace(characteristic, mapping_id="new-map"),),
        analysis_method="trimmed mean",
    )
    mapping, method = bm.check_compatibility(inputs.manifest, dataset).issues
    mapping_resolution = bc.IssueResolution(mapping, decision, "Mapping reviewed")
    method_resolution = bc.IssueResolution(method, "accept_as_equivalent", "Method reviewed")
    inputs = replace(inputs, dataset=dataset, resolutions=(method_resolution, mapping_resolution))

    result = bc.compare_baseline(inputs)

    if decision == "exclude":
        assert result.excluded == ("analysis_method",)
        assert result.excluded_resolutions == (mapping_resolution,)
        assert result.compared == ()
    else:
        (row,) = result.compared
        assert row.characteristic == "analysis_method"
        assert row.resolutions == (mapping_resolution,)
        assert result.excluded == result.excluded_resolutions == ()
    assert result.dataset_resolutions == (method_resolution,)


def test_every_compatibility_kind_is_classified():
    # A new dataset-wide kind must be added to the gate, not silently keyed as a characteristic name.
    per_characteristic = {
        bm.CompatibilityIssueKind.MISSING_IN_DATASET,
        bm.CompatibilityIssueKind.UNIT_CHANGED,
        bm.CompatibilityIssueKind.MAPPING_CHANGED,
    }
    assert per_characteristic.isdisjoint(bc._DATASET_WIDE_ISSUE_KINDS)
    assert set(bm.CompatibilityIssueKind) == per_characteristic | bc._DATASET_WIDE_ISSUE_KINDS
