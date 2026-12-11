"""Private successful-run receipts and portable bundles of generated outputs."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from enum import StrEnum
import hashlib
from heapq import heappush, heappushpop
from html.parser import HTMLParser
from io import BufferedReader, BytesIO, TextIOWrapper
import json
import os
import re
from pathlib import Path
import stat
import tempfile
from time import monotonic
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

from metroliza.analytics.baseline_manifest import (
    SHARING_PROJECTION_VERSION,
    BaselineManifest,
    project_for_sharing,
)
from metroliza.app.analysis_history_policy import history_recording_enabled
from metroliza.exporting.output_publication import publish_output
from metroliza.shared.local_app_paths import local_metroliza_directory


_OUTPUT_SUFFIXES = {".xlsx", ".html", ".htm"}
_ASSET_SUFFIXES = {".css", ".js", ".json", ".png", ".svg", ".webp", ".jpg", ".jpeg", ".woff2"}
_PLOTLY_NOTICE_FILENAME = "plotly.min.js.LICENSE.txt"
_PLOTLY_BUNDLE_FILENAME = "plotly-2.27.0.min.js"
_MAX_RECEIPT_BYTES = 2_000_000
_RECENT_LIMIT = 100
_MAX_LIST_ENTRIES = 20_000
_MAX_LIST_BYTES = 16 * 1024**2
_MAX_LIST_SECONDS = 3
_RECEIPT_TIME_FORMAT = "%Y%m%dT%H%M%S%fZ"
_RECEIPT_NAME = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{32}\.json")
_BUNDLE_MANIFEST_NAME = "metroliza-results.json"
_BASELINE_MEMBER_NAME = re.compile(r"baselines/[0-9a-f]{32}-v[1-9][0-9]*\.json")
_BUNDLE_VERSION = 1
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
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("A dashboard resource points outside the result. Run the analysis again.")
        is_plotly_notice = (
            path.name == _PLOTLY_NOTICE_FILENAME and path.with_name(_PLOTLY_BUNDLE_FILENAME).is_file()
        )
        if path.is_file() and (path.suffix.lower() in _ASSET_SUFFIXES or is_plotly_notice):
            yield path.relative_to(directory.parent).as_posix(), str(path), _file_stamp(path)


def _output_entries(paths):
    values = tuple(dict.fromkeys(Path(path).absolute() for path in paths if path))
    if any(path.is_symlink() for path in values):
        raise ValueError("The result contains a shortcut instead of a published file.")
    files = [path for path in values if path.is_file() and path.suffix.lower() in _OUTPUT_SUFFIXES]
    entries = [(path.name, str(path), _file_stamp(path)) for path in files]
    for directory in (path for path in values if path.is_dir()):
        entries.extend(_asset_files(directory, files))
    return files, entries


def record_analysis(receipt, *, directory=None):
    if history_recording_enabled() is not True:
        return None
    files, entries = _output_entries((*receipt["artifacts"], *receipt.get("assets", ())))
    if not files:
        return None
    source = str(Path(receipt["source"]).absolute()) if receipt.get("source") else None
    current_stamp = None if "report_folder_revision" in receipt else capture_source_stamp(source)
    submitted_stamp = receipt.get("source_stamp", current_stamp)
    timestamp = datetime.now(timezone.utc)
    name = f"{timestamp.strftime(_RECEIPT_TIME_FORMAT)}-{uuid4().hex}.json"
    entry = {
        "version": 1,
        "at": timestamp.isoformat(),
        "kind": str(receipt["kind"]),
        "source": source,
        "source_stamp": submitted_stamp,
        "source_changed_during_run": bool(
            source and submitted_stamp and current_stamp is not None and submitted_stamp != current_stamp
        ),
        "settings": receipt.get("settings", {}),
        "files": [str(path) for path in files],
        "entries": entries,
    }
    if "report_folder_revision" in receipt:
        entry["report_folder_revision"] = receipt["report_folder_revision"]
    root = Path(directory) if directory is not None else _history_directory()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / name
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
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return entry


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
            return b""
        return stream.read(min(budget, _MAX_RECEIPT_BYTES) + 1)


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
            content = _read_receipt(root / name, budget)
            budget -= len(content)
            if budget < 0:
                partial = True
                break
            if 0 < len(content) <= _MAX_RECEIPT_BYTES:
                receipt = json.loads(content)
                if _readable_receipt(receipt) and (
                    day is None or datetime.fromisoformat(receipt["at"]).astimezone().date() == day
                ):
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
        and isinstance(receipt["entries"], list)
        and isinstance(receipt["settings"], dict)
        and isinstance(receipt["files"], list)
        and bool(receipt["files"])
        and all(isinstance(path, str) for path in receipt["files"])
    )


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
            if Path(source).is_dir():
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
        if path.is_symlink() or not path.is_file():
            return False
        stamp = _file_stamp(path)
        return any(raw_path == str(path) and expected == stamp for _, raw_path, expected in receipt["entries"])
    except (OSError, TypeError, ValueError):
        return False


def _is_bundle_member_name(name):
    return all(part and part not in {".", ".."} and "\\" not in part and ":" not in part for part in name.split("/"))


def _archive_member(name, raw_path, stamp):
    path = Path(raw_path)
    if (not _is_bundle_member_name(name)
            or path.is_symlink() or not path.is_file() or _file_stamp(path) != stamp):
        raise ValueError("A result or its resources changed after export. Run the analysis again to package it.")
    return path


def _copy_to_archive(archive, name, data):
    digest = hashlib.sha256()
    with archive.open(name, "w", force_zip64=True) as member:
        for block in iter(lambda: data.read(_BUNDLE_CHUNK_BYTES), b""):
            digest.update(block)
            member.write(block)
    return digest.hexdigest()


class _DashboardResources(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in {"script", "img"} and attributes.get("src"):
            self.urls.add(attributes["src"])
        if tag == "link" and attributes.get("rel") == "stylesheet" and attributes.get("href"):
            self.urls.add(attributes["href"])


def _verify_dashboard_resources(archive, names):
    for name in names:
        if Path(name).suffix.lower() not in {".html", ".htm"}:
            continue
        parser = _DashboardResources()
        with archive.open(name) as binary:
            with TextIOWrapper(binary, encoding="utf-8") as html:
                for text in iter(lambda: html.read(65536), ""):
                    parser.feed(text)
        parser.close()
        for reference in parser.urls:
            url = urlsplit(reference)
            if url.scheme == "data":
                continue
            if url.scheme or url.netloc or unquote(url.path).removeprefix("./") not in names:
                raise ValueError("A dashboard resource is missing from the results. Run the analysis again to package it.")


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


def _write_bundle(staged, entries, projections):
    manifest = {}
    with ZipFile(staged, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        names = {_BUNDLE_MANIFEST_NAME}
        for name, raw_path, stamp in entries:
            if name.casefold() in names:
                raise ValueError("Two results have the same name. Save them with different names before packaging.")
            path = _archive_member(name, raw_path, stamp)
            with path.open("rb") as data:
                manifest[name] = _copy_to_archive(archive, name, data)
            _archive_member(name, raw_path, stamp)
            names.add(name.casefold())
        for name, payload in projections.items():
            if name.casefold() in names:
                raise ValueError("A baseline projection has the same name as a result resource.")
            with BytesIO(payload) as data:
                manifest[name] = _copy_to_archive(archive, name, data)
        index = json.dumps({"version": _BUNDLE_VERSION, "sha256": manifest}, indent=2).encode("utf-8")
        if projections and len(index) > _MAX_BUNDLE_METADATA_BYTES:
            raise ValueError("Results manifest exceeds the size limit.")
        archive.writestr(_BUNDLE_MANIFEST_NAME, index)
    with (
        (_BundleArchiveReader(staged.open("rb", buffering=0)) if projections else staged.open("rb")) as source,
        ZipFile(source) as archive,
    ):
        if archive.testzip() is not None:
            raise ValueError("The packaged outputs could not be verified.")
        output_names = manifest.keys() - projections.keys() if projections else manifest
        _verify_dashboard_resources(archive, output_names)


def bundle_analysis(
    receipt, destination, consents=(), *, baseline_manifests: Iterable[BaselineManifest] = (),
):
    """Package published outputs and any explicitly selected baseline sharing projections."""
    target = Path(destination)
    entries = receipt["entries"]
    if not entries:
        raise ValueError("No published outputs are available for this analysis.")
    projections = _prepare_baseline_projections(baseline_manifests)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        staged = Path(stream.name)
    try:
        _write_bundle(staged, entries, projections)
        publish_output(staged, target, consents=consents)
    finally:
        staged.unlink(missing_ok=True)
    return target


class _BundleArchiveReader(BufferedReader):
    """Bound the ZIP directory read while allowing streamed member reads."""

    def read(self, size=-1):
        if size > _MAX_BUNDLE_METADATA_BYTES:
            raise ValueError("Results ZIP metadata exceeds the size limit.")
        if size >= 0:
            return super().read(size)
        payload = super().read(_MAX_BUNDLE_METADATA_BYTES + 1)
        if len(payload) > _MAX_BUNDLE_METADATA_BYTES:
            raise ValueError("Results ZIP metadata exceeds the size limit.")
        return payload


def _bundle_members(archive):
    entries = {}
    names = set()
    for member in archive.infolist():
        name = member.filename
        folded = name.casefold()
        if (name != member.orig_filename or folded in names or not _is_bundle_member_name(name)
                or member.compress_type not in {ZIP_STORED, ZIP_DEFLATED}):
            raise ValueError("Invalid results ZIP member.")
        entries[name] = member
        names.add(folded)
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
        payload,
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


def _verify_bundle_contents(archive, cancelled):
    entries = _bundle_members(archive)
    manifest = entries.pop(_BUNDLE_MANIFEST_NAME, None)
    if manifest is None:
        return BundleVerification.INVALID
    document = _read_bundle_manifest(archive, manifest)
    if document["version"] != _BUNDLE_VERSION:
        return BundleVerification.UNSUPPORTED
    digests = document.get("sha256")
    if (set(document) != {"version", "sha256"} or not isinstance(digests, dict) or not digests
            or not all(isinstance(digest, str) and _SHA256.fullmatch(digest) for digest in digests.values())):
        return BundleVerification.INVALID
    if entries.keys() != digests.keys():
        return BundleVerification.MEMBER_MISMATCH
    for name, member in entries.items():
        result = _verify_bundle_member(archive, member, digests[name], cancelled)
        if result is not BundleVerification.VERIFIED:
            return result
    return BundleVerification.VERIFIED


def verify_results_bundle(path, *, cancelled=None) -> BundleVerification:
    """Verify a ZIP without extraction, with optional cancellation between reads."""
    if cancelled is not None and cancelled():
        return BundleVerification.CANCELLED
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with _BundleArchiveReader(os.fdopen(os.open(path, flags), "rb", buffering=0)) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return BundleVerification.INVALID
            with ZipFile(source) as archive:
                return _verify_bundle_contents(archive, cancelled)
    except (BadZipFile, EOFError, OSError, RecursionError, RuntimeError, ValueError, ZlibError):
        return BundleVerification.INVALID
