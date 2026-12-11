import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from metroliza.analytics import baseline_comparison as bc
from metroliza.analytics import baseline_manifest as bm
from metroliza.exporting.baseline_comparison_rows import comparison_export_rows


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
START = datetime(2026, 11, 1, tzinfo=timezone.utc)
END = datetime(2026, 11, 10, microsecond=123456, tzinfo=timezone.utc)
CHARACTERISTICS = (bm.BaselineCharacteristic("Length", "mm", "map"),)


def _draft(**provenance):
    return bm.create_draft(
        creator="author", data_mode="reference_only", dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64, characteristics=CHARACTERISTICS, analysis_method="mean",
        analysis_method_version=1, baseline_id="c" * 32, now=NOW, **provenance,
    )


def _inputs(draft, **provenance):
    statistics = bc.CharacteristicStatistics(
        "Length", bc.SampleStatistics(10, 0, 1), bc.SampleStatistics(10, 0.5, 1),
    )
    return bc.ComparisonInputs(
        bm.approve(draft, approver="reviewer", now=NOW),
        bm.DatasetDescriptor(CHARACTERISTICS, **provenance), "d" * 64, (statistics,),
    )


def test_comparison_serializes_both_identities_when_optional_provenance_is_unknown():
    inputs = _inputs(_draft())
    result = bc.compare_baseline(inputs)

    payload = json.loads(result.to_json_bytes())
    assert payload["baseline_dataset"] == {
        "dataset_fingerprint": "a" * 64, "schema_fingerprint": "b" * 64,
        "data_from": None, "data_through": None,
    }
    assert payload["current_dataset"] == dict.fromkeys(payload["baseline_dataset"])
    rows = dict(comparison_export_rows(result))
    assert rows["Baseline data range"] == rows["Current data range"] == rows["Current dataset"] == "unknown"


def test_comparison_exports_and_replays_both_supplied_identities():
    inputs = _inputs(
        _draft(data_from=START, data_through=END),
        dataset_fingerprint="e" * 64, schema_fingerprint="f" * 64,
        data_from=END, data_through=NOW,
    )
    (issue,) = bm.check_compatibility(inputs.manifest, inputs.dataset).issues
    inputs = replace(inputs, resolutions=(bc.IssueResolution(issue, "accept_as_equivalent", "Reviewed schema"),))
    result = bc.compare_baseline(inputs)

    assert result.baseline_dataset == bc.DatasetIdentity("a" * 64, "b" * 64, START, END)
    assert result.current_dataset == bc.DatasetIdentity("e" * 64, "f" * 64, END, NOW)
    stored = result.to_json_bytes()
    payload = json.loads(stored)
    assert payload["method_version"] == 3
    assert payload["current_dataset"] == {
        "dataset_fingerprint": "e" * 64, "schema_fingerprint": "f" * 64,
        "data_from": "2026-11-10T00:00:00.123456Z", "data_through": "2026-12-01T00:00:00Z",
    }
    assert dict(comparison_export_rows(result)) == {
        "Baseline ID": "c" * 32,
        "Baseline version": "1",
        "Comparison method version": "3",
        "Baseline dataset": "a" * 64,
        "Baseline data range": "2026-11-01T00:00:00Z to 2026-11-10T00:00:00.123456Z",
        "Current dataset": "e" * 64,
        "Current data range": "2026-11-10T00:00:00.123456Z to 2026-12-01T00:00:00Z",
    }
    bc.verify_comparison(stored, inputs)
    for changed in (
        replace(inputs.dataset, dataset_fingerprint="0" * 64),
        replace(inputs.dataset, data_from=None),
    ):
        changed_inputs = replace(inputs, dataset=changed)
        assert bc.compare_baseline(changed_inputs).fingerprint != result.fingerprint
        with pytest.raises(bc.ComparisonMismatchError):
            bc.verify_comparison(stored, changed_inputs)
    altered = replace(result, baseline_dataset=replace(result.baseline_dataset, data_through=None))
    assert dict(comparison_export_rows(altered))["Baseline data range"] == "2026-11-01T00:00:00Z to unknown"
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(altered.to_json_bytes(), inputs)


def test_format_v1_manifest_without_dates_retains_existing_digest():
    # Captured from the same fixture on the unchanged a8f64e51 source.
    legacy_digest = "7d418fd67fec02091c6a1895432ae1d2c20a0d098d1f1a8b91c9cb8690a2204a"
    manifest = _inputs(_draft()).manifest
    stored = bm.dump_baseline_manifest(manifest)
    payload = json.loads(stored)
    assert payload["format_version"] == 1
    assert not {"data_from", "data_through"} & payload.keys()
    assert payload["content_digest"] == legacy_digest
    loaded = bm.load_baseline_manifest(stored)
    assert loaded.data_from is loaded.data_through is None
    assert loaded.content_digest == legacy_digest
    assert bm.dump_baseline_manifest(loaded) == stored


def test_manifest_range_round_trips_and_is_bound_to_approval():
    draft = bm.edit_draft(_draft(data_from=START), data_through=END)
    manifest = _inputs(draft).manifest
    stored = bm.dump_baseline_manifest(manifest)
    assert bm.load_baseline_manifest(stored) == manifest
    assert not {"data_from", "data_through"} & json.loads(bm.project_for_sharing(manifest)).keys()
    payload = json.loads(stored)
    assert payload.pop("data_from") == "2026-11-01T00:00:00Z"
    with pytest.raises(bm.BaselineValidationError, match="digest"):
        bm.load_baseline_manifest(json.dumps(payload).encode())
    payload["data_through"] = "2026-11-10T00:00:00"
    with pytest.raises(bm.BaselineValidationError, match="data_through"):
        bm.load_baseline_manifest(json.dumps(payload).encode())


@pytest.mark.parametrize(("start", "end"), [
    (START.replace(tzinfo=None), END),
    (None, END.replace(tzinfo=timezone(timedelta(hours=1)))),
    (None, "2026-11-10T00:00:00Z"),
    (END, START),
])
def test_both_provenance_sources_reject_invalid_ranges(start, end):
    with pytest.raises(bm.BaselineValidationError, match="data_from|data_through"):
        _draft(data_from=start, data_through=end)
    with pytest.raises(bm.BaselineValidationError, match="data_from|data_through"):
        bm.DatasetDescriptor(CHARACTERISTICS, data_from=start, data_through=end)


def test_stored_manifest_must_omit_an_unknown_endpoint_instead_of_null():
    manifest = _inputs(_draft(data_from=START)).manifest
    payload = json.loads(bm.dump_baseline_manifest(manifest))
    assert "data_through" not in payload
    payload["data_through"] = None
    with pytest.raises(bm.BaselineValidationError, match="data_through must be omitted"):
        bm.load_baseline_manifest(json.dumps(payload).encode())
