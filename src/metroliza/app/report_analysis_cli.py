"""Read an explicit selection and adapt the Reports analysis result for stdout."""

import json
import os
from pathlib import Path
import stat
import sys
from unicodedata import normalize

from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import build_export_dataframe
from metroliza.exporting.report_group_analysis import analyze_report_groups, prepare_report_group_analysis
from metroliza.shared.grouping_labels import DEFAULT_GROUP_LABEL

# The names Reports reserves for its own groups (report_grouping_rules.ReportGroupingPreset).
_RESERVED_GROUP_NAMES = frozenset({DEFAULT_GROUP_LABEL.casefold(), "population points", "ungrouped"})


_MAX_BYTES = 1024 * 1024
_MAX_ROWS = 2_000
_MAX_GROUPS = 12
_MAX_LABEL_LENGTH = 160
_JOB_FIELDS = {"version", "analysis_level", "reference_scope", "measurements", "assignments"}
_NUMERIC_FIELDS = ("MEAS", "NOM", "+TOL", "-TOL")
_MEASUREMENT_COLUMNS = ("REPORT_ID", "REFERENCE", "HEADER", "AX", *_NUMERIC_FIELDS)
_ASSIGNMENT_FIELDS = {"REPORT_ID", "GROUP"}
_ANALYSIS_LEVELS = ("light", "standard")
_REFERENCE_SCOPES = ("auto", "single_reference", "multi_reference")


class InvalidReportAnalysisJob(ValueError):
    """The job could not be read or did not match the supported input format."""


def _unique_object(pairs):
    document = dict(pairs)
    if len(document) != len(pairs):
        raise InvalidReportAnalysisJob("Duplicate field.")
    return document


def _load_job(path: Path) -> dict:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
                raise InvalidReportAnalysisJob("Expected a regular job file of at most 1 MiB.")
            raw = stream.read(_MAX_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise InvalidReportAnalysisJob("Could not read the job file.") from exc
    if len(raw) > _MAX_BYTES:
        raise InvalidReportAnalysisJob("The job file exceeds 1 MiB.")
    try:
        # utf-8-sig accepts the byte-order mark that Windows PowerShell 5 writes with -Encoding UTF8.
        job = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise InvalidReportAnalysisJob("Expected a UTF-8 JSON job.") from exc
    if type(job) is not dict or set(job) != _JOB_FIELDS:
        raise InvalidReportAnalysisJob("Unsupported job fields.")
    if type(job["version"]) is not int or job["version"] != 1:
        raise InvalidReportAnalysisJob("Unsupported job version.")
    if job["analysis_level"] not in _ANALYSIS_LEVELS or job["reference_scope"] not in _REFERENCE_SCOPES:
        raise InvalidReportAnalysisJob("Choose an analysis level and reference scope.")
    return job


def _validate_records(records, fields) -> None:
    if type(records) is not list or not 1 <= len(records) <= _MAX_ROWS:
        raise InvalidReportAnalysisJob("Unsupported number of job rows.")
    for row in records:
        if type(row) is not dict or row.keys() != fields:
            raise InvalidReportAnalysisJob("Unsupported row fields.")
        report_id = row["REPORT_ID"]
        if type(report_id) is not int or not 0 < report_id < 2**63:
            raise InvalidReportAnalysisJob("Invalid report ID.")


def _valid_label(value) -> bool:
    return (type(value) is str and 0 < len(value) <= _MAX_LABEL_LENGTH
            and value == value.strip() and value.isprintable())


def _valid_number(value) -> bool:
    return value is None or (type(value) in (int, float) and abs(value) <= sys.float_info.max)


def _validate_measurements(rows) -> set[int]:
    _validate_records(rows, set(_MEASUREMENT_COLUMNS))
    references = {}
    for row in rows:
        reference = row["REFERENCE"]
        if reference is not None and not _valid_label(reference):
            raise InvalidReportAnalysisJob("Invalid reference label.")
        if not _valid_label(row["HEADER"]) or (row["AX"] is not None and not _valid_label(row["AX"])):
            raise InvalidReportAnalysisJob("Invalid characteristic or axis label.")
        if not all(_valid_number(row[column]) for column in _NUMERIC_FIELDS):
            raise InvalidReportAnalysisJob("Invalid measurement or specification value.")
        if references.setdefault(row["REPORT_ID"], reference) != reference:
            raise InvalidReportAnalysisJob("Conflicting references for a report.")
    return set(references)


def _validate_assignments(assignments, report_ids: set[int]) -> dict[str, int]:
    _validate_records(assignments, _ASSIGNMENT_FIELDS)
    assigned = {row["REPORT_ID"] for row in assignments}
    if assigned != report_ids or len(assigned) != len(assignments):
        raise InvalidReportAnalysisJob("Each selected report requires exactly one assignment.")
    groups = {}
    spellings = {}
    for row in assignments:
        label = row["GROUP"]
        if label is None:
            label = DEFAULT_GROUP_LABEL
        else:
            key = normalize("NFKC", label).casefold() if _valid_label(label) else None
            # As in Reports, names that differ only in letter case or Unicode form are the same name.
            if key is None or key in _RESERVED_GROUP_NAMES or spellings.setdefault(key, label) != label:
                raise InvalidReportAnalysisJob("Invalid group label.")
        groups.setdefault(label, len(groups) + 1)
    # As in Reports: one to twelve named groups, and unassigned reports form the default
    # population, which counts as a compared group but not toward the named limit.
    named_group_count = len(groups) - (DEFAULT_GROUP_LABEL in groups)
    if len(groups) < 2 or not 1 <= named_group_count <= _MAX_GROUPS:
        raise InvalidReportAnalysisJob("Choose two to twelve groups.")
    return groups


def _statistics(metrics, groups):
    return [
        {
            "pairwise_eligible": metric["pairwise_allowed"],
            "groups": [
                {
                    "group_number": groups[row["group"]],
                    "n": row["n"],
                    "mean": row["mean"],
                    "mean_status": "unavailable" if row["mean"] is None else "available",
                }
                for row in metric["descriptive_stats"]
            ],
        }
        for metric in metrics
    ]


def analyze_reports_job(path: Path, *, include_statistics: bool) -> dict:
    """Compute Group Analysis and project its results onto the CLI allowlist."""
    job = _load_job(path)
    rows = job["measurements"]
    report_ids = _validate_measurements(rows)
    groups = _validate_assignments(job["assignments"], report_ids)
    measurements = build_export_dataframe(
        [tuple(row[column] for column in _MEASUREMENT_COLUMNS) for row in rows], _MEASUREMENT_COLUMNS,
    )
    prepared = prepare_report_group_analysis(
        measurements, prepare_grouping_dataframe(job["assignments"]),
        analysis_level=job["analysis_level"], requested_scope=job["reference_scope"],
    )
    try:
        payload, _ = analyze_report_groups(prepared)
    except OverflowError:
        unavailable = {"status": "numerical_unavailable", "summary": None}
        if include_statistics:
            unavailable["statistics"] = None
        return unavailable
    diagnostics = payload["diagnostics"]
    metrics = payload["metric_rows"]
    pairwise_count = sum(metric["pairwise_allowed"] for metric in metrics)
    status = "skipped"
    if metrics:
        status = "ready" if pairwise_count else "descriptive_only"
    result = {
        "status": status,
        "summary": {
            "effective_scope": payload["effective_scope"],
            "descriptive_metric_count": diagnostics["metric_count"],
            "pairwise_eligible_metric_count": pairwise_count,
            "group_count": diagnostics["group_count"],
            "reference_count": diagnostics["reference_count"],
            "warning_count": diagnostics["warning_summary"]["count"],
        },
    }
    if include_statistics:
        result["statistics"] = _statistics(metrics, groups)
    return result
