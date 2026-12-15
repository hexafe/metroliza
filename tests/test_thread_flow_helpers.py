import logging
import json
import os
import sqlite3
import tempfile
import threading
import types
import unittest
import warnings

import pytest
from contextlib import closing
from pathlib import Path
from unittest import mock

from metroliza.charts.chart_renderer import MatplotlibChartRenderer
from metroliza.exporting.export_data_thread import (
    ExportDataThread,
    classify_normality_status,
    build_summary_image_anchor_plan,
    build_export_dataframe,
    execute_export_query,
    run_export_steps,
)
from metroliza.exporting.export_backends import ExcelExportBackend, HtmlDashboardExportBackend
from metroliza.exporting.export_google_result_utils import (
    build_google_conversion_metadata,
    build_google_fallback_metadata,
    build_google_stage_message,
)
from metroliza.exporting.export_logging_service import (
    build_export_context,
    log_export_stage,
    log_google_issue,
)
from metroliza.exporting.google_drive_export import GoogleDriveConversionResult
from metroliza.parsing.cmm_report_parser import CMMReportParser, EmptyCMMReportError
from metroliza.parsing.base_report_parser import BaseReportParser


from metroliza.parsing.parse_reports_thread import (
    build_report_fingerprints_from_rows,
    build_source_file_fingerprint,
    enrich_report_metadata,
    merge_enriched_metadata_for_persistence,
    parse_new_reports,
)
from metroliza.parsing.parser_plugin_contracts import (
    BaseReportParserPlugin,
    MeasurementBlockV2,
    MeasurementV2,
    ParseMetaV2,
    ParseResultV2,
    PluginManifest,
    ProbeResult,
    ReportInfoV2,
)
from metroliza.shared.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.reports.report_repository import ReportImportDisposition
from metroliza.shared.parse_contracts import ParseRequest
import metroliza.parsing.parse_reports_thread as parse_thread_module
from metroliza.parsing import report_batch


_STANDALONE_PLUGIN_ID = "standalone_atomic_test"


def _synthetic_parse_result(source_path, *, reference="STANDALONE-1"):
    source_path = Path(source_path)
    return ParseResultV2(
        meta=ParseMetaV2(
            source_file=source_path.name,
            source_format="pdf",
            plugin_id=_STANDALONE_PLUGIN_ID,
            plugin_version="1.0.0",
            template_id="standalone-test",
            parse_timestamp="2026-09-04T00:00:00Z",
            locale_detected=None,
            confidence=100,
        ),
        report=ReportInfoV2(
            reference=reference,
            report_date="2026-09-04",
            sample_number="1",
            file_name=source_path.name,
            file_path=str(source_path.parent),
        ),
        blocks=(
            MeasurementBlockV2(
                header_raw=("Feature",),
                header_normalized="Feature",
                dimensions=(
                    MeasurementV2(
                        axis_code="X",
                        nominal=1.0,
                        tol_plus=0.1,
                        tol_minus=-0.1,
                        bonus=0.0,
                        measured=1.0,
                        deviation=0.0,
                        out_of_tolerance=0.0,
                    ),
                ),
                block_index=0,
            ),
        ),
    )


def _standalone_plugin_class(
    evidence,
    *,
    result_factory=_synthetic_parse_result,
    parse_started=None,
    allow_parse_completion=None,
):
    class StandaloneStablePlugin(BaseReportParserPlugin):
        manifest = PluginManifest(
            plugin_id=_STANDALONE_PLUGIN_ID,
            display_name="Standalone atomic test parser",
            version="1.0.0",
            supported_formats=("pdf",),
            priority=1000,
        )

        def __init__(self, file_path, database, connection=None):
            self.source_path = str(file_path)
            self.database = str(database)
            self.connection = connection
            self.stage_timings_s = {}
            self.parse_backend_used = "synthetic_standalone"

        @classmethod
        def probe(cls, _input_ref, _context):
            return ProbeResult(
                plugin_id=cls.manifest.plugin_id,
                can_parse=True,
                confidence=100,
                semantic_row_count=1,
            )

        def parse_to_v2(self):
            evidence["parse_threads"].append(threading.get_ident())
            evidence["database_exists_during_parse"].append(
                Path(self.database).exists()
            )
            if parse_started is not None:
                parse_started.set()
            if allow_parse_completion is not None:
                if not allow_parse_completion.wait(timeout=10):
                    raise TimeoutError("test did not release standalone parser")
            return result_factory(self.source_path)

        @staticmethod
        def to_legacy_blocks(_parse_result_v2):
            evidence["legacy_calls"].append("to_legacy_blocks")
            raise AssertionError("legacy conversion must not be called")

        def open_database_and_check_filename(self):
            evidence["legacy_calls"].append("open_database_and_check_filename")
            raise AssertionError("legacy persistence must not be called")

        def to_sqlite(self):
            evidence["legacy_calls"].append("to_sqlite")
            raise AssertionError("legacy persistence must not be called")

        def persist_prepared_report(self):
            evidence["legacy_calls"].append("persist_prepared_report")
            raise AssertionError("legacy persistence must not be called")

    return StandaloneStablePlugin


def _standalone_evidence():
    return {
        "parse_threads": [],
        "database_exists_during_parse": [],
        "legacy_calls": [],
    }


def _database_contents(database):
    if not Path(database).exists():
        return {}
    with closing(sqlite3.connect(database)) as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            table: connection.execute(
                f'SELECT * FROM "{table}" ORDER BY rowid'
            ).fetchall()
            for table in tables
        }


def _configured_import_thread(report, database):
    from metroliza.parsing.preflight import ImportPlan, ParsePreflightService

    request = ParseRequest(source_directory=str(report), db_file=str(database))
    review = ParsePreflightService().scan_source(
        source_path=report, database_path=database,
        metadata_parsing_mode=request.metadata_parsing_mode,
    )
    thread = parse_thread_module.ParseReportsThread(
        ImportPlan.all_atomic_candidates(request, review)
    )
    return thread


def _bind_test_parser(parser, report, database, **kwargs):
    """Keep real resolver/source approval while substituting only the persistence seam."""
    resolved = parse_thread_module.report_parser_factory.get_parser(report, database, **kwargs)
    parser.source_inspection_context = resolved.source_inspection_context
    parser.parser_resolution_evidence = resolved.parser_resolution_evidence
    return parser


class TestParseHelpers(unittest.TestCase):
    def test_build_report_fingerprints_stops_on_cancel(self):
        rows = [
            ('sha-one',),
            ('sha-two',),
        ]
        calls = {'count': 0}

        def should_cancel():
            calls['count'] += 1
            return calls['count'] > 1

        fingerprints = build_report_fingerprints_from_rows(rows, should_cancel=should_cancel)
        self.assertEqual(len(fingerprints), 1)


    def test_build_report_fingerprints_uses_source_hashes(self):
        rows = [
            ('sha-one',),
            {'sha256': 'sha-two'},
        ]

        fingerprints = build_report_fingerprints_from_rows(rows)

        self.assertEqual(fingerprints, {'sha256:sha-one', 'sha256:sha-two'})


    def test_get_list_of_reports_supports_zip_source(self):
        import zipfile

        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = os.path.join(tmpdir, 'reports.zip')
            with zipfile.ZipFile(zip_path, 'w') as archive:
                archive.writestr('nested/one.pdf', b'pdf content')
                archive.writestr('nested/skip.txt', b'not a pdf')

            thread = ParseReportsThread(ParseRequest(source_directory=zip_path, db_file='test.db'))
            reports = thread.get_list_of_reports()

            self.assertEqual(len(reports), 1)
            self.assertTrue(str(reports[0]).lower().endswith('one.pdf'))

            # Explicit cleanup here because this test does not call run().
            thread._extracted_archive_dir.cleanup()
            thread._extracted_archive_dir = None


    def test_get_list_of_reports_supports_tar_source(self):
        import tarfile

        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            tar_path = os.path.join(tmpdir, 'reports.tar')
            pdf_path = os.path.join(tmpdir, 'one.pdf')
            txt_path = os.path.join(tmpdir, 'skip.txt')
            with open(pdf_path, 'wb') as pdf_file:
                pdf_file.write(b'pdf content')
            with open(txt_path, 'wb') as txt_file:
                txt_file.write(b'not a pdf')

            with tarfile.open(tar_path, 'w') as archive:
                archive.add(pdf_path, arcname='nested/one.pdf')
                archive.add(txt_path, arcname='nested/skip.txt')

            thread = ParseReportsThread(ParseRequest(source_directory=tar_path, db_file='test.db'))
            reports = thread.get_list_of_reports()

            self.assertEqual(len(reports), 1)
            self.assertTrue(str(reports[0]).lower().endswith('one.pdf'))

            thread._extracted_archive_dir.cleanup()
            thread._extracted_archive_dir = None

    def test_get_list_of_reports_supports_registered_csv_and_excel_formats(self):
        from metroliza.parsing.parser_plugin_contracts import PluginManifest
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest
        import metroliza.parsing.parse_reports_thread as parse_thread_module

        factory = parse_thread_module.report_parser_factory
        original_get_registry_snapshot = factory.get_registry_snapshot
        manifest = PluginManifest(
            plugin_id="csv_excel_test",
            display_name="CSV Excel Test",
            version="0.1.0",
            supported_formats=("csv", "excel"),
        )
        try:
            factory.get_registry_snapshot = lambda: types.SimpleNamespace(
                registrations=(types.SimpleNamespace(manifest=manifest),),
            )
            with tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                for name, contents in (
                    ("one.pdf", b"pdf content"),
                    ("two.csv", b"csv content"),
                    ("three.xlsx", b"xlsx content"),
                    ("four.xls", b"xls content"),
                    ("skip.txt", b"text content"),
                    ("empty.csv", b""),
                ):
                    (root / name).write_bytes(contents)

                thread = ParseReportsThread(ParseRequest(source_directory=tmpdir, db_file="test.db"))
                reports = thread.get_list_of_reports()

            self.assertEqual(
                {Path(report).name for report in reports},
                {"one.pdf", "two.csv", "three.xlsx", "four.xls"},
            )
        finally:
            factory.get_registry_snapshot = original_get_registry_snapshot



    def test_get_report_fingerprints_loads_source_hashes(self):
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest
        import metroliza.parsing.parse_reports_thread as parse_thread_module

        thread = ParseReportsThread(ParseRequest(source_directory='.', db_file='test.db'))

        original_execute = parse_thread_module.execute_with_retry
        calls = []

        def _fake_execute(_db, query, params=None, **_kwargs):
            params = params or ()
            calls.append((query, params))
            if "sqlite_master" in query:
                return [(1,)]
            if "FROM source_files sf" in query:
                return [('sha-one',), ('sha-two',)]
            raise AssertionError(f"Unexpected query: {query}")

        parse_thread_module.execute_with_retry = _fake_execute
        try:
            fingerprints = thread.get_report_fingerprints_in_database()
        finally:
            parse_thread_module.execute_with_retry = original_execute

        self.assertEqual(fingerprints, {'sha256:sha-one', 'sha256:sha-two'})

        self.assertTrue(any('sqlite_master' in query for query, _ in calls))
        self.assertTrue(any('FROM source_files sf' in query for query, _ in calls))


    def test_get_report_fingerprints_excludes_stale_cmm_metadata_versions(self):
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest
        from metroliza.reports.report_schema import ensure_report_schema, upsert_report_parse_state

        def _insert_report(conn, *, sha256, parser_id, parser_version, metadata_json):
            conn.execute(
                """
                INSERT INTO source_files (sha256, source_format, discovered_at, is_active)
                VALUES (?, 'pdf', '2026-04-21T00:00:00Z', 1)
                """,
                (sha256,),
            )
            source_file_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO parsed_reports (
                    source_file_id, parser_id, parser_version, template_family, parse_status,
                    measurement_count, has_nok, nok_count, created_at, updated_at
                )
                VALUES (?, ?, ?, 'cmm_pdf_header_box', 'parsed', 0, 0, 0,
                        '2026-04-21T00:00:00Z', '2026-04-21T00:00:00Z')
                """,
                (source_file_id, parser_id, parser_version),
            )
            report_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO report_metadata (report_id, metadata_version, metadata_json)
                VALUES (?, 'report_metadata_v1', ?)
                """,
                (report_id, metadata_json),
            )
            upsert_report_parse_state(conn, report_id, metadata_json)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'reports.sqlite')
            ensure_report_schema(db_path)
            with closing(sqlite3.connect(db_path)) as conn, conn:
                _insert_report(
                    conn,
                    sha256='sha-current',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.1.0',
                    metadata_json='{"header_extraction_mode": "ocr"}',
                )
                _insert_report(
                    conn,
                    sha256='sha-old-parser',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.0.0',
                    metadata_json='{"field_sources": {"reference": "filename_candidate"}}',
                )
                _insert_report(
                    conn,
                    sha256='sha-current-ocr-error',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.1.0',
                    metadata_json='{"header_extraction_mode": "none", "header_ocr_error": "missing"}',
                )
                _insert_report(
                    conn,
                    sha256='sha-current-no-ocr-items',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.1.0',
                    metadata_json='{"header_extraction_mode": "none"}',
                )
                _insert_report(
                    conn,
                    sha256='sha-current-filename-source',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.1.0',
                    metadata_json='{"field_sources": {"reference": "filename_candidate"}, "header_extraction_mode": "ocr"}',
                )

            thread = ParseReportsThread(ParseRequest(source_directory='.', db_file=db_path))

            fingerprints = thread.get_report_fingerprints_in_database()

        self.assertEqual(fingerprints, {'sha256:sha-current'})


    def test_get_report_fingerprints_light_mode_accepts_current_light_metadata(self):
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest
        from metroliza.reports.report_schema import ensure_report_schema, upsert_report_parse_state

        def _insert_report(conn, *, sha256, parser_id, parser_version, metadata_json):
            conn.execute(
                """
                INSERT INTO source_files (sha256, source_format, discovered_at, is_active)
                VALUES (?, 'pdf', '2026-04-21T00:00:00Z', 1)
                """,
                (sha256,),
            )
            source_file_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO parsed_reports (
                    source_file_id, parser_id, parser_version, template_family, parse_status,
                    measurement_count, has_nok, nok_count, created_at, updated_at
                )
                VALUES (?, ?, ?, 'cmm_pdf_header_box', 'parsed', 0, 0, 0,
                        '2026-04-21T00:00:00Z', '2026-04-21T00:00:00Z')
                """,
                (source_file_id, parser_id, parser_version),
            )
            report_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO report_metadata (report_id, metadata_version, metadata_json)
                VALUES (?, 'report_metadata_v1', ?)
                """,
                (report_id, metadata_json),
            )
            upsert_report_parse_state(conn, report_id, metadata_json)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'reports.sqlite')
            ensure_report_schema(db_path)
            with closing(sqlite3.connect(db_path)) as conn, conn:
                _insert_report(
                    conn,
                    sha256='sha-current-light',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.1.0',
                    metadata_json='{"metadata_parsing_mode": "light", "header_extraction_mode": "none"}',
                )
                _insert_report(
                    conn,
                    sha256='sha-current-filename-source',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.1.0',
                    metadata_json='{"field_sources": {"reference": "filename_candidate"}, "header_extraction_mode": "none"}',
                )
                _insert_report(
                    conn,
                    sha256='sha-old-same-parser',
                    parser_id='cmm_pdf_header_box',
                    parser_version='1.0.0',
                    metadata_json='{"metadata_parsing_mode": "light"}',
                )
                _insert_report(
                    conn,
                    sha256='sha-other-parser',
                    parser_id='other_parser',
                    parser_version='1.0.0',
                    metadata_json='{}',
                )

            thread = ParseReportsThread(
                ParseRequest(source_directory='.', db_file=db_path, metadata_parsing_mode='light')
            )

            fingerprints = thread.get_report_fingerprints_in_database()

        self.assertEqual(
            fingerprints,
            {
                'sha256:sha-current-light',
                'sha256:sha-current-filename-source',
                'sha256:sha-other-parser',
            },
        )


    def test_get_report_fingerprints_stops_loading_batches_on_cancel(self):
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest
        import metroliza.parsing.parse_reports_thread as parse_thread_module

        thread = ParseReportsThread(ParseRequest(source_directory='.', db_file='test.db'))
        thread.LOOKUP_BATCH_SIZE = 1

        original_execute = parse_thread_module.execute_with_retry
        query_calls = {'source_hash_queries': 0}

        def _fake_execute(_db, query, params=None, **_kwargs):
            if 'sqlite_master' in query:
                return [(1,)]
            if 'FROM source_files sf' in query:
                query_calls['source_hash_queries'] += 1
                thread.parsing_canceled = True
                return [('sha-one',)]
            return []

        parse_thread_module.execute_with_retry = _fake_execute
        try:
            fingerprints = thread.get_report_fingerprints_in_database()
        finally:
            parse_thread_module.execute_with_retry = original_execute

        self.assertEqual(query_calls['source_hash_queries'], 1)
        self.assertEqual(len(fingerprints), 0)

    def test_parse_new_reports_skips_existing_and_honors_cancel(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.pdf_reference = 'R'
                self.pdf_file_path = '/tmp'
                self.pdf_file_name = str(report)
                self.pdf_date = '2024-01-01'
                self.pdf_sample_number = '1'

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('a.pdf', 'b.pdf', 'c.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted = []
            existing = set()

            def should_cancel():
                return len(persisted) >= 2

            progress_updates = []

            result = parse_new_reports(
                reports,
                existing,
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted.append(os.path.basename(parser.FILE_PATH)),
                should_cancel=should_cancel,
                on_progress=lambda parsed, total: progress_updates.append((parsed, total)),
            )

            self.assertEqual(result.total_files, 3)
            self.assertEqual(result.parsed_files, 2)
            self.assertEqual(persisted, ['a.pdf', 'b.pdf'])
            self.assertEqual(progress_updates, [(1, 3), (2, 3)])

    def test_typed_import_outcomes_propagate_in_sequential_and_two_stage_paths(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ("imported.pdf", "duplicate.pdf"):
                path = os.path.join(tmpdir, name)
                with open(path, "wb") as report_file:
                    report_file.write(name.encode("utf-8"))
                reports.append(path)

            for two_stage in (False, True):
                with self.subTest(two_stage=two_stage):
                    persisted = []

                    def persist_report(parser):
                        name = os.path.basename(parser.FILE_PATH)
                        persisted.append(name)
                        if name == "imported.pdf":
                            return ReportImportDisposition.IMPORTED
                        return ReportImportDisposition.ALREADY_PRESENT

                    result = parse_new_reports(
                        reports,
                        {build_source_file_fingerprint(path) for path in reports},
                        parser_factory=DummyParser,
                        persist_report=persist_report,
                        enable_two_stage_pipeline=two_stage,
                        worker_count=2,
                        require_typed_persistence_outcome=True,
                    )

                    self.assertEqual(result.parsed_files, 2)
                    self.assertEqual(result.imported_files, 1)
                    self.assertEqual(result.already_present_files, 1)
                    self.assertEqual(
                        result.parsed_files,
                        result.imported_files + result.already_present_files,
                    )
                    self.assertCountEqual(persisted, ["imported.pdf", "duplicate.pdf"])

    def test_typed_import_rejects_untyped_persistence_success(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)

        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, "untyped.pdf")
            with open(report, "wb") as report_file:
                report_file.write(b"untyped")

            result = parse_new_reports(
                [report],
                set(),
                parser_factory=DummyParser,
                persist_report=lambda _parser: None,
                require_typed_persistence_outcome=True,
                log_file_failures=False,
            )

        self.assertEqual(result.parsed_files, 0)
        self.assertEqual(result.imported_files, 0)
        self.assertEqual(result.already_present_files, 0)
        self.assertEqual(result.failed_files, 1)

    def test_standalone_stable_plugin_imports_through_atomic_v2_fallback(self):
        evidence = _standalone_evidence()
        plugin = _standalone_plugin_class(evidence)
        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "standalone.pdf"
            report.write_bytes(b"synthetic standalone plugin report")
            database = Path(tmpdir) / "reports.sqlite3"
            report_parser_factory = parse_thread_module.report_parser_factory
            report_parser_factory.register_parser(plugin)
            try:
                thread = _configured_import_thread(report, database)
                real_import = (
                    parse_thread_module.import_parse_result_v2_payload_if_absent
                )
                with mock.patch.object(
                    parse_thread_module,
                    "import_parse_result_v2_payload_if_absent",
                    wraps=real_import,
                ) as atomic_import:
                    thread.run()
            finally:
                report_parser_factory._unregister_parser(_STANDALONE_PLUGIN_ID)

            self.assertEqual(thread.last_parse_result.imported_files, 1)
            self.assertEqual(thread.last_parse_result.already_present_files, 0)
            self.assertEqual(thread.last_parse_result.parsed_files, 1)
            self.assertEqual(thread.last_parse_result.failed_files, 0)
            self.assertEqual(
                thread.last_parse_result.parsed_files,
                thread.last_parse_result.imported_files
                + thread.last_parse_result.already_present_files,
            )
            self.assertEqual(len(evidence["parse_threads"]), 1)
            self.assertEqual(evidence["legacy_calls"], [])
            self.assertEqual(len(_database_contents(database)["parsed_reports"]), 1)
            atomic_import.assert_called_once()
            import_call = atomic_import.call_args.kwargs
            self.assertEqual(import_call["source_path"], str(report))
            self.assertEqual(import_call["database"], str(database))
            self.assertEqual(import_call["source_inspection"].source_path, str(report))
            self.assertEqual(
                import_call["import_policy"].metadata_parsing_mode,
                thread.metadata_parsing_mode,
            )

    def test_standalone_stable_plugin_duplicate_preserves_original_graph(self):
        evidence = _standalone_evidence()
        plugin = _standalone_plugin_class(evidence)
        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "standalone.pdf"
            report.write_bytes(b"synthetic standalone plugin report")
            database = Path(tmpdir) / "reports.sqlite3"
            report_parser_factory = parse_thread_module.report_parser_factory
            report_parser_factory.register_parser(plugin)
            try:
                first_thread = _configured_import_thread(report, database)
                first_thread.run()
                original_graph = _database_contents(database)

                duplicate_thread = _configured_import_thread(report, database)
                duplicate_thread.run()
            finally:
                report_parser_factory._unregister_parser(_STANDALONE_PLUGIN_ID)

            result = duplicate_thread.last_parse_result
            self.assertEqual(result.imported_files, 0)
            self.assertEqual(result.already_present_files, 1)
            self.assertEqual(result.parsed_files, 1)
            self.assertEqual(
                result.parsed_files,
                result.imported_files + result.already_present_files,
            )
            self.assertEqual(_database_contents(database), original_graph)
            self.assertEqual(len(evidence["parse_threads"]), 2)
            self.assertEqual(evidence["legacy_calls"], [])

    def test_standalone_stable_plugin_two_stage_prepares_once_then_persists_on_owner(self):
        evidence = _standalone_evidence()
        parse_started = threading.Event()
        allow_parse_completion = threading.Event()
        plugin = _standalone_plugin_class(
            evidence,
            parse_started=parse_started,
            allow_parse_completion=allow_parse_completion,
        )
        owner_threads = []
        persistence_threads = []

        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "standalone.pdf"
            report.write_bytes(b"synthetic standalone plugin report")
            database = Path(tmpdir) / "reports.sqlite3"
            report_parser_factory = parse_thread_module.report_parser_factory
            real_import = parse_thread_module.import_parse_result_v2_payload_if_absent

            def tracking_import(*args, **kwargs):
                persistence_threads.append(threading.get_ident())
                return real_import(*args, **kwargs)

            def run_on_owner_thread():
                owner_threads.append(threading.get_ident())
                thread.run()

            report_parser_factory.register_parser(plugin)
            try:
                thread = _configured_import_thread(report, database)
                with mock.patch.dict(
                    os.environ,
                    {"METROLIZA_PARSE_TWO_STAGE_PIPELINE": "1"},
                ), mock.patch.object(
                    parse_thread_module,
                    "import_parse_result_v2_payload_if_absent",
                    side_effect=tracking_import,
                ):
                    owner = threading.Thread(target=run_on_owner_thread)
                    owner.start()
                    self.assertTrue(parse_started.wait(timeout=10))
                    self.assertFalse(database.exists())
                    allow_parse_completion.set()
                    owner.join(timeout=10)
                    self.assertFalse(owner.is_alive())
            finally:
                allow_parse_completion.set()
                report_parser_factory._unregister_parser(_STANDALONE_PLUGIN_ID)

            result = thread.last_parse_result
            self.assertEqual(result.imported_files, 1)
            self.assertEqual(result.already_present_files, 0)
            self.assertEqual(result.parsed_files, 1)
            self.assertEqual(len(evidence["parse_threads"]), 1)
            self.assertNotEqual(evidence["parse_threads"], owner_threads)
            self.assertEqual(persistence_threads, owner_threads)
            self.assertEqual(evidence["database_exists_during_parse"], [False])
            self.assertEqual(evidence["legacy_calls"], [])

    def test_standalone_stable_plugin_rejects_invalid_v2_without_database(self):
        evidence = _standalone_evidence()
        plugin = _standalone_plugin_class(
            evidence,
            result_factory=lambda _source_path: object(),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "standalone.pdf"
            report.write_bytes(b"synthetic malformed plugin report")
            database = Path(tmpdir) / "reports.sqlite3"
            report_parser_factory = parse_thread_module.report_parser_factory
            report_parser_factory.register_parser(plugin)
            try:
                thread = _configured_import_thread(report, database)
                with mock.patch.object(
                    parse_thread_module,
                    "_log_parse_file_failure",
                ) as log_failure:
                    thread.run()
            finally:
                report_parser_factory._unregister_parser(_STANDALONE_PLUGIN_ID)

            result = thread.last_parse_result
            self.assertEqual(result.failed_files, 1)
            self.assertEqual(result.parsed_files, 0)
            self.assertEqual(result.imported_files, 0)
            self.assertEqual(result.already_present_files, 0)
            self.assertFalse(database.exists())
            self.assertEqual(evidence["legacy_calls"], [])
            failure = log_failure.call_args.args[2]
            self.assertIsInstance(failure, TypeError)
            self.assertEqual(
                str(failure),
                "Standalone stable parser plugin parse_to_v2() must return "
                "ParseResultV2, got object",
            )

    def test_standalone_stable_plugin_source_drift_preserves_existing_graph(self):
        evidence = _standalone_evidence()
        plugin = _standalone_plugin_class(evidence)
        report_parser_factory = parse_thread_module.report_parser_factory

        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "standalone.pdf"
            report.write_bytes(b"synthetic standalone plugin report")
            database = Path(tmpdir) / "reports.sqlite3"
            report_parser_factory.register_parser(plugin)
            try:
                initial_thread = _configured_import_thread(report, database)
                initial_thread.run()
                original_graph = _database_contents(database)

                parse_started = threading.Event()
                allow_parse_completion = threading.Event()
                drift_plugin = _standalone_plugin_class(
                    evidence,
                    parse_started=parse_started,
                    allow_parse_completion=allow_parse_completion,
                )
                report_parser_factory.register_parser(drift_plugin, replace=True)
                drift_thread = _configured_import_thread(report, database)

                with mock.patch.object(
                    parse_thread_module,
                    "_log_parse_file_failure",
                ) as log_failure, mock.patch.dict(
                    os.environ,
                    {"METROLIZA_PARSE_TWO_STAGE_PIPELINE": "1"},
                ):
                    owner = threading.Thread(target=drift_thread.run)
                    owner.start()
                    self.assertTrue(parse_started.wait(timeout=10))
                    report.write_bytes(b"changed after parser inspection")
                    allow_parse_completion.set()
                    owner.join(timeout=10)
                    self.assertFalse(owner.is_alive())
            finally:
                report_parser_factory._unregister_parser(_STANDALONE_PLUGIN_ID)

            result = drift_thread.last_parse_result
            self.assertEqual(result.failed_files, 0)
            self.assertEqual(result.preflight_changed_files, 1)
            self.assertEqual(result.parsed_files, 0)
            self.assertEqual(result.imported_files, 0)
            self.assertEqual(result.already_present_files, 0)
            self.assertEqual(_database_contents(database), original_graph)
            self.assertEqual(evidence["legacy_calls"], [])
            log_failure.assert_not_called()

    def test_preflight_destination_duplicate_reaches_atomic_import_filter(self):
        import shutil

        from metroliza.parsing.preflight import ParsePreflightService, ParsePreflightStatus
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.reports.report_repository import ReportRepository
        from metroliza.shared.parse_contracts import ParseRequest

        fixture = Path(__file__).parent / "fixtures" / "pdf" / "cmm_smoke_fixture.pdf"
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            report = root / "incomplete.pdf"
            database = root / "reports.sqlite"
            shutil.copyfile(fixture, report)
            repository = ReportRepository(str(database))
            repository.replace_existing_report(
                source_path=report,
                parser_id="cmm_pdf_header_box",
                parser_version="1.1.0",
                template_family="synthetic",
                parse_status="failed",
                metadata={"metadata_json": {}},
                candidates=(),
                warnings=(),
                measurements=(),
                metadata_version="synthetic-v1",
            )
            preflight = ParsePreflightService().scan_source(
                source_path=report,
                database_path=database,
                metadata_parsing_mode="light",
            )
            self.assertIs(preflight.files[0].status, ParsePreflightStatus.DUPLICATE)
            self.assertNotIn(
                "duplicate_in_selected_source",
                preflight.files[0].reason_codes,
            )
            thread = ParseReportsThread(
                ParseRequest(
                    source_directory=str(report),
                    db_file=str(database),
                    metadata_parsing_mode="light",
                )
            )
            thread.preflight_result = preflight

            approved, changed_count = thread._filter_reports_for_preflight([report])

            self.assertEqual(approved, [report])
            self.assertEqual(changed_count, 0)

    def test_parse_thread_propagates_typed_outcomes_on_owner_thread(self):
        owner_thread = threading.get_ident()

        class DummyParser:
            def __init__(self, disposition):
                self.disposition = disposition
                self.stage_timings_s = {}
                self.persistence_backend_used = "synthetic"
                self.parse_backend_used = "synthetic"
                self.persistence_threads = []
                self.preparation_threads = []

            def prepare_for_two_stage_pipeline(self):
                self.preparation_threads.append(threading.get_ident())

            def import_report_if_absent(self):
                self.persistence_threads.append(threading.get_ident())
                return self.disposition

            def import_prepared_report_if_absent(self):
                return self.import_report_if_absent()

        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, "synthetic.pdf")
            with open(report, "wb") as report_file:
                report_file.write((Path(__file__).parent / "fixtures/pdf/cmm_smoke_fixture.pdf").read_bytes())

            for two_stage, disposition in (
                (False, ReportImportDisposition.IMPORTED),
                (True, ReportImportDisposition.ALREADY_PRESENT),
            ):
                with self.subTest(two_stage=two_stage, disposition=disposition):
                    database = os.path.join(tmpdir, f"{two_stage}.sqlite3")
                    parser = DummyParser(disposition)
                    thread = _configured_import_thread(report, database)
                    with mock.patch.object(
                        parse_thread_module,
                        "get_parser",
                        side_effect=lambda *args, **kwargs: _bind_test_parser(parser, *args, **kwargs),
                    ), mock.patch.dict(
                        os.environ,
                        {"METROLIZA_PARSE_TWO_STAGE_PIPELINE": "1" if two_stage else "0"},
                    ):
                        thread.run()

                    self.assertEqual(thread.last_parse_result.parsed_files, 1)
                    self.assertEqual(
                        thread.last_parse_result.imported_files,
                        int(disposition is ReportImportDisposition.IMPORTED),
                    )
                    self.assertEqual(
                        thread.last_parse_result.already_present_files,
                        int(disposition is ReportImportDisposition.ALREADY_PRESENT),
                    )
                    self.assertEqual(parser.persistence_threads, [owner_thread])
                    if two_stage:
                        self.assertEqual(len(parser.preparation_threads), 1)
                        self.assertNotEqual(parser.preparation_threads[0], owner_thread)

    def test_existing_base_and_cmm_typed_import_paths_bypass_standalone_adapter(self):
        owner_thread = threading.get_ident()

        class ExistingBaseParser(BaseReportParser):
            def open_report(self):
                return None

            def split_text_to_blocks(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "synthetic.pdf"
            report.write_bytes((Path(__file__).parent / "fixtures/pdf/cmm_smoke_fixture.pdf").read_bytes())
            database = Path(tmpdir) / "reports.sqlite3"
            parsers = (
                (
                    ExistingBaseParser(str(report), str(database)),
                    False,
                    ReportImportDisposition.IMPORTED,
                ),
                (
                    CMMReportParser(str(report), str(database)),
                    True,
                    ReportImportDisposition.ALREADY_PRESENT,
                ),
            )

            for parser, two_stage, disposition in parsers:
                with self.subTest(
                    parser=type(parser).__name__,
                    two_stage=two_stage,
                    disposition=disposition,
                ):
                    preparation_threads = []
                    persistence_threads = []
                    parser.stage_timings_s = {}
                    parser.prepare_for_two_stage_pipeline = lambda: (
                        preparation_threads.append(threading.get_ident())
                    )
                    parser.import_report_if_absent = lambda: (
                        persistence_threads.append(threading.get_ident()) or disposition
                    )
                    parser.import_prepared_report_if_absent = (
                        parser.import_report_if_absent
                    )
                    thread = _configured_import_thread(report, database)

                    with mock.patch.object(
                        parse_thread_module,
                        "get_parser",
                        side_effect=lambda *args, **kwargs: _bind_test_parser(parser, *args, **kwargs),
                    ), mock.patch.dict(
                        os.environ,
                        {"METROLIZA_PARSE_TWO_STAGE_PIPELINE": "1" if two_stage else "0"},
                    ), mock.patch.object(
                        parse_thread_module,
                        "_StablePluginAtomicImportAdapter",
                    ) as adapter:
                        thread.run()

                    adapter.assert_not_called()
                    result = thread.last_parse_result
                    self.assertEqual(
                        result.imported_files,
                        int(disposition is ReportImportDisposition.IMPORTED),
                    )
                    self.assertEqual(
                        result.already_present_files,
                        int(disposition is ReportImportDisposition.ALREADY_PRESENT),
                    )
                    self.assertEqual(result.parsed_files, 1)
                    self.assertEqual(
                        result.parsed_files,
                        result.imported_files + result.already_present_files,
                    )
                    self.assertEqual(persistence_threads, [owner_thread])
                    if two_stage:
                        self.assertEqual(len(preparation_threads), 1)
                        self.assertNotEqual(preparation_threads[0], owner_thread)

    def test_parse_thread_parser_failure_creates_no_database_artifact(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, "broken.pdf")
            database = os.path.join(tmpdir, "reports.sqlite3")
            with open(report, "wb") as report_file:
                report_file.write((Path(__file__).parent / "fixtures/pdf/cmm_smoke_fixture.pdf").read_bytes())
            thread = _configured_import_thread(report, database)

            with mock.patch.object(
                parse_thread_module,
                "get_parser",
                side_effect=RuntimeError("synthetic parser failure"),
            ):
                thread.run()

            self.assertEqual(thread.last_parse_result.failed_files, 1)
            self.assertFalse(os.path.exists(database))

    def test_cmm_import_entrypoint_propagates_repository_disposition(self):
        from metroliza.parsing.source_inspection import SourceInspectionContext

        with tempfile.TemporaryDirectory() as tmpdir:
            report = Path(tmpdir) / "synthetic.pdf"
            report.write_bytes(b"synthetic")
            parser = CMMReportParser(str(report), str(Path(tmpdir) / "reports.sqlite3"))
            parser.blocks_text = [(["Feature"], [["X", 1, 0.1, -0.1, 0, 1, 0, 0]])]
            parser._metadata_selection_result = types.SimpleNamespace(
                metadata=types.SimpleNamespace(
                    parser_id="cmm_pdf_header_box",
                    template_family="cmm_pdf_header_box",
                    template_variant="synthetic",
                    warnings=(),
                    page_count=1,
                    metadata_confidence=1.0,
                ),
                candidates=(),
            )
            parser._normalized_rows_for_persistence = lambda: [
                {"row_order": 1, "header": "Feature", "ax": "X", "status_code": "ok"}
            ]
            parser.build_report_identity_hash = lambda: "synthetic-identity"
            parser.source_inspection_context = SourceInspectionContext.from_path(
                report,
                source_format="pdf",
            )

            class FakeRepository:
                calls = []

                def __init__(self, *_args, **_kwargs):
                    pass

                def import_report_if_absent(self, **kwargs):
                    self.calls.append(kwargs)
                    return ReportImportDisposition.ALREADY_PRESENT

            with mock.patch.dict(
                CMMReportParser.to_sqlite.__globals__,
                {"ReportRepository": FakeRepository},
            ):
                outcome = parser.to_sqlite(import_if_absent=True)

            self.assertIs(outcome, ReportImportDisposition.ALREADY_PRESENT)
            self.assertEqual(len(FakeRepository.calls), 1)
            self.assertTrue(callable(FakeRepository.calls[0]["source_digest_verifier"]))

    def test_parse_new_reports_does_not_count_failed_persistence_as_success(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)

        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, 'broken.pdf')
            with open(report, 'wb') as report_file:
                report_file.write(b'broken')

            progress_updates = []

            failed = []
            result = parse_new_reports(
                [report],
                set(),
                parser_factory=DummyParser,
                persist_report=lambda _parser: (_ for _ in ()).throw(RuntimeError('persist failed')),
                on_progress=lambda parsed, total: progress_updates.append((parsed, total)),
                on_file_failed=lambda report, exc, processed, total: failed.append(
                    (os.path.basename(report), type(exc).__name__, processed, total)
                ),
            )

            self.assertEqual(result.parsed_files, 0)
            self.assertEqual(result.failed_files, 1)
            self.assertEqual(progress_updates, [(1, 1)])
            self.assertEqual(failed, [('broken.pdf', 'RuntimeError', 1, 1)])

    def test_parse_new_reports_skips_parser_failures_and_continues(self):
        class DummyParser:
            def __init__(self, report):
                report_name = os.path.basename(report)
                if report_name == 'broken.pdf':
                    raise ValueError('parser failed')
                self.FILE_PATH = str(report)

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('ok-1.pdf', 'broken.pdf', 'ok-2.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted = []
            failed = []
            progress_updates = []

            result = parse_new_reports(
                reports,
                set(),
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted.append(os.path.basename(parser.FILE_PATH)),
                on_file_failed=lambda report, exc, processed, total: failed.append(
                    (os.path.basename(report), type(exc).__name__, processed, total)
                ),
                on_progress=lambda processed, total: progress_updates.append((processed, total)),
            )

            self.assertEqual(result.total_files, 3)
            self.assertEqual(result.parsed_files, 2)
            self.assertEqual(result.failed_files, 1)
            self.assertEqual(persisted, ['ok-1.pdf', 'ok-2.pdf'])
            self.assertEqual(failed, [('broken.pdf', 'ValueError', 2, 3)])
            self.assertEqual(progress_updates, [(1, 3), (2, 3), (3, 3)])

    def test_parse_new_reports_logs_parser_failure_stage_and_message(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, 'broken.pdf')
            with open(report, 'wb') as report_file:
                report_file.write(b'broken')

            def parser_factory(_report):
                raise ValueError('parser failed for marker A')

            with self.assertLogs(parse_thread_module.logger.logger.name, level='WARNING') as captured:
                result = parse_new_reports(
                    [report],
                    set(),
                    parser_factory=parser_factory,
                    persist_report=lambda _parser: None,
                )

            self.assertEqual(result.failed_files, 1)
            message = "\n".join(captured.output)
            self.assertIn('stage=parser', message)
            self.assertIn('parser failed for marker A', message)
            self.assertIn(report, message)
            self.assertTrue(any(getattr(record, 'stage', None) == 'parser' for record in captured.records))
            self.assertTrue(
                any(getattr(record, 'exception_message', None) == 'parser failed for marker A' for record in captured.records)
            )

    def test_parse_new_reports_logs_persistence_failure_stage_and_message(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)

        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, 'broken.pdf')
            with open(report, 'wb') as report_file:
                report_file.write(b'broken')

            def persist_report(_parser):
                raise RuntimeError('persist failed for report row 7')

            with self.assertLogs(parse_thread_module.logger.logger.name, level='WARNING') as captured:
                result = parse_new_reports(
                    [report],
                    set(),
                    parser_factory=DummyParser,
                    persist_report=persist_report,
                )

            self.assertEqual(result.failed_files, 1)
            message = "\n".join(captured.output)
            self.assertIn('stage=persistence', message)
            self.assertIn('persist failed for report row 7', message)
            self.assertIn(report, message)
            self.assertTrue(any(getattr(record, 'stage', None) == 'persistence' for record in captured.records))
            self.assertTrue(
                any(
                    getattr(record, 'exception_message', None) == 'persist failed for report row 7'
                    for record in captured.records
                )
            )

    def test_parse_new_reports_two_stage_duplicate_detection(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.pdf_reference = 'R'
                self.pdf_file_path = '/tmp'
                self.pdf_file_name = str(report)
                self.pdf_date = '2024-01-01'
                self.pdf_sample_number = '1'
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('a.pdf', 'b.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted = []
            result = parse_new_reports(
                reports,
                {build_source_file_fingerprint(reports[1])},
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted.append(os.path.basename(parser.FILE_PATH)),
                enable_two_stage_pipeline=True,
                worker_count=2,
            )

            self.assertEqual(result.parsed_files, 2)
            self.assertEqual(persisted, ['a.pdf'])

    def test_parse_new_reports_two_stage_honors_cancel(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.pdf_reference = 'R'
                self.pdf_file_path = '/tmp'
                self.pdf_file_name = str(report)
                self.pdf_date = '2024-01-01'
                self.pdf_sample_number = report.replace('.pdf', '')
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        checks = {'count': 0}

        def should_cancel():
            checks['count'] += 1
            return checks['count'] > 2

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('a.pdf', 'b.pdf', 'c.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted = []
            result = parse_new_reports(
                reports,
                set(),
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted.append(os.path.basename(parser.FILE_PATH)),
                should_cancel=should_cancel,
                enable_two_stage_pipeline=True,
                worker_count=2,
            )

            self.assertLessEqual(result.parsed_files, 2)
            self.assertEqual(len(persisted), result.parsed_files)

    def test_parse_new_reports_two_stage_cancel_does_not_wait_for_executor_shutdown(self):
        class FakeFuture:
            def __init__(self):
                self.cancel_called = False
                self._done = False
                self._done_callbacks = []

            def done(self):
                return self._done

            def add_done_callback(self, callback):
                if self._done:
                    callback(self)
                else:
                    self._done_callbacks.append(callback)

            def cancel(self):
                self.cancel_called = True
                self._done = True
                for callback in self._done_callbacks:
                    callback(self)
                self._done_callbacks.clear()
                return True

        class FakeExecutor:
            def __init__(self):
                self.futures = []
                self.shutdown_calls = []

            def submit(self, *_args):
                future = FakeFuture()
                self.futures.append(future)
                return future

            def shutdown(self, wait=True, cancel_futures=True):
                self.shutdown_calls.append((wait, cancel_futures))

        fake_executor = FakeExecutor()
        checks = {"count": 0}

        def should_cancel():
            checks["count"] += 1
            return checks["count"] > 3

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ("a.pdf", "b.pdf", "c.pdf"):
                path = os.path.join(tmpdir, name)
                with open(path, "wb") as report_file:
                    report_file.write(b"%PDF-1.4")
                reports.append(path)

            with mock.patch.object(
                report_batch,
                "ThreadPoolExecutor",
                return_value=fake_executor,
            ), mock.patch.object(
                report_batch,
                "as_completed",
                side_effect=lambda futures: iter(futures),
            ):
                result = parse_new_reports(
                    reports,
                    set(),
                    parser_factory=mock.Mock(),
                    persist_report=mock.Mock(),
                    should_cancel=should_cancel,
                    enable_two_stage_pipeline=True,
                    worker_count=2,
                )

        self.assertEqual(result.parsed_files, 0)
        self.assertEqual(fake_executor.shutdown_calls, [(False, True)])
        self.assertTrue(all(future.cancel_called for future in fake_executor.futures))

    def test_parse_new_reports_two_stage_skips_parser_failures_and_continues(self):
        class DummyParser:
            def __init__(self, report):
                report_name = os.path.basename(report)
                if report_name == 'broken.pdf':
                    raise ValueError('parser failed')
                self.FILE_PATH = str(report)
                self.pdf_reference = 'R'
                self.pdf_file_path = '/tmp'
                self.pdf_file_name = str(report)
                self.pdf_date = '2024-01-01'
                self.pdf_sample_number = report.replace('.pdf', '')
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('ok-1.pdf', 'broken.pdf', 'ok-2.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted = []
            failed = []
            result = parse_new_reports(
                reports,
                set(),
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted.append(os.path.basename(parser.FILE_PATH)),
                on_file_failed=lambda report, exc, _processed, total: failed.append(
                    (os.path.basename(report), type(exc).__name__, total)
                ),
                enable_two_stage_pipeline=True,
                worker_count=2,
            )

            self.assertEqual(result.total_files, 3)
            self.assertEqual(result.parsed_files, 2)
            self.assertEqual(result.failed_files, 1)
            self.assertCountEqual(persisted, ['ok-1.pdf', 'ok-2.pdf'])
            self.assertEqual(failed, [('broken.pdf', 'ValueError', 3)])

    def test_parse_new_reports_two_stage_does_not_count_failed_persistence_as_success(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('ok-1.pdf', 'broken.pdf', 'ok-2.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted = []
            failed = []

            def persist_report(parser):
                report_name = os.path.basename(parser.FILE_PATH)
                if report_name == "broken.pdf":
                    raise RuntimeError("persist failed")
                persisted.append(report_name)

            result = parse_new_reports(
                reports,
                set(),
                parser_factory=DummyParser,
                persist_report=persist_report,
                on_file_failed=lambda report, exc, processed, total: failed.append(
                    (os.path.basename(report), type(exc).__name__, processed, total)
                ),
                enable_two_stage_pipeline=True,
                worker_count=2,
            )

            self.assertEqual(result.parsed_files, 2)
            self.assertEqual(result.failed_files, 1)
            self.assertCountEqual(persisted, ['ok-1.pdf', 'ok-2.pdf'])
            self.assertEqual(len(failed), 1)
            self.assertEqual(failed[0][0], 'broken.pdf')
            self.assertEqual(failed[0][1], 'RuntimeError')

    def test_parse_new_reports_counts_empty_cmm_as_failed_without_fingerprinting(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            report = os.path.join(tmpdir, "empty.pdf")
            with open(report, "wb") as report_file:
                report_file.write(b"%PDF-1.4")

            for enable_two_stage_pipeline in (False, True):
                with self.subTest(enable_two_stage_pipeline=enable_two_stage_pipeline):
                    fingerprints = set()
                    failures = []

                    def persist_report(_parser):
                        raise EmptyCMMReportError(report)

                    result = parse_new_reports(
                        [report],
                        fingerprints,
                        parser_factory=DummyParser,
                        persist_report=persist_report,
                        on_file_failed=lambda _report, exc, _processed, _total: failures.append(exc),
                        enable_two_stage_pipeline=enable_two_stage_pipeline,
                        worker_count=1,
                    )

                    self.assertEqual(result.parsed_files, 0)
                    self.assertEqual(result.failed_files, 1)
                    self.assertEqual(fingerprints, set())
                    self.assertEqual(len(failures), 1)
                    self.assertIsInstance(failures[0], EmptyCMMReportError)

    def test_parse_new_reports_two_stage_deterministic_end_state_matches_sequential(self):
        class DummyParser:
            def __init__(self, report):
                self.FILE_PATH = str(report)
                self.pdf_reference = 'R'
                self.pdf_file_path = '/tmp'
                self.pdf_file_name = str(report)
                self.pdf_date = '2024-01-01'
                self.pdf_sample_number = report.replace('.pdf', '')
                self.stage_timings_s = {}

            def prepare_for_two_stage_pipeline(self):
                return None

        with tempfile.TemporaryDirectory() as tmpdir:
            reports = []
            for name in ('a.pdf', 'b.pdf', 'c.pdf'):
                path = os.path.join(tmpdir, name)
                with open(path, 'wb') as report_file:
                    report_file.write(name.encode('utf-8'))
                reports.append(path)

            persisted_sequential = []
            fingerprints_sequential = set()
            parse_new_reports(
                reports,
                fingerprints_sequential,
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted_sequential.append(os.path.basename(parser.FILE_PATH)),
            )

            persisted_two_stage = []
            fingerprints_two_stage = set()
            parse_new_reports(
                reports,
                fingerprints_two_stage,
                parser_factory=DummyParser,
                persist_report=lambda parser: persisted_two_stage.append(os.path.basename(parser.FILE_PATH)),
                enable_two_stage_pipeline=True,
                worker_count=2,
            )

            self.assertEqual(set(persisted_two_stage), set(persisted_sequential))
            self.assertEqual(fingerprints_two_stage, fingerprints_sequential)

    def test_parse_label_includes_multiline_progress_details(self):
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest

        thread = ParseReportsThread(ParseRequest(source_directory='.', db_file='test.db'))

        label = thread._build_parse_label(parsed_files=1, total_files=4, start_time=10.0)

        self.assertIn('Parsing reports...', label)
        self.assertIn('File 1/4, remaining 3', label)
        self.assertIn('ETA --', label)

    def test_parse_progress_clamps_and_stays_monotonic(self):
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.shared.parse_contracts import ParseRequest

        captured_values = []

        class _CaptureSignal:
            def emit(self, value):
                captured_values.append(value)

        thread = ParseReportsThread(ParseRequest(source_directory='.', db_file='test.db'))
        thread.update_progress = _CaptureSignal()

        thread._emit_progress(25)
        thread._emit_progress(20)
        thread._emit_progress(120)

        self.assertEqual(captured_values, [25, 100])

    def test_enrich_report_metadata_tracks_processed_and_enriched_files(self):
        reports = ["a.pdf", "b.pdf", "c.pdf"]
        progress_updates = []

        result = enrich_report_metadata(
            reports,
            parser_factory=lambda report: report,
            persist_enrichment=lambda report, _parser: report != "b.pdf",
            on_progress=lambda processed, total: progress_updates.append((processed, total)),
        )

        self.assertEqual(result.enriched_files, 2)
        self.assertEqual(result.total_files, 3)
        self.assertEqual(progress_updates, [(1, 3), (2, 3), (3, 3)])

    def test_enrich_report_metadata_isolates_parser_and_persistence_failures(self):
        reports = ["good.pdf", "skip.pdf", "bad-parser.pdf", "bad-persist.pdf"]
        progress_updates = []
        warnings = []

        def parser_factory(report):
            if report == "bad-parser.pdf":
                raise RuntimeError("parser failed")
            return report

        def persist_enrichment(report, _parser):
            if report == "bad-persist.pdf":
                raise ValueError("persistence failed")
            return report == "good.pdf"

        result = enrich_report_metadata(
            reports,
            parser_factory=parser_factory,
            persist_enrichment=persist_enrichment,
            on_progress=lambda processed, total: progress_updates.append((processed, total)),
            on_warning=lambda report, exc: warnings.append((report, type(exc).__name__)),
        )

        self.assertEqual(result.enriched_files, 1)
        self.assertEqual(result.failed_files, 2)
        self.assertEqual(result.skipped_files, 1)
        self.assertEqual(result.total_files, 4)
        self.assertEqual(progress_updates, [(1, 4), (2, 4), (3, 4), (4, 4)])
        self.assertEqual(
            warnings,
            [
                ("bad-parser.pdf", "RuntimeError"),
                ("bad-persist.pdf", "ValueError"),
            ],
        )

    def test_merge_enriched_metadata_preserves_stable_light_fields_and_manual_overrides(self):
        from metroliza.reports.report_metadata_models import CanonicalReportMetadata

        current_row = {
            "reference": "LIGHT-REF",
            "reference_raw": "LIGHT-REF",
            "report_date": "2024-01-01",
            "part_name": "Light Part",
            "sample_number": "7",
            "sample_number_kind": "filename_tail",
            "stats_count_raw": "7",
            "stats_count_int": 7,
            "metadata_json": json.dumps(
                {
                    "field_sources": {
                        "reference": "filename_candidate",
                        "revision": None,
                        "operator_name": None,
                    },
                    "manual_overrides": {
                        "part_name": {
                            "value": "Light Part",
                            "source": "manual",
                        }
                    },
                }
            ),
        }
        enriched = CanonicalReportMetadata(
            parser_id="cmm_pdf_header_box",
            template_family="cmm_pdf_header_box",
            template_variant="synthetic_variant",
            metadata_confidence=0.98,
            reference="OCR-REF",
            reference_raw="OCR-REF",
            report_date="2024-01-02",
            report_time="12:34",
            part_name="OCR Part",
            revision="B",
            sample_number="8",
            sample_number_kind="explicit_sample_number",
            stats_count_raw="8",
            stats_count_int=8,
            operator_name="Synthetic Operator",
            comment="Synthetic comment",
            page_count=1,
            metadata_json={
                "field_sources": {
                    "reference": "position_cell",
                    "report_date": "position_cell",
                    "report_time": "position_cell",
                    "part_name": "position_cell",
                    "revision": "position_cell",
                    "sample_number": "explicit_sample_number",
                    "stats_count_raw": "position_cell",
                    "operator_name": "position_cell",
                    "comment": "position_cell",
                }
            },
            warnings=(),
        )

        merged, summary = merge_enriched_metadata_for_persistence(current_row, enriched)

        self.assertEqual(merged.reference, "LIGHT-REF")
        self.assertEqual(merged.report_date, "2024-01-01")
        self.assertEqual(merged.part_name, "Light Part")
        self.assertEqual(merged.sample_number, "7")
        self.assertEqual(merged.stats_count_raw, "7")
        self.assertEqual(merged.revision, "B")
        self.assertEqual(merged.operator_name, "Synthetic Operator")
        self.assertEqual(merged.report_time, "12:34")
        self.assertIn("reference", summary["preserved_fields"])
        self.assertIn("revision", summary["updated_fields"])
        self.assertEqual(merged.metadata_json["field_sources"]["reference"], "filename_candidate")
        self.assertEqual(merged.metadata_json["field_sources"]["revision"], "position_cell")
        self.assertIn("manual_overrides", merged.metadata_json)

    def test_background_metadata_enrichment_uses_metadata_only_persistence(self):
        import metroliza.parsing.parse_reports_thread as parse_module
        from metroliza.shared.parse_contracts import ParseRequest
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.reports.report_metadata_models import CanonicalReportMetadata, MetadataCandidate, MetadataSelectionResult
        from metroliza.reports.report_repository import ReportRepository

        class _Signal:
            def __init__(self):
                self.values = []

            def emit(self, value):
                self.values.append(value)

        class _FakeParser:
            manifest = types.SimpleNamespace(version="1.1.0")

            def __init__(self, selection_result):
                self.metadata_parsing_mode = "light"
                self._metadata_selection_result = selection_result
                self.open_modes = []

            def open_report(self):
                self.open_modes.append(self.metadata_parsing_mode)

            def extract_metadata(self):
                return self._metadata_selection_result

        with tempfile.TemporaryDirectory() as tmpdir:
            report_path = os.path.join(tmpdir, "synthetic.pdf")
            with open(report_path, "wb") as report_file:
                report_file.write(b"synthetic pdf bytes")
            db_path = os.path.join(tmpdir, "reports.sqlite")
            repository = ReportRepository(db_path)
            report_id = repository.persist_parsed_report(
                source_path=report_path,
                parser_id="cmm_pdf_header_box",
                parser_version="1.1.0",
                template_family="cmm_pdf_header_box",
                template_variant="synthetic_variant",
                parse_status="parsed",
                metadata={
                    "reference": "LIGHT-REF",
                    "reference_raw": "LIGHT-REF",
                    "report_date": "2024-01-01",
                    "part_name": "Light Part",
                    "revision": None,
                    "sample_number": "7",
                    "sample_number_kind": "filename_tail",
                    "stats_count_raw": "7",
                    "stats_count_int": 7,
                    "metadata_json": {
                        "field_sources": {
                            "reference": "filename_candidate",
                            "report_date": "filename_candidate",
                            "part_name": "filename_candidate",
                            "sample_number": "filename_candidate",
                            "stats_count_raw": "filename_candidate",
                        }
                    },
                },
                candidates=[],
                warnings=[],
                measurements=[
                    {
                        "row_order": 1,
                        "header": "Feature 1",
                        "ax": "X",
                        "meas": 10.0,
                        "status_code": "ok",
                    }
                ],
                metadata_version="report_metadata_v1",
                raw_report_json={"parse_backend": "synthetic", "measurement_blocks": 1},
            )
            enriched_metadata = CanonicalReportMetadata(
                parser_id="cmm_pdf_header_box",
                template_family="cmm_pdf_header_box",
                template_variant="synthetic_variant",
                metadata_confidence=0.99,
                reference="OCR-REF",
                reference_raw="OCR-REF",
                report_date="2024-01-02",
                report_time="12:34",
                part_name="OCR Part",
                revision="B",
                sample_number="8",
                sample_number_kind="explicit_sample_number",
                stats_count_raw="8",
                stats_count_int=8,
                operator_name="Synthetic Operator",
                comment="Synthetic comment",
                page_count=1,
                metadata_json={
                    "field_sources": {
                        "reference": "position_cell",
                        "report_date": "position_cell",
                        "report_time": "position_cell",
                        "part_name": "position_cell",
                        "revision": "position_cell",
                        "sample_number": "explicit_sample_number",
                        "stats_count_raw": "position_cell",
                        "operator_name": "position_cell",
                        "comment": "position_cell",
                    }
                },
                warnings=(),
            )
            candidate = MetadataCandidate(
                field_name="revision",
                raw_value="B",
                normalized_value="B",
                source_type="position_cell",
                source_detail="synthetic_cell",
                page_number=1,
                region_name="header",
                label_text="REV",
                rule_id="synthetic_revision",
                confidence=0.99,
                evidence_text=None,
                selected=True,
            )
            fake_parser = _FakeParser(MetadataSelectionResult(enriched_metadata, (candidate,)))
            thread = ParseReportsThread(
                ParseRequest(
                    source_directory=tmpdir,
                    db_file=db_path,
                    metadata_parsing_mode="light",
                    run_background_metadata_enrichment=True,
                )
            )
            progress_signal = _Signal()
            label_signal = _Signal()
            thread.update_progress = progress_signal
            thread.update_label = label_signal

            with mock.patch.object(parse_module, "get_parser", return_value=fake_parser):
                with closing(sqlite3.connect(db_path)) as connection, connection:
                    result = thread._run_background_metadata_enrichment([report_path], connection)

            self.assertEqual(result.enriched_files, 1)
            self.assertEqual(fake_parser.open_modes, ["complete"])
            self.assertEqual(progress_signal.values, [75, 100])
            with closing(sqlite3.connect(db_path)) as connection, connection:
                metadata_row = connection.execute(
                    """
                    SELECT reference, report_date, report_time, revision, operator_name, metadata_json
                    FROM report_metadata
                    WHERE report_id = ?
                    """,
                    (report_id,),
                ).fetchone()
                measurement_rows = connection.execute(
                    "SELECT row_order, header, ax, meas FROM report_measurements WHERE report_id = ?",
                    (report_id,),
                ).fetchall()
                raw_report_json = connection.execute(
                    "SELECT raw_report_json FROM parsed_reports WHERE id = ?",
                    (report_id,),
                ).fetchone()[0]

            self.assertEqual(metadata_row[:5], ("LIGHT-REF", "2024-01-01", "12:34", "B", "Synthetic Operator"))
            self.assertEqual(measurement_rows, [(1, "Feature 1", "X", 10.0)])
            metadata_json = json.loads(metadata_row[5])
            self.assertEqual(metadata_json["field_sources"]["reference"], "filename_candidate")
            self.assertEqual(metadata_json["field_sources"]["revision"], "position_cell")
            self.assertIn("reference", metadata_json["metadata_enrichment"]["preserved_fields"])
            raw_payload = json.loads(raw_report_json)
            self.assertEqual(raw_payload["parse_backend"], "synthetic")
            self.assertTrue(raw_payload["metadata_enrichment"]["measurement_rows_preserved"])

    def test_background_metadata_enrichment_continues_after_report_failure(self):
        import metroliza.parsing.parse_reports_thread as parse_module
        from metroliza.shared.parse_contracts import ParseRequest
        from metroliza.parsing.parse_reports_thread import ParseReportsThread
        from metroliza.reports.report_metadata_models import CanonicalReportMetadata, MetadataCandidate, MetadataSelectionResult
        from metroliza.reports.report_repository import ReportRepository

        class _Signal:
            def __init__(self):
                self.values = []

            def emit(self, value):
                self.values.append(value)

        class _FakeParser:
            manifest = types.SimpleNamespace(version="1.1.0")

            def __init__(self, selection_result):
                self.metadata_parsing_mode = "light"
                self._metadata_selection_result = selection_result
                self.open_modes = []

            def open_report(self):
                self.open_modes.append(self.metadata_parsing_mode)

            def extract_metadata(self):
                return self._metadata_selection_result

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_report_path = os.path.join(tmpdir, "bad.pdf")
            good_report_path = os.path.join(tmpdir, "good.pdf")
            for report_path in (bad_report_path, good_report_path):
                with open(report_path, "wb") as report_file:
                    report_file.write(b"synthetic pdf bytes")

            db_path = os.path.join(tmpdir, "reports.sqlite")
            repository = ReportRepository(db_path)

            def _persist_source(report_path):
                return repository.persist_parsed_report(
                    source_path=report_path,
                    parser_id="cmm_pdf_header_box",
                    parser_version="1.1.0",
                    template_family="cmm_pdf_header_box",
                    template_variant="synthetic_variant",
                    parse_status="parsed",
                    metadata={
                        "reference": "LIGHT-REF",
                        "reference_raw": "LIGHT-REF",
                        "report_date": "2024-01-01",
                        "revision": None,
                        "sample_number": "7",
                        "sample_number_kind": "filename_tail",
                        "stats_count_raw": "7",
                        "stats_count_int": 7,
                        "metadata_json": {
                            "field_sources": {
                                "reference": "filename_candidate",
                                "report_date": "filename_candidate",
                                "sample_number": "filename_candidate",
                                "stats_count_raw": "filename_candidate",
                            }
                        },
                    },
                    candidates=[],
                    warnings=[],
                    measurements=[
                        {
                            "row_order": 1,
                            "header": "Feature 1",
                            "ax": "X",
                            "meas": 10.0,
                            "status_code": "ok",
                        }
                    ],
                    metadata_version="report_metadata_v1",
                    raw_report_json={"parse_backend": "synthetic", "measurement_blocks": 1},
                )

            _persist_source(bad_report_path)
            good_report_id = _persist_source(good_report_path)

            enriched_metadata = CanonicalReportMetadata(
                parser_id="cmm_pdf_header_box",
                template_family="cmm_pdf_header_box",
                template_variant="synthetic_variant",
                metadata_confidence=0.99,
                reference="OCR-REF",
                reference_raw="OCR-REF",
                report_date="2024-01-02",
                report_time="12:34",
                part_name="OCR Part",
                revision="B",
                sample_number="8",
                sample_number_kind="explicit_sample_number",
                stats_count_raw="8",
                stats_count_int=8,
                operator_name="Synthetic Operator",
                comment="Synthetic comment",
                page_count=1,
                metadata_json={
                    "field_sources": {
                        "reference": "position_cell",
                        "report_date": "position_cell",
                        "report_time": "position_cell",
                        "sample_number": "explicit_sample_number",
                        "stats_count_raw": "position_cell",
                        "operator_name": "position_cell",
                    }
                },
                warnings=(),
            )
            candidate = MetadataCandidate(
                field_name="revision",
                raw_value="B",
                normalized_value="B",
                source_type="position_cell",
                source_detail="synthetic_cell",
                page_number=1,
                region_name="header",
                label_text="REV",
                rule_id="synthetic_revision",
                confidence=0.99,
                evidence_text=None,
                selected=True,
            )
            fake_parser = _FakeParser(MetadataSelectionResult(enriched_metadata, (candidate,)))
            thread = ParseReportsThread(
                ParseRequest(
                    source_directory=tmpdir,
                    db_file=db_path,
                    metadata_parsing_mode="light",
                    run_background_metadata_enrichment=True,
                )
            )
            progress_signal = _Signal()
            thread.update_progress = progress_signal

            def _get_parser(report_path, *_args, **_kwargs):
                if report_path == bad_report_path:
                    raise RuntimeError("metadata parser failed")
                return fake_parser

            with mock.patch.object(parse_module, "get_parser", side_effect=_get_parser):
                with closing(sqlite3.connect(db_path)) as connection, connection:
                    result = thread._run_background_metadata_enrichment(
                        [bad_report_path, good_report_path],
                        connection,
                    )

            self.assertEqual(result.enriched_files, 1)
            self.assertEqual(result.failed_files, 1)
            self.assertEqual(result.total_files, 2)
            self.assertEqual(fake_parser.open_modes, ["complete"])
            self.assertEqual(progress_signal.values[-1], 100)
            self.assertGreaterEqual(len(progress_signal.values), 2)
            with closing(sqlite3.connect(db_path)) as connection, connection:
                good_revision = connection.execute(
                    "SELECT revision FROM report_metadata WHERE report_id = ?",
                    (good_report_id,),
                ).fetchone()[0]
            self.assertEqual(good_revision, "B")


class TestExportHelpers(unittest.TestCase):
    def test_build_export_dataframe_maps_columns(self):
        df = build_export_dataframe([(1, 'A')], ['ID', 'NAME'])
        self.assertEqual(list(df.columns), ['ID', 'NAME'])
        self.assertEqual(df.iloc[0]['NAME'], 'A')

    def test_classify_normality_status_maps_one_sided_not_applicable_to_neutral_badge(self):
        badge = classify_normality_status('not_applicable')

        self.assertEqual(badge['label'], '! Normality not applicable')
        self.assertEqual(badge['palette_key'], 'normality_unknown')

    def test_run_export_steps_stops_when_canceled(self):
        order = []

        def step1():
            order.append('step1')

        def step2():
            order.append('step2')

        checks = {'count': 0}

        def should_cancel():
            checks['count'] += 1
            return checks['count'] > 1

        completed = run_export_steps([step1, step2], should_cancel=should_cancel)
        self.assertFalse(completed)
        self.assertEqual(order, ['step1'])

    def test_execute_export_query_propagates_reader_errors(self):
        def failing_reader(*_):
            raise RuntimeError('db unavailable')

        with self.assertRaises(RuntimeError):
            execute_export_query(':memory:', 'SELECT 1', select_reader=failing_reader)

    def test_export_thread_caches_partition_header_counts(self):
        thread = ExportDataThread(
            ExportRequest(
                paths=AppPaths(db_file=':memory:', excel_file='dummy.xlsx'),
                options=ExportOptions(),
            )
        )

        calls = {'count': 0}

        def fake_header_counts(*_args, **_kwargs):
            calls['count'] += 1
            return {'REF-A': 3, 'REF-B': 2}

        with mock.patch(
            'metroliza.exporting.export_data_thread.fetch_partition_header_counts',
            fake_header_counts,
        ):
            first = thread._partition_header_counts()
            second = thread._partition_header_counts()

        self.assertEqual(first, {'REF-A': 3, 'REF-B': 2})
        self.assertIs(first, second)
        self.assertEqual(calls['count'], 1)

    def test_sql_summary_cache_miss_does_not_fallback_to_scalar_query(self):
        thread = ExportDataThread(
            ExportRequest(
                paths=AppPaths(db_file=':memory:', excel_file='dummy.xlsx'),
                options=ExportOptions(),
            )
        )

        def fail_scalar_query(*_args, **_kwargs):
            raise AssertionError("scalar summary query should not run after cache warmup")

        with mock.patch(
            'metroliza.exporting.export_data_thread.fetch_sql_measurement_summaries',
            return_value={},
        ), mock.patch(
            'metroliza.exporting.export_data_thread.fetch_sql_measurement_summary',
            fail_scalar_query,
        ):
            summary = thread._lookup_sql_measurement_summary(
                reference='REF-A',
                header='missing',
                ax='X',
                usl=12.0,
                lsl=8.0,
            )

        self.assertIsNone(summary)

    def test_export_snapshot_failure_and_empty_cleanup_clear_sql_summary_cache(self):
        thread = ExportDataThread(
            ExportRequest(
                paths=AppPaths(db_file=':memory:', excel_file='dummy.xlsx'),
                options=ExportOptions(),
            )
        )
        thread.filter_query = 'SELECT * FROM missing_export_rows'
        thread._db_connection = sqlite3.connect(':memory:')
        thread._sql_measurement_summary_cache = {
            'REF-A': {('REF-A', 'H1', 'X'): {'sample_size': 1}}
        }
        thread._partition_header_counts_cache = {'REF-A': 1}

        try:
            thread._prepare_export_snapshot()
            self.assertEqual(thread._sql_measurement_summary_cache, {})
            self.assertIsNone(thread._partition_header_counts_cache)
            self.assertEqual(thread._active_export_query, thread.filter_query)

            thread._sql_measurement_summary_cache = {
                'REF-A': {('REF-A', 'H1', 'X'): {'sample_size': 1}}
            }
            thread._partition_header_counts_cache = {'REF-A': 1}
            thread._cleanup_export_snapshot()
        finally:
            thread._db_connection.close()

        self.assertEqual(thread._sql_measurement_summary_cache, {})
        self.assertIsNone(thread._partition_header_counts_cache)

    def test_export_snapshot_adds_partition_indexes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'snapshot.db')
            with closing(sqlite3.connect(db_path)) as connection, connection:
                connection.execute(
                    '''
                    CREATE TABLE export_rows (
                        REFERENCE TEXT,
                        HEADER TEXT,
                        AX TEXT,
                        MEAS REAL
                    )
                    '''
                )
                connection.executemany(
                    'INSERT INTO export_rows (REFERENCE, HEADER, AX, MEAS) VALUES (?, ?, ?, ?)',
                    [
                        ('REF-A', 'H1', 'X', 1.0),
                        ('REF-A', 'H2', 'Y', 2.0),
                        ('REF-B', 'H1', 'X', 3.0),
                    ],
                )

            thread = ExportDataThread(
                ExportRequest(
                    paths=AppPaths(db_file=db_path, excel_file='dummy.xlsx'),
                    options=ExportOptions(),
                )
            )
            thread.filter_query = 'SELECT * FROM export_rows'
            thread._db_connection = sqlite3.connect(db_path)
            try:
                thread._prepare_export_snapshot()
                self.assertIsNotNone(thread._snapshot_table_name)
                indexes = thread._db_connection.execute(
                    '''
                    SELECT name
                    FROM sqlite_temp_master
                    WHERE type = 'index' AND tbl_name = ?
                    ''',
                    (thread._snapshot_table_name,),
                ).fetchall()
                query_plan = thread._db_connection.execute(
                    f'EXPLAIN QUERY PLAN SELECT * FROM "{thread._snapshot_table_name}" WHERE "REFERENCE" = ?',
                    ('REF-A',),
                ).fetchall()
            finally:
                thread._cleanup_export_snapshot()
                thread._db_connection.close()

        self.assertTrue(any('ref_idx' in str(row[0]) for row in indexes))
        self.assertTrue(any('SEARCH' in str(row).upper() for row in query_plan))

    def test_snapshot_partition_flow_preserves_source_catalog_rows_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'partition-source.db')
            with closing(sqlite3.connect(db_path)) as connection, connection:
                connection.execute(
                    'CREATE TABLE source_rows (REPORT_ID INTEGER, REFERENCE TEXT, '
                    'HEADER TEXT, AX TEXT, MEAS REAL, OCCURRENCE INTEGER)'
                )
                connection.executemany('INSERT INTO source_rows VALUES (?, ?, ?, ?, ?, ?)', [
                    (1, 'shared', 'H2', 'X', 2.0, 3), (2, None, 'H1', 'X', 1.0, 1),
                    (3, 'shared', 'H1', 'X', 3.0, 2), (2, '   ', 'H1', 'X', 1.0, 1),
                    (4, 'Report 2 (no reference)', 'H0', 'X', 0.0, 0),
                ])
                catalog_before = connection.execute('SELECT * FROM sqlite_master ORDER BY name').fetchall()
                rows_before = connection.execute('SELECT * FROM source_rows ORDER BY rowid').fetchall()
            bytes_before = Path(db_path).read_bytes()
            thread = ExportDataThread(ExportRequest(
                paths=AppPaths(db_file=db_path, excel_file='dummy.xlsx'), options=ExportOptions(),
            ))
            thread.filter_query = 'SELECT * FROM source_rows ORDER BY OCCURRENCE, MEAS'
            with closing(sqlite3.connect(db_path)) as connection:
                thread._db_connection = connection
                thread._prepare_export_snapshot()
                snapshot_name = thread._snapshot_table_name
                self.assertIsNotNone(thread._snapshot_partition_source)
                queries = []
                connection.set_trace_callback(queries.append)
                actual = list(thread._iter_reference_partitions())
                connection.set_trace_callback(None)
                self.assertEqual([label for label, _ in actual], ['Report 2 (no reference)', 'shared', 'Report 2 (no reference)'])
                self.assertEqual(
                    [[row['OCCURRENCE'] for row in table.iter_rows(as_dict=True)] for _, table in actual],
                    [[0], [2, 3], [1, 1]],
                )
                self.assertEqual(
                    [table['SAMPLE_NUMBER'].tolist() for _, table in actual], [['1'], ['1', '2'], ['1', '2']],
                )
                fast_queries = [query for query in queries if 'ORDER BY export_scope.' in query]
                self.assertEqual(len(fast_queries), 3)
                for query in fast_queries:
                    plan = connection.execute('EXPLAIN QUERY PLAN ' + query).fetchall()
                    self.assertTrue(any('SEARCH' in row[3] and '_idx' in row[3] for row in plan), plan)
                    self.assertFalse(any('TEMP B-TREE' in row[3] for row in plan), plan)
                with mock.patch.object(thread, '_partition_header_counts', side_effect=RuntimeError('count failed')):
                    discovered = list(thread._iter_reference_partitions())
                self.assertEqual(
                    {table['EXPORT_PARTITION_KEY'].iloc[0]: list(table.iter_rows()) for _, table in discovered},
                    {table['EXPORT_PARTITION_KEY'].iloc[0]: list(table.iter_rows()) for _, table in actual},
                )
                thread._cleanup_export_snapshot()
                self.assertIsNone(thread._snapshot_partition_source)
                self.assertEqual(connection.execute('SELECT name FROM sqlite_temp_master WHERE tbl_name = ?', (snapshot_name,)).fetchall(), [])
                live = list(thread._iter_reference_partitions())
                self.assertEqual([(label, list(table.iter_rows())) for label, table in live],
                                 [(label, list(table.iter_rows())) for label, table in actual])
                with mock.patch('metroliza.exporting.export_data_thread.prepare_snapshot_partition_source', side_effect=RuntimeError('snapshot failed')):
                    thread._prepare_export_snapshot()
                self.assertIsNone(thread._snapshot_table_name)
                self.assertIsNone(thread._snapshot_partition_source)
                self.assertEqual(thread._active_export_query, thread.filter_query)
                self.assertEqual(connection.execute('SELECT name FROM sqlite_temp_master').fetchall(), [])
                self.assertEqual([(label, list(table.iter_rows())) for label, table in thread._iter_reference_partitions()],
                                 [(label, list(table.iter_rows())) for label, table in actual])
                thread._cleanup_export_snapshot()
                self.assertEqual(connection.execute('SELECT * FROM sqlite_master ORDER BY name').fetchall(), catalog_before)
                self.assertEqual(connection.execute('SELECT * FROM source_rows ORDER BY rowid').fetchall(), rows_before)
            self.assertEqual(Path(db_path).read_bytes(), bytes_before)

    def test_snapshot_owner_revokes_previous_and_cleaned_generations(self):
        from metroliza.exporting import export_query_service as service

        thread = ExportDataThread(ExportRequest(
            paths=AppPaths(db_file=':memory:', excel_file='dummy.xlsx'), options=ExportOptions(),
        ))
        # Casts give the CTAS snapshot the canonical TEXT/INT affinities.
        thread.filter_query = (
            "SELECT CAST(2 AS INTEGER) AS REPORT_ID, CAST('shared' AS TEXT) AS REFERENCE, "
            "'H1' AS HEADER, 'X' AS AX"
        )
        with closing(sqlite3.connect(':memory:')) as connection:
            thread._db_connection = connection
            with mock.patch('metroliza.exporting.export_data_thread.time.time', return_value=1.0):
                thread._prepare_export_snapshot()
            first_source = thread._snapshot_partition_source
            first_query = service.build_analytical_partition_query(thread._active_export_query)
            with mock.patch('metroliza.exporting.export_data_thread.time.time', return_value=2.0):
                thread._prepare_export_snapshot()
            second_source = thread._snapshot_partition_source
            second_query = service.build_analytical_partition_query(thread._active_export_query)
            self.assertIsNot(first_source, second_source)
            with mock.patch.object(service, '_read_sql_query', wraps=service._read_sql_query) as reader:
                rows = service.load_export_partition_dataframe(
                    ':memory:', first_query, 'reference:shared', partition_column='EXPORT_PARTITION_KEY',
                    connection=connection, snapshot_source=first_source,
                )
                self.assertEqual(len(rows), 1)
                self.assertIn('WHERE "EXPORT_PARTITION_KEY" = ?', reader.call_args.args[1])
                self.assertNotIn('ORDER BY export_scope.', reader.call_args.args[1])
            thread._cleanup_export_snapshot()
            connection.execute(
                f'CREATE TABLE main."{second_source.table_name}" AS '
                "SELECT 2 AS REPORT_ID, 'wrong-main' AS REFERENCE, 'H1' AS HEADER, 'X' AS AX"
            )
            with mock.patch.object(service, '_read_sql_query', wraps=service._read_sql_query) as reader:
                with self.assertRaisesRegex(sqlite3.OperationalError, 'no such table: temp'):
                    service.load_export_partition_dataframe(
                        ':memory:', second_query, 'reference:shared', partition_column='EXPORT_PARTITION_KEY',
                        connection=connection, snapshot_source=second_source,
                    )
                self.assertIn('WHERE "EXPORT_PARTITION_KEY" = ?', reader.call_args.args[1])
                self.assertNotIn('ORDER BY export_scope.', reader.call_args.args[1])
            # Recreate the same TEMP name: the old generation must still be refused.
            connection.execute(
                f'CREATE TEMP TABLE "{second_source.table_name}" AS {thread.filter_query}'
            )
            with mock.patch.object(service, '_read_sql_query', wraps=service._read_sql_query) as reader:
                result = service.load_export_partition_dataframe(
                    ':memory:', second_query, 'reference:shared', partition_column='EXPORT_PARTITION_KEY',
                    connection=connection, snapshot_source=second_source,
                )
                self.assertEqual(len(result), 1)
                self.assertIn('WHERE "EXPORT_PARTITION_KEY" = ?', reader.call_args.args[1])
                self.assertNotIn('ORDER BY export_scope.', reader.call_args.args[1])

    def test_google_stage_message_builder_matches_existing_semantics(self):
        self.assertEqual(
            build_google_stage_message('completed', 'https://docs.google.com/spreadsheets/d/sheet-id/edit'),
            'Google export stage: completed (https://docs.google.com/spreadsheets/d/sheet-id/edit)',
        )
        self.assertEqual(
            build_google_stage_message('uploading'),
            'Google export stage: uploading',
        )
        self.assertEqual(
            build_google_stage_message('fallback', 'Google export timed out during upload after 61s'),
            'Google export stage: fallback (timeout: Google export timed out during upload after 61s)',
        )
        self.assertIsNone(build_google_stage_message('unknown'))

    def test_google_conversion_metadata_builder_preserves_warning_and_fallback_fields(self):
        result = GoogleDriveConversionResult(
            file_id='sheet-id',
            web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
            local_xlsx_path='out.xlsx',
            fallback_message='Use local .xlsx fallback if needed: out.xlsx',
            warnings=('chart patch skipped',),
            warning_details=('applied safe palette',),
            converted_tab_titles=('MEASUREMENTS',),
        )

        metadata = build_google_conversion_metadata(result)

        self.assertEqual(metadata['converted_url'], 'https://docs.google.com/spreadsheets/d/sheet-id/edit')
        self.assertEqual(metadata['local_xlsx_path'], 'out.xlsx')
        self.assertEqual(metadata['fallback_message'], 'Use local .xlsx fallback if needed: out.xlsx')
        self.assertEqual(metadata['conversion_warnings'], ['chart patch skipped'])
        self.assertEqual(metadata['conversion_warning_details'], ['applied safe palette'])
        self.assertEqual(metadata['converted_tab_titles'], ['MEASUREMENTS'])

    def test_google_fallback_metadata_builder_preserves_local_fallback_contract(self):
        metadata = build_google_fallback_metadata(
            excel_file='out.xlsx',
            error=RuntimeError('temporary outage'),
        )

        self.assertIn('Google export failed; using local .xlsx fallback: out.xlsx', metadata['fallback_message'])
        self.assertEqual(metadata['fallback_reason'], 'network')
        self.assertEqual(metadata['conversion_warnings'], ['temporary outage'])

    def test_build_export_context_builds_structured_fields(self):
        context = build_export_context(
            export_target='google_sheets_drive_convert',
            output_path='out.xlsx',
            stage='uploading',
            fallback_reason='network timeout',
        )

        self.assertEqual(
            context,
            {
                'export_target': 'google_sheets_drive_convert',
                'output_path': 'out.xlsx',
                'stage': 'uploading',
                'fallback_reason': 'network timeout',
            },
        )

    def test_log_export_stage_merges_context_and_extra_payload(self):
        operation_logger = mock.Mock()

        log_export_stage(
            operation_logger,
            'Export started',
            export_target='excel_xlsx',
            output_path='out.xlsx',
            stage='started',
            elapsed_ms=42,
        )

        operation_logger.info.assert_called_once()
        _message, kwargs = operation_logger.info.call_args
        self.assertEqual(kwargs['extra']['export_target'], 'excel_xlsx')
        self.assertEqual(kwargs['extra']['output_path'], 'out.xlsx')
        self.assertEqual(kwargs['extra']['stage'], 'started')
        self.assertEqual(kwargs['extra']['fallback_reason'], '')
        self.assertEqual(kwargs['extra']['elapsed_ms'], 42)

    def test_log_google_issue_emits_error_with_warning_details_and_fallback_context(self):
        operation_logger = mock.Mock()
        err = RuntimeError('upload failed')

        log_google_issue(
            operation_logger,
            'conversion failed and fell back to local xlsx',
            output_path='out.xlsx',
            export_target='google_sheets_drive_convert',
            fallback_message='using local file',
            warnings=['temporary outage'],
            error=err,
        )

        operation_logger.error.assert_called_once()
        args, kwargs = operation_logger.error.call_args
        self.assertEqual(args[0], 'Google export issue: %s%s')
        self.assertIn('conversion failed and fell back to local xlsx', args[1])
        self.assertIn('fallback=using local file', args[2])
        self.assertIn('warnings=temporary outage', args[2])
        self.assertIn('error=upload failed', args[2])
        self.assertEqual(kwargs['extra']['stage'], 'google_issue')
        self.assertEqual(kwargs['extra']['outcome'], 'fallback')

    def test_thread_log_helpers_delegate_to_export_logging_service(self):
        request = __import__('metroliza.exporting.contracts', fromlist=['ExportRequest', 'AppPaths', 'ExportOptions'])
        thread = ExportDataThread(
            request.ExportRequest(
                paths=request.AppPaths(db_file=':memory:', excel_file='dummy.xlsx'),
                options=request.ExportOptions(export_target='google_sheets_drive_convert'),
            )
        )

        with mock.patch('metroliza.exporting.export_data_thread._log_export_stage_message') as stage_logger, mock.patch(
            'metroliza.exporting.export_data_thread._log_google_issue_message'
        ) as issue_logger:
            thread._log_export_stage('Export started', stage='started')
            thread._log_google_issue('conversion warning', fallback_message='local fallback', warnings=['warn'])

        stage_logger.assert_called_once_with(
            mock.ANY,
            'Export started',
            export_target='google_sheets_drive_convert',
            output_path='dummy.xlsx',
            stage='started',
            level='info',
            fallback_reason='',
        )
        issue_logger.assert_called_once_with(
            mock.ANY,
            'conversion warning',
            output_path='dummy.xlsx',
            export_target='google_sheets_drive_convert',
            fallback_message='local fallback',
            warnings=['warn'],
            error=None,
        )

    def test_check_canceled_emits_cancel_signal_once(self):
        request = __import__('metroliza.exporting.contracts', fromlist=['ExportRequest', 'AppPaths', 'ExportOptions'])
        thread = ExportDataThread(
            request.ExportRequest(
                paths=request.AppPaths(db_file=':memory:', excel_file='dummy.xlsx'),
                options=request.ExportOptions(),
            )
        )

        calls = {'count': 0}

        class _Signal:
            def emit(self, *_args, **_kwargs):
                calls['count'] += 1

        thread.canceled = _Signal()
        thread.update_label = _Signal()
        thread.export_canceled = True

        self.assertTrue(thread._check_canceled())
        self.assertTrue(thread._check_canceled())
        self.assertEqual(calls['count'], 2)

    def test_write_data_to_excel_reraises_backend_write_failures(self):
        import pandas as pd

        thread = ExportDataThread.__new__(ExportDataThread)
        logged = []
        thread._check_canceled = lambda: False
        thread._record_exported_sheet_name = lambda _name: None
        thread.calculate_column_width = lambda _column: 12
        thread.log_and_exit = lambda exc: logged.append(str(exc))

        class _Backend:
            def list_sheet_names(self, _writer):
                return set()

            def write_dataframe(self, *_args, **_kwargs):
                raise RuntimeError('write failed')

        thread._active_backend = _Backend()
        thread.get_export_backend = lambda: thread._active_backend

        with self.assertRaises(RuntimeError):
            thread.write_data_to_excel(pd.DataFrame({'A': [1]}), 'MEASUREMENTS', object())

        self.assertEqual(logged, ['write failed'])


class _SuccessfulWorkbookBackend:
    def run(self, thread):
        # Match successful local publication without building workbook contents.
        Path(thread.excel_file).write_bytes(b'synthetic workbook')
        return True


class TestExportBackendSmoke(unittest.TestCase):
    def _assert_safe_failed_export(self, thread, errors, *, stage, raw_detail):
        from metroliza.exporting.export_outcomes import (
            ExportRunStatus, export_failure_message, format_export_diagnostics,
        )
        from metroliza.shared.diagnostic_events import (
            ExceptionKind, ExportFailureCode, ExportFailureDiagnostic,
        )

        result = thread.export_run_result
        self.assertIs(result.status, ExportRunStatus.FAILED)
        failure = result.failure_diagnostic
        self.assertIs(type(failure), ExportFailureDiagnostic)
        self.assertIs(failure, thread._export_failure)
        self.assertIs(failure.exception.exception_kind, ExceptionKind.RUNTIME_ERROR)
        self.assertEqual(failure.stage.value, stage)
        self.assertIs(failure.code, ExportFailureCode.UNEXPECTED)
        self.assertEqual(failure.backend.value, thread.export_target)
        self.assertTrue(errors)
        self.assertTrue(all(message == export_failure_message(failure) for message in errors))
        diagnostics = format_export_diagnostics(result)
        self.assertIn(failure.exception.correlation_id.hex, errors[-1])
        self.assertIn(failure.exception.correlation_id.hex, diagnostics)
        for private_detail in (raw_detail, thread.db_file, str(thread._primary_output_file)):
            self.assertTrue(all(private_detail not in message for message in errors))
            self.assertNotIn(private_detail, diagnostics)

    @staticmethod
    def _build_fake_measurement_backend():
        class _FakeWorksheet:
            def set_column(self, *_args, **_kwargs):
                return None

            def freeze_panes(self, *_args, **_kwargs):
                return None

        class _FakeWorkbook:
            def add_worksheet(self, _name):
                return _FakeWorksheet()

        class _FakeBackend:
            def __init__(self):
                self._workbook = _FakeWorkbook()

            def get_workbook(self, _excel_writer):
                return self._workbook

            def list_sheet_names(self, _excel_writer):
                return set()

        return _FakeBackend()

    @staticmethod
    def _build_multi_header_measurement_dataframe():
        import pandas as pd

        rows = []
        references = ('REF_A', 'REF_B')
        headers = ('H1', 'H2', 'H3')
        for ref in references:
            for header in headers:
                for sample_idx in range(1, 3):
                    rows.append(
                        {
                            'REFERENCE': ref,
                            'EXPORT_PARTITION_KEY': f'reference:{ref}',
                            'EXPORT_PARTITION_LABEL': ref,
                            'HEADER - AX': header,
                            'NOM': 10.0,
                            '+TOL': 1.0,
                            '-TOL': -1.0,
                            'BONUS': 0.0,
                            'MEAS': 10.0 + sample_idx,
                            'DATE': f'2024-01-0{sample_idx}',
                            'SAMPLE_NUMBER': str(sample_idx),
                        }
                    )

        return pd.DataFrame(rows)

    def test_dashboard_payload_cleanup_releases_sections_and_group_analysis(self):
        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_html_dashboard=True),
        )
        thread = ExportDataThread(request)
        thread._html_dashboard_sections.append(
            {'charts': [{'image_buffer': object(), 'payload': {'values': [1, 2, 3]}}]}
        )
        thread._html_group_analysis_payload = {'metrics': [object()]}
        thread._html_group_analysis_plot_assets = {'metrics': {'A': object()}}

        thread._cleanup_dashboard_payloads()

        self.assertEqual(thread._html_dashboard_sections, [])
        self.assertIsNone(thread._html_group_analysis_payload)
        self.assertIsNone(thread._html_group_analysis_plot_assets)

    def test_export_run_emits_monotonic_progress_from_zero_to_hundred_for_multi_header_data(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
        previous_reader = module.read_sql_dataframe
        previous_builder = module.build_measurement_export_dataframe
        previous_formats = module.create_measurement_formats
        previous_write_block = module.write_measurement_block
        previous_insert_chart = module.insert_measurement_chart
        previous_fetch_partition_values = module.fetch_partition_values
        previous_fetch_partition_header_counts = module.fetch_partition_header_counts
        previous_load_measurement_partition = module.load_measurement_export_partition_dataframe

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(generate_summary_sheet=False),
            )
            thread = ExportDataThread(request)
            thread._export_df_cache = object()
            thread._export_df_column_order = ()
            fake_backend = self._build_fake_measurement_backend()

            class _BackendRunner:
                def run(self, runner_thread):
                    completed = runner_thread.run_export_pipeline(excel_writer=object())
                    if completed:
                        _SuccessfulWorkbookBackend().run(runner_thread)
                    return completed

            progress_values = []
            thread.get_export_backend = lambda: _BackendRunner()
            thread.add_measurements_horizontal_sheet = lambda *_args, **_kwargs: None
            thread.export_filtered_data = lambda *_: None
            thread._write_report_scope_sheet = lambda *_: None
            thread.update_progress.connect(lambda value: progress_values.append(value))
            thread.update_label.connect(lambda *_: None)
            thread.completed.connect(lambda: None)
            thread._active_backend = fake_backend

            measurement_df = self._build_multi_header_measurement_dataframe()
            module.fetch_partition_values = lambda *_args, **_kwargs: ['reference:REF_A', 'reference:REF_B']
            module.fetch_partition_header_counts = lambda *_args, **_kwargs: {'reference:REF_A': 3, 'reference:REF_B': 3}
            module.load_measurement_export_partition_dataframe = (
                lambda _db, _query, partition_value, **_kwargs: measurement_df[measurement_df['EXPORT_PARTITION_KEY'] == partition_value].copy()
            )
            module.read_sql_dataframe = lambda *_args, **_kwargs: __import__('pandas').DataFrame()
            module.build_measurement_export_dataframe = lambda *_args, **_kwargs: measurement_df
            module.create_measurement_formats = lambda *_args, **_kwargs: {'default': object(), 'border': object()}
            module.write_measurement_block = lambda *_args, **_kwargs: {'first_data_row': 0, 'last_data_row': 0}
            module.insert_measurement_chart = lambda *_args, **_kwargs: None
            try:
                thread.run()
            finally:
                module.read_sql_dataframe = previous_reader
                module.build_measurement_export_dataframe = previous_builder
                module.create_measurement_formats = previous_formats
                module.write_measurement_block = previous_write_block
                module.insert_measurement_chart = previous_insert_chart
                module.fetch_partition_values = previous_fetch_partition_values
                module.fetch_partition_header_counts = previous_fetch_partition_header_counts
                module.load_measurement_export_partition_dataframe = previous_load_measurement_partition

        self.assertEqual(progress_values[0], 0)
        self.assertEqual(progress_values[-1], 100)
        self.assertEqual(progress_values, sorted(progress_values))
        self.assertGreater(len(progress_values), 3)

    def test_add_measurements_stops_emitting_progress_when_canceled(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
        previous_reader = module.read_sql_dataframe
        previous_builder = module.build_measurement_export_dataframe
        previous_formats = module.create_measurement_formats
        previous_write_block = module.write_measurement_block
        previous_insert_chart = module.insert_measurement_chart
        previous_fetch_partition_values = module.fetch_partition_values
        previous_fetch_partition_header_counts = module.fetch_partition_header_counts
        previous_load_measurement_partition = module.load_measurement_export_partition_dataframe

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(generate_summary_sheet=False),
            )
            thread = ExportDataThread(request)
            thread._export_df_cache = object()
            thread._export_df_column_order = ()
            thread._active_backend = self._build_fake_measurement_backend()

            progress_values = []
            cancellation_state = {'triggered': False}
            cancel_probe = {'checks': 0}

            def _check_canceled():
                cancel_probe['checks'] += 1
                if cancel_probe['checks'] >= 1:
                    cancellation_state['triggered'] = True
                    return True
                return False

            thread._check_canceled = _check_canceled
            thread.update_progress.connect(lambda value: progress_values.append(value))
            thread.update_label.connect(lambda *_: None)

            measurement_df = self._build_multi_header_measurement_dataframe()
            module.fetch_partition_values = lambda *_args, **_kwargs: ['reference:REF_A', 'reference:REF_B']
            module.fetch_partition_header_counts = lambda *_args, **_kwargs: {'reference:REF_A': 3, 'reference:REF_B': 3}
            module.load_measurement_export_partition_dataframe = (
                lambda _db, _query, partition_value, **_kwargs: measurement_df[measurement_df['EXPORT_PARTITION_KEY'] == partition_value].copy()
            )
            module.read_sql_dataframe = lambda *_args, **_kwargs: object()
            module.build_measurement_export_dataframe = lambda *_args, **_kwargs: measurement_df
            module.create_measurement_formats = lambda *_args, **_kwargs: {'default': object(), 'border': object()}
            module.write_measurement_block = lambda *_args, **_kwargs: {'first_data_row': 0, 'last_data_row': 0}
            module.insert_measurement_chart = lambda *_args, **_kwargs: None
            try:
                thread.add_measurements_horizontal_sheet(excel_writer=object())
            finally:
                module.read_sql_dataframe = previous_reader
                module.build_measurement_export_dataframe = previous_builder
                module.create_measurement_formats = previous_formats
                module.write_measurement_block = previous_write_block
                module.insert_measurement_chart = previous_insert_chart
                module.fetch_partition_values = previous_fetch_partition_values
                module.fetch_partition_header_counts = previous_fetch_partition_header_counts
                module.load_measurement_export_partition_dataframe = previous_load_measurement_partition

        self.assertTrue(cancellation_state['triggered'])
        self.assertLessEqual(len(progress_values), 1)
        if progress_values:
            self.assertLess(progress_values[-1], 95)

    def test_add_measurements_emits_reference_and_header_label_details(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
        previous_reader = module.read_sql_dataframe
        previous_builder = module.build_measurement_export_dataframe
        previous_formats = module.create_measurement_formats
        previous_write_block = module.write_measurement_block
        previous_insert_chart = module.insert_measurement_chart
        previous_fetch_partition_values = module.fetch_partition_values
        previous_fetch_partition_header_counts = module.fetch_partition_header_counts
        previous_load_measurement_partition = module.load_measurement_export_partition_dataframe
        previous_perf_counter = module.time.perf_counter

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(generate_summary_sheet=False),
            )
            thread = ExportDataThread(request)
            thread._export_df_cache = object()
            thread._export_df_column_order = ()
            thread._active_backend = self._build_fake_measurement_backend()

            labels = []
            counter = {'value': 0.0}

            def _fake_perf_counter():
                counter['value'] += 0.6
                return counter['value']

            thread.update_label.connect(lambda text: labels.append(text))
            thread.update_progress.connect(lambda *_: None)

            measurement_df = self._build_multi_header_measurement_dataframe()
            module.fetch_partition_values = lambda *_args, **_kwargs: ['reference:REF_A', 'reference:REF_B']
            module.fetch_partition_header_counts = lambda *_args, **_kwargs: {'reference:REF_A': 3, 'reference:REF_B': 3}
            module.load_measurement_export_partition_dataframe = (
                lambda _db, _query, partition_value, **_kwargs: measurement_df[measurement_df['EXPORT_PARTITION_KEY'] == partition_value].copy()
            )
            module.read_sql_dataframe = lambda *_args, **_kwargs: object()
            module.build_measurement_export_dataframe = lambda *_args, **_kwargs: measurement_df
            module.create_measurement_formats = lambda *_args, **_kwargs: {'default': object(), 'border': object()}
            module.write_measurement_block = lambda *_args, **_kwargs: {'first_data_row': 0, 'last_data_row': 0}
            module.insert_measurement_chart = lambda *_args, **_kwargs: None
            module.time.perf_counter = _fake_perf_counter
            try:
                thread.add_measurements_horizontal_sheet(excel_writer=object())
            finally:
                module.read_sql_dataframe = previous_reader
                module.build_measurement_export_dataframe = previous_builder
                module.create_measurement_formats = previous_formats
                module.write_measurement_block = previous_write_block
                module.insert_measurement_chart = previous_insert_chart
                module.fetch_partition_values = previous_fetch_partition_values
                module.fetch_partition_header_counts = previous_fetch_partition_header_counts
                module.load_measurement_export_partition_dataframe = previous_load_measurement_partition
                module.time.perf_counter = previous_perf_counter

        detailed_labels = [text for text in labels if text.startswith('Building measurement sheets...')]
        self.assertTrue(detailed_labels)
        self.assertTrue(any('Ref 1/2' in text for text in detailed_labels))
        self.assertTrue(any('Ref 2/2' in text for text in detailed_labels))
        self.assertTrue(all('Headers remaining ' in text for text in detailed_labels))
        self.assertTrue(all(text.count('\n') >= 2 for text in detailed_labels))

    def test_add_measurements_creates_summary_tab_immediately_after_each_reference_tab(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
        previous_reader = module.read_sql_dataframe
        previous_builder = module.build_measurement_export_dataframe
        previous_formats = module.create_measurement_formats
        previous_write_block = module.write_measurement_block
        previous_insert_chart = module.insert_measurement_chart
        previous_fetch_partition_values = module.fetch_partition_values
        previous_fetch_partition_header_counts = module.fetch_partition_header_counts
        previous_load_measurement_partition = module.load_measurement_export_partition_dataframe

        class _FakeWorksheet:
            def set_column(self, *_args, **_kwargs):
                return None

            def freeze_panes(self, *_args, **_kwargs):
                return None

        class _RecordingWorkbook:
            def __init__(self):
                self.added_sheet_names = []

            def add_worksheet(self, name):
                self.added_sheet_names.append(name)
                return _FakeWorksheet()

        class _Backend:
            def __init__(self, workbook):
                self._workbook = workbook

            def get_workbook(self, _excel_writer):
                return self._workbook

            def list_sheet_names(self, _excel_writer):
                return set(self._workbook.added_sheet_names)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(generate_summary_sheet=True),
            )
            thread = ExportDataThread(request)
            thread._export_df_cache = object()
            thread._export_df_column_order = ()
            workbook = _RecordingWorkbook()
            thread._active_backend = _Backend(workbook)
            thread.update_progress.connect(lambda *_: None)
            thread.update_label.connect(lambda *_: None)

            measurement_df = self._build_multi_header_measurement_dataframe()
            module.fetch_partition_values = lambda *_args, **_kwargs: ['reference:REF_A', 'reference:REF_B']
            module.fetch_partition_header_counts = lambda *_args, **_kwargs: {'reference:REF_A': 3, 'reference:REF_B': 3}
            module.load_measurement_export_partition_dataframe = (
                lambda _db, _query, partition_value, **_kwargs: measurement_df[measurement_df['EXPORT_PARTITION_KEY'] == partition_value].copy()
            )
            module.read_sql_dataframe = lambda *_args, **_kwargs: object()
            module.build_measurement_export_dataframe = lambda *_args, **_kwargs: measurement_df
            module.create_measurement_formats = lambda *_args, **_kwargs: {'default': object(), 'border': object()}
            module.write_measurement_block = lambda *_args, **_kwargs: {'first_data_row': 0, 'last_data_row': 0}
            module.insert_measurement_chart = lambda *_args, **_kwargs: None
            thread.summary_sheet_fill = lambda *_args, **_kwargs: None
            try:
                thread.add_measurements_horizontal_sheet(excel_writer=object())
            finally:
                module.read_sql_dataframe = previous_reader
                module.build_measurement_export_dataframe = previous_builder
                module.create_measurement_formats = previous_formats
                module.write_measurement_block = previous_write_block
                module.insert_measurement_chart = previous_insert_chart
                module.fetch_partition_values = previous_fetch_partition_values
                module.fetch_partition_header_counts = previous_fetch_partition_header_counts
                module.load_measurement_export_partition_dataframe = previous_load_measurement_partition

        self.assertEqual(
            workbook.added_sheet_names,
            ['REF_A', 'REF_A_summary', 'REF_B', 'REF_B_summary'],
        )

    def test_add_measurements_applies_default_column_formatting_through_last_generated_block_column(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
        previous_formats = module.create_measurement_formats
        previous_write_block = module.write_measurement_block
        previous_insert_chart = module.insert_measurement_chart
        previous_fetch_partition_header_counts = module.fetch_partition_header_counts

        class _RecordingWorksheet:
            def __init__(self):
                self.set_column_calls = []

            def set_column(self, first_col, last_col, width=None, cell_format=None, options=None):
                self.set_column_calls.append((first_col, last_col, width, cell_format, options))

            def freeze_panes(self, *_args, **_kwargs):
                return None

        class _RecordingWorkbook:
            def __init__(self):
                self.added_sheet_names = []
                self.worksheets = {}

            def add_worksheet(self, name):
                worksheet = _RecordingWorksheet()
                self.added_sheet_names.append(name)
                self.worksheets[name] = worksheet
                return worksheet

        class _Backend:
            def __init__(self, workbook):
                self._workbook = workbook

            def get_workbook(self, _excel_writer):
                return self._workbook

            def list_sheet_names(self, _excel_writer):
                return set(self._workbook.added_sheet_names)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(generate_summary_sheet=False),
            )
            thread = ExportDataThread(request)
            thread._export_df_cache = object()
            thread._export_df_column_order = ()
            workbook = _RecordingWorkbook()
            thread._active_backend = _Backend(workbook)
            thread.update_progress.connect(lambda *_: None)
            thread.update_label.connect(lambda *_: None)

            header_count = 16
            headers = [f'H{idx:02d}' for idx in range(1, header_count + 1)]
            measurement_df = pd.DataFrame(
                {
                    'REFERENCE': ['REF_A'] * header_count,
                    'HEADER - AX': headers,
                    'NOM': [10.0] * header_count,
                    '+TOL': [1.0] * header_count,
                    '-TOL': [-1.0] * header_count,
                    'BONUS': [0.0] * header_count,
                    'MEAS': [10.0] * header_count,
                    'DATE': ['2024-01-01'] * header_count,
                    'SAMPLE_NUMBER': ['1'] * header_count,
                }
            )

            module.fetch_partition_header_counts = lambda *_args, **_kwargs: {'REF_A': header_count}
            thread._iter_reference_partitions = lambda: iter([('REF_A', measurement_df.copy())])
            module.create_measurement_formats = lambda *_args, **_kwargs: {'default': object(), 'border': object()}
            module.write_measurement_block = lambda *_args, **_kwargs: {'first_data_row': 0, 'last_data_row': 0}
            module.insert_measurement_chart = lambda *_args, **_kwargs: None
            try:
                thread.add_measurements_horizontal_sheet(excel_writer=object())
            finally:
                module.create_measurement_formats = previous_formats
                module.write_measurement_block = previous_write_block
                module.insert_measurement_chart = previous_insert_chart
                module.fetch_partition_header_counts = previous_fetch_partition_header_counts

        worksheet = workbook.worksheets['REF_A']
        first_set_column = worksheet.set_column_calls[0]
        self.assertEqual(first_set_column[0], 0)
        self.assertEqual(first_set_column[1], (header_count * 5) - 1)

    def test_summary_sheet_fill_populates_iqr_slot_for_each_header_when_deferred_charts_enabled(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['defer_non_essential_charts'] = True

        worksheet = _FakeSummaryWorksheet()
        headers = {
            'H1': pd.DataFrame(
                {
                    'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                    'NOM': [10.0] * 6,
                    '+TOL': [0.2] * 6,
                    '-TOL': [-0.2] * 6,
                    'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                    'DATE': ['2024-01-01'] * 6,
                }
            ),
            'H2': pd.DataFrame(
                {
                    'MEAS': [5.1, 5.2, 5.0, 5.15, 5.25, 5.18],
                    'NOM': [5.1] * 6,
                    '+TOL': [0.3] * 6,
                    '-TOL': [-0.3] * 6,
                    'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                    'DATE': ['2024-01-02'] * 6,
                }
            ),
        }

        for index, (header, header_group) in enumerate(headers.items(), start=1):
            thread.summary_sheet_fill(worksheet, header, header_group, col=index * 5)

        inserted_positions = set(worksheet.inserted_images)
        expected_iqr_positions = {
            build_summary_image_anchor_plan(index * 5)['iqr']
            for index in range(1, len(headers) + 1)
        }

        self.assertTrue(expected_iqr_positions.issubset(inserted_positions))
        self.assertEqual(len(expected_iqr_positions), 2)


    def test_summary_sheet_fill_includes_histogram_and_trend_slots_without_palette_key_errors(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)

        worksheet = _FakeSummaryWorksheet()
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                'DATE': ['2024-01-01', '2024-01-02', '2024-01-03', '2024-01-04', '2024-01-05', '2024-01-06'],
            }
        )

        thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        inserted_positions = set(worksheet.inserted_images)
        panel_slots = build_summary_image_anchor_plan(5)

        self.assertIn(panel_slots['histogram'], inserted_positions)
        self.assertIn(panel_slots['trend'], inserted_positions)

    def test_summary_sheet_fill_scales_distribution_slot_when_distribution_span_grows(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, _path, options):
                self.inserted_images.append((row, col, options))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution', 'iqr'}
        thread.violin_plot_min_samplesize = 1

        # Force a larger calculated span for extended charts to emulate a wide
        # categorical export and verify iqr placement advances accordingly.
        thread._resolve_chart_cell_span = lambda _fig, **_kwargs: {'col_span': 14, 'row_span': 1}

        worksheet = _FakeSummaryWorksheet()
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        panel_slots = build_summary_image_anchor_plan(5)
        inserted = worksheet.inserted_images
        self.assertEqual(inserted[0][:2], panel_slots['distribution'])
        self.assertEqual(inserted[1][:2], panel_slots['iqr'])
        self.assertLess(inserted[0][2]['x_scale'], 1.0)
        self.assertEqual(inserted[0][2]['x_scale'], inserted[0][2]['y_scale'])

    def test_summary_sheet_fill_iqr_finalizes_layout_after_scaled_ylim_applied(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'iqr'}

        observed_ylims = []
        previous_finalize = export_thread_module.finalize_extended_chart_layout
        previous_scale = export_thread_module.compute_scaled_y_limits

        def _capture_finalize(_fig, ax, **_kwargs):
            observed_ylims.append(tuple(float(v) for v in ax.get_ylim()))

        export_thread_module.finalize_extended_chart_layout = _capture_finalize
        export_thread_module.compute_scaled_y_limits = lambda _limits, _scale: (123.0, 456.0)
        try:
            header_group = pd.DataFrame(
                {
                    'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                    'NOM': [10.0] * 6,
                    '+TOL': [0.2] * 6,
                    '-TOL': [-0.2] * 6,
                    'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                    'DATE': ['2024-01-01'] * 6,
                }
            )

            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.finalize_extended_chart_layout = previous_finalize
            export_thread_module.compute_scaled_y_limits = previous_scale

        self.assertIn((123.0, 456.0), observed_ylims)

    def test_apply_bottleneck_optimizations_preserves_trend_for_normal_runs(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._stage_timings.update(
            {
                'chart_rendering': 70.0,
                'transform_grouping': 20.0,
                'worksheet_writes': 10.0,
            }
        )

        thread._apply_bottleneck_optimizations()

        self.assertTrue(thread._optimization_toggles['defer_non_essential_charts'])
        self.assertEqual(
            thread._optimization_toggles['summary_sheet_minimum_charts'],
            {'distribution', 'iqr', 'histogram', 'trend'},
        )
        self.assertTrue(thread._summary_chart_required('iqr'))
        self.assertTrue(thread._summary_chart_required('trend'))

    def test_apply_bottleneck_optimizations_can_skip_trend_when_opted_in(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(
                generate_summary_sheet=True,
                allow_non_essential_chart_skipping=True,
            ),
        )
        thread = ExportDataThread(request)
        thread._stage_timings.update(
            {
                'chart_rendering': 70.0,
                'transform_grouping': 20.0,
                'worksheet_writes': 10.0,
            }
        )

        thread._apply_bottleneck_optimizations()

        self.assertTrue(thread._optimization_toggles['defer_non_essential_charts'])
        self.assertEqual(thread._optimization_toggles['summary_sheet_minimum_charts'], {'distribution', 'iqr', 'histogram'})
        self.assertFalse(thread._summary_chart_required('trend'))

    def test_export_observability_summary_preserves_payload_shape_and_keys(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._stage_timings.update(
            {
                'chart_payload_preparation': 2.0,
                'chart_rendering': 3.0,
                'worksheet_writes': 4.0,
            }
        )
        thread._record_chart_render_timing('distribution', 0.4, backend='matplotlib')
        thread._record_chart_render_timing('histogram', 0.2, backend='native')

        with mock.patch('metroliza.exporting.export_data_thread.fetch_partition_header_counts', return_value={'REF-A': 80}):
            summary = thread.build_export_observability_summary(high_header_threshold=64)

        self.assertIn('stage_timings_s', summary)
        self.assertIn('chart_backend_distribution', summary)
        self.assertIn('per_chart_type_timing_medians_s', summary)
        self.assertIn('per_chart_type_runtime_totals_s', summary)
        self.assertIn('per_chart_type_backend_distribution', summary)
        self.assertIn('high_header_cardinality_scenario', summary)
        self.assertEqual(summary['stage_timings_s']['chart_payload_preparation'], 2.0)
        self.assertEqual(summary['chart_backend_distribution']['counts']['native'], 1)
        self.assertEqual(summary['chart_backend_distribution']['counts']['matplotlib'], 1)
        self.assertIn('distribution', summary['per_chart_type_timing_medians_s'])
        self.assertIn('histogram', summary['per_chart_type_timing_medians_s'])
        self.assertGreater(summary['per_chart_type_runtime_totals_s']['distribution'], 0.0)
        self.assertEqual(summary['per_chart_type_backend_distribution']['histogram']['counts']['native'], 1)
        self.assertTrue(summary['high_header_cardinality_scenario']['detected'])
        self.assertEqual(summary['high_header_cardinality_scenario']['max_headers_per_partition'], 80)

    def test_html_dashboard_write_timings_are_recorded_in_export_metadata(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            dashboard_file = Path(tmpdir) / 'out_dashboard.html'
            dashboard_file.write_text('<html></html>', encoding='utf-8')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=str(Path(tmpdir) / 'out.xlsx')),
                options=ExportOptions(generate_html_dashboard=True),
            )
            thread = ExportDataThread(request)
            dashboard_timings = {
                'plotly_spec_generation': 1.5,
                'image_asset_writes': 0.2,
                'plotly_runtime_asset': 0.3,
                'html_rendering': 0.4,
                'html_write': 0.1,
                'total': 2.5,
            }

            with mock.patch(
                'metroliza.exporting.export_data_thread.write_dashboard_safely',
                return_value={
                    'html_dashboard_path': str(dashboard_file),
                    'html_dashboard_assets_path': str(Path(tmpdir) / 'out_dashboard_assets'),
                    'html_dashboard_chart_count': 4,
                    'html_dashboard_plotly_spec_count': 3,
                    'html_dashboard_embedded_plotly_spec_count': 3,
                    'html_dashboard_plotly_serialized_json_bytes': 1234,
                    'html_dashboard_embedded_plotly_serialized_json_bytes': 1234,
                    'html_dashboard_html_bytes': 5678,
                    'html_dashboard_timings_s': dashboard_timings,
                },
            ):
                progress_values = []
                emitted_labels = []
                thread.update_progress.connect(lambda value: progress_values.append(value))
                thread.update_label.connect(lambda text: emitted_labels.append(text))
                thread._write_html_dashboard_if_requested()

            self.assertEqual(thread._stage_timings['html_dashboard_plotly_spec_generation'], 1.5)
            self.assertEqual(thread._stage_timings['html_dashboard_asset_writes'], 0.5)
            self.assertEqual(thread._stage_timings['html_dashboard_html_rendering'], 0.4)
            self.assertEqual(thread._stage_timings['html_dashboard_html_write'], 0.1)
            self.assertEqual(thread._stage_timings['html_dashboard_total'], 2.5)
            self.assertEqual(thread._stage_timings['dashboard_finalization'], 2.5)
            self.assertEqual(thread.completion_metadata['html_dashboard_timings_s'], dashboard_timings)
            self.assertEqual(thread.completion_metadata['dashboard_finalization_s'], 2.5)
            self.assertEqual(thread.completion_metadata['html_dashboard_plotly_spec_count'], 3)
            self.assertEqual(thread.completion_metadata['html_dashboard_html_bytes'], 5678)
            self.assertTrue(any('Writing HTML dashboard...' in label for label in emitted_labels))
            self.assertTrue(progress_values)
            self.assertLess(max(progress_values), 100)

    def test_html_only_dashboard_write_failure_aborts_without_completed_signal(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            dashboard_file = Path(tmpdir) / 'dashboard.html'
            db_file = Path(tmpdir) / 'reports.db'
            request = ExportRequest(
                paths=AppPaths(db_file=str(db_file), html_dashboard_file=str(dashboard_file)),
                options=ExportOptions(export_target='html_dashboard'),
            )
            thread = ExportDataThread(request)

            class _Backend:
                def run(self, _thread):
                    return True

            thread.get_export_backend = lambda: _Backend()
            emitted = []
            errors = []
            finished = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.error_occurred.connect(lambda message: errors.append(message))
            thread.completed.connect(lambda: finished.append('finished'))

            with mock.patch(
                'metroliza.exporting.export_data_thread._write_export_html_dashboard',
                side_effect=RuntimeError('renderer exploded'),
            ):
                thread.run()

            self.assertEqual(finished, [])
            self.assertFalse(any('Export completed successfully.' in label for label in emitted))
            self.assertTrue(any('HTML dashboard export failed.' in label for label in emitted))
            self._assert_safe_failed_export(
                thread, errors, stage='html_generation', raw_detail='renderer exploded',
            )

    def test_excel_backend_records_workbook_close_timing_and_status(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _Backend(ExcelExportBackend):
            def create_temporary_workbook_path(self, _excel_file):
                return Path('temporary.xlsx')

            def create_writer(self, _excel_file):
                return object()

            def close_writer(self, _writer):
                return None

            def replace_workbook(self, _temp_path, _target_path):
                return None

            def remove_temporary_workbook(self, _temp_path):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(),
        )
        thread = ExportDataThread(request)
        thread.run_export_pipeline = lambda _writer: True

        labels = []
        progress_values = []
        thread.update_label.connect(lambda text: labels.append(text))
        thread.update_progress.connect(lambda value: progress_values.append(value))

        with mock.patch('metroliza.exporting.export_backends.publish_output'):
            self.assertTrue(_Backend().run(thread))

        self.assertIn('workbook_close', thread._stage_timings)
        self.assertGreaterEqual(thread._stage_timings['workbook_close'], 0.0)
        self.assertEqual(
            thread.completion_metadata['workbook_close_s'],
            thread._stage_timings['workbook_close'],
        )
        self.assertTrue(any('Finalizing workbook...' in label for label in labels))
        self.assertTrue(progress_values)
        self.assertLess(max(progress_values), 100)

    def test_export_observability_summary_handles_header_count_lookup_failures(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)

        with mock.patch('metroliza.exporting.export_data_thread.fetch_partition_header_counts', side_effect=RuntimeError('db unavailable')):
            summary = thread.build_export_observability_summary(high_header_threshold=32)

        high_header = summary['high_header_cardinality_scenario']
        self.assertFalse(high_header['detected'])
        self.assertEqual(high_header['max_headers_per_partition'], 0)
        self.assertEqual(high_header['timings_s'], {})

    def test_summary_sheet_fill_deferred_mode_still_renders_trend_by_default(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['defer_non_essential_charts'] = True
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution', 'iqr', 'histogram', 'trend'}

        worksheet = _FakeSummaryWorksheet()
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        inserted_positions = set(worksheet.inserted_images)
        panel_slots = build_summary_image_anchor_plan(5)
        self.assertEqual(
            inserted_positions,
            {
                panel_slots['distribution'],
                panel_slots['iqr'],
                panel_slots['histogram'],
                panel_slots['trend'],
            },
        )


    def test_run_initializes_and_shuts_down_shared_chart_executor_once_when_enabled(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['enable_chart_multiprocessing'] = True

        class _Backend:
            def run(self, _thread):
                return True

        thread.get_export_backend = lambda: _Backend()
        thread.update_label.connect(lambda *_: None)
        thread.update_progress.connect(lambda *_: None)
        thread.completed.connect(lambda: None)

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['ProcessPoolExecutor'])
        previous_executor = module.ProcessPoolExecutor

        calls = {'init': 0, 'shutdown': 0}

        class _FakeExecutor:
            def __init__(self, *args, **kwargs):
                calls['init'] += 1

            def shutdown(self, wait=True):
                calls['shutdown'] += 1

        module.ProcessPoolExecutor = _FakeExecutor
        try:
            thread.run()
        finally:
            module.ProcessPoolExecutor = previous_executor

        self.assertEqual(calls['init'], 1)
        self.assertEqual(calls['shutdown'], 1)
        self.assertIsNone(thread._chart_executor)

    def test_summary_sheet_fill_uses_executor_precompute_for_large_original_groups_in_non_native_mode(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        class _ImmediateFuture:
            def __init__(self, value):
                self._value = value

            def result(self):
                return self._value

        class _RecordingExecutor:
            def __init__(self):
                self.calls = []

            def submit(self, fn, *args, **kwargs):
                self.calls.append((fn.__name__, args, kwargs))
                return _ImmediateFuture(fn(*args, **kwargs))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        executor = _RecordingExecutor()
        thread._chart_executor = executor

        worksheet = _FakeSummaryWorksheet()
        row_count = 2600
        header_group = pd.DataFrame(
            {
                'MEAS': [10.0 + (idx % 9) * 0.01 for idx in range(row_count)],
                'NOM': [10.0] * row_count,
                '+TOL': [0.2] * row_count,
                '-TOL': [-0.2] * row_count,
                'SAMPLE_NUMBER': [str(idx + 1) for idx in range(row_count)],
                'DATE': ['2024-01-01'] * row_count,
            }
        )

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_chart_backend_available', return_value=False),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'),
        ):
            thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        self.assertEqual(len(executor.calls), 2)
        sampled_limit = thread._chart_sample_limit()
        self.assertLessEqual(len(executor.calls[0][1][0]), sampled_limit)
        self.assertEqual(len(executor.calls[0][1][0]), len(executor.calls[1][1][0]))

    def test_summary_sheet_fill_precomputes_distribution_fit_when_native_backend_is_selected_for_histogram(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        class _ImmediateFuture:
            def __init__(self, value):
                self._value = value

            def result(self):
                return self._value

        class _RecordingExecutor:
            def __init__(self):
                self.calls = []

            def submit(self, fn, *args, **kwargs):
                self.calls.append((fn.__name__, args, kwargs))
                return _ImmediateFuture(fn(*args, **kwargs))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        executor = _RecordingExecutor()
        thread._chart_executor = executor

        worksheet = _FakeSummaryWorksheet()
        row_count = 2600
        header_group = pd.DataFrame(
            {
                'MEAS': [10.0 + (idx % 9) * 0.01 for idx in range(row_count)],
                'NOM': [10.0] * row_count,
                '+TOL': [0.2] * row_count,
                '-TOL': [-0.2] * row_count,
                'SAMPLE_NUMBER': [str(idx + 1) for idx in range(row_count)],
                'DATE': ['2024-01-01'] * row_count,
            }
        )

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_chart_backend_available', return_value=True),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='native'),
        ):
            thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        call_names = [name for name, _args, _kwargs in executor.calls]
        self.assertEqual(call_names.count('fit_measurement_distribution'), 1)
        self.assertEqual(call_names.count('build_trend_plot_payload'), 1)

    def test_summary_sheet_fill_falls_back_to_in_process_when_executor_submit_fails(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        class _BrokenExecutor:
            def submit(self, *_args, **_kwargs):
                raise RuntimeError('executor unavailable')

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_executor = _BrokenExecutor()

        worksheet = _FakeSummaryWorksheet()
        row_count = 2600
        header_group = pd.DataFrame(
            {
                'MEAS': [10.0 + (idx % 9) * 0.01 for idx in range(row_count)],
                'NOM': [10.0] * row_count,
                '+TOL': [0.2] * row_count,
                '-TOL': [-0.2] * row_count,
                'SAMPLE_NUMBER': [str(idx + 1) for idx in range(row_count)],
                'DATE': ['2024-01-01'] * row_count,
            }
        )

        thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        panel_slots = build_summary_image_anchor_plan(5)
        inserted_positions = set(worksheet.inserted_images)
        self.assertIn(panel_slots['histogram'], inserted_positions)
        self.assertIn(panel_slots['trend'], inserted_positions)

    def test_build_iqr_plot_payload_rebuilds_safe_fallback_on_length_mismatch(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)

        sampled_group = pd.DataFrame({'MEAS': [1.0, 2.0, 3.0]})
        labels = ['A', 'B']
        values = [[1.0, 2.0]]

        iqr_labels, iqr_values = thread._build_iqr_plot_payload(labels, values, sampled_group)

        self.assertEqual(iqr_labels, ['All'])
        self.assertEqual(iqr_values, [[1.0, 2.0, 3.0]])

    def test_build_iqr_plot_payload_aggregates_ungrouped_samples_into_single_box(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)

        sampled_group = pd.DataFrame({'MEAS': [1.0, '2.0', None, 3.5]})
        labels = ['1', '2', '3']
        values = [[1.0], [2.0], [3.5]]

        iqr_labels, iqr_values = thread._build_iqr_plot_payload(
            labels,
            values,
            sampled_group,
            grouping_active=False,
        )

        self.assertEqual(iqr_labels, ['All'])
        self.assertEqual(iqr_values, [[1.0, 2.0, 3.5]])

    def test_build_iqr_plot_payload_uses_row_table_column_membership(self):
        from metroliza.analytics.row_table import RowTable

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        sampled_group = RowTable(
            rows=((1.0,), ('2.0',), (None,), (3.5,)),
            columns=('MEAS',),
        )

        iqr_labels, iqr_values = thread._build_iqr_plot_payload(
            ['1', '2', '3'],
            [[1.0], [2.0], [3.5]],
            sampled_group,
            grouping_active=False,
        )

        self.assertEqual(iqr_labels, ['All'])
        self.assertEqual(iqr_values, [[1.0, 2.0, 3.5]])

    def test_grouped_summary_scatter_payload_appends_group_sample_sizes_to_labels(self):
        import pandas as pd

        header_group = pd.DataFrame(
            {
                'GROUP': ['A', 'A', 'B', 'B', 'B'],
                'MEAS': [1.0, 2.0, 5.0, 5.5, 6.0],
            }
        )

        _x, _y, labels = ExportDataThread._build_grouped_summary_scatter_payload(
            header_group,
            'GROUP',
            grouping_active=True,
        )

        self.assertEqual(labels, ['A (n=2)', 'B (n=3)'])

    def test_build_iqr_plot_payload_keeps_group_labels_dense_when_grouping_active(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)

        sampled_group = pd.DataFrame({'MEAS': [1.0, 2.0, 3.0, 4.0]})
        labels = ['G1', 'G1', 'G2', 'G2']
        values = [[1.0, 2.0], [3.0, 4.0], [2.0, 2.5], [3.5, 3.8]]

        iqr_labels, iqr_values = thread._build_iqr_plot_payload(
            labels,
            values,
            sampled_group,
            grouping_active=True,
        )

        self.assertEqual(iqr_labels, ['G1', 'G1', 'G2', 'G2'])
        self.assertEqual(iqr_values, values)

    def test_build_iqr_plot_payload_normalizes_grouped_scalar_series(self):
        import pandas as pd

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)

        sampled_group = pd.DataFrame({'MEAS': [1.0, 2.0, 3.5]})

        iqr_labels, iqr_values = thread._build_iqr_plot_payload(
            ['G1', 'G2', 'G3'],
            [1.0, '2.0', 3.5],
            sampled_group,
            grouping_active=True,
        )

        self.assertEqual(iqr_labels, ['G1', 'G2', 'G3'])
        self.assertEqual(iqr_values, [[1.0], [2.0], [3.5]])

    def test_render_iqr_boxplot_normalizes_mismatched_inputs_without_raising(self):
        import matplotlib.pyplot as plt

        module = __import__('metroliza.exporting.export_data_thread', fromlist=['render_iqr_boxplot'])
        fig, ax = plt.subplots(figsize=(4, 3))
        try:
            module.render_iqr_boxplot(ax, values=[[1, 2, 3], [4, 5, 6]], labels=['One'])
        finally:
            plt.close(fig)

    def test_render_iqr_boxplot_normalizes_scalar_inputs_without_raising(self):
        import matplotlib.pyplot as plt

        from metroliza.exporting.export_data_thread import render_iqr_boxplot

        fig, ax = plt.subplots(figsize=(4, 3))
        try:
            render_iqr_boxplot(ax, values=[1, 2, 3], labels=['A', 'B', 'C'])
        finally:
            plt.close(fig)

    def test_summary_sheet_fill_can_render_violin_false_completes_without_raising(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread.violin_plot_min_samplesize = 10

        worksheet = _FakeSummaryWorksheet()
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '1', '2', '2', '3', '3'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        panel_slots = build_summary_image_anchor_plan(5)
        inserted_positions = set(worksheet.inserted_images)
        self.assertIn(panel_slots['distribution'], inserted_positions)
        self.assertIn(panel_slots['iqr'], inserted_positions)

    def test_summary_sheet_fill_normalizes_scalar_iqr_payload_without_warning(self):
        import pandas as pd

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'iqr'}
        thread._build_iqr_plot_payload = lambda *_args, **_kwargs: (
            ['A', 'B', 'C'],
            [1, 2, 3],
        )

        worksheet = _FakeSummaryWorksheet()
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        with mock.patch(
            'metroliza.exporting.export_data_thread.resolve_iqr_renderer_backend',
            return_value='matplotlib',
        ):
            thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        panel_slots = build_summary_image_anchor_plan(5)
        self.assertIn(panel_slots['iqr'], set(worksheet.inserted_images))
        self.assertFalse(thread._summary_sheet_failed)
        self.assertNotIn('summary_sheet_warnings', thread.completion_metadata)

    def test_summary_sheet_fill_records_recoverable_warning_without_error_signal(self):
        import pandas as pd

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'iqr'}
        errors = []
        labels = []
        thread.error_occurred.connect(lambda message: errors.append(message))
        thread.update_label.connect(lambda message: labels.append(message))

        def _raise_iqr_payload(*_args, **_kwargs):
            raise TypeError("'int' object is not iterable")

        thread._build_iqr_plot_payload = _raise_iqr_payload
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)

        self.assertEqual(errors, [])
        self.assertTrue(thread._summary_sheet_failed)
        self.assertTrue(any('one summary chart could not' in label.lower() for label in labels))
        self.assertIn('summary_sheet_warnings', thread.completion_metadata)
        self.assertIn('(iqr)', thread.completion_metadata['summary_sheet_warnings'][0])
        self.assertNotIn("'int' object is not iterable", thread.completion_metadata['summary_sheet_warnings'][0])
        self.assertIn(
            "'int' object is not iterable",
            thread.completion_metadata['summary_sheet_warning_details'][0]['exception_message'],
        )

    def test_summary_sheet_fill_row_table_renders_violin_iqr_and_later_charts(self):
        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.analytics.row_table import RowTable

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.inserted_images = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, *_args, **_kwargs):
                self.inserted_images.append((row, col))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread.violin_plot_min_samplesize = 2
        chart_calls = []

        def _capture_chart(_fig, mode='workbook', *, chart_type=None, native_payload=None):
            chart_calls.append(chart_type)
            return types.SimpleNamespace(png_bytes=b'png', backend='matplotlib')

        thread._save_summary_chart = _capture_chart
        measurements = (9.9, 10.0, 10.2, 10.1, 10.05, 9.95)
        header_group = RowTable(
            rows=tuple(
                (value, 10.0, 0.2, -0.2, str(index), '2024-01-01')
                for index, value in enumerate(measurements, start=1)
            ),
            columns=('MEAS', 'NOM', '+TOL', '-TOL', 'SAMPLE_NUMBER', 'DATE'),
        )

        with (
            mock.patch.object(
                export_thread_module,
                'resolve_distribution_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'resolve_iqr_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'resolve_chart_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'resolve_trend_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'render_violin',
                wraps=export_thread_module.render_violin,
            ) as render_violin_mock,
            mock.patch.object(
                export_thread_module,
                'render_iqr_boxplot',
                wraps=export_thread_module.render_iqr_boxplot,
            ) as render_iqr_mock,
        ):
            thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)

        self.assertTrue(render_violin_mock.called)
        self.assertTrue(render_iqr_mock.called)
        self.assertEqual(chart_calls, ['distribution', 'iqr', 'histogram', 'trend'])
        self.assertFalse(thread._summary_sheet_failed)

    def test_summary_sheet_chart_failure_does_not_suppress_later_charts_or_headers(self):
        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.analytics.row_table import RowTable

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread.violin_plot_min_samplesize = 2
        chart_calls = []

        def _capture_chart(_fig, mode='workbook', *, chart_type=None, native_payload=None):
            chart_calls.append(chart_type)
            return types.SimpleNamespace(png_bytes=b'png', backend='matplotlib')

        original_iqr_payload = thread._build_iqr_plot_payload
        iqr_calls = 0

        def _fail_first_iqr(*args, **kwargs):
            nonlocal iqr_calls
            iqr_calls += 1
            if iqr_calls == 1:
                raise TypeError("'int' object is not iterable")
            return original_iqr_payload(*args, **kwargs)

        thread._save_summary_chart = _capture_chart
        thread._build_iqr_plot_payload = _fail_first_iqr
        measurements = (9.9, 10.0, 10.2, 10.1, 10.05, 9.95)
        header_group = RowTable(
            rows=tuple(
                (value, 10.0, 0.2, -0.2, str(index), '2024-01-01')
                for index, value in enumerate(measurements, start=1)
            ),
            columns=('MEAS', 'NOM', '+TOL', '-TOL', 'SAMPLE_NUMBER', 'DATE'),
        )

        with (
            mock.patch.object(
                export_thread_module,
                'resolve_distribution_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'resolve_iqr_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'resolve_chart_renderer_backend',
                return_value='matplotlib',
            ),
            mock.patch.object(
                export_thread_module,
                'resolve_trend_renderer_backend',
                return_value='matplotlib',
            ),
        ):
            thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
            thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H2', header_group, col=10)

        self.assertEqual(
            chart_calls,
            [
                'distribution',
                'histogram',
                'trend',
                'distribution',
                'iqr',
                'histogram',
                'trend',
            ],
        )
        self.assertTrue(thread._summary_sheet_failed)
        self.assertEqual(len(thread.completion_metadata['summary_sheet_warnings']), 1)
        self.assertIn('H1 (iqr)', thread.completion_metadata['summary_sheet_warnings'][0])

    def test_summary_sheet_distribution_scatter_fallback_uses_sample_numbers_when_grouped(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution'}
        thread.violin_plot_min_samplesize = 3

        header_group = pd.DataFrame(
            {
                'MEAS': [9.95, 10.0, 10.2, 10.1, 10.05],
                'NOM': [10.0] * 5,
                '+TOL': [0.2] * 5,
                '-TOL': [-0.2] * 5,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5'],
                'DATE': ['2024-01-01'] * 5,
            }
        )
        grouped_header = header_group.assign(GROUP=['A', 'A', 'B', 'B', 'C'])
        thread._prepared_grouping_df = pd.DataFrame()
        thread._apply_group_assignments = (
            lambda hg, _gd, **_kwargs: (grouped_header.copy(), True)
        )

        captured = {}
        original_apply_labels = export_thread_module.apply_shared_x_axis_label_strategy
        try:
            def _capture_labels(_ax, labels, **kwargs):
                captured['labels'] = list(labels)
                captured['positions'] = list(kwargs.get('positions') or [])
                return None

            export_thread_module.apply_shared_x_axis_label_strategy = _capture_labels

            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.apply_shared_x_axis_label_strategy = original_apply_labels

        self.assertEqual(captured['labels'], ['1', '2', '3', '4', '5'])
        self.assertEqual(captured['positions'], [1.0, 2.0, 3.0, 4.0, 5.0])

    def test_summary_sheet_distribution_scatter_fallback_non_grouped_sample_number_labels(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution'}
        thread.violin_plot_min_samplesize = 10

        header_group = pd.DataFrame(
            {
                'MEAS': [9.95, 10.0, 10.2, 10.1, 10.05, 10.02],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '1', '2', '2', '3', '3'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        captured = {}
        original_apply_labels = export_thread_module.apply_shared_x_axis_label_strategy
        try:
            def _capture_labels(_ax, labels, **kwargs):
                captured['labels'] = list(labels)
                captured['positions'] = list(kwargs.get('positions') or [])
                return None

            export_thread_module.apply_shared_x_axis_label_strategy = _capture_labels

            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.apply_shared_x_axis_label_strategy = original_apply_labels

        self.assertEqual(captured['labels'], ['1', '', '2', '', '3', ''])
        self.assertEqual(captured['positions'], [1.0, 1.0, 2.0, 2.0, 3.0, 3.0])

    def test_summary_sheet_distribution_ungrouped_high_n_renders_single_violin_series(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True, generate_html_dashboard=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution'}
        thread.violin_plot_min_samplesize = 78

        captured_payloads = []

        def _capture_summary_chart(_fig, mode='workbook', *, chart_type=None, native_payload=None):
            if chart_type == 'distribution':
                captured_payloads.append(dict(native_payload or {}))
            return type("Result", (), {"png_bytes": b"distribution-bytes", "backend": "native"})()

        thread._save_summary_chart = _capture_summary_chart
        header_group = pd.DataFrame(
            {
                'REFERENCE': ['R1'] * 78,
                'HEADER': ['Diameter'] * 78,
                'AX': ['X'] * 78,
                'MEAS': [10.0 + (index * 0.01) for index in range(78)],
                'NOM': [10.0] * 78,
                '+TOL': [0.2] * 78,
                '-TOL': [-0.2] * 78,
                'SAMPLE_NUMBER': [str(index + 1) for index in range(78)],
                'DATE': ['2024-01-01'] * 78,
            }
        )

        with mock.patch('metroliza.exporting.export_data_thread.resolve_distribution_renderer_backend', return_value='native'):
            thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'Diameter / X', header_group, col=5)

        self.assertEqual(len(captured_payloads), 1)
        payload = captured_payloads[0]
        self.assertEqual(payload['render_mode'], 'violin')
        self.assertEqual(payload['labels'], ['All'])
        self.assertEqual([len(series) for series in payload['series']], [78])
        self.assertEqual(payload['x_label'], 'Measurement set')
        self.assertEqual(payload['y_label'], 'Measurement')
        self.assertEqual(len(thread._html_dashboard_sections), 1)
        section = thread._html_dashboard_sections[0]
        self.assertEqual(section['sample_size'], 78)
        self.assertEqual(section['charts'][0]['payload']['render_mode'], 'violin')
        self.assertEqual(section['charts'][0]['note'], 'Violin distribution view')

    def test_summary_sheet_html_sections_keep_characteristic_sample_sizes_separate(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True, generate_html_dashboard=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution'}
        thread.violin_plot_min_samplesize = 6
        thread._save_summary_chart = (
            lambda _fig, mode='workbook', *, chart_type=None, native_payload=None: type(
                "Result",
                (),
                {"png_bytes": b"distribution-bytes", "backend": "native"},
            )()
        )

        def _section_frame(header, axis, row_count):
            return pd.DataFrame(
                {
                    'REFERENCE': ['R1'] * row_count,
                    'HEADER': [header] * row_count,
                    'AX': [axis] * row_count,
                    'MEAS': [10.0 + (index * 0.01) for index in range(row_count)],
                    'NOM': [10.0] * row_count,
                    '+TOL': [0.2] * row_count,
                    '-TOL': [-0.2] * row_count,
                    'SAMPLE_NUMBER': [str(index + 1) for index in range(row_count)],
                    'DATE': ['2024-01-01'] * row_count,
                }
            )

        with mock.patch('metroliza.exporting.export_data_thread.resolve_distribution_renderer_backend', return_value='native'):
            thread.summary_sheet_fill(
                _FakeSummaryWorksheet(),
                'Diameter / X',
                _section_frame('Diameter', 'X', 25),
                col=5,
            )
            thread.summary_sheet_fill(
                _FakeSummaryWorksheet(),
                'Diameter / Y',
                _section_frame('Diameter', 'Y', 53),
                col=5,
            )

        self.assertEqual([section['sample_size'] for section in thread._html_dashboard_sections], [25, 53])
        self.assertEqual(
            [
                len(section['charts'][0]['payload']['series'][0])
                for section in thread._html_dashboard_sections
            ],
            [25, 53],
        )

    def test_summary_sheet_trend_axis_title_uses_sample_number_when_grouped(self):
        import pandas as pd

        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'trend'}

        header_group = pd.DataFrame(
            {
                'MEAS': [9.95, 10.0, 10.2, 10.1, 10.05, 10.02],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '1', '2', '2', '3', '3'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        grouped_header = header_group.assign(GROUP=['A', 'A', 'B', 'B', 'C', 'C'])
        thread._prepared_grouping_df = pd.DataFrame()

        for grouping_active, expected_label in ((False, 'Sample number'), (True, 'Sample number')):
            with self.subTest(grouping_active=grouping_active):
                if grouping_active:
                    thread._apply_group_assignments = (
                        lambda hg, _gd, **_kwargs: (grouped_header.copy(), True)
                    )
                else:
                    thread._apply_group_assignments = lambda hg, _gd, **_kwargs: (hg, False)

                captured_labels = []
                original_set_xlabel = __import__('matplotlib.axes', fromlist=['Axes']).Axes.set_xlabel

                def _capture_set_xlabel(ax, label, *args, **kwargs):
                    captured_labels.append(label)
                    return original_set_xlabel(ax, label, *args, **kwargs)

                with (
                    mock.patch('matplotlib.axes.Axes.set_xlabel', new=_capture_set_xlabel),
                    mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'),
                ):
                    thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)

                self.assertIn(expected_label, captured_labels)

    def test_summary_sheet_trend_uses_dense_labels_without_thinning(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'trend'}

        header_group = pd.DataFrame(
            {
                'MEAS': [9.95, 10.0, 10.2, 10.1, 10.05, 10.02],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '1', '2', '2', '3', '3'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        captured = {}
        original_apply_labels = export_thread_module.apply_shared_x_axis_label_strategy
        try:
            def _capture_labels(_ax, labels, **kwargs):
                captured['labels'] = list(labels)
                captured['allow_thinning'] = kwargs.get('allow_thinning')
                return None

            export_thread_module.apply_shared_x_axis_label_strategy = _capture_labels

            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.apply_shared_x_axis_label_strategy = original_apply_labels

        self.assertEqual(captured['labels'], ['1', '1', '2', '2', '3', '3'])
        self.assertFalse(captured['allow_thinning'])

    def test_summary_sheet_trend_allows_thinning_for_large_label_sets(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'trend'}

        label_count = 40
        header_group = pd.DataFrame(
            {
                'MEAS': [10.0 + (index * 0.01) for index in range(label_count)],
                'NOM': [10.0] * label_count,
                '+TOL': [0.2] * label_count,
                '-TOL': [-0.2] * label_count,
                'SAMPLE_NUMBER': [str(index + 1) for index in range(label_count)],
                'DATE': ['2024-01-01'] * label_count,
            }
        )

        captured = {}
        original_apply_labels = export_thread_module.apply_shared_x_axis_label_strategy
        try:
            def _capture_labels(_ax, labels, **kwargs):
                captured['labels'] = list(labels)
                captured['allow_thinning'] = kwargs.get('allow_thinning')
                return None

            export_thread_module.apply_shared_x_axis_label_strategy = _capture_labels

            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.apply_shared_x_axis_label_strategy = original_apply_labels

        self.assertEqual(len(captured['labels']), label_count)
        self.assertTrue(captured['allow_thinning'])


    def test_summary_sheet_distribution_scatter_fallback_draws_only_lsl_usl_reference_lines(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution'}
        thread.violin_plot_min_samplesize = 10

        header_group = pd.DataFrame(
            {
                'MEAS': [9.95, 10.0, 10.2, 10.1, 10.05, 10.02],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '1', '2', '2', '3', '3'],
                'DATE': ['2024-01-01'] * 6,
            }
        )

        captured_calls = []
        original_render_spec_lines = export_thread_module.render_spec_reference_lines
        try:
            def _capture_spec_lines(_ax, nom, lsl, usl, **kwargs):
                captured_calls.append({'nom': nom, 'lsl': lsl, 'usl': usl, 'kwargs': dict(kwargs)})
                return []

            export_thread_module.render_spec_reference_lines = _capture_spec_lines
            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.render_spec_reference_lines = original_render_spec_lines

        self.assertEqual(len(captured_calls), 1)
        self.assertEqual(captured_calls[0]['lsl'], 9.8)
        self.assertEqual(captured_calls[0]['usl'], 10.2)
        self.assertFalse(captured_calls[0]['kwargs'].get('include_nominal', True))


    def test_default_export_target_uses_excel_backend(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(),
            )
            thread = ExportDataThread(request)

            self.assertEqual(thread.export_target, 'excel_xlsx')
            self.assertIsInstance(thread.get_export_backend(), ExcelExportBackend)


    def test_google_drive_target_reuses_excel_backend_until_upload_phase(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            self.assertEqual(thread.export_target, 'google_sheets_drive_convert')
            self.assertEqual(thread.backend_target, 'google')
            self.assertIsInstance(thread.get_export_backend(), ExcelExportBackend)

    def test_html_dashboard_target_uses_dashboard_backend(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'dashboard.html')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', html_dashboard_file=out_file),
                options=ExportOptions(export_target='html_dashboard'),
            )
            thread = ExportDataThread(request)

            self.assertEqual(thread.export_target, 'html_dashboard')
            self.assertEqual(thread.backend_target, 'html')
            self.assertIsNone(thread.excel_file)
            self.assertEqual(thread.html_dashboard_file, out_file)
            self.assertIsInstance(thread.get_export_backend(), HtmlDashboardExportBackend)

    def test_backend_target_metadata_defaults_to_excel(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(),
            )
            thread = ExportDataThread(request)

            self.assertEqual(thread.backend_target, 'excel')


    def test_export_filtered_data_loads_dataframe_and_passes_it_to_writer(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
        import pandas as pd

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(),
            )
            thread = ExportDataThread(request)

            captured = {}

            def fake_writer(df, table_name, excel_writer):
                captured['columns'] = list(df.columns)
                captured['table'] = table_name
                captured['writer_type'] = type(excel_writer).__name__

            thread.write_data_to_excel = fake_writer
            module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
            previous_reader = module.read_sql_dataframe
            module.read_sql_dataframe = lambda *_args, **_kwargs: pd.DataFrame({'ID': [1], 'LABEL': ['A']})
            try:
                thread.export_filtered_data(excel_writer=object())
            finally:
                module.read_sql_dataframe = previous_reader

            self.assertEqual(captured['columns'], ['ID', 'LABEL'])
            self.assertEqual(captured['table'], 'MEASUREMENTS')

    def test_excel_backend_preserves_existing_export_flow(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        calls = []

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(),
            )
            thread = ExportDataThread(request)
            thread._export_df_cache = object()
            thread._export_df_column_order = ()

            def fake_export_filtered_data(excel_writer):
                self.assertIsNotNone(excel_writer)
                calls.append('filtered')

            def fake_add_measurements(excel_writer):
                self.assertIsNotNone(excel_writer)
                calls.append('measurements')

            thread.export_filtered_data = fake_export_filtered_data
            thread.add_measurements_horizontal_sheet = fake_add_measurements

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['read_sql_dataframe'])
            previous_reader = module.read_sql_dataframe
            module.read_sql_dataframe = lambda *_args, **_kwargs: __import__('pandas').DataFrame()
            try:
                completed = thread.get_export_backend().run(thread)
            finally:
                module.read_sql_dataframe = previous_reader

            self.assertTrue(completed)
            self.assertEqual(calls, ['measurements', 'filtered'])
            self.assertTrue(os.path.exists(out_file))


    def test_run_aborts_pipeline_on_fatal_local_measurement_export_error(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            class _Backend:
                def run(self, runner_thread):
                    return runner_thread.run_export_pipeline(excel_writer=object())

            thread.get_export_backend = lambda: _Backend()

            calls = []
            thread.export_filtered_data = lambda *_args, **_kwargs: calls.append('filtered')

            emitted = []
            errors = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: calls.append('finished'))
            thread.error_occurred.connect(lambda message: errors.append(message))

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook
            previous_partition_counts = module.fetch_partition_header_counts
            upload_called = {'value': False}
            module.upload_and_convert_workbook = lambda *_args, **_kwargs: upload_called.__setitem__('value', True)
            module.fetch_partition_header_counts = (
                lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('fatal measurement step failure'))
            )
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload
                module.fetch_partition_header_counts = previous_partition_counts

            self.assertFalse(upload_called['value'])
            self.assertNotIn('filtered', calls)
            self.assertNotIn('finished', calls)
            self.assertFalse(any('Export completed successfully.' in label for label in emitted))
            self.assertTrue(any('Export failed during local workbook generation.' in label for label in emitted))
            self.assertTrue(errors)
            self._assert_safe_failed_export(
                thread, errors, stage='local_output', raw_detail='fatal measurement step failure',
            )
            self.assertTrue(all('add_measurements_horizontal_sheet' not in message for message in errors))

    def test_google_target_emits_canonical_stage_sequence_on_success(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)
            thread._exported_sheet_names = ['MEASUREMENTS']

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            emitted = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            captured = {}

            def _fake_upload(*_args, **kwargs):
                captured['expected_sheet_names'] = kwargs.get('expected_sheet_names')
                kwargs['status_callback']('uploading')
                kwargs['status_callback']('converting')
                kwargs['status_callback']('validating')
                return GoogleDriveConversionResult(
                    file_id='sheet-id',
                    web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                    local_xlsx_path=out_file,
                    fallback_message=f'Use local .xlsx fallback if needed: {out_file}',
                    warnings=(),
                )

            module.upload_and_convert_workbook = _fake_upload
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            stages = [text.split('\n')[0] for text in emitted if text.split('\n')[0].startswith('Google export stage:')]
            self.assertEqual(
                stages,
                [
                    'Google export stage: generating workbook',
                    'Google export stage: uploading',
                    'Google export stage: converting',
                    'Google export stage: validating',
                    'Google export stage: completed (https://docs.google.com/spreadsheets/d/sheet-id/edit)',
                ],
            )
            self.assertEqual(captured['expected_sheet_names'], ['MEASUREMENTS'])

    def test_google_target_passes_expected_sheet_names_in_export_order(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)
            thread._exported_sheet_names = ['REF_A', 'REF_A_summary', 'REF_B', 'REF_B_summary', 'MEASUREMENTS']

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            captured = {}
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _fake_upload(*_args, **kwargs):
                captured['expected_sheet_names'] = kwargs.get('expected_sheet_names')
                return GoogleDriveConversionResult(
                    file_id='sheet-id',
                    web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                    local_xlsx_path=out_file,
                    fallback_message=f'Use local .xlsx fallback if needed: {out_file}',
                    warnings=(),
                )

            module.upload_and_convert_workbook = _fake_upload
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            self.assertEqual(
                captured['expected_sheet_names'],
                ['REF_A', 'REF_A_summary', 'REF_B', 'REF_B_summary', 'MEASUREMENTS'],
            )

    def test_google_target_emits_retry_stage_message_before_completion(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            emitted = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _fake_upload(*_args, **kwargs):
                kwargs['status_callback']('uploading')
                kwargs['status_callback']('uploading retry 2/3, elapsed 01:20: temporary network issue')
                kwargs['status_callback']('converting')
                kwargs['status_callback']('validating')
                return GoogleDriveConversionResult(
                    file_id='sheet-id',
                    web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                    local_xlsx_path=out_file,
                    fallback_message=f'Use local .xlsx fallback if needed: {out_file}',
                    warnings=(),
                )

            module.upload_and_convert_workbook = _fake_upload
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            retry_messages = [text for text in emitted if 'uploading retry' in text]
            self.assertEqual(len(retry_messages), 1)
            self.assertIn('Google export stage: uploading (uploading retry 2/3, elapsed 01:20: temporary network issue)', retry_messages[0])
            stages = [text.split('\n')[0] for text in emitted if text.split('\n')[0].startswith('Google export stage:')]
            self.assertEqual(stages[-1], 'Google export stage: completed (https://docs.google.com/spreadsheets/d/sheet-id/edit)')


    def test_google_target_cancellation_error_treated_as_user_cancel(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            canceled_calls = []
            finished_calls = []
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.canceled.connect(lambda: canceled_calls.append('canceled'))
            thread.completed.connect(lambda: finished_calls.append('finished'))

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _raise_canceled(*_args, **_kwargs):
                raise module.GoogleDriveCanceledError('Google export canceled by user.')

            module.upload_and_convert_workbook = _raise_canceled
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            self.assertEqual(canceled_calls, ['canceled'])
            self.assertEqual(finished_calls, [])
            self.assertEqual(thread.completion_metadata.get('fallback_message', ''), '')

    def test_google_target_auth_fallback_skips_error_logging(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            emitted = []
            finished_calls = []
            logger_calls = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: finished_calls.append('finished'))
            thread.log_and_exit = lambda exc: logger_calls.append(str(exc))

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _raise_auth_error(*_args, **_kwargs):
                raise module.GoogleDriveAuthError('Missing token.json for Google Drive export. Please complete OAuth authorization first.')

            module.upload_and_convert_workbook = _raise_auth_error
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            self.assertEqual(finished_calls, ['finished'])
            self.assertEqual(logger_calls, [])
            self.assertIn('fallback_message', thread.completion_metadata)
            self.assertIn('using local .xlsx fallback', thread.completion_metadata['fallback_message'])
            stages = [text.split('\n')[0] for text in emitted if text.split('\n')[0].startswith('Google export stage:')]
            self.assertIn('Google export stage: fallback (', stages[-1])
            self.assertIn(f'Google export failed; using local .xlsx fallback: {out_file}', stages[-1])

    def test_google_target_final_fallback_is_non_crashing_and_emits_fallback_stage(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            emitted = []
            finished_calls = []
            logger_calls = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: finished_calls.append('finished'))
            thread.log_and_exit = lambda exc: logger_calls.append(str(exc))

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _raise_transient(*_args, **_kwargs):
                raise module.GoogleDriveExportError('temporary outage')

            module.upload_and_convert_workbook = _raise_transient
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            self.assertEqual(finished_calls, ['finished'])
            self.assertEqual(logger_calls, [])
            self.assertIn('fallback_message', thread.completion_metadata)
            self.assertIn('using local .xlsx fallback', thread.completion_metadata['fallback_message'])
            stages = [text.split('\n')[0] for text in emitted if text.split('\n')[0].startswith('Google export stage:')]
            self.assertIn('Google export stage: fallback (', stages[-1])
            self.assertIn(f'Google export failed; using local .xlsx fallback: {out_file}', stages[-1])

    def test_google_target_run_keeps_xlsx_fallback_and_conversion_warnings(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)
            thread._exported_sheet_names = ['REF_A', 'MEASUREMENTS']

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()

            emitted = []
            thread.update_label.connect(lambda text: emitted.append(text))
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook
            module.upload_and_convert_workbook = lambda *_args, **_kwargs: GoogleDriveConversionResult(
                file_id='sheet-id',
                web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                local_xlsx_path=out_file,
                fallback_message=f'Conversion completed with warnings. Use local .xlsx fallback if needed: {out_file}',
                warnings=('chart patch skipped for one chart',),
            )
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            self.assertEqual(thread.completion_metadata['converted_file_id'], 'sheet-id')
            self.assertEqual(thread.completion_metadata['converted_url'], 'https://docs.google.com/spreadsheets/d/sheet-id/edit')
            self.assertEqual(thread.completion_metadata['local_xlsx_path'], out_file)
            self.assertEqual(thread.completion_metadata['conversion_warnings'][0], 'chart patch skipped for one chart')
            self.assertEqual(thread.completion_metadata['conversion_warning_details'], [])
            self.assertEqual(thread.completion_metadata['converted_tab_titles'], [])
            fallback_stage_messages = [text for text in emitted if text.split('\n')[0].startswith('Google export stage: fallback')]
            self.assertTrue(fallback_stage_messages)
            self.assertIn(out_file, fallback_stage_messages[0])


    def test_google_conversion_stage_logging_is_deterministic_on_success(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _fake_upload(*_args, **kwargs):
                kwargs['status_callback']('uploading')
                kwargs['status_callback']('converting')
                kwargs['status_callback']('validating')
                return GoogleDriveConversionResult(
                    file_id='sheet-id',
                    web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                    local_xlsx_path=out_file,
                    fallback_message=f'Use local .xlsx fallback if needed: {out_file}',
                    warnings=(),
                )

            module.upload_and_convert_workbook = _fake_upload
            logger = logging.getLogger()
            previous_handlers = list(logger.handlers)
            previous_level = logger.level
            records = []

            class _ListHandler(logging.Handler):
                def emit(self, record):
                    records.append(record)

            handler = _ListHandler()
            logger.handlers = [handler]
            logger.setLevel(logging.INFO)
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload
                logger.handlers = previous_handlers
                logger.setLevel(previous_level)

            stage_messages = [
                record.getMessage()
                for record in records
                if record.getMessage().startswith('Google conversion stage')
            ]
            self.assertEqual(
                stage_messages,
                [
                    'Google conversion stage',
                    'Google conversion stage',
                    'Google conversion stage',
                ],
            )

    def test_google_conversion_stage_logging_includes_retry_attempt_context(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _fake_upload(*_args, **kwargs):
                kwargs['status_callback']('uploading')
                kwargs['status_callback']('uploading retry 2/3, elapsed 01:20: temporary network issue')
                kwargs['status_callback']('uploading')
                kwargs['status_callback']('converting')
                kwargs['status_callback']('validating')
                return GoogleDriveConversionResult(
                    file_id='sheet-id',
                    web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                    local_xlsx_path=out_file,
                    fallback_message=f'Use local .xlsx fallback if needed: {out_file}',
                    warnings=(),
                )

            module.upload_and_convert_workbook = _fake_upload
            logger = logging.getLogger()
            previous_handlers = list(logger.handlers)
            previous_level = logger.level
            records = []

            class _ListHandler(logging.Handler):
                def emit(self, record):
                    records.append(record)

            handler = _ListHandler()
            logger.handlers = [handler]
            logger.setLevel(logging.INFO)
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload
                logger.handlers = previous_handlers
                logger.setLevel(previous_level)

            stage_messages = [
                record.getMessage()
                for record in records
                if record.getMessage().startswith('Google conversion stage')
            ]
            self.assertEqual(
                stage_messages,
                [
                    'Google conversion stage',
                    'Google conversion stage (attempt 2/3)',
                    'Google conversion stage',
                    'Google conversion stage',
                ],
            )
            retry_warning_messages = [
                record.getMessage()
                for record in records
                if record.getMessage().startswith('Google conversion upload retry')
            ]
            self.assertEqual(retry_warning_messages, ['Google conversion upload retry'])

    def test_google_target_warning_logs_issue_details(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)
            thread._exported_sheet_names = ['REF_A', 'MEASUREMENTS']

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook
            module.upload_and_convert_workbook = lambda *_args, **_kwargs: GoogleDriveConversionResult(
                file_id='sheet-id',
                web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                local_xlsx_path=out_file,
                fallback_message=f'Conversion completed with warnings. Use local .xlsx fallback if needed: {out_file}',
                warnings=('chart patch skipped for one chart',),
            )
            logger = logging.getLogger()
            previous_handlers = list(logger.handlers)
            previous_level = logger.level
            records = []

            class _ListHandler(logging.Handler):
                def emit(self, record):
                    records.append(record)

            handler = _ListHandler()
            logger.handlers = [handler]
            logger.setLevel(logging.WARNING)
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload
                logger.handlers = previous_handlers
                logger.setLevel(previous_level)

            warning_messages = [record.getMessage() for record in records if record.levelno >= logging.WARNING]
            self.assertTrue(any('Google export issue: conversion completed with warnings' in msg for msg in warning_messages))
            self.assertTrue(any('fallback=Conversion completed with warnings.' in msg for msg in warning_messages))
            self.assertTrue(any('warnings=chart patch skipped for one chart' in msg for msg in warning_messages))

    def test_google_target_success_metadata_contains_expected_keys(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)
            thread._exported_sheet_names = ['MEASUREMENTS']

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook
            module.upload_and_convert_workbook = lambda *_args, **_kwargs: GoogleDriveConversionResult(
                file_id='sheet-id',
                web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                local_xlsx_path=out_file,
                fallback_message='',
                warnings=(),
            )
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            metadata = thread.completion_metadata
            self.assertEqual(metadata['converted_url'], 'https://docs.google.com/spreadsheets/d/sheet-id/edit')
            self.assertEqual(metadata['fallback_message'], '')
            self.assertEqual(metadata['conversion_warnings'], [])

    def test_google_target_exception_fallback_metadata_contains_expected_keys(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)
            thread.log_and_exit = lambda *_: None

            module = __import__('metroliza.exporting.export_data_thread', fromlist=['upload_and_convert_workbook'])
            previous_upload = module.upload_and_convert_workbook

            def _raise_export_error(*_args, **_kwargs):
                raise module.GoogleDriveExportError('temporary outage')

            module.upload_and_convert_workbook = _raise_export_error
            try:
                thread.run()
            finally:
                module.upload_and_convert_workbook = previous_upload

            metadata = thread.completion_metadata
            self.assertEqual(metadata.get('converted_url'), None)
            self.assertIn(f'Google export failed; using local .xlsx fallback: {out_file}', metadata['fallback_message'])
            self.assertEqual(metadata['conversion_warnings'], ['temporary outage'])



    def test_summary_sheet_grouped_violin_and_iqr_labels_include_sample_counts(self):
        import pandas as pd

        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._chart_renderer = MatplotlibChartRenderer()
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'distribution', 'iqr'}
        thread.violin_plot_min_samplesize = 2

        header_group = pd.DataFrame(
            {
                'MEAS': [9.95, 10.0, 10.2, 10.1, 10.05],
                'NOM': [10.0] * 5,
                '+TOL': [0.2] * 5,
                '-TOL': [-0.2] * 5,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5'],
                'DATE': ['2024-01-01'] * 5,
            }
        )
        grouped_header = header_group.assign(GROUP=['A', 'A', 'B', 'B', 'B'])
        thread._prepared_grouping_df = pd.DataFrame()
        thread._apply_group_assignments = (
            lambda hg, _gd, **_kwargs: (grouped_header.copy(), True)
        )

        captured = {}
        original_render_violin = export_thread_module.render_violin
        original_render_iqr_boxplot = export_thread_module.render_iqr_boxplot
        try:
            def _capture_violin(_ax, _values, labels, **_kwargs):
                captured['violin_labels'] = list(labels)
                return None

            def _capture_iqr(_ax, _values, labels):
                captured['iqr_labels'] = list(labels)
                return None

            export_thread_module.render_violin = _capture_violin
            export_thread_module.render_iqr_boxplot = _capture_iqr

            with mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'):
                thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)
        finally:
            export_thread_module.render_violin = original_render_violin
            export_thread_module.render_iqr_boxplot = original_render_iqr_boxplot

        self.assertEqual(captured['violin_labels'], ['A (n=2)', 'B (n=3)'])
        self.assertEqual(captured['iqr_labels'], ['A (n=2)', 'B (n=3)'])

    def test_summary_sheet_fill_histogram_uses_native_path_for_extended_dashboard_when_native_backend_is_selected(self):
        import pandas as pd
        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.insert_calls = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, _path, options):
                self.insert_calls.append((row, col, options))

        class _FakeRenderer:
            def __init__(self):
                self.figure_calls = 0
                self.histogram_calls = 0
                self.last_payload = None

            def render_figure_png(self, fig, *, mode='workbook', chart_type=None):
                self.figure_calls += 1
                return type("Result", (), {"png_bytes": b"matplotlib-bytes", "backend": "matplotlib"})()

            def render_histogram_png(self, payload, *, fallback_fig=None, mode='workbook'):
                self.histogram_calls += 1
                self.last_payload = payload
                return type("Result", (), {"png_bytes": b"native-bytes", "backend": "native"})()

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'histogram'}
        thread._chart_renderer = _FakeRenderer()
        thread._register_chart_image = lambda payload: payload

        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.1, 10.2, 10.3],
                'NOM': [10.0] * 5,
                '+TOL': [0.2] * 5,
                '-TOL': [-0.2] * 5,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5'],
                'DATE': ['2024-01-01'] * 5,
            }
        )
        worksheet = _FakeSummaryWorksheet()
        render_calls = {'count': 0}
        original_render_histogram = export_thread_module.render_histogram

        def _count_render(*args, **kwargs):
            render_calls['count'] += 1
            return original_render_histogram(*args, **kwargs)

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_histogram_backend_available', return_value=True),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='native'),
            mock.patch('metroliza.exporting.export_data_thread.render_histogram', side_effect=_count_render),
        ):
            thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        assert worksheet.insert_calls
        assert render_calls['count'] == 0
        assert thread._chart_renderer.figure_calls == 0
        assert thread._chart_renderer.histogram_calls == 1
        assert isinstance(thread._chart_renderer.last_payload, dict)
        assert isinstance(thread._chart_renderer.last_payload.get('resolved_render_spec'), dict)

    def test_summary_sheet_fill_histogram_uses_matplotlib_fallback_when_native_unavailable(self):
        import pandas as pd
        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.insert_calls = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, _path, options):
                self.insert_calls.append((row, col, options))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'histogram'}
        thread._register_chart_image = lambda payload: payload

        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.1, 10.2, 10.3],
                'NOM': [10.0] * 5,
                '+TOL': [0.2] * 5,
                '-TOL': [-0.2] * 5,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5'],
                'DATE': ['2024-01-01'] * 5,
            }
        )
        worksheet = _FakeSummaryWorksheet()
        render_calls = {'count': 0}

        original_render_histogram = export_thread_module.render_histogram

        def _count_render(*args, **kwargs):
            render_calls['count'] += 1
            return original_render_histogram(*args, **kwargs)

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_histogram_backend_available', return_value=False),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'),
            mock.patch('metroliza.exporting.export_data_thread.render_histogram', side_effect=_count_render),
        ):
            thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        assert worksheet.insert_calls
        assert render_calls['count'] == 1

    def test_summary_sheet_fill_histogram_uses_population_view_even_when_grouping_applied(self):
        import pandas as pd
        import metroliza.exporting.export_data_thread as export_thread_module
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.insert_calls = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, _path, options):
                self.insert_calls.append((row, col, options))

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'histogram'}
        thread._register_chart_image = lambda payload: payload

        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.1, 10.2, 10.3, 10.4],
                'NOM': [10.0] * 6,
                '+TOL': [0.2] * 6,
                '-TOL': [-0.2] * 6,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5', '6'],
                'DATE': ['2024-01-01'] * 6,
            }
        )
        worksheet = _FakeSummaryWorksheet()
        captured_group_columns = []
        original_render_histogram = export_thread_module.render_histogram

        def _capture_render_histogram(*args, **kwargs):
            captured_group_columns.append(kwargs.get('group_column'))
            return original_render_histogram(*args, **kwargs)

        def _fake_apply_group_assignments(frame, _grouping_df, **_kwargs):
            grouped = frame.copy()
            grouped['GROUP'] = ['A', 'A', 'B', 'B', 'A', 'B']
            return grouped, True

        thread._apply_group_assignments = _fake_apply_group_assignments

        with mock.patch('metroliza.exporting.export_data_thread.render_histogram', side_effect=_capture_render_histogram):
            thread.summary_sheet_fill(worksheet, 'H1', header_group, col=5)

        assert worksheet.insert_calls
        assert captured_group_columns
        assert captured_group_columns[-1] is None

    def test_summary_sheet_fill_histogram_native_and_matplotlib_paths_keep_same_worksheet_slot(self):
        import pandas as pd
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def __init__(self):
                self.insert_calls = []

            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, row, col, _path, options):
                self.insert_calls.append((row, col, options))

        class _FakeNativeRenderer:
            def __init__(self):
                self.figure_calls = 0
                self.histogram_calls = 0

            def render_figure_png(self, fig, *, mode='workbook', chart_type=None):
                self.figure_calls += 1
                return type("Result", (), {"png_bytes": b"matplotlib-bytes", "backend": "matplotlib"})()

            def render_histogram_png(self, payload, *, fallback_fig=None, mode='workbook'):
                self.histogram_calls += 1
                return type("Result", (), {"png_bytes": b"native-bytes", "backend": "native"})()

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True),
        )
        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.1, 10.2, 10.3],
                'NOM': [10.0] * 5,
                '+TOL': [0.2] * 5,
                '-TOL': [-0.2] * 5,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5'],
                'DATE': ['2024-01-01'] * 5,
            }
        )

        native_thread = ExportDataThread(request)
        native_thread._optimization_toggles['summary_sheet_minimum_charts'] = {'histogram'}
        native_thread._chart_renderer = _FakeNativeRenderer()
        native_thread._register_chart_image = lambda payload: payload
        native_worksheet = _FakeSummaryWorksheet()

        matplotlib_thread = ExportDataThread(request)
        matplotlib_thread._optimization_toggles['summary_sheet_minimum_charts'] = {'histogram'}
        matplotlib_thread._register_chart_image = lambda payload: payload
        matplotlib_worksheet = _FakeSummaryWorksheet()

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_histogram_backend_available', return_value=True),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='native'),
            mock.patch('metroliza.exporting.export_data_thread.plt.figure') as native_slot_figure,
        ):
            native_thread.summary_sheet_fill(native_worksheet, 'H1', header_group.copy(), col=5)
        native_slot_figure.assert_not_called()

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_histogram_backend_available', return_value=False),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='matplotlib'),
        ):
            matplotlib_thread.summary_sheet_fill(matplotlib_worksheet, 'H1', header_group.copy(), col=5)

        assert native_worksheet.insert_calls
        assert matplotlib_worksheet.insert_calls
        assert native_thread._chart_renderer.figure_calls == 0
        assert native_thread._chart_renderer.histogram_calls == 1
        native_row, native_col, native_options = native_worksheet.insert_calls[-1]
        mpl_row, mpl_col, mpl_options = matplotlib_worksheet.insert_calls[-1]
        assert (native_row, native_col) == (mpl_row, mpl_col)
        assert 0.0 < native_options['x_scale'] < 1.0
        assert native_options['x_scale'] == native_options['y_scale']
        assert 0.0 < mpl_options['x_scale'] < 1.0
        assert mpl_options['x_scale'] == mpl_options['y_scale']

    def test_summary_sheet_fill_collects_html_dashboard_section_for_histogram(self):
        import pandas as pd
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest

        class _FakeSummaryWorksheet:
            def write(self, *_args, **_kwargs):
                return None

            def insert_image(self, *_args, **_kwargs):
                return None

        class _FakeNativeRenderer:
            def render_figure_png(self, fig, *, mode='workbook', chart_type=None):
                return type("Result", (), {"png_bytes": b"matplotlib-bytes", "backend": "matplotlib"})()

            def render_histogram_png(self, payload, *, fallback_fig=None, mode='workbook'):
                return type("Result", (), {"png_bytes": b"native-bytes", "backend": "native"})()

        request = ExportRequest(
            paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
            options=ExportOptions(generate_summary_sheet=True, generate_html_dashboard=True),
        )
        thread = ExportDataThread(request)
        thread._optimization_toggles['summary_sheet_minimum_charts'] = {'histogram'}
        thread._chart_renderer = _FakeNativeRenderer()
        thread._register_chart_image = lambda payload: payload

        header_group = pd.DataFrame(
            {
                'MEAS': [9.9, 10.0, 10.1, 10.2, 10.3],
                'NOM': [10.0] * 5,
                '+TOL': [0.2] * 5,
                '-TOL': [-0.2] * 5,
                'SAMPLE_NUMBER': ['1', '2', '3', '4', '5'],
                'DATE': ['2024-01-01'] * 5,
            }
        )

        with (
            mock.patch('metroliza.exporting.export_data_thread.native_histogram_backend_available', return_value=True),
            mock.patch('metroliza.exporting.export_data_thread.resolve_chart_renderer_backend', return_value='native'),
        ):
            thread.summary_sheet_fill(_FakeSummaryWorksheet(), 'H1', header_group, col=5)

        self.assertEqual(len(thread._html_dashboard_sections), 1)
        section = thread._html_dashboard_sections[0]
        self.assertEqual(section['header'], 'H1')
        self.assertTrue(section['summary_rows'])
        self.assertEqual(section['charts'][0]['chart_type'], 'histogram')
        self.assertEqual(section['charts'][0]['backend'], 'native')

    def test_google_retry_parse_error_logs_warning(self):
        from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
        import metroliza.exporting.export_data_thread as export_thread_module

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = os.path.join(tmpdir, 'out.xlsx')
            request = ExportRequest(
                paths=AppPaths(db_file='test.db', excel_file=out_file),
                options=ExportOptions(export_target='google_sheets_drive_convert'),
            )
            thread = ExportDataThread(request)

            thread.get_export_backend = lambda: _SuccessfulWorkbookBackend()
            thread.update_label.connect(lambda *_: None)
            thread.update_progress.connect(lambda *_: None)
            thread.completed.connect(lambda: None)

            stage_logs = []
            original_log_export_stage = thread._log_export_stage
            thread._log_export_stage = lambda message, **extra: stage_logs.append((message, extra))

            class _FakeMatch:
                @staticmethod
                def group(index):
                    return 'not-an-int' if index == 2 else '2'

            previous_upload = export_thread_module.upload_and_convert_workbook
            try:
                def _fake_upload(*_args, **kwargs):
                    kwargs['status_callback']('uploading retry 2/3, elapsed 01:20: temporary network issue')
                    return GoogleDriveConversionResult(
                        file_id='sheet-id',
                        web_url='https://docs.google.com/spreadsheets/d/sheet-id/edit',
                        local_xlsx_path=out_file,
                        fallback_message=f'Use local .xlsx fallback if needed: {out_file}',
                        warnings=(),
                    )

                export_thread_module.upload_and_convert_workbook = _fake_upload
                with mock.patch('metroliza.exporting.export_data_thread.re.match', return_value=_FakeMatch()):
                    thread.run()
            finally:
                export_thread_module.upload_and_convert_workbook = previous_upload
                thread._log_export_stage = original_log_export_stage

            warning_stages = [
                extra for message, extra in stage_logs
                if message == 'Unable to parse Google upload retry attempt total'
            ]
            self.assertEqual(len(warning_stages), 1)
            self.assertEqual(warning_stages[0].get('stage'), 'uploading_retry_parse')
            self.assertEqual(warning_stages[0].get('level'), 'warning')


if __name__ == '__main__':
    unittest.main()


@pytest.mark.parametrize("container", ["directory", "zip"])
@pytest.mark.parametrize("change", ["reversed", "missing-approved", "renamed-approved"])
def test_preflight_approval_preserves_source_occurrence(tmp_path, container, change):
    import shutil
    import zipfile

    from metroliza.parsing.preflight import ParsePreflightService, ParsePreflightStatus
    from metroliza.reports.report_repository import ReportRepository

    folder = tmp_path / "source"
    folder.mkdir()
    approved = folder / "a-reviewed.pdf"
    copy_dir = folder / "nested"
    copy_dir.mkdir()
    excluded = copy_dir / "a-reviewed.pdf"
    fixture = Path(__file__).parent / "fixtures/pdf/cmm_smoke_fixture.pdf"
    shutil.copyfile(fixture, approved)
    shutil.copyfile(fixture, excluded)
    database = tmp_path / "reports.sqlite3"
    ReportRepository(str(database)).replace_existing_report(
        source_path=approved, parser_id="cmm_pdf_header_box", parser_version="1.1.0",
        template_family="synthetic", parse_status="failed", metadata={"metadata_json": {}},
        candidates=(), warnings=(), measurements=(), metadata_version="synthetic-v1",
    )
    source = folder
    if container == "zip":
        source = tmp_path / "source.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.write(excluded, "nested/a-reviewed.pdf")
            archive.write(approved, "a-reviewed.pdf")
    review = ParsePreflightService().scan_source(
        source_path=source, database_path=database, metadata_parsing_mode="light"
    )
    assert review.files[0].display_name == "a-reviewed.pdf"
    assert all(item.status is ParsePreflightStatus.DUPLICATE for item in review.files)
    assert "duplicate_in_selected_source" in review.files[1].reason_codes
    thread = parse_thread_module.ParseReportsThread(ParseRequest(
        source_directory=str(source), db_file=str(database), metadata_parsing_mode="light"
    ))
    thread.preflight_result = review
    try:
        reports = sorted(thread.get_list_of_reports(), key=lambda p: len(p.parts), reverse=True)
        assert reports[0].parent.name == "nested"
        approved_path = reports[1]
        if change == "missing-approved":
            approved_path.unlink()
            reports = reports[:1]
        elif change == "renamed-approved":
            renamed = approved_path.with_name("renamed.pdf")
            approved_path.rename(renamed)
            reports[1] = renamed
        filtered, changed = thread._filter_reports_for_preflight(reports)
        assert filtered == ([approved_path] if change == "reversed" else [])
        assert changed == (0 if change == "reversed" else 1)
    finally:
        if thread._extracted_archive_dir is not None:
            thread._extracted_archive_dir.cleanup()


class _LegacySummaryRenderer:
    """Keep the pre-T02 caller path as an independent rendering oracle."""

    def __init__(self, renderer):
        self.renderer = renderer

    def render_distribution_png(self, *args, **kwargs):
        return self.renderer.render_distribution_png(*args, **kwargs)

    def render_iqr_png(self, *args, **kwargs):
        return self.renderer.render_iqr_png(*args, **kwargs)

    def render_trend_png(self, *args, **kwargs):
        return self.renderer.render_trend_png(*args, **kwargs)


def _capture_summary_plotstats(*, legacy=False, scenario='scatter', forbid_legacy=False):
    import copy
    import matplotlib
    import pandas as pd
    import metroliza.exporting.export_data_thread as module
    from metroliza.charts.chart_renderer import PlotstatsChartRenderer

    labels = ['1', '2', '3', '4', '5', '6']
    if scenario == 'violin':
        labels = ['1'] * 6 + ['2'] * 6
    elif scenario == 'wide':
        labels = [str(index) for index in range(1, 33)]
    count = len(labels)
    group = pd.DataFrame({
        'MEAS': [9.9, 10.0, 10.2, 10.1, 10.05, 9.95] * (count // 6)
                + [10.0] * (count % 6),
        'NOM': [10.0] * count, '+TOL': [0.2] * count, '-TOL': [-0.2] * count,
        'SAMPLE_NUMBER': labels, 'DATE': ['2024-01-01'] * count,
    })
    thread = ExportDataThread(ExportRequest(
        paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
        options=ExportOptions(generate_summary_sheet=True, generate_html_dashboard=True),
    ))
    chart_names = {
        'iqr-only': ['iqr'], 'iqr-default': ['iqr'],
        'distribution-only': ['distribution'], 'trend-only': ['trend'],
        'distribution-iqr': ['distribution', 'iqr'],
    }.get(scenario, ['distribution', 'iqr', 'trend'])
    thread._optimization_toggles['summary_sheet_minimum_charts'] = set(chart_names)
    renderer = PlotstatsChartRenderer()
    thread._chart_renderer = _LegacySummaryRenderer(renderer) if legacy else renderer
    inserted = []

    class Worksheet:
        def write(self, *_args, **_kwargs):
            pass

        def insert_image(self, row, col, _filename, options):
            inserted.append((row, col, {key: value for key, value in options.items() if key != 'image_data'}))

    # Replace only this caller's pyplot reference. Plotstats may legitimately
    # construct its own matplotlib figures while producing the primary PNG.
    real_pyplot = module.plt

    class CallerPyplot:
        def __getattr__(self, name):
            return getattr(real_pyplot, name)

    pyplot = CallerPyplot()
    if forbid_legacy:
        pyplot.subplots = mock.Mock(side_effect=AssertionError('legacy summary figure created'))
    warnings = []
    thread._record_summary_sheet_warning = lambda *args: warnings.append(args)
    rc = ({} if scenario == 'iqr-default' else
          {'font.size': 17, 'axes.labelsize': 19, 'axes.linewidth': 2.75})
    with (
        matplotlib.rc_context(),
        mock.patch.object(module, 'plt', pyplot),
        mock.patch.object(module, 'resolve_distribution_renderer_backend', return_value='matplotlib'),
        mock.patch.object(module, 'resolve_iqr_renderer_backend', return_value='matplotlib'),
        mock.patch.object(module, 'resolve_trend_renderer_backend', return_value='matplotlib'),
    ):
        matplotlib.rcdefaults()
        matplotlib.rcParams.update(rc)
        rc_before = matplotlib.rcParams.copy()
        figures_before = real_pyplot.get_fignums()
        thread.summary_sheet_fill(Worksheet(), 'Synthetic H1', group, col=5)
        rc_after = matplotlib.rcParams.copy()
        figures_after = real_pyplot.get_fignums()
    assert not warnings, warnings
    if forbid_legacy:
        pyplot.subplots.assert_not_called()
    sections = copy.deepcopy(thread._html_dashboard_sections)
    assert len(sections) == 1
    charts = sections[0]['charts']
    assert [chart['chart_type'] for chart in charts] == chart_names
    pngs = [chart.pop('image_buffer').getvalue() for chart in charts]
    # Finalized legacy geometry is consumed by the native compositor only;
    # Plotstats and the HTML dashboard derive their views from the payload.
    payloads = [copy.deepcopy(chart['payload']) for chart in charts]
    for chart in charts:
        chart['payload'].pop('resolved_render_spec', None)
    return {'pngs': pngs, 'slots': inserted, 'sections': sections, 'payloads': payloads,
            'rc_before': rc_before, 'rc_after': rc_after,
            'figures_before': figures_before, 'figures_after': figures_after}


def _summary_plotstats_failure(failure):
    from contextlib import nullcontext
    import matplotlib
    from metroliza.charts import hexafe_plotstats_adapter as adapter

    if failure is None:
        return nullcontext()
    render = adapter.render_chart_artifact_png

    def fail(*_args, **_kwargs):
        if failure.startswith('mutating-'):
            matplotlib.rcParams.update({'font.size': 31, 'axes.edgecolor': 'red', 'axes.linewidth': 3.5})
        if failure.endswith('exception'):
            raise RuntimeError('forced Plotstats failure')
        if failure.endswith('success'):
            return render(*_args, **_kwargs)
        return None

    return mock.patch.object(adapter, 'render_chart_artifact_png', side_effect=fail)


@pytest.mark.parametrize('scenario', [
    'scatter', 'violin', 'wide', 'iqr-only', 'iqr-default',
    'distribution-only', 'trend-only', 'distribution-iqr',
])
@pytest.mark.parametrize('failure', [None, 'none', 'exception', 'mutating-none', 'mutating-exception', 'mutating-success'])
def test_summary_plotstats_literal_png_slot_and_dashboard_equivalence(scenario, failure, qapplication_session):
    with _summary_plotstats_failure(failure):
        expected = _capture_summary_plotstats(legacy=True, scenario=scenario)
        actual = _capture_summary_plotstats(scenario=scenario)
    for key in ('pngs', 'slots', 'sections', 'rc_before', 'rc_after', 'figures_before', 'figures_after'):
        assert actual[key] == expected[key], key
    assert actual['figures_after'] == actual['figures_before']
    if scenario == 'violin':
        assert actual['payloads'][0]['render_mode'] == 'violin'
    assert [chart['backend'] for chart in actual['sections'][0]['charts']] == [
        'plotstats' if failure in (None, 'mutating-success') else 'matplotlib'
    ] * len(actual['pngs'])


@pytest.mark.parametrize('scenario', ['scatter', 'violin', 'wide', 'iqr-only', 'iqr-default', 'distribution-iqr'])
def test_summary_plotstats_success_creates_no_legacy_figure(scenario, qapplication_session):
    _capture_summary_plotstats(scenario=scenario, forbid_legacy=True)


@pytest.mark.parametrize('chart_name', ['distribution', 'iqr', 'trend'])
@pytest.mark.parametrize('width', [6.0, 8.8, 10.0, 17.3, 32.0])
def test_summary_declared_size_has_exact_figure_slot_and_span(chart_name, width):
    from matplotlib.figure import Figure

    figure = Figure(figsize=(width, 4.0))
    # Keep the exact declared inches through the worksheet scale calculation;
    # rounded integer PNG dimensions are a separate rendering concern.
    size = {'width_px': width * 150.0, 'height_px': 4.0 * 150.0}
    slot = {'row': 1, 'col': 5}
    expected = ExportDataThread._summary_image_slot_with_scale(chart_name, slot, figure)
    actual = ExportDataThread._summary_image_slot_with_scale(chart_name, slot, size)
    assert actual == expected
    assert ExportDataThread._resolve_scaled_summary_image_cell_span(size, actual) == (
        ExportDataThread._resolve_scaled_summary_image_cell_span(figure, expected)
    )


def _serialize_summary_plotstats_capture(capture, directory, mode):
    import copy
    from datetime import datetime, timezone
    from io import BytesIO
    import metroliza.charts.export_html_dashboard as dashboard

    sections = copy.deepcopy(capture['sections'])
    for chart, png, payload in zip(sections[0]['charts'], capture['pngs'], capture['payloads'], strict=True):
        chart['image_buffer'] = BytesIO(png)
        chart['payload'] = payload

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2024, 1, 1, tzinfo=timezone.utc)

    # Control generation entropy at its source; compare every produced byte.
    with (
        mock.patch.object(dashboard, 'datetime', FixedDatetime),
        mock.patch.object(dashboard, 'uuid4', return_value=types.SimpleNamespace(hex='a' * 32)),
    ):
        dashboard.write_export_html_dashboard(
            excel_file='out.xlsx', output_path=directory / 'dashboard.html',
            assets_dir=directory / 'dashboard_assets', sections=sections,
            source_label='Synthetic dashboard', dashboard_mode=mode,
        )
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob('*') if path.is_file() and not path.name.endswith('.lock')
    }


@pytest.mark.parametrize('mode', ['workbook_sidecar', 'html_only'])
@pytest.mark.parametrize('failure', [None, 'none', 'exception'])
def test_summary_plotstats_serialized_html_and_assets_are_literal(mode, failure, tmp_path, qapplication_session):
    with _summary_plotstats_failure(failure):
        expected = _capture_summary_plotstats(legacy=True)
        actual = _capture_summary_plotstats()
    assert _serialize_summary_plotstats_capture(actual, tmp_path / 'actual', mode) == (
        _serialize_summary_plotstats_capture(expected, tmp_path / 'expected', mode)
    )


@pytest.mark.parametrize('outcome', ['success', 'none', 'exception'])
def test_summary_primary_attempt_restores_only_failed_speculation(outcome, qapplication_session):
    import copy
    import matplotlib
    from metroliza.charts.chart_renderer import ChartRenderResult, PlotstatsChartRenderer

    thread = ExportDataThread(ExportRequest(
        paths=AppPaths(db_file='test.db', excel_file='out.xlsx'),
        options=ExportOptions(generate_summary_sheet=True),
    ))
    renderer = PlotstatsChartRenderer()
    thread._chart_renderer = renderer
    success = ChartRenderResult(b'primary-png', 'plotstats')

    def attempt(_payload):
        matplotlib.rcParams['font.size'] = 31
        matplotlib.rcParams['font.family'].append('Synthetic family')
        if outcome == 'exception':
            raise RuntimeError('partial renderer failure')
        return success if outcome == 'success' else None

    with matplotlib.rc_context():
        # Own a separate mutable list so this observer cannot leak its mutation.
        matplotlib.rcParams['font.family'] = list(matplotlib.rcParams['font.family'])
        before = copy.deepcopy(matplotlib.rcParams)
        with mock.patch.object(renderer, 'try_render_payload_png', side_effect=attempt):
            result = thread._try_summary_plotstats_chart({'type': 'iqr'})
        if outcome == 'success':
            assert result is success
            assert matplotlib.rcParams['font.size'] == 31
            assert matplotlib.rcParams['font.family'][-1] == 'Synthetic family'
        else:
            assert result is None
            assert matplotlib.rcParams == before

def test_numeric_array_literal_conversion_and_copy_contract():
    from decimal import Decimal
    import numpy as np
    from metroliza.exporting.export_data_thread import _coerce_float_or_nan, _numeric_array

    cases = [[], [None, ' ', 'bad', '0.30000000000000004', Decimal('1.25'), -0., np.inf],
             np.array(1.), np.array([[1., 2.], [3., np.nan]]),
             np.array([0x7ff0000000000001, 0xfff8000000000001], dtype=np.uint64).view(np.float64),
             np.array([0x7f800001, 0xffc00001], dtype=np.uint32).view(np.float32),
             np.array([True, False]), np.array([1, 2]),
             np.array(['1.5\x00', 'nan', '1.25']), np.array([None, Decimal('2')], dtype=object)]
    for dtype in (np.float16, np.float32, np.float64, np.longdouble):
        cases.extend([np.array([1., -0., np.nan, np.inf, -np.inf], dtype=dtype),
                      np.array([1., 2., 3., 4.], dtype=dtype)[::2],
                      np.array([], dtype=dtype)])
    for values in cases:
        for dropna in (False, True):
            results = []
            for reference in (True, False):
                with warnings.catch_warnings(record=True) as emitted:
                    warnings.simplefilter('always')
                    try:
                        if reference:
                            array = np.asarray([_coerce_float_or_nan(v) for v in values], dtype=float)
                            result = array[np.isfinite(array)] if dropna else array
                        else:
                            result = _numeric_array(values, dropna=dropna)
                        assert not isinstance(values, np.ndarray) or not np.shares_memory(result, values)
                        outcome = (result.dtype.str, result.shape, result.tobytes())
                    except (TypeError, ValueError) as exc:
                        outcome = (type(exc), str(exc))
                    results.append((outcome, [(type(w.message), str(w.message)) for w in emitted]))
            assert results[0] == results[1]


def test_numeric_array_fast_path_and_scalar_fallback():
    import numpy as np
    from metroliza.exporting import export_data_thread as module

    for dtype in (np.float16, np.float32, np.float64):
        values = np.array([1., -0., np.inf, -np.inf], dtype=dtype)
        values.flags.writeable = False
        with mock.patch.object(module, '_coerce_float_or_nan', side_effect=AssertionError('scalar conversion')):
            assert module._numeric_array(values, dropna=True).tobytes() == np.array([1., -0.]).tobytes()
            assert module._numeric_array(values).tobytes() == values.astype(float).tobytes()
    with mock.patch.object(module, '_coerce_float_or_nan', wraps=module._coerce_float_or_nan) as scalar:
        module._numeric_array(np.array([1., np.nan], dtype=np.float32))
        module._numeric_array(np.array([1., 2.], dtype=np.longdouble))
        module._numeric_array([None, '2'])
        assert scalar.call_count == 6
