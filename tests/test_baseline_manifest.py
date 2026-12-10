from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
import hashlib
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
    compute_content_digest,
    create_draft,
    dump_baseline_manifest,
    edit_draft,
    load_baseline_manifest,
    mark_superseded,
    retire,
    revise,
    select_baselines,
    verify_content_digest,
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
    for data in (b"[]", b"null", b"{", b"", b"\xff\xfe{}", b"[" * 100000):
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
    payload = payload_of(draft())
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


# ------------------------------------------------------------------ content digest (P2-2)


def test_digest_is_set_at_approval_and_absent_on_drafts():
    manifest = draft()
    assert manifest.content_digest is None
    signed = approve(manifest, approver="Boris", now=T1)
    assert signed.content_digest == compute_content_digest(manifest) == compute_content_digest(signed)
    assert len(signed.content_digest) == 64
    assert revise(signed, creator="Carl", now=T2).content_digest is None
    assert edit_draft(manifest, analysis_method="other").content_digest is None


def test_digest_ignores_lifecycle_fields_but_covers_content():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    superseded = mark_superseded(first, successor=second)
    assert superseded.content_digest == first.content_digest
    retired = retire(first, now=T2)
    assert retired.content_digest == first.content_digest
    other = approve(edit_draft(draft(), analysis_method="other"), approver="Boris", now=T1)
    assert other.content_digest != first.content_digest


def test_replace_cannot_change_approved_content():
    first = approved()
    for change in (
        {"analysis_method": "x"},
        {"filters_json": '{"status":["nok"]}'},
        {"characteristics": chars(unit="um")},
        {"dataset_fingerprint": SHA_B},
        {"creator": "Mallory"},
        {"run_receipt_id": None},
        {"data_mode": BaselineDataMode.PORTABLE, "embedded_summary_json": "{}"},
    ):
        with pytest.raises(BaselineError, match="digest"):
            replace(first, **change)
    with pytest.raises(BaselineError):
        replace(first, content_digest=None)
    with pytest.raises(BaselineError):
        replace(first, content_digest="0" * 64)
    with pytest.raises(BaselineError):
        replace(draft(), content_digest=SHA_A)


def test_transitions_verify_digest_even_after_in_place_tampering():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    tampered = approved()
    object.__setattr__(tampered, "analysis_method", "x")  # bypasses __post_init__
    with pytest.raises(BaselineError, match="digest"):
        retire(tampered, now=T2)
    with pytest.raises(BaselineError, match="digest"):
        revise(tampered, creator="Carl", now=T2)
    with pytest.raises(BaselineError, match="digest"):
        mark_superseded(tampered, successor=second)
    with pytest.raises(BaselineError, match="digest"):
        mark_superseded(first, successor=replace_digest_free(second))
    with pytest.raises(BaselineError, match="digest"):
        select_baselines([tampered])
    with pytest.raises(BaselineError, match="digest"):
        verify_content_digest(tampered)


def replace_digest_free(manifest):
    tampered = replace(manifest)
    object.__setattr__(tampered, "creator", "Mallory")
    return tampered


def test_hand_edited_json_fails_digest_check():
    data = dump_baseline_manifest(approved())
    edited = data.replace(b'"analysis_method":"capability"', b'"analysis_method":"capabilitx"')
    assert edited != data
    with pytest.raises(BaselineError, match="digest"):
        load_baseline_manifest(edited)
    payload = payload_of()
    payload["characteristics"][0]["unit"] = "um"
    with pytest.raises(BaselineError, match="digest"):
        load_baseline_manifest(encode(payload))
    payload = payload_of()
    payload["content_digest"] = None
    with pytest.raises(BaselineError):
        load_baseline_manifest(encode(payload))
    payload = payload_of(draft())
    payload["content_digest"] = SHA_A
    with pytest.raises(BaselineError):
        load_baseline_manifest(encode(payload))


def test_digest_is_sha256_of_canonical_content():
    manifest = approved()
    content = payload_of(manifest)
    for key in ("status", "approver", "approved_at", "superseded_by", "retired_at", "content_digest"):
        del content[key]
    expected = hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    assert manifest.content_digest == expected


# ------------------------------------------------------------------ selection gaps (P2-1)


def test_selection_prefers_newest_approved_before_supersede_is_recorded():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    assert select_baselines([first, second]) == (second,)
    assert select_baselines([second, first]) == (second,)


def test_selection_drops_stale_approved_copy_next_to_its_superseded_copy():
    first = approved()
    second = approve(revise(first, creator="Carl", now=T2), approver="Dora", now=T3)
    superseded = mark_superseded(first, successor=second)
    assert select_baselines([first, superseded, second]) == (second,)
    assert select_baselines([first, superseded]) == ()
    assert select_baselines([first, superseded], include_superseded=True) == (superseded,)
    third = approve(revise(second, creator="Eva", now=T3), approver="Dora", now=T3)
    assert select_baselines([first, second, third]) == (third,)
    # A superseded newer version still hides a stale approved older copy.
    assert select_baselines([first, mark_superseded(second, successor=third)]) == ()


def test_selection_never_returns_two_entries_for_one_version():
    first = approved()
    retired = retire(first, now=T2)
    assert select_baselines([first, first]) == (first,)
    assert select_baselines([first, retired]) == ()
    assert select_baselines([first, retired], include_retired=True) == (retired,)
    pending = draft(baseline_id=first.baseline_id, now=T0)
    assert select_baselines([pending, first], include_drafts=True) == (first,)


def test_selection_rejects_conflicting_copies_of_one_version():
    first = approved()
    forged = approve(
        edit_draft(draft(baseline_id=first.baseline_id), analysis_method="other"),
        approver="Boris",
        now=T1,
    )
    assert forged.ref == first.ref and forged.content_digest != first.content_digest
    with pytest.raises(BaselineError, match="Conflicting"):
        select_baselines([first, forged])


def test_selection_keeps_other_baselines_independent():
    one, two = approved(), approved()
    assert set(select_baselines([one, two])) == {one, two}


# ------------------------------------------------------------------ P3 hardening


def test_serialized_size_is_bounded_at_creation_so_every_manifest_dumps():
    largest = draft(
        data_mode="portable",
        filters={"a": "x" * (bm.MAX_JSON_FIELD_BYTES - 10)},
        grouping={"a": "x" * (bm.MAX_JSON_FIELD_BYTES - 10)},
        embedded_summary={"a": "x" * (bm.MAX_EMBEDDED_SUMMARY_BYTES - 10)},
    )
    data = dump_baseline_manifest(approve(largest, approver="Boris", now=T1))
    assert len(data) <= bm.MAX_MANIFEST_BYTES
    assert load_baseline_manifest(data).ref == largest.ref

    wide = tuple(BaselineCharacteristic(f"{index:04d}" + "ž" * 190, "µ" * 150, "m" * 190)
                 for index in range(bm.MAX_CHARACTERISTICS))  # fmt: skip
    with pytest.raises(BaselineValidationError, match="in total"):
        draft(characteristics=wide)
    narrow = tuple(BaselineCharacteristic(f"c{index}", "mm", "m") for index in range(bm.MAX_CHARACTERISTICS))
    assert len(dump_baseline_manifest(draft(characteristics=narrow))) <= bm.MAX_MANIFEST_BYTES


def test_non_finite_json_constants_hit_the_parse_guard():
    valid = dump_baseline_manifest(draft(filters={"limit": 0}))
    for constant in (b"NaN", b"Infinity", b"-Infinity"):
        poisoned = valid.replace(b'"limit":0', b'"limit":' + constant)
        assert poisoned != valid
        with pytest.raises(BaselineValidationError, match="constant"):
            load_baseline_manifest(poisoned)


def test_load_rejects_overflowing_numbers_and_bom():
    valid = dump_baseline_manifest(draft(filters={"limit": 0}))
    with pytest.raises(BaselineValidationError, match="finite"):
        load_baseline_manifest(valid.replace(b'"limit":0', b'"limit":1e999'))
    with pytest.raises(BaselineValidationError, match="finite"):
        load_baseline_manifest(valid.replace(b'"limit":0', b'"limit":-1e999'))
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(valid.replace(b'"analysis_method_version":1', b'"analysis_method_version":1e999'))
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(b"\xef\xbb\xbf" + valid)


def test_wrong_argument_types_raise_baseline_errors():
    for bad in (5, None, object()):
        with pytest.raises(BaselineError):
            draft(characteristics=bad)
    with pytest.raises(BaselineError):
        draft(characteristics="Diameter")
    for bad_now in ("2026-12-01", 1.0, 5):
        with pytest.raises(BaselineError):
            draft(now=bad_now)
        with pytest.raises(BaselineError):
            approve(draft(), approver="Boris", now=bad_now)
    for bad in (None, "x", 5, object()):
        with pytest.raises(BaselineError):
            select_baselines([bad])
    with pytest.raises(BaselineError):
        select_baselines(None)
    with pytest.raises(BaselineError):
        select_baselines("abc")
    with pytest.raises(BaselineError):
        approve("x", approver="Boris", now=T1)
    with pytest.raises(BaselineError):
        retire(None)
    with pytest.raises(BaselineError):
        check_compatibility("x", DatasetDescriptor(chars()))
    with pytest.raises(BaselineError):
        check_compatibility(approved(), chars())
    with pytest.raises(BaselineError):
        mark_superseded(approved(), successor=None)
    with pytest.raises(BaselineError):
        DatasetDescriptor(5)


@pytest.mark.parametrize(
    "bad",
    [
        " Anna", "Anna ", "\tAnna", "Anna\n", "An\x00na", "An\x1fna", "An\x7fna", "An\x85na",
        "An\x9fna", "An\u202ena", "An\u202ana", "An\u2066na", "An\u2069na", "An\u200fna",
        "An\u061cna", "An\ud800na",
    ],
)  # fmt: skip
def test_label_text_rejects_control_bidi_and_edge_whitespace(bad):
    with pytest.raises(BaselineValidationError):
        draft(creator=bad)
    with pytest.raises(BaselineValidationError):
        draft(analysis_method=bad)
    with pytest.raises(BaselineValidationError):
        approve(draft(), approver=bad, now=T1)
    for characteristic in (
        lambda: BaselineCharacteristic(bad, "mm", "m"),
        lambda: BaselineCharacteristic("n", bad, "m"),
        lambda: BaselineCharacteristic("n", "mm", bad),
    ):
        with pytest.raises(BaselineValidationError):
            characteristic()


def test_label_text_accepts_ordinary_unicode_and_empty_unit():
    assert draft(creator="Zoë Łukasz").creator == "Zoë Łukasz"
    assert BaselineCharacteristic("Średnica", "", "m").unit == ""
    with pytest.raises(BaselineValidationError):
        BaselineCharacteristic("n", " ", "m")


# ------------------------------------------------------------------ slice 2 P3 fixes


def _draft_of_size(size, **overrides):
    base = draft(filters={"p": ""}, **overrides)
    pad = size - len(dump_baseline_manifest(base))
    assert pad >= 0
    return draft(filters={"p": "x" * pad}, baseline_id=base.baseline_id, **overrides)


def test_lifecycle_transitions_fit_for_a_draft_approved_at_the_size_limit(monkeypatch):
    monkeypatch.setattr(bm, "MAX_MANIFEST_BYTES", 20_000)
    limit = bm.MAX_MANIFEST_BYTES - bm.LIFECYCLE_HEADROOM_BYTES
    wide_name = "\U0001f600" * 120  # 480 bytes, the longest allowed approver
    first_draft = _draft_of_size(limit)
    assert len(dump_baseline_manifest(first_draft)) == limit
    first = approve(first_draft, approver=wide_name, now=T1)
    successor = approve(
        edit_draft(revise(first, creator=wide_name, now=T2), filters={}), approver=wide_name, now=T3
    )
    superseded = mark_superseded(first, successor=successor)
    retired = retire(superseded, now=T3)
    for manifest in (first, superseded, retired, retire(first, now=T3)):
        data = dump_baseline_manifest(manifest)
        assert len(data) <= bm.MAX_MANIFEST_BYTES
        assert load_baseline_manifest(data) == manifest


def test_approval_refuses_a_draft_without_lifecycle_headroom(monkeypatch):
    monkeypatch.setattr(bm, "MAX_MANIFEST_BYTES", 20_000)
    limit = bm.MAX_MANIFEST_BYTES - bm.LIFECYCLE_HEADROOM_BYTES
    too_big = _draft_of_size(limit + 1)
    assert len(dump_baseline_manifest(too_big)) <= bm.MAX_MANIFEST_BYTES
    with pytest.raises(BaselineValidationError, match="too large to approve"):
        approve(too_big, approver="Boris", now=T1)


def test_unapproved_altered_copy_never_hides_a_digest_carrying_copy():
    first = approved()
    altered = edit_draft(draft(baseline_id=first.baseline_id), analysis_method="other")
    retired_altered = retire(altered, now=T2)
    assert retired_altered.ref == first.ref and retired_altered.content_digest is None
    for copies in ([first, retired_altered], [retired_altered, first], [altered, first]):
        assert select_baselines(copies) == (first,)
        assert select_baselines(copies, include_retired=True, include_drafts=True) == (first,)
    # A genuinely retired approved copy (it carries the digest) still beats the approved copy.
    retired = retire(first, now=T2)
    assert select_baselines([first, retired_altered, retired], include_retired=True) == (retired,)
