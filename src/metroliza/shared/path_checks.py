"""File checks that never report an unreadable path as absent.

Since Python 3.14, ``Path.exists()``, ``is_file()`` and ``is_dir()`` return
``False`` for every ``OSError``. A denied folder or a lost network share would
then look like a missing file, and callers would skip reports or fall back to
default settings. These helpers return ``False`` only when the path is absent
or cannot name a file. Every other error reaches the caller.
"""

from __future__ import annotations

from collections.abc import Iterator
import errno
import os
from pathlib import Path
import stat

_ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})
# Drive not ready, invalid name, and unresolvable reparse point.
_ABSENT_WINERRORS = frozenset({21, 123, 1921})


def _means_absent(exc: OSError) -> bool:
    return exc.errno in _ABSENT_ERRNOS or getattr(exc, "winerror", None) in _ABSENT_WINERRORS


def _mode(path: str | os.PathLike[str]) -> int | None:
    try:
        return Path(path).stat().st_mode
    except OSError as exc:
        if _means_absent(exc):
            return None
        raise
    except ValueError:
        # The name contains a null byte.
        return None


def path_exists(path: str | os.PathLike[str]) -> bool:
    return _mode(path) is not None


def path_is_file(path: str | os.PathLike[str]) -> bool:
    mode = _mode(path)
    return mode is not None and stat.S_ISREG(mode)


def path_is_dir(path: str | os.PathLike[str]) -> bool:
    mode = _mode(path)
    return mode is not None and stat.S_ISDIR(mode)


def _is_real_directory(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False)
    except PermissionError:
        return False
    except OSError as exc:
        if _means_absent(exc):
            return False
        raise


def iter_tree(root: str | os.PathLike[str]) -> Iterator[Path]:
    """Yield everything below ``root`` like ``Path.rglob("*")`` did in Python 3.11.

    Newer versions skip a folder after any error, so a lost network share would
    look like a folder without reports. Only a denied folder is skipped here.
    """
    root = Path(root)
    if not path_is_dir(root):
        return
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as scan:
                entries = list(scan)
        except PermissionError:
            continue
        for entry in entries:
            yield folder / entry.name
        pending.extend(folder / entry.name for entry in reversed(entries) if _is_real_directory(entry))
