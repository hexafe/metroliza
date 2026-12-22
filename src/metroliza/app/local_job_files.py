"""Private, bounded local job definitions, checkpoints and create-only outputs."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from metroliza.shared.atomic_file import rename_noreplace
from metroliza.shared.exclusive_file_lock import is_reparse_or_link
from metroliza.shared.file_identity import creation_or_change_ns, volume_and_file

PRESET = "cmm-descriptive-v1"
_MAX_JSON = 2 * 1024**2
_MAX_INPUT = 64 * 1024**2


@dataclass(frozen=True)
class LocalJob:
    source: Path
    store: Path
    output: Path
    stable_seconds: int
    interval_seconds: int
    digest: str

    @property
    def database(self):
        return self.store / "reports.sqlite"

    @property
    def private(self):
        return self.output / ".metroliza-job"


def plain_file(path):
    entry = path.lstat()
    if is_reparse_or_link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
        raise ValueError("Expected a plain local file.")
    return entry


def _unique_fields(pairs):
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("Repeated field.")
    return document


def _retry_sharing_violation(operation, *args):
    """Match the bounded Windows handle-hold allowance in output_publication."""
    for attempt in range(10):
        try:
            return operation(*args)
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


def read_job_json(path, limit=_MAX_JSON):
    return _retry_sharing_violation(_read_once, path, limit)


def _read_once(path, limit):
    entry = plain_file(path)
    if entry.st_size > limit:
        raise ValueError("File too large.")
    with path.open("rb") as stream:
        if not os.path.samestat(entry, os.fstat(stream.fileno())):
            raise PermissionError("Checkpoint changed during open.")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("File too large.")
    value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
    if type(value) is not dict:
        raise ValueError("Expected an object.")
    return value


def checked_directory(path):
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("//", "\\\\")):
        raise ValueError("Expected an absolute local directory.")
    for parent in (path, *path.parents):
        entry = parent.lstat()
        if is_reparse_or_link(entry) or not stat.S_ISDIR(entry.st_mode):
            raise ValueError("Directory links are unsupported.")
    return path.resolve(strict=True)


def job_bytes(document):
    return json.dumps(document, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def read_local_job(path):
    spec = read_job_json(path, 16384)
    required = {"version", "preset", "input", "store", "output", "stable_seconds", "interval_seconds"}
    if set(spec) != required or spec["preset"] != PRESET or type(spec["version"]) is not int or spec["version"] != 1:
        raise ValueError("Unsupported job.")
    for key in ("stable_seconds", "interval_seconds"):
        if type(spec[key]) is not int or not 1 <= spec[key] <= 86400:
            raise ValueError("Invalid interval.")
    paths = []
    for key in ("input", "store", "output"):
        raw = spec[key]
        if type(raw) is not str or not raw.isprintable() or "://" in raw:
            raise ValueError("Invalid path.")
        directory = checked_directory(Path(raw))
        if path.resolve().is_relative_to(directory) or any(
            directory.is_relative_to(other) or other.is_relative_to(directory) for other in paths
        ):
            raise ValueError("Use separate locations.")
        paths.append(directory)
    return LocalJob(*paths, spec["stable_seconds"], spec["interval_seconds"], hashlib.sha256(job_bytes(spec)).hexdigest())


def observed_file(path):
    before = plain_file(path)
    if before.st_size > _MAX_INPUT:
        raise ValueError("Input too large.")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise OSError("Input replaced.")
        remaining = before.st_size
        while remaining:
            chunk = stream.read(min(1024**2, remaining))
            if not chunk:
                raise OSError("Input shortened.")
            digest.update(chunk)
            remaining -= len(chunk)
    after = plain_file(path)
    if _stamp(before) != _stamp(after):
        raise OSError("Input changed.")
    return digest.hexdigest(), _stamp(after)


def _stamp(info):
    return [*volume_and_file(info), info.st_size, info.st_mtime_ns, creation_or_change_ns(info)]


def recover_publication_link(target):
    """Finish an interrupted link/unlink publication under the job lock."""
    try:
        entry = _retry_sharing_violation(target.lstat)
    except FileNotFoundError:
        return
    if entry.st_nlink != 2 or not stat.S_ISREG(entry.st_mode):
        return
    for candidate in target.parent.iterdir():
        if not re.fullmatch(r"\.job-[a-z0-9_]{8}", candidate.name):
            continue
        try:
            if os.path.samestat(entry, candidate.lstat()) and os.path.samestat(entry, target.lstat()):
                candidate.unlink()
                return
        except FileNotFoundError:
            continue


def _same_contents(target, content):
    recover_publication_link(target)
    if plain_file(target).st_size != len(content):
        return False
    with target.open("rb") as stream:
        return stream.read(len(content) + 1) == content


def write_job_file(target, content, *, checkpoint=False):
    """Replace only private checkpoints. A public collision must be byte-identical."""
    if len(content) > _MAX_JSON:
        raise ValueError("Output too large.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".job-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if checkpoint:
            _retry_sharing_violation(os.replace, temporary, target)
        else:
            try:
                if os.name == "nt":
                    os.rename(temporary, target)
                elif not rename_noreplace(temporary, target):
                    os.link(temporary, target)
            except FileExistsError:
                if not _same_contents(target, content):
                    raise
                return False
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
