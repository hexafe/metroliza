import os
from pathlib import Path
import re
import stat
import subprocess

import pytest

from metroliza.shared import staging_directories
from metroliza.shared.staging_directories import make_staging_directory, staging_directory

SRC = Path(__file__).resolve().parents[1] / "src" / "metroliza"


def _access_list(path):
    listed = subprocess.run(["icacls", str(path)], capture_output=True, text=True, errors="replace", check=True).stdout
    # The first entry follows the path; the last line is a summary.
    return sorted(re.findall(r"\S[^\r\n]*:\([^\r\n]*\)", listed.replace(str(path), " ")))


def test_staging_folders_are_created_next_to_the_target(tmp_path):
    made = make_staging_directory(tmp_path, prefix=".a-", suffix=".saving")
    with staging_directory(tmp_path, prefix=".b-") as name:
        staged = Path(name)
        assert made.parent == staged.parent == tmp_path
        assert made.name.startswith(".a-") and made.name.endswith(".saving")
        assert staged.name.startswith(".b-") and staged.is_dir()
        if os.name != "nt":
            assert {stat.S_IMODE(path.stat().st_mode) for path in (made, staged)} == {0o700}
    assert not staged.exists() and made.is_dir()


def test_failed_recreation_leaves_no_staging_folder(tmp_path, monkeypatch):
    def fail(_directory):
        raise PermissionError("synthetic")

    monkeypatch.setattr(staging_directories, "_inherit_parent_access", fail)
    with pytest.raises(PermissionError, match="synthetic"):
        staging_directory(tmp_path, prefix=".b-")
    with pytest.raises(PermissionError, match="synthetic"):
        make_staging_directory(tmp_path, prefix=".a-")
    assert list(tmp_path.iterdir()) == []


def test_recreation_outlasts_a_short_hold(monkeypatch):
    attempts = []

    def held_twice(directory):
        attempts.append(directory)
        if len(attempts) < 3:
            raise PermissionError("held")

    monkeypatch.setattr(staging_directories.time, "sleep", lambda _seconds: None)
    staging_directories._retry_while_held(held_twice, "folder")
    assert attempts == ["folder"] * 3


@pytest.mark.skipif(os.name != "nt", reason="Windows access lists")
def test_published_file_keeps_the_access_of_a_shared_folder(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    subprocess.run(["icacls", str(shared), "/grant", "*S-1-1-0:(OI)(CI)(RX)"], capture_output=True, check=True)
    plain = shared / "plain.html"
    plain.write_text("x", encoding="utf-8")
    expected = _access_list(plain)
    assert expected

    with staging_directory(shared, prefix=".b-") as name:
        (Path(name) / "report.html").write_text("x", encoding="utf-8")
        os.replace(Path(name) / "report.html", shared / "report.html")
    made = make_staging_directory(shared, prefix=".a-")
    (made / "copy.sqlite").write_text("x", encoding="utf-8")
    os.replace(made / "copy.sqlite", shared / "copy.sqlite")

    assert _access_list(shared / "report.html") == expected
    assert _access_list(shared / "copy.sqlite") == expected


def test_results_are_not_staged_in_owner_only_folders():
    # Scratch that never becomes a result may use tempfile next to the target.
    scratch_only = {"exporting/export_backends.py", "exporting/xlsx_parallel_package.py",
                    "shared/staging_directories.py", "app/windows_candidate_ocr_check.py"}
    found = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if re.search(r"(?:TemporaryDirectory|mkdtemp)\([^)]*\bdir=", path.read_text(encoding="utf-8"))
    }
    assert found == scratch_only
