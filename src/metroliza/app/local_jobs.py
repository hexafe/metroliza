"""One local Reports poll, suitable for manual use or an OS timer (#943)."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from itertools import islice
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

from metroliza.app.local_job_files import (
    PRESET, checked_directory, job_bytes, observed_file, read_job_json, read_local_job, write_job_file,
)
from metroliza.app.version import RELEASE_VERSION
from metroliza.shared.batch_outcomes import BatchItemStatus, BatchStatus, classify_batch
from metroliza.shared.exclusive_file_lock import FileLockTimeout, exclusive_file_lock

_LIMIT = 256
_DONE = {"generated", "skipped"}
_REVIEW = {"failed", "quarantined"}
_MODES = {"pause": "paused", "disable": "disabled", "resume": "enabled"}
_COMMANDS = ("run", "tick", "inspect", "retry", "cancel", *_MODES)


def _save(job, state):
    write_job_file(job.private / "queue.json", job_bytes(state), checkpoint=True)


def _read_state(job):
    state = read_job_json(job.private / "queue.json")
    if state["version"] != 1 or state["configuration_sha256"] != job.digest:
        raise ValueError("This output directory belongs to another configuration.")
    if state["active"] and not re.fullmatch("[a-f0-9]{32}", state["active"]["run_id"]):
        raise ValueError("Invalid run identity.")
    for key, entry in state["queue"].items():
        if key != entry["id"] or not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("Invalid item identity.")
        if entry["sha256"] is not None and not re.fullmatch("[a-f0-9]{64}", entry["sha256"]):
            raise ValueError("Invalid input identity.")
    return state


def _control(job, action):
    with exclusive_file_lock(job.output / ".metroliza-control.lock", timeout_seconds=1):
        if not os.path.lexists(job.private):
            job.private.mkdir(mode=0o700)
            _save(job, {"version": 1, "configuration_sha256": job.digest, "queue": {}, "active": None})
            write_job_file(job.private / "control.json", job_bytes({"mode": "enabled"}))
        checked_directory(job.private)
        state = _read_state(job)
        path = job.private / "control.json"
        control = read_job_json(path)
        active = state["active"]
        if action in _MODES:
            control["mode"] = _MODES[action]
        if action == "cancel" and not active:
            return {"status": "idle"}
        if action in {"cancel", "pause", "disable"} and active:
            control["cancel"] = active["run_id"]
        if action in _MODES or action == "cancel":
            write_job_file(path, job_bytes(control), checkpoint=True)
        return {
            "status": "cancel_requested" if action == "cancel" else control["mode"],
            "run_id": active["run_id"] if active else None, "items": _items(state),
        }


def _items(state):
    return [{k: v for k, v in entry.items() if k not in {"slot", "stamp", "since"}}
            for entry in state["queue"].values()]


def _observe(path, now):
    slot = hashlib.sha256(os.fsencode(path.name)).hexdigest()
    entry = {"slot": slot, "since": now, "status": "waiting", "sha256": None}
    try:
        entry["sha256"], entry["stamp"] = observed_file(path)
    except ValueError:
        entry.update(status="quarantined", reason="unsafe_or_oversize")
    except OSError:
        entry.update(status="failed", reason="unreadable")
    if now is None:
        entry["since"] = time.time()
    entry["id"] = hashlib.sha256((slot + str(entry["sha256"])).encode()).hexdigest()
    return entry


def _merge_observation(entry, old, retry):
    if not old:
        return entry
    if old["status"] in _DONE:
        return {**old, "status": "skipped", "import": "duplicate", "reason": "already_complete"}
    if old["status"] == "processing" or old.get("import"):
        return old
    if old["status"] in _REVIEW and old["id"] != retry:
        return old
    entry["failures"] = old.get("failures", 0)
    if entry.get("stamp") == old.get("stamp") and old.get("reason") != "missing":
        entry["since"] = min(old["since"], entry["since"])
    return entry


def _discover(job, state, now, retry):
    paths = list(islice(job.source.iterdir(), _LIMIT + 1))
    if len(paths) > _LIMIT:
        raise ValueError("Input limit exceeded.")
    queue, sources, slots = {}, {}, set()
    for path in sorted(paths):
        entry = _observe(path, now)
        key = entry["id"]
        slots.add(entry["slot"])
        sources[key] = path
        queue[key] = _merge_observation(entry, state["queue"].get(key), retry)
    superseded = []
    for key, old in state["queue"].items():
        if key in queue or old["status"] in _DONE:
            continue
        if old["status"] == "processing" or old.get("import"):
            queue[key] = old
        elif old["slot"] not in slots:
            queue[key] = {**old, "status": "failed", "reason": "missing"}
        else:
            superseded.append(key)
    if len(queue) > 2 * _LIMIT:
        raise ValueError("Queue limit exceeded.")
    state["queue"] = queue
    state["active"]["superseded"] = superseded
    return sources


def _outcome(state):
    statuses = {entry["status"] for entry in state["queue"].values()}
    if not statuses & _REVIEW:
        return "waiting" if statuses & {"waiting", "processing"} else "ready"
    outcome = classify_batch(
        BatchItemStatus.SUCCEEDED if status in _DONE else BatchItemStatus.FAILED for status in statuses
    )
    return "partial" if outcome == BatchStatus.PARTIAL else "failed"


def _finish(job, state, status, reason=None):
    run = state["active"]
    if run["status"] == "running":
        run.update(status=status, items=_items(state))
        if reason:
            run["reason"] = reason
        _save(job, state)
    write_job_file(job.output / f"run-{run['run_id']}.json", job_bytes(run))
    state["active"] = None
    _save(job, state)
    return run


def _cancelled(job, run_id):
    control = read_job_json(job.private / "control.json")
    return control["mode"] != "enabled" or control.get("cancel") == run_id


def _process(job, state, entry, path, cancelled):
    from metroliza.app.local_job_reports import (
        committed_report, import_job_report, publish_job_report, review_job_input,
    )

    # A previous process may have stopped between SQLite COMMIT and our checkpoint.
    if entry["status"] == "processing" and committed_report(job, entry["sha256"]) is not None:
        entry["import"] = "recovered"
    elif path is None:
        entry.update(status="failed", reason="missing")
        return
    else:
        entry.pop("import", None)
        if observed_file(path) != (entry["sha256"], entry["stamp"]):
            entry.update(status="failed", reason="changed")
            return
        reason = review_job_input(path, entry)
        if reason:
            entry.update(status="quarantined", reason=reason)
            return
        entry["status"] = "processing"
        _save(job, state)
        import_job_report(job, path, entry, cancelled)
    if entry.get("import") and not cancelled():
        _save(job, state)
        publish_job_report(job, entry, state["active"]["run_id"])


def _eligible(entry, retry, now, delay):
    if retry and retry != entry["id"]:
        return False
    if retry and entry.get("import"):
        entry.pop("reason", None)
        entry["status"] = "processing"
    return entry["status"] == "processing" or (
        entry["status"] == "waiting" and now - entry["since"] >= delay
    )


def _process_and_checkpoint(job, state, entry, path, cancelled):
    try:
        _process(job, state, entry, path, cancelled)
    except Exception:
        reason = "publication_failed" if entry.get("import") else "processing_failed"
        entry.update(status="failed", reason=reason)
    if entry["status"] == "failed":
        entry["failures"] = entry.get("failures", 0) + 1
        if entry["failures"] >= 2:
            entry["status"] = "quarantined"
    _save(job, state)


def _poll(job, state, now, retry):
    from metroliza.app.local_job_reports import check_job_artifact, check_job_store

    run_id = state["active"]["run_id"]

    def cancelled():
        return _cancelled(job, run_id)

    sources = _discover(job, state, now, retry)
    _save(job, state)
    if retry and retry not in state["queue"]:
        state["active"]["reason"] = "retry_input_changed"
        return "failed"
    check_job_store(job)
    for key, entry in state["queue"].items():
        if cancelled():
            break
        if entry.get("reason") == "already_complete":
            check_job_artifact(job, entry)
        if not _eligible(entry, retry, state["active"]["started_at"], job.stable_seconds):
            continue
        _process_and_checkpoint(job, state, entry, sources.get(key), cancelled)
    return "cancelled" if cancelled() else _outcome(state)


def _start(job, action, now, retry):
    state = _read_state(job)
    if state["active"]:
        _finish(job, state, "cancelled", "interrupted")
    control = read_job_json(job.private / "control.json")
    if control["mode"] != "enabled":
        return {"status": control["mode"]}
    started = time.time() if now is None else now
    if action == "tick" and started < state.get("next_due", 0):
        return {"status": "not_due"}
    if retry is not None and state["queue"].get(retry, {}).get("status") not in _REVIEW:
        raise ValueError("Select a failed or quarantined item.")
    state["active"] = {
        "version": 1, "run_id": uuid4().hex, "application_version": RELEASE_VERSION, "preset": PRESET,
        "configuration_sha256": job.digest, "started_at": started, "trigger": action, "status": "running",
    }
    state["next_due"] = started + job.interval_seconds
    _save(job, state)
    try:
        status = _poll(job, state, now, retry)
    except KeyboardInterrupt:
        _finish(job, state, "cancelled", "interrupted")
        raise
    except Exception:
        return _finish(job, state, "failed", "scan_or_store_failed")
    return _finish(job, state, status)


def execute_job(path, action, *, now=None, item=None):
    """Run one bounded poll or control operation. The clock is injectable for tests."""
    if action not in _COMMANDS or (action == "retry") != bool(item):
        raise ValueError("Invalid job action.")
    job = read_local_job(Path(path))
    try:
        result = _control(job, action)
        if action not in {"run", "tick", "retry"}:
            return result
        with exclusive_file_lock(job.private / "run.lock", timeout_seconds=0), exclusive_file_lock(
            job.store / ".metroliza.lock", timeout_seconds=0,
        ):
            return _start(job, action, now, item)
    except FileLockTimeout:
        return {"status": "busy"}


class _JobArguments(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid job arguments.")


def local_job_command(argv=None):
    parser = _JobArguments(prog="python -m metroliza.app.local_jobs", allow_abbrev=False)
    parser.add_argument("action", choices=_COMMANDS)
    parser.add_argument("job", type=Path)
    parser.add_argument("--item")
    level = logging.root.manager.disable
    overrides = {k: os.environ.pop(k) for k in ("PYMUPDF_MESSAGE", "PYMUPDF_LOG", "MUPDF_CPPYY") if k in os.environ}
    try:
        args = parser.parse_args(argv)
        logging.disable(logging.CRITICAL)
        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            result = execute_job(args.job, args.action, item=args.item)
    except KeyboardInterrupt:
        result = {"status": "cancelled"}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        result = {"status": "invalid"}
    except Exception:
        result = {"status": "error"}
    finally:
        logging.disable(level)
        os.environ.update(overrides)
    sys.stdout.write(json.dumps({"version": 1, **result}) + "\n")
    return {"cancelled": 130, "error": 1, "invalid": 2, "failed": 2, "busy": 2, "partial": 3}.get(result["status"], 0)


if __name__ == "__main__":
    raise SystemExit(local_job_command())
