"""The recipe store's write lock goes through the shared exclusive_file_lock helper (#948)."""

from dataclasses import replace
import contextlib
import os

import pytest

from metroliza.recipes import storage
from metroliza.recipes.builtin_recipes import REPORTS_EXCEL_MAIN, builtin_binding
from metroliza.recipes.contracts import RecipeError
from metroliza.recipes.storage import RecipeStore, copy_recipe
from metroliza.shared.exclusive_file_lock import exclusive_file_lock


def seed(tmp_path):
    store = RecipeStore(tmp_path / "private")
    item = copy_recipe(REPORTS_EXCEL_MAIN, builtin_binding(REPORTS_EXCEL_MAIN,
        str(tmp_path / "input"), str(tmp_path / "output.xlsx")), name="PRIVATE_NAME")
    saved = store.save(item.definition, item.binding, expected_revision=None)
    return store, saved


def test_a_save_while_another_holder_has_the_lock_is_busy_and_changes_nothing(tmp_path):
    store, first = seed(tmp_path)
    path = store.root / f"{first.definition.recipe_id}.json"
    before = path.read_bytes()

    with exclusive_file_lock(store.root / ".write.lock", timeout_seconds=0):
        with pytest.raises(RecipeError, match="store_busy"):
            store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)
    assert path.read_bytes() == before

    second = store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)
    assert second.binding.revision == 2


def test_an_error_inside_the_lock_still_releases_it(tmp_path, monkeypatch):
    store, first = seed(tmp_path)

    def fail_replace(*_args):
        raise OSError("synthetic interruption")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_replace)
        with pytest.raises(OSError, match="synthetic interruption"):
            store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)

    with exclusive_file_lock(store.root / ".write.lock", timeout_seconds=0):
        pass


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_symlinked_lock_file_is_an_unsafe_store(tmp_path):
    store, first = seed(tmp_path)
    lock = store.root / ".write.lock"
    lock.unlink()
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    lock.symlink_to(target)

    with pytest.raises(RecipeError, match="unsafe_store"):
        store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)


@pytest.mark.skipif(os.name == "nt", reason="hard-link checks of the lock file are POSIX-only here")
def test_a_hard_linked_lock_file_is_an_unsafe_store(tmp_path):
    store, first = seed(tmp_path)
    os.link(store.root / ".write.lock", tmp_path / "second-name")

    with pytest.raises(RecipeError, match="unsafe_store"):
        store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)


def test_the_write_lock_is_taken_through_the_shared_helper_without_waiting(tmp_path, monkeypatch):
    store, first = seed(tmp_path)
    events = []

    @contextlib.contextmanager
    def recording(path, *, timeout_seconds):
        events.append(("enter", path, timeout_seconds))
        try:
            yield
        finally:
            events.append(("exit",))

    monkeypatch.setitem(storage.RecipeStore._lock.__wrapped__.__globals__, "exclusive_file_lock", recording)
    store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)

    assert events == [("enter", store.root / ".write.lock", 0), ("exit",)]


@pytest.mark.skipif(os.name == "nt", reason="opening a folder as a file fails differently on Windows")
def test_a_lock_file_that_cannot_be_opened_is_an_unsafe_store_not_a_raw_os_error(tmp_path):
    store, first = seed(tmp_path)
    lock = store.root / ".write.lock"
    lock.unlink()
    lock.mkdir()

    with pytest.raises(RecipeError, match="unsafe_store"):
        store.save(first.definition, replace(first.binding, name="Changed"), expected_revision=1)
