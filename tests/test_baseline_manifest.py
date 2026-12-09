from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
import json

import pytest

from metroliza.analytics import baseline_manifest as bm
from metroliza.analytics.baseline_manifest import (
    BaselineCharacteristic,
    BaselineDataMode,
    BaselineError,
    BaselineManifest,
    BaselineRef,
    BaselineStatus,
    BaselineTransitionError,
    BaselineValidationError,
    CompatibilityIssueKind,
    DatasetDescriptor,
    UnsupportedBaselineVersionError,
    approve,
    check_compatibility,
    create_draft,
    dump_baseline_manifest,
    edit_draft,
    load_baseline_manifest,
    mark_superseded,
    retire,
    revise,
    select_baselines,
)

T0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)
T3 = datetime(2026, 12, 4, 8, 0, 0, tzinfo=timezone.utc)
SHA_A = "a" * 64
SHA_B = "b" * 64
RECEIPT = "20261201T080000000000Z-" + "c" * 32


def chars(unit="mm", mapping="map-1"):
    return (
        BaselineCharacteristic("Diameter", unit, mapping),
        BaselineCharacteristic("Flatness", "mm", "map-2"),
    )


def draft(**overrides):
    values = dict(
        creator="Anna",
        data_mode=BaselineDataMode.REFERENCE_ONLY,
        dataset_fingerprint=SHA_A,
        schema_fingerprint=SHA_B,
        characteristics=chars(),
        analysis_method="capability",
        analysis_method_version=1,
        filters={"status": ["ok"]},
        grouping={"by": "supplier"},
        run_receipt_id=RECEIPT,
        now=T0,
    )
    values.update(overrides)
    return create_draft(**values)


def approved(**overrides):
    return approve(draft(**overrides), approver="Boris", now=T1)


# ------------------------------------------------------------------ identity and creation


def test_create_draft_sets_identity_fields():
    manifest = draft()

    assert len(manifest.baseline_id) == 32 and int(manifest.baseline_id, 16) >= 0
    assert manifest.version == 1
    assert manifest.status is BaselineStatus.DRAFT
    assert manifest.created_at == "2026-12-01T08:00:00Z"
    assert manifest.creator == "Anna"
    assert manifest.supersedes is None and manifest.approver is None
    assert manifest.filters == {"status": ["ok"]}
    assert manifest.run_receipt_id == RECEIPT
    assert draft().baseline_id != draft().baseline_id


def test_creation_rejects_invalid_values():
    for override in (
        {"creator": ""},
        {"creator": "x" * 121},
        {"creator": "bad\x00name"},
        {"dataset_fingerprint": "A" * 64},
        {"schema_fingerprint": "abc"},
        {"run_receipt_id": "not-a-receipt"},
        {"characteristics": ()},
        {"characteristics": chars() + (BaselineCharacteristic("Diameter", "mm", "m"),)},
        {"analysis_method_version": 0},
        {"analysis_method_version": True},
        {"analysis_method": " "},
        {"data_mode": "shared"},
        {"filters": {"x": object()}},
        {"filters": {"x": float("nan")}},
        {"grouping": {1: "non-text key"}},
        {"baseline_id": "XYZ"},
        {"now": datetime(2026, 1, 1)},
    ):
        with pytest.raises(BaselineValidationError):
            draft(**override)


def test_json_fields_are_size_and_depth_capped():
    deep = value = {}
    for _ in range(bm.MAX_JSON_DEPTH + 2):
        value["k"] = {}
        value = value["k"]
    with pytest.raises(BaselineValidationError):
        draft(filters=deep)
    with pytest.raises(BaselineValidationError):
        draft(grouping={"blob": "x" * bm.MAX_JSON_FIELD_BYTES})


def test_characteristics_are_sorted_and_json_fields_are_immutable_copies():
    manifest = draft(characteristics=tuple(reversed(chars())))
    assert [item.name for item in manifest.characteristics] == ["Diameter", "Flatness"]

    exposed = manifest.filters
    exposed["status"].append("tampered")
    assert manifest.filters == {"status": ["ok"]}


# ------------------------------------------------------------------ data mode


def test_reference_only_rejects_embedded_data():
    with pytest.raises(BaselineValidationError, match="reference_only"):
        draft(embedded_summary={"mean": 1.0})
    with pytest.raises(BaselineValidationError):
        replace(draft(), embedded_summary_json='{"mean":1.0}')


def test_portable_allows_bounded_embedded_summary_object():
    manifest = draft(data_mode="portable", embedded_summary={"Diameter": {"mean": 10.0, "n": 50}})
    assert manifest.data_mode is BaselineDataMode.PORTABLE
    assert manifest.embedded_summary["Diameter"]["n"] == 50
    assert draft(data_mode="portable").embedded_summary is None

    with pytest.raises(BaselineValidationError):
        draft(data_mode="portable", embedded_summary=[1, 2])
    with pytest.raises(BaselineValidationError):
        draft(
            data_mode="portable",
            embedded_summary={"blob": "x" * bm.MAX_EMBEDDED_SUMMARY_BYTES},
        )


def test_edit_draft_cannot_add_data_to_reference_only():
    manifest = draft()
    with pytest.raises(BaselineValidationError):
        edit_draft(manifest, embedded_summary={"mean": 1})
    switched = edit_draft(manifest, data_mode="portable", embedded_summary={"mean": 1})
    assert switched.embedded_summary == {"mean": 1}


# ------------------------------------------------------------------ lifecycle


def test_approve_records_approver_and_time():
    manifest = approved()
    assert manifest.status is BaselineStatus.APPROVED
    assert manifest.approver == "Boris"
    assert manifest.approved_at == "2026-12-02T08:00:00Z"
    assert manifest.created_at == "2026-12-01T08:00:00Z"


def test_approve_requires_approver_text_and_draft():
    with pytest.raises(BaselineValidationError):
        approve(draft(), approver="", now=T1)
    with pytest.raises(BaselineTransitionError):
        approve(approved(), approver="Boris", now=T2)


def test_approved_manifest_is_immutable():
    manifest = approved()
    with pytest.raises(FrozenInstanceError):
        manifest.status = BaselineStatus.DRAFT
    with pytest.raises(FrozenInstanceError):
        manifest.version = 9
    with pytest.raises(BaselineTransitionError):
        edit_draft(manifest, analysis_method="other")
    before = dump_baseline_manifest(manifest)
    revise(manifest, creator="Carl", now=T2)
    retire(manifest, now=T2)
    assert dump_baseline_manifest(manifest) == before


def test_revise_creates_next_draft_and_leaves_original_untouched():
    first = approved()
    second = revise(first, creator="Carl", now=T2)

    assert second.baseline_id == first.baseline_id
    assert second.version == 2
    assert second.status is BaselineStatus.DRAFT
    assert second.supersedes == (first.baseline_id, 1) == BaselineRef(first.baseline_id, 1)
    assert second.creator == "Carl" and second.created_at == "2026-12-03T08:00:00Z"
    assert second.approver is None and second.approved_at is None
    assert second.characteristics == first.characteristics
    assert first.status is BaselineStatus.APPROVED and first.version == 1

    third = revise(approve(second, approver="Dora", now=T3), creator="Eva", now=T3)
    assert third.version == 3 and third.supersedes == (first.baseline_id, 2)


def test_revise_only_from_approved():
    for source in (
        draft(),
        mark_superseded_pair()[0],
        retire(approved(), now=T2),
    ):
        with pytest.raises(BaselineTransitionError):
            revise(source, creator="Carl", now=T2)


def mark_superseded_pair():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    return mark_superseded(first, successor=second), second


def test_mark_superseded_links_to_approved_successor():
    superseded, second = mark_superseded_pair()
    assert superseded.status is BaselineStatus.SUPERSEDED
    assert superseded.superseded_by == second.ref
    assert superseded.approver == "Boris"
    assert second.supersedes == superseded.ref


def test_mark_superseded_rejects_wrong_successor_or_status():
    first = approved()
    unapproved = revise(first, creator="Carl", now=T2)
    with pytest.raises(BaselineTransitionError):
        mark_superseded(first, successor=unapproved)
    with pytest.raises(BaselineTransitionError):
        mark_superseded(first, successor=approved())
    with pytest.raises(BaselineTransitionError):
        mark_superseded(draft(), successor=approved())
    superseded, second = mark_superseded_pair()
    with pytest.raises(BaselineTransitionError):
        mark_superseded(superseded, successor=second)


def test_retire_from_draft_approved_and_superseded_keeps_traceability():
    retired_draft = retire(draft(), now=T2)
    assert retired_draft.status is BaselineStatus.RETIRED
    assert retired_draft.approver is None and retired_draft.retired_at == "2026-12-03T08:00:00Z"

    retired_approved = retire(approved(), now=T2)
    assert retired_approved.approver == "Boris"

    superseded, second = mark_superseded_pair()
    retired_superseded = retire(superseded, now=T3)
    assert retired_superseded.superseded_by == second.ref
    assert retired_superseded.supersedes is None


def test_retired_is_terminal():
    retired = retire(approved(), now=T2)
    with pytest.raises(BaselineTransitionError):
        retire(retired, now=T3)
    with pytest.raises(BaselineTransitionError):
        approve(retired, approver="Boris", now=T3)
    with pytest.raises(BaselineTransitionError):
        edit_draft(retired, analysis_method="x")
    with pytest.raises(BaselineTransitionError):
        mark_superseded(retired, successor=approved())


def test_superseded_cannot_be_approved_or_edited_again():
    superseded, _ = mark_superseded_pair()
    with pytest.raises(BaselineTransitionError):
        approve(superseded, approver="Boris", now=T3)
    with pytest.raises(BaselineTransitionError):
        edit_draft(superseded, analysis_method="x")


def test_transition_error_is_a_baseline_error():
    assert issubclass(BaselineTransitionError, BaselineError)
    assert issubclass(BaselineError, ValueError)


def test_edit_draft_changes_content_and_rejects_unknown_fields():
    manifest = draft()
    edited = edit_draft(
        manifest,
        filters={"status": ["nok"]},
        grouping={},
        characteristics=chars(unit="um"),
        analysis_method_version=2,
    )
    assert edited.filters == {"status": ["nok"]} and edited.analysis_method_version == 2
    assert edited.baseline_id == manifest.baseline_id and manifest.filters == {"status": ["ok"]}
    for forbidden in ("status", "version", "approver", "baseline_id", "supersedes"):
        with pytest.raises(BaselineValidationError):
            edit_draft(manifest, **{forbidden: "x"})


def test_inconsistent_lifecycle_fields_are_rejected():
    first = approved()
    with pytest.raises(BaselineValidationError):
        replace(first, approver=None)
    with pytest.raises(BaselineValidationError):
        replace(first, approved_at="2026-11-01T08:00:00Z")
    with pytest.raises(BaselineValidationError):
        replace(draft(), approver="Boris", approved_at="2026-12-02T08:00:00Z")
    with pytest.raises(BaselineValidationError):
        replace(first, status=BaselineStatus.SUPERSEDED)
    with pytest.raises(BaselineValidationError):
        replace(first, status=BaselineStatus.RETIRED)
    with pytest.raises(BaselineValidationError):
        replace(first, version=2)
    with pytest.raises(BaselineValidationError):
        replace(first, supersedes=(first.baseline_id, 1))
    with pytest.raises(BaselineValidationError):
        replace(first, version=3, supersedes=(first.baseline_id, 1))
    with pytest.raises(BaselineValidationError):
        replace(first, superseded_by=(first.baseline_id, 2))


# ------------------------------------------------------------------ selection


def test_selection_defaults_to_approved_only():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    superseded = mark_superseded(first, successor=second)
    retired = retire(approved(), now=T2)
    pending = draft()
    everything = [pending, retired, second, superseded]

    assert select_baselines(everything) == (second,)
    assert set(select_baselines(everything, include_superseded=True)) == {second, superseded}
    assert set(select_baselines(everything, include_retired=True)) == {second, retired}
    assert set(select_baselines(everything, include_drafts=True)) == {second, pending}
    assert select_baselines([]) == ()
    assert select_baselines([pending, retired]) == ()


def test_selection_order_is_deterministic():
    one = approved()
    two = approved()
    selected = select_baselines([two, one])
    assert selected == tuple(sorted((one, two), key=lambda m: m.baseline_id))


# ------------------------------------------------------------------ compatibility


def test_compatibility_with_no_change():
    result = check_compatibility(approved(), DatasetDescriptor(chars()))
    assert result.issues == () and not result.requires_resolution
    assert result.extra_characteristics == ()
    assert result.baseline.version == 1


def test_compatibility_reports_unit_change():
    result = check_compatibility(approved(), DatasetDescriptor(chars(unit="um")))
    assert result.requires_resolution
    (issue,) = result.issues
    assert issue.characteristic == "Diameter"
    assert issue.kind is CompatibilityIssueKind.UNIT_CHANGED
    assert (issue.baseline_value, issue.current_value) == ("mm", "um")


def test_compatibility_reports_mapping_change():
    result = check_compatibility(approved(), DatasetDescriptor(chars(mapping="map-9")))
    (issue,) = result.issues
    assert issue.kind is CompatibilityIssueKind.MAPPING_CHANGED
    assert (issue.baseline_value, issue.current_value) == ("map-1", "map-9")


def test_compatibility_reports_both_changes_missing_and_extra_without_resolving():
    manifest = approved()
    current = DatasetDescriptor(
        (
            BaselineCharacteristic("Diameter", "um", "map-9"),
            BaselineCharacteristic("Roundness", "mm", "map-3"),
        )
    )
    result = check_compatibility(manifest, current)
    kinds = {(issue.characteristic, issue.kind) for issue in result.issues}
    assert kinds == {
        ("Diameter", CompatibilityIssueKind.UNIT_CHANGED),
        ("Diameter", CompatibilityIssueKind.MAPPING_CHANGED),
        ("Flatness", CompatibilityIssueKind.MISSING_IN_DATASET),
    }
    assert result.extra_characteristics == ("Roundness",)
    assert manifest.characteristics == chars()


def test_descriptor_validates_characteristics():
    with pytest.raises(BaselineValidationError):
        DatasetDescriptor(())
    with pytest.raises(BaselineValidationError):
        DatasetDescriptor(chars() + (BaselineCharacteristic("Flatness", "mm", "x"),))
    with pytest.raises(BaselineValidationError):
        DatasetDescriptor(({"name": "x"},))


# ------------------------------------------------------------------ serialization


def every_status_manifest():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    return [
        draft(),
        draft(data_mode="portable", embedded_summary={"Diameter": {"mean": 10.5}}),
        first,
        revise(first, creator="Carl", now=T2),
        mark_superseded(first, successor=second),
        retire(first, now=T2),
        retire(draft(), now=T2),
        draft(filters=None, grouping=[1, "Ünïcode", None, True, 2.5]),
    ]


@pytest.mark.parametrize("manifest", every_status_manifest())
def test_json_round_trip_and_determinism(manifest):
    data = dump_baseline_manifest(manifest)
    loaded = load_baseline_manifest(data)
    assert loaded == manifest
    assert dump_baseline_manifest(loaded) == data
    payload = json.loads(data)
    assert payload["format_version"] == 1
    assert data == json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    data.decode("utf-8")


def payload_of(manifest=None):
    return json.loads(dump_baseline_manifest(manifest or approved()))


def encode(payload):
    return json.dumps(payload).encode("utf-8")


def test_load_rejects_unknown_and_missing_keys():
    payload = payload_of()
    with pytest.raises(BaselineValidationError, match="unknown or missing"):
        load_baseline_manifest(encode({**payload, "extra": 1}))
    del payload["creator"]
    with pytest.raises(BaselineValidationError, match="unknown or missing"):
        load_baseline_manifest(encode(payload))


def test_load_rejects_unsupported_format_version_with_dedicated_error():
    payload = payload_of()
    for version in (0, 2, 99):
        with pytest.raises(UnsupportedBaselineVersionError):
            load_baseline_manifest(encode({**payload, "format_version": version}))
    # A newer format may have other keys: the version check comes first.
    with pytest.raises(UnsupportedBaselineVersionError):
        load_baseline_manifest(encode({"format_version": 2, "future": True}))
    for bad in ("1", True, 1.0, None):
        with pytest.raises(BaselineValidationError) as caught:
            load_baseline_manifest(encode({**payload, "format_version": bad}))
        assert not isinstance(caught.value, UnsupportedBaselineVersionError)


def test_load_rejects_wrong_types():
    payload = payload_of()
    mutations = {
        "version": "1",
        "status": 1,
        "status ": "published",
        "baseline_id": 5,
        "created_at": "2026-12-01",
        "creator": 7,
        "characteristics": {"Diameter": "mm"},
        "analysis_method_version": 1.5,
        "supersedes": "x",
        "dataset_fingerprint": None,
        "data_mode": "everything",
        "filters": float("inf"),
    }
    for key, value in mutations.items():
        key = key.strip()
        with pytest.raises(BaselineError):
            load_baseline_manifest(json.dumps({**payload, key: value}).encode("utf-8"))
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(encode({**payload, "characteristics": [{"name": "x"}]}))
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(
            encode({**payload, "characteristics": [{"name": "x", "unit": 1, "mapping_id": "m"}]})
        )


def test_load_rejects_non_object_bad_json_and_bad_encoding():
    for data in (b"[]", b"null", b"{", b"", b"\xff\xfe{}", '{"a": NaN}'.encode(), b"[" * 100000):
        with pytest.raises(BaselineValidationError):
            load_baseline_manifest(data)
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest("not bytes")
    with pytest.raises(BaselineValidationError, match="repeats a key"):
        load_baseline_manifest(b'{"format_version":1,"format_version":1}')


def test_load_rejects_oversize_manifest():
    with pytest.raises(BaselineValidationError, match="larger"):
        load_baseline_manifest(b" " * (bm.MAX_MANIFEST_BYTES + 1))


def test_load_rejects_embedded_data_in_reference_only_file():
    payload = payload_of()
    payload["embedded_summary"] = {"mean": 1}
    with pytest.raises(BaselineValidationError, match="reference_only"):
        load_baseline_manifest(encode(payload))


def test_load_rejects_inconsistent_lifecycle_content():
    payload = payload_of()
    payload["status"] = "draft"
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(encode(payload))
    payload = payload_of()
    payload["approver"] = None
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(encode(payload))


def test_loading_never_imports_or_executes_content():
    payload = payload_of()
    payload["filters"] = {"__import__": "os", "exec": "print(1)", "cmd": "$(id)"}
    loaded = load_baseline_manifest(encode(payload))
    assert loaded.filters["__import__"] == "os"


def test_unserializable_input_is_rejected():
    with pytest.raises(BaselineValidationError):
        dump_baseline_manifest({"not": "a manifest"})


def test_manifest_requires_real_enum_and_format_version():
    with pytest.raises(BaselineValidationError):
        BaselineManifest(
            baseline_id="a" * 32, version=1, status="draft", created_at="2026-12-01T08:00:00Z",
            creator="Anna", data_mode="reference_only", dataset_fingerprint=SHA_A,
            schema_fingerprint=SHA_B, characteristics=chars(), analysis_method="m",
            analysis_method_version=1, format_version=2,
        )  # fmt: skip
