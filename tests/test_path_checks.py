import errno
import os
from pathlib import Path

import pytest

from metroliza.shared.path_checks import iter_tree, path_exists, path_is_dir, path_is_file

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


def test_iter_tree_lists_everything_in_python_3_11_order(tmp_path):
    for name in ("a/one.pdf", "a/deep/two.pdf", "b/three.pdf", ".hidden/four.pdf"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
    found = list(iter_tree(tmp_path))
    assert sorted(found) == sorted(tmp_path.rglob("*")) and len(found) == len(set(found))
    assert found.index(tmp_path / "a") < found.index(tmp_path / "a/deep") < found.index(tmp_path / "a/deep/two.pdf")
    assert list(iter_tree(tmp_path / "missing")) == list(iter_tree(tmp_path / "a/one.pdf")) == []


def test_iter_tree_does_not_follow_links(tmp_path):
    (tmp_path / "real").mkdir()
    try:
        (tmp_path / "real/loop").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are unavailable")
    assert sorted(iter_tree(tmp_path)) == [tmp_path / "real", tmp_path / "real/loop"]


@pytest.mark.parametrize("error, skipped", [(PermissionError(errno.EACCES, "x"), True), (OSError(errno.EIO, "x"), False)])
def test_iter_tree_skips_only_denied_folders(tmp_path, monkeypatch, error, skipped):
    for name in ("good", "bad"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "report.pdf").write_bytes(b"x")
    scandir = os.scandir

    def scan(folder):
        if Path(folder).name == "bad":
            raise error
        return scandir(folder)

    monkeypatch.setattr(os, "scandir", scan)
    if skipped:
        assert tmp_path / "good/report.pdf" in list(iter_tree(tmp_path))
    else:
        with pytest.raises(OSError) as caught:
            list(iter_tree(tmp_path))
        assert caught.value is error
