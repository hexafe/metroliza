"""The diagnostic store's lock goes through the shared exclusive_file_lock helper (#948)."""

import contextlib
import os

import pytest

from metroliza.shared import diagnostic_store
from metroliza.shared.exclusive_file_lock import FileLockUnsafe


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "store"
    folder.mkdir(mode=0o700)
    return folder


@pytest.fixture
def short_timeout(monkeypatch):
    monkeypatch.setattr(diagnostic_store, "LOCK_TIMEOUT_SECONDS", 0.05)


def test_a_second_holder_is_refused_until_the_first_releases(root, short_timeout):
    first = diagnostic_store._StoreLock(root)
    second = diagnostic_store._StoreLock(root)

    assert first.acquire() is True
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()


def test_release_is_idempotent_and_the_lock_can_be_taken_again(root, short_timeout):
    lock = diagnostic_store._StoreLock(root)

    assert lock.acquire() is True
    lock.release()
    lock.release()
    assert lock.acquire() is True
    lock.release()


def test_acquiring_twice_on_one_object_is_refused_without_losing_the_held_lock(root, short_timeout):
    lock = diagnostic_store._StoreLock(root)
    other = diagnostic_store._StoreLock(root)

    assert lock.acquire() is True
    assert lock.acquire() is False
    assert other.acquire() is False
    lock.release()
    assert other.acquire() is True
    other.release()


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_symlinked_lock_file_is_refused(root, tmp_path, short_timeout):
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    (root / diagnostic_store._LOCK_NAME).symlink_to(target)

    assert diagnostic_store._StoreLock(root).acquire() is False


def test_the_store_lock_is_taken_through_the_shared_helper(root, monkeypatch):
    calls = []

    @contextlib.contextmanager
    def refusing(path, *, timeout_seconds):
        calls.append((path, timeout_seconds))
        raise FileLockUnsafe("refused for the test")
        yield  # pragma: no cover

    monkeypatch.setitem(diagnostic_store._StoreLock.acquire.__globals__, "exclusive_file_lock", refusing)

    assert diagnostic_store._StoreLock(root).acquire() is False
    assert calls == [(root / diagnostic_store._LOCK_NAME, diagnostic_store.LOCK_TIMEOUT_SECONDS)]


def test_a_taken_lock_is_released_through_the_shared_helper_exactly_once(root, monkeypatch):
    events = []

    @contextlib.contextmanager
    def recording(path, *, timeout_seconds):
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    monkeypatch.setitem(diagnostic_store._StoreLock.acquire.__globals__, "exclusive_file_lock", recording)
    lock = diagnostic_store._StoreLock(root)

    assert lock.acquire() is True
    assert events == ["enter"]
    lock.release()
    assert events == ["enter", "exit"]
    lock.release()
    assert events == ["enter", "exit"]
