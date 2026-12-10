from dataclasses import replace
from datetime import datetime, timezone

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
    strict = bc.compare_baseline(replace(inputs, alpha=.01)).compared[1]
    assert strict.statistical.label == "no_difference_detected"
    assert strict.engineering == b.engineering


@pytest.mark.parametrize("sample", [bc.SampleStatistics(1, 0, 1), bc.SampleStatistics(2, 0, -1),
                                   bc.SampleStatistics(2, 0, float("nan"))])
def test_unassessable_statistics_preserve_engineering(inputs, sample):
    a, b = inputs.statistics
    compared = bc.compare_baseline(replace(inputs, statistics=(replace(a, baseline=sample), b))).compared[0]
    assert compared.engineering.verdict == "outside_band"
    assert compared.statistical.label == "not_assessable"
    assert compared.statistical.p_value is None


def test_each_issue_needs_resolution_and_exclusion_wins(inputs):
    a, b = inputs.manifest.characteristics
    dataset = bm.DatasetDescriptor((replace(a, unit="cm", mapping_id="new"), b))
    candidate = replace(inputs, dataset=dataset)
    unit, mapping = bm.check_compatibility(inputs.manifest, dataset).issues
    exclude = bc.IssueResolution(unit, "exclude", "Unit changed")
    accept = bc.IssueResolution(mapping, "accept_as_equivalent", "Same measurement")
    with pytest.raises(bc.UnresolvedCompatibilityError) as error:
        bc.compare_baseline(replace(candidate, resolutions=(exclude,)))
    assert error.value.issues == (mapping,)
    result = bc.compare_baseline(replace(candidate, resolutions=(exclude, accept)))
    assert result.excluded == ("A",)
    assert [row.characteristic for row in result.compared] == ["B"]
    with pytest.raises(bm.BaselineValidationError, match="Stale"):
        bc.compare_baseline(replace(inputs, resolutions=(exclude,)))
    approved = replace(candidate, resolutions=(replace(exclude, decision="accept_as_equivalent"), accept))
    assert bc.compare_baseline(approved).compared[0].unit == "mm"
    changed = replace(approved, resolutions=(approved.resolutions[0], replace(accept, reason="Same source")))
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(bc.compare_baseline(approved).to_json_bytes(), changed)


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
    monkeypatch.setattr(bc, "COMPARISON_METHOD_VERSION", 2)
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
