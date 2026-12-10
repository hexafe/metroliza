"""Cross-process exclusive lock on a private lock file.

The lock is held on an open file handle, so the operating system drops it when the holder
exits or crashes. Two handles on the same path conflict even inside one process. The lock
file itself is never removed, which avoids a delete race between competing processes.

The lock file must be a regular file with one hard link and, on POSIX, owned by the current
user; symbolic links are not followed, and on Windows a lock path that is any reparse point
(symbolic links and junctions included) is refused. The baseline store and the diagnostic store
(``diagnostic_store._StoreLock``) both take their locks through this helper.
"""

from __future__ import annotations

from collections.abc import Iterator
import contextlib
import os
from pathlib import Path
import stat
import time

_POLL_SECONDS = 0.01


class FileLockError(OSError):
    """The lock could not be taken."""


class FileLockTimeout(FileLockError):
    """Another holder kept the lock until the deadline."""


class FileLockUnsafe(FileLockError):
    """The lock file is missing, not private or not a regular file."""


def _open_flags(base: int) -> int:
    return base | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def _try_lock(descriptor: int) -> None:
    """Take the lock without blocking. Raises OSError while another handle holds it."""
    if os.name == "nt":
        import msvcrt

        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(descriptor: int) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_UN)
    with contextlib.suppress(OSError):
        os.close(descriptor)


def is_reparse_or_link(metadata: os.stat_result) -> bool:
    """True for a symbolic link, or on Windows for any reparse point (symbolic links and junctions included)."""
    if stat.S_ISLNK(metadata.st_mode):
        return True
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse)


def _refuse_link(path: Path) -> None:
    """Refuse a lock path entry that is a link or reparse point; a missing entry is fine."""
    try:
        entry = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise FileLockUnsafe("The lock file cannot be checked.") from exc
    if is_reparse_or_link(entry):
        raise FileLockUnsafe("The lock file is a link.")


def _open_lock_file(path: Path) -> int:
    # Checked before the open too, so a planted link is not followed in the common case.
    _refuse_link(path)
    try:
        descriptor = os.open(path, _open_flags(os.O_RDWR | os.O_CREAT), 0o600)
    except OSError as exc:
        raise FileLockUnsafe("The lock file cannot be opened.") from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise FileLockUnsafe("The lock file is not a plain private file.")
        if os.name != "nt" and metadata.st_uid != os.getuid():
            raise FileLockUnsafe("The lock file belongs to another user.")
        # Windows has no O_NOFOLLOW, so the open above follows a symbolic link or junction and
        # fstat describes the target. Check the path entry itself as well.
        if is_reparse_or_link(os.lstat(path)):
            raise FileLockUnsafe("The lock file is a link.")
    except FileLockUnsafe:
        os.close(descriptor)
        raise
    except OSError as exc:
        os.close(descriptor)
        raise FileLockUnsafe("The lock file cannot be checked.") from exc
    return descriptor


@contextlib.contextmanager
def exclusive_file_lock(path: Path, *, timeout_seconds: float) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` (created with mode 0600) for the with block.

    The parent folder must exist. Raises ``FileLockTimeout`` when the lock stays taken for
    ``timeout_seconds`` and ``FileLockUnsafe`` when the lock file is not usable. Both are
    ``OSError`` subclasses. The lock is released, and the handle closed, on every exit path.
    """
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    descriptor = _open_lock_file(Path(path))
    try:
        while True:
            try:
                _try_lock(descriptor)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise FileLockTimeout("The lock is held by another process.") from exc
                time.sleep(_POLL_SECONDS)
    except BaseException:
        # Timeout, or an interrupt while waiting: the lock was never taken, so only close the handle.
        with contextlib.suppress(OSError):
            os.close(descriptor)
        raise
    try:
        yield
    finally:
        _unlock(descriptor)
