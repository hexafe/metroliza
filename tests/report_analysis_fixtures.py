"""Shared synthetic Reports fixtures for the desktop and headless #912 journeys."""

from contextlib import closing
import json
import sqlite3

from metroliza.parsing.parse_result_v2_persistence import import_parse_result_v2_if_absent
from metroliza.parsing.parser_plugin_contracts import (
    MeasurementBlockV2,
    MeasurementV2,
    MeasurementValueState,
    ParseMetaV2,
    ParseResultV2,
    ReportInfoV2,
)
from metroliza.parsing.source_inspection import SourceInspectionContext
from metroliza.reports.report_repository import ReportImportDisposition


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
    references = {"source-1.pdf": "REF-SHARED", "source-2.pdf": "REF-SHARED", "source-3.pdf": ""}
    dates = {f"source-{number}.pdf": f"2026-05-0{number}" for number in range(1, 4)}
    for number, reading, deviation in ((1, "10.01", "0.01"), (2, "10.07", "0.07"), (3, "9.94", "-0.06")):
        write_reference_pdf(source / f"source-{number}.pdf", number, reading, deviation)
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
