"""Parallel import preparation (#1125): same database as the serial path, same semantics."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
import sys

import pytest


from metroliza.parsing import import_prepare_pool
from metroliza.parsing.cmm_report_parser import CMMReportParser
from metroliza.parsing.import_prepare_pool import (
    MIN_REPORTS_ENV,
    WORKERS_ENV,
    ImportPreparePool,
    accepted_worker_state,
    resolve_prepare_worker_count,
)
from metroliza.parsing.parse_reports_thread import ParseReportsThread
from metroliza.parsing.pdf_backend import require_pdf_backend
from metroliza.parsing.preflight import ImportPlan, ParsePreflightService
from metroliza.parsing.source_inspection import (
    PDF_EMBEDDED_TEXT_CACHE_KEY,
    SOURCE_HASH_CHUNK_BYTES,
    SourceInspectionContext,
)
from metroliza.reports.report_repository import ReportRepository
from metroliza.reports.report_metadata_models import MetadataCandidate
from metroliza.reports.report_metadata_review import (
    FieldOverride,
    ReportMetadataOverride,
)
from metroliza.shared.parse_contracts import ParseRequest

# The only columns excluded from the serial-vs-pool comparison: wall-clock values written
# when a row is persisted. Everything else (ids, hashes, metadata, candidates, measurements,
# parse state, source mtimes) must be byte-identical.
WALL_CLOCK_COLUMNS = {
    "parsed_reports": {"parse_started_at", "parse_finished_at", "created_at", "updated_at"},
    "report_metadata_candidates": {"created_at"},
    "report_metadata_warnings": {"created_at"},
    "report_parse_state": {"updated_at"},
    "source_files": {"discovered_at", "ingested_at"},
    "source_file_locations": {"discovered_at"},
}


def _write_synthetic_reports(
    source: Path, count: int, seed: int = 11, *, lines_per_page: int = 40
) -> list[Path]:
    # The repo's own backend handle: other tests leave a stub module in sys.modules["pymupdf"].
    pymupdf = require_pdf_backend()

    rnd = random.Random(seed)
    source.mkdir()
    reports = []
    for index in range(count):
        ref = f"ABC{index % 4:02d}{(index % 4) * 7 + 100:03d}"
        lines = [
            "SYNTHETIC CMM MEASUREMENT REPORT",
            "CMM REPORT",
            f"REFERENCE: {ref}",
            f"DATE: 2024-02-{1 + index % 27:02d}",
            f"SAMPLE: {index + 1:04d}",
        ]
        for feature in range(6 + index % 3):
            lines += [f"#FEATURE_{feature:02d}", "DIM"]
            for axis in "XYZD":
                nominal, tol = rnd.uniform(5, 200), rnd.choice([0.1, 0.2, 0.3])
                measured = nominal + rnd.gauss(0, tol / 2)
                lines.append(
                    f"{axis} {nominal:.4f} {tol:.4f} {-tol:.4f} {measured:.4f} "
                    f"{measured - nominal:.4f} {max(0.0, abs(measured - nominal) - tol):.4f}"
                )
        lines.append("#END")
        report = source / f"{ref}_{index:03d}.pdf"
        document = pymupdf.open()
        for start in range(0, len(lines), lines_per_page):
            page = document.new_page()
            page.insert_text((40, 40), "\n".join(lines[start:start + lines_per_page]), fontsize=8)
        document.save(str(report))
        document.close()
        reports.append(report)
    return reports


@pytest.mark.parametrize("lines_per_page", [7, 9, 13, 40])
@pytest.mark.parametrize("cache_mode", ["canonical", "joined_only"])
def test_cached_page_text_preserves_raw_lines_and_blocks(tmp_path, lines_per_page, cache_mode):
    report, = _write_synthetic_reports(tmp_path / "reports", 1, lines_per_page=lines_per_page)
    # Empty pages must not introduce lines either (including at the ends).
    backend = require_pdf_backend()
    with backend.open(str(report)) as document:
        document.new_page(pno=0)
        document.new_page(pno=2)
        document.new_page()
        document.saveIncr()
    results = []
    for cold in (False, True):
        inspection = SourceInspectionContext.from_path(report, source_format="pdf")
        if cold:
            if cache_mode == "canonical":
                inspection.get_pdf_text(max_chars=16_000_000)
            else:
                joined = SourceInspectionContext.from_path(report).get_pdf_text(max_chars=16_000_000)
                inspection.get_extracted_text(
                    cache_key=PDF_EMBEDDED_TEXT_CACHE_KEY, max_chars=16_000_000,
                    loader=lambda _path, _limit: joined,
                )
        parser = CMMReportParser(str(report), str(tmp_path / "unused.sqlite3"))
        parser.source_inspection_context = inspection
        parser.open_report()
        parser.split_text_to_blocks()
        results.append((list(parser.pdf_raw_text), list(parser.blocks_text)))
    assert results[0][0] == results[1][0]
    assert results[0][1] == results[1][1]
    assert len(results[0][1]) == 6


@pytest.mark.parametrize("workers", ["0", "2", "two_stage"])
@pytest.mark.parametrize("cancel", [False, True])
def test_import_releases_each_inspections_extracted_text(tmp_path, monkeypatch, workers, cancel):
    from metroliza.parsing import report_parser_factory

    source = tmp_path / "reports"
    _write_synthetic_reports(source, 6)
    _pool_env(monkeypatch, "0" if workers == "two_stage" else workers)
    monkeypatch.setenv("METROLIZA_PARSE_TWO_STAGE_PIPELINE", str(int(workers == "two_stage")))
    thread = ParseReportsThread(_plan(source, tmp_path / "db.sqlite3"))
    report_parser_factory.reset_probe_cache()
    captured = []
    original_filter = thread._filter_reports_for_import_plan
    original_import = ReportRepository.import_report_if_absent

    def capture_filter(*args):
        result = original_filter(*args)
        captured.extend(item.source_inspection for item in result.approved_reports)
        # The cold probe cache made the filter extract text; no item may carry it onward.
        assert captured and all(
            item.get_cached_pdf_text(max_chars=16_000_000) is None for item in captured
        )
        return result

    def import_and_check_release(self, *args, **kwargs):
        # Completed items must be released before the next persistence call.
        completed = thread._test_completed
        # The threaded path may persist in completion order.
        if workers != "two_stage":
            assert all(not item._cache.extracted_text for item in captured[:completed])
        result = original_import(self, *args, **kwargs)
        thread._test_completed += 1
        if cancel:
            thread.stop_parsing()
        return result

    thread._test_completed = 0
    monkeypatch.setattr(thread, "_filter_reports_for_import_plan", capture_filter)
    monkeypatch.setattr(ReportRepository, "import_report_if_absent", import_and_check_release)
    # Surface assertion errors without the parser's error-dialog route.
    monkeypatch.setattr(CMMReportParser, "log_and_exit", lambda _self, exc: (_ for _ in ()).throw(exc))
    thread.run()
    assert thread.last_parse_result.imported_files == (1 if cancel else 6)
    assert captured and all(not item._cache.extracted_text for item in captured)
    assert all(item.get_cached_pdf_page_texts(max_chars=16_000_000) is None for item in captured)
    assert all(item.sha256 for item in captured)


@pytest.mark.parametrize("two_stage", [False, True])
@pytest.mark.parametrize("outcome", ["skipped", "failed", "cancelled"])
def test_inspection_text_is_released_for_unpersisted_items(tmp_path, two_stage, outcome):
    from metroliza.parsing import parse_reports_thread, report_parser_factory

    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    inspection = SourceInspectionContext.from_path(report)
    inspection.get_pdf_text(max_chars=16_000_000)
    item = parse_reports_thread._SelectedReportWorkItem(report, source_inspection=inspection)

    def parser_factory(*_args, **_kwargs):
        # The batch must clear text even if resolution never returns a parser.
        if outcome == "skipped":
            raise report_parser_factory.UnsupportedReportFormatError(
                report_parser_factory.ResolverDiagnostics(str(report), "pdf", (), None)
            )
        raise RuntimeError("synthetic parser failure")

    result = parse_reports_thread.parse_new_reports(
        [item], set(), parser_factory, lambda _parser: pytest.fail("must not persist"),
        should_cancel=lambda: outcome == "cancelled", enable_two_stage_pipeline=two_stage,
        worker_count=1, log_file_failures=False,
    )
    assert (result.skipped_files, result.failed_files, result.cancelled_files) == {
        "skipped": (1, 0, 0), "failed": (0, 1, 0), "cancelled": (0, 0, 1),
    }[outcome]
    assert inspection.get_cached_pdf_text(max_chars=16_000_000) is None
    assert inspection.get_cached_pdf_page_texts(max_chars=16_000_000) is None


def _plan(source: Path, database: Path) -> ImportPlan:
    request = ParseRequest(str(source), str(database), "light")
    preflight = ParsePreflightService().scan_source(
        source_path=source, database_path=database, metadata_parsing_mode="light"
    )
    return ImportPlan.all_ready(request, preflight)


def _pool_env(monkeypatch, workers: str) -> None:
    monkeypatch.setenv(WORKERS_ENV, workers)
    monkeypatch.setenv(MIN_REPORTS_ENV, "2")


def _run_import(source: Path, database: Path) -> ParseReportsThread:
    thread = ParseReportsThread(_plan(source, database))
    thread.run()
    return thread


def test_cancelled_batch_can_be_replanned_without_duplicate_measurements(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 6, lines_per_page=9)
    _pool_env(monkeypatch, "0")
    monkeypatch.setenv("METROLIZA_PARSE_TWO_STAGE_PIPELINE", "0")
    interrupted_db = tmp_path / "interrupted.db"
    interrupted = ParseReportsThread(_plan(source, interrupted_db))
    original = ReportRepository.import_report_if_absent
    committed = 0

    def cancel_after_two(repository, *args, **kwargs):
        nonlocal committed
        result = original(repository, *args, **kwargs)
        committed += 1
        if committed == 2:
            interrupted.stop_parsing()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(ReportRepository, "import_report_if_absent", cancel_after_two)
        interrupted.run()
    assert interrupted.last_parse_result.imported_files == 2

    resumed = _run_import(source, interrupted_db)
    assert resumed.last_parse_result.imported_files == 4
    reference_db = tmp_path / "complete.db"
    assert _run_import(source, reference_db).last_parse_result.imported_files == 6
    assert _dump_database(interrupted_db) == _dump_database(reference_db)


def _dump_database(database: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(database)) as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        dump = {}
        for table in tables:
            skipped = WALL_CLOCK_COLUMNS.get(table, set())
            columns = [
                row[1] for row in connection.execute(f"PRAGMA table_info({table})") if row[1] not in skipped
            ]
            dump[table] = connection.execute(
                f"SELECT {', '.join(columns)} FROM {table} ORDER BY rowid"
            ).fetchall()
        return dump


def _count_in_process_work(monkeypatch):
    counts = {"hydrated": 0, "prepared_in_process": 0}
    original_apply = CMMReportParser.apply_prepared_state
    original_prepare = CMMReportParser.prepare_for_two_stage_pipeline

    def apply_state(self, state):
        counts["hydrated"] += 1
        return original_apply(self, state)

    def prepare(self):
        counts["prepared_in_process"] += 1
        return original_prepare(self)

    monkeypatch.setattr(CMMReportParser, "apply_prepared_state", apply_state)
    monkeypatch.setattr(CMMReportParser, "prepare_for_two_stage_pipeline", prepare)
    return counts


def test_pooled_import_database_is_identical_to_the_serial_database(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 24)

    _pool_env(monkeypatch, "0")
    serial_counts = _count_in_process_work(monkeypatch)
    serial = _run_import(source, tmp_path / "serial.sqlite3")
    assert serial_counts == {"hydrated": 0, "prepared_in_process": 24}

    _pool_env(monkeypatch, "2")
    pooled_counts = _count_in_process_work(monkeypatch)
    pooled = _run_import(source, tmp_path / "pooled.sqlite3")
    assert pooled_counts == {"hydrated": 24, "prepared_in_process": 0}

    assert serial.last_parse_result == pooled.last_parse_result
    assert pooled.last_parse_result.imported_files == 24
    serial_dump = _dump_database(tmp_path / "serial.sqlite3")
    pooled_dump = _dump_database(tmp_path / "pooled.sqlite3")
    assert serial_dump == pooled_dump
    assert len(serial_dump["parsed_reports"]) == 24
    assert len(serial_dump["report_measurements"]) > 24 * 4
    assert serial_dump["report_metadata_candidates"] and serial_dump["report_parse_state"]


@pytest.mark.parametrize("workers", ["1", "2", "4", "8"])
def test_every_worker_count_persists_the_serial_database(tmp_path, monkeypatch, workers):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 16)

    _pool_env(monkeypatch, "0")
    serial = _run_import(source, tmp_path / "serial.sqlite3")
    _pool_env(monkeypatch, workers)
    counts = _count_in_process_work(monkeypatch)
    pooled = _run_import(source, tmp_path / "pooled.sqlite3")

    assert counts == {"hydrated": 16, "prepared_in_process": 0}
    assert serial.last_parse_result == pooled.last_parse_result
    assert _dump_database(tmp_path / "serial.sqlite3") == _dump_database(tmp_path / "pooled.sqlite3")


def test_reviewed_metadata_pooled_import_matches_serial_persisted_rows(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    reports = _write_synthetic_reports(source, 4)
    # One untouched report, a manual edit, a deliberate clear, and accepted OCR.
    fields = (
        (),
        (FieldOverride("reference", "USER-REF", "user"),
         FieldOverride("report_date", "2025-06-07", "user")),
        (FieldOverride("reference", None, "user"),
         FieldOverride("sample_number", "", "user")),
        (FieldOverride("reference", "OCR-REF", "ocr"),
         FieldOverride("sample_number", "17", "ocr")),
    )
    ocr_candidate = MetadataCandidate(
        field_name="reference", raw_value="OCR-REF", normalized_value="OCR-REF",
        source_type="header_alias", source_detail="review_ocr", page_number=1,
        region_name="page1_header_band_ocr", label_text="REFERENCE", rule_id="ocr:reference",
        confidence=0.9, evidence_text="REFERENCE: OCR-REF",
    )
    dumps = []
    for label, workers in (("serial", "0"), ("pooled", "2")):
        _pool_env(monkeypatch, workers)
        counts = _count_in_process_work(monkeypatch)
        database = tmp_path / f"{label}.sqlite3"
        plan = _plan(source, database)
        reviewed = {item.stable_occurrence_id: item for item in plan.preflight_result.ready_files}
        overrides = tuple(
            ReportMetadataOverride(
                report.name, reviewed[report.name].fingerprint, edits,
                ocr_candidates=(ocr_candidate,) if index == 3 else (),
            )
            for index, (report, edits) in enumerate(zip(reports, fields)) if edits
        )
        thread = ParseReportsThread(replace(plan, metadata_overrides=overrides))
        thread.run()
        assert thread.last_parse_result.imported_files == 4
        assert counts == {
            "hydrated": 4 if workers == "2" else 0,
            "prepared_in_process": 0 if workers == "2" else 4,
        }
        dump = _dump_database(database)
        with closing(sqlite3.connect(database)) as connection:
            columns = [row[1] for row in connection.execute("PRAGMA table_info(report_metadata)")]
            json_index = columns.index("metadata_json")
            stored = connection.execute(
                "SELECT reference, report_date, sample_number FROM report_metadata ORDER BY report_id"
            ).fetchall()
        if workers == "0":
            assert stored[1][:2] == ("USER-REF", "2025-06-07")
            assert stored[2][0] is None and stored[2][2] == ""
            assert (stored[3][0], stored[3][2]) == ("OCR-REF", "17")
        # Ignore only review wall-clock stamps; compare every other persisted value,
        # including identity hashes, candidates, diagnostics and derived metadata.
        rows = []
        for row in dump["report_metadata"]:
            diagnostics = json.loads(row[json_index])
            if "metadata_review" in diagnostics:
                assert diagnostics["metadata_review"].pop("applied_at")
            for override in diagnostics.get("manual_overrides", {}).values():
                assert override.pop("updated_at")
            rows.append(row[:json_index] + (json.dumps(diagnostics, sort_keys=True),) + row[json_index + 1:])
        dump["report_metadata"] = rows
        dumps.append(dump)
    assert dumps[0] == dumps[1]


def test_cold_probe_cache_serial_and_pooled_imports_match_the_warm_serial_database(tmp_path, monkeypatch):
    """A probe-cache miss lets open_report reuse the inspected text; the result must not change."""

    from metroliza.parsing import report_parser_factory

    source = tmp_path / "reports"
    _write_synthetic_reports(source, 12, lines_per_page=9)
    dumps = {}
    for label, workers, cold in (("warm", "0", False), ("cold", "0", True), ("cold_pool", "2", True)):
        _pool_env(monkeypatch, workers)
        database = tmp_path / f"{label}.sqlite3"
        plan = _plan(source, database)
        if cold:
            report_parser_factory.reset_probe_cache()
        ParseReportsThread(plan).run()
        dumps[label] = _dump_database(database)

    assert dumps["warm"] == dumps["cold"] == dumps["cold_pool"]
    assert len(dumps["warm"]["parsed_reports"]) == 12


def test_only_declared_wall_clock_columns_are_excluded_from_the_comparison(tmp_path, monkeypatch):
    _write_synthetic_reports(tmp_path / "reports", 3)
    _pool_env(monkeypatch, "0")
    _run_import(tmp_path / "reports", tmp_path / "db.sqlite3")

    with closing(sqlite3.connect(tmp_path / "db.sqlite3")) as connection:
        for table, skipped in WALL_CLOCK_COLUMNS.items():
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            assert skipped <= columns
        timestamp_like = {
            table: {
                row[1]
                for row in connection.execute(f"PRAGMA table_info({table})")
                if row[1].endswith("_at")
            }
            for (table,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
    populated = {"parsed_reports", "report_metadata_candidates", "report_metadata_warnings",
                 "report_parse_state", "source_files", "source_file_locations"}
    for table in populated:
        assert timestamp_like[table] <= WALL_CLOCK_COLUMNS[table] | {"file_modified_at"}


def test_cancellation_commits_the_same_ordered_prefix_as_the_serial_import(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 20)
    outcomes = {}
    for label, workers in (("serial", "0"), ("pooled", "2")):
        _pool_env(monkeypatch, workers)
        database = tmp_path / f"{label}.sqlite3"
        thread = ParseReportsThread(_plan(source, database))
        original = ReportRepository.import_report_if_absent
        imported = []

        def cancel_after_five(self, *args, _thread=thread, _imported=imported, _original=original, **kwargs):
            outcome = _original(self, *args, **kwargs)
            _imported.append(outcome)
            if len(_imported) == 5:
                _thread.stop_parsing()
            return outcome

        monkeypatch.setattr(ReportRepository, "import_report_if_absent", cancel_after_five)
        thread.run()
        monkeypatch.setattr(ReportRepository, "import_report_if_absent", original)
        outcomes[label] = (thread.last_parse_result, _dump_database(database))

    assert outcomes["serial"] == outcomes["pooled"]
    result, dump = outcomes["pooled"]
    assert result.imported_files == 5 and result.cancelled_files == 15
    names = [row[0] for row in dump["source_file_locations"]]
    assert len(dump["parsed_reports"]) == 5 and len(names) == 5


def test_same_size_same_mtime_change_after_review_is_rejected_in_the_pooled_import(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    reports = _write_synthetic_reports(source, 6)
    plan = _plan(source, tmp_path / "db.sqlite3")
    victim = reports[2]
    before = os.stat(victim)
    data = victim.read_bytes()
    index = data.index(b"/Producer")  # same-length edit inside the file body
    victim.write_bytes(data[:index] + b"/Producex" + data[index + 9:])
    os.utime(victim, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.stat(victim).st_size == before.st_size

    _pool_env(monkeypatch, "2")
    thread = ParseReportsThread(plan)
    thread.run()

    result = thread.last_parse_result
    assert (result.imported_files, result.preflight_changed_files, result.failed_files) == (5, 1, 0)
    dump = _dump_database(tmp_path / "db.sqlite3")
    assert len(dump["source_files"]) == 5


def test_failing_workers_fall_back_to_the_serial_result(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 12)
    _pool_env(monkeypatch, "0")
    serial = _run_import(source, tmp_path / "serial.sqlite3")

    _pool_env(monkeypatch, "2")
    monkeypatch.setattr(import_prepare_pool, "prepare_cmm_report_in_worker", os._exit)  # raises TypeError
    counts = _count_in_process_work(monkeypatch)
    pooled = _run_import(source, tmp_path / "pooled.sqlite3")

    assert counts == {"hydrated": 0, "prepared_in_process": 12}
    assert serial.last_parse_result == pooled.last_parse_result
    assert _dump_database(tmp_path / "serial.sqlite3") == _dump_database(tmp_path / "pooled.sqlite3")


def test_a_dying_worker_breaks_the_pool_without_restart_and_the_import_still_matches(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 12)
    _pool_env(monkeypatch, "0")
    serial = _run_import(source, tmp_path / "serial.sqlite3")

    _pool_env(monkeypatch, "2")
    original_submit = ProcessPoolExecutor.submit
    submitted = []

    def killing_submit(self, function, *args, **kwargs):
        submitted.append(function)
        if len(submitted) == 3:
            return original_submit(self, os._exit, 1)
        return original_submit(self, function, *args, **kwargs)

    monkeypatch.setattr(ProcessPoolExecutor, "submit", killing_submit)
    counts = _count_in_process_work(monkeypatch)
    pooled = _run_import(source, tmp_path / "pooled.sqlite3")

    assert counts["prepared_in_process"] > 0  # the dead pool's reports were prepared in-process
    assert counts["hydrated"] + counts["prepared_in_process"] == 12
    assert serial.last_parse_result == pooled.last_parse_result
    assert _dump_database(tmp_path / "serial.sqlite3") == _dump_database(tmp_path / "pooled.sqlite3")
    assert len(submitted) <= 12  # never re-submitted to a replacement pool


def test_worker_result_is_discarded_when_the_file_moved_while_it_was_parsed():
    class Inspection:
        file_size_bytes, file_modified_ns = 10, 20
        sha256 = "a" * 64

    steady = {"state": {"k": 1}, "stat_before": (10, 20), "stat_after": (10, 20),
              "snapshot_sha256": Inspection.sha256}
    assert accepted_worker_state(steady, Inspection()) == {"k": 1}
    for moved in (
        {**steady, "stat_after": (10, 21)},  # touched during the parse
        {**steady, "stat_before": (11, 20), "stat_after": (11, 20)},  # differs from the reviewed file
        {**steady, "stat_before": None, "stat_after": None},  # could not be observed
    ):
        assert accepted_worker_state(moved, Inspection()) is None


def test_worker_result_is_discarded_unless_it_applied_the_parents_review_override():
    from metroliza.reports.report_metadata_review import ReportMetadataOverride

    class Inspection:
        file_size_bytes, file_modified_ns = 10, 20
        sha256 = "a" * 64

    confirmed = ReportMetadataOverride(occurrence_id="occ-1", fingerprint="fp-1")
    other = ReportMetadataOverride(occurrence_id="occ-2", fingerprint="fp-2")
    base = {"state": {"k": 1}, "stat_before": (10, 20), "stat_after": (10, 20),
            "snapshot_sha256": Inspection.sha256}
    applied = {**base, "metadata_review_override": confirmed}
    assert accepted_worker_state(applied, Inspection(), confirmed) == {"k": 1}
    assert accepted_worker_state({**base, "metadata_review_override": None}, Inspection()) == {"k": 1}
    # A worker that missed (or got a different) confirmed override is never trusted.
    assert accepted_worker_state({**base, "metadata_review_override": None}, Inspection(), confirmed) is None
    assert accepted_worker_state({**applied, "metadata_review_override": other}, Inspection(), confirmed) is None
    assert accepted_worker_state(applied, Inspection(), None) is None


def test_worker_streams_and_opens_snapshot_with_original_report_identity(tmp_path, monkeypatch):
    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    database = str(tmp_path / "unused.sqlite3")
    backend = require_pdf_backend()
    # Keep the CMM pages small while making the real PDF cross multiple copy chunks.
    with backend.open(str(report)) as document:
        document.embfile_add("synthetic.bin", random.Random(9).randbytes(2 * SOURCE_HASH_CHUNK_BYTES + 37))
        document.saveIncr()
    assert report.stat().st_size > 2 * SOURCE_HASH_CHUNK_BYTES
    expected_digest = hashlib.sha256(report.read_bytes()).hexdigest()
    serial = CMMReportParser(str(report), database, metadata_parsing_mode="light")
    serial.prepare_for_two_stage_pipeline()

    source_opens, pdf_opens = [], []
    original_path_open, original_pdf_open = Path.open, backend.open

    def path_open(path, *args, **kwargs):
        if path == report:
            source_opens.append(path)
        return original_path_open(path, *args, **kwargs)

    def pdf_open(path):
        snapshot = Path(path)
        pdf_opens.append(snapshot)
        assert snapshot.parent == root and snapshot != report
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == expected_digest
        return original_pdf_open(path)

    monkeypatch.setattr(Path, "open", path_open)
    monkeypatch.setattr(backend, "open", pdf_open)
    owner = import_prepare_pool._create_prepare_snapshot_root()
    root = Path(owner.name)
    try:
        result = import_prepare_pool.prepare_cmm_report_in_worker(
            (str(report), database, "light", None, str(root))
        )
        assert source_opens == [report] and len(pdf_opens) == 1
        assert result["snapshot_sha256"] == expected_digest
        assert not list(root.iterdir())
        assert not Path(database).exists()
        for key, value in serial.export_prepared_state().items():
            if key != "stage_timings_s":
                assert result["state"][key] == value, key
    finally:
        owner.cleanup()
    assert not root.exists()


def test_worker_removes_snapshot_when_parsing_fails(tmp_path, monkeypatch):
    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    root = tmp_path / "snapshots"
    root.mkdir()

    def fail(_parser):
        assert len(list(root.glob("*.pdf"))) == 1
        raise OSError("synthetic parse error")

    monkeypatch.setattr(CMMReportParser, "prepare_for_two_stage_pipeline", fail)
    with pytest.raises(OSError, match="synthetic parse error"):
        import_prepare_pool.prepare_cmm_report_in_worker(
            (str(report), "unused", "light", None, str(root))
        )
    assert not list(root.iterdir())


@pytest.mark.parametrize("snapshot_sha256", [None, "0" * 64], ids=["missing", "wrong"])
def test_worker_digest_rejection_falls_back_to_serial_database(tmp_path, monkeypatch, snapshot_sha256):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 2)
    serial_db = tmp_path / "serial.sqlite3"
    _pool_env(monkeypatch, "0")
    serial = _run_import(source, serial_db)

    checked_reports = []

    def check_worker_state(result, inspection, review_override):
        checked_reports.append((result.get("snapshot_sha256"), inspection.sha256))
        result = dict(result)
        if snapshot_sha256 is None:
            result.pop("snapshot_sha256", None)
        else:
            result["snapshot_sha256"] = snapshot_sha256
        return accepted_worker_state(result, inspection, review_override)

    monkeypatch.setattr(import_prepare_pool, "accepted_worker_state", check_worker_state)
    counts = _count_in_process_work(monkeypatch)
    _pool_env(monkeypatch, "2")
    pooled_db = tmp_path / "pooled.sqlite3"
    pooled = _run_import(source, pooled_db)

    assert counts == {"hydrated": 0, "prepared_in_process": 2}
    assert len(checked_reports) == 2 and all(digest == expected for digest, expected in checked_reports)
    assert pooled.last_parse_result == serial.last_parse_result
    assert _dump_database(pooled_db) == _dump_database(serial_db)


def test_worker_count_policy(monkeypatch):
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    monkeypatch.delenv(MIN_REPORTS_ENV, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    monkeypatch.setattr(sys, "platform", "linux")

    assert resolve_prepare_worker_count(10) == 0  # tiny batch: start-up would dominate
    assert resolve_prepare_worker_count(500) == import_prepare_pool.MAX_AUTO_WORKERS
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    assert resolve_prepare_worker_count(500) == 0  # one spare core is not enough to pay off
    monkeypatch.setattr(os, "cpu_count", lambda: 12)

    monkeypatch.setenv(WORKERS_ENV, "0")
    assert resolve_prepare_worker_count(500) == 0
    monkeypatch.setenv(WORKERS_ENV, "3")
    assert resolve_prepare_worker_count(500) == 3
    assert resolve_prepare_worker_count(10) == 0
    monkeypatch.setenv(WORKERS_ENV, "garbage")
    assert resolve_prepare_worker_count(500) == 0


@pytest.mark.parametrize("platform", ["win32", "linux"])
@pytest.mark.parametrize("configured", ["auto", "3", "16"])
def test_frozen_build_stays_serial_even_with_explicit_workers(monkeypatch, platform, configured):
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    monkeypatch.delenv(MIN_REPORTS_ENV, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert resolve_prepare_worker_count(5000) == 0
    monkeypatch.setenv(WORKERS_ENV, configured)
    assert resolve_prepare_worker_count(5000) == 0


def test_complete_mode_and_small_batches_never_start_a_pool(tmp_path, monkeypatch):
    source = tmp_path / "reports"
    _write_synthetic_reports(source, 4)
    started = []
    monkeypatch.setattr(
        ImportPreparePool, "__init__", lambda self, *args, **kwargs: started.append(1)
    )
    monkeypatch.setenv(WORKERS_ENV, "2")
    monkeypatch.delenv(MIN_REPORTS_ENV, raising=False)  # default minimum is larger than 4
    _run_import(source, tmp_path / "small.sqlite3")
    assert started == []

    monkeypatch.setenv(MIN_REPORTS_ENV, "2")
    thread = ParseReportsThread(_plan(source, tmp_path / "complete.sqlite3"))
    thread.metadata_parsing_mode = "complete"
    assert thread._open_prepare_pool([]) is None
    assert started == []


def test_only_reports_approved_for_the_builtin_cmm_parser_are_sent_to_workers(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from metroliza.parsing import parse_reports_thread

    captured = {}

    class RecordingPool:
        def __init__(self, paths, **kwargs):
            captured["paths"] = list(paths)
            captured["workers"] = kwargs["workers"]

    monkeypatch.setattr(parse_reports_thread, "ImportPreparePool", RecordingPool)
    _pool_env(monkeypatch, "2")
    _write_synthetic_reports(tmp_path / "reports", 3)
    thread = ParseReportsThread(_plan(tmp_path / "reports", tmp_path / "db.sqlite3"))
    plugin_id = CMMReportParser.manifest.plugin_id
    items = [
        SimpleNamespace(report_path="a.pdf", selected_identity=SimpleNamespace(parser_id=plugin_id)),
        SimpleNamespace(report_path="b.pdf", selected_identity=SimpleNamespace(parser_id="external_plugin")),
        SimpleNamespace(report_path="c.pdf", selected_identity=None),
        SimpleNamespace(report_path="d.pdf", selected_identity=SimpleNamespace(parser_id=plugin_id)),
    ]

    assert thread._open_prepare_pool(items) is not None
    assert captured == {"paths": ["a.pdf", "d.pdf"], "workers": 2}
    thread._prepare_pool = None


def test_worker_state_is_never_applied_to_a_parser_that_is_not_the_builtin_cmm_parser(tmp_path):
    from types import SimpleNamespace

    class OtherParser:
        metadata_parsing_mode = "light"

    pool = SimpleNamespace(_parser_plugin_id=CMMReportParser.manifest.plugin_id, _mode="light")
    prepared = SimpleNamespace(
        parser=OtherParser(),
        resolution_evidence=SimpleNamespace(plugin_id=CMMReportParser.manifest.plugin_id),
    )
    assert ImportPreparePool._eligible(pool, prepared) is False


def test_cancel_during_unresolved_future_never_prepares_serially(tmp_path, monkeypatch):
    from concurrent.futures import Future

    _write_synthetic_reports(tmp_path / "reports", 2)
    _pool_env(monkeypatch, "2")
    thread = ParseReportsThread(_plan(tmp_path / "reports", tmp_path / "db.sqlite3"))
    counts = _count_in_process_work(monkeypatch)
    shutdown = []

    class CancellingFuture(Future):
        def result(self, timeout=None):
            thread.stop_parsing()
            return super().result(timeout=0.001)

    class UnresolvedExecutor:
        def __init__(self, **kwargs):
            pass

        def submit(self, *args):
            return CancellingFuture()

        def shutdown(self, **kwargs):
            shutdown.append(kwargs)

    monkeypatch.setattr(import_prepare_pool, "ProcessPoolExecutor", UnresolvedExecutor)
    thread.run()

    assert counts == {"hydrated": 0, "prepared_in_process": 0}
    result = thread.last_parse_result
    assert (result.imported_files, result.failed_files, result.cancelled_files) == (0, 0, 2)
    assert shutdown and shutdown[0]["cancel_futures"] is True


def test_needed_prepare_timeout_retires_pool_and_imports_serially(tmp_path, monkeypatch):
    from concurrent.futures import Future

    source = tmp_path / "reports"
    _write_synthetic_reports(source, 8)
    serial_db = tmp_path / "serial.sqlite3"
    _pool_env(monkeypatch, "0")
    serial = _run_import(source, serial_db)

    _pool_env(monkeypatch, "2")
    now = 0.0
    polls = []
    submitted = []
    shutdown = []

    class UnresolvedFuture(Future):
        def result(self, timeout=None):
            nonlocal now
            polls.append(timeout)
            now += timeout
            if len(polls) > 3:
                # The old unbounded loop can fail this test without hanging it.
                raise RuntimeError("too many polls")
            raise TimeoutError()

    class UnresolvedExecutor:
        def __init__(self, **kwargs):
            pass

        def submit(self, *args):
            future = UnresolvedFuture()
            submitted.append(future)
            return future

        def shutdown(self, **kwargs):
            shutdown.append(kwargs)

    monkeypatch.setattr(import_prepare_pool, "ProcessPoolExecutor", UnresolvedExecutor)
    monkeypatch.setattr(import_prepare_pool, "monotonic", lambda: now)
    monkeypatch.setattr(import_prepare_pool, "_RESULT_WAIT_SECONDS", 0.45, raising=False)
    counts = _count_in_process_work(monkeypatch)
    pooled_db = tmp_path / "pooled.sqlite3"
    pooled = _run_import(source, pooled_db)

    assert polls == pytest.approx([0.2, 0.2, 0.05])
    assert len(submitted) == 2 * import_prepare_pool.INFLIGHT_PER_WORKER
    assert all(future.cancelled() for future in submitted[1:])
    assert shutdown == [{"wait": True, "cancel_futures": True}]
    assert not pooled.parsing_canceled
    assert counts == {"hydrated": 0, "prepared_in_process": 8}
    assert pooled.last_parse_result == serial.last_parse_result
    assert _dump_database(pooled_db) == _dump_database(serial_db)


def _blocked_prepare_worker(task):
    """A deliberately stuck, core-dump-free worker for the shutdown regression."""
    import signal
    import time

    marker, _database, mode, _review_override, snapshot_root = task
    if mode == "ignore_terminate" and sys.platform != "win32":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with (Path(snapshot_root) / f"{os.getpid()}.pdf").open("xb") as snapshot:
        snapshot.write(b"synthetic snapshot")
        snapshot.flush()
        Path(marker).write_text(str(os.getpid()))
        while True:
            time.sleep(60)


@pytest.mark.parametrize("mode", ["light", "ignore_terminate"])
@pytest.mark.parametrize("cancel", [False, True])
def test_close_reaps_blocked_workers_and_manager_with_bounded_shutdown(tmp_path, monkeypatch, mode, cancel):
    import time

    monkeypatch.setattr(import_prepare_pool, "prepare_cmm_report_in_worker", _blocked_prepare_worker)
    monkeypatch.setattr(import_prepare_pool, "_RESULT_WAIT_SECONDS", 0.02)
    for cycle in range(2):
        markers = [tmp_path / f"{mode}-{cycle}-{index}.started" for index in range(2)]
        pool = ImportPreparePool(
            [str(marker) for marker in markers], database_path=str(tmp_path / "unused.sqlite3"),
            metadata_parsing_mode=mode, workers=2,
            parser_plugin_id=CMMReportParser.manifest.plugin_id,
        )
        executor = pool._executor
        children = list(executor._processes.values())
        manager = executor._executor_manager_thread
        owner = pool._snapshot_root
        root = Path(owner.name)
        cleanup = owner.cleanup

        def cleanup_after_reaping():
            assert all(not child.is_alive() and child.exitcode is not None for child in children)
            assert not manager.is_alive()
            cleanup()

        monkeypatch.setattr(owner, "cleanup", cleanup_after_reaping)
        try:
            deadline = time.monotonic() + 10
            while not all(marker.exists() for marker in markers) and time.monotonic() < deadline:
                time.sleep(0.01)
            assert all(marker.exists() for marker in markers), "both blocked workers must be running"
            assert len(list(root.glob("*.pdf"))) == 2
            force_wait = not cancel and cycle == 1
            if not cancel and not force_wait:
                # Skipped prefetch can still run after its Future leaves the window.
                pool._drop_before(len(markers))
                assert not pool._futures
            started = time.monotonic()
            if force_wait:
                assert pool._result(pool._futures[0]) is None
                assert not root.exists()
            pool.close(cancel=cancel)
            pool.close(cancel=cancel)
            assert time.monotonic() - started < 5
            assert all(not child.is_alive() and child.exitcode is not None for child in children)
            assert not manager.is_alive()
            assert not pool._futures
            assert not root.exists()
        finally:
            # Also reap on the deliberately failing pre-fix run; never leak test children.
            for child in children:
                if child.is_alive():
                    child.kill()
                child.join(timeout=5)
            executor.shutdown(wait=True, cancel_futures=True)


def test_owner_retains_pool_if_bounded_shutdown_fails(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _write_synthetic_reports(tmp_path / "reports", 2)
    thread = ParseReportsThread(_plan(tmp_path / "reports", tmp_path / "db.sqlite3"))

    def failed_close(**kwargs):
        raise RuntimeError("shutdown deadline")

    pool = SimpleNamespace(close=failed_close)
    thread._prepare_pool = pool
    thread.stop_parsing()
    with pytest.raises(RuntimeError, match="shutdown deadline"):
        thread._close_prepare_pool()
    assert thread._prepare_pool is pool
    thread._prepare_pool = None


def test_prepare_pool_retries_cleanup_with_the_same_owned_executor(monkeypatch):
    executor, attempts = object(), []
    monkeypatch.setattr(import_prepare_pool, "ProcessPoolExecutor", lambda **kwargs: executor)
    pool = ImportPreparePool(
        [], database_path="unused", metadata_parsing_mode="light", workers=2,
        parser_plugin_id="builtin",
    )
    root = Path(pool._snapshot_root.name)
    leftover = root / "synthetic.pdf"
    leftover.write_bytes(b"synthetic snapshot")

    def stop(owned):
        attempts.append(owned)
        assert leftover.exists()
        if len(attempts) == 1:
            raise RuntimeError("shutdown deadline")

    monkeypatch.setattr(import_prepare_pool, "_cancel_prepare_executor", stop)
    with pytest.raises(RuntimeError, match="shutdown deadline"):
        pool.close()
    assert pool._executor is executor
    assert leftover.exists()
    pool.close()
    pool.close()
    assert attempts == [executor, executor]
    assert not root.exists()


def test_packaged_windows_build_uses_separate_defaults_and_explicit_override(monkeypatch):
    monkeypatch.setattr(import_prepare_pool, "compute_workers_available", lambda: True)
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    monkeypatch.delenv(MIN_REPORTS_ENV, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    # Import workers are opt-in in the packaged Windows app (#1136 evidence, run 39151254630).
    assert resolve_prepare_worker_count(199) == 0
    assert resolve_prepare_worker_count(200) == 0
    assert resolve_prepare_worker_count(5000) == 0
    monkeypatch.setenv(WORKERS_ENV, "3")
    assert resolve_prepare_worker_count(199) == 0
    assert resolve_prepare_worker_count(5000) == 3


def test_prepare_executor_uses_shared_compute_context(monkeypatch):
    context, calls = object(), []
    monkeypatch.setattr(import_prepare_pool, 'spawn_context', lambda: context)

    class Executor:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(import_prepare_pool, 'ProcessPoolExecutor', Executor)
    pool = ImportPreparePool([], database_path='unused', metadata_parsing_mode='light',
                             workers=2, parser_plugin_id='builtin')
    root = Path(pool._snapshot_root.name)
    assert root.is_dir()
    pool.close()
    assert calls[0]['mp_context'] is context
    assert not root.exists()


def _partially_transmitted_prepare_worker(task):
    """Write a real result frame header and prefix, then block mid-transmission."""
    import multiprocessing.connection
    import struct
    import time

    marker = Path(task[0]).with_suffix(".sending")

    def partial_send(connection, buffer):
        connection._send(struct.pack("!i", len(buffer)))
        connection._send(buffer[:128])
        marker.write_text("partial result sent")
        while True:
            time.sleep(60)

    multiprocessing.connection.Connection._send_bytes = partial_send
    return {"state": {"large": bytes(4 * 1024 * 1024)}}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX framed result-pipe regression")
def test_run_cancel_during_partial_result_reaps_manager_and_cleans_inputs(tmp_path, monkeypatch):
    from threading import Event
    import time
    from types import SimpleNamespace

    _write_synthetic_reports(tmp_path / "reports", 2)
    _pool_env(monkeypatch, "2")
    thread = ParseReportsThread(_plan(tmp_path / "reports", tmp_path / "db.sqlite3"))
    receiving = Event()
    owned = {}
    cleaned = []
    errors = []
    monkeypatch.setattr(thread, "log_and_exit", errors.append)
    monkeypatch.setattr(
        import_prepare_pool, "prepare_cmm_report_in_worker", _partially_transmitted_prepare_worker
    )
    original_executor = import_prepare_pool.ProcessPoolExecutor

    def make_executor(**kwargs):
        executor = original_executor(**kwargs)
        reader = executor._result_queue._reader
        original_recv = reader._recv

        def receiving_body(size, *args):
            if size > 1024 * 1024:
                receiving.set()
            return original_recv(size, *args)

        reader._recv = receiving_body
        owned["executor"] = executor
        owned["result_writer"] = executor._result_queue._writer
        return executor

    monkeypatch.setattr(import_prepare_pool, "ProcessPoolExecutor", make_executor)
    original_open = thread._open_prepare_pool

    def open_and_cancel(items):
        pool = original_open(items)
        executor = pool._executor
        owned["children"] = list(executor._processes.values())
        owned["manager"] = executor._executor_manager_thread
        assert receiving.wait(15), "manager must enter reception of the large frame body"
        deadline = time.monotonic() + 5
        while not list((tmp_path / "reports").glob("*.sending")) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert list((tmp_path / "reports").glob("*.sending")), "worker must send a partial body"
        thread._extracted_archive_dir = SimpleNamespace(cleanup=lambda: cleaned.append(True))
        thread.stop_parsing()
        return pool

    monkeypatch.setattr(thread, "_open_prepare_pool", open_and_cancel)
    try:
        thread.run()
        assert not errors
        assert not owned["manager"].is_alive()
        assert all(not child.is_alive() and child.exitcode is not None for child in owned["children"])
        assert thread._prepare_pool is None
        assert thread._extracted_archive_dir is None and cleaned == [True]
        assert thread._resolved_report_root is None
        result = thread.last_parse_result
        assert (result.imported_files, result.failed_files, result.cancelled_files) == (0, 0, 2)
    finally:
        # Rescue the pre-fix failure without leaving a blocked manager at interpreter exit.
        for child in owned.get("children", ()):
            if child.is_alive():
                child.kill()
            child.join(timeout=5)
        executor = owned.get("executor")
        if executor is not None:
            owned["result_writer"].close()
            executor.shutdown(wait=True, cancel_futures=True)
        thread._prepare_pool = None


def test_run_handles_shutdown_failure_and_retains_inputs_until_retry(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from metroliza.parsing import parse_reports_thread

    _write_synthetic_reports(tmp_path / "reports", 2)
    thread = ParseReportsThread(_plan(tmp_path / "reports", tmp_path / "db.sqlite3"))
    errors, cleaned, finished, failed = [], [], [], []
    diagnostic = SimpleNamespace(
        stage=lambda *args, **kwargs: None,
        fail=failed.append,
        finish_import=lambda *args: finished.append(True),
    )
    monkeypatch.setattr(parse_reports_thread, "start_workflow_trace", lambda *args: diagnostic)
    monkeypatch.setattr(thread, "log_and_exit", errors.append)

    def failed_close(**kwargs):
        raise RuntimeError("shutdown deadline")

    pool = SimpleNamespace(close=failed_close)
    archive = SimpleNamespace(cleanup=lambda: cleaned.append(True))
    thread._prepare_pool = pool
    thread._extracted_archive_dir = archive
    thread.stop_parsing()
    thread.run()

    assert len(errors) == 1 and str(errors[0]) == "shutdown deadline"
    assert failed and finished == [True]
    assert thread._prepare_pool is pool and thread._extracted_archive_dir is archive
    assert not cleaned
    pool.close = lambda **kwargs: None
    thread._finish_import_resources(diagnostic)
    assert thread._prepare_pool is None and thread._extracted_archive_dir is None
    assert cleaned == [True]


def test_serial_policies_never_validate_the_package_identity(monkeypatch):
    # compute_workers_available() hashes the packaged executables on frozen Windows.
    calls = []
    monkeypatch.setattr(import_prepare_pool, "compute_workers_available", lambda: calls.append(1) or False)
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    monkeypatch.delenv(MIN_REPORTS_ENV, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert resolve_prepare_worker_count(5000) == 0  # packaged default: auto stays serial
    assert resolve_prepare_worker_count(10) == 0  # below the packaged minimum
    for configured in ("0", "garbage"):
        monkeypatch.setenv(WORKERS_ENV, configured)
        assert resolve_prepare_worker_count(5000) == 0
    assert calls == []
    monkeypatch.setenv(WORKERS_ENV, "3")
    assert resolve_prepare_worker_count(5000) == 0  # unavailable package keeps it serial
    assert calls == [1]


def test_prepared_persistence_state_roundtrip_and_legacy_fallback(tmp_path, monkeypatch):
    import pickle
    from metroliza.reports import report_repository as repository_module

    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    parser = CMMReportParser(str(report), str(tmp_path / "unused.sqlite3"))
    parser.prepare_for_two_stage_pipeline()
    state = pickle.loads(pickle.dumps(parser.export_prepared_state()))
    assert "_prepared_persistence_rows" not in state
    restored = CMMReportParser(str(report), str(tmp_path / "restored.sqlite3"))
    restored.apply_prepared_state(state)
    assert restored._prepared_persistence_rows is None
    repository = ReportRepository("unused.sqlite")
    expected = repository._measurement_rows(42, restored._prepared_measurement_rows)
    calls = []
    original = repository_module._mapping_measurement_row
    monkeypatch.setattr(repository_module, "_mapping_measurement_row", lambda *args: calls.append(1) or original(*args))
    assert repository._measurement_rows(42, restored._normalized_rows_for_persistence()) == expected
    assert len(calls) == len(expected)
    # Old worker states remain loadable, but cached rows of any version are ignored.
    for version in (1, 99):
        state["_prepared_persistence_rows"] = repository_module._PreparedMeasurementRows(
            version, state["_prepared_measurement_rows"], b"legacy", (("STALE",) * 19,))
        legacy = pickle.loads(pickle.dumps(state))
        restored.apply_prepared_state(legacy)
        assert restored._prepared_persistence_rows is None
        assert "_prepared_persistence_rows" not in restored.export_prepared_state()
        assert repository._measurement_rows(42, restored._normalized_rows_for_persistence()) == expected
    assert len(calls) == 3 * len(expected)


def test_real_import_pool_transfers_normalized_rows_without_persistence_cache(tmp_path, monkeypatch):
    from metroliza.reports import report_repository as module

    source = tmp_path / "reports"
    _write_synthetic_reports(source, 2)
    _pool_env(monkeypatch, "2")
    states, conversions = [], []
    original_apply = CMMReportParser.apply_prepared_state
    original_mapping = module._mapping_measurement_row

    def apply_state(parser, state):
        states.append(state)
        return original_apply(parser, state)

    monkeypatch.setattr(CMMReportParser, "apply_prepared_state", apply_state)
    monkeypatch.setattr(module, "_mapping_measurement_row", lambda *args: conversions.append(1) or original_mapping(*args))
    worker = _run_import(source, tmp_path / "pool.sqlite3")
    assert worker.last_parse_result.imported_files == 2
    assert len(states) == 2 and all("_prepared_persistence_rows" not in state for state in states)
    row_count = sum(len(state["_prepared_measurement_rows"]) for state in states)
    assert len(conversions) == row_count > 0
    assert len(_dump_database(tmp_path / "pool.sqlite3")["report_measurements"]) == row_count


def test_arbitrary_parser_subclasses_retain_generic_persistence(tmp_path):
    class CustomParser(CMMReportParser):
        def _persistence_measurements(self, rows):
            pytest.fail("new private helper must not dispatch to subclass hooks")

    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    parser = CustomParser(str(report), str(tmp_path / "generic.sqlite3"))
    parser.prepare_for_two_stage_pipeline()
    assert parser._prepared_persistence_rows is None
    parser.import_prepared_report_if_absent()
    assert _dump_database(tmp_path / "generic.sqlite3")["report_measurements"]



def test_native_row_resize_during_preparation_keeps_export_picklable(tmp_path):
    import pickle

    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    parser = CMMReportParser(str(report), str(tmp_path / "unused.sqlite3"))
    fired = []
    previous = sys.gettrace()

    def trace(frame, event, arg):
        if event == "return" and frame.f_code.co_name == "parse_measurements" and frame.f_locals.get("self") is parser:
            assert type(arg[0]) is dict
            arg[0]["ignored_resize"] = 1
            fired.append(1)
        return trace

    try:
        sys.settrace(trace)
        parser.prepare_for_two_stage_pipeline()
    finally:
        sys.settrace(previous)
    assert sys.gettrace() is previous and fired == [1]
    state = pickle.loads(pickle.dumps(parser.export_prepared_state()))
    assert "_prepared_persistence_rows" not in state
    assert state["_prepared_measurement_rows"][0]["ignored_resize"] == 1
    clean = [{key: value for key, value in row.items() if key != "ignored_resize"}
             for row in state["_prepared_measurement_rows"]]
    repository = ReportRepository("unused.sqlite")
    assert repository._measurement_rows(17, state["_prepared_measurement_rows"]) == repository._measurement_rows(17, clean)


def test_preparation_does_not_build_or_transfer_persistence_cache(tmp_path, monkeypatch):
    from metroliza.parsing import cmm_report_parser as module

    def unused(*args):
        pytest.fail("preparation must not build unused persistence tuples or source hashes")

    monkeypatch.setattr(module, "_prepare_measurement_rows", unused, raising=False)
    report, = _write_synthetic_reports(tmp_path / "reports", 1)
    parser = CMMReportParser(str(report), str(tmp_path / "unused.sqlite3"))
    parser.prepare_for_two_stage_pipeline()
    state = parser.export_prepared_state()
    assert state["_prepared_measurement_rows"]
    assert "_prepared_persistence_rows" not in state
