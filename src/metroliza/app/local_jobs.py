"""One local Reports poll, suitable for manual use or an OS timer (#943)."""

import hashlib
from itertools import islice
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

from metroliza.app.local_job_files import (
    PRESET, checked_directory, job_bytes, observed_file, read_job_json, read_local_job,
    recover_publication_link, write_job_file,
)
from metroliza.app.version import RELEASE_VERSION
from metroliza.shared.batch_outcomes import BatchItemStatus, BatchStatus, classify_batch
from metroliza.shared.exclusive_file_lock import FileLockTimeout, exclusive_file_lock
from metroliza.shared.staging_directories import staging_directory

_LIMIT = 256
_DONE = {"generated", "skipped"}
_REVIEW = {"failed", "quarantined"}
_MODES = {"pause": "paused", "disable": "disabled", "resume": "enabled"}
JOB_ACTIONS = ("run", "tick", "inspect", "retry", "dismiss", "cancel", *_MODES)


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


def _initial_state(job):
    return {"version": 1, "configuration_sha256": job.digest, "queue": {}, "active": None}


def _initialize(job):
    """Publish both files together. Repair only unmistakable, unused legacy state."""
    if not os.path.lexists(job.private):
        with staging_directory(job.output, prefix=".job-init-") as directory:
            root = Path(directory)
            write_job_file(root / "queue.json", job_bytes(_initial_state(job)), checkpoint=True)
            write_job_file(root / "control.json", job_bytes({"mode": "enabled"}), checkpoint=True)
            os.rename(root, job.private)
        return
    checked_directory(job.private)
    control = job.private / "control.json"
    if os.path.lexists(control):
        recover_publication_link(control)
        return
    entries = {path.name for path in job.private.iterdir()}
    if not entries:
        _save(job, _initial_state(job))
    elif entries != {"queue.json"} or _read_state(job) != _initial_state(job):
        raise ValueError("Missing controls for an existing job.")
    write_job_file(control, job_bytes({"mode": "enabled"}), checkpoint=True)


def _inspect(job):
    # No lock file or directory creation. Atomic replacements expose complete JSON.
    if not os.path.lexists(job.private):
        return {"status": "uninitialized", "run_id": None, "items": []}
    checked_directory(job.private)
    state = _read_state(job)
    control = read_job_json(job.private / "control.json")
    return {
        "status": control["mode"],
        "run_id": state["active"]["run_id"] if state["active"] else None,
        "items": _items(state),
    }


def _control(job, action):
    with exclusive_file_lock(job.output / ".metroliza-control.lock", timeout_seconds=1):
        _initialize(job)
        state = _read_state(job)
        if action not in _MODES and action != "cancel":
            return None
        path = job.private / "control.json"
        control = read_job_json(path)
        active = state["active"]
        if action in _MODES:
            control["mode"] = _MODES[action]
        if action == "cancel" and not active:
            return {"status": "idle"}
        if action in {"cancel", "pause", "disable"} and active:
            control["cancel"] = active["run_id"]
        write_job_file(path, job_bytes(control), checkpoint=True)
        return {
            "status": "cancel_requested" if action == "cancel" else control["mode"],
            "run_id": active["run_id"] if active else None, "items": _items(state),
        }


def _public_item(entry):
    return {k: v for k, v in entry.items() if k not in {"slot", "stamp", "since"}}


def _items(state):
    return [_public_item(entry) for entry in state["queue"].values()]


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
        return {**old, "status": "skipped", "reason": "already_complete"}
    if old["status"] == "processing" or old.get("import"):
        return old
    if old["status"] in _REVIEW and old["id"] != retry:
        return old
    entry["failures"] = old.get("failures", 0)
    if entry.get("stamp") == old.get("stamp") and old.get("reason") != "missing":
        entry["since"] = min(old["since"], entry["since"])
    return entry


def _scan_inbox(job, state, now, retry):
    paths = list(islice(job.source.iterdir(), _LIMIT + 1))
    if len(paths) > _LIMIT:
        raise ValueError("Input limit exceeded.")
    queue, sources, slots = {}, {}, set()
    dismissed = set(state.get("dismissed", ()))
    for path in sorted(paths):
        entry = _observe(path, now)
        key = entry["id"]
        slots.add(entry["slot"])
        sources[key] = path
        if key not in dismissed:
            queue[key] = _merge_observation(entry, state["queue"].get(key), retry)
    return queue, sources, slots, sorted(dismissed.intersection(sources))


def _discover(job, state, now, retry):
    queue, sources, slots, dismissed = _scan_inbox(job, state, now, retry)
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
    state["dismissed"] = dismissed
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
    try:
        _save(job, state)
    except PermissionError:
        # The next checkpoint (or final manifest) persists this item too.
        # The earlier processing checkpoint still protects a committed import.
        entry.update(status="failed", reason="checkpoint_failed")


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


def _new_run(job, action, started):
    return {
        "version": 1, "run_id": uuid4().hex, "application_version": RELEASE_VERSION, "preset": PRESET,
        "configuration_sha256": job.digest, "started_at": started, "trigger": action, "status": "running",
    }


def _dismiss(job, state, item, started):
    # No discovery or capacity check here. Even a full or paused queue must drain.
    entry = state["queue"].get(item)
    if not entry or entry["status"] not in _REVIEW | _DONE:
        raise ValueError("Select a terminal item.")
    state["active"] = {**_new_run(job, "dismiss", started), "dismissed": _public_item(entry)}
    del state["queue"][item]
    if entry.get("reason") != "missing":
        state.setdefault("dismissed", []).append(item)
    return _finish(job, state, "dismissed")


def _start(job, action, now, retry):
    state = _read_state(job)
    if state["active"]:
        _finish(job, state, "cancelled", "interrupted")
    started = time.time() if now is None else now
    if action == "dismiss":
        return _dismiss(job, state, retry, started)
    control = read_job_json(job.private / "control.json")
    if control["mode"] != "enabled":
        return {"status": control["mode"]}
    if action == "tick" and started < state.get("next_due", 0):
        return {"status": "not_due"}
    if retry is not None and state["queue"].get(retry, {}).get("status") not in _REVIEW:
        raise ValueError("Select a failed or quarantined item.")
    state["active"] = _new_run(job, action, started)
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
    if action not in JOB_ACTIONS or (action in {"retry", "dismiss"}) != bool(item):
        raise ValueError("Invalid job action.")
    job = read_local_job(Path(path))
    if action == "inspect":
        return _inspect(job)
    try:
        result = _control(job, action)
        if result is not None:
            return result
        with exclusive_file_lock(job.private / "run.lock", timeout_seconds=0), exclusive_file_lock(
            job.store / ".metroliza.lock", timeout_seconds=0,
        ):
            return _start(job, action, now, item)
    except FileLockTimeout:
        return {"status": "busy"}


def local_job_command(argv=None):
    """Compatibility entry point for timers created before the CLI gained job."""
    from metroliza.app.cli import main

    return main(["job", *(sys.argv[1:] if argv is None else argv), "--json"])


if __name__ == "__main__":
    raise SystemExit(local_job_command())
