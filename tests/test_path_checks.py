import errno
from pathlib import Path

import pytest

from metroliza.shared.path_checks import path_exists, path_is_dir, path_is_file

CHECKS = (path_exists, path_is_file, path_is_dir)


def test_checks_classify_existing_paths(tmp_path):
    file = tmp_path / "report.pdf"
    file.write_bytes(b"x")
    assert [check(file) for check in CHECKS] == [True, True, False]
    assert [check(str(tmp_path)) for check in CHECKS] == [True, False, True]


@pytest.mark.parametrize("check", CHECKS)
def test_absent_and_unusable_names_are_absent(tmp_path, check):
    file = tmp_path / "report.pdf"
    file.write_bytes(b"x")
    assert not check(tmp_path / "missing")
    assert not check(file / "child")
    assert not check("bad\0name")


@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO, errno.ESTALE])
def test_unreadable_path_is_not_reported_as_absent(monkeypatch, check, code):
    def fail(self, **_kwargs):
        raise OSError(code, "synthetic")

    monkeypatch.setattr(Path, "stat", fail)
    with pytest.raises(OSError) as caught:
        check("share/report.pdf")
    assert caught.value.errno == code


@pytest.mark.parametrize("check", CHECKS)
def test_windows_drive_not_ready_is_absent(monkeypatch, check):
    class NotReady(OSError):
        winerror = 21

    def fail(self, **_kwargs):
        raise NotReady(errno.EACCES, "synthetic")

    monkeypatch.setattr(Path, "stat", fail)
    assert not check("E:/report.pdf")
