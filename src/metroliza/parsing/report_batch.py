"""Execute a report batch independently of the Qt worker."""

import logging
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path

from metroliza.parsing import report_parser_factory
from metroliza.parsing.import_prepare_pool import ImportPreparationCancelled
from metroliza.parsing.parser_plugin_contracts import infer_source_format
from metroliza.parsing.preflight import SelectedReportIdentity
from metroliza.parsing.source_inspection import (
    SourceChangedAfterInspectionError,
    SourceInspectionContext,
)
from metroliza.reports.report_repository import ReportImportDisposition, compute_sha256
from metroliza.shared.log_context import build_parse_log_extra, get_operation_logger

# Keep the historical logger namespace and operation so records, filters and
# handlers behave exactly as they did while this code lived in the worker module.
logger = get_operation_logger(logging.getLogger("metroliza.parsing.parse_reports_thread"), "parse_reports")


@dataclass(frozen=True)
class ParseBatchResult:
    parsed_files: int
    total_files: int
    failed_files: int = 0
    skipped_files: int = 0
    preflight_duplicate_files: int = 0
    preflight_unsupported_files: int = 0
    preflight_ambiguous_files: int = 0
    preflight_unreadable_files: int = 0
    preflight_changed_files: int = 0
    selected_files: int = 0
    imported_files: int = 0
    already_present_files: int = 0
    intentionally_excluded_files: int = 0
    cancelled_files: int = 0


@dataclass(frozen=True)
class _SelectedReportWorkItem:
    report_path: str | Path
    selected_identity: SelectedReportIdentity | None = None
    # Inspection created while approving the plan; its digest is only provisional until the
    # final in-transaction verification (see SourceInspectionContext.verified_sha256()).
    source_inspection: SourceInspectionContext | None = field(default=None, compare=False)


@dataclass(frozen=True)
class _PreparedReportWorkItem:
    report_path: str | Path
    selected_identity: SelectedReportIdentity | None
    source_inspection: SourceInspectionContext
    parser: object
    resolution_evidence: report_parser_factory.ParserResolutionEvidence | None


class _SelectedReportApprovalDriftError(ValueError):
    """Raised when per-report evidence no longer matches the import plan."""


def _coerce_selected_report_work_item(report) -> _SelectedReportWorkItem:
    if isinstance(report, _SelectedReportWorkItem):
        return report
    return _SelectedReportWorkItem(report_path=report)


def _selected_report_fingerprint(sha256_value: str | None) -> str | None:
    return f"sha256:{sha256_value}" if sha256_value else None


def _require_selected_source_approval(
    work_item: _SelectedReportWorkItem,
    source_inspection: SourceInspectionContext,
    *,
    verify_current: bool,
) -> None:
    identity = work_item.selected_identity
    if identity is None:
        return
    if not verify_current:
        source_inspection.require_unchanged_size()
    sha256_value = (
        source_inspection.verified_sha256() if verify_current else source_inspection.sha256
    )
    if _selected_report_fingerprint(sha256_value) != identity.fingerprint:
        raise _SelectedReportApprovalDriftError(
            f"Selected report content no longer matches reviewed approval: {identity.occurrence_id}"
        )


def _require_prepared_report_approval(
    prepared: _PreparedReportWorkItem,
    *,
    verify_current: bool = True,
) -> None:
    """Check parser and source approval; ``verify_current`` is the one content rehash."""

    identity = prepared.selected_identity
    if identity is None:
        return
    if getattr(prepared.parser, "source_inspection_context", None) is not (
        prepared.source_inspection
    ):
        raise _SelectedReportApprovalDriftError(
            f"Parser source inspection changed for {identity.occurrence_id}"
        )
    evidence = prepared.resolution_evidence
    if (
        evidence is None
        or getattr(prepared.parser, "parser_resolution_evidence", None) is not evidence
        or evidence.plugin_id != identity.parser_id
        or evidence.registry_generation_id != identity.registry_generation_id
        or report_parser_factory.get_registry_snapshot().generation_id
        != identity.registry_generation_id
    ):
        raise _SelectedReportApprovalDriftError(
            f"Parser approval changed for {identity.occurrence_id}"
        )
    _require_selected_source_approval(
        _SelectedReportWorkItem(prepared.report_path, identity),
        prepared.source_inspection,
        verify_current=verify_current,
    )


def build_source_file_fingerprint(
    report_path,
    source_inspection: SourceInspectionContext | None = None,
):
    inspection = source_inspection or SourceInspectionContext.from_path(
        report_path,
        source_format=infer_source_format(report_path),
    )
    sha256_value = inspection.sha256
    if sha256_value is None:
        sha256_value = compute_sha256(report_path)
    return f"sha256:{sha256_value}"


def _exception_traceback_text(exception):
    return "".join(traceback.format_exception(type(exception), exception, exception.__traceback__)).rstrip()


def _format_parser_resolution_diagnostics(diagnostics) -> str:
    selected = diagnostics.selected.plugin_id if diagnostics.selected is not None else "none"
    candidate_parts = []
    for candidate in diagnostics.candidates_considered:
        reasons = ",".join(candidate.reasons) if candidate.reasons else "-"
        warnings = ",".join(candidate.warnings) if candidate.warnings else "-"
        outcome = getattr(getattr(candidate, "outcome", None), "value", None) or "legacy"
        semantic_rows = getattr(candidate, "semantic_row_count", None)
        semantic_rows_text = "legacy" if semantic_rows is None else str(semantic_rows)
        candidate_parts.append(
            f"{candidate.plugin_id}:can_parse={candidate.can_parse}:confidence={candidate.confidence}:"
            f"outcome={outcome}:semantic_rows={semantic_rows_text}:"
            f"reasons={reasons}:warnings={warnings}"
        )

    generation_id = getattr(diagnostics, "registry_generation_id", None) or "-"
    competing = ",".join(getattr(diagnostics, "ambiguous_plugin_ids", ()) or ()) or "-"
    origins = ",".join(
        f"{plugin_id}:{origin}"
        for plugin_id, origin in (getattr(diagnostics, "registration_origins", ()) or ())
    ) or "-"
    registry_errors = "|".join(
        getattr(diagnostics, "registry_load_errors", ()) or ()
    ) or "-"
    return (
        f"resolver_generation={generation_id} resolver_selected={selected} "
        f"resolver_rejected_reason={diagnostics.rejected_reason or '-'} "
        f"resolver_ambiguous={competing} "
        f"resolver_origins=[{origins}] resolver_registry_errors=[{registry_errors}] "
        f"resolver_candidates=[{'; '.join(candidate_parts) if candidate_parts else '-'}]"
    )


def _parser_resolution_diagnostic_summary(report) -> str:
    try:
        diagnostics = report_parser_factory.resolve_parser_with_diagnostics(report)
    except Exception as exc:  # pragma: no cover - defensive logging path
        return f"resolver_diagnostics_error={type(exc).__name__}: {exc}"
    return _format_parser_resolution_diagnostics(diagnostics)


def _log_unsupported_report_skip(
    report,
    exception,
    processed_files,
    total_files,
    *,
    cancel_flag=False,
):
    resolver_summary = _format_parser_resolution_diagnostics(exception.diagnostics)
    logger.info(
        "Parse skipped unsupported report: file=%s %s",
        report,
        resolver_summary,
        extra=build_parse_log_extra(
            source_path=report,
            total_files=total_files,
            parsed_count=processed_files,
            cancel_flag=cancel_flag,
        )
        | {
            "source_file": str(report),
            "stage": "parser_selection",
            "skip_reason": "unsupported_report_format",
            "parser_resolution": resolver_summary,
        },
    )


def _log_parse_file_failure(report, stage, exception, processed_files, total_files, *, cancel_flag=False):
    exception_class = type(exception).__name__
    exception_message = str(exception)
    traceback_text = _exception_traceback_text(exception)
    resolver_summary = ""
    if str(stage) == "parser":
        diagnostics = getattr(exception, "diagnostics", None)
        if diagnostics is not None:
            resolver_summary = _format_parser_resolution_diagnostics(diagnostics)
        elif exception_class == "ValueError" and "Unsupported report format" in exception_message:
            resolver_summary = _parser_resolution_diagnostic_summary(report)
    resolver_suffix = f" {resolver_summary}" if resolver_summary else ""
    exc_info = (
        (type(exception), exception, exception.__traceback__)
        if exception.__traceback__ is not None
        else None
    )
    logger.warning(
        "Parse report failed: file=%s stage=%s exception=%s message=%s%s",
        report,
        stage,
        exception_class,
        exception_message,
        resolver_suffix,
        exc_info=exc_info,
        extra=build_parse_log_extra(
            source_path=report,
            total_files=total_files,
            parsed_count=processed_files,
            cancel_flag=cancel_flag,
        )
        | {
            "source_file": str(report),
            "stage": str(stage),
            "exception_class": exception_class,
            "exception_message": exception_message,
            "traceback": traceback_text,
            "parser_resolution": resolver_summary,
        },
    )


def _release_report_inspections(work_items):
    for item in work_items:
        if item.source_inspection is not None:
            item.source_inspection.release_extracted_text()


def parse_new_reports(
    report_paths,
    report_fingerprints,
    parser_factory,
    persist_report,
    should_cancel=lambda: False,
    on_progress=None,
    on_file_parsed=None,
    on_file_failed=None,
    enable_two_stage_pipeline=False,
    worker_count=None,
    log_file_failures=True,
    on_file_imported=None,
    require_typed_persistence_outcome=False,
    on_file_accepted=None,
    prepare_pool=None,
    on_parser_activity=None,
    on_parser_worker_state=None,
):
    # Keep source evidence on each item, but release its potentially large text
    # representations even when processing aborts or leaves a cancelled suffix.
    work_items = tuple(_coerce_selected_report_work_item(report) for report in report_paths)
    work_items = tuple(
        replace(item, source_inspection=item.source_inspection or SourceInspectionContext.from_path(
            item.report_path, source_format=infer_source_format(item.report_path)
        ))
        for item in work_items
    )
    try:
        return _parse_new_reports(
            work_items, report_fingerprints, parser_factory, persist_report,
            should_cancel=should_cancel, on_progress=on_progress,
            on_file_parsed=on_file_parsed, on_file_failed=on_file_failed,
            enable_two_stage_pipeline=enable_two_stage_pipeline, worker_count=worker_count,
            log_file_failures=log_file_failures, on_file_imported=on_file_imported,
            require_typed_persistence_outcome=require_typed_persistence_outcome,
            on_file_accepted=on_file_accepted, prepare_pool=prepare_pool,
            on_parser_activity=on_parser_activity,
            on_parser_worker_state=on_parser_worker_state,
        )
    finally:
        _release_report_inspections(work_items)


def _parse_new_reports(
    report_paths,
    report_fingerprints,
    parser_factory,
    persist_report,
    should_cancel=lambda: False,
    on_progress=None,
    on_file_parsed=None,
    on_file_failed=None,
    enable_two_stage_pipeline=False,
    worker_count=None,
    log_file_failures=True,
    on_file_imported=None,
    require_typed_persistence_outcome=False,
    on_file_accepted=None,
    prepare_pool=None,
    on_parser_activity=None,
    on_parser_worker_state=None,
):
    work_items = tuple(_coerce_selected_report_work_item(report) for report in report_paths)
    parsed_files = 0
    imported_files = 0
    already_present_files = 0
    failed_files = 0
    skipped_files = 0
    changed_files = 0
    total_files = len(work_items)

    def _record_parser_activity(parser):
        if parser is not None and on_parser_activity is not None:
            try:
                on_parser_activity(parser)
            except Exception:
                # Diagnostic collection must not change parse, persistence, or cancel outcomes.
                return

    def _set_parser_worker_active(active):
        if on_parser_worker_state is not None:
            try:
                on_parser_worker_state(active)
            except Exception:
                return

    def _record_persistence_outcome(outcome):
        nonlocal parsed_files, imported_files, already_present_files
        if require_typed_persistence_outcome:
            if outcome is ReportImportDisposition.IMPORTED:
                imported_files += 1
            elif outcome is ReportImportDisposition.ALREADY_PRESENT:
                already_present_files += 1
            else:
                raise TypeError(
                    "Normal report import persistence must return ReportImportDisposition"
                )
        else:
            imported_files += 1
        parsed_files = imported_files + already_present_files

    def _emit_processed_progress():
        if on_progress:
            on_progress(
                parsed_files + failed_files + skipped_files + changed_files,
                total_files,
            )

    def _record_unsupported_skip(report, exception):
        nonlocal skipped_files
        skipped_files += 1
        processed_files = parsed_files + failed_files + skipped_files + changed_files
        _log_unsupported_report_skip(
            report,
            exception,
            processed_files,
            total_files,
        )
        _emit_processed_progress()

    def _record_file_failure(report, stage, exception):
        nonlocal failed_files
        failed_files += 1
        processed_files = parsed_files + failed_files + skipped_files + changed_files
        setattr(exception, "_metroliza_parse_failure_stage", str(stage))
        if log_file_failures:
            _log_parse_file_failure(
                report,
                stage,
                exception,
                processed_files,
                total_files,
            )
        if on_file_failed:
            on_file_failed(report, exception, processed_files, total_files)
        _emit_processed_progress()

    def _record_approval_drift(report, exception):
        nonlocal changed_files
        changed_files += 1
        logger.info(
            "Selected report approval changed before persistence: file=%s reason=%s",
            report,
            exception,
            extra=build_parse_log_extra(
                source_path=report,
                total_files=total_files,
                parsed_count=(parsed_files + failed_files + skipped_files + changed_files),
                cancel_flag=False,
            )
            | {
                "source_file": str(report),
                "stage": "selected_report_approval",
                "skip_reason": "selected_report_approval_changed",
            },
        )
        _emit_processed_progress()

    def _inspect_work_item(work_item):
        report = work_item.report_path
        source_inspection = work_item.source_inspection or SourceInspectionContext.from_path(
            report,
            source_format=infer_source_format(report),
        )
        _require_selected_source_approval(
            work_item,
            source_inspection,
            verify_current=False,
        )
        fingerprint = build_source_file_fingerprint(report, source_inspection)
        return source_inspection, fingerprint

    def _construct_prepared_report(work_item, source_inspection):
        identity = work_item.selected_identity
        parser = report_parser_factory.invoke_parser_factory(
            parser_factory,
            work_item.report_path,
            source_inspection=source_inspection,
            expected_plugin_id=(identity.parser_id if identity is not None else None),
            expected_registry_generation_id=(
                identity.registry_generation_id if identity is not None else None
            ),
        )
        evidence = getattr(parser, "parser_resolution_evidence", None)
        prepared = _PreparedReportWorkItem(
            report_path=work_item.report_path,
            selected_identity=identity,
            source_inspection=source_inspection,
            parser=parser,
            resolution_evidence=(
                evidence
                if isinstance(
                    evidence,
                    report_parser_factory.ParserResolutionEvidence,
                )
                else None
            ),
        )
        if identity is not None:
            # Parser/registry evidence now; the final content rehash happens inside
            # the persistence transaction, after the write lock is acquired.
            _require_prepared_report_approval(prepared, verify_current=False)
        return prepared

    def _is_selected_approval_drift(work_item, exception):
        return work_item.selected_identity is not None and isinstance(
            exception,
            (
                _SelectedReportApprovalDriftError,
                report_parser_factory.ParserApprovalMismatchError,
                report_parser_factory.ParserAmbiguityError,
                SourceChangedAfterInspectionError,
            ),
        )

    def _prepare_report(work_item, prepared):
        """Prepare in a worker process when it produced this report's state, else in-process."""

        if should_cancel():
            raise ImportPreparationCancelled()
        if prepare_pool is not None and prepare_pool.apply_to(work_item, prepared):
            return
        if should_cancel():
            raise ImportPreparationCancelled()
        prepared.parser.prepare_for_two_stage_pipeline()

    if enable_two_stage_pipeline:
        max_workers = worker_count or max(1, min(8, os.cpu_count() or 1))

        def _stage1_worker(work_item, enqueued_at, source_inspection):
            parser = None
            try:
                try:
                    prepared = _construct_prepared_report(
                        work_item,
                        source_inspection,
                    )
                except Exception as exc:
                    setattr(exc, "_metroliza_parse_failure_stage", "parser")
                    raise
                parser = prepared.parser
                stage_timings = getattr(parser, "stage_timings_s", None)
                if isinstance(stage_timings, dict):
                    stage_timings["stage1_queue_wait_s"] = max(0.0, time.perf_counter() - enqueued_at)

                prepare_method = getattr(parser, "prepare_for_two_stage_pipeline", None)
                if callable(prepare_method):
                    try:
                        prepare_method()
                    except Exception as exc:
                        setattr(exc, "_metroliza_parse_failure_stage", "prepare")
                        raise
                    finally:
                        _record_parser_activity(parser)

                return prepared, time.perf_counter()

            finally:
                source_inspection.release_extracted_text()

        executor = ThreadPoolExecutor(max_workers=max_workers)
        futures = []
        cancel_requested = False

        try:
            for work_item in work_items:
                if should_cancel():
                    cancel_requested = True
                    break
                report = work_item.report_path
                try:
                    source_inspection, fingerprint = _inspect_work_item(work_item)
                except Exception as exc:
                    work_item.source_inspection.release_extracted_text()
                    if _is_selected_approval_drift(work_item, exc):
                        _record_approval_drift(report, exc)
                        continue
                    _record_file_failure(report, "inspection", exc)
                    continue
                if not require_typed_persistence_outcome and fingerprint in report_fingerprints:
                    source_inspection.release_extracted_text()
                    parsed_files += 1
                    already_present_files += 1
                    _emit_processed_progress()
                    continue
                enqueued_at = time.perf_counter()
                _set_parser_worker_active(True)
                try:
                    future = executor.submit(
                        _stage1_worker,
                        work_item,
                        enqueued_at,
                        source_inspection,
                    )
                except Exception:
                    _set_parser_worker_active(False)
                    raise
                future.add_done_callback(
                    lambda _future: _set_parser_worker_active(False)
                )
                futures.append((work_item, fingerprint, future))

            future_context = {
                future: (work_item, fingerprint) for work_item, fingerprint, future in futures
            }
            for future in as_completed(future_context):
                if should_cancel():
                    cancel_requested = True
                    break

                report_parse_start = time.perf_counter()
                work_item, fingerprint = future_context[future]
                report = work_item.report_path
                try:
                    prepared, stage1_completed_at = future.result()
                except report_parser_factory.UnsupportedReportFormatError as exc:
                    _record_unsupported_skip(report, exc)
                    continue
                except Exception as exc:
                    if _is_selected_approval_drift(work_item, exc):
                        _record_approval_drift(report, exc)
                        continue
                    _record_file_failure(
                        report,
                        getattr(exc, "_metroliza_parse_failure_stage", "parser"),
                        exc,
                    )
                    continue
                if (
                    prepared.report_path != report
                    or prepared.selected_identity is not work_item.selected_identity
                ):
                    _record_approval_drift(
                        report,
                        _SelectedReportApprovalDriftError(
                            "Two-stage result no longer matches its selected report"
                        ),
                    )
                    continue
                parser = prepared.parser

                stage_timings = getattr(parser, "stage_timings_s", None)
                if isinstance(stage_timings, dict):
                    stage_timings["stage2_queue_wait_s"] = max(
                        0.0, time.perf_counter() - stage1_completed_at
                    )

                if require_typed_persistence_outcome or fingerprint not in report_fingerprints:
                    try:
                        _require_prepared_report_approval(
                            prepared, verify_current=not require_typed_persistence_outcome
                        )
                        if should_cancel():
                            cancel_requested = True
                            break
                        try:
                            outcome = persist_report(parser)
                        finally:
                            _record_parser_activity(parser)
                        _record_persistence_outcome(outcome)
                    except Exception as exc:
                        if _is_selected_approval_drift(work_item, exc):
                            _record_approval_drift(report, exc)
                            continue
                        _record_file_failure(report, "persistence", exc)
                        continue
                    report_fingerprints.add(fingerprint)
                    if on_file_imported and (
                        not require_typed_persistence_outcome
                        or outcome is ReportImportDisposition.IMPORTED
                    ):
                        on_file_imported(report, parser)
                    if on_file_accepted and require_typed_persistence_outcome:
                        on_file_accepted(work_item, parser, outcome)
                else:
                    already_present_files += 1
                parsed_files = imported_files + already_present_files
                parse_duration_s = time.perf_counter() - report_parse_start

                if on_file_parsed:
                    on_file_parsed(parser, parsed_files, total_files, parse_duration_s)

                _emit_processed_progress()

        finally:
            for _, _, future in futures:
                if not future.done():
                    future.cancel()

            executor.shutdown(wait=not cancel_requested, cancel_futures=True)

        return ParseBatchResult(
            parsed_files=parsed_files,
            total_files=total_files,
            failed_files=failed_files,
            skipped_files=skipped_files,
            preflight_changed_files=changed_files,
            selected_files=total_files,
            imported_files=imported_files,
            already_present_files=already_present_files,
            cancelled_files=max(
                0,
                total_files - parsed_files - failed_files - skipped_files - changed_files,
            ),
        )

    for work_item in work_items:
        try:
            if should_cancel():
                break

            report = work_item.report_path
            report_parse_start = time.perf_counter()
            try:
                source_inspection, fingerprint = _inspect_work_item(work_item)
            except Exception as exc:
                if _is_selected_approval_drift(work_item, exc):
                    _record_approval_drift(report, exc)
                    continue
                _record_file_failure(report, "inspection", exc)
                continue
            if require_typed_persistence_outcome or fingerprint not in report_fingerprints:
                try:
                    prepared = _construct_prepared_report(work_item, source_inspection)
                except report_parser_factory.UnsupportedReportFormatError as exc:
                    _record_unsupported_skip(report, exc)
                    continue
                except Exception as exc:
                    if _is_selected_approval_drift(work_item, exc):
                        _record_approval_drift(report, exc)
                        continue
                    _record_file_failure(report, "parser", exc)
                    continue
                parser = prepared.parser

                try:
                    if require_typed_persistence_outcome:
                        try:
                            _prepare_report(work_item, prepared)
                        finally:
                            _record_parser_activity(parser)
                    _require_prepared_report_approval(
                        prepared, verify_current=not require_typed_persistence_outcome
                    )
                    if should_cancel():
                        break
                    try:
                        outcome = persist_report(parser)
                    finally:
                        _record_parser_activity(parser)
                    _record_persistence_outcome(outcome)
                except ImportPreparationCancelled:
                    break
                except Exception as exc:
                    if _is_selected_approval_drift(work_item, exc):
                        _record_approval_drift(report, exc)
                        continue
                    _record_file_failure(report, "persistence", exc)
                    continue
                report_fingerprints.add(fingerprint)
                if on_file_imported and (
                    not require_typed_persistence_outcome
                    or outcome is ReportImportDisposition.IMPORTED
                ):
                    on_file_imported(report, parser)
                if on_file_accepted and require_typed_persistence_outcome:
                    on_file_accepted(work_item, parser, outcome)
            else:
                parser = None
                already_present_files += 1
            parsed_files = imported_files + already_present_files
            parse_duration_s = time.perf_counter() - report_parse_start

            if on_file_parsed:
                on_file_parsed(parser, parsed_files, total_files, parse_duration_s)

            _emit_processed_progress()

        finally:
            work_item.source_inspection.release_extracted_text()

    return ParseBatchResult(
        parsed_files=parsed_files,
        total_files=total_files,
        failed_files=failed_files,
        skipped_files=skipped_files,
        preflight_changed_files=changed_files,
        selected_files=total_files,
        imported_files=imported_files,
        already_present_files=already_present_files,
        cancelled_files=max(
            0,
            total_files - parsed_files - failed_files - skipped_files - changed_files,
        ),
    )
