"""Describe the source and frozen settings of a Reports export."""

from dataclasses import dataclass
from pathlib import Path

from metroliza.exporting.contracts import ExportRequest
from metroliza.exporting.export_preset_utils import get_export_preset_label
from metroliza.reports.db import quote_identifier
from metroliza.reports.report_query_service import (
    build_measurement_export_query,
    build_measurement_filter_query,
)
from metroliza.shared.capability_provenance import CAPABILITY_METHOD_VERSION

REPORT_SCOPE_SHEET = "REPORT SCOPE"
REPORT_SCOPE_KEY = "completed_report_scope"
_COMPLETION_FIELDS = (
    "Source database", "Report scope", "Filters", "Grouping",
    "Selected source reports", "Parser IDs", "Data through (report date)",
    "Analysed measurement rows", "Analysis method", "Analysis method version", "Capability method version",
    "Group Analysis effective scope", "Metroliza version",
)
_TARGET_LABELS = {
    "excel_xlsx": "Excel workbook",
    "google_sheets_drive_convert": "Excel workbook + Google Sheets",
    "html_dashboard": "Standalone HTML dashboard",
}


def _filter_description(request: ExportRequest) -> str:
    if request.filter_description:
        return request.filter_description
    if request.filter_query in (None, "", build_measurement_export_query(), build_measurement_filter_query()):
        return "All measurements in the report scope"
    return "Custom measurement filter"


def _grouping_description(request: ExportRequest) -> str:
    assignments = request.grouping_df
    if not assignments:
        return "No group assignments"
    groups = tuple(dict.fromkeys(assignment.group for assignment in assignments))
    names = ", ".join(name[:80] for name in groups[:5])
    suffix = f" and {len(groups) - 5} more" if len(groups) > 5 else ""
    return f"{len(assignments):,} report assignments · {names}{suffix}"


def export_settings(request: ExportRequest) -> dict[str, str | int | bool]:
    """Display-only settings. The exact filter query remains the data authority."""
    options = request.options
    analysis = options.analysis
    count = len(request.approved_report_ids or request.approved_source_digests)
    return {
        "Report scope": f"{count:,} approved imported reports" if count else "Selected database",
        "Filters": _filter_description(request),
        "Grouping": _grouping_description(request),
        "Preset": get_export_preset_label(options.preset),
        "Target": _TARGET_LABELS[options.export_target],
        "Chart type": analysis.export_type.title(),
        "Sort by": "Date" if analysis.sorting_parameter == "date" else "Sample number",
        "Extended plots": analysis.generate_summary_sheet,
        "HTML dashboard": options.generate_html_dashboard,
        "Hide OK-only columns": analysis.hide_ok_results,
        "Group analysis": analysis.group_analysis_level.title(),
        "Violin minimum observations": analysis.violin_plot_min_samplesize,
        "Summary Y-axis scale": analysis.summary_plot_scale,
    }


def report_scope_entries(request: ExportRequest) -> dict[str, str | int | bool]:
    entries = {
        "Source database": Path(request.paths.db_file).name,
        **export_settings(request),
        "Report scope schema": 1,
    }
    if request.application_version:
        entries["Metroliza version"] = request.application_version
    return entries


def report_selection_from_snapshot(connection, snapshot_name) -> tuple[tuple[str, str | int], ...]:
    """Summarize the immutable selection without publishing source file paths."""
    columns = {
        name.upper() for (name,) in connection.execute(
            "SELECT name FROM pragma_table_info(?, 'temp')", (snapshot_name,),
        )
    }
    if not {"REPORT_ID", "DATE", "PARSER_ID"}.issubset(columns):
        return ()  # A custom legacy export query may omit source provenance.

    table = quote_identifier(snapshot_name)
    report_count, latest_date, has_unknown_date = connection.execute(
        f"""SELECT COUNT(DISTINCT REPORT_ID),
             MAX(CASE WHEN DATE = date(DATE, '+0 days') THEN DATE END),
             MAX(CASE WHEN DATE = date(DATE, '+0 days') THEN 0 ELSE 1 END)
             FROM temp.{table} WHERE REPORT_ID IS NOT NULL"""
    ).fetchone()
    if latest_date and has_unknown_date:
        latest_date += " (other report dates unavailable)"
    parser_limit = 12
    parsers = [value for (value,) in connection.execute(
        f"""SELECT DISTINCT substr(trim(PARSER_ID), 1, 80) AS parser
             FROM temp.{table} WHERE REPORT_ID IS NOT NULL AND typeof(PARSER_ID) = 'text'
             AND trim(PARSER_ID) <> '' ORDER BY parser LIMIT ?""",
        (parser_limit + 1,),
    )]
    parser_text = ", ".join(parsers[:parser_limit])
    if len(parsers) > parser_limit:
        parser_text += " and more"
    return (
        ("Selected source reports", report_count),
        ("Parser IDs", parser_text or "Unavailable"),
        ("Data through (report date)", latest_date or "Unavailable"),
        ("Import versions SHA-256", import_versions_digest(connection) or "Unavailable"),
    )


def report_snapshot_digest(connection, snapshot_query, *, cancelled):
    """Hash the frozen selection in export order, one row at a time on the export worker."""
    import hashlib
    import json
    import sqlite3

    digest = hashlib.sha256(b"report-selection-v1\n")

    def add(row):
        digest.update(json.dumps(row, allow_nan=False, separators=(",", ":")).encode("ascii"))
        digest.update(b"\n")

    try:
        rows = connection.execute(snapshot_query)
        add([column[0] for column in rows.description])
        for row in rows:
            if cancelled():
                return None
            add(tuple(row))
        digest.update(b"aliases\n")
        if connection.execute("""
            SELECT 1 FROM main.sqlite_master
            WHERE type = 'table' AND name = 'CHARACTERISTIC_ALIASES' COLLATE NOCASE
        """).fetchone():
            for row in connection.execute("""
                SELECT alias_name, canonical_name, scope_type, scope_value
                FROM main.CHARACTERISTIC_ALIASES ORDER BY id
            """):
                if cancelled():
                    return None
                add(tuple(row))
    except (sqlite3.Error, TypeError, ValueError, OverflowError):
        return None
    return digest.hexdigest()


def import_versions_digest(connection):
    """Bound the database-wide version inventory. Legacy schemas can lack these fields."""
    import hashlib
    import json
    import sqlite3

    try:
        rows = connection.execute("""
            SELECT DISTINCT substr(p.parser_id, 1, 257), substr(p.parser_version, 1, 257),
                   substr(m.metadata_profile_id, 1, 257), substr(m.metadata_profile_version, 1, 257)
            FROM main.parsed_reports p LEFT JOIN main.report_metadata m ON m.report_id = p.id
            LIMIT 65
        """).fetchall()
    except sqlite3.Error:
        return None
    if not rows or len(rows) > 64:
        return None
    if any(v is not None and (not isinstance(v, str) or len(v) > 256) for row in rows for v in row):
        return None
    inventory = sorted(json.dumps(tuple(row), ensure_ascii=True) for row in rows)
    return hashlib.sha256("\n".join(inventory).encode("ascii")).hexdigest()


def report_scope_warnings(metadata) -> tuple[str, ...]:
    warnings = (*metadata.get("summary_sheet_warnings", ()), *metadata.get("group_analysis_warnings", ()))
    unique = tuple(dict.fromkeys(str(warning)[:400] for warning in warnings if warning))
    remainder = (f"{len(unique) - 8} additional chart or grouping warnings.",) if len(unique) > 8 else ()
    return (*unique[:8], *remainder)


_ANALYSIS_WARNINGS = ("summary_sheet_warnings", "group_analysis_warnings")
_OUTPUT_WARNINGS = ("html_dashboard_warnings", "conversion_warnings")


def _warning_count(metadata, keys) -> int:
    return sum(len(metadata.get(key) or ()) for key in keys)


@dataclass(frozen=True)
class ReportExportScope:
    entries: tuple[tuple[str, str | int | bool], ...]
    warnings: tuple[str, ...]
    import_versions_sha256: str | None = None
    analysis_warning_count: int = 0

    def completion_text(self) -> str:
        fields = dict(self.entries)
        lines = ["Report scope"]
        lines.extend(f"{label} — {fields[label]}" for label in _COMPLETION_FIELDS if label in fields)
        if self.warnings:
            lines.append("Analysis warnings")
            lines.extend(f"- {warning}" for warning in self.warnings)
        return "\n".join(lines)


def terminal_warning_count(metadata, scope: ReportExportScope | None) -> int | None:
    """Count warning occurrences once, excluding mirrored diagnostics and fallback text."""
    if scope is None and not any(key in metadata for key in _ANALYSIS_WARNINGS + _OUTPUT_WARNINGS):
        return None
    analysis = _warning_count(metadata, _ANALYSIS_WARNINGS)
    if scope is not None and not any(key in metadata for key in _ANALYSIS_WARNINGS):
        analysis = scope.analysis_warning_count
    return analysis + _warning_count(metadata, _OUTPUT_WARNINGS)


def freeze_report_export_scope(
    request: ExportRequest, metadata, *, measurement_rows: int | None, effective_group_scope: str | None,
    selection: tuple[tuple[str, str | int], ...] = (),
) -> ReportExportScope:
    """Project one frozen set of facts from the completed analysis stages."""
    entries = report_scope_entries(request)
    if measurement_rows is not None:
        entries["Report scope schema"] = 2
        entries["Analysed measurement rows"] = measurement_rows
        entries["Analysis method"] = "Reports measurements by reference or report, header and axis"
        entries["Analysis method version"] = 1
        entries["Capability method version"] = CAPABILITY_METHOD_VERSION
    if effective_group_scope:
        entries["Group Analysis effective scope"] = effective_group_scope.replace("_", " ").title()
    if selection and measurement_rows is not None:
        entries["Report scope schema"] = 3
        entries.update(selection)
    if recipe := request.recipe_identity:
        entries.update({
            "Report scope schema": 4,
            "Recipe ID": recipe.recipe_id,
            "Recipe format version": recipe.format_version,
            "Recipe method version": recipe.method_version,
        })
    versions = entries.pop("Import versions SHA-256", None)
    return ReportExportScope(
        tuple(entries.items()), report_scope_warnings(metadata), versions if versions != "Unavailable" else None,
        analysis_warning_count=_warning_count(metadata, _ANALYSIS_WARNINGS),
    )


def parser_extensions_from_snapshot(connection, snapshot_name):
    """Bind the selected report revisions inside the transaction that creates the snapshot."""
    import json

    from metroliza.shared.extension_interfaces import Extension

    columns = {name.upper() for name, in connection.execute(
        "SELECT name FROM pragma_table_info(?, 'temp')", (snapshot_name,),
    )}
    if not {"REPORT_ID", "PARSER_ID"} <= columns:
        return ()
    if not connection.execute("SELECT 1 FROM main.sqlite_master WHERE name='parsed_reports'").fetchone():
        return ()
    # Only the quoted, host-generated temp identifier varies. Project no paths or measurements.
    selected = "temp." + quote_identifier(snapshot_name)
    # An indexed snapshot can deduplicate IDs without reading each measurement
    # row. Keep the pair join for unindexed snapshots to avoid repeated scans.
    indexed = connection.execute("""
        SELECT 1 FROM pragma_index_list(?, 'temp') AS i
        JOIN pragma_index_info(i.name, 'temp') AS c ON c.seqno = 0
        WHERE i.partial = 0 AND upper(c.name) = 'REPORT_ID' LIMIT 1
    """, (snapshot_name,)).fetchone()
    if indexed:
        scope = """
            JOIN (SELECT DISTINCT REPORT_ID FROM {selected}) AS s ON p.id = s.REPORT_ID
            WHERE EXISTS (SELECT 1 FROM {selected} AS x
                          WHERE x.REPORT_ID = p.id AND x.PARSER_ID = p.parser_id)
        """
    else:
        scope = """
            JOIN (SELECT DISTINCT REPORT_ID, PARSER_ID FROM {selected}) AS s
              ON p.id = s.REPORT_ID AND p.parser_id = s.PARSER_ID
        """
    # Extract the pair once per distinct report, retaining JSON booleans as
    # booleans. A malformed document is a damaged row, not a legacy null.
    query = """
        SELECT DISTINCT p.parser_id, p.parser_version,
            CASE WHEN p.raw_report_json IS NULL THEN '[null,null]'
                 WHEN json_valid(p.raw_report_json) THEN
                    json_extract(p.raw_report_json, '$.parser_interface_version', '$.parser_sha256')
            END AS revision
        FROM main.parsed_reports AS p
        {scope}
        ORDER BY p.parser_id, p.parser_version, revision LIMIT 257
    """
    rows = connection.execute(query.format(scope=scope.format(selected=selected)))
    revisions = []
    for name, version, revision in rows:
        if revision is None or len(revision) > 256:
            revisions.append(Extension("invalid", "", None, None))
            continue
        api, digest = json.loads(revision)
        revisions.append(Extension("parser", name, version, digest, api))
    return tuple(revisions)
