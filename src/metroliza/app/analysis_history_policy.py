"""Local policy for recording new analysis history entries."""

import json
import os
from pathlib import Path
import stat
import tempfile

from metroliza.shared.local_app_paths import local_metroliza_directory
from metroliza.shared.staging_directories import INHERITING_PRIVATE_MODE


_POLICY_FILENAME = "analysis-history-policy.json"
_MAX_POLICY_BYTES = 1024


def _unique_policy_keys(entries):
    policy = dict(entries)
    if len(policy) != len(entries):
        raise ValueError("Analysis history policy repeats a setting.")
    return policy


def history_recording_enabled() -> bool | None:
    """Return the saved choice, or None when an explicit setting is unreadable."""
    path = local_metroliza_directory() / _POLICY_FILENAME
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return None

    if not stat.S_ISREG(entry.st_mode) or entry.st_size > _MAX_POLICY_BYTES:
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not os.path.samestat(entry, os.fstat(stream.fileno())):
                return None
            data = stream.read(_MAX_POLICY_BYTES + 1)
        if len(data) > _MAX_POLICY_BYTES:
            return None
        policy = json.loads(data, object_pairs_hook=_unique_policy_keys)
    except (OSError, ValueError, RecursionError):
        return None

    if not isinstance(policy, dict) or set(policy) != {"version", "enabled"}:
        return None
    if type(policy["version"]) is not int or policy["version"] != 1 or type(policy["enabled"]) is not bool:
        return None
    return policy["enabled"]


def set_history_recording_enabled(enabled: bool) -> None:
    """Atomically save a choice for future analysis history entries."""
    if type(enabled) is not bool:
        raise TypeError("Analysis history policy requires a boolean choice.")
    root = local_metroliza_directory()
    root.mkdir(parents=True, exist_ok=True, mode=INHERITING_PRIVATE_MODE)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps({"version": 1, "enabled": enabled}).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, root / _POLICY_FILENAME)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
