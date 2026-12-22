"""File checks that never report an unreadable path as absent.

Since Python 3.14, ``Path.exists()``, ``is_file()`` and ``is_dir()`` return
``False`` for every ``OSError``. A denied folder or a lost network share would
then look like a missing file, and callers would skip reports or fall back to
default settings. These helpers return ``False`` only when the path is absent
or cannot name a file. Every other error reaches the caller.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import stat

_ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})
# Drive not ready, invalid name, and unresolvable reparse point.
_ABSENT_WINERRORS = frozenset({21, 123, 1921})


def _mode(path: str | os.PathLike[str]) -> int | None:
    try:
        return Path(path).stat().st_mode
    except OSError as exc:
        if exc.errno in _ABSENT_ERRNOS or getattr(exc, "winerror", None) in _ABSENT_WINERRORS:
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
