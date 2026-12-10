from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest

from metroliza.analytics.baseline_manifest import (
    BaselineCharacteristic,
    BaselineStatus,
    BaselineTransitionError,
    BaselineValidationError,
    CompatibilityIssue,
    DatasetDescriptor,
    approve,
    check_compatibility,
    create_draft,
    dump_baseline_manifest,
    load_baseline_manifest,
    retire,
)
from metroliza.app.baseline_store import StoreProblem, load_baselines


CREATED = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
APPROVED = CREATED + timedelta(days=1)


@pytest.fixture
def draft():
    return create_draft(
        creator="Anna",
        data_mode="reference_only",
        dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        characteristics=(BaselineCharacteristic("Diameter", "mm", "map-1"),),
        analysis_method="capability",
        analysis_method_version=1,
        baseline_id="a" * 32,
        now=CREATED,
    )


@pytest.mark.parametrize(
    ("field", "current", "kind"),
    [
        ("schema_fingerprint", "c" * 64, "schema_fingerprint_changed"),
        ("analysis_method", "performance", "analysis_method_changed"),
        ("analysis_method_version", 2, "analysis_method_version_changed"),
    ],
)
def test_compatibility_reports_each_changed_provenance_field(draft, field, current, kind):
    manifest = approve(draft, approver="Boris", now=APPROVED)
    descriptor = DatasetDescriptor(manifest.characteristics, **{field: current})

    result = check_compatibility(manifest, descriptor)

    assert result.requires_resolution
    assert result.baseline == manifest.ref
    (issue,) = result.issues
    assert isinstance(issue, CompatibilityIssue)
    assert (issue.characteristic, issue.kind.value) == (field, kind)
    assert (issue.baseline_value, issue.current_value) == (
        str(getattr(manifest, field)), str(current)
    )


def test_matching_provenance_leaves_existing_characteristic_issues_intact(draft):
    descriptor = DatasetDescriptor(
        (BaselineCharacteristic("Diameter", "um", "map-1"),),
        schema_fingerprint=draft.schema_fingerprint,
        analysis_method=draft.analysis_method,
        analysis_method_version=draft.analysis_method_version,
    )

    result = check_compatibility(draft, descriptor)

    (issue,) = result.issues
    assert (issue.characteristic, issue.kind.value) == ("Diameter", "unit_changed")
    assert (issue.baseline_value, issue.current_value) == ("mm", "um")


def _stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_retirement_before_creation_is_rejected(draft):
    with pytest.raises(BaselineTransitionError, match=r"^Cannot retire version 1 at "):
        retire(draft, now=CREATED - timedelta(seconds=1))
    with pytest.raises(BaselineValidationError, match=r"^retired_at is before created_at\.$"):
        replace(
            draft,
            status=BaselineStatus.RETIRED,
            retired_at=_stamp(CREATED - timedelta(seconds=1)),
        )


def test_retirement_after_creation_but_before_approval_is_rejected(draft):
    manifest = approve(draft, approver="Boris", now=APPROVED)

    with pytest.raises(BaselineTransitionError, match=r"Check the clock"):
        retire(manifest, now=APPROVED - timedelta(seconds=1))
    with pytest.raises(BaselineValidationError, match=r"^retired_at is before approved_at\.$"):
        replace(
            manifest,
            status=BaselineStatus.RETIRED,
            retired_at=_stamp(APPROVED - timedelta(seconds=1)),
        )


@pytest.mark.parametrize("approved", [False, True])
def test_retirement_at_creation_or_approval_round_trips(draft, approved):
    manifest = approve(draft, approver="Boris", now=APPROVED) if approved else draft
    retired = retire(manifest, now=APPROVED if approved else CREATED)

    assert load_baseline_manifest(dump_baseline_manifest(retired)) == retired


def test_store_reports_legacy_out_of_order_retirement_and_loads_valid_files(tmp_path, draft):
    retired = retire(draft, now=CREATED)
    payload = json.loads(dump_baseline_manifest(retired))
    payload["retired_at"] = "2026-12-01T07:59:59Z"
    invalid_name = f"{retired.baseline_id}-v1.json"
    (tmp_path / invalid_name).write_text(json.dumps(payload), encoding="utf-8")
    still_approved = approve(replace(draft, baseline_id="d" * 32), approver="Boris", now=APPROVED)
    (tmp_path / f"{still_approved.baseline_id}-v1.json").write_bytes(
        dump_baseline_manifest(still_approved)
    )

    listing = load_baselines(directory=tmp_path)

    assert listing.problems == (StoreProblem(invalid_name, "retired_at is before created_at."),)
    assert listing.manifests == (still_approved,)

