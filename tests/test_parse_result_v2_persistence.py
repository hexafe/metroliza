import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

import metroliza.parsing.parse_result_v2_persistence as persistence_module
from metroliza.parsing.parse_result_v2_persistence import (
    EmptyParseResultError,
    ParseResultContractError,
    build_persistence_payload,
    import_parse_result_v2_if_absent,
    import_parse_result_v2_payload_if_absent,
    persist_parse_result_v2_payload,
)
from metroliza.parsing.parser_plugin_contracts import (
    MeasurementBlockV2,
    MeasurementV2,
    MeasurementValueState,
    ParseError,
    ParseMetaV2,
    ParseResultV2,
    ParseWarning,
    ReportInfoV2,
)
from metroliza.parsing.source_inspection import (
    SourceChangedAfterInspectionError,
    SourceInspectionContext,
)
from metroliza.reports.db import sqlite_readonly_connection_scope
from metroliza.reports.report_edit_service import ReportEditExpectations, ReportEditService
from metroliza.reports.report_measurement_selection import report_measurement_selection_scope
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.reports.report_repository import ReportImportDisposition, ReportRepository


def _parse_result(
    *,
    blocks=(),
    warnings=(),
    errors=(),
    template_id=None,
    confidence=120,
    plugin_id="supplier_alpha",
    plugin_version="0.1.0",
    source_format="csv",
):
    return ParseResultV2(
        meta=ParseMetaV2(
            source_file="sample.csv",
            source_format=source_format,
            plugin_id=plugin_id,
            plugin_version=plugin_version,
            template_id=template_id,
            parse_timestamp="2026-06-11T10:00:00Z",
            locale_detected="en-US",
            confidence=confidence,
        ),
        report=ReportInfoV2(
            reference="REF-123",
            report_date="2026-06-10",
            sample_number="S1",
            file_name="sample.csv",
            file_path="/tmp/sample.csv",
        ),
        blocks=tuple(blocks),
        warnings=tuple(warnings),
        errors=tuple(errors),
    )


def _persistable_parse_result():
    return _parse_result(
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=0,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
            ),
        ),
    )


def _forbid_repository_construction(monkeypatch):
    calls = []

    def forbidden_repository(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("repository must not be constructed")

    monkeypatch.setattr(persistence_module, "ReportRepository", forbidden_repository)
    return calls


def test_parse_result_v2_payload_maps_warnings_and_measurement_statuses():
    parse_result = _parse_result(
        template_id="supplier_alpha_v2",
        warnings=(ParseWarning(code="ambiguous_header", message="Header matched weakly", field="header"),),
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=2,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=10.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=10.01,
                        deviation=0.01,
                        out_of_tolerance=0.0,
                        raw_tokens=("X", "10.01"),
                        raw_line_refs=(12,),
                        extensions={"characteristic_name": "Length X", "page_number": 1},
                    ),
                    MeasurementV2(
                        axis_code="Y",
                        nominal=20.0,
                        tol_plus=0.2,
                        tol_minus=-0.2,
                        bonus=None,
                        measured=20.5,
                        deviation=0.5,
                        out_of_tolerance=0.3,
                    ),
                    MeasurementV2(
                        axis_code="Z",
                        nominal=None,
                        tol_plus=None,
                        tol_minus=None,
                        bonus=None,
                        measured=None,
                        deviation=None,
                        out_of_tolerance=None,
                    ),
                ),
            ),
        ),
    )

    payload = build_persistence_payload(parse_result, source_path="/tmp/sample.csv")

    assert payload.parse_status == "parsed_with_warnings"
    assert payload.measurement_count == 3
    assert payload.has_nok is True
    assert payload.nok_count == 1
    assert payload.metadata.metadata_confidence == 1.0
    assert payload.metadata.template_family == "supplier_alpha_v2"
    assert payload.warnings[0].code == "ambiguous_header"
    assert payload.warnings[0].field_name == "header"
    assert [row["status_code"] for row in payload.measurements] == ["ok", "nok", "unknown"]
    assert payload.measurements[0]["characteristic_name"] == "Length X"
    assert payload.measurements[0]["raw_measurement_json"]["raw_tokens"] == ("X", "10.01")
    assert payload.raw_report_json["source"] == "ParseResultV2"


def test_parse_result_v2_persists_distinct_source_states_and_leaves_legacy_null_unclassified(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_text("synthetic measurement states", encoding="utf-8")
    database = tmp_path / "reports.sqlite3"
    baseline = _persistable_parse_result()
    block, = baseline.blocks
    measurement, = block.dimensions
    dimensions = (
        replace(
            measurement, measured=0.0, raw_line_refs=(10,),
            source_value_state=MeasurementValueState.VALID,
            source_unit=" µm ",
        ),
        replace(
            measurement, measured=None, deviation=None, out_of_tolerance=None,
            raw_tokens=("X", ""), raw_line_refs=(11,),
            source_value_state=MeasurementValueState.MISSING,
        ),
        replace(
            measurement, measured=None, deviation=None, out_of_tolerance=0.2,
            raw_tokens=("X", "invalid-number"), raw_line_refs=(12,),
            source_value_state=MeasurementValueState.INVALID, source_unit="mm",
        ),
        replace(measurement, measured=None, deviation=None, out_of_tolerance=None, raw_line_refs=(13,)),
        replace(measurement, axis_code="Y", measured=2.0, raw_line_refs=(14,)),
    )
    parse_result = replace(baseline, blocks=(replace(block, block_index=3, dimensions=dimensions),))

    assert import_parse_result_v2_if_absent(
        parse_result,
        source_path=source,
        database=str(database),
        source_inspection=SourceInspectionContext.from_path(source, source_format="csv"),
    ) is ReportImportDisposition.IMPORTED

    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            "SELECT row_order, meas, status_code, raw_measurement_json "
            "FROM report_measurements ORDER BY row_order"
        ).fetchall()
        numeric_summary = connection.execute(
            "SELECT COUNT(meas), AVG(meas) FROM vw_measurement_export"
        ).fetchone()
        with closing(connection.execute(build_measurement_filter_query(ax_values=("X",)))) as cursor:
            cursor.row_factory = sqlite3.Row
            selected = sorted((row["ROW_ORDER"], row["MEAS"]) for row in cursor)

    assert [row[:3] for row in rows] == [
        (1, 0.0, "ok"),
        (2, None, "unknown"),
        (3, None, "nok"),
        (4, None, "unknown"),
        (5, 2.0, "ok"),
    ]
    assert numeric_summary == (2, 1.0)
    assert selected == [(1, 0.0), (2, None), (3, None), (4, None)]
    raw = [json.loads(row[3]) for row in rows]
    assert [item["source_value_state"] for item in raw[:3]] == ["valid", "missing", "invalid"]
    assert all("source_value_state" not in item for item in raw[3:])
    assert [item.get("source_unit") for item in raw] == [" µm ", None, "mm", None, None]
    assert all("source_unit" not in raw[index] for index in (1, 3, 4))
    assert [item["block_index"] for item in raw] == [3] * 5
    assert [item["raw_line_refs"] for item in raw] == [[10], [11], [12], [13], [14]]
    assert [item["raw_tokens"] for item in raw[1:3]] == [["X", ""], ["X", "invalid-number"]]

    with closing(sqlite3.connect(database)) as connection:
        (missing_id,) = connection.execute(
            "SELECT id FROM report_measurements WHERE row_order = 2"
        ).fetchone()
    ReportRepository(str(database)).update_measurement_fields(missing_id, {"meas": 3.0})
    with closing(sqlite3.connect(database)) as connection:
        corrected = connection.execute(
            "SELECT meas, status_code, raw_measurement_json FROM report_measurements WHERE id = ?",
            (missing_id,),
        ).fetchone()
    assert corrected[:2] == (3.0, "unknown")
    assert json.loads(corrected[2])["source_value_state"] == "missing"


def test_reports_measurement_selection_keeps_exclusion_and_source_evidence_separate(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_text("synthetic selection measurements", encoding="utf-8")
    database = str(tmp_path / "reports.sqlite3")
    baseline = _persistable_parse_result()
    block, = baseline.blocks
    measurement, = block.dimensions
    dimensions = (
        replace(
            measurement, measured=0.0, source_value_state=MeasurementValueState.VALID,
            source_unit=" µm ", raw_tokens=("X", "0.0", "UNIT= µm "), raw_line_refs=(10,),
        ),
        replace(measurement, measured=10.07),
        replace(measurement, measured=9.94),
        replace(
            measurement, measured=None, deviation=None, source_value_state=MeasurementValueState.MISSING,
            out_of_tolerance=None, raw_tokens=("X", ""), raw_line_refs=(13,),
        ),
        replace(
            measurement, measured=None, deviation=None, source_value_state=MeasurementValueState.INVALID,
            out_of_tolerance=0.2,
        ),
        replace(measurement, axis_code="Y", measured=2.0),
    )
    parsed = replace(baseline, blocks=(replace(block, dimensions=dimensions),))
    assert import_parse_result_v2_if_absent(
        parsed, source_path=source, database=database,
        source_inspection=SourceInspectionContext.from_path(source, source_format="csv"),
    ) is ReportImportDisposition.IMPORTED

    def read_selection():
        with sqlite_readonly_connection_scope(database) as connection:
            connection.execute("BEGIN")
            with closing(connection.execute(build_measurement_filter_query(ax_values=("X",)))) as matching:
                matching.row_factory = sqlite3.Row
                matches = tuple(matching)
            report_id, = {row["REPORT_ID"] for row in matches}
            measurement_ids = {row["MEASUREMENT_ID"] for row in matches}
            with report_measurement_selection_scope(
                connection, report_id, selected_measurement_ids=measurement_ids,
            ) as projection:
                return tuple(projection), measurement_ids

    rows, selected_ids = read_selection()
    assert {row.measurement_id for row in rows if row.selected} == selected_ids
    assert [row.row_order for row in rows] == [1, 2, 3, 4, 5, 6]
    assert [(row.axis, row.exclusion_reason) for row in rows] == [("X", None)] * 5 + [("Y", "outside_selection")]
    assert [row.current_value for row in rows if row.selected and row.current_value is not None] == [0.0, 10.07, 9.94]
    assert rows[-1].current_value == 2.0
    assert [row.source_value_state for row in rows] == ["valid", None, None, "missing", "invalid", None]
    assert [row.tolerance_status for row in rows[3:5]] == ["unknown", "nok"]
    assert rows[0].source_unit == " µm "
    assert {(row.source_identity, row.sample_number, row.header) for row in rows} == {
        (hashlib.sha256(source.read_bytes()).hexdigest(), "S1", "Length"),
    }

    finite_id, missing_id = rows[0].measurement_id, rows[3].measurement_id

    def read_edited_row_evidence():
        with sqlite_readonly_connection_scope(database) as connection:
            with closing(connection.execute(
                "SELECT id, raw_measurement_json FROM report_measurements WHERE id IN (?, ?)",
                (finite_id, missing_id),
            )) as cursor:
                return {measurement_id: json.loads(raw) for measurement_id, raw in cursor}

    original_evidence = read_edited_row_evidence()
    assert original_evidence[finite_id]["raw_tokens"] == ["X", "0.0", "UNIT= µm "]
    assert original_evidence[missing_id]["raw_tokens"] == ["X", ""]

    ReportEditService(database).apply_changes_with_receipt(
        storage_flavor="current",
        normalization_changes={},
        measurement_updates=((finite_id, {"meas": 0.125}), (missing_id, {"meas": 3.0})),
        expected_edits=ReportEditExpectations(
            measurement_values=((finite_id, {"meas": 0.0}), (missing_id, {"meas": None})),
            measurement_owners=((finite_id, rows[0].report_id), (missing_id, rows[3].report_id)),
        ),
    )
    after_edit, after_edit_ids = read_selection()
    assert after_edit_ids == selected_ids
    assert after_edit == (
        replace(rows[0], current_value=0.125),
        *rows[1:3],
        replace(rows[3], current_value=3.0),
        *rows[4:],
    )

    edited_evidence = read_edited_row_evidence()
    for measurement_id, current_value in ((finite_id, 0.125), (missing_id, 3.0)):
        overrides = edited_evidence[measurement_id].pop("manual_overrides")
        assert edited_evidence[measurement_id] == original_evidence[measurement_id]
        assert set(overrides) == {"meas"}
        override = overrides["meas"]
        assert override.pop("updated_at").endswith("Z")
        assert override == {"source": "manual", "value": current_value}


@pytest.mark.parametrize("unit", [17, "", "  ", "m\x00", "m\ud800", "m" * 129])
def test_invalid_declared_source_unit_is_rejected_before_repository(tmp_path, monkeypatch, unit):
    source = tmp_path / "sample.csv"
    source.write_text("synthetic measurement", encoding="utf-8")
    database = tmp_path / "reports.sqlite3"
    baseline = _persistable_parse_result()
    block, = baseline.blocks
    measurement, = block.dimensions
    invalid_block = replace(block, dimensions=(measurement, replace(measurement, source_unit=unit)))
    parse_result = replace(baseline, blocks=(invalid_block,))
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(ParseResultContractError, match="Declared measurement source unit"):
        import_parse_result_v2_if_absent(parse_result, source_path=source, database=str(database))

    assert repository_calls == []
    assert not database.exists()


@pytest.mark.parametrize(
    ("state", "value", "message"),
    [
        ("missing", None, "Unsupported measurement source value state"),
        (MeasurementValueState.MISSING, 1.0, "must have no numeric value"),
        (MeasurementValueState.INVALID, 0.0, "must have no numeric value"),
        (MeasurementValueState.VALID, None, "requires a finite number"),
        (MeasurementValueState.VALID, True, "requires a finite number"),
        (MeasurementValueState.VALID, float("nan"), "requires a finite number"),
        (MeasurementValueState.VALID, float("inf"), "requires a finite number"),
        (MeasurementValueState.VALID, 10**400, "requires a finite number"),
    ],
)
def test_parse_result_v2_rejects_contradictory_source_states_before_writing(
    tmp_path, monkeypatch, state, value, message,
):
    source = tmp_path / "sample.csv"
    source.write_text("synthetic invalid state", encoding="utf-8")
    database = tmp_path / "reports.sqlite3"
    baseline = _persistable_parse_result()
    block, = baseline.blocks
    measurement, = block.dimensions
    contradictory = replace(measurement, measured=value, source_value_state=state)
    parse_result = replace(
        baseline,
        blocks=(replace(block, dimensions=(measurement, contradictory)),),
    )
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(ParseResultContractError, match=message):
        import_parse_result_v2_if_absent(parse_result, source_path=source, database=str(database))

    assert repository_calls == []
    assert not database.exists()


def test_parse_result_v2_payload_rejects_no_measurements_before_persistence():
    manifest = type(
        "Manifest",
        (),
        {
            "plugin_id": "supplier_alpha",
            "supported_formats": ("csv",),
            "template_ids": ("fallback_template",),
        },
    )()
    parse_result = _parse_result(blocks=(), confidence=-5)

    with pytest.raises(EmptyParseResultError, match="no persistable measurements"):
        build_persistence_payload(
            parse_result,
            source_path="/tmp/sample.csv",
            manifest=manifest,
        )


def test_parse_result_v2_payload_rejects_selected_plugin_identity_mismatch():
    manifest = type(
        "Manifest",
        (),
        {
            "plugin_id": "another_supplier",
            "supported_formats": ("csv",),
            "template_ids": (),
        },
    )()
    parse_result = _parse_result(
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=0,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ParseResultContractError, match="plugin_id does not match"):
        build_persistence_payload(
            parse_result,
            source_path="/tmp/sample.csv",
            manifest=manifest,
        )


def test_parse_result_v2_payload_rejects_non_normalized_plugin_identity():
    manifest = type(
        "Manifest",
        (),
        {
            "plugin_id": "supplier_alpha",
            "version": "0.1.0",
            "supported_formats": ("csv",),
            "template_ids": (),
        },
    )()
    parse_result = _parse_result(
        plugin_id="supplier_alpha ",
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=0,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ParseResultContractError, match="plugin_id must be normalized"):
        build_persistence_payload(
            parse_result,
            source_path="/tmp/sample.csv",
            manifest=manifest,
        )


@pytest.mark.parametrize("plugin_version", ["", "0.2.0", "0.1.0 "])
def test_parse_result_v2_payload_rejects_invalid_plugin_version(plugin_version):
    manifest = type(
        "Manifest",
        (),
        {
            "plugin_id": "supplier_alpha",
            "version": "0.1.0",
            "supported_formats": ("csv",),
            "template_ids": (),
        },
    )()
    parse_result = _parse_result(
        plugin_version=plugin_version,
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=0,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ParseResultContractError, match="plugin_version"):
        build_persistence_payload(
            parse_result,
            source_path="/tmp/sample.csv",
            manifest=manifest,
        )


def test_parse_result_v2_payload_rejects_selected_source_format_mismatch():
    manifest = type(
        "Manifest",
        (),
        {
            "plugin_id": "supplier_alpha",
            "supported_formats": ("pdf",),
            "template_ids": (),
        },
    )()
    parse_result = _parse_result(
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=0,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ParseResultContractError, match="source_format is not supported"):
        build_persistence_payload(
            parse_result,
            source_path="/tmp/sample.csv",
            manifest=manifest,
        )


def test_parse_result_v2_payload_rejects_inspected_source_format_mismatch():
    parse_result = _parse_result(
        blocks=(
            MeasurementBlockV2(
                header_raw=("Length",),
                header_normalized="Length",
                block_index=0,
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=None,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ParseResultContractError, match="does not match the inspected source"):
        build_persistence_payload(
            parse_result,
            source_path="/tmp/sample.pdf",
            expected_source_format="pdf",
        )


def test_parse_result_v2_payload_rejects_blocking_parser_errors():
    parse_result = _parse_result(
        errors=(ParseError(code="missing_rows", message="No measurement table found"),),
    )

    with pytest.raises(ValueError, match="missing_rows: No measurement table found"):
        build_persistence_payload(parse_result, source_path="/tmp/sample.csv")


def test_parse_result_v2_raw_provenance_omits_measurement_tree_and_caps_diagnostics():
    warnings = tuple(
        ParseWarning(code=f"warning_{index}", message="x" * 2_000, field="header")
        for index in range(75)
    )
    dimensions = tuple(
        MeasurementV2(
            axis_code=f"AXIS-{index}",
            nominal=1.0,
            tol_plus=0.1,
            tol_minus=-0.1,
            bonus=None,
            measured=1.0,
            deviation=0.0,
            out_of_tolerance=0.0,
            raw_tokens=("raw" * 1_000,),
        )
        for index in range(100)
    )
    parse_result = _parse_result(
        warnings=warnings,
        blocks=(
            MeasurementBlockV2(
                header_raw=("Feature",),
                header_normalized="Feature",
                dimensions=dimensions,
                block_index=0,
            ),
        ),
    )

    payload = build_persistence_payload(parse_result, source_path="/tmp/sample.csv")
    summary = payload.raw_report_json["parse_result_summary"]

    assert "parse_result" not in payload.raw_report_json
    assert summary["measurement_count"] == 100
    assert summary["warning_count"] == 75
    assert len(summary["warnings"]) == 50
    assert summary["diagnostics_truncated"] is True
    assert len(summary["warnings"][0]["message"]) == 500
    assert len(json.dumps(payload.raw_report_json)) < 35_000


def test_parse_result_v2_import_propagates_typed_dispositions(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_text("synthetic", encoding="utf-8")
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")

    first = import_parse_result_v2_if_absent(
        parse_result,
        source_path=source,
        database=str(database),
        source_inspection=source_inspection,
    )
    second = import_parse_result_v2_if_absent(
        parse_result,
        source_path=source,
        database=str(database),
        source_inspection=source_inspection,
    )

    assert first is ReportImportDisposition.IMPORTED
    assert second is ReportImportDisposition.ALREADY_PRESENT


@pytest.mark.parametrize("replacement", ["changed", "tampered"])
def test_parse_result_v2_source_drift_fails_before_creating_database(tmp_path, replacement):
    source = tmp_path / "sample.csv"
    source.write_text("reviewed", encoding="utf-8")
    database = tmp_path / "reports.sqlite3"
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert source_inspection.sha256 is not None
    source.write_text(replacement, encoding="utf-8")

    with pytest.raises(SourceChangedAfterInspectionError):
        import_parse_result_v2_if_absent(
            _persistable_parse_result(),
            source_path=source,
            database=str(database),
            source_inspection=source_inspection,
        )

    assert not database.exists()


@pytest.mark.parametrize("shared_connection", [False, True])
def test_inspected_equal_length_drift_does_not_migrate_outdated_destination(
    tmp_path, shared_connection
):
    import os
    from metroliza.reports.report_schema import ensure_report_schema, is_report_schema_ready

    source = tmp_path / "sample.csv"
    source.write_bytes(b"reviewed")
    before_stat = source.stat()
    inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert inspection.sha256
    database = tmp_path / "outdated.sqlite3"
    ensure_report_schema(str(database))
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("DELETE FROM app_schema WHERE key = 'source_location_ownership_version'")
        connection.execute("DROP INDEX idx_source_file_locations_active_path_unique")
        connection.commit()
        assert not is_report_schema_ready(connection)
        before = list(connection.iterdump())
        before_bytes = database.read_bytes()
        source.write_bytes(b"tampered")
        os.utime(source, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))

        with pytest.raises(SourceChangedAfterInspectionError):
            import_parse_result_v2_if_absent(
                _persistable_parse_result(),
                source_path=source,
                database=str(database),
                connection=connection if shared_connection else None,
                source_inspection=inspection,
            )

        assert list(connection.iterdump()) == before
        assert database.read_bytes() == before_bytes
        assert not is_report_schema_ready(connection)


def test_atomic_import_rejects_explicit_digest_from_older_source_before_repository(
    tmp_path, monkeypatch
):
    source = tmp_path / "sample.csv"
    content_a = b"synthetic source revision A"
    content_b = b"synthetic source revision B"
    source.write_bytes(content_a)
    digest_a = hashlib.sha256(content_a).hexdigest()
    source.write_bytes(content_b)
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    database = tmp_path / "reports.sqlite3"
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(ValueError, match="does not match the inspected source digest"):
        import_parse_result_v2_if_absent(
            _persistable_parse_result(),
            source_path=source,
            database=str(database),
            source_sha256=digest_a,
            source_inspection=source_inspection,
        )

    assert repository_calls == []
    assert not database.exists()


def test_atomic_payload_rejects_digest_binding_before_repository(tmp_path, monkeypatch):
    source = tmp_path / "sample.csv"
    content_a = b"synthetic payload source revision A"
    content_b = b"synthetic payload source revision B"
    source.write_bytes(content_a)
    digest_a = hashlib.sha256(content_a).hexdigest()
    source.write_bytes(content_b)
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()
    payload = build_persistence_payload(parse_result, source_path=source)
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(ValueError, match="does not match the inspected source digest"):
        import_parse_result_v2_payload_if_absent(
            payload,
            parse_result=parse_result,
            source_path=source,
            database=str(database),
            source_sha256=digest_a,
            source_inspection=source_inspection,
        )

    assert repository_calls == []
    assert not database.exists()


def test_atomic_payload_rejects_explicit_digest_when_inspection_has_no_digest(
    tmp_path, monkeypatch
):
    source = tmp_path / "missing.csv"
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert source_inspection.sha256 is None
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()
    payload = build_persistence_payload(parse_result, source_path=source)
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(ValueError, match="does not match the inspected source digest"):
        import_parse_result_v2_payload_if_absent(
            payload,
            parse_result=parse_result,
            source_path=source,
            database=str(database),
            source_sha256="0" * 64,
            source_inspection=source_inspection,
        )

    assert repository_calls == []
    assert not database.exists()


def test_atomic_import_matching_bound_digest_preserves_duplicate_graph(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_bytes(b"synthetic matching source")
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert source_inspection.sha256 is not None
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()

    first = import_parse_result_v2_if_absent(
        parse_result,
        source_path=source,
        database=str(database),
        source_sha256=source_inspection.sha256,
        source_inspection=source_inspection,
    )
    with closing(sqlite3.connect(database)) as connection:
        graph_after_first = tuple(connection.iterdump())
    second = import_parse_result_v2_if_absent(
        parse_result,
        source_path=source,
        database=str(database),
        source_sha256=source_inspection.sha256,
        source_inspection=source_inspection,
    )
    with closing(sqlite3.connect(database)) as connection:
        graph_after_second = tuple(connection.iterdump())

    assert first is ReportImportDisposition.IMPORTED
    assert second is ReportImportDisposition.ALREADY_PRESENT
    assert graph_after_second == graph_after_first


def test_atomic_payload_forwards_canonical_inspected_digest_for_case_only_match(
    tmp_path, monkeypatch
):
    source = tmp_path / "sample.csv"
    source.write_bytes(b"synthetic canonical digest source")
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert source_inspection.sha256 is not None
    parse_result = _persistable_parse_result()
    payload = build_persistence_payload(parse_result, source_path=source)
    forwarded = {}

    class RecordingRepository:
        def __init__(self, database, *, connection=None):
            forwarded["constructor"] = (database, connection)

        def import_report_if_absent(self, **kwargs):
            forwarded.update(kwargs)
            return ReportImportDisposition.IMPORTED

    monkeypatch.setattr(persistence_module, "ReportRepository", RecordingRepository)

    disposition = import_parse_result_v2_payload_if_absent(
        payload,
        parse_result=parse_result,
        source_path=source,
        database=str(tmp_path / "unused.sqlite3"),
        source_sha256=source_inspection.sha256.upper(),
        source_inspection=source_inspection,
    )

    assert disposition is ReportImportDisposition.IMPORTED
    assert forwarded["source_sha256"] == source_inspection.sha256
    assert forwarded["source_digest_verifier"]() == source_inspection.sha256


def test_atomic_import_explicit_only_verifies_current_source(tmp_path):
    source = tmp_path / "sample.csv"
    content = b"synthetic explicit-only source"
    source.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    database = tmp_path / "reports.sqlite3"

    imported = import_parse_result_v2_if_absent(
        _persistable_parse_result(),
        source_path=source,
        database=str(database),
        source_sha256=digest,
    )
    with closing(sqlite3.connect(database)) as connection:
        graph_before_drift = tuple(connection.iterdump())
    source.write_bytes(b"synthetic explicit-only changed source")

    with pytest.raises(ValueError, match="does not match the final source digest"):
        import_parse_result_v2_if_absent(
            _persistable_parse_result(),
            source_path=source,
            database=str(database),
            source_sha256=digest,
        )
    with closing(sqlite3.connect(database)) as connection:
        graph_after_drift = tuple(connection.iterdump())

    assert imported is ReportImportDisposition.IMPORTED
    assert graph_after_drift == graph_before_drift


def test_replacement_payload_rejects_digest_binding_before_repository(tmp_path, monkeypatch):
    source = tmp_path / "sample.csv"
    content_a = b"synthetic replacement source revision A"
    content_b = b"synthetic replacement source revision B"
    source.write_bytes(content_a)
    digest_a = hashlib.sha256(content_a).hexdigest()
    source.write_bytes(content_b)
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()
    payload = build_persistence_payload(parse_result, source_path=source)
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(ValueError, match="does not match the inspected source digest"):
        persist_parse_result_v2_payload(
            payload,
            parse_result=parse_result,
            source_path=source,
            database=str(database),
            source_sha256=digest_a,
            source_inspection=source_inspection,
        )

    assert repository_calls == []
    assert not database.exists()


def test_replacement_payload_rejects_source_drift_before_repository(tmp_path, monkeypatch):
    source = tmp_path / "sample.csv"
    source.write_bytes(b"synthetic inspected replacement source")
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert source_inspection.sha256 is not None
    source.write_bytes(b"synthetic changed replacement source")
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()
    payload = build_persistence_payload(parse_result, source_path=source)
    repository_calls = _forbid_repository_construction(monkeypatch)

    with pytest.raises(SourceChangedAfterInspectionError):
        persist_parse_result_v2_payload(
            payload,
            parse_result=parse_result,
            source_path=source,
            database=str(database),
            source_inspection=source_inspection,
        )

    assert repository_calls == []
    assert not database.exists()


def test_replacement_payload_persists_matching_inspected_digest(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_bytes(b"synthetic matching replacement source")
    source_inspection = SourceInspectionContext.from_path(source, source_format="csv")
    assert source_inspection.sha256 is not None
    database = tmp_path / "reports.sqlite3"
    parse_result = _persistable_parse_result()
    payload = build_persistence_payload(parse_result, source_path=source)

    report_id = persist_parse_result_v2_payload(
        payload,
        parse_result=parse_result,
        source_path=source,
        database=str(database),
        source_sha256=source_inspection.sha256.upper(),
        source_inspection=source_inspection,
    )
    with closing(sqlite3.connect(database)) as connection:
        persisted_digest = connection.execute("SELECT sha256 FROM source_files").fetchone()[0]

    assert report_id > 0
    assert persisted_digest == source_inspection.sha256
