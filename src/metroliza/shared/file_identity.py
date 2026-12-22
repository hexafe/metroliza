"""File identity that means the same for open files, paths and older saved records.

Python 3.12 changed three values on Windows. ``os.fstat()`` reports the last
metadata change as ``st_ctime``, while ``Path.stat()`` still reports the creation
time. ``st_dev`` grew from 32 to 64 bits and ``st_ino`` from 64 to 128. Without
these helpers an unchanged file looks changed, also against history saved earlier.
On NTFS the shortened values equal the old ones. On ReFS they may differ, so a
record saved earlier can still look outdated there.
"""

from __future__ import annotations

import os

_WINDOWS = os.name == "nt"


def volume_and_file(info: os.stat_result) -> tuple[int, int]:
    if _WINDOWS:
        return info.st_dev & 0xFFFF_FFFF, info.st_ino & 0xFFFF_FFFF_FFFF_FFFF
    return info.st_dev, info.st_ino


def creation_or_change_ns(info: os.stat_result) -> int:
    """Return the creation time on Windows and the metadata change time elsewhere."""
    return info.st_birthtime_ns if _WINDOWS else info.st_ctime_ns  # type: ignore[attr-defined,unused-ignore]
