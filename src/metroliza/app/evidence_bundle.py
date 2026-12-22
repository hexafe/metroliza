"""One immutable selection for the results ZIP preview and publisher."""

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import re

from metroliza.app.bundle_resources import (
    OUTPUT_SUFFIXES, PLOTLY_NOTICE, PLOTLY_SCRIPT, check_for_credentials, inspect_file,
    validate_member_names,
)
from metroliza.shared.path_checks import path_is_file


INDEX = "metroliza-results.json"
RUN = "run-manifest.json"
INDEX_VERSION = 2
RUN_VERSION = 2
README = "README.txt"
EXTRACT = "data/sanitized.csv"
EXTRACT_LABEL = "Include a sanitized CSV… You are responsible for sanitizing all data and identifiers."
LARGE_BUNDLE_BYTES = 100 * 1024**2
_CHANGED = "A result or its resources changed after export. Run the analysis again to package it."
_MISSING = "A dashboard resource is missing from the results. Run the analysis again to package it."
_METHODS = ("reports", "industrial", "csv", "recipe")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:dev|rc)\.[0-9]+)?")


@dataclass(frozen=True)
class BundleFile:
    name: str
    path: Path
    stamp: tuple[int, ...]
    sha256: str
    features: frozenset[str] = frozenset()

    def check(self):
        from metroliza.reports.db import file_stat_stamp

        if (self.path.is_symlink() or not path_is_file(self.path)
                or tuple(file_stat_stamp(self.path)) != self.stamp):
            raise ValueError(_CHANGED)


@dataclass(frozen=True)
class BundlePlan:
    files: tuple[BundleFile, ...]
    generated: tuple[tuple[str, bytes], ...]

    @property
    def names(self):
        return tuple(file.name for file in self.files) + tuple(name for name, _ in self.generated)

    @property
    def total_bytes(self):
        return sum(file.stamp[2] for file in self.files) + sum(len(data) for _, data in self.generated)

    @property
    def preview(self):
        lines = [
            f"{len(self.names)} files · {self.total_bytes} bytes before ZIP compression",
            "The ZIP is unencrypted. Review the selected outputs before sharing.",
            "Published files retain all measurements, chart labels, paths and identifiers they display.",
            "The run summary excludes private settings, the workspace and source paths.",
        ]
        if self.total_bytes >= LARGE_BUNDLE_BYTES:
            lines.insert(0, "Large bundle. Check available disk space and transfer limits.")
        for file in self.files:
            if file.name == EXTRACT:
                lines.extend((EXTRACT_LABEL, f"Local file · {file.path.name} → ZIP entry · {EXTRACT}"))
            lines.append(f"{file.name} · {file.stamp[2]} bytes · SHA-256 {file.sha256}")
        for name, payload in self.generated:
            lines.append(f"\n{name} · {len(payload)} bytes")
            if name == RUN:
                lines.extend(inventory_notices(json.loads(payload)))
            if name != INDEX:
                lines.append(payload.decode("utf-8"))
            else:
                lines.append(f"Version {INDEX_VERSION} index with relative names and SHA-256 hashes of all other files.")
        return "\n".join(lines)


def valid_run_identity(run):
    return (
        isinstance(run.get("run_id"), str) and re.fullmatch("[0-9a-f]{32}", run["run_id"])
        and isinstance(run.get("application_version"), str) and _VERSION.fullmatch(run["application_version"])
        and run.get("method") in _METHODS
        and (run.get("version") == 1 or _valid_inventory(run, portable=True))
        and type(run.get("source_changed_during_run")) is bool
    )


def _identity(receipt):
    # Project only typed, allowlisted values. Never serialize settings or a private receipt.
    return {
        "version": RUN_VERSION if "extensions" in receipt else 1,
        **(_portable_inventory(receipt) if "extensions" in receipt else {}),
        "run_id": receipt.get("run_id"),
        "application_version": receipt.get("application_version"),
        "method": receipt.get("kind"),
        "source_changed_during_run": receipt.get("source_changed_during_run"),
    }


def has_bundle_identity(receipt):
    """Cheap receipt check shared by the history action and the full planner."""
    hashes = receipt.get("artifact_sha256")
    return valid_run_identity(_identity(receipt)) and isinstance(hashes, dict) and bool(hashes)


def _check_source(receipt, file):
    source = receipt.get("source")
    if not source:
        return
    stamp = receipt.get("source_stamp")
    same_input = stamp and stamp[0] and tuple(stamp[0][:2]) == file.stamp[:2]
    if same_input or (path_is_file(source) and file.path.samefile(source)):
        raise ValueError("A source measurement file cannot be shared as an output or sanitized extract.")


def _published_file(receipt, name, path, stamp, root):
    if path != root / name or any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(root)):
        raise ValueError(_CHANGED)
    expected = receipt["artifact_sha256"].get(name)
    if not isinstance(expected, str):
        raise ValueError(_CHANGED)
    file = BundleFile(name, path, tuple(stamp), expected)
    file.check()
    _check_source(receipt, file)
    _, references, features = inspect_file(path, name, expected)
    file.check()
    return replace(file, features=features), references


def _output_selection(receipt, outputs):
    published = tuple(Path(path) for path in receipt["files"])
    selected = published if outputs is None else tuple(Path(path) for path in outputs)
    if not selected or not set(selected).issubset(published):
        raise ValueError("Select at least one published output from this analysis.")
    if any(path.suffix.lower() not in OUTPUT_SUFFIXES for path in selected):
        raise ValueError("Only published workbooks and dashboards can be shared.")
    return selected


def _selected_files(receipt, outputs):
    selected = _output_selection(receipt, outputs)
    entries = {name: (Path(path), stamp) for name, path, stamp in receipt["entries"]}
    if len(entries) != len(receipt["entries"]):
        raise ValueError("Two results have the same name. Save them with different names.")
    pending = [(path.name, path.parent) for path in selected]
    included = {}
    while pending:
        name, root = pending.pop()
        if name in included:
            if included[name].path != root / name:
                raise ValueError(_MISSING)
            continue
        if name not in entries:
            raise ValueError(_MISSING)
        validate_member_names((name,))
        file, references = _published_file(receipt, name, *entries[name], root)
        included[name] = file
        if file.path.name == PLOTLY_SCRIPT:
            notice = (Path(name).parent / PLOTLY_NOTICE).as_posix()
            if notice in entries:
                references.add(notice)
        pending.extend((ref, root) for ref in references)
    return tuple(included[name] for name in entries if name in included)


def _selected_extract(receipt, path):
    from metroliza.reports.db import file_stat_stamp

    path = Path(path).absolute()
    if path.suffix.lower() != ".csv" or not path_is_file(path) or path.is_symlink():
        raise ValueError("Choose a separate, sanitized UTF-8 CSV file.")
    stamp = tuple(file_stat_stamp(path))
    file = BundleFile(EXTRACT, path, stamp, "")
    _check_source(receipt, file)
    try:
        digest, _, _ = inspect_file(path, path.name, None)
    except UnicodeDecodeError:
        raise ValueError("Save the sanitized data as a UTF-8 CSV and select it again.") from None
    file.check()
    return replace(file, sha256=digest)


def _readme(run, names, features):
    changed = (
        "The source changed during this run. Repeat the analysis before making decisions.\n"
        if run["source_changed_during_run"] else ""
    )
    sampling = "A dashboard reports sampled points. " if "sampled" in features else ""
    images = "Static images are included. " if "images" in features else ""
    data = (
        "The sender selected a separate CSV and is responsible for sanitizing it. Review it before reuse."
        if EXTRACT in names else "No separate measurement extract was selected."
    )
    contents = "\n".join(f"  {name}" for name in names)
    return f"""Metroliza engineering results
Run {run['run_id']} · {run['method']} · Metroliza {run['application_version']}

Contents
{contents}

Warnings
{changed}This ZIP is unencrypted. Published files may contain measurements and identifying labels.
{data}
Check the warnings, filters, units and date range in each report before drawing conclusions.

Offline review
Extract the entire ZIP into a short folder path. Keep the relative folders together.
Open any HTML file in a local browser or open an XLSX file in a compatible spreadsheet viewer.

Sampling and static layers
{sampling}Read the chart notes for sample and population counts.
{images}A static layer or snapshot can represent more observations than the selectable points.
Zooming or selecting points cannot recover individual values from an image.
Where a report gives no sampling details, coverage is unknown.

Interpretation limits
These are results for the recorded scope. A plot alone cannot establish process capability
or conformity. Consult the method, tolerances and underlying data before making decisions.

Verification
With Metroliza installed, choose File > Verify results bundle… and select the original ZIP.
If the metroliza Python package is available in your Python environment, you can also run
python -m metroliza.app.cli verify-results-bundle "results.zip"
Substitute the actual ZIP name. {INDEX} lists SHA-256 hashes of all other files.
Version 2 requires both {README} and {RUN}, which records the published output hashes.
The index is unsigned. Someone can remove both files and rebuild a version 1 index
that verifies as a legacy ZIP without any recorded run.
Confirm the sender separately. Verification does not establish accuracy or confidentiality.
""".encode("utf-8")


def _json_bytes(document):
    return json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")


def make_plan(receipt, outputs, sanitized_data, projections, metadata_limit):
    if not has_bundle_identity(receipt):
        raise ValueError("This history entry has no verifiable run manifest. Run the analysis again.")
    run = _identity(receipt)
    files = _selected_files(receipt, outputs)
    run["sha256"] = {file.name: file.sha256 for file in files}
    additions = {name: hashlib.sha256(data).hexdigest() for name, data in projections.items()}
    if sanitized_data is not None:
        extract = _selected_extract(receipt, sanitized_data)
        files += (extract,)
        additions[EXTRACT] = extract.sha256
    run["additions"] = additions
    names = [*(file.name for file in files), *projections, README, RUN, INDEX]
    validate_member_names(names)
    for name in names:
        check_for_credentials(name.encode("utf-8"))
    for name, data in projections.items():
        check_for_credentials(data, name)
    features = frozenset().union(*(file.features for file in files))
    generated = {README: _readme(run, names, features), RUN: _json_bytes(run)}
    hashes = {**run["sha256"], **additions}
    hashes.update((name, hashlib.sha256(data).hexdigest()) for name, data in generated.items())
    generated[INDEX] = _json_bytes({"version": INDEX_VERSION, "sha256": hashes})
    if any(len(payload) > metadata_limit for payload in generated.values()):
        raise ValueError("Results manifest exceeds the size limit.")
    return BundlePlan(files, (*projections.items(), *generated.items()))


_EXTENSION_KEYS = {"kind", "id", "version", "interface_version", "sha256"}
_DIGEST = re.compile("[0-9a-f]{64}")
_PARSER_ID = re.compile("[a-z][a-z0-9_.-]{0,127}")
_PUBLIC_VERSION = re.compile(r"[0-9]{1,10}(?:\.[0-9]{1,10}){0,3}(?:-(?:dev|rc)\.[0-9]{1,10})?")


def _valid_parser_record(row, portable):
    name, version, digest = row["id"], row["version"], row["sha256"]
    pattern = _DIGEST if portable else _PARSER_ID
    return (
        isinstance(name, str) and pattern.fullmatch(name)
        and (version is None or (isinstance(version, str) and 0 < len(version) <= 128
                                 and (not portable or _PUBLIC_VERSION.fullmatch(version))))
        and (digest is None or isinstance(digest, str) and _DIGEST.fullmatch(digest))
    )


# Original v2 rows predate the self-contained identity checksum. Preserve
# the published fingerprints independently of the installed method catalog.
_ORIGINAL_DIGESTS = {
    ("analysis", "pooled-descriptive"): "3be9d33ca4f324c79aba360863575e9fbcbe8a7bc7d6d2962b936b41866535db",
    ("report", "combined-sample"): "21d21cc8bba251bc4cbbdc23ecbe94cda69311c247fcb63433eefe2028baa5d5",
}
_BUNDLED_KEYS = _EXTENSION_KEYS | {"identity_sha256"}


def _identity_digest(row):
    fields = [row[key] for key in sorted(_EXTENSION_KEYS)]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _record(extension):
    return {key: getattr(extension, key) for key in sorted(_EXTENSION_KEYS)}


def _valid_bundled_record(row):
    kind, name, version, digest = row["kind"], row["id"], row["version"], row["sha256"]
    if not (kind in ("analysis", "report") and isinstance(name, str) and _PARSER_ID.fullmatch(name)
            and isinstance(version, str) and _VERSION.fullmatch(version) and len(version) <= 64
            and isinstance(digest, str) and _DIGEST.fullmatch(digest)):
        return False
    if row.keys() == _EXTENSION_KEYS:
        return (version == "1.0.0" and row["interface_version"] == 1
                and digest == _ORIGINAL_DIGESTS.get((kind, name)))
    return row.keys() == _BUNDLED_KEYS and row["identity_sha256"] == _identity_digest(row)


def _valid_record(row, portable):
    if type(row) is not dict or not _EXTENSION_KEYS <= row.keys():
        return False
    api = row["interface_version"]
    if row["kind"] == "parser":
        return (row.keys() == _EXTENSION_KEYS and (api is None or type(api) is int and api in (1, 2))
                and _valid_parser_record(row, portable))
    return type(api) is int and api > 0 and _valid_bundled_record(row)


def _valid_issues(issues):
    if type(issues) is not dict or not issues or not issues.keys() <= {"invalid_rows", "truncated"}:
        return False
    if "truncated" in issues and issues["truncated"] is not True:
        return False
    positions = issues.get("invalid_rows", [])
    return (type(positions) is list and len(positions) <= 256
            and ("invalid_rows" not in issues or bool(positions))
            and all(type(i) is int and 1 <= i <= 65536 for i in positions))


def _valid_inventory(document, *, portable):
    rows = document.get("extensions")
    if type(rows) is not list or len(rows) > 256:
        return False
    if "extension_issues" in document:
        if not _valid_issues(document["extension_issues"]):
            return False
    elif not rows:
        return False
    return all(_valid_record(row, portable) for row in rows)


def inventory_notices(run):
    """Compare only for display. Catalog changes cannot invalidate run evidence."""
    from metroliza.shared.extension_interfaces import discover_extensions

    if run.get("extension_issues"):
        yield "Extension inventory is incomplete. See extension_issues for omitted rows."
    current = tuple(map(_record, discover_extensions()))
    for row in run.get("extensions", ()):
        if row["kind"] != "parser" and {key: row[key] for key in _EXTENSION_KEYS} not in current:
            yield "Recorded extension identity is different from current build."
            break


def _observed_row(extension):
    from metroliza.shared.extension_interfaces import Extension, discover_extensions

    if type(extension) is not Extension:
        return None
    row = _record(extension)
    if row["kind"] != "parser":
        # Only the writer admits active bundled methods. Readers use recorded data.
        if row not in tuple(map(_record, discover_extensions())):
            return None
        row["identity_sha256"] = _identity_digest(row)
    return row if _valid_record(row, portable=False) else None


def extension_records(extensions):
    """Keep good revisions and bounded, one-based positions without private values."""
    rows, issues, seen = [], {}, set()
    for position, extension in enumerate(extensions, 1):
        if position > 65536:
            issues["truncated"] = True
            break
        row = _observed_row(extension)
        if row is None:
            invalid = issues.setdefault("invalid_rows", [])
            if len(invalid) == 256:
                issues["truncated"] = True
                break
            invalid.append(position)
            continue
        key = tuple(row.values())
        if key in seen:
            continue
        if len(rows) == 256:
            issues["truncated"] = True
            break
        seen.add(key)
        rows.append(row)
    return {"extensions": rows, **({"extension_issues": issues} if issues else {})}


def _portable_inventory(receipt):
    if not _valid_inventory(receipt, portable=False):
        return {"extensions": None}
    projected = []
    for row in receipt["extensions"]:
        if row["kind"] == "parser":
            version = row["version"]
            row = {
                **row, "id": hashlib.sha256(row["id"].encode()).hexdigest(),
                "version": version if version and _PUBLIC_VERSION.fullmatch(version) else None,
            }
        projected.append(row)
    result = {"extensions": projected}
    if "extension_issues" in receipt:
        result["extension_issues"] = receipt["extension_issues"]
    return result
