from datetime import datetime, timezone
import json

import pytest

from metroliza.analytics.baseline_manifest import (
    BaselineCharacteristic,
    BaselineDataMode,
    BaselineTransitionError,
    BaselineValidationError,
    approve,
    create_draft,
    dump_baseline_manifest,
    load_baseline_manifest,
    mark_superseded,
    project_for_sharing,
    retire,
    revise,
)

CREATED = datetime(2026, 12, 1, tzinfo=timezone.utc)
APPROVED = datetime(2026, 12, 2, tzinfo=timezone.utc)
SUMMARY = {"Diameter": {"mean": 10.25, "n": 50}}
RETAINED_FIELDS = {
    "baseline_id", "version", "status", "data_mode", "supersedes", "superseded_by",
    "characteristics", "analysis_method", "analysis_method_version",
}  # fmt: skip
OMITTED_FIELDS = {
    "creator", "approver", "created_at", "approved_at", "retired_at", "dataset_fingerprint",
    "schema_fingerprint", "run_receipt_id", "content_digest", "filters", "grouping",
    "format_version",
}  # fmt: skip


def _draft(mode=BaselineDataMode.PORTABLE, *, summary=SUMMARY):
    return create_draft(
        creator="Synthetic Creator",
        data_mode=mode,
        baseline_id="e" * 32,
        dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        characteristics=(BaselineCharacteristic("Diameter", "mm", "diameter-map"),),
        analysis_method="capability",
        analysis_method_version=2,
        run_receipt_id="20261201T080000000000Z-" + "c" * 32,
        filters={"customer": ["Synthetic Customer"], "report": "/local/private/report.xlsx"},
        grouping={"workspace": "Synthetic Workspace", "by": [{"machine": "Synthetic Machine"}]},
        embedded_summary=summary,
        now=CREATED,
    )


def _approve(draft):
    return approve(draft, approver="Synthetic Approver", now=APPROVED)


def _assert_projection_fields(serialized, manifest, *, include_summary=False):
    original = json.loads(dump_baseline_manifest(manifest))
    projected = json.loads(serialized)
    assert set(original) == RETAINED_FIELDS | OMITTED_FIELDS | {"embedded_summary"}
    assert OMITTED_FIELDS.isdisjoint(projected)
    expected_keys = RETAINED_FIELDS | {"kind", "projection_version"}
    if include_summary:
        expected_keys.add("embedded_summary")
    assert set(projected) == expected_keys
    assert projected["kind"] == "baseline_sharing_projection"
    assert projected["projection_version"] == 1
    for field in RETAINED_FIELDS - {"data_mode"}:
        assert projected[field] == original[field], field
    identifying_values = (
        manifest.creator,
        manifest.approver,
        manifest.created_at,
        manifest.approved_at,
        manifest.dataset_fingerprint,
        manifest.schema_fingerprint,
        manifest.run_receipt_id,
        manifest.content_digest,
        "Synthetic Customer",
        "/local/private/report.xlsx",
        "Synthetic Workspace",
        "Synthetic Machine",
    )
    for value in identifying_values:
        assert value not in serialized.decode("utf-8"), value
    with pytest.raises(BaselineValidationError):
        load_baseline_manifest(serialized)
    return projected


@pytest.mark.parametrize(
    ("mode", "summary"),
    [(BaselineDataMode.PORTABLE, SUMMARY), (BaselineDataMode.REFERENCE_ONLY, None)],
)
def test_default_shares_comparison_contract_without_measurements_or_local_metadata(mode, summary):
    manifest = _approve(_draft(mode, summary=summary))
    projected = _assert_projection_fields(project_for_sharing(manifest), manifest)
    assert projected["data_mode"] == "reference_only"


def test_explicit_consent_shares_portable_summary_without_local_metadata():
    manifest = _approve(_draft())
    serialized = project_for_sharing(manifest, include_summaries=True)
    projected = _assert_projection_fields(serialized, manifest, include_summary=True)
    assert projected["data_mode"] == "portable"
    assert projected["embedded_summary"] == SUMMARY


def test_portable_consent_with_no_summary_preserves_its_absence():
    manifest = _approve(_draft(summary=None))
    projected = _assert_projection_fields(project_for_sharing(manifest, include_summaries=True), manifest)
    assert projected["data_mode"] == "portable"


def test_consent_is_refused_for_reference_only():
    manifest = _approve(_draft(BaselineDataMode.REFERENCE_ONLY, summary=None))
    with pytest.raises(BaselineValidationError, match="reference_only"):
        project_for_sharing(manifest, include_summaries=True)


@pytest.mark.parametrize("value", [1, "false", None])
def test_consent_must_be_boolean(value):
    with pytest.raises(BaselineValidationError, match="include_summaries"):
        project_for_sharing(_approve(_draft()), include_summaries=value)


def test_draft_is_refused():
    with pytest.raises(BaselineTransitionError, match="draft"):
        project_for_sharing(_draft())


def test_retired_is_refused_even_with_a_prior_approval_and_consent():
    manifest = retire(_approve(_draft()), now=APPROVED)
    with pytest.raises(BaselineTransitionError, match="retired"):
        project_for_sharing(manifest, include_summaries=True)


def test_approved_and_superseded_projections_preserve_the_version_chain():
    first = _approve(_draft())
    second = _approve(revise(first, creator="Synthetic Creator", now=APPROVED))
    superseded = mark_superseded(first, successor=second)
    first_projection = _assert_projection_fields(project_for_sharing(superseded), superseded)
    second_projection = _assert_projection_fields(project_for_sharing(second), second)
    assert first_projection["status"] == "superseded"
    assert first_projection["superseded_by"] == [second.baseline_id, 2]
    assert second_projection["status"] == "approved"
    assert second_projection["supersedes"] == [first.baseline_id, 1]


@pytest.mark.parametrize("include_summaries", [False, True])
def test_projection_is_deterministic_and_leaves_manifest_unchanged(include_summaries):
    manifest = _approve(_draft())
    before = dump_baseline_manifest(manifest)
    serialized = project_for_sharing(manifest, include_summaries=include_summaries)
    assert serialized == project_for_sharing(
        load_baseline_manifest(before), include_summaries=include_summaries
    )
    assert dump_baseline_manifest(manifest) == before


def test_projection_refuses_a_manifest_whose_content_no_longer_matches_its_digest():
    manifest = _approve(_draft())
    object.__setattr__(manifest, "analysis_method", "tampered")

    with pytest.raises(BaselineValidationError):
        project_for_sharing(manifest)
