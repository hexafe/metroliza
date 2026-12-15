"""Shared synthetic Reports fixtures for the desktop and headless #912 journeys."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3

from metroliza.parsing.cmm_report_parser import CMMReportParser
from metroliza.parsing.parse_result_v2_persistence import import_parse_result_v2_if_absent
from metroliza.parsing.parser_plugin_contracts import (
    MeasurementBlockV2,
    MeasurementV2,
    MeasurementValueState,
    ParseMetaV2,
    ParseResultV2,
    ReportInfoV2,
)
from metroliza.parsing.report_batch import parse_new_reports
from metroliza.parsing.source_inspection import SourceInspectionContext
from metroliza.reports.db import sqlite_readonly_connection_scope
from metroliza.reports.report_repository import ReportImportDisposition, ReportRepository
from metroliza.reports.report_schema import ensure_report_schema


def write_reference_pdf(path, number, reading, deviation, *, axis="X"):
    import fitz

    with fitz.open() as document:
        document.set_metadata({"title": f"Synthetic report {number}"})
        document.new_page().insert_text(
            (72, 72),
            "METROLIZA PDF PARSER SMOKE\nCMM REPORT\n#SMOKE FEATURE\nDIM\n"
            f"{axis} 10 0.1 -0.1 {reading} {deviation} 0",
        )
        document.save(path)


def write_reference_pdfs(source):
    source.mkdir()
    fixture = Path(__file__).parent / "fixtures/reports/reference_reports.json"
    reports = json.loads(fixture.read_text(encoding="utf-8"))
    references = {report["file"]: report["reference"] for report in reports}
    dates = {report["file"]: report["date"] for report in reports}
    for number, report in enumerate(reports, 1):
        write_reference_pdf(source / report["file"], number, report["reading"], report["deviation"])
    return references, dates


def persist_typed_value_controls(root, database):
    source = root / "typed-measurement-states.csv"
    source.write_text("axis,measured\nX,\nX,invalid-number\n", encoding="utf-8")
    cases = (
        (MeasurementValueState.MISSING, ""),
        (MeasurementValueState.INVALID, "invalid-number"),
    )
    result = ParseResultV2(
        meta=ParseMetaV2(
            source_file=source.name, source_format="csv", plugin_id="synthetic-value-states",
            plugin_version="1", template_id=None, parse_timestamp="2026-05-04T00:00:00Z",
            locale_detected="en-US", confidence=100,
        ),
        report=ReportInfoV2(
            reference="REF-SHARED", report_date="2026-05-04", sample_number="5",
            file_name=source.name, file_path=str(source),
        ),
        blocks=(MeasurementBlockV2(
            header_raw=("SMOKE FEATURE",), header_normalized="SMOKE FEATURE", block_index=0,
            dimensions=tuple(
                MeasurementV2(
                    axis_code="X", nominal=10.0, tol_plus=0.1, tol_minus=-0.1, bonus=None,
                    measured=None, deviation=None, out_of_tolerance=None, raw_tokens=("X", token),
                    raw_line_refs=(line,), source_value_state=state,
                )
                for line, (state, token) in enumerate(cases, start=2)
            ),
        ),),
    )
    assert import_parse_result_v2_if_absent(
        result,
        source_path=source,
        database=str(database),
        source_inspection=SourceInspectionContext.from_path(source, source_format="csv"),
    ) is ReportImportDisposition.IMPORTED
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            "SELECT meas, raw_measurement_json FROM report_measurements "
            "WHERE report_id = (SELECT id FROM parsed_reports WHERE parser_id = ?) ORDER BY row_order",
            (result.meta.plugin_id,),
        ).fetchall()
    assert [(value, json.loads(raw)["source_value_state"]) for value, raw in rows] == [
        (None, "missing"),
        (None, "invalid"),
    ]


def build_headless_report_analysis_fixture(root):
    """Persist the canonical #912 reports and return their Group Analysis assignments."""
    source = root / "source"
    references, dates = write_reference_pdfs(source)
    write_reference_pdf(source / "excluded.pdf", 4, "10.05", "0.05", axis="Y")
    references["excluded.pdf"] = "REF-EXCLUDED"
    dates["excluded.pdf"] = "2026-05-04"
    database = str(root / "reports.sqlite")
    ensure_report_schema(database)

    batch = parse_new_reports(
        [source / name for name in references], set(),
        parser_factory=lambda path: CMMReportParser(str(path), database, metadata_parsing_mode="light"),
        persist_report=lambda parser: parser.import_report_if_absent(),
        require_typed_persistence_outcome=True,
    )
    assert (batch.total_files, batch.imported_files, batch.failed_files) == (4, 4, 0), batch
    repository = ReportRepository(database)
    with sqlite_readonly_connection_scope(database) as connection:
        report_ids = dict(connection.execute("SELECT file_name, report_id FROM vw_report_overview"))
    assert report_ids.keys() == references.keys(), report_ids
    for name, report_id in report_ids.items():
        repository.update_report_metadata_fields(
            report_id, {"reference": references[name], "report_date": dates[name]},
        )
    persist_typed_value_controls(root, database)

    return database, [
        {"REPORT_ID": report_ids["source-1.pdf"], "GROUP": "Batch A"},
        {"REPORT_ID": report_ids["source-2.pdf"], "GROUP": "Batch B"},
    ]
