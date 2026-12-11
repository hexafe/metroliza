from metroliza.analytics.baseline_manifest import retire
from metroliza.app.baseline_store import (
    StoreProblem,
    load_baselines,
    save_baseline,
    select_stored_baselines,
)
from tests.test_baseline_store import T3, approved, next_approved


def test_corrupt_newer_version_does_not_reactivate_older_approval(tmp_path):
    first = approved()
    other = approved()
    second = next_approved(first)
    save_baseline(first, directory=tmp_path)
    save_baseline(other, directory=tmp_path)
    save_baseline(second, directory=tmp_path)
    path = save_baseline(retire(second, now=T3), directory=tmp_path)
    path.write_bytes(path.read_bytes()[:-1])

    listing = load_baselines(directory=tmp_path)
    assert set(item.ref for item in listing.manifests) == {first.ref, other.ref}
    assert listing.problems == (StoreProblem(path.name, "The JSON text is invalid."),)
    assert select_stored_baselines(directory=tmp_path) == (other,)


def test_corrupt_older_version_does_not_hide_newer_approval(tmp_path):
    first = approved()
    second = next_approved(first)
    path = save_baseline(first, directory=tmp_path)
    save_baseline(second, directory=tmp_path)
    path.write_bytes(b"{")

    assert select_stored_baselines(directory=tmp_path) == (second,)


def test_corrupt_file_without_store_name_does_not_hide_approval(tmp_path):
    first = approved()
    save_baseline(first, directory=tmp_path)
    (tmp_path / "unidentified.json").write_bytes(b"{")

    assert load_baselines(directory=tmp_path).problems == ()
    assert select_stored_baselines(directory=tmp_path) == (first,)


def test_a_cut_short_listing_withholds_every_approval(tmp_path, monkeypatch):
    first = approved()
    other = approved()
    save_baseline(first, directory=tmp_path)
    save_baseline(other, directory=tmp_path)
    save_baseline(next_approved(first), directory=tmp_path)
    monkeypatch.setitem(select_stored_baselines.__globals__, "_MAX_LISTED_FILES", 2)

    listing = load_baselines(directory=tmp_path)
    assert len(listing.manifests) == 2
    assert listing.problems == (StoreProblem(tmp_path.name, "Only the first 2 files were read."),)
    assert select_stored_baselines(directory=tmp_path) == ()


def test_a_higher_version_problem_keeps_requested_history_and_withholds_on_a_corrupt_draft(tmp_path):
    first = approved()
    second = next_approved(first)
    save_baseline(first, directory=tmp_path)
    save_baseline(second, directory=tmp_path)
    retired = retire(second, now=T3)
    stored = save_baseline(retired, directory=tmp_path)
    # A newer (draft) version 3 whose file cannot be read.
    (tmp_path / stored.name.replace("-v2.json", "-v3.json")).write_bytes(b"{")

    assert select_stored_baselines(directory=tmp_path) == ()
    assert select_stored_baselines(directory=tmp_path, include_retired=True) == (retired,)
