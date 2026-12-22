"""Private analysis receipts and portable bundles of generated outputs."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from enum import StrEnum
import hashlib
from heapq import heappush, heappushpop
import json
import logging
import os
import re
from pathlib import Path
import stat
import tempfile
from time import monotonic
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

from metroliza.analytics.baseline_manifest import (
    SHARING_PROJECTION_VERSION,
    BaselineManifest,
    project_for_sharing,
)
from metroliza.app.analysis_history_policy import history_recording_enabled
from metroliza.app.bundle_resources import (
    DASHBOARD_ASSETS, OUTPUT_SUFFIXES, PLOTLY_NOTICE, PLOTLY_SCRIPT, BoundedZipReader, validate_member_names,
)
from metroliza.app.evidence_bundle import (
    EXTRACT, INDEX, INDEX_VERSION, README, RUN, RUN_VERSION, BundlePlan, inventory_notices, make_plan, valid_run_identity,
)
from metroliza.app.run_manifest import artifact_manifest
from metroliza.app.version import RELEASE_VERSION
from metroliza.exporting.output_publication import publish_output
from metroliza.shared.local_app_paths import local_metroliza_directory
from metroliza.shared.path_checks import iter_tree, path_is_dir, path_is_file
from metroliza.shared.staging_directories import INHERITING_PRIVATE_MODE


_MAX_RECEIPT_BYTES = 2_000_000
_RECENT_LIMIT = 100
_MAX_LIST_ENTRIES = 20_000
_MAX_LIST_BYTES = 16 * 1024**2
_MAX_LIST_SECONDS = 3
_RECEIPT_TIME_FORMAT = "%Y%m%dT%H%M%S%fZ"
_RECEIPT_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{32}\.json")
_BASELINE_MEMBER_NAME = re.compile(r"baselines/[0-9a-f]{32}-v[1-9][0-9]*\.json")
_BUNDLE_CHUNK_BYTES = 1024**2
# Allow space beyond the bounded history receipt for escaped names, digests and ZIP metadata.
_MAX_BUNDLE_METADATA_BYTES = 4 * _MAX_RECEIPT_BYTES
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class AnalysisListing:
    receipts: tuple[dict, ...]
    partial: bool = False


class BundleVerification(StrEnum):
    """Result of checking a published results ZIP against its internal manifest."""

    VERIFIED = "verified"
    INVALID = "invalid"
    UNSUPPORTED = "unsupported"
    MEMBER_MISMATCH = "member_mismatch"
    HASH_MISMATCH = "hash_mismatch"
    CANCELLED = "cancelled"


def _history_directory():
    return local_metroliza_directory() / "analysis-history"


def _file_stamp(path):
    from metroliza.reports.db import file_stat_stamp

    return file_stat_stamp(path)


def capture_source_stamp(source):
    """Capture the input identity before reading it, including a live SQLite WAL."""
    from metroliza.reports.db import capture_sqlite_source_stamp

    return capture_sqlite_source_stamp(source)


def _asset_files(directory, outputs):
    if not any(path.parent == directory.parent and path.suffix.lower() in {".htm", ".html"}
               for path in outputs):
        raise ValueError("Dashboard resources must be next to the dashboard.")
    for path in sorted(iter_tree(directory)):
        if path.is_symlink():
            raise ValueError("A dashboard resource points outside the result. Run the analysis again.")
        is_plotly_notice = (
            path.name == PLOTLY_NOTICE and path_is_file(path.with_name(PLOTLY_SCRIPT))
        )
        if path_is_file(path) and (path.suffix.lower() in DASHBOARD_ASSETS or is_plotly_notice):
            yield path.relative_to(directory.parent).as_posix(), str(path), _file_stamp(path)


def _output_entries(paths):
    values = tuple(dict.fromkeys(Path(path).absolute() for path in paths if path))
    if any(path.is_symlink() for path in values):
        raise ValueError("The result contains a shortcut instead of a published file.")
    files = [path for path in values if path_is_file(path) and path.suffix.lower() in OUTPUT_SUFFIXES]
    entries = [(path.name, str(path), _file_stamp(path)) for path in files]
    for directory in (path for path in values if path_is_dir(path)):
        entries.extend(_asset_files(directory, files))
    return files, entries


def _recorded_digests(entries):
    hashes = {}
    for name, raw_path, stamp in entries:
        path = Path(raw_path)
        if path.is_symlink() or not path_is_file(path) or _file_stamp(path) != stamp:
            raise ValueError("An output changed before recording the analysis. Run the analysis again.")
        with path.open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.is_symlink() or _file_stamp(path) != stamp:
            raise ValueError("An output changed while recording the analysis. Run the analysis again.")
    return hashes


@dataclass(frozen=True)
class PendingAnalysis:
    target: Path
    entry: dict

    @property
    def output_bytes(self):
        return sum(stamp[2] for _, _, stamp in self.entry["entries"])

    def save(self):
        hashes = _recorded_digests(self.entry["entries"])
        entry = {**self.entry, "artifact_sha256": hashes}
        if "manifest" in entry:
            entry["manifest"] = {**entry["manifest"], "artifacts": artifact_manifest(entry["entries"], hashes)}
        return _save_analysis(self.target, entry)


def record_analysis(receipt, *, directory=None):
    pending = prepare_analysis_record(receipt, directory=directory)
    return pending.save() if pending is not None else None


def prepare_analysis_record(receipt, *, directory=None):
    """Capture policy, timestamp and file identities before handing slow reads to a worker."""
    if history_recording_enabled() is not True:
        return None
    files, entries = _output_entries((*receipt["artifacts"], *receipt.get("assets", ())))
    manifest = receipt.get("manifest")
    if not files and manifest is None:
        return None
    source = str(Path(receipt["source"]).absolute()) if receipt.get("source") else None
    current_stamp = None if "report_folder_revision" in receipt else capture_source_stamp(source)
    submitted_stamp = receipt.get("source_stamp", current_stamp)
    timestamp = datetime.now(timezone.utc)
    run_id = manifest["run_id"] if manifest is not None else uuid4().hex
    if not re.fullmatch("[a-f0-9]{32}", run_id):
        raise ValueError("Invalid history run ID.")
    name = f"{timestamp.strftime(_RECEIPT_TIME_FORMAT)}-{run_id}.json"
    entry = {
        "version": 1,
        "at": timestamp.isoformat(),
        "run_id": run_id,
        "application_version": RELEASE_VERSION,
        "kind": str(receipt["kind"]),
        "source": source,
        "source_stamp": submitted_stamp,
        "source_changed_during_run": bool(
            source and submitted_stamp and current_stamp is not None and submitted_stamp != current_stamp
        ),
        "settings": _private_settings(receipt),
        "files": [str(path) for path in files],
        "entries": entries,
    }
    if receipt.get("extensions"):
        from metroliza.app.evidence_bundle import extension_records

        entry.update(extension_records(receipt["extensions"]))
    if manifest is not None:
        entry["manifest"] = _bind_manifest(entry, manifest, current_stamp, name)
    if "report_folder_revision" in receipt:
        entry["report_folder_revision"] = receipt["report_folder_revision"]
    root = Path(directory) if directory is not None else _history_directory()
    return PendingAnalysis(root / name, entry)


_SCOPE_NUMBERS = {
    "Selected source reports", "Analysed measurement rows", "Report scope schema",
    "Analysis method version", "Capability method version", "Recipe format version",
    "Recipe method version", "Violin minimum observations", "Summary Y-axis scale",
}
_SCOPE_FLAGS = {"Extended plots", "HTML dashboard", "Hide OK-only columns"}
_SCOPE_TEXT = {
    "Report scope": r"Selected database|[0-9,]+ approved imported reports",
    "Parser IDs": r"[\w.-]{1,80}(?:, [\w.-]{1,80}){0,11}(?: and more)?",
    "Data through (report date)": r"Unavailable|\d{4}-\d\d-\d\d(?: \(other report dates unavailable\))?",
    "Metroliza version": r"\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?",
    "Analysis method": "Reports measurements by reference or report, header and axis",
    "Group Analysis effective scope": "Auto|Single Reference|Multi Reference",
    "Group analysis": "Off|Light|Standard",
    "Recipe ID": r"[\w.-]{1,80}",
    "Preset": "Main plots|Extended plots|HTML dashboard only",
    "Target": r"Excel workbook(?: \+ Google Sheets)?|Standalone HTML dashboard",
    "Chart type": "Line|Scatter",
    "Sort by": "Date|Sample number",
    "Filters": "All measurements in the report scope|Custom measurement filter",
    "Grouping": "No group assignments",
}


def _private_settings(receipt):
    settings = receipt.get("settings", {})
    if receipt["kind"] != "reports" or "manifest" not in receipt:
        return settings
    # The same signal serves the preview, including free-text descriptions and group names.
    return {
        key: value for key, value in settings.items()
        if (key in _SCOPE_NUMBERS and type(value) is int)
        or (key in _SCOPE_FLAGS and type(value) is bool)
        or (key in _SCOPE_TEXT and isinstance(value, str) and re.fullmatch(_SCOPE_TEXT[key], value))
    }


def _bind_manifest(entry, manifest, current_stamp, name):
    if manifest.get("input_basis") == "report-selection-v1":
        # A change to the live database cannot mutate the worker's frozen input.
        return {**manifest, "run_receipt_id": Path(name).stem}
    bound = {**manifest, "run_receipt_id": Path(name).stem,
             "source_changed_during_run": entry["source_changed_during_run"]}
    if not current_stamp or entry["source_changed_during_run"]:
        bound["input_sha256"] = None
    return bound


def _receipt_identity(info, content):
    # Qt may convert numeric values in a QVariantMap. Keep the binding opaque and in memory.
    return f"{info.st_dev}:{info.st_ino}:{hashlib.sha256(content).hexdigest()}"


def _save_analysis(target, entry):
    root = target.parent
    root.mkdir(parents=True, exist_ok=True, mode=INHERITING_PRIVATE_MODE)
    content = json.dumps(entry, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(content) > _MAX_RECEIPT_BYTES:
        raise ValueError("The result has too many entries to record in analysis history.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            identity = _receipt_identity(os.fstat(stream.fileno()), content)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {**entry, "_receipt_identity": identity}


def _recent_receipt_names(root, interrupted, day_bounds):
    names = []
    partial = False
    try:
        with os.scandir(root) as children:
            for index, item in enumerate(children):
                if index >= _MAX_LIST_ENTRIES or interrupted():
                    return names, True
                name = item.name
                if not name.endswith(".json"):
                    continue
                if day_bounds is not None and not (
                    day_bounds[0] <= name < day_bounds[1] and _RECEIPT_NAME.fullmatch(name)
                ):
                    continue
                if not item.is_file(follow_symlinks=False):
                    continue
                if len(names) < _RECENT_LIMIT:
                    heappush(names, name)
                else:
                    heappushpop(names, name)
                    partial = day_bounds is not None
    except FileNotFoundError:
        return names, bool(names)
    except OSError:
        return names, True
    return names, partial


def _read_receipt(path, budget):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        named = path.lstat()
        if (not stat.S_ISREG(named.st_mode) or not os.path.samestat(info, named)
                or info.st_size > _MAX_RECEIPT_BYTES):
            return b"", info
        return stream.read(min(budget, _MAX_RECEIPT_BYTES) + 1), info


def load_recent_analyses(*, directory=None, day=None, cancelled=lambda: False):
    """List recent receipts overall or on a local calendar day within the same read budgets."""
    root = Path(directory) if directory is not None else _history_directory()
    deadline = monotonic() + _MAX_LIST_SECONDS
    day_bounds = None
    if day is not None:
        try:
            midnight = datetime.combine(day, time.min)
            day_bounds = tuple(
                instant.astimezone(timezone.utc).strftime(_RECEIPT_TIME_FORMAT)
                for instant in (midnight, midnight + timedelta(days=1))
            )
        except (OSError, OverflowError, ValueError):
            return AnalysisListing(())

    def interrupted():
        return cancelled() or monotonic() >= deadline

    names, partial = _recent_receipt_names(root, interrupted, day_bounds)
    budget = _MAX_LIST_BYTES
    receipts = []
    for name in sorted(names, reverse=True):
        if interrupted() or budget <= 0:
            partial = True
            break
        try:
            content, info = _read_receipt(root / name, budget)
            budget -= len(content)
            if budget < 0:
                partial = True
                break
            if 0 < len(content) <= _MAX_RECEIPT_BYTES:
                receipt = json.loads(content)
                if _readable_receipt(receipt) and (
                    day is None or datetime.fromisoformat(receipt["at"]).astimezone().date() == day
                ):
                    receipt["_receipt_identity"] = _receipt_identity(info, content)
                    receipts.append(receipt)
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            continue
    return AnalysisListing(tuple(receipts), partial or interrupted())


def recent_analyses(*, directory=None):
    yield from load_recent_analyses(directory=directory).receipts


def _readable_receipt(receipt):
    datetime.fromisoformat(receipt["at"]).astimezone()
    return (
        receipt["version"] == 1
        and isinstance(receipt["kind"], str)
        and isinstance(receipt.get("manifest", {}), dict)
        and isinstance(receipt["entries"], list)
        and isinstance(receipt["settings"], dict)
        and isinstance(receipt["files"], list)
        and (bool(receipt["files"]) or isinstance(receipt.get("manifest"), dict))
        and all(isinstance(path, str) for path in receipt["files"])
    )


def delete_analysis(receipt, *, directory=None):
    """Delete only the selected, unchanged local receipt. Never follow stored paths."""
    root = Path(directory) if directory is not None else _history_directory()
    at = datetime.fromisoformat(receipt["at"]).astimezone(timezone.utc)
    name = f"{at.strftime(_RECEIPT_TIME_FORMAT)}-{receipt.get('run_id')}.json"
    if not _RECEIPT_NAME.fullmatch(name) or root.is_symlink():
        raise ValueError("Invalid history identity.")
    target = root / name
    original = target.lstat()
    if not stat.S_ISREG(original.st_mode) or original.st_nlink != 1:
        raise ValueError("Expected a single private receipt.")
    content, info = _read_receipt(target, _MAX_RECEIPT_BYTES)
    if (receipt.get("_receipt_identity") != _receipt_identity(info, content)
            or not os.path.samestat(original, info)):
        raise ValueError("History entry changed. Refresh the list.")
    stored = json.loads(content)
    if (stored.get("run_id") != receipt["run_id"] or not _readable_receipt(stored)
            or not os.path.samestat(original, target.lstat())):
        raise ValueError("History entry changed. Refresh the list.")
    target.unlink()


def has_report_folder_revision(receipt):
    value = receipt.get("report_folder_revision")
    return bool(isinstance(receipt.get("source"), str) and receipt["source"]
                and isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))


def analysis_is_stale(receipt, *, cancelled=lambda: False):
    """Return True for a known change, False for a match or absent source, and None when unknown."""
    source = receipt.get("source")
    if "report_folder_revision" in receipt:
        if not has_report_folder_revision(receipt):
            return None
        from metroliza.parsing.report_folder_revision import revision_from_folder

        current = revision_from_folder(source, outputs=receipt["files"], cancelled=cancelled)
        return None if current is None else current != receipt["report_folder_revision"]
    if receipt.get("kind") == "recipe" and source:
        try:
            if path_is_dir(source):
                return None  # Older folder receipts contain only the parent directory stat.
        except (OSError, TypeError, ValueError):
            return None
    if receipt.get("source_changed_during_run"):
        return True
    if not source:
        return False
    stored = receipt.get("source_stamp")
    if not stored:
        return None
    current = capture_source_stamp(source)
    return None if current is None else current != stored


def result_still_matches(receipt, path):
    path = Path(path)
    try:
        if path.is_symlink() or not path_is_file(path):
            return False
        stamp = _file_stamp(path)
        return any(raw_path == str(path) and expected == stamp for _, raw_path, expected in receipt["entries"])
    except (OSError, TypeError, ValueError):
        return False


def _copy_to_archive(archive, name, data):
    digest = hashlib.sha256()
    with archive.open(name, "w", force_zip64=True) as member:
        for block in iter(lambda: data.read(_BUNDLE_CHUNK_BYTES), b""):
            digest.update(block)
            member.write(block)
    return digest.hexdigest()


def _prepare_baseline_projections(baseline_manifests):
    projections = {}
    remaining = _MAX_BUNDLE_METADATA_BYTES
    for baseline in baseline_manifests:
        payload = project_for_sharing(baseline)
        name = f"baselines/{baseline.baseline_id}-v{baseline.version}.json"
        if not _BASELINE_MEMBER_NAME.fullmatch(name):
            raise ValueError("Invalid baseline projection member name.")
        if name in projections:
            raise ValueError("The bundle contains a duplicate baseline version.")
        remaining -= len(payload)
        if remaining < 0:
            raise ValueError("Baseline projections exceed the results ZIP metadata size limit.")
        projections[name] = payload
    return projections


def plan_results_bundle(
    receipt, *, outputs=None, sanitized_data=None, baseline_manifests: Iterable[BaselineManifest] = (),
) -> BundlePlan:
    """Preview exactly the published outputs and explicit additions to be shared."""
    projections = _prepare_baseline_projections(baseline_manifests)
    return make_plan(receipt, outputs, sanitized_data, projections, _MAX_BUNDLE_METADATA_BYTES)


def _write_bundle(staged, plan):
    with ZipFile(staged, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        for file in plan.files:
            file.check()
            with file.path.open("rb") as data:
                digest = _copy_to_archive(archive, file.name, data)
            file.check()
            if digest != file.sha256:
                raise ValueError("A file changed after preview. Review the results again.")
        for name, payload in plan.generated:
            archive.writestr(name, payload)
    if verify_results_bundle(staged) is not BundleVerification.VERIFIED:
        raise ValueError("The packaged outputs could not be verified.")


def bundle_analysis(
    receipt, destination, consents=(), *, baseline_manifests: Iterable[BaselineManifest] = (),
):
    """Publish a reviewed plan, or plan a receipt with outputs-only defaults."""
    if isinstance(receipt, BundlePlan):
        if tuple(baseline_manifests):
            raise ValueError("Select baselines before reviewing the bundle.")
        plan = receipt
    else:
        plan = plan_results_bundle(receipt, baseline_manifests=baseline_manifests)
    target = Path(destination)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        staged = Path(stream.name)
    try:
        _write_bundle(staged, plan)
        publish_output(staged, target, consents=consents)
    finally:
        staged.unlink(missing_ok=True)
    return target


def _bundle_members(archive):
    entries = {}
    seen = set()
    for member in archive.infolist():
        name = member.filename
        # Preserve the original index-only path rules before trusting any index.
        if (name != member.orig_filename or name.casefold() in seen
                or any(part in {"", ".", ".."} or "\\" in part or ":" in part for part in name.split("/"))
                or member.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                or stat.S_ISLNK(member.external_attr >> 16)):
            raise ValueError("Invalid results ZIP member.")
        seen.add(name.casefold())
        entries[name] = member
    return entries


def _unique_bundle_json_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate results ZIP JSON field.")
    return fields


def _reject_bundle_json_constant(token):
    raise ValueError(f"Invalid results ZIP JSON constant: {token}.")


def _read_bundle_json(archive, member, *, parse_constant=None):
    if member.file_size > _MAX_BUNDLE_METADATA_BYTES:
        raise ValueError("Results ZIP JSON exceeds the size limit.")
    with archive.open(member) as stream:
        payload = stream.read(_MAX_BUNDLE_METADATA_BYTES + 1)
    if len(payload) > _MAX_BUNDLE_METADATA_BYTES:
        raise ValueError("Results ZIP JSON exceeds the size limit.")
    return json.loads(
        payload.decode("utf-8"),
        object_pairs_hook=_unique_bundle_json_fields,
        parse_constant=parse_constant,
    )


def _read_bundle_manifest(archive, member):
    document = _read_bundle_json(archive, member)
    version = document.get("version") if isinstance(document, dict) else None
    if type(version) is not int or version < 1:
        raise ValueError("Invalid results manifest version.")
    return document


def _bundle_member_checksum(archive, member, cancelled):
    digest = hashlib.sha256()
    with archive.open(member) as stream:
        while cancelled is None or not cancelled():
            block = stream.read(_BUNDLE_CHUNK_BYTES)
            if not block:
                return digest.hexdigest()
            digest.update(block)
    return None


def _readable_baseline_projection(document, member_name):
    # Bundles carry only the default projection: no summaries, and the id/version named by the member.
    return (
        isinstance(document, dict)
        and document.get("kind") == "baseline_sharing_projection"
        and type(document.get("projection_version")) is int
        and document["projection_version"] == SHARING_PROJECTION_VERSION
        and document.get("data_mode") == "reference_only"
        and "embedded_summary" not in document
        and type(document.get("version")) is int
        and member_name == f"baselines/{document.get('baseline_id')}-v{document['version']}.json"
    )


def _verify_bundle_member(archive, member, expected, cancelled):
    is_projection = _BASELINE_MEMBER_NAME.fullmatch(member.filename) is not None
    if is_projection and member.file_size > _MAX_BUNDLE_METADATA_BYTES:
        return BundleVerification.INVALID
    checksum = _bundle_member_checksum(archive, member, cancelled)
    if checksum is None:
        return BundleVerification.CANCELLED
    if checksum != expected:
        return BundleVerification.HASH_MISMATCH
    if is_projection:
        projection = _read_bundle_json(archive, member, parse_constant=_reject_bundle_json_constant)
        if not _readable_baseline_projection(projection, member.filename):
            return BundleVerification.INVALID
    return BundleVerification.VERIFIED


def _valid_hashes(hashes, *, allow_empty=False):
    return (isinstance(hashes, dict) and (allow_empty or bool(hashes))
            and all(isinstance(digest, str) and _SHA256.fullmatch(digest) for digest in hashes.values()))


def _matches_run_hashes(run, digests):
    fields = {"version", "run_id", "application_version", "method", "source_changed_during_run",
              "sha256", "additions"}
    if run["version"] == RUN_VERSION:
        fields.add("extensions")
        if "extension_issues" in run:
            fields.add("extension_issues")
    if (set(run) != fields or not valid_run_identity(run) or not _valid_hashes(run["sha256"])
            or not _valid_hashes(run["additions"], allow_empty=True)):
        return BundleVerification.INVALID
    additions = {name for name in digests if name == EXTRACT or _BASELINE_MEMBER_NAME.fullmatch(name)}
    outputs = digests.keys() - {README, RUN} - additions
    if outputs != run["sha256"].keys() or additions != run["additions"].keys():
        return BundleVerification.MEMBER_MISMATCH
    for hashes in (run["sha256"], run["additions"]):
        if any(digests[name] != expected for name, expected in hashes.items()):
            return BundleVerification.HASH_MISMATCH
    return BundleVerification.VERIFIED


def _verify_run_manifest(archive, entries, digests):
    if RUN not in entries or README not in entries:
        return BundleVerification.MEMBER_MISMATCH
    run = _read_bundle_json(archive, entries[RUN], parse_constant=_reject_bundle_json_constant)
    if not isinstance(run, dict) or type(run.get("version")) is not int:
        return BundleVerification.INVALID
    if run["version"] not in (1, RUN_VERSION):
        return BundleVerification.UNSUPPORTED
    verdict = _matches_run_hashes(run, digests)
    if verdict is BundleVerification.VERIFIED:
        for notice in inventory_notices(run):
            logging.getLogger(__name__).info("%s", notice)
    return verdict


def _verify_indexed_members(archive, entries, document, cancelled):
    digests = document.get("sha256")
    if set(document) != {"version", "sha256"} or not _valid_hashes(digests):
        return BundleVerification.INVALID
    if entries.keys() != digests.keys():
        return BundleVerification.MEMBER_MISMATCH
    for name, member in entries.items():
        result = _verify_bundle_member(archive, member, digests[name], cancelled)
        if result is not BundleVerification.VERIFIED:
            return result
    if document["version"] == 1 and RUN not in entries and README not in entries:
        return BundleVerification.VERIFIED
    return _verify_run_manifest(archive, entries, digests)


def _verify_bundle_contents(archive, cancelled):
    entries = _bundle_members(archive)
    manifest = entries.pop(INDEX, None)
    if manifest is None:
        return BundleVerification.INVALID
    document = _read_bundle_manifest(archive, manifest)
    if document["version"] > INDEX_VERSION:
        return BundleVerification.UNSUPPORTED
    if document["version"] >= 2:
        validate_member_names(archive.namelist())
        if any(not name.isascii() and not member.flag_bits & 0x800 for name, member in entries.items()):
            return BundleVerification.INVALID
    return _verify_indexed_members(archive, entries, document, cancelled)


def verify_results_bundle(path, *, cancelled=None) -> BundleVerification:
    """Verify a ZIP without extraction, with optional cancellation between reads."""
    if cancelled is not None and cancelled():
        return BundleVerification.CANCELLED
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with BoundedZipReader(
            os.fdopen(os.open(path, flags), "rb", buffering=0), _MAX_BUNDLE_METADATA_BYTES,
        ) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return BundleVerification.INVALID
            with ZipFile(source) as archive:
                return _verify_bundle_contents(archive, cancelled)
    except (BadZipFile, EOFError, OSError, RecursionError, RuntimeError, ValueError, ZlibError):
        return BundleVerification.INVALID
