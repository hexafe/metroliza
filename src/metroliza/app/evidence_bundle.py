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


INDEX = "metroliza-results.json"
RUN = "run-manifest.json"
INDEX_VERSION = 2
RUN_VERSION = 1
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

        if (self.path.is_symlink() or not self.path.is_file()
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
        and type(run.get("source_changed_during_run")) is bool
    )


def _identity(receipt):
    # Project only typed, allowlisted values. Never serialize settings or a private receipt.
    return {
        "version": RUN_VERSION,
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
    if same_input or (Path(source).is_file() and file.path.samefile(source)):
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
    if path.suffix.lower() != ".csv" or not path.is_file() or path.is_symlink():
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
