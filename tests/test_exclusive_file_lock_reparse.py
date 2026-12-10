"""The shared lock refuses a lock path that is a symbolic link or Windows reparse point (#948)."""

import os
import stat
from types import SimpleNamespace

import pytest

from metroliza.shared import diagnostic_store, exclusive_file_lock as lock_module
from metroliza.shared.exclusive_file_lock import FileLockUnsafe, exclusive_file_lock, is_reparse_or_link

REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _as_reparse_point(metadata):
    fields = ("st_mode", "st_dev", "st_ino", "st_nlink", "st_uid", "st_size")
    return SimpleNamespace(st_file_attributes=REPARSE, **{name: getattr(metadata, name) for name in fields})


def test_a_lock_path_reported_as_a_reparse_point_is_refused_and_never_opened(tmp_path, monkeypatch):
    path = tmp_path / "store.lock"
    path.write_bytes(b"")
    real_lstat = os.lstat

    def lstat(target, *args, **kwargs):
        metadata = real_lstat(target, *args, **kwargs)
        return _as_reparse_point(metadata) if os.fspath(target) == os.fspath(path) else metadata

    def no_open(*_args, **_kwargs):
        raise AssertionError("a reparse point must be refused before it is opened")

    monkeypatch.setattr(lock_module.os, "lstat", lstat)
    monkeypatch.setattr(lock_module, "_try_lock", no_open)
    monkeypatch.setattr(lock_module.os, "open", no_open)

    with pytest.raises(FileLockUnsafe, match="link"):
        with exclusive_file_lock(path, timeout_seconds=0):
            pass


def test_a_path_that_turns_into_a_reparse_point_while_opening_is_refused_and_its_handle_closed(
    tmp_path, monkeypatch
):
    path = tmp_path / "store.lock"
    real_lstat, real_open, real_close = os.lstat, os.open, os.close
    opened, closed = [], []

    def lstat(target, *args, **kwargs):
        metadata = real_lstat(target, *args, **kwargs)
        # Plain before the open, a reparse point after it.
        return _as_reparse_point(metadata) if opened and os.fspath(target) == os.fspath(path) else metadata

    def open_(target, *args, **kwargs):
        descriptor = real_open(target, *args, **kwargs)
        if os.fspath(target) == os.fspath(path):
            opened.append(descriptor)
        return descriptor

    def close(descriptor):
        closed.append(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(lock_module.os, "lstat", lstat)
    monkeypatch.setattr(lock_module.os, "open", open_)
    monkeypatch.setattr(lock_module.os, "close", close)

    with pytest.raises(FileLockUnsafe, match="link"):
        with exclusive_file_lock(path, timeout_seconds=0):
            pass
    assert len(opened) == 1 and opened[0] in closed


def test_a_plain_lock_file_is_still_taken_and_released(tmp_path):
    path = tmp_path / "store.lock"

    with exclusive_file_lock(path, timeout_seconds=0):
        pass
    with exclusive_file_lock(path, timeout_seconds=0):
        pass


def test_a_real_symbolic_link_as_the_lock_path_is_refused(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    path = tmp_path / "store.lock"
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("this account may not create symbolic links")

    with pytest.raises(FileLockUnsafe):
        with exclusive_file_lock(path, timeout_seconds=0):
            pass


def test_reparse_detection_matches_link_and_attribute_cases(tmp_path):
    plain = os.lstat(tmp_path)
    assert is_reparse_or_link(plain) is False
    assert is_reparse_or_link(_as_reparse_point(plain)) is True
    assert is_reparse_or_link(SimpleNamespace(st_mode=stat.S_IFLNK)) is True
    assert diagnostic_store._is_reparse_or_link is is_reparse_or_link
