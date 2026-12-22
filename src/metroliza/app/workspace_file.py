"""Save Reports locations, page and analysis settings with checked relinking."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import tempfile
import time
from typing import TYPE_CHECKING

from metroliza.exporting.export_preset_utils import legacy_surface_name
from metroliza.exporting.output_publication import publish_output
from metroliza.shared.file_identity import volume_and_file
from metroliza.shared.filter_state import FilterState
from metroliza.shared.path_checks import path_is_dir

if TYPE_CHECKING:
    from metroliza.exporting.contracts import ExportOptions
    from metroliza.reports.db import SQLiteFileBinding
    from metroliza.reports.report_grouping_rules import ReportGroupingPreset


WORKSPACE_FILTER = "Metroliza workspace (*.metroliza-workspace)"
_MAX_WORKSPACE_BYTES = 64 * 1024
_WORKSPACE_VERSION = 3
_REPORT_ANALYSIS_VERSION = 4
_REPORT_EXPORT_VERSION = 5
_SUPPORTED_WORKSPACE_VERSIONS = frozenset({
    1, 2, _WORKSPACE_VERSION, _REPORT_ANALYSIS_VERSION, _REPORT_EXPORT_VERSION,
})
_RELINK_FIELDS = ("source", "database")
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
        directory = path_is_dir(path)
        revision, digests = _fingerprint(path, directory, portable=portable)
        return cls(str(path), directory, *revision.identity, digests[0], portable=portable)

    @property
    def local_path(self) -> str | None:
        return self.path if Path(self.path).is_absolute() else None

    @property
    def name(self) -> str:
        if self.local_path is not None:
            return Path(self.path).name
        windows_path = PureWindowsPath(self.path)
        return windows_path.name if windows_path.is_absolute() else PurePosixPath(self.path).name

    def matches(self, path, *, require_content=False):
        try:
            candidate = Path(path)
            if self.portable and not candidate.is_absolute():
                return False
            candidate = candidate.resolve(strict=True)
            if self.directory != path_is_dir(candidate):
                return False
            if not self.portable and not require_content:
                info = candidate.stat()
                if info.st_ino and (self.device, self.inode) == volume_and_file(info):
                    return True
            _, digests = _fingerprint(candidate, self.directory, portable=self.portable)
            return self.digest in digests
        except (OSError, ValueError):
            return False


@dataclass(frozen=True)
class SavedWorkspace:
    page: str
    source: WorkspaceLocation | None
    database: WorkspaceLocation | None
    report_grouping_draft: ReportGroupingPreset | None = None
    report_filter: FilterState | None = None
    export_options: ExportOptions | None = None
    machine_specific: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkspaceDiagnostic:
    field: str
    name: str
    code: str
    action: str
    requires_relink: bool = True


@dataclass(frozen=True)
class PreparedWorkspace:
    """Verified paths only. The original, possibly unavailable references remain in state."""

    filename: Path
    state: SavedWorkspace
    diagnostics: tuple[WorkspaceDiagnostic, ...]
    database_binding: SQLiteFileBinding | None
    source: str | Path | None
    database: str | Path | None
    _checks: tuple[_InputCheck, ...] = ()
    accepted_changes: frozenset[str] = frozenset()
    _builtin_only: bool = False

    @property
    def locations(self):
        return {field: getattr(self, field) for field in _RELINK_FIELDS}

    @property
    def unresolved(self):
        return [issue.field for issue in self.diagnostics if issue.requires_relink]

    def __iter__(self):
        # Preserve the original three-value preparation contract.
        yield self.state
        yield self.unresolved
        yield self.database_binding

    def relink(self, replacements: Mapping[str, str | Path | None], accept_changed_inputs=()) -> PreparedWorkspace:
        """Accept only explicitly named, checked changes. All replacements must match the saved content."""
        if not isinstance(replacements, Mapping):
            raise ValueError("Choose workspace inputs by field name.")
        changes = dict(replacements)
        accepted = frozenset(accept_changed_inputs)
        changed = {issue.field for issue in self.diagnostics if issue.code == "changed"}
        if not accepted <= changed or accepted.intersection(changes):
            raise ValueError("Only a changed input at its checked location can be accepted.")
        choices = self.locations
        for field in accepted:
            choices[field] = getattr(self.state, field).local_path
        selected = _relink_choices(self.state, {**choices, **changes})
        accepted = accepted.union(self.accepted_changes).difference(changes)
        checks, binding = _verify_inputs(self.state, selected, self._checks, accepted, self._builtin_only)
        notices = tuple(issue for issue in self.diagnostics if issue.field not in changes and issue.field not in accepted)
        return replace(
            self, diagnostics=notices, database_binding=binding, **selected,
            _checks=checks, accepted_changes=accepted,
        )


@dataclass(frozen=True)
class WorkspaceFormatInspection:
    """Envelope facts only. Not a validated or loadable workspace."""

    version: int
    has_reader: bool


class _UnstableInput(ValueError):
    def __init__(self):
        super().__init__("An input changed while it was being checked. Wait for writes to finish and open it again.")


class _WrongKind(ValueError):
    pass


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _report_files(root, builtin_only):
    if builtin_only:
        # Match the CLI preflight scope without starting the PDF backend or plugins.
        extensions = {".pdf"}
    else:
        from metroliza.parsing.preflight import supported_report_file_extensions

        extensions = supported_report_file_extensions()
    # rglob can silently skip inaccessible subtrees. Never offer to accept a partial scan.
    pending = [root]
    while pending:
        for child in pending.pop().iterdir():
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(child)
            elif stat.S_ISREG(info.st_mode) and child.suffix.lower() in extensions:
                yield child, _stamp(info)


def _file_entries(path, info):
    yield path, _stamp(info)
    wal = path.with_name(path.name + "-wal")
    try:
        log = wal.stat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(log.st_mode):
        raise OSError("Cannot verify the write-ahead log.")
    if log.st_size:
        yield wal, _stamp(log)


@dataclass(frozen=True)
class _InputRevision:
    """Cheap recheck across hashing, user confirmation and relinking, including the WAL."""

    path: Path
    directory: bool
    identity: tuple[int, int]
    entries: tuple[tuple[Path, tuple[int, ...]], ...]
    builtin_only: bool

    @classmethod
    def capture(cls, path, directory, builtin_only):
        path = Path(path).resolve(strict=True)
        info = path.stat()
        expected_kind = stat.S_ISDIR if directory else stat.S_ISREG
        if not expected_kind(info.st_mode):
            raise _WrongKind("Choose a folder." if directory else "Choose a regular file.")
        if directory:
            try:
                entries = sorted(_report_files(path, builtin_only), key=lambda entry: entry[0].as_posix())
            except (FileNotFoundError, NotADirectoryError) as exc:
                raise _UnstableInput() from exc
        else:
            entries = _file_entries(path, info)
        return cls(path, directory, volume_and_file(info), tuple(entries), builtin_only)

    def require_current(self, path):
        try:
            if self == self.capture(path, self.directory, self.builtin_only):
                return
        except (FileNotFoundError, NotADirectoryError, _WrongKind):
            pass
        raise _UnstableInput()


def _file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _folder_digest(entries):
    digest = hashlib.sha256()
    for entry in entries:
        digest.update(json.dumps(entry).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _content_digests(revision, portable):
    if not revision.directory:
        # An active database may hold committed changes in its write-ahead log.
        main, *log = [_file_digest(child) for child, _ in revision.entries]
        return (f"{main}/{log[0] if log else ''}",)
    rows = [(child.relative_to(revision.path).as_posix(), _file_digest(child)) for child, _ in revision.entries]
    if portable:
        return (_folder_digest(rows),)
    # V1/V2 sorted native Path components. Compute both historical orderings
    # from the same file hashes, without relaxing the v3+ portable contract.
    posix = _folder_digest(sorted(rows, key=lambda row: PurePosixPath(row[0])))
    windows = _folder_digest(sorted(rows, key=lambda row: PureWindowsPath(row[0])))
    return (windows, posix) if os.name == "nt" else (posix, windows)


def _fingerprint(path, directory, *, portable, builtin_only=False):
    revision = _InputRevision.capture(path, directory, builtin_only)
    try:
        digests = _content_digests(revision, portable)
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
        raise _UnstableInput() from exc
    revision.require_current(path)
    return revision, digests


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
        _portable_path_parts(relative, relative == "." and path_is_dir(path))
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


def supports_workspace_filter(value):
    """Only store a selection that can be reconstructed without SQL or expression text."""
    if type(value) is not FilterState:
        return False
    axes = value.ax_values
    return value == REPORT_NOK_FILTER or (
        type(axes) is tuple and bool(axes)
        and all(type(axis) is str and axis and axis == axis.strip() and axis.isprintable() for axis in axes)
        and value == FilterState(ax_values=axes)
    )


def workspace_filter_query(value: FilterState) -> str:
    from metroliza.reports.report_query_service import build_measurement_filter_query

    if not supports_workspace_filter(value):
        raise ValueError("Choose the Only NOK measurements filter or an axis selection by itself.")
    return build_measurement_filter_query(**asdict(value))


# These are local Reports choices. Paths, worker limits and external integrations
# never come from the file. Rebuild derived settings through the export contract.
_EXPORT_FIELDS = (
    "preset", "export_type", "export_target", "sorting_parameter", "violin_plot_min_samplesize",
    "summary_plot_scale", "hide_ok_results", "generate_summary_sheet", "generate_html_dashboard",
    "group_analysis_level", "group_analysis_scope", "dashboard_visual_settings",
)


def _export_values(options):
    from metroliza.exporting.contracts import ExportOptions

    if type(options) is not ExportOptions:
        raise ValueError("Choose local Reports export settings before saving the workspace.")
    return {key: getattr(options, key) for key in _EXPORT_FIELDS}


def _read_export_options(values, has_draft):
    if values is None:
        return None
    from metroliza.exporting.contracts import validate_export_options
    from metroliza.exporting.export_dialog_service import build_export_options_payload

    if type(values) is not dict or values.keys() != set(_EXPORT_FIELDS):
        raise ValueError("Invalid Reports export settings.")
    options = validate_export_options(build_export_options_payload(
        values["preset"], values["export_type"], None, values["sorting_parameter"],
        values["violin_plot_min_samplesize"], values["summary_plot_scale"], values["hide_ok_results"],
        generate_html_dashboard=values["generate_html_dashboard"],
        group_analysis_level=values["group_analysis_level"], group_analysis_scope=values["group_analysis_scope"],
        dashboard_visual_settings=values["dashboard_visual_settings"],
    ))
    # Reject implicit defaults, lossy conversions and unrecognized nested fields.
    if json.dumps(values, sort_keys=True, allow_nan=False) != json.dumps(
        _export_values(options), sort_keys=True, allow_nan=False,
    ):
        raise ValueError("Invalid Reports export settings.")
    if options.group_analysis_level != "off" and not has_draft:
        raise ValueError("Save the Reports grouping rules with the group analysis.")
    return options


def _report_analysis_payload(state):
    if state.export_options is None and state.report_filter == REPORT_NOK_FILTER:
        return _REPORT_ANALYSIS_VERSION, {"filter": {"status_code_values": ["nok"]}}
    if state.report_filter is None:
        raise ValueError("Save the Reports filter with its export settings.")
    selection = ({"ax_values": state.report_filter.ax_values} if state.report_filter.ax_values
                 else {"status_code_values": ["nok"]})
    options = state.export_options
    values = None if options is None else _export_values(options)
    if _read_export_options(values, state.report_grouping_draft is not None) != options:
        raise ValueError("Choose local Reports export settings before saving the workspace.")
    return _REPORT_EXPORT_VERSION, {"filter": selection, "export": values}


def _workspace_notices(payload):
    state = payload["state"]
    notices = []
    if legacy_surface_name(state["page"]):
        notices.append("This workspace refers to a legacy page. Its saved page name will be kept.")
    if payload["version"] == 1 and (payload.keys() - {"version", "state"} or state.keys() - {"page", "source", "database"}):
        notices.append("Unknown fields will not be saved. Save a copy to keep the original.")
    return tuple(notices)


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
    if state.report_filter is not None or state.export_options is not None:
        version, serialized["report_analysis"] = _report_analysis_payload(state)
    payload = json.dumps({"version": version, "state": serialized}, ensure_ascii=False).encode("utf-8")
    if len(payload) > _MAX_WORKSPACE_BYTES:
        raise ValueError("The workspace exceeds the 64 KiB file limit. Simplify the grouping draft and try again.")
    return payload


def _validate_report_filter_for_save(report_filter, database_path, database_binding):
    workspace_filter_query(report_filter)
    if not database_path or database_binding is None or database_binding.identity is None:
        raise ValueError("Select the Reports database again before saving its filter.")


def _sweep_workspace_staging(folder, prefix, before_ns):
    # NamedTemporaryFile adds eight random characters. Never sweep anonymous
    # tmp* files from older clients, directories, symlinks or another output.
    pattern = re.compile(re.escape(prefix) + r"[a-z0-9_]{8}\.tmp")
    try:
        for candidate in folder.iterdir():
            if not pattern.fullmatch(candidate.name):
                continue
            try:
                info = candidate.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_mtime_ns < before_ns:
                    candidate.unlink()
            except OSError:
                continue  # Best effort. An inaccessible leftover must not prevent a save.
    except OSError:
        return


def _publish_workspace(destination, payload, consents, guard):
    from metroliza.charts.export_html_dashboard import _dashboard_publication_lock

    # Hold the publisher's reentrant lock through staging too. Another save
    # cannot mistake an active writer's older temporary for an orphan.
    prefix = ".metroliza-workspace-" + hashlib.sha256(os.fsencode(destination.name)).hexdigest()[:24] + "-"
    started = time.time_ns()
    with _dashboard_publication_lock(destination):
        _sweep_workspace_staging(destination.parent, prefix, started)
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=prefix, suffix=".tmp", delete=False) as stream:
            staged = Path(stream.name)
        try:
            staged.write_bytes(payload)
            publish_output(staged, destination, consents=consents, **guard)
        finally:
            staged.unlink(missing_ok=True)


def write_workspace(path, snapshot, page, consents=(), report_grouping_draft=None,
                    database_binding: SQLiteFileBinding | None = None, report_filter: FilterState | None = None,
                    export_options: ExportOptions | None = None):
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
    state = SavedWorkspace(page, source, database, report_grouping_draft, report_filter, export_options)
    payload = _workspace_payload(state, relative_source, relative_database)
    guard = {"should_cancel": check_database} if database_binding is not None else {}
    _publish_workspace(destination, payload, consents, guard)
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
    if "\0" in location.path:
        raise ValueError("The saved workspace contains an invalid location.")
    # Absolute references from another OS are relinkable, never local candidates.
    if not (PurePosixPath(location.path).is_absolute() or PureWindowsPath(location.path).is_absolute()):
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


def _read_report_analysis(state, version):
    if version < _REPORT_ANALYSIS_VERSION:
        if "report_analysis" in state:
            raise ValueError("This workspace version does not support Reports analysis settings.")
        return None, None
    analysis = state.get("report_analysis")
    if state.get("database") is None or type(analysis) is not dict:
        raise ValueError("Invalid Reports workspace analysis settings.")
    if version == _REPORT_ANALYSIS_VERSION:
        if analysis != {"filter": {"status_code_values": ["nok"]}}:
            raise ValueError("Invalid Reports workspace analysis settings.")
        return REPORT_NOK_FILTER, None
    if analysis.keys() != {"filter", "export"}:
        raise ValueError("Invalid Reports workspace analysis settings.")
    raw = analysis["filter"]
    if raw == {"status_code_values": ["nok"]}:
        selection = REPORT_NOK_FILTER
    elif type(raw) is dict and raw.keys() == {"ax_values"} and type(raw["ax_values"]) is list:
        selection = FilterState(ax_values=tuple(raw["ax_values"]))
    else:
        raise ValueError("Invalid Reports workspace filter.")
    workspace_filter_query(selection)
    return selection, _read_export_options(analysis["export"], state.get("report_grouping_draft") is not None)


def _read_workspace_payload(filename):
    """Validate the bounded, duplicate-free envelope without interpreting saved settings."""
    filename = Path(filename).resolve(strict=True)
    with filename.open("rb") as stream:
        content = stream.read(_MAX_WORKSPACE_BYTES + 1)
    if len(content) > _MAX_WORKSPACE_BYTES:
        raise ValueError
    payload = json.loads(content, object_pairs_hook=_unique_members)
    version = payload["version"]
    if type(version) is not int or version < 1 or not isinstance(payload["state"], dict):
        raise ValueError
    return filename, payload


def _read_workspace_state(filename):
    try:
        filename, payload = _read_workspace_payload(filename)
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("This file is not a supported Metroliza workspace.") from exc
    version = payload["version"]
    if version not in _SUPPORTED_WORKSPACE_VERSIONS:
        raise ValueError(
            "This file was saved by a newer version of Metroliza. "
            f"Version {version} is not a supported Metroliza workspace format. Update Metroliza to open it."
        )
    state = payload["state"]
    try:
        report_filter, options = _read_report_analysis(state, version)
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError(
            "This file is not a supported Metroliza workspace. Its analysis settings are invalid "
            "or were saved by a newer version of Metroliza. Try a newer version or a backup copy."
        ) from exc
    return filename, payload, report_filter, options


def read_workspace(filename):
    filename, payload, report_filter, options = _read_workspace_state(filename)
    version, state = payload["version"], payload["state"]
    try:
        if not isinstance(state["page"], str):
            raise ValueError
        root = filename.parent if version >= _WORKSPACE_VERSION else None
        source = _read_location(state["source"], root)
        database = _read_location(state["database"], root)
        if database is not None and database.directory:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("This file is not a supported Metroliza workspace.") from exc
    draft = None
    if version >= 2:
        try:
            allowed = {"page", "source", "database", "report_grouping_draft"}
            if version >= _REPORT_ANALYSIS_VERSION:
                allowed.add("report_analysis")
            if set(payload) != {"version", "state"} or state.keys() - allowed:
                raise ValueError("Unsupported workspace fields.")
            draft = _read_grouping_draft(state.get("report_grouping_draft"), database)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError(f"The saved Reports grouping draft is invalid. {exc}") from exc
    absolute = tuple(name for name in _RELINK_FIELDS if state[name] and "path" in state[name])
    return SavedWorkspace(
        state["page"], source, database, draft, report_filter, options, absolute, notices=_workspace_notices(payload),
    )


def inspect_workspace(filename) -> WorkspaceFormatInspection:
    """Report a workspace's format version and whether this build has a reader for it.

    Only the ``version`` and ``state`` envelope is interpreted. Saved locations, unknown fields and
    the state's contents are never loaded or checked, so newer formats can be inspected.
    """
    try:
        _, payload = _read_workspace_payload(filename)
        version = payload["version"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError("This file is not a Metroliza workspace.") from exc
    return WorkspaceFormatInspection(version, version in _SUPPORTED_WORKSPACE_VERSIONS)


@dataclass(frozen=True)
class _InputCheck:
    field: str
    code: str | None
    revision: _InputRevision | None = None
    binding: SQLiteFileBinding | None = None


def _database_binding(state, path, changed):
    from metroliza.reports.db import SQLiteFileBinding, SQLiteSnapshotBinding

    if not changed and state.report_grouping_draft is None and state.report_filter is None:
        return None
    binding = SQLiteFileBinding.capture(path)
    if binding.identity is None:
        raise _UnstableInput()
    if changed or state.report_filter is not None:
        return SQLiteSnapshotBinding.from_binding(binding)
    return binding


def _match_location(state, field, path, builtin_only=False):
    from metroliza.reports.db import DatabaseSourceChanged

    location = getattr(state, field)
    if path is None or not Path(path).is_absolute():
        return _InputCheck(field, "machine_specific")
    try:
        revision, digests = _fingerprint(
            path, location.directory, portable=location.portable, builtin_only=builtin_only,
        )
        changed = location.digest not in digests
        binding = _database_binding(state, path, changed) if field == "database" else None
        if binding is not None:
            revision.require_current(path)
            binding.require(path)
        return _InputCheck(field, "changed" if changed else None, revision, binding)
    except _WrongKind:
        return _InputCheck(field, "wrong_kind")
    except (FileNotFoundError, NotADirectoryError):
        return _InputCheck(field, "missing")
    except (DatabaseSourceChanged, _UnstableInput):
        return _InputCheck(field, "unstable")
    except (OSError, ValueError, RuntimeError):
        return _InputCheck(field, "unavailable")


_INPUT_ACTIONS = {
    "machine_specific": "Locate an unchanged copy on this computer.",
    "missing": "Locate the original or an unchanged copy and relink it.",
    "wrong_kind": "The saved file or folder has been replaced by a different kind of item. Locate an unchanged copy.",
    "unavailable": "Check read permissions and try again, or locate an unchanged copy.",
    "unstable": "Wait for input changes to finish and reopen the workspace, or locate an unchanged copy.",
    "changed": (
        "Locate another unchanged copy or use the current content. Results may differ. "
        "The next workspace save will record the new input identity."
    ),
}


def _input_diagnostic(location, check):
    if check.code is None:
        return WorkspaceDiagnostic(
            check.field, location.name, "machine_specific",
            "This verified path is machine-specific. Copy the input beside the workspace and relink it for portability.",
            requires_relink=False,
        )
    return WorkspaceDiagnostic(check.field, location.name, check.code, _INPUT_ACTIONS[check.code])


def prepare_workspace(filename: str | Path, *, builtin_only: bool = False) -> PreparedWorkspace:
    """Check inputs once. Use the built-in report scope for read-only CLI calls."""
    state = read_workspace(filename)
    diagnostics = []
    checks = []
    locations = dict.fromkeys(_RELINK_FIELDS)
    database_binding = None
    for field in _RELINK_FIELDS:
        location = getattr(state, field)
        if location is None:
            continue
        check = _match_location(state, field, location.local_path, builtin_only)
        checks.append(check)
        if check.code is None:
            locations[field] = location.local_path
            if field == "database":
                database_binding = check.binding
        if check.code or field in state.machine_specific:
            diagnostics.append(_input_diagnostic(location, check))
    return PreparedWorkspace(
        Path(filename).absolute(), state, tuple(diagnostics), database_binding, **locations,
        _checks=tuple(checks), _builtin_only=builtin_only,
    )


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


def _verify_inputs(state, choices, previous=(), accepted=frozenset(), builtin_only=False):
    cached = {check.field: check for check in previous if check.revision is not None}
    checks = []
    database_binding = None
    for field, path in choices.items():
        if path is None:
            continue
        check = cached.get(field)
        if check is not None and (field in accepted or Path(path).resolve() == check.revision.path):
            check.revision.require_current(path)
        else:
            check = _match_location(state, field, path, builtin_only)
        if check.code and not (field in accepted and check.code == "changed"):
            raise ValueError(
                f"The selected location did not match the saved {field}. Choose the original or an unchanged copy."
            )
        if check.binding is not None:
            check.binding.require(path)
            database_binding = check.binding
        checks.append(check)
    return tuple(checks), database_binding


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
    _, database_binding = _verify_inputs(state, choices)
    return choices, state, database_binding
