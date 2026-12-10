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
