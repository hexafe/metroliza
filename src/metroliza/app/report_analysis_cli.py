"""Read a selection or closed Reports snapshot and adapt Group Analysis for stdout."""

import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from unicodedata import normalize

from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import build_export_dataframe
from metroliza.exporting.report_group_analysis import analyze_report_groups, prepare_report_group_analysis
from metroliza.reports.db import (
    SQLiteFileBinding, SQLiteSnapshotBinding, read_sql_query_result, sqlite_readonly_connection_scope,
)
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.reports.report_typed_filter import ReportTypedViewError, require_report_typed_view
from metroliza.shared.diagnostic_events import CharacteristicAliasConflictError
from metroliza.shared.finite_numeric import finite_numeric_source
from metroliza.shared.grouping_labels import DEFAULT_GROUP_LABEL

# The names Reports reserves for its own groups (report_grouping_rules.ReportGroupingPreset).
_RESERVED_GROUP_NAMES = frozenset({DEFAULT_GROUP_LABEL.casefold(), "population points", "ungrouped"})


_MAX_BYTES = 1024 * 1024
_MAX_ROWS = 2_000
_MAX_GROUPS = 12
_MAX_LABEL_LENGTH = 160
_JOB_FIELDS = {"version", "analysis_level", "reference_scope", "measurements", "assignments"}
_DATABASE_JOB_FIELDS = (_JOB_FIELDS - {"measurements"}) | {"axis"}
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


def _load_job(path: Path, fields: set[str]) -> dict:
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
    if type(job) is not dict or set(job) != fields:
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


def _statistics(metrics, groups, *, include_pairs):
    statistics = [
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
    if include_pairs:
        for entry, metric in zip(statistics, metrics, strict=True):
            entry["pairs"] = [
                {
                    "group_a": groups[pair["group_a"]], "group_b": groups[pair["group_b"]],
                    "n_a": pair["n_a"], "n_b": pair["n_b"], "test_used": pair["test_used"],
                    "p_value": finite_numeric_source(pair["p_value"]),
                    "adjusted_p_value": finite_numeric_source(pair["adjusted_p_value"]),
                }
                for pair in metric["pairwise_rows"]
            ]
    return statistics


def analyze_reports_job(path: Path, *, include_statistics: bool) -> dict:
    """Compute Group Analysis and project its results onto the CLI allowlist."""
    job = _load_job(path, _JOB_FIELDS)
    return _analyze_selection(job, job["measurements"], include_statistics=include_statistics)


def _closed_snapshot(database: Path) -> SQLiteSnapshotBinding:
    try:
        binding = SQLiteFileBinding.capture(database)
    except (ValueError, RuntimeError) as exc:
        raise InvalidReportAnalysisJob("Expected a regular database file.") from exc
    if binding.identity is None:
        raise InvalidReportAnalysisJob("Database unavailable.")
    # immutable=1 ignores a live WAL. Only accept standalone snapshots.
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            Path(f"{binding.path}{suffix}").lstat()
        except FileNotFoundError:
            continue
        raise InvalidReportAnalysisJob("Expected a closed Reports snapshot.")
    return SQLiteSnapshotBinding.from_binding(binding)


def _snapshot_measurements(database: str, connection: sqlite3.Connection, axis: str) -> list[dict]:
    connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 128 * 1024)
    require_report_typed_view(connection)
    query = build_measurement_filter_query(ax_values=(axis,))
    selection = read_sql_query_result(
        database, query + " ORDER BY MEASUREMENT_ID LIMIT ?", (_MAX_ROWS + 1,), connection=connection,
    )
    # Keep duplicate and null readings. The existing job validator rejects
    # overflow instead of silently analyzing a truncated selection.
    rows = []
    for values in selection.as_dicts():
        row = {name: values[name] for name in _MEASUREMENT_COLUMNS}
        if row["REFERENCE"] == "":
            row["REFERENCE"] = None
        rows.append(row)
    return rows


def analyze_reports_database(
    database: Path, path: Path, *, include_statistics: bool, include_measurements: bool,
) -> dict:
    """Read one closed snapshot, including its characteristic aliases, without creating sidecars."""
    job = _load_job(path, _DATABASE_JOB_FIELDS)
    if not _valid_label(job["axis"]):
        raise InvalidReportAnalysisJob("Choose a single axis.")
    try:
        snapshot = _closed_snapshot(database)
        with sqlite_readonly_connection_scope(
            str(snapshot.path), immutable=True, existing_identity=snapshot.identity,
        ) as connection:
            rows = _snapshot_measurements(str(snapshot.path), connection, job["axis"])
            result = _analyze_selection(
                job, rows, include_statistics=include_statistics,
                database=str(snapshot.path), connection=connection,
            )
        if _closed_snapshot(database) != snapshot:
            raise InvalidReportAnalysisJob("The Reports snapshot changed during analysis.")
    except (OSError, sqlite3.Error, ReportTypedViewError, CharacteristicAliasConflictError) as exc:
        raise InvalidReportAnalysisJob("Could not read the Reports snapshot.") from exc
    if include_measurements:
        result["measurements"] = rows if result["summary"] is not None else None
    return result


def _analyze_selection(job, rows, *, include_statistics, database=None, connection=None):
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
        if database is None:
            payload, _ = analyze_report_groups(prepared)
        else:
            payload, _ = analyze_report_groups(prepared, alias_db_path=database, alias_connection=connection)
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
        result["statistics"] = _statistics(metrics, groups, include_pairs=database is not None)
    return result
