from datetime import datetime, timezone

import pytest

from metroliza.analytics.baseline_manifest import (
    BaselineCharacteristic,
    approve,
    create_draft,
    mark_superseded,
    retire,
    revise,
    select_baselines,
)
from metroliza.app.baseline_store import load_baselines, save_baseline, select_stored_baselines

CREATED = datetime(2026, 12, 1, tzinfo=timezone.utc)
REVISED = datetime(2026, 12, 2, tzinfo=timezone.utc)
RETIRED = datetime(2026, 12, 3, tzinfo=timezone.utc)


@pytest.fixture
def baseline_revision():
    original = create_draft(
        creator="Anna",
        data_mode="reference_only",
        dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        characteristics=(BaselineCharacteristic("Diameter", "mm", "map-1"),),
        analysis_method="capability",
        analysis_method_version=1,
        now=CREATED,
    )
    first = approve(original, approver="Boris", now=CREATED)
    return first, revise(first, creator="Carl", now=REVISED)


def test_retiring_approved_successor_before_supersession_does_not_reactivate_predecessor(
    tmp_path, baseline_revision
):
    first, revision = baseline_revision
    second = approve(revision, approver="Dora", now=REVISED)
    save_baseline(first, directory=tmp_path)
    assert select_stored_baselines(directory=tmp_path) == (first,)
    save_baseline(second, directory=tmp_path)
    assert select_stored_baselines(directory=tmp_path) == (second,)

    retired = retire(second, now=RETIRED)
    save_baseline(retired, directory=tmp_path)
    listing = load_baselines(directory=tmp_path)
    assert listing.problems == ()
    assert listing.manifests == (first, retired)
    assert retired.supersedes == first.ref
    assert select_stored_baselines(directory=tmp_path) == ()
    assert select_stored_baselines(directory=tmp_path, include_retired=True) == (retired,)

    superseded = mark_superseded(first, successor=second)
    save_baseline(superseded, directory=tmp_path)
    assert select_stored_baselines(directory=tmp_path) == ()
    assert select_stored_baselines(
        directory=tmp_path, include_superseded=True, include_retired=True
    ) == (superseded, retired)


def test_revision_that_was_never_approved_does_not_displace_predecessor(baseline_revision):
    first, revision = baseline_revision
    assert select_baselines([first, revision]) == (first,)
    assert select_baselines([first, retire(revision, now=RETIRED)]) == (first,)


def test_retired_approved_successor_hides_predecessor_without_the_store(baseline_revision):
    first, revision = baseline_revision
    second = approve(revision, approver="Dora", now=REVISED)
    retired = retire(second, now=RETIRED)

    assert select_baselines([first, retired]) == ()
    assert select_baselines([first, retired], include_retired=True) == (retired,)
