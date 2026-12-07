"""Save Reports locations, page and analysis settings with checked relinking."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tempfile
from typing import TYPE_CHECKING

from metroliza.exporting.output_publication import publish_output
from metroliza.shared.filter_state import FilterState

if TYPE_CHECKING:
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_grouping_rules import ReportGroupingPreset


WORKSPACE_FILTER = "Metroliza workspace (*.metroliza-workspace)"
_MAX_WORKSPACE_BYTES = 64 * 1024
_WORKSPACE_VERSION = 3
_REPORT_ANALYSIS_VERSION = 4
_SUPPORTED_WORKSPACE_VERSIONS = frozenset({1, 2, _WORKSPACE_VERSION, _REPORT_ANALYSIS_VERSION})
_NON_PORTABLE_PATH_CHARACTERS = re.compile(r'[\x00-\x1f<>:"\\|?*]')
REPORT_NOK_FILTER = FilterState(status_code_values=("nok",))


@dataclass(frozen=True)
class WorkspaceLocation:
    path: str
    directory: bool
    device: int
    inode: int
    digest: str
    portable: bool = False

    @classmethod
    def capture(cls, path: Path | None, *, portable: bool):
        if path is None:
            return None
        info = path.stat()
        directory = path.is_dir()
        digest = _fingerprint(path, directory, portable=portable)
        return cls(str(path), directory, info.st_dev, info.st_ino, digest, portable=portable)

    @property
    def local_path(self) -> str | None:
        return self.path if Path(self.path).is_absolute() else None

    @property
    def name(self) -> str:
        if self.local_path is not None:
            return Path(self.path).name
        windows_path = PureWindowsPath(self.path)
        return windows_path.name if windows_path.is_absolute() else PurePosixPath(self.path).name

    def matches(self, path):
        try:
            candidate = Path(path)
            if self.portable and not candidate.is_absolute():
                return False
            candidate = candidate.resolve(strict=True)
            if self.directory != candidate.is_dir():
                return False
            if not self.portable:
                info = candidate.stat()
                if info.st_ino and (self.device, self.inode) == (info.st_dev, info.st_ino):
                    return True
            return self.digest == _fingerprint(candidate, self.directory, portable=self.portable)
        except (OSError, ValueError):
            return False


@dataclass(frozen=True)
class SavedWorkspace:
    page: str
    source: WorkspaceLocation | None
    database: WorkspaceLocation | None
    report_grouping_draft: ReportGroupingPreset | None = None
    report_filter: FilterState | None = None


@dataclass(frozen=True)
class WorkspaceFormatInspection:
    """Envelope facts only. Not a validated or loadable workspace."""

    version: int
    has_reader: bool


def _file_digest(path):
    before = path.stat()
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("A source changed while it was being checked. Try again after the operation finishes.")
    return digest


def _fingerprint(path, directory, *, portable):
    if not directory:
        # An active database may hold committed changes in its write-ahead log.
        wal = path.with_name(path.name + "-wal")
        return f"{_file_digest(path)}/{_file_digest(wal) if wal.is_file() and wal.stat().st_size else ''}"
    from metroliza.parsing.preflight import supported_report_file_extensions

    extensions = supported_report_file_extensions()
    digest = hashlib.sha256()
    # Native Path ordering folds case on Windows. V3 orders raw relative names.
    sort_key = (lambda child: child.relative_to(path).as_posix()) if portable else None
    for child in sorted(path.rglob("*"), key=sort_key):
        if child.suffix.lower() in extensions and child.is_file() and not child.is_symlink():
            name_and_content = (child.relative_to(path).as_posix(), _file_digest(child))
            digest.update(json.dumps(name_and_content).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def _portable_path_parts(value: str, directory: bool) -> list[str]:
    """Validate the slash-separated path on both Windows and POSIX."""
    if not isinstance(value, str):
        raise ValueError("The workspace relative path must be text.")
    if value == "." and directory:
        return []
    parts = value.split("/")
    if any(
        not part or part.endswith((".", " "))
        or _NON_PORTABLE_PATH_CHARACTERS.search(part)
        or PureWindowsPath(part).is_reserved()
        for part in parts
    ):
        raise ValueError("The workspace contains an unsafe relative path.")
    return parts


def _relative_location_path(path: Path | None, root: Path) -> str | None:
    if path is None:
        return None
    try:
        relative = path.relative_to(root).as_posix()
        _portable_path_parts(relative, relative == "." and path.is_dir())
    except ValueError:
        return None
    return relative


def _serialize_location(location: WorkspaceLocation | None, relative: str | None) -> dict | None:
    if location is None:
        return None
    serialized = asdict(location)
    del serialized["portable"]
    if relative is not None:
        serialized["relative_path"] = relative
        del serialized["path"]
    return serialized


def _workspace_payload(state, relative_source, relative_database):
    serialized = {
        "page": state.page,
        "source": _serialize_location(state.source, relative_source),
        "database": _serialize_location(state.database, relative_database),
    }
    if state.report_grouping_draft is not None:
        from metroliza.reports.report_grouping_rules import ReportGroupingPreset, dump_grouping_preset

        if type(state.report_grouping_draft) is not ReportGroupingPreset or state.database is None:
            raise ValueError("Select the Reports database before saving its grouping draft.")
        serialized["report_grouping_draft"] = json.loads(dump_grouping_preset(state.report_grouping_draft))
    version = _WORKSPACE_VERSION
    if state.report_filter is not None:
        serialized["report_analysis"] = {"filter": {"status_code_values": state.report_filter.status_code_values}}
        version = _REPORT_ANALYSIS_VERSION
    payload = json.dumps({"version": version, "state": serialized}, ensure_ascii=False).encode("utf-8")
    if len(payload) > _MAX_WORKSPACE_BYTES:
        raise ValueError("The workspace exceeds the 64 KiB file limit. Simplify the grouping draft and try again.")
    return payload


def _validate_report_filter_for_save(report_filter, database_path, database_binding):
    if type(report_filter) is not FilterState or report_filter != REPORT_NOK_FILTER:
        raise ValueError("Workspaces support the Only NOK measurements filter by itself.")
    if not database_path or database_binding is None or database_binding.identity is None:
        raise ValueError("Select the Reports database again before saving its filter.")


def write_workspace(path, snapshot, page, consents=(), report_grouping_draft=None,
                    database_binding: SQLiteFileBinding | None = None, report_filter: FilterState | None = None):
    database_path = snapshot.database_file
    if report_filter is not None:
        from metroliza.reports.db import SQLiteSnapshotBinding

        _validate_report_filter_for_save(report_filter, database_path, database_binding)
        database_binding = SQLiteSnapshotBinding.from_binding(database_binding)
    if report_grouping_draft is not None and (
        database_binding is None or database_binding.identity is None or not database_path
    ):
        raise ValueError("Select the Reports database again before saving its grouping draft.")

    def check_database():
        if database_binding is not None:
            database_binding.require(database_path)
        return False

    target = Path(path)
    destination = target.parent.resolve(strict=True) / target.name
    check_database()
    source_path = snapshot.source_directory
    resolved_source = Path(source_path).resolve(strict=True) if source_path else None
    resolved_database = Path(database_path).resolve(strict=True) if database_path else None
    relative_source = _relative_location_path(resolved_source, destination.parent)
    relative_database = _relative_location_path(resolved_database, destination.parent)
    source = WorkspaceLocation.capture(resolved_source, portable=True)
    check_database()
    database = WorkspaceLocation.capture(resolved_database, portable=True)
    check_database()
    if database_binding is not None and database is not None and (
        Path(database.path) != database_binding.path
        or (database.device, database.inode) != database_binding.identity
    ):
        from metroliza.reports.db import DatabaseSourceChanged

        raise DatabaseSourceChanged("The selected database was replaced or removed.")
    state = SavedWorkspace(page, source, database, report_grouping_draft, report_filter)
    payload = _workspace_payload(state, relative_source, relative_database)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        staged = Path(stream.name)
    try:
        staged.write_bytes(payload)
        # The shared publisher calls the check inside its destination lock.
        guard = {"should_cancel": check_database} if database_binding is not None else {}
        publish_output(staged, destination, consents=consents, **guard)
    finally:
        staged.unlink(missing_ok=True)
    return target


def _read_location(value, root: Path | None):
    if value is None:
        return None
    if isinstance(value, dict) and "relative_path" in value:
        if root is None or "path" in value:
            raise ValueError("The workspace contains an ambiguous or unsupported relative location.")
        value = value.copy()
        parts = _portable_path_parts(value.pop("relative_path"), value.get("directory") is True)
        try:
            # Missing paths still need to pass to the normal relink flow.
            path = root.joinpath(*parts).resolve()
        except (OSError, RuntimeError) as exc:
            raise ValueError("Could not resolve a workspace relative path.") from exc
        if not path.is_relative_to(root):
            raise ValueError("The workspace relative path leaves its folder.")
        value["path"] = str(path)
    location = WorkspaceLocation(**value, portable=root is not None)
    if not isinstance(location.path, str) or type(location.directory) is not bool:
        raise ValueError("The saved workspace contains an invalid location.")
    if location.portable and "\0" in location.path:
        raise ValueError("The saved workspace contains an invalid location.")
    if location.local_path is None and not (
        location.portable
        and (PurePosixPath(location.path).is_absolute() or PureWindowsPath(location.path).is_absolute())
    ):
        raise ValueError("The saved workspace contains an invalid location.")
    if not isinstance(location.digest, str) or not all(
        type(number) is int for number in (location.device, location.inode)
    ):
        raise ValueError("The saved workspace contains an invalid location.")
    return location


def _unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("A workspace field appears more than once.")
        result[key] = value
    return result


def _read_grouping_draft(raw, database):
    if raw is None:
        return None
    if database is None:
        raise ValueError("The grouping draft has no saved database location.")
    from metroliza.reports.report_grouping_rules import load_grouping_preset

    return load_grouping_preset(json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _read_report_filter(state, version):
    if version != _REPORT_ANALYSIS_VERSION:
        return None
    analysis = state.get("report_analysis")
    if state.get("database") is None or analysis != {"filter": {"status_code_values": ["nok"]}}:
        raise ValueError("Invalid Reports workspace analysis settings.")
    return REPORT_NOK_FILTER


def _read_workspace_payload(filename):
    """Read the bounded, duplicate-free JSON document without interpreting any of it."""
    filename = Path(filename).resolve(strict=True)
    with filename.open("rb") as stream:
        content = stream.read(_MAX_WORKSPACE_BYTES + 1)
    if len(content) > _MAX_WORKSPACE_BYTES:
        raise ValueError
    return filename, json.loads(content, object_pairs_hook=_unique_members)


def read_workspace(filename):
    try:
        filename, payload = _read_workspace_payload(filename)
        version = payload["version"]
        if type(version) is not int or version not in _SUPPORTED_WORKSPACE_VERSIONS:
            raise ValueError
        state = payload["state"]
        if not isinstance(state["page"], str):
            raise ValueError
        report_filter = _read_report_filter(state, version)
        root = filename.parent if version >= _WORKSPACE_VERSION else None
        source = _read_location(state["source"], root)
        database = _read_location(state["database"], root)
        if database is not None and database.directory:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("This file is not a supported Metroliza workspace.") from exc
    draft = None
    if version >= 2:
        try:
            allowed = {"page", "source", "database", "report_grouping_draft"}
            if version == _REPORT_ANALYSIS_VERSION:
                allowed.add("report_analysis")
            if set(payload) != {"version", "state"} or state.keys() - allowed:
                raise ValueError("Unsupported workspace fields.")
            draft = _read_grouping_draft(state.get("report_grouping_draft"), database)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError(f"The saved Reports grouping draft is invalid. {exc}") from exc
    return SavedWorkspace(state["page"], source, database, draft, report_filter)


def inspect_workspace(filename) -> WorkspaceFormatInspection:
    """Report a workspace's format version and whether this build has a reader for it.

    Only the ``version`` and ``state`` envelope is interpreted. Saved locations, unknown fields and
    the state's contents are never loaded or checked, so newer formats can be inspected.
    """
    try:
        _, payload = _read_workspace_payload(filename)
        version = payload["version"]
        if type(version) is not int or version < 1 or not isinstance(payload["state"], dict):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("This file is not a Metroliza workspace.") from exc
    return WorkspaceFormatInspection(version, version in _SUPPORTED_WORKSPACE_VERSIONS)


def _match_location(state, field, path):
    location = getattr(state, field)
    if path is None or (location.portable and not Path(path).is_absolute()):
        return False, None
    if field != "database" or (state.report_grouping_draft is None and state.report_filter is None):
        return location.matches(path), None
    from metroliza.reports.db import DatabaseSourceChanged, SQLiteFileBinding, SQLiteSnapshotBinding

    try:
        binding = SQLiteFileBinding.capture(path)
        if binding.identity is not None and state.report_filter is not None:
            binding = SQLiteSnapshotBinding.from_binding(binding)
        if binding.identity is not None and location.matches(path):
            binding.require(path)
            return True, binding
    except (DatabaseSourceChanged, OSError, ValueError):
        pass
    return False, None


def prepare_workspace(filename: str | Path) -> tuple[SavedWorkspace, list[str], SQLiteFileBinding | None]:
    """Read a workspace and identify references that need relinking.

    Before using a verified database, recheck any returned binding against its local path.
    """
    state = read_workspace(filename)
    missing = []
    database_binding = None
    for field in ("source", "database"):
        location = getattr(state, field)
        if location:
            matched, binding = _match_location(state, field, location.local_path)
            if not matched:
                missing.append(field)
            if binding is not None:
                database_binding = binding
    return state, missing, database_binding


_RELINK_FIELDS = ("source", "database")


def _relink_choices(
    state: SavedWorkspace, selected: Mapping[str, str | Path | None],
) -> dict[str, str | Path | None]:
    """Copy and validate the selection without touching any file."""
    if not isinstance(selected, Mapping):
        raise ValueError('Relink choices must be a mapping with "source" and "database" keys.')
    requested = dict(selected)
    unknown = sorted(repr(key) for key in requested if key not in _RELINK_FIELDS)
    if unknown:
        raise ValueError(f'Unsupported relink field: {", ".join(unknown)}. Use only "source" and "database".')
    choices = {}
    for field in _RELINK_FIELDS:
        path = requested.get(field)
        if getattr(state, field) is None:
            if path is not None:
                raise ValueError(f"The saved workspace has no {field} to relink. Omit it or pass None.")
        elif path is None or (isinstance(path, str) and not path):
            raise ValueError(f"Choose the {field} location to verify against the saved workspace.")
        elif not isinstance(path, (str, Path)):
            raise ValueError(f"The selected {field} location must be a path.")
        elif not Path(path).is_absolute():
            raise ValueError(f"Choose an absolute {field} location to verify against the saved workspace.")
        choices[field] = path
    return choices


def verify_workspace_relinks(
    state: SavedWorkspace,
    selected: Mapping[str, str | Path | None],
) -> tuple[dict[str, str | Path | None], SavedWorkspace, SQLiteFileBinding | None]:
    """Check the selected locations once against the saved fingerprints.

    ``selected`` may only use the keys ``"source"`` and ``"database"``. Each location saved in
    ``state`` needs an absolute path that matches its fingerprint. A location that was not saved accepts an
    omitted key or ``None``. Invalid selection shape raises ``ValueError`` before fingerprinting.

    Returns a new mapping that always has both keys, with the verified path or ``None``, then
    ``state`` and the database binding. A saved grouping draft or filter requires the database
    binding. Files can change after this single check. Recheck a returned
    binding with ``binding.require(database_path)`` immediately before using the database.
    """
    choices = _relink_choices(state, selected)
    database_binding = None
    for field in _RELINK_FIELDS:
        if getattr(state, field) is not None:
            matched, binding = _match_location(state, field, choices[field])
            if not matched:
                raise ValueError(f"The selected location did not match the saved {field}. Choose the original or an unchanged copy.")
            if binding is not None:
                database_binding = binding
    return choices, state, database_binding
