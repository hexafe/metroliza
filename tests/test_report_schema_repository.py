from contextlib import closing
import json
import sqlite3

import pytest

from metroliza.reports.report_edit_service import ReportEditService
from metroliza.reports.report_metadata_models import MetadataCandidate
from metroliza.reports.characteristic_mapping_service import fetch_distinct_report_metric_names
from metroliza.reports.report_identity import build_report_identity_hash
from metroliza.reports.report_metadata_models import CanonicalReportMetadata
from metroliza.reports.report_query_service import build_grouping_query, build_measurement_export_query
from metroliza.reports.report_repository import ReportRepository, compute_sha256
from metroliza.reports.report_schema import SCHEMA_VERSION, ensure_report_schema


def _columns(conn, table_name):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()]


def _identity_hash(
    *,
    reference="REF-1",
    report_date="2024-01-01",
    report_time="08:00",
    part_name="Part",
    revision="A",
    sample_number="1",
    template_variant="variant",
    page_count=1,
):
    return build_report_identity_hash(
        CanonicalReportMetadata(
            parser_id="cmm",
            template_family="cmm_pdf_header_box",
            template_variant=template_variant,
            metadata_confidence=1.0,
            reference=reference,
            reference_raw=reference,
            report_date=report_date,
            report_time=report_time,
            part_name=part_name,
            revision=revision,
            sample_number=sample_number,
            sample_number_kind="explicit_sample_number",
            stats_count_raw=None,
            stats_count_int=None,
            operator_name="Operator",
            comment=None,
            page_count=page_count,
            metadata_json={"field_sources": {}},
            warnings=(),
        )
    )


def _persist_basic_report(
    tmp_path,
    repository,
    *,
    file_name="report.pdf",
    reference="REF-1",
    report_date="2024-01-01",
    report_time="08:00",
    part_name="Part",
    revision="A",
    sample_number="1",
    template_variant="variant",
    identity_hash=None,
    outtol=0.0,
    candidates=(),
):
    source_path = tmp_path / file_name
    source_path.write_bytes(f"{file_name}-content".encode("utf-8"))
    identity_hash = identity_hash or _identity_hash(
        reference=reference,
        report_date=report_date,
        report_time=report_time,
        part_name=part_name,
        revision=revision,
        sample_number=sample_number,
        template_variant=template_variant,
    )
    return repository.persist_parsed_report(
        source_path=source_path,
        parser_id="cmm",
        parser_version="1.0",
        template_family="cmm_pdf_header_box",
        template_variant=template_variant,
        parse_status="parsed",
        metadata={
            "reference": reference,
            "reference_raw": reference,
            "report_date": report_date,
            "report_time": report_time,
            "part_name": part_name,
            "revision": revision,
            "sample_number": sample_number,
            "sample_number_kind": "explicit_sample_number",
            "operator_name": "Operator",
            "metadata_json": {"field_sources": {"reference": "header_exact"}},
        },
        candidates=candidates,
        warnings=(),
        measurements=[
            {
                "page_number": 1,
                "row_order": 1,
                "header": "Feature 1",
                "section_name": "Feature 1",
                "feature_label": "Feature 1",
                "characteristic_name": "LOC",
                "characteristic_family": "LOC",
                "description": "Feature 1",
                "ax": "X",
                "nominal": 10.0,
                "tol_plus": 0.1,
                "tol_minus": -0.1,
                "bonus": 0.0,
                "meas": 10.0,
                "dev": 0.0,
                "outtol": outtol,
                "raw_measurement_json": {"tokens": ["X"], "header": "Feature 1"},
            }
        ],
        metadata_version="report_metadata_v1",
        page_count=1,
        measurement_count=1,
        has_nok=bool(outtol),
        nok_count=1 if outtol else 0,
        metadata_confidence=1.0,
        identity_hash=identity_hash,
    )


def _persist_measurement_payload(
    tmp_path,
    repository,
    *,
    file_name,
    measurements,
    measurement_count=0,
    has_nok=False,
    nok_count=0,
):
    source_path = tmp_path / file_name
    source_path.write_bytes(f"{file_name}-content".encode("utf-8"))
    return repository.persist_parsed_report(
        source_path=source_path,
        parser_id="test_parser",
        parser_version="1.0",
        template_family="test_template",
        parse_status="parsed",
        metadata={"reference": "REF-MEASUREMENT", "metadata_json": {}},
        candidates=(),
        warnings=(),
        measurements=measurements,
        metadata_version="report_metadata_v1",
        measurement_count=measurement_count,
        has_nok=has_nok,
        nok_count=nok_count,
    )


def test_report_schema_creates_storage_layers_and_views(tmp_path):
    db_path = str(tmp_path / "reports.db")

    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        views = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
        }
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"
            ).fetchall()
        }
        schema_version = conn.execute(
            "SELECT value FROM app_schema WHERE key = 'schema_version'"
        ).fetchone()[0]
        source_location_ownership_version = conn.execute(
            "SELECT value FROM app_schema WHERE key = 'source_location_ownership_version'"
        ).fetchone()[0]
        industrial_schema_version = conn.execute(
            "SELECT value FROM app_schema WHERE key = 'industrial_schema_version'"
        ).fetchone()

    assert {
        "source_files",
        "source_file_locations",
        "parsed_reports",
        "report_metadata",
        "report_parse_state",
        "report_metadata_candidates",
        "report_metadata_warnings",
        "report_measurements",
        "industrial_source_profiles",
        "industrial_sync_runs",
        "industrial_records",
        "industrial_link_candidates",
        "app_schema",
    }.issubset(tables)
    assert {"vw_report_overview", "vw_measurement_export", "vw_grouping_reports"}.issubset(views)
    assert {
        "idx_source_files_sha256",
        "idx_source_file_locations_active_path_unique",
        "idx_report_metadata_reference",
        "idx_report_parse_state_reparse",
        "idx_report_measurements_report",
        "idx_report_measurements_report_header_ax",
        "idx_industrial_records_reference",
    }.issubset(indexes)
    assert schema_version == SCHEMA_VERSION
    assert source_location_ownership_version == "1"
    assert industrial_schema_version is not None


def test_report_schema_backfills_parse_state_from_metadata_json(tmp_path):
    db_path = str(tmp_path / "reports.db")
    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """
            INSERT INTO source_files (sha256, source_format, discovered_at, is_active)
            VALUES ('sha-backfill', 'pdf', '2026-06-23T00:00:00Z', 1)
            """
        )
        source_file_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO parsed_reports (
                source_file_id,
                parser_id,
                parser_version,
                template_family,
                parse_status,
                measurement_count,
                has_nok,
                nok_count,
                created_at,
                updated_at
            )
            VALUES (?, 'cmm_pdf_header_box', '1.1.0', 'cmm_pdf_header_box', 'parsed',
                    0, 0, 0, '2026-06-23T00:00:00Z', '2026-06-23T00:00:00Z')
            """,
            (source_file_id,),
        )
        report_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO report_metadata (report_id, metadata_version, metadata_json)
            VALUES (?, ?, ?)
            """,
            (
                report_id,
                SCHEMA_VERSION,
                json.dumps(
                    {
                        "metadata_parsing_mode": "complete",
                        "header_extraction_mode": "ocr",
                        "header_ocr_error": {"code": "ocr_timeout"},
                        "field_sources": {
                            "reference": "header_exact",
                            "report_date": "filename_candidate",
                            "stats_count_raw": "stats_count",
                        },
                        "metadata_enrichment": {"mode": "complete"},
                    },
                    sort_keys=True,
                ),
            ),
        )
        assert conn.execute("SELECT COUNT(*) FROM report_parse_state").fetchone()[0] == 0

    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        parse_state = conn.execute(
            """
            SELECT
                metadata_parsing_mode,
                header_extraction_mode,
                header_ocr_error_code,
                reference_source,
                report_date_source,
                stats_count_source,
                metadata_enrichment_mode
            FROM report_parse_state
            WHERE report_id = ?
            """,
            (report_id,),
        ).fetchone()

    assert parse_state == (
        "complete",
        "ocr",
        "ocr_timeout",
        "header_exact",
        "filename_candidate",
        "stats_count",
        "complete",
    )


def test_report_schema_exposes_expected_view_columns(tmp_path):
    db_path = str(tmp_path / "reports.db")
    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        overview_columns = _columns(conn, "vw_report_overview")
        export_columns = _columns(conn, "vw_measurement_export")
        grouping_columns = _columns(conn, "vw_grouping_reports")

    assert overview_columns[:6] == [
        "report_id",
        "source_file_id",
        "parser_id",
        "template_family",
        "template_variant",
        "parse_status",
    ]
    assert "sha256" in overview_columns
    assert export_columns[:12] == [
        "report_id",
        "measurement_id",
        "reference",
        "report_date",
        "report_time",
        "part_name",
        "revision",
        "sample_number",
        "sample_number_kind",
        "stats_count_raw",
        "stats_count_int",
        "operator_name",
    ]
    assert "measurement_id" not in overview_columns
    assert grouping_columns == [
        "report_id",
        "reference",
        "report_date",
        "sample_number",
        "part_name",
        "revision",
        "template_variant",
        "has_nok",
        "nok_count",
        "file_name",
    ]


@pytest.mark.parametrize("key", ["schema_version", "source_location_ownership_version"])
def test_ensure_report_schema_does_not_downgrade_unknown_versions(tmp_path, key):
    database = tmp_path / "future.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE app_schema (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO app_schema VALUES (?, ?)", (key, "future"))
        connection.execute("CREATE TABLE future_owned (name TEXT)")
        connection.execute("INSERT INTO future_owned VALUES ('keep')")
    before = database.read_bytes()
    with pytest.raises(ValueError, match="Unsupported report database schema version"):
        ensure_report_schema(str(database))
    assert database.read_bytes() == before
    assert not list(tmp_path.glob("future.db-*"))
    assert not list(tmp_path.glob("metroliza-reports-pre-migration-*.sqlite"))


def test_failed_legacy_migration_rolls_back_bootstrap_ddl_and_keeps_the_source(tmp_path, monkeypatch):
    from metroliza.reports import report_schema

    database = tmp_path / "legacy.db"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE REPORTS (ID INTEGER PRIMARY KEY, REFERENCE TEXT)")
        connection.execute("INSERT INTO REPORTS VALUES (7, 'keep')")
        connection.execute("CREATE TABLE MEASUREMENTS (ID INTEGER PRIMARY KEY, REPORT_ID INTEGER)")
    original_bytes = database.read_bytes()
    with closing(sqlite3.connect(database)) as connection:
        before = list(connection.iterdump())

    def migration_failure(cursor):
        assert cursor.execute("SELECT COUNT(*) FROM parsed_reports").fetchone() == (1,)
        cursor.execute("UPDATE REPORTS SET REFERENCE = 'temporary'")
        raise RuntimeError("synthetic migration failure")

    monkeypatch.setattr(report_schema, "ensure_characteristic_alias_table", migration_failure)
    with pytest.raises(RuntimeError, match="synthetic migration failure"):
        ensure_report_schema(str(database))
    assert database.read_bytes() == original_bytes
    recovery, = tmp_path.glob("metroliza-reports-pre-migration-*.sqlite")
    with closing(sqlite3.connect(recovery)) as connection:
        assert list(connection.iterdump()) == before
    with closing(sqlite3.connect(database)) as connection:
        assert list(connection.iterdump()) == before
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_report_schema_refreshes_stale_measurement_export_view(tmp_path):
    db_path = str(tmp_path / "reports.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("CREATE VIEW vw_measurement_export AS SELECT 1 AS report_id")

    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        export_columns = _columns(conn, "vw_measurement_export")

    assert "measurement_id" in export_columns


def test_report_schema_migrates_legacy_reports_measurements_into_current_views(tmp_path):
    db_path = str(tmp_path / "legacy.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE REPORTS (
                ID INTEGER PRIMARY KEY,
                REFERENCE TEXT,
                DATE TEXT,
                SAMPLE_NUMBER TEXT,
                FILELOC TEXT,
                FILENAME TEXT
            );
            CREATE TABLE MEASUREMENTS (
                ID INTEGER PRIMARY KEY,
                REPORT_ID INTEGER,
                HEADER TEXT,
                AX TEXT,
                NOM REAL,
                "+TOL" REAL,
                "-TOL" REAL,
                BONUS REAL,
                MEAS REAL,
                DEV REAL,
                OUTTOL REAL
            );
            INSERT INTO REPORTS (ID, REFERENCE, DATE, SAMPLE_NUMBER, FILELOC, FILENAME)
            VALUES (7, 'REF-LEGACY', '2026-05-10', 'SN-7', '/reports', 'legacy.pdf');
            INSERT INTO MEASUREMENTS (ID, REPORT_ID, HEADER, AX, NOM, "+TOL", "-TOL", BONUS, MEAS, DEV, OUTTOL)
            VALUES (70, 7, 'Diameter', 'X', 10.0, 0.1, -0.1, NULL, 10.02, 0.02, 0.0);
            """
        )

    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        export_cursor = conn.execute(build_measurement_export_query())
        export_row = export_cursor.fetchone()
        export_columns = [description[0] for description in export_cursor.description]
        grouping_cursor = conn.execute(build_grouping_query())
        grouping_row = grouping_cursor.fetchone()
        grouping_columns = [description[0] for description in grouping_cursor.description]
        export_count = conn.execute("SELECT COUNT(*) FROM vw_measurement_export").fetchone()[0]
        legacy_count = conn.execute("SELECT COUNT(*) FROM MEASUREMENTS").fetchone()[0]

    assert export_row is not None
    export_map = dict(zip(export_columns, export_row))
    grouping_map = dict(zip(grouping_columns, grouping_row))
    assert export_map["REFERENCE"] == "REF-LEGACY"
    assert export_map["DATE"] == "2026-05-10"
    assert export_map["SAMPLE_NUMBER"] == "SN-7"
    assert export_map["HEADER"] == "Diameter"
    assert export_map["AX"] == "X"
    assert export_map["NOM"] == 10.0
    assert grouping_map["REFERENCE"] == "REF-LEGACY"
    assert grouping_map["DATE"] == "2026-05-10"
    assert grouping_map["SAMPLE_NUMBER"] == "SN-7"
    assert export_count == 1
    assert legacy_count == 1

    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM vw_measurement_export").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM report_metadata").fetchone()[0] == 1


def test_characteristic_mapping_sees_legacy_rows_after_schema_bootstrap(tmp_path):
    db_path = str(tmp_path / "mixed_legacy.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE REPORTS (ID INTEGER PRIMARY KEY, REFERENCE TEXT);
            CREATE TABLE MEASUREMENTS (
                ID INTEGER PRIMARY KEY,
                REPORT_ID INTEGER,
                HEADER TEXT,
                AX TEXT
            );
            INSERT INTO REPORTS(ID, REFERENCE) VALUES (10, 'R-B'), (11, 'R-A');
            INSERT INTO MEASUREMENTS(ID, REPORT_ID, HEADER, AX)
            VALUES (1, 10, 'WIDTH', 'Y'), (2, 11, 'WIDTH', ''), (3, 11, 'WIDTH', 'Y');
            """
        )

    ensure_report_schema(db_path)

    rows = fetch_distinct_report_metric_names(db_path)
    by_metric = {row["metric_name"]: row for row in rows}

    assert by_metric["WIDTH - Y"] == {
        "metric_name": "WIDTH - Y",
        "measurement_count": 2,
        "report_count": 2,
        "reference_count": 2,
        "sample_references": ["R-A", "R-B"],
    }


def test_repository_dedupes_source_files_by_sha256_and_keeps_locations(tmp_path):
    db_path = str(tmp_path / "reports.db")
    first_path = tmp_path / "a" / "same.pdf"
    second_path = tmp_path / "b" / "same_copy.pdf"
    first_path.parent.mkdir()
    second_path.parent.mkdir()
    first_path.write_bytes(b"same-content")
    second_path.write_bytes(b"same-content")

    repository = ReportRepository(db_path)
    repository.ensure_schema()

    first_record = repository.upsert_source_file(first_path)
    second_record = repository.upsert_source_file(second_path)

    assert first_record.id == second_record.id
    assert first_record.sha256 == compute_sha256(first_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        source_count = conn.execute("SELECT COUNT(*) FROM source_files").fetchone()[0]
        location_count = conn.execute("SELECT COUNT(*) FROM source_file_locations").fetchone()[0]

    assert source_count == 1
    assert location_count == 2


def test_repository_transfers_active_path_ownership_when_content_changes(tmp_path):
    db_path = str(tmp_path / "reports.db")
    source_path = tmp_path / "same.pdf"
    repository = ReportRepository(db_path)
    repository.ensure_schema()

    source_path.write_bytes(b"first-content")
    first_record = repository.upsert_source_file(source_path)
    source_path.write_bytes(b"replacement-content")
    replacement_record = repository.upsert_source_file(source_path)

    assert first_record.id != replacement_record.id
    with closing(sqlite3.connect(db_path)) as conn, conn:
        locations = conn.execute(
            """
            SELECT source_file_id, is_active
            FROM source_file_locations
            WHERE absolute_path = ?
            ORDER BY source_file_id
            """,
            (str(source_path.resolve()),),
        ).fetchall()

    assert locations == [(first_record.id, 0), (replacement_record.id, 1)]


def test_report_schema_migrates_duplicate_active_path_owners_idempotently(tmp_path):
    db_path = str(tmp_path / "reports.db")
    ensure_report_schema(db_path)
    duplicate_path = str((tmp_path / "duplicate.pdf").resolve())
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("DROP INDEX idx_source_file_locations_active_path_unique")
        conn.executemany(
            """
            INSERT INTO source_files (sha256, source_format, discovered_at, is_active)
            VALUES (?, 'pdf', ?, 1)
            """,
            [
                ("old-sha", "2026-01-01T00:00:00Z"),
                ("new-sha", "2026-01-02T00:00:00Z"),
            ],
        )
        source_ids = [row[0] for row in conn.execute("SELECT id FROM source_files ORDER BY id")]
        conn.executemany(
            """
            INSERT INTO source_file_locations (
                source_file_id, absolute_path, directory_path, file_name,
                file_extension, discovered_at, is_active
            )
            VALUES (?, ?, ?, 'duplicate.pdf', '.pdf', ?, 1)
            """,
            [
                (source_ids[-2], duplicate_path, str(tmp_path), "2026-01-01T00:00:00Z"),
                (source_ids[-1], duplicate_path, str(tmp_path), "2026-01-02T00:00:00Z"),
            ],
        )

    ensure_report_schema(db_path)
    ensure_report_schema(db_path)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        ownership = conn.execute(
            """
            SELECT sf.sha256, sfl.is_active
            FROM source_file_locations sfl
            JOIN source_files sf ON sf.id = sfl.source_file_id
            WHERE sfl.absolute_path = ?
            ORDER BY sf.sha256
            """,
            (duplicate_path,),
        ).fetchall()
        index_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'idx_source_file_locations_active_path_unique'"
        ).fetchone()[0]

    assert ownership == [("new-sha", 1), ("old-sha", 0)]
    assert "UNIQUE INDEX" in index_sql.upper()
    assert "WHERE is_active = 1" in index_sql


def test_repository_persists_report_payload_and_views(tmp_path):
    db_path = str(tmp_path / "reports.db")
    source_path = tmp_path / "V1000_part_2024.01.02_03.pdf"
    source_path.write_bytes(b"report-content")
    repository = ReportRepository(db_path)

    report_id = repository.persist_parsed_report(
        source_path=source_path,
        parser_id="cmm",
        parser_version="1.0",
        template_family="cmm_pdf_header_box",
        template_variant="cmm_pdf_header_box_serial_variant",
        parse_status="parsed_with_warnings",
        metadata={
            "reference": "V1000",
            "reference_raw": "V1000",
            "report_date": "2024-01-02",
            "report_time": "08:09",
            "part_name": "Part",
            "revision": "A",
            "sample_number": "3",
            "sample_number_kind": "stats_count",
            "stats_count_raw": "3",
            "stats_count_int": 3,
            "operator_name": "Operator",
            "comment": None,
            "metadata_json": {
                "metadata_parsing_mode": "complete",
                "header_extraction_mode": "ocr",
                "field_sources": {
                    "reference": "header_exact",
                    "report_date": "header_exact",
                    "stats_count_raw": "stats_count",
                },
                "metadata_enrichment": {"mode": "complete"},
            },
        },
        candidates=[
            {
                "field_name": "reference",
                "raw_value": "V1000",
                "normalized_value": "V1000",
                "source_type": "header",
                "source_detail": "label",
                "page_number": 1,
                "region_name": "page1_header_band",
                "label_text": "SER NUMBER",
                "rule_id": "header_exact_reference",
                "confidence": 0.95,
                "selected": True,
                "evidence_text": "SER NUMBER V1000",
            }
        ],
        warnings=[
            {
                "code": "sample_number_projected_from_stats_count",
                "field_name": "sample_number",
                "severity": "info",
                "message": "Sample number was projected from stats count.",
                "details": {"source": "stats_count"},
            }
        ],
        measurements=[
            {
                "page_number": 1,
                "row_order": 1,
                "header": "Feature 1",
                "section_name": "Feature 1",
                "feature_label": "Feature 1",
                "characteristic_name": "LOC",
                "characteristic_family": "LOC",
                "description": "Feature 1 LOC",
                "ax": "X",
                "nominal": 10.0,
                "tol_plus": 0.1,
                "tol_minus": -0.1,
                "bonus": 0.0,
                "meas": 10.2,
                "dev": 0.2,
                "outtol": 0.1,
            }
        ],
        metadata_version="report_metadata_v1",
        metadata_profile_id="cmm_pdf_header_box",
        metadata_profile_version="1",
        page_count=2,
        measurement_count=1,
        has_nok=True,
        nok_count=1,
        metadata_confidence=0.9,
        identity_hash="identity-1",
    )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        overview = conn.execute("SELECT * FROM vw_report_overview").fetchone()
        overview_columns = [description[0] for description in conn.execute("SELECT * FROM vw_report_overview").description]
        export = conn.execute("SELECT * FROM vw_measurement_export").fetchone()
        export_columns = [description[0] for description in conn.execute("SELECT * FROM vw_measurement_export").description]
        warning_count = conn.execute("SELECT COUNT(*) FROM report_metadata_warnings").fetchone()[0]
        candidate_count = conn.execute("SELECT COUNT(*) FROM report_metadata_candidates").fetchone()[0]
        parse_state = conn.execute(
            """
            SELECT
                metadata_parsing_mode,
                header_extraction_mode,
                header_ocr_error_code,
                reference_source,
                report_date_source,
                stats_count_source,
                metadata_enrichment_mode
            FROM report_parse_state
            WHERE report_id = ?
            """,
            (report_id,),
        ).fetchone()

    overview_map = dict(zip(overview_columns, overview))
    export_map = dict(zip(export_columns, export))
    assert overview_map["report_id"] == report_id
    assert overview_map["reference"] == "V1000"
    assert overview_map["has_nok"] == 1
    assert export_map["status_code"] == "nok"
    assert export_map["is_nok"] == 1
    assert export_map["measurement_id"] is not None
    assert warning_count == 1
    assert candidate_count == 1
    assert parse_state == (
        "complete",
        "ocr",
        None,
        "header_exact",
        "header_exact",
        "stats_count",
        "complete",
    )


def test_update_report_metadata_identity_field_recomputes_hash_and_removes_stale_duplicate_warning(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    duplicate_hash = _identity_hash(reference="REF-1")
    first_report_id = _persist_basic_report(
        tmp_path,
        repository,
        file_name="first.pdf",
        reference="REF-1",
        identity_hash=duplicate_hash,
    )
    _persist_basic_report(
        tmp_path,
        repository,
        file_name="second.pdf",
        reference="REF-1",
        identity_hash=duplicate_hash,
    )
    repository.persist_semantic_duplicate_warnings(first_report_id, duplicate_hash)

    repository.update_report_metadata_fields(
        first_report_id,
        {"reference": "REF-2"},
        source="manual",
        reason="operator correction",
    )

    expected_hash = _identity_hash(reference="REF-2")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        identity_hash = conn.execute(
            "SELECT identity_hash FROM parsed_reports WHERE id = ?",
            (first_report_id,),
        ).fetchone()[0]
        warning_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM report_metadata_warnings
            WHERE report_id = ?
              AND code = 'semantic_duplicate_identity_hash_detected'
            """,
            (first_report_id,),
        ).fetchone()[0]
        metadata_json = json.loads(
            conn.execute(
                "SELECT metadata_json FROM report_metadata WHERE report_id = ?",
                (first_report_id,),
            ).fetchone()[0]
        )
        reference_source = conn.execute(
            "SELECT reference_source FROM report_parse_state WHERE report_id = ?",
            (first_report_id,),
        ).fetchone()[0]

    assert identity_hash == expected_hash
    assert warning_count == 0
    assert metadata_json["reference"] == "REF-2"
    assert metadata_json["field_sources"]["reference"] == "manual"
    assert metadata_json["manual_overrides"]["reference"]["reason"] == "operator correction"
    assert reference_source == "manual"


@pytest.fixture
def report_with_ocr_candidates(tmp_path):
    database = str(tmp_path / "reports.db")
    repository = ReportRepository(database)
    repository.ensure_schema()
    report_id = _persist_basic_report(
        tmp_path,
        repository,
        candidates=tuple(
            MetadataCandidate(
                field_name=field,
                raw_value=raw,
                normalized_value=value,
                source_type="header_exact",
                source_detail="ocr",
                page_number=1,
                region_name="header",
                label_text=field,
                rule_id=f"ocr:{field}",
                confidence=0.85,
                evidence_text=f"detected {raw}",
                selected=True,
            )
            for field, raw, value in (
                ("reference", " REF-1 ", "REF-1"),
                ("report_date", "01/01/2024", "2024-01-01"),
                ("stats_count_raw", "004", "004"),
            )
        ),
    )
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "UPDATE report_metadata SET stats_count_raw = '004', stats_count_int = 4, "
            "metadata_json = ? WHERE report_id = ?",
            (json.dumps({"field_sources": {"reference": "header_exact", "stats_count_raw": "header_exact"}}),
             report_id),
        )
        connection.execute(
            "UPDATE report_parse_state SET stats_count_source = 'header_exact' WHERE report_id = ?",
            (report_id,),
        )
    return database, repository, report_id


def _candidate_rows(database, report_id):
    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM report_metadata_candidates WHERE report_id = ? ORDER BY id",
                (report_id,),
            )
        ]


def test_current_record_edit_keeps_ocr_and_selects_manual_value(report_with_ocr_candidates, monkeypatch):
    database, repository, report_id = report_with_ocr_candidates
    before = _candidate_rows(database, report_id)

    ReportEditService(database).apply_changes(
        storage_flavor="current",
        normalization_changes={},
        report_updates=((report_id, {"reference": "REF-2", "report_date": "2024-01-01"}),),
    )

    after = _candidate_rows(database, report_id)
    assert after[:3] == [dict(before[0], is_selected=0), *before[1:]]
    manual, = after[3:]
    assert manual["field_name"] == "reference"
    assert manual["raw_value"] == manual["normalized_value"] == "REF-2"
    assert (manual["source_type"], manual["rule_id"], manual["confidence"], manual["is_selected"]) == (
        "user_manual", "user:reference", 1.0, 1,
    )
    assert manual["evidence_text"] is None
    with closing(sqlite3.connect(database)) as connection:
        snapshot = connection.execute(
            "SELECT reference, reference_raw, metadata_json FROM report_metadata WHERE report_id = ?",
            (report_id,),
        ).fetchone()
    assert snapshot[:2] == ("REF-2", "REF-1")
    assert json.loads(snapshot[2])["field_sources"] == {"reference": "manual", "stats_count_raw": "header_exact"}

    monkeypatch.setattr("metroliza.reports.report_repository.utc_timestamp", lambda: "2027-01-01T00:00:00Z")
    repository.update_report_metadata_fields(report_id, {"reference": "REF-2"}, source="manual")
    assert _candidate_rows(database, report_id) == after
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute(
            "SELECT reference, reference_raw, metadata_json FROM report_metadata WHERE report_id = ?",
            (report_id,),
        ).fetchone() == snapshot


@pytest.mark.parametrize("cleared", [None, ""])
def test_record_edit_clear_deselects_without_losing_ocr_evidence(report_with_ocr_candidates, cleared):
    database, repository, report_id = report_with_ocr_candidates
    before = _candidate_rows(database, report_id)

    repository.update_report_metadata_fields(report_id, {"reference": cleared})

    assert _candidate_rows(database, report_id) == [dict(before[0], is_selected=0), *before[1:]]


def test_manual_candidate_value_matches_sqlite_text_affinity(report_with_ocr_candidates):
    database, repository, report_id = report_with_ocr_candidates

    repository.update_report_metadata_fields(report_id, {"reference": True}, source="user_manual")
    corrected = _candidate_rows(database, report_id)

    assert corrected[-1]["normalized_value"] == "1"
    with closing(sqlite3.connect(database)) as connection:
        reference, metadata = connection.execute(
            "SELECT reference, metadata_json FROM report_metadata WHERE report_id = ?", (report_id,),
        ).fetchone()
    assert reference == corrected[-1]["normalized_value"]
    assert json.loads(metadata)["reference"] is True
    assert json.loads(metadata)["field_sources"]["reference"] == "user_manual"
    repository.update_report_metadata_fields(report_id, {"reference": True}, source="user_manual")
    assert _candidate_rows(database, report_id) == corrected


@pytest.mark.parametrize("value", ["6", None])
def test_manual_integer_count_keeps_raw_candidate_and_source(report_with_ocr_candidates, value):
    database, repository, report_id = report_with_ocr_candidates
    before = _candidate_rows(database, report_id)

    repository.update_report_metadata_fields(report_id, {"stats_count_int": value})

    after = _candidate_rows(database, report_id)
    assert after[:3] == before
    if value is None:
        assert after == before
    else:
        manual, = after[3:]
        assert (manual["field_name"], manual["normalized_value"], manual["source_type"], manual["is_selected"]) == (
            "stats_count_int", "6", "user_manual", 1,
        )
    with closing(sqlite3.connect(database)) as connection:
        raw, count, metadata = connection.execute(
            "SELECT stats_count_raw, stats_count_int, metadata_json FROM report_metadata WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        state, = connection.execute(
            "SELECT stats_count_source FROM report_parse_state WHERE report_id = ?", (report_id,),
        ).fetchone()
    expected_count = None if value is None else 6
    assert (raw, count, state) == ("004", expected_count, "header_exact")
    metadata = json.loads(metadata)
    assert metadata["field_sources"]["stats_count_raw"] == "header_exact"
    assert metadata["field_sources"]["stats_count_int"] == "manual"
    assert metadata["manual_overrides"]["stats_count_int"]["value"] == expected_count
    assert "stats_count_raw" not in metadata["manual_overrides"]

    if value == "6":
        repository.update_report_metadata_fields(report_id, {"stats_count_int": None})
        assert _candidate_rows(database, report_id) == [*before, dict(manual, is_selected=0)]


@pytest.mark.parametrize(
    "fields",
    [
        {"stats_count_raw": "006"},
        {"stats_count_raw": "006", "stats_count_int": 6},
    ],
)
def test_raw_count_edit_records_both_changed_fields(report_with_ocr_candidates, fields):
    database, repository, report_id = report_with_ocr_candidates
    before = _candidate_rows(database, report_id)

    repository.update_report_metadata_fields(report_id, fields)

    after = _candidate_rows(database, report_id)
    assert after[:3] == [*before[:2], dict(before[2], is_selected=0)]
    assert {(row["field_name"], row["normalized_value"], row["is_selected"]) for row in after[3:]} == {
        ("stats_count_raw", "006", 1), ("stats_count_int", "6", 1),
    }


def test_non_manual_record_update_retains_candidate_contract(report_with_ocr_candidates):
    database, repository, report_id = report_with_ocr_candidates
    before = _candidate_rows(database, report_id)

    repository.update_report_metadata_fields(
        report_id, {"reference": "REF-2"}, source="ocr_review",
    )

    assert _candidate_rows(database, report_id) == before
    with closing(sqlite3.connect(database)) as connection:
        reference, metadata = connection.execute(
            "SELECT reference, metadata_json FROM report_metadata WHERE report_id = ?", (report_id,),
        ).fetchone()
    assert reference == "REF-2"
    assert json.loads(metadata)["field_sources"]["reference"] == "ocr_review"


def test_failed_record_edit_batch_rolls_back_ocr_and_manual_candidates(report_with_ocr_candidates):
    database, _, report_id = report_with_ocr_candidates
    before = _candidate_rows(database, report_id)

    with pytest.raises(ValueError, match="Measurement 999 does not exist"):
        ReportEditService(database).apply_changes(
            storage_flavor="current",
            normalization_changes={},
            report_updates=((report_id, {"reference": "REF-2"}),),
            measurement_updates=((999, {"meas": 12}),),
        )

    assert _candidate_rows(database, report_id) == before
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute(
            "SELECT reference FROM report_metadata WHERE report_id = ?", (report_id,),
        ).fetchone() == ("REF-1",)


def test_update_report_metadata_non_identity_field_keeps_hash(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    original_hash = _identity_hash(reference="REF-1")
    report_id = _persist_basic_report(
        tmp_path,
        repository,
        file_name="non_identity.pdf",
        reference="REF-1",
        identity_hash=original_hash,
    )

    repository.update_report_metadata_fields(report_id, {"operator_name": "New Operator"})

    with closing(sqlite3.connect(db_path)) as conn, conn:
        row = conn.execute(
            """
            SELECT pr.identity_hash, rm.operator_name
            FROM parsed_reports pr
            JOIN report_metadata rm ON rm.report_id = pr.id
            WHERE pr.id = ?
            """,
            (report_id,),
        ).fetchone()

    assert row == (original_hash, "New Operator")


def test_replace_report_metadata_enrichment_preserves_measurement_rows(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    original_hash = _identity_hash(reference="REF-1")
    report_id = _persist_basic_report(
        tmp_path,
        repository,
        file_name="synthetic_source.pdf",
        reference="REF-1",
        identity_hash=original_hash,
    )

    repository.replace_report_metadata_enrichment(
        report_id,
        {
            "reference": "REF-2",
            "reference_raw": "REF-2",
            "report_date": "2024-01-03",
            "report_time": "09:10",
            "part_name": "Part",
            "revision": "B",
            "sample_number": "2",
            "sample_number_kind": "explicit_sample_number",
            "operator_name": "Operator",
            "metadata_json": {
                "field_sources": {"reference": "position_cell"},
                "header_extraction_mode": "ocr",
            },
        },
        candidates=[
            {
                "field_name": "reference",
                "raw_value": "REF-2",
                "normalized_value": "REF-2",
                "source_type": "header",
                "source_detail": "position_cell",
                "rule_id": "synthetic_reference_candidate",
                "confidence": 0.98,
                "selected": True,
            }
        ],
        warnings=[
            {
                "code": "synthetic_metadata_warning",
                "field_name": "reference",
                "severity": "info",
                "message": "Synthetic metadata warning.",
            }
        ],
        metadata_version="report_metadata_v1",
        metadata_profile_id="cmm_pdf_header_box",
        metadata_profile_version="1",
        parse_status="parsed_with_warnings",
        metadata_confidence=0.98,
        identity_hash="identity-2",
        raw_report_json={"parse_backend": "synthetic", "header_extraction_mode": "ocr"},
    )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        measurement_rows = conn.execute(
            """
            SELECT id, report_id, row_order, header, ax, meas, raw_measurement_json
            FROM report_measurements
            WHERE report_id = ?
            """,
            (report_id,),
        ).fetchall()
        parsed_row = conn.execute(
            """
            SELECT parse_status, metadata_confidence, identity_hash, measurement_count, has_nok, nok_count, raw_report_json
            FROM parsed_reports
            WHERE id = ?
            """,
            (report_id,),
        ).fetchone()
        metadata_row = conn.execute(
            "SELECT reference, revision, metadata_json FROM report_metadata WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        candidate_count = conn.execute(
            "SELECT COUNT(*) FROM report_metadata_candidates WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]
        warning_count = conn.execute(
            "SELECT COUNT(*) FROM report_metadata_warnings WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]
        parse_state = conn.execute(
            "SELECT header_extraction_mode, reference_source FROM report_parse_state WHERE report_id = ?",
            (report_id,),
        ).fetchone()

    assert len(measurement_rows) == 1
    assert measurement_rows[0][1:6] == (report_id, 1, "Feature 1", "X", 10.0)
    assert json.loads(measurement_rows[0][6]) == {"header": "Feature 1", "tokens": ["X"]}
    assert parsed_row[:6] == ("parsed_with_warnings", 0.98, "identity-2", 1, 0, 0)
    assert json.loads(parsed_row[6])["header_extraction_mode"] == "ocr"
    assert metadata_row[:2] == ("REF-2", "B")
    assert json.loads(metadata_row[2])["field_sources"]["reference"] == "position_cell"
    assert candidate_count == 1
    assert warning_count == 1
    assert parse_state == ("ocr", "position_cell")


def test_replace_report_metadata_enrichment_rolls_back_as_one_transaction(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_basic_report(tmp_path, repository, file_name="rollback_source.pdf")
    repository.replace_metadata_candidates(
        report_id,
        [
            {
                "field_name": "reference",
                "raw_value": "REF-1",
                "normalized_value": "REF-1",
                "source_type": "header",
                "rule_id": "original_candidate",
                "confidence": 0.9,
                "selected": True,
            }
        ],
    )
    repository.replace_metadata_warnings(
        report_id,
        [
            {
                "code": "original_warning",
                "field_name": "reference",
                "severity": "info",
                "message": "Original synthetic warning.",
            }
        ],
    )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        original_measurements = conn.execute(
            "SELECT id, report_id, row_order, header, ax, meas FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchall()

    try:
        repository.replace_report_metadata_enrichment(
            report_id,
            {
                "reference": "REF-ROLLBACK",
                "reference_raw": "REF-ROLLBACK",
                "report_date": "2024-01-04",
                "report_time": "10:11",
                "part_name": "Part",
                "revision": "C",
                "sample_number": "3",
                "sample_number_kind": "explicit_sample_number",
                "operator_name": "Operator",
                "metadata_json": {"field_sources": {"reference": "position_cell"}},
            },
            candidates=[
                {
                    "field_name": "reference",
                    "raw_value": "REF-ROLLBACK",
                    "normalized_value": "REF-ROLLBACK",
                    "source_type": "header",
                    "rule_id": "invalid_candidate",
                    "confidence": 1.5,
                    "selected": True,
                }
            ],
            warnings=[],
            metadata_version="report_metadata_v1",
            parse_status="parsed_with_warnings",
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("Expected metadata enrichment replacement to fail")

    with closing(sqlite3.connect(db_path)) as conn, conn:
        metadata_reference = conn.execute(
            "SELECT reference FROM report_metadata WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]
        candidate_rules = [
            row[0]
            for row in conn.execute(
                "SELECT rule_id FROM report_metadata_candidates WHERE report_id = ?",
                (report_id,),
            ).fetchall()
        ]
        warning_codes = [
            row[0]
            for row in conn.execute(
                "SELECT code FROM report_metadata_warnings WHERE report_id = ?",
                (report_id,),
            ).fetchall()
        ]
        measurement_rows = conn.execute(
            "SELECT id, report_id, row_order, header, ax, meas FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchall()
        parse_status = conn.execute(
            "SELECT parse_status FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()[0]

    assert metadata_reference == "REF-1"
    assert candidate_rules == ["original_candidate"]
    assert warning_codes == ["original_warning"]
    assert measurement_rows == original_measurements
    assert parse_status == "parsed"


def test_persist_parsed_report_rolls_back_full_replacement_on_measurement_failure(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_basic_report(tmp_path, repository, file_name="rollback_full.pdf")

    class FailingMeasurementRepository(ReportRepository):
        def _replace_measurements(self, cursor, report_id, rows):
            raise sqlite3.IntegrityError("synthetic measurement failure")

    failing_repository = FailingMeasurementRepository(db_path)
    source_path = tmp_path / "rollback_full.pdf"

    try:
        failing_repository.persist_parsed_report(
            source_path=source_path,
            parser_id="cmm",
            parser_version="1.1",
            template_family="cmm_pdf_header_box",
            template_variant="variant",
            parse_status="parsed_with_warnings",
            metadata={
                "reference": "REF-NEW",
                "reference_raw": "REF-NEW",
                "report_date": "2024-02-01",
                "report_time": "11:00",
                "part_name": "Part",
                "revision": "B",
                "sample_number": "2",
                "sample_number_kind": "explicit_sample_number",
                "operator_name": "Operator",
                "metadata_json": {"field_sources": {"reference": "position_cell"}},
            },
            candidates=[
                {
                    "field_name": "reference",
                    "raw_value": "REF-NEW",
                    "normalized_value": "REF-NEW",
                    "source_type": "header",
                    "rule_id": "new_candidate",
                    "confidence": 0.99,
                    "selected": True,
                }
            ],
            warnings=[
                {
                    "code": "new_warning",
                    "field_name": "reference",
                    "severity": "warning",
                    "message": "New warning.",
                }
            ],
            measurements=[
                {
                    "page_number": 1,
                    "row_order": 1,
                    "header": "Feature 2",
                    "section_name": "Feature 2",
                    "feature_label": "Feature 2",
                    "characteristic_name": "LOC",
                    "characteristic_family": "LOC",
                    "description": "Feature 2",
                    "ax": "Y",
                    "nominal": 20.0,
                    "tol_plus": 0.2,
                    "tol_minus": -0.2,
                    "meas": 20.1,
                    "dev": 0.1,
                    "outtol": 0.0,
                }
            ],
            metadata_version="report_metadata_v1",
            page_count=1,
            measurement_count=1,
            metadata_confidence=0.99,
            identity_hash="identity-new",
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("Expected parsed-report replacement to fail")

    with closing(sqlite3.connect(db_path)) as conn, conn:
        parsed_row = conn.execute(
            "SELECT parse_status, parser_version, metadata_confidence, identity_hash FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()
        metadata_row = conn.execute(
            "SELECT reference, revision FROM report_metadata WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        measurement_rows = conn.execute(
            "SELECT row_order, header, ax, meas FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchall()
        candidate_count = conn.execute(
            "SELECT COUNT(*) FROM report_metadata_candidates WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]
        warning_count = conn.execute(
            "SELECT COUNT(*) FROM report_metadata_warnings WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]

    assert parsed_row == ("parsed", "1.0", 1.0, _identity_hash())
    assert metadata_row == ("REF-1", "A")
    assert measurement_rows == [(1, "Feature 1", "X", 10.0)]
    assert candidate_count == 0
    assert warning_count == 0


def test_persist_parsed_report_derives_measurement_summary_from_normalized_rows(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()

    report_id = _persist_measurement_payload(
        tmp_path,
        repository,
        file_name="derived_summary.pdf",
        measurements=(
            {"row_order": 1, "header": "Feature 1", "ax": "X", "outtol": 0.0},
            {"row_order": 2, "header": "Feature 2", "ax": "Y", "outtol": 0.25},
        ),
        measurement_count=999,
        has_nok=False,
        nok_count=0,
    )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        report_summary = conn.execute(
            "SELECT measurement_count, has_nok, nok_count FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()
        measurement_statuses = conn.execute(
            "SELECT is_nok, status_code FROM report_measurements WHERE report_id = ? ORDER BY row_order",
            (report_id,),
        ).fetchall()

    assert report_summary == (2, 1, 1)
    assert measurement_statuses == [(0, "ok"), (1, "nok")]


def test_replace_measurements_to_empty_resets_report_summary(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_measurement_payload(
        tmp_path,
        repository,
        file_name="replace_empty.pdf",
        measurements=({"row_order": 1, "header": "Feature", "ax": "X", "outtol": 0.2},),
    )

    repository.replace_measurements(report_id, ())

    with closing(sqlite3.connect(db_path)) as conn, conn:
        report_summary = conn.execute(
            "SELECT measurement_count, has_nok, nok_count FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()
        measurement_count = conn.execute(
            "SELECT COUNT(*) FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]

    assert report_summary == (0, 0, 0)
    assert measurement_count == 0


def test_replace_measurements_rejects_missing_report_even_when_replacement_is_empty(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()

    try:
        repository.replace_measurements(999, ())
    except ValueError as exc:
        assert str(exc) == "Report 999 does not exist"
    else:
        raise AssertionError("Expected an unknown report replacement to fail")


def test_replace_measurements_normalizes_nok_transitions(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_measurement_payload(
        tmp_path,
        repository,
        file_name="replace_nok.pdf",
        measurements=({"row_order": 1, "header": "Feature", "ax": "X", "outtol": 0.0},),
    )

    repository.replace_measurements(
        report_id,
        ({"row_order": 1, "header": "Feature", "ax": "X", "outtol": 0.3},),
    )
    with closing(sqlite3.connect(db_path)) as conn, conn:
        nok_summary = conn.execute(
            "SELECT measurement_count, has_nok, nok_count FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()

    repository.replace_measurements(
        report_id,
        (
            {
                "row_order": 1,
                "header": "Feature",
                "ax": "X",
                "outtol": 0.3,
                "is_nok": True,
                "status_code": "ok",
            },
        ),
    )
    with closing(sqlite3.connect(db_path)) as conn, conn:
        ok_summary = conn.execute(
            "SELECT measurement_count, has_nok, nok_count FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()
        status = conn.execute(
            "SELECT is_nok, status_code FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchone()

    assert nok_summary == (1, 1, 1)
    assert ok_summary == (1, 0, 0)
    assert status == (0, "ok")


def test_replace_measurements_rolls_back_rows_and_summary_together(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_measurement_payload(
        tmp_path,
        repository,
        file_name="replace_rollback.pdf",
        measurements=({"row_order": 1, "header": "Original", "ax": "X", "outtol": 0.0},),
    )

    class FailingSummaryRepository(ReportRepository):
        def _refresh_measurement_summary(self, cursor, report_id, *, now=None):
            super()._refresh_measurement_summary(cursor, report_id, now=now)
            raise RuntimeError("synthetic summary failure")

    try:
        FailingSummaryRepository(db_path).replace_measurements(
            report_id,
            ({"row_order": 1, "header": "Replacement", "ax": "Y", "outtol": 0.5},),
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("Expected measurement summary refresh to fail")

    with closing(sqlite3.connect(db_path)) as conn, conn:
        measurement = conn.execute(
            "SELECT header, ax, outtol, is_nok, status_code FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        report_summary = conn.execute(
            "SELECT measurement_count, has_nok, nok_count FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()

    assert measurement == ("Original", "X", 0.0, 0, "ok")
    assert report_summary == (1, 0, 0)


def test_update_measurement_fields_keeps_status_aggregate_and_raw_json_coherent(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_basic_report(tmp_path, repository, file_name="measurement.pdf")

    with closing(sqlite3.connect(db_path)) as conn, conn:
        measurement_id = conn.execute(
            "SELECT id FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]

    repository.update_measurement_fields(
        measurement_id,
        {"header": "Feature 2", "outtol": 0.25},
        source="manual",
    )

    with closing(sqlite3.connect(db_path)) as conn, conn:
        measurement_row = conn.execute(
            """
            SELECT header, section_name, feature_label, description, outtol, is_nok, status_code, raw_measurement_json
            FROM report_measurements
            WHERE id = ?
            """,
            (measurement_id,),
        ).fetchone()
        report_row = conn.execute(
            "SELECT measurement_count, has_nok, nok_count FROM parsed_reports WHERE id = ?",
            (report_id,),
        ).fetchone()

    raw_json = json.loads(measurement_row[7])
    assert measurement_row[:7] == ("Feature 2", "Feature 2", "Feature 2", "Feature 2", 0.25, 1, "nok")
    assert raw_json["header"] == "Feature 2"
    assert raw_json["manual_overrides"]["outtol"]["source"] == "manual"
    assert report_row == (1, 1, 1)


def test_measurement_export_view_exposes_measurement_id(tmp_path):
    db_path = str(tmp_path / "reports.db")
    repository = ReportRepository(db_path)
    repository.ensure_schema()
    report_id = _persist_basic_report(tmp_path, repository, file_name="view_measurement.pdf")

    with closing(sqlite3.connect(db_path)) as conn, conn:
        measurement_id = conn.execute(
            "SELECT id FROM report_measurements WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]
        export_measurement_id = conn.execute(
            "SELECT measurement_id FROM vw_measurement_export WHERE report_id = ?",
            (report_id,),
        ).fetchone()[0]

    assert export_measurement_id == measurement_id


def test_edit_service_rolls_back_earlier_records_when_later_record_fails(tmp_path):
    import pytest
    from metroliza.reports.report_edit_service import ReportEditService

    database = str(tmp_path / 'partial.db')
    repository = ReportRepository(database)
    repository.ensure_schema()
    report_id = _persist_basic_report(tmp_path, repository)
    with closing(sqlite3.connect(database)) as connection:
        measurement_id = connection.execute('SELECT id FROM report_measurements').fetchone()[0]
        original = connection.execute(
            'SELECT raw_measurement_json FROM report_measurements').fetchone()[0]
    with pytest.raises(ValueError, match='Measurement 999999 does not exist'):
        ReportEditService(database).apply_changes(
            storage_flavor='current', normalization_changes={},
            report_updates=((report_id, {'comment': 'committed first'}),),
            measurement_updates=((999999, {'header': 'missing'}),
                                 (measurement_id, {'header': 'never reached'})),
        )
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute('SELECT comment FROM report_metadata').fetchall() == [(None,)]
        assert connection.execute('SELECT raw_measurement_json FROM report_measurements').fetchall() == [(original,)]
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)


def test_literal_edit_service_transaction_commit_rollback_close_order(tmp_path, monkeypatch):
    import pytest
    from metroliza.reports import db
    from metroliza.reports.report_edit_service import ReportEditService

    database = str(tmp_path / 'chronology.db')
    repository = ReportRepository(database)
    repository.ensure_schema()
    report_id = _persist_basic_report(tmp_path, repository)
    events = []
    original_connect = db.connect_sqlite

    class Connection:
        def __init__(self, path):
            self.connection = original_connect(path)
            events.append('open')

        def cursor(self, **kwargs):
            return self.connection.cursor(**kwargs)

        def commit(self):
            events.append('commit')
            self.connection.commit()

        def rollback(self):
            events.append('rollback')
            self.connection.rollback()

        def close(self):
            events.append('close')
            self.connection.close()

    monkeypatch.setattr(db, 'connect_sqlite', Connection)
    with pytest.raises(ValueError, match='Measurement 999999 does not exist'):
        ReportEditService(database).apply_changes(
            storage_flavor='current', normalization_changes={'reference': (('REF-2', 'REF-1'),)},
            report_updates=((report_id, {'comment': 'first'}), (report_id, {'comment': 'second'})),
            measurement_updates=((999999, {'header': 'missing'}),),
        )
    assert events == ['open', 'rollback', 'close']
