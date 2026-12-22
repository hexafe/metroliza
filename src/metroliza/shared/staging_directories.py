"""Temporary folders for files that are moved to their final place afterwards.

Since Python 3.12.4, a folder created on Windows with mode 0o700 is readable only
by its owner and administrators, and ``tempfile`` always uses that mode. A file
keeps its access list when it is moved, so a result staged there and published to
a shared folder would stay closed to everyone else. On Windows these folders
inherit the access of their parent, as they did before. Other systems keep 0o700.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
import os
from pathlib import Path
import tempfile
import time

# For private folders that must stay usable. On Windows, 0o777 means "inherit". A folder
# made with 0o700 by an administrator would stay closed to the same user's normal session.
INHERITING_PRIVATE_MODE = 0o777 if os.name == "nt" else 0o700


def _retry_while_held(action: Callable[[str], None], directory: str) -> None:
    """Outlast a short hold by an antivirus or indexer on the new folder."""
    for _attempt in range(20):
        try:
            return action(directory)
        except PermissionError:
            time.sleep(0.05)
    action(directory)


def _inherit_parent_access(directory: str) -> None:
    if os.name == "nt":
        # The folder is new and empty. If its name is taken in between, mkdir fails.
        _retry_while_held(os.rmdir, directory)
        _retry_while_held(os.mkdir, directory)


def make_staging_directory(parent: str | os.PathLike[str], *, prefix: str, suffix: str = "") -> Path:
    """Create a staging folder that the caller removes."""
    directory = tempfile.mkdtemp(prefix=prefix, suffix=suffix, dir=parent)
    try:
        _inherit_parent_access(directory)
    except BaseException:
        with suppress(OSError):
            os.rmdir(directory)
        raise
    return Path(directory)


def staging_directory(
    parent: str | os.PathLike[str], *, prefix: str
) -> tempfile.TemporaryDirectory[str]:
    """Create a staging folder that is removed with the returned object."""
    directory = tempfile.TemporaryDirectory(prefix=prefix, dir=parent)
    try:
        _inherit_parent_access(directory.name)
    except BaseException:
        directory.cleanup()
        raise
    return directory
