"""Bounded process pool for the CPU-bound preparation of a large report import (#1125).

Only the parse work (PDF open, tokenising, tolerances, metadata selection, row
normalisation) runs in worker processes. Parser resolution, source approval, the single
content verification (inside the write transaction) and all SQLite persistence stay on the
importing thread, which still
visits the reports in their original deterministic order. A worker that fails, times out
or dies never decides anything: that report is simply prepared in-process by the existing
code path, while cancellation stops preparation and reaps the owned processes.

This module must stay Qt-free: workers are spawned (never forked) and import it fresh.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from concurrent.futures.process import BrokenProcessPool
import logging
import os
from time import monotonic
from typing import Callable, Mapping, Sequence

from metroliza.reports.report_metadata_review import ReportMetadataOverride
from metroliza.shared.compute_budget import (
    IMPORT_PREPARE_DEFAULT_MIN_REPORTS,
    IMPORT_PREPARE_MAX_AUTO,
    IMPORT_PREPARE_MIN_REPORTS_ENV,
    IMPORT_PREPARE_WORKERS_ENV,
    import_prepare_workers,
)
from metroliza.shared.compute_worker import compute_workers_available, spawn_context

logger = logging.getLogger(__name__)

WORKERS_ENV = IMPORT_PREPARE_WORKERS_ENV
MIN_REPORTS_ENV = IMPORT_PREPARE_MIN_REPORTS_ENV
DEFAULT_MIN_REPORTS = IMPORT_PREPARE_DEFAULT_MIN_REPORTS
MAX_AUTO_WORKERS = IMPORT_PREPARE_MAX_AUTO
INFLIGHT_PER_WORKER = 3
_RESULT_POLL_SECONDS = 0.2
# Allow for spawn, queueing and slow inputs before giving up on prefetch.
_RESULT_WAIT_SECONDS = 120.0
_SHUTDOWN_GRACE_SECONDS = 1.0


class ImportPreparationCancelled(Exception):
    """The owner cancelled preparation; serial fallback must not run."""


def resolve_prepare_worker_count(report_count: int) -> int:
    """Return the worker-process count for a batch; 0 means prepare in-process.

    ``METROLIZA_IMPORT_PREPARE_WORKERS`` is ``auto`` (default), ``0`` (disabled) or an
    explicit count. Small batches stay serial because process start-up would dominate.
    Frozen builds stay serial, even with an explicit count, unless the supported
    compute executable passes package identity validation. The packaged Windows
    defaults are separate from the source policy and are measured by the built-package
    CI qualification (Issue #1134); the packaged app keeps the pool off unless the
    variable enables it (#1136). The rules live in ``metroliza.shared.compute_budget``.
    """

    return import_prepare_workers(report_count, available=compute_workers_available)


_WORKER_PARSER_CLASS = None


def _worker_parser_class():
    """Return the CMM parser variant used in workers; failures are logged by the owner."""

    global _WORKER_PARSER_CLASS
    if _WORKER_PARSER_CLASS is None:
        from metroliza.parsing.cmm_report_parser import CMMReportParser

        class _WorkerCMMReportParser(CMMReportParser):
            def log_and_exit(self, exception):
                raise exception

        _WORKER_PARSER_CLASS = _WorkerCMMReportParser
    return _WORKER_PARSER_CLASS


def initialize_prepare_worker() -> None:
    """Quiet, low-priority, core-dump-free worker start-up (the owner logs failures)."""

    from metroliza.shared.compute_worker import initialize_compute_runtime
    initialize_compute_runtime()
    logging.disable(logging.CRITICAL)
    try:
        os.nice(5)
    except (AttributeError, OSError):
        pass
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass
    _worker_parser_class()


def prepare_cmm_report_in_worker(
    task: tuple[str, str, str, ReportMetadataOverride | None],
) -> dict[str, object]:
    """Run the CPU-bound CMM report preparation for one source and return its state."""

    from metroliza.parsing.source_inspection import source_stat_signature

    source_path, database_path, metadata_parsing_mode, review_override = task
    stat_before = source_stat_signature(source_path)
    parser = _worker_parser_class()(
        source_path,
        database_path,
        connection=None,
        metadata_parsing_mode=metadata_parsing_mode,
    )
    # Apply confirmed values before metadata selection and identity derivation, just
    # as the importing thread does for in-process preparation.
    parser.metadata_review_override = review_override
    parser.prepare_for_two_stage_pipeline()
    return {
        "state": parser.export_prepared_state(),
        "stat_before": stat_before,
        "stat_after": source_stat_signature(source_path),
        "metadata_review_override": review_override,
    }


def accepted_worker_state(result, inspection, review_override=None) -> dict[str, object] | None:
    """Return a worker's prepared state only if the file stayed untouched while it was parsed.

    The worker's ``(size, mtime_ns)`` before and after parsing must equal each other and the
    signature of the importer's own inspection; otherwise the report is parsed again
    in-process. (The content hash verified right before persistence is the final authority.)
    The worker must also have applied exactly the parent's reviewed metadata override, so a
    confirmed correction can never be replaced by auto-extracted values.
    """

    reviewed = (inspection.file_size_bytes, inspection.file_modified_ns)
    if not (result["stat_before"] == result["stat_after"] == reviewed):
        return None
    if result.get("metadata_review_override") != review_override:
        return None
    return result["state"]


def _join_prepare_processes(processes, timeout: float) -> None:
    """Join a set of processes against one shared deadline, not one per worker."""

    deadline = monotonic() + timeout
    for process in processes:
        process.join(timeout=max(0.0, deadline - monotonic()))


def _stop_prepare_processes(processes) -> None:
    """Terminate, escalate and reap workers against bounded shared deadlines."""

    for process in processes:
        if process.is_alive():
            process.terminate()
    _join_prepare_processes(processes, _SHUTDOWN_GRACE_SECONDS)
    survivors = [process for process in processes if process.is_alive()]
    for process in survivors:
        process.kill()
    _join_prepare_processes(survivors, _SHUTDOWN_GRACE_SECONDS)


def _cancel_prepare_executor(executor) -> None:
    """Stop and reap owned workers before returning their inputs to the caller.

    Python 3.11 has no public ProcessPoolExecutor termination API. Keep access to
    its process/manager/queue handles isolated here until that API is available.
    Reap all writers before closing the parent's result writer. This delivers EOF
    even when the manager is already receiving a frame interrupted by termination.
    """

    processes = tuple((getattr(executor, "_processes", None) or {}).values())
    manager = getattr(executor, "_executor_manager_thread", None)
    call_queue = getattr(executor, "_call_queue", None)
    if call_queue is not None:
        # A terminated reader must not leave the manager joining a blocked feeder.
        call_queue.cancel_join_thread()
    _stop_prepare_processes(processes)
    workers_alive = any(process.is_alive() for process in processes)
    result_queue = getattr(executor, "_result_queue", None)
    if not workers_alive and result_queue is not None:
        # Closing only the reader cannot interrupt a recv already blocked in the
        # manager. With every worker reaped this is the last remaining writer.
        result_queue._writer.close()
    if manager is not None:
        manager.join(timeout=_SHUTDOWN_GRACE_SECONDS)
    if any(process.is_alive() for process in processes) or (
        manager is not None and manager.is_alive()
    ):
        raise RuntimeError("Import prepare pool did not stop within its shutdown deadline")
    # The manager is already joined, so shutdown cannot wait on unfinished tasks.
    executor.shutdown(wait=True, cancel_futures=True)


class ImportPreparePool:
    """Prefetch report preparation in worker processes, consumed in submission order."""

    def __init__(
        self,
        report_paths: Sequence[str],
        *,
        database_path: str,
        metadata_parsing_mode: str,
        workers: int,
        parser_plugin_id: str,
        should_cancel: Callable[[], bool] = lambda: False,
        metadata_review_overrides: Mapping[str, ReportMetadataOverride] | None = None,
    ) -> None:
        self._paths = [str(path) for path in report_paths]
        self._index = {path: position for position, path in enumerate(self._paths)}
        self._database_path = str(database_path)
        self._mode = str(metadata_parsing_mode)
        self._metadata_review_overrides = dict(metadata_review_overrides or {})
        self._parser_plugin_id = parser_plugin_id
        self._should_cancel = should_cancel
        self._window = max(2, int(workers)) * INFLIGHT_PER_WORKER
        self._futures: dict[int, object] = {}
        self._next_to_submit = 0
        self._broken = False
        self._executor = ProcessPoolExecutor(
            max_workers=int(workers),
            mp_context=spawn_context(),
            initializer=initialize_prepare_worker,
        )
        self._refill(0)

    def _refill(self, position: int) -> None:
        while (
            not self._broken
            and self._next_to_submit < len(self._paths)
            and self._next_to_submit < position + self._window
            and not self._should_cancel()
        ):
            index = self._next_to_submit
            self._next_to_submit += 1
            try:
                self._futures[index] = self._executor.submit(
                    prepare_cmm_report_in_worker,
                    (
                        self._paths[index], self._database_path, self._mode,
                        self._metadata_review_overrides.get(self._paths[index]),
                    ),
                )
            except Exception:  # pool is broken or shut down: stay in-process
                self._broken = True

    def _drop_before(self, position: int) -> None:
        for index in [i for i in self._futures if i < position]:
            self._futures.pop(index).cancel()

    def _result(self, future):
        deadline = monotonic() + _RESULT_WAIT_SECONDS
        while True:
            if self._should_cancel():
                raise ImportPreparationCancelled()
            remaining = max(0.0, deadline - monotonic())
            if remaining == 0.0 and not future.done():
                # Retire the pool before the owner can prepare or persist this report.
                self.close()
                logger.warning("Import prepare worker timed out; preparing reports in-process")
                return None
            try:
                if future.done():
                    # A completed worker can itself have raised TimeoutError.
                    return future.result()
                try:
                    return future.result(timeout=min(_RESULT_POLL_SECONDS, remaining))
                except FutureTimeoutError:
                    continue
            except Exception as exc:
                self._broken = self._broken or isinstance(exc, BrokenProcessPool)
                logger.debug("Import prepare worker failed: %s", type(exc).__name__)
                return None

    def _eligible(self, prepared) -> bool:
        from metroliza.parsing.cmm_report_parser import CMMReportParser

        evidence = getattr(prepared, "resolution_evidence", None)
        parser = prepared.parser
        return (
            type(parser) is CMMReportParser
            and evidence is not None
            and evidence.plugin_id == self._parser_plugin_id
            and getattr(parser, "metadata_parsing_mode", None) == self._mode
        )

    def apply_to(self, work_item, prepared) -> bool:
        """Hydrate ``prepared.parser`` from its worker result; False means prepare in-process."""

        if self._executor is None:
            return False
        position = self._index.get(str(work_item.report_path))
        if position is None:
            return False
        self._drop_before(position)
        self._refill(position)
        future = self._futures.pop(position, None)
        if future is None or not self._eligible(prepared):
            if future is not None:
                future.cancel()
            return False
        result = self._result(future)
        if result is None:
            return False
        state = accepted_worker_state(
            result,
            prepared.source_inspection,
            getattr(prepared.parser, "metadata_review_override", None),
        )
        if state is None:
            return False
        try:
            prepared.parser.apply_prepared_state(state)
        except (KeyError, TypeError, ValueError):
            return False
        return True

    def close(self, *, cancel: bool = False) -> None:
        """Discard unused prefetch on completion or cancellation, then reap owned workers."""

        if self._executor is None:
            return
        self._broken = True
        for future in self._futures.values():
            future.cancel()
        self._futures.clear()
        # A Future dropped from the window can still own a running worker.
        _cancel_prepare_executor(self._executor)
        self._executor = None
