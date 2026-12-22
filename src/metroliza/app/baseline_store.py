"""Private local store for baseline manifests (#948 slice 2).

One manifest version lives in one file, ``<baseline_id>-v<version>.json``, under the private
``baselines`` folder next to the other local Metroliza data. The store keeps three promises:
a saved baseline survives a restart, an approved baseline is never silently overwritten, and a
version never forks. The manifest contract itself stays in ``metroliza.analytics.baseline_manifest``.

The content digest in an approved manifest detects accidental edits. It is not authentication.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import tempfile
import threading

from metroliza.analytics.baseline_manifest import (
    MAX_MANIFEST_BYTES,
    BaselineError,
    BaselineManifest,
    BaselineStatus,
    BaselineValidationError,
    dump_baseline_manifest,
    load_baseline_manifest,
    revise,
    select_baselines,
)
from metroliza.shared.exclusive_file_lock import FileLockTimeout, exclusive_file_lock
from metroliza.shared.local_app_paths import local_metroliza_directory
from metroliza.shared.path_checks import path_is_dir
from metroliza.shared.staging_directories import INHERITING_PRIVATE_MODE

_NAME = re.compile(r"([0-9a-f]{32})-v([1-9][0-9]{0,8})\.json")
_BASELINE_ID = re.compile(r"[0-9a-f]{32}")
_MAX_LISTED_FILES = 5000
_SAVE_LOCK = threading.Lock()
_LOCK_NAME = ".baseline-store.lock"
_LOCK_TIMEOUT_SECONDS = 5.0

_PREDECESSOR_STATUSES = frozenset({BaselineStatus.APPROVED, BaselineStatus.SUPERSEDED})
_NEXT_STATUS = {
    BaselineStatus.APPROVED: frozenset({BaselineStatus.SUPERSEDED, BaselineStatus.RETIRED}),
    BaselineStatus.SUPERSEDED: frozenset({BaselineStatus.RETIRED}),
    BaselineStatus.RETIRED: frozenset(),
}


class BaselineStoreConflict(BaselineError):
    """A save or revision would overwrite, downgrade or fork a stored baseline."""


class BaselineStoreWriteError(BaselineError):
    """The file system refused a write, replace or delete; the stored baseline is unchanged."""


@dataclass(frozen=True)
class StoreProblem:
    """A file in the store that was not loaded, and the plain reason why."""

    name: str
    reason: str


@dataclass(frozen=True)
class StoreListing:
    manifests: tuple[BaselineManifest, ...]
    problems: tuple[StoreProblem, ...]


class _StoreFileError(Exception):
    """Internal: a store file that must not be read as a manifest."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --------------------------------------------------------------------------- file access


def _root(directory) -> Path:
    return Path(directory) if directory is not None else local_metroliza_directory() / "baselines"


def _file_name(baseline_id: str, version: int) -> str:
    return f"{baseline_id}-v{version}.json"


def _oversize() -> _StoreFileError:
    return _StoreFileError(f"The file is larger than {MAX_MANIFEST_BYTES} bytes.")


def _read_file(path: Path) -> bytes:
    """Read one store file safely. Raises FileNotFoundError or _StoreFileError."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        named = path.lstat()
        if stat.S_ISLNK(named.st_mode):
            raise _StoreFileError("A symbolic link is not read.")
        if not stat.S_ISREG(named.st_mode):
            raise _StoreFileError("The name is not a regular file.")
        if named.st_size > MAX_MANIFEST_BYTES:
            raise _oversize()
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, named):
                raise _StoreFileError("The file changed while it was being opened.")
            data = stream.read(MAX_MANIFEST_BYTES + 1)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise _StoreFileError("The file cannot be read.") from exc
    if len(data) > MAX_MANIFEST_BYTES:
        raise _oversize()
    return data


def _sync_directory(root: Path) -> None:
    """Flush the folder entry so a crash cannot lose a finished rename or delete (POSIX only)."""
    if os.name == "nt":
        return
    # The file change is already in place; a folder that cannot be synced must not fail the call.
    with suppress(OSError):
        descriptor = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


@contextmanager
def _process_lock(root: Path) -> Iterator[None]:
    """Serialise writers in different Metroliza processes that share one baseline folder."""
    with ExitStack() as stack:
        try:
            root.mkdir(parents=True, exist_ok=True, mode=INHERITING_PRIVATE_MODE)
            stack.enter_context(
                exclusive_file_lock(root / _LOCK_NAME, timeout_seconds=_LOCK_TIMEOUT_SECONDS)
            )
        except FileLockTimeout as exc:
            raise BaselineStoreWriteError(
                "Another Metroliza window or command is saving baselines in this folder. "
                "Nothing was changed. Try again in a moment."
            ) from exc
        except OSError as exc:
            raise BaselineStoreWriteError(
                "The baselines folder cannot be locked for writing. Nothing was changed. "
                "Check that the folder is writable and that its lock file is a plain file."
            ) from exc
        yield


def _write_atomic(root: Path, target: Path, content: bytes) -> None:
    temporary = None
    try:
        root.mkdir(parents=True, exist_ok=True, mode=INHERITING_PRIVATE_MODE)
        with tempfile.NamedTemporaryFile(dir=root, prefix=".baseline-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except OSError as exc:
        raise BaselineStoreWriteError(
            f"The baseline file {target.name} could not be written. The stored baseline is unchanged. "
            "Check that the folder is writable and that no other program is using the file."
        ) from exc
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
    _sync_directory(root)


def _parse_stored(data: bytes, name: str) -> BaselineManifest:
    try:
        manifest = load_baseline_manifest(data)
    except BaselineError as exc:
        raise _StoreFileError(str(exc)) from exc
    match = _NAME.fullmatch(name)
    if match is None or (manifest.baseline_id, manifest.version) != (match[1], int(match[2])):
        raise _StoreFileError("The file name does not match the baseline inside it.")
    return manifest


def _stored_copy(path: Path) -> tuple[bytes, BaselineManifest] | None:
    """The stored bytes and manifest at this name, None when absent. Unreadable is a conflict."""
    try:
        data = _read_file(path)
        return data, _parse_stored(data, path.name)
    except FileNotFoundError:
        return None
    except _StoreFileError as exc:
        raise BaselineStoreConflict(
            f"The stored file {path.name} cannot be used ({exc.reason.rstrip('.')}). "
            "Move it out of the baselines folder first."
        ) from exc


# --------------------------------------------------------------------------- save rules


def _conflict(message: str) -> BaselineStoreConflict:
    return BaselineStoreConflict(message)


def _require_manifest(value: object) -> BaselineManifest:
    if type(value) is not BaselineManifest:
        raise BaselineValidationError("A BaselineManifest is required.")
    return value


def _require_predecessor(root: Path, manifest: BaselineManifest) -> None:
    """A version above 1 needs a stored approved or superseded copy of the previous version."""
    if manifest.version == 1:
        return
    previous = _stored_copy(root / _file_name(manifest.baseline_id, manifest.version - 1))
    if previous is None or previous[1].status not in _PREDECESSOR_STATUSES:
        raise _conflict(
            f"Version {manifest.version} needs a stored approved version {manifest.version - 1} "
            "of the same baseline. Create new versions with revise on the approved baseline."
        )


def _check_draft_replaced(stored: BaselineManifest, new: BaselineManifest) -> None:
    if stored.status is not BaselineStatus.DRAFT:
        raise _conflict(f"A stored {stored.status.value} draft is final and cannot be replaced.")
    if new.status not in (BaselineStatus.DRAFT, BaselineStatus.APPROVED):
        raise _conflict(f"A stored draft cannot be replaced by a {new.status.value} baseline.")


def _check_approved_replaced(stored: BaselineManifest, new: BaselineManifest) -> None:
    if new.approver is None:
        raise _conflict("An approved baseline cannot be replaced by a draft.")
    if new.content_digest != stored.content_digest:
        raise _conflict("The content of an approved baseline cannot change. Revise it instead.")
    if new.status not in _NEXT_STATUS[stored.status]:
        raise _conflict(
            f"A {stored.status.value} baseline cannot become {new.status.value} in the store."
        )
    if (new.approver, new.approved_at) != (stored.approver, stored.approved_at):
        raise _conflict("The approval record of a stored baseline cannot change.")
    if stored.superseded_by is not None and new.superseded_by != stored.superseded_by:
        raise _conflict("The successor link of a superseded baseline cannot be dropped.")


def _require_stored_successor(root: Path, manifest: BaselineManifest) -> None:
    """A baseline is stored as superseded only after its approved successor is stored."""
    successor = None
    if manifest.superseded_by is not None:
        stored = _stored_copy(root / _file_name(*manifest.superseded_by))
        successor = None if stored is None else stored[1]
    if successor is None or successor.approver is None or successor.supersedes != manifest.ref:
        raise _conflict(
            "A baseline is stored as superseded only after the approved version that revises it "
            "is stored. Save the successor first."
        )


def _check_new_manifest(root: Path, manifest: BaselineManifest, stored) -> None:
    if manifest.status is BaselineStatus.RETIRED and manifest.approver is None:
        raise _conflict("A draft cannot be retired in the store. Discard it with discard_draft.")
    if manifest.status is BaselineStatus.SUPERSEDED:
        _require_stored_successor(root, manifest)
    if stored is None or stored[1].approver is None:
        _require_predecessor(root, manifest)
    if stored is not None:
        checker = _check_draft_replaced if stored[1].approver is None else _check_approved_replaced
        checker(stored[1], manifest)


def save_baseline(manifest: BaselineManifest, *, directory=None) -> Path:
    """Write one manifest version atomically; refuse overwrites, downgrades and forks."""
    _require_manifest(manifest)
    content = dump_baseline_manifest(manifest)
    root = _root(directory)
    target = root / _file_name(manifest.baseline_id, manifest.version)
    with _SAVE_LOCK, _process_lock(root):
        stored = _stored_copy(target)
        if stored is not None and stored[0] == content:
            return target
        _check_new_manifest(root, manifest, stored)
        _write_atomic(root, target, content)
    return target


def discard_draft(baseline_id: str, version: int, *, directory=None) -> None:
    """Delete a stored draft that was never approved, so that its version can be revised again."""
    if not isinstance(baseline_id, str) or _BASELINE_ID.fullmatch(baseline_id) is None:
        raise BaselineValidationError("baseline_id has an invalid format.")
    if type(version) is not int or version < 1:
        raise BaselineValidationError("version must be a positive integer.")
    root = _root(directory)
    target = root / _file_name(baseline_id, version)
    if not path_is_dir(root):
        raise _conflict("No stored draft with this id and version exists.")
    with _SAVE_LOCK, _process_lock(root):
        stored = _stored_copy(target)
        if stored is None:
            raise _conflict("No stored draft with this id and version exists.")
        if stored[1].status is not BaselineStatus.DRAFT or stored[1].approver is not None:
            raise _conflict(
                f"Only a draft can be discarded; this baseline version is {stored[1].status.value}."
            )
        try:
            target.unlink()
        except OSError as exc:
            raise BaselineStoreWriteError(
                f"The draft file {target.name} could not be deleted. Nothing was changed."
            ) from exc
        _sync_directory(root)


# --------------------------------------------------------------------------- load and select


def _list_candidates(root: Path) -> tuple[list[os.DirEntry], bool]:
    try:
        with os.scandir(root) as children:
            entries = [item for item in children if _NAME.fullmatch(item.name)]
    except (FileNotFoundError, NotADirectoryError):
        return [], False
    entries.sort(key=lambda item: item.name)
    return entries[:_MAX_LISTED_FILES], len(entries) > _MAX_LISTED_FILES


def load_baselines(*, directory=None) -> StoreListing:
    """Every readable manifest in the store, plus the files that could not be loaded."""
    root = _root(directory)
    try:
        entries, truncated = _list_candidates(root)
    except OSError:
        return StoreListing((), (StoreProblem(root.name, "The baselines folder cannot be read."),))
    manifests: list[BaselineManifest] = []
    problems: list[StoreProblem] = []
    for item in entries:
        try:
            manifests.append(_parse_stored(_read_file(root / item.name), item.name))
        except (FileNotFoundError, _StoreFileError) as exc:
            reason = exc.reason if isinstance(exc, _StoreFileError) else "The file disappeared."
            problems.append(StoreProblem(item.name, reason))
    if truncated:
        problems.append(StoreProblem(root.name, f"Only the first {_MAX_LISTED_FILES} files were read."))
    manifests.sort(key=lambda item: (item.baseline_id, item.version))
    return StoreListing(tuple(manifests), tuple(problems))


def select_stored_baselines(*, directory=None, **kwargs) -> tuple[BaselineManifest, ...]:
    """Select stored manifests, withholding approvals with a higher-version store problem.

    When the listing itself was cut short, every approval is withheld: a newer version may be unread.

    ``load_baselines`` exposes the file and reason for each store problem.
    """
    listing = load_baselines(directory=directory)
    # A problem not tied to one stored file (the listing was cut short) may hide any newer version.
    store_problem = any(_NAME.fullmatch(problem.name) is None for problem in listing.problems)
    return tuple(
        item
        for item in select_baselines(listing.manifests, **kwargs)
        if item.status is not BaselineStatus.APPROVED
        or not (store_problem or _higher_problem_exists(listing, item.baseline_id, item.version))
    )


def _higher_problem_exists(listing: StoreListing, baseline_id: str, version: int) -> bool:
    for problem in listing.problems:
        match = _NAME.fullmatch(problem.name)
        if match is not None and match[1] == baseline_id and int(match[2]) > version:
            return True
    return False


def revise_stored(baseline_id: str, *, directory=None, **revise_kwargs) -> BaselineManifest:
    """Revise the newest approved stored version. Returns the new draft; the caller saves it."""
    if not isinstance(baseline_id, str) or _BASELINE_ID.fullmatch(baseline_id) is None:
        raise BaselineValidationError("baseline_id has an invalid format.")
    listing = load_baselines(directory=directory)
    copies = [item for item in listing.manifests if item.baseline_id == baseline_id]
    approved = [item for item in copies if item.status is BaselineStatus.APPROVED]
    if not approved:
        raise _conflict("No approved version of this baseline is stored, so it cannot be revised.")
    newest = max(approved, key=lambda item: item.version)
    if any(item.version > newest.version for item in copies) or _higher_problem_exists(
        listing, baseline_id, newest.version
    ):
        raise _conflict(
            f"A version above {newest.version} of this baseline already exists. "
            "Revise from the newest approved version, or resolve the stored file first."
        )
    return revise(newest, **revise_kwargs)
