from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import stat

import pytest

from metroliza.analytics.baseline_manifest import (
    MAX_MANIFEST_BYTES,
    BaselineCharacteristic,
    BaselineError,
    BaselineStatus,
    BaselineValidationError,
    approve,
    create_draft,
    dump_baseline_manifest,
    edit_draft,
    mark_superseded,
    retire,
    revise,
)
from metroliza.app import baseline_store
from metroliza.app.baseline_store import (
    BaselineStoreConflict,
    StoreListing,
    load_baselines,
    revise_stored,
    save_baseline,
    select_stored_baselines,
)

T0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)
T3 = datetime(2026, 12, 4, 8, 0, 0, tzinfo=timezone.utc)


def draft(**overrides):
    values = dict(
        creator="Anna",
        data_mode="reference_only",
        dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        characteristics=(BaselineCharacteristic("Diameter", "mm", "map-1"),),
        analysis_method="capability",
        analysis_method_version=1,
        now=T0,
    )
    values.update(overrides)
    return create_draft(**values)


def approved(**overrides):
    return approve(draft(**overrides), approver="Boris", now=T1)


def next_approved(previous, *, creator="Carl", approver="Dora"):
    return approve(revise(previous, creator=creator, now=T2), approver=approver, now=T3)


def names(directory: Path) -> list[str]:
    return sorted(item.name for item in directory.iterdir())


# ------------------------------------------------------------------ save and load


def test_saved_baseline_is_loaded_back_from_a_named_file(tmp_path):
    manifest = approved()
    path = save_baseline(manifest, directory=tmp_path / "store")

    assert path == tmp_path / "store" / f"{manifest.baseline_id}-v1.json"
    assert path.read_bytes() == dump_baseline_manifest(manifest)
    assert names(tmp_path / "store") == [path.name]  # no temporary file is left behind
    listing = load_baselines(directory=tmp_path / "store")
    assert isinstance(listing, StoreListing)
    assert listing.manifests == (manifest,) and listing.problems == ()
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "store").stat().st_mode) == 0o700


def test_default_directory_is_the_baselines_folder_of_the_local_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(baseline_store, "local_metroliza_directory", lambda: tmp_path)
    manifest = approved()
    assert save_baseline(manifest) == tmp_path / "baselines" / f"{manifest.baseline_id}-v1.json"
    assert load_baselines().manifests == (manifest,)
    assert select_stored_baselines() == (manifest,)


def test_missing_directory_gives_an_empty_listing(tmp_path):
    assert load_baselines(directory=tmp_path / "absent") == StoreListing((), ())
    (tmp_path / "plain-file").write_bytes(b"x")
    assert load_baselines(directory=tmp_path / "plain-file") == StoreListing((), ())


def test_resaving_identical_bytes_is_idempotent(tmp_path):
    manifest = approved()
    path = save_baseline(manifest, directory=tmp_path)
    before = path.stat()
    assert save_baseline(manifest, directory=tmp_path) == path
    after = path.stat()
    assert (before.st_mtime_ns, before.st_ino) == (after.st_mtime_ns, after.st_ino)
    assert names(tmp_path) == [path.name]


def test_save_requires_a_manifest(tmp_path):
    for bad in (None, "x", {"baseline_id": "a" * 32}):
        with pytest.raises(BaselineValidationError):
            save_baseline(bad, directory=tmp_path)
    assert names(tmp_path) == []


def test_stray_temporary_file_is_ignored_by_load(tmp_path):
    manifest = approved()
    save_baseline(manifest, directory=tmp_path)
    (tmp_path / ".baseline-crashed.tmp").write_bytes(b'{"half": ')
    (tmp_path / f"{manifest.baseline_id}-v1.json.tmp").write_bytes(b"{")
    (tmp_path / "notes.json").write_bytes(b"not a baseline")
    listing = load_baselines(directory=tmp_path)
    assert listing.manifests == (manifest,) and listing.problems == ()


def test_failed_write_keeps_the_old_file_and_removes_the_temporary_file(tmp_path, monkeypatch):
    pending = draft()
    path = save_baseline(pending, directory=tmp_path)
    original = path.read_bytes()

    def broken_replace(source, target):
        raise OSError("disk full")

    monkeypatch.setattr(baseline_store.os, "replace", broken_replace)
    with pytest.raises(OSError):
        save_baseline(edit_draft(pending, analysis_method="other"), directory=tmp_path)
    assert path.read_bytes() == original
    assert names(tmp_path) == [path.name]


# ------------------------------------------------------------------ overwrite rules


def test_a_draft_may_be_replaced_by_an_edited_draft_and_by_its_approved_form(tmp_path):
    first = draft()
    path = save_baseline(first, directory=tmp_path)
    edited = edit_draft(first, analysis_method="other")
    save_baseline(edited, directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests == (edited,)
    final = approve(edited, approver="Boris", now=T1)
    assert save_baseline(final, directory=tmp_path) == path
    assert load_baselines(directory=tmp_path).manifests == (final,)


def test_a_draft_can_be_retired_without_changing_its_content_and_then_stays_final(tmp_path):
    first = draft()
    save_baseline(first, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="content"):
        save_baseline(retire(edit_draft(first, analysis_method="other"), now=T2), directory=tmp_path)
    gone = retire(first, now=T2)
    save_baseline(gone, directory=tmp_path)
    for later in (first, approve(first, approver="Boris", now=T1)):
        with pytest.raises(BaselineStoreConflict):
            save_baseline(later, directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests == (gone,)


def test_a_draft_cannot_become_a_superseded_or_approved_retired_copy(tmp_path):
    first = draft()
    save_baseline(first, directory=tmp_path)
    ready = approved(baseline_id=first.baseline_id)
    with pytest.raises(BaselineStoreConflict, match="retired"):
        save_baseline(retire(ready, now=T2), directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests == (first,)


def test_an_approved_baseline_is_not_replaced_by_a_draft_or_other_content(tmp_path):
    first = approved()
    path = save_baseline(first, directory=tmp_path)
    original = path.read_bytes()
    as_draft = draft(baseline_id=first.baseline_id)
    other_content = approve(
        edit_draft(draft(baseline_id=first.baseline_id), analysis_method="other"),
        approver="Boris",
        now=T1,
    )
    other_approver = approve(draft(baseline_id=first.baseline_id), approver="Eva", now=T1)
    for attempt, message in (
        (as_draft, "draft"),
        (other_content, "content"),
        (other_approver, "cannot become|approval"),
    ):
        with pytest.raises(BaselineStoreConflict, match=message):
            save_baseline(attempt, directory=tmp_path)
    assert path.read_bytes() == original


def test_an_approved_baseline_cannot_be_replaced_by_an_edited_draft_at_the_same_version(tmp_path):
    first = approved()
    second = next_approved(first)
    save_baseline(first, directory=tmp_path)
    save_baseline(second, directory=tmp_path)
    different_draft = edit_draft(revise(first, creator="Eva", now=T2), analysis_method="other")
    with pytest.raises(BaselineStoreConflict):
        save_baseline(different_draft, directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests == (first, second)


def test_only_lifecycle_changes_with_an_equal_digest_replace_an_approved_baseline(tmp_path):
    first = approved()
    second = next_approved(first)
    superseded = mark_superseded(first, successor=second)
    retired = retire(superseded, now=T3)
    save_baseline(first, directory=tmp_path)
    save_baseline(second, directory=tmp_path)

    save_baseline(superseded, directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests[0] == superseded
    save_baseline(retired, directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests[0] == retired

    direct = approved()
    save_baseline(direct, directory=tmp_path)
    save_baseline(retire(direct, now=T2), directory=tmp_path)
    assert direct.baseline_id in {item.baseline_id for item in load_baselines(directory=tmp_path).manifests}


def test_a_stored_superseded_or_retired_copy_is_never_downgraded(tmp_path):
    first = approved()
    second = next_approved(first)
    superseded = mark_superseded(first, successor=second)
    save_baseline(first, directory=tmp_path)
    save_baseline(second, directory=tmp_path)
    save_baseline(superseded, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="cannot become"):
        save_baseline(first, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="draft"):
        save_baseline(draft(baseline_id=first.baseline_id), directory=tmp_path)
    retired = retire(superseded, now=T3)
    save_baseline(retired, directory=tmp_path)
    for older in (first, superseded):
        with pytest.raises(BaselineStoreConflict, match="cannot become"):
            save_baseline(older, directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests == (retired, second)


def test_the_approval_record_of_a_stored_baseline_cannot_change_in_a_lifecycle_save(tmp_path):
    first = approved()
    save_baseline(first, directory=tmp_path)
    reapproved = approve(draft(baseline_id=first.baseline_id), approver="Eva", now=T1)
    assert reapproved.content_digest == first.content_digest  # same content, other approver
    with pytest.raises(BaselineStoreConflict, match="approval record"):
        save_baseline(retire(reapproved, now=T3), directory=tmp_path)
    assert load_baselines(directory=tmp_path).manifests == (first,)


# ------------------------------------------------------------------ fork and gap prevention


def test_a_new_version_needs_a_stored_approved_predecessor(tmp_path):
    first = approved()
    second_draft = revise(first, creator="Carl", now=T2)
    with pytest.raises(BaselineStoreConflict, match="version 1"):
        save_baseline(second_draft, directory=tmp_path)
    save_baseline(draft(baseline_id=first.baseline_id), directory=tmp_path)  # only a draft v1
    with pytest.raises(BaselineStoreConflict, match="version 1"):
        save_baseline(second_draft, directory=tmp_path)
    assert [item.name for item in tmp_path.iterdir()] == [f"{first.baseline_id}-v1.json"]

    save_baseline(first, directory=tmp_path)
    save_baseline(second_draft, directory=tmp_path)
    assert names(tmp_path) == [f"{first.baseline_id}-v1.json", f"{first.baseline_id}-v2.json"]


def test_a_version_gap_is_refused(tmp_path):
    first = approved()
    third = next_approved(next_approved(first))
    save_baseline(first, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="version 2"):
        save_baseline(third, directory=tmp_path)


def test_the_predecessor_may_already_be_superseded_or_retired(tmp_path):
    first = approved()
    second = next_approved(first)
    save_baseline(first, directory=tmp_path)
    save_baseline(retire(first, now=T2), directory=tmp_path)
    save_baseline(second, directory=tmp_path)
    assert [item.version for item in load_baselines(directory=tmp_path).manifests] == [1, 2]


def test_an_unreadable_predecessor_or_same_name_file_is_a_conflict_not_an_overwrite(tmp_path):
    first = approved()
    second = next_approved(first)
    (tmp_path / f"{first.baseline_id}-v1.json").write_bytes(b"{broken")
    with pytest.raises(BaselineStoreConflict, match="cannot be used"):
        save_baseline(second, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="cannot be used"):
        save_baseline(first, directory=tmp_path)
    assert (tmp_path / f"{first.baseline_id}-v1.json").read_bytes() == b"{broken"


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_symbolic_link_at_the_target_name_is_never_followed_or_replaced(tmp_path):
    first = approved()
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"precious")
    store = tmp_path / "store"
    store.mkdir()
    (store / f"{first.baseline_id}-v1.json").symlink_to(outside)
    with pytest.raises(BaselineStoreConflict):
        save_baseline(first, directory=store)
    assert outside.read_bytes() == b"precious"


# ------------------------------------------------------------------ problems listing


def test_a_file_whose_name_disagrees_with_its_content_is_a_problem(tmp_path):
    first = approved()
    second = next_approved(first)
    data = dump_baseline_manifest(first)
    (tmp_path / f"{first.baseline_id}-v2.json").write_bytes(data)  # wrong version
    (tmp_path / f"{'f' * 32}-v1.json").write_bytes(data)  # wrong id
    save_baseline(first, directory=tmp_path)
    listing = load_baselines(directory=tmp_path)
    assert listing.manifests == (first,)
    assert [problem.name for problem in listing.problems] == sorted(
        [f"{first.baseline_id}-v2.json", f"{'f' * 32}-v1.json"]
    )
    assert all("does not match" in problem.reason for problem in listing.problems)
    assert second.version == 2  # the mismatching copy did not become version 2


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_symbolic_link_is_skipped_and_reported(tmp_path):
    first = approved()
    real = tmp_path / "elsewhere" / "real.json"
    real.parent.mkdir()
    real.write_bytes(dump_baseline_manifest(first))
    store = tmp_path / "store"
    store.mkdir()
    (store / f"{first.baseline_id}-v1.json").symlink_to(real)
    listing = load_baselines(directory=store)
    assert listing.manifests == ()
    assert [problem.name for problem in listing.problems] == [f"{first.baseline_id}-v1.json"]
    assert "symbolic link" in listing.problems[0].reason


def test_an_oversize_file_is_a_problem_and_is_not_read_in_full(tmp_path):
    name = f"{'a' * 32}-v1.json"
    (tmp_path / name).write_bytes(b"x" * (MAX_MANIFEST_BYTES + 1))
    listing = load_baselines(directory=tmp_path)
    assert listing.manifests == ()
    assert listing.problems[0].name == name and "larger than" in listing.problems[0].reason


def test_a_tampered_approved_file_is_listed_as_a_problem(tmp_path):
    first = approved()
    path = save_baseline(first, directory=tmp_path)
    tampered = path.read_bytes().replace(b'"analysis_method":"capability"', b'"analysis_method":"other"')
    assert tampered != path.read_bytes()
    path.write_bytes(tampered)
    listing = load_baselines(directory=tmp_path)
    assert listing.manifests == ()
    assert listing.problems[0].name == path.name and "digest" in listing.problems[0].reason
    assert select_stored_baselines(directory=tmp_path) == ()
    with pytest.raises(BaselineStoreConflict):
        save_baseline(first, directory=tmp_path)


def test_corrupt_unsupported_and_foreign_files_never_raise(tmp_path):
    good = approved()
    save_baseline(good, directory=tmp_path)
    (tmp_path / f"{'1' * 32}-v1.json").write_bytes(b"\xff\xfe not json")
    unsupported = dump_baseline_manifest(good).replace(b'"format_version":1', b'"format_version":9')
    (tmp_path / f"{'2' * 32}-v1.json").write_bytes(unsupported)
    (tmp_path / f"{'3' * 32}-v1.json").mkdir()
    listing = load_baselines(directory=tmp_path)
    assert listing.manifests == (good,)
    assert [problem.name for problem in listing.problems] == [
        f"{'1' * 32}-v1.json",
        f"{'2' * 32}-v1.json",
        f"{'3' * 32}-v1.json",
    ]
    assert "not supported" in listing.problems[1].reason


# ------------------------------------------------------------------ selection and revision


def test_supersede_then_select_returns_the_successor(tmp_path):
    first = approved()
    second = next_approved(first)
    save_baseline(first, directory=tmp_path)
    assert select_stored_baselines(directory=tmp_path) == (first,)
    save_baseline(second, directory=tmp_path)
    save_baseline(mark_superseded(first, successor=second), directory=tmp_path)
    assert select_stored_baselines(directory=tmp_path) == (second,)
    assert [item.version for item in select_stored_baselines(directory=tmp_path, include_superseded=True)] == [
        1,
        2,
    ]
    save_baseline(retire(second, now=T3), directory=tmp_path)
    assert select_stored_baselines(directory=tmp_path) == ()
    assert len(load_baselines(directory=tmp_path).manifests) == 2  # history stays traceable


def test_revise_stored_builds_the_next_draft_from_the_newest_approved_version(tmp_path):
    first = approved()
    save_baseline(first, directory=tmp_path)
    new_draft = revise_stored(first.baseline_id, directory=tmp_path, creator="Carl", now=T2)
    assert new_draft.version == 2 and new_draft.status is BaselineStatus.DRAFT
    assert new_draft.supersedes == first.ref
    assert names(tmp_path) == [f"{first.baseline_id}-v1.json"]  # revise_stored does not save
    save_baseline(new_draft, directory=tmp_path)
    save_baseline(approve(new_draft, approver="Dora", now=T3), directory=tmp_path)
    third = revise_stored(first.baseline_id, directory=tmp_path, creator="Eva", now=T3)
    assert third.version == 3


def test_two_revisions_of_one_approved_version_cannot_both_be_created(tmp_path):
    first = approved()
    save_baseline(first, directory=tmp_path)
    one = revise_stored(first.baseline_id, directory=tmp_path, creator="Carl", now=T2)
    save_baseline(one, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="already exists"):
        revise_stored(first.baseline_id, directory=tmp_path, creator="Eva", now=T2)
    other = revise(first, creator="Eva", now=T3)
    other = edit_draft(other, analysis_method="other")
    save_baseline(other, directory=tmp_path)  # a draft may still be edited in place
    assert [item.analysis_method for item in load_baselines(directory=tmp_path).manifests][-1] == "other"


def test_revise_stored_refuses_a_hidden_higher_version(tmp_path):
    first = approved()
    save_baseline(first, directory=tmp_path)
    (tmp_path / f"{first.baseline_id}-v2.json").write_bytes(b"{broken")
    with pytest.raises(BaselineStoreConflict, match="already exists"):
        revise_stored(first.baseline_id, directory=tmp_path, creator="Carl", now=T2)


def test_revise_stored_needs_an_approved_stored_version_and_a_valid_id(tmp_path):
    pending = draft()
    save_baseline(pending, directory=tmp_path)
    with pytest.raises(BaselineStoreConflict, match="No approved"):
        revise_stored(pending.baseline_id, directory=tmp_path, creator="Carl", now=T2)
    with pytest.raises(BaselineStoreConflict, match="No approved"):
        revise_stored("e" * 32, directory=tmp_path, creator="Carl", now=T2)
    for bad in ("short", "A" * 32, None, 5):
        with pytest.raises(BaselineValidationError):
            revise_stored(bad, directory=tmp_path, creator="Carl", now=T2)


def test_all_store_errors_are_baseline_errors():
    assert issubclass(BaselineStoreConflict, BaselineError)
