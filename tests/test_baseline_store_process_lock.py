from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from metroliza.analytics.baseline_manifest import (
    BaselineCharacteristic,
    approve,
    create_draft,
    dump_baseline_manifest,
)
from metroliza.app import baseline_store
from metroliza.app.baseline_store import (
    BaselineStoreConflict,
    BaselineStoreWriteError,
    discard_draft,
    load_baselines,
    save_baseline,
)
from metroliza.shared.exclusive_file_lock import (
    FileLockError,
    FileLockTimeout,
    FileLockUnsafe,
    exclusive_file_lock,
)

T0 = datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc)
LOCK_NAME = ".baseline-store.lock"
BUSY_MESSAGE = "Another Metroliza window or command is saving baselines in this folder"
SRC = Path(__file__).resolve().parents[1] / "src"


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


def approved():
    return approve(draft(), approver="Boris", now=T1)


def snapshot(directory: Path) -> dict[str, bytes]:
    return {item.name: item.read_bytes() for item in directory.iterdir() if item.name != LOCK_NAME}


@pytest.fixture
def short_timeout(monkeypatch):
    monkeypatch.setattr(baseline_store, "_LOCK_TIMEOUT_SECONDS", 0.15)


# ------------------------------------------------------------------ helper


def test_lock_can_be_taken_and_taken_again_after_release(tmp_path):
    path = tmp_path / "x.lock"
    with exclusive_file_lock(path, timeout_seconds=0.5):
        assert path.is_file()
    with exclusive_file_lock(path, timeout_seconds=0.5):
        pass


def test_second_handle_on_the_same_path_times_out_and_leaves_the_first_lock_intact(tmp_path):
    path = tmp_path / "x.lock"
    with exclusive_file_lock(path, timeout_seconds=0.5):
        started = time.monotonic()
        with pytest.raises(FileLockTimeout):
            with exclusive_file_lock(path, timeout_seconds=0.1):
                pytest.fail("the lock must not be granted twice")
        assert time.monotonic() - started >= 0.1
        with pytest.raises(FileLockTimeout):  # the failed attempt did not release the holder's lock
            with exclusive_file_lock(path, timeout_seconds=0):
                pytest.fail("the lock must not be granted twice")
    with exclusive_file_lock(path, timeout_seconds=0.5):  # and the timeout left no stray hold
        pass


def test_lock_is_released_when_the_block_raises(tmp_path):
    path = tmp_path / "x.lock"
    with pytest.raises(RuntimeError):
        with exclusive_file_lock(path, timeout_seconds=0.5):
            raise RuntimeError("boom")
    with exclusive_file_lock(path, timeout_seconds=0.5):
        pass


def test_timeout_and_unsafe_errors_are_oserrors():
    assert issubclass(FileLockTimeout, FileLockError) and issubclass(FileLockUnsafe, FileLockError)
    assert issubclass(FileLockError, OSError)


def test_a_directory_in_place_of_the_lock_file_is_unsafe(tmp_path):
    (tmp_path / "x.lock").mkdir()
    with pytest.raises(FileLockUnsafe):
        with exclusive_file_lock(tmp_path / "x.lock", timeout_seconds=0.1):
            pytest.fail("a directory is not a lock file")


def test_a_missing_parent_folder_is_reported_as_unsafe(tmp_path):
    with pytest.raises(FileLockUnsafe):
        with exclusive_file_lock(tmp_path / "absent" / "x.lock", timeout_seconds=0.1):
            pytest.fail("the folder does not exist")


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_symbolic_link_in_place_of_the_lock_file_is_not_followed(tmp_path):
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (tmp_path / "x.lock").symlink_to(victim)
    with pytest.raises(FileLockUnsafe):
        with exclusive_file_lock(tmp_path / "x.lock", timeout_seconds=0.1):
            pytest.fail("a link is not a lock file")
    assert victim.read_bytes() == b"keep"


@pytest.mark.skipif(os.name == "nt", reason="hard-link count check is exercised on POSIX")
def test_a_lock_file_with_another_hard_link_is_unsafe(tmp_path):
    path = tmp_path / "x.lock"
    path.write_bytes(b"")
    os.link(path, tmp_path / "other")
    with pytest.raises(FileLockUnsafe):
        with exclusive_file_lock(path, timeout_seconds=0.1):
            pytest.fail("a shared inode is not a private lock file")


# ------------------------------------------------------------------ store


def test_save_and_discard_fail_cleanly_while_another_holder_has_the_lock(tmp_path, short_timeout):
    existing = draft()
    save_baseline(existing, directory=tmp_path)
    before = snapshot(tmp_path)
    new_manifest = approved()

    with exclusive_file_lock(tmp_path / LOCK_NAME, timeout_seconds=1):
        with pytest.raises(BaselineStoreWriteError, match=BUSY_MESSAGE) as saved:
            save_baseline(new_manifest, directory=tmp_path)
        with pytest.raises(BaselineStoreWriteError, match=BUSY_MESSAGE):
            discard_draft(existing.baseline_id, 1, directory=tmp_path)
    assert "Nothing was changed" in str(saved.value) and "Try again" in str(saved.value)
    assert snapshot(tmp_path) == before

    save_baseline(new_manifest, directory=tmp_path)  # the lock is free again
    discard_draft(existing.baseline_id, 1, directory=tmp_path)
    assert not (tmp_path / f"{existing.baseline_id}-v1.json").exists()


def test_an_unusable_lock_file_is_a_write_error_that_changes_nothing(tmp_path, short_timeout):
    (tmp_path / LOCK_NAME).mkdir()
    with pytest.raises(BaselineStoreWriteError, match="cannot be locked"):
        save_baseline(approved(), directory=tmp_path)
    assert [item.name for item in tmp_path.iterdir()] == [LOCK_NAME]


def test_loading_ignores_the_lock_file_and_does_not_wait_for_the_lock(tmp_path, short_timeout):
    manifest = approved()
    save_baseline(manifest, directory=tmp_path)
    assert (tmp_path / LOCK_NAME).is_file()
    with exclusive_file_lock(tmp_path / LOCK_NAME, timeout_seconds=1):
        listing = load_baselines(directory=tmp_path)
    assert listing.manifests == (manifest,) and listing.problems == ()


def test_the_store_folder_is_created_before_locking(tmp_path):
    root = tmp_path / "a" / "baselines"
    manifest = approved()
    path = save_baseline(manifest, directory=root)
    assert path.read_bytes() == dump_baseline_manifest(manifest)
    assert (root / LOCK_NAME).is_file()


def test_another_process_holding_the_lock_blocks_a_save_until_it_exits(tmp_path, monkeypatch):
    holder = (
        "import sys\n"
        "from pathlib import Path\n"
        "from metroliza.shared.exclusive_file_lock import exclusive_file_lock\n"
        "with exclusive_file_lock(Path(sys.argv[1]), timeout_seconds=10):\n"
        "    print('ready', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(SRC), *([environment["PYTHONPATH"]] if environment.get("PYTHONPATH") else [])]
    )
    manifest = approved()
    child = subprocess.Popen(
        [sys.executable, "-c", holder, str(tmp_path / LOCK_NAME)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )
    try:
        first_line: list[bytes] = []
        reader = threading.Thread(target=lambda: first_line.append(child.stdout.readline()), daemon=True)
        reader.start()
        reader.join(timeout=30)
        assert first_line and first_line[0].strip() == b"ready", "lock holder did not start in time"
        monkeypatch.setattr(baseline_store, "_LOCK_TIMEOUT_SECONDS", 0.3)
        with pytest.raises(BaselineStoreWriteError, match=BUSY_MESSAGE):
            save_baseline(manifest, directory=tmp_path)
        assert snapshot(tmp_path) == {}

        child.stdin.close()
        assert child.wait(timeout=30) == 0
        monkeypatch.setattr(baseline_store, "_LOCK_TIMEOUT_SECONDS", 5.0)
        path = save_baseline(manifest, directory=tmp_path)
        assert path.read_bytes() == dump_baseline_manifest(manifest)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=30)
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream is not None and not stream.closed:
                stream.close()


# ------------------------------------------------------------------ directory sync


def _record_directory_syncs(monkeypatch, root: Path, *, fail: bool):
    real_open, real_fsync = os.open, os.fsync
    directory_descriptors: list[int] = []
    synced: list[int] = []

    def recording_open(path, flags, *args, **kwargs):
        descriptor = real_open(path, flags, *args, **kwargs)
        if Path(path) == root:
            directory_descriptors.append(descriptor)
        return descriptor

    def recording_fsync(descriptor):
        if descriptor in directory_descriptors:
            synced.append(descriptor)
            if fail:
                raise OSError("directory sync refused")
        return real_fsync(descriptor)

    monkeypatch.setattr(os, "open", recording_open)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    return synced


@pytest.mark.skipif(os.name == "nt", reason="directories are synced on POSIX only")
def test_save_and_discard_sync_the_folder_after_the_change(tmp_path, monkeypatch):
    synced = _record_directory_syncs(monkeypatch, tmp_path, fail=False)
    manifest = draft()
    save_baseline(manifest, directory=tmp_path)
    assert len(synced) == 1
    discard_draft(manifest.baseline_id, 1, directory=tmp_path)
    assert len(synced) == 2


@pytest.mark.skipif(os.name == "nt", reason="directories are synced on POSIX only")
def test_a_failed_folder_sync_does_not_fail_the_save_or_the_discard(tmp_path, monkeypatch):
    synced = _record_directory_syncs(monkeypatch, tmp_path, fail=True)
    manifest = draft()
    path = save_baseline(manifest, directory=tmp_path)
    assert path.read_bytes() == dump_baseline_manifest(manifest)
    discard_draft(manifest.baseline_id, 1, directory=tmp_path)
    assert not path.exists()
    assert len(synced) == 2


def test_discard_in_a_missing_folder_is_a_conflict_that_creates_nothing(tmp_path):
    missing = tmp_path / "not-there"
    with pytest.raises(BaselineStoreConflict, match="No stored draft"):
        discard_draft(draft().baseline_id, 1, directory=missing)
    assert not missing.exists()
