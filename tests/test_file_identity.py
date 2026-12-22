import os
from pathlib import Path
import stat
from types import SimpleNamespace

from metroliza.reports.db import SQLiteFileBinding, sqlite_file_identity
from metroliza.shared import file_identity
from metroliza.shared.file_identity import creation_or_change_ns, volume_and_file


def test_open_file_and_path_have_the_same_identity(tmp_path):
    file = tmp_path / "report.pdf"
    file.write_bytes(b"x")
    os.utime(file, ns=(10**18, 10**18))
    with file.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        named = file.stat()
    assert volume_and_file(opened) == volume_and_file(named)
    assert creation_or_change_ns(opened) == creation_or_change_ns(named)


def test_windows_values_match_records_saved_by_python_3_11(monkeypatch):
    monkeypatch.setattr(file_identity, "_WINDOWS", True)
    info = SimpleNamespace(st_dev=0x1234_5678_9ABC_DEF0, st_ino=(7 << 64) + 5, st_birthtime_ns=1, st_ctime_ns=2)
    assert volume_and_file(info) == (0x9ABC_DEF0, 5)
    assert creation_or_change_ns(info) == 1


def test_database_identity_uses_the_same_windows_values(monkeypatch, tmp_path):
    database = tmp_path / "reports.db"
    database.write_bytes(b"x")
    info = SimpleNamespace(st_dev=(3 << 32) + 1, st_ino=(7 << 64) + 5, st_mode=stat.S_IFREG, st_size=1)
    binding = SQLiteFileBinding.capture(database)
    assert binding.identity == volume_and_file(database.stat())
    monkeypatch.setattr(file_identity, "_WINDOWS", True)
    monkeypatch.setattr(Path, "lstat", lambda _path: info)
    assert sqlite_file_identity(database) == (1, 5)
