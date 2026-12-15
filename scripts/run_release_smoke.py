"""Run #912 through one frozen executable and check its actual files after exit."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from scripts.ocr_diagnostic_contract import _WindowsJob, _stop_child  # noqa: E402
from metroliza.shared.release_identity import current_identity  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/reports/reference_reports.json"


def _executable_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verify_database(database: Path) -> None:
    if any(database.with_name(database.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("unclosed smoke database")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = db.execute(
            "SELECT ax, meas, raw_measurement_json FROM report_measurements ORDER BY id"
        ).fetchall()
    if [(axis, value) for axis, value, _ in rows] != [
        ("X", 10.01), ("X", 10.07), ("X", 9.94), ("Y", 10.05), ("X", None), ("X", None),
    ] or [json.loads(raw)["source_value_state"] for _, _, raw in rows[-2:]] != ["missing", "invalid"]:
        raise ValueError("unexpected smoke database readings")


def _verify_workbook(path: Path, version: str) -> None:
    with closing(load_workbook(path, read_only=True, data_only=True)) as book:
        headings, *rows = book["MEASUREMENTS"].values
        selected = [(r[headings.index("AX")], r[headings.index("MEAS")]) for r in rows]
        scope = dict(book["REPORT SCOPE"].values)
        mean = book["REF-SHARED"]["D2"].value
    if selected != [("X", value) for value in (10.01, 10.07, 9.94, None, None)] or not math.isclose(
        mean, 10.04, rel_tol=1e-6, abs_tol=1e-12,
    ):
        raise ValueError("unexpected smoke workbook readings")
    expected = {"Metroliza version": version, "Filters": "AX: X", "Analysed measurement rows": "5",
                "Selected source reports": "4", "Group Analysis effective scope": "Single Reference"}
    if not expected.items() <= scope.items():
        raise ValueError("unexpected smoke workbook scope")


def _verify_dashboard(path: Path) -> None:
    content = path.read_text(encoding="utf-8")
    required = ("Pairwise comparisons", "<td>Batch A</td><td>Batch B</td>", "<td>insufficient_n</td>",
                "Sample size: 2</span>", "Sample size: 1</span>", "without a reference")
    if any(text not in content for text in required):
        raise ValueError("unexpected smoke dashboard analysis")
    assets = set(re.findall(r' src="([^"]+)"', content))
    if not any(name.endswith(".png") for name in assets) or not any(name.endswith(".js") for name in assets):
        raise ValueError("missing smoke dashboard assets")
    for name in assets:
        asset = (path.parent / name).resolve()
        if not asset.is_relative_to(path.parent) or not asset.is_file() or asset.stat().st_size == 0:
            raise ValueError("invalid smoke dashboard asset")


def verify_release_smoke(root: Path, *, packaged: bool) -> None:
    version = current_identity(ROOT).label
    marker = json.loads((root / "completion.json").read_text(encoding="utf-8"))
    if marker.get("packaged") is not packaged or marker.get("version") != version:
        raise ValueError("release smoke identity mismatch")
    _verify_database(root / "reports.sqlite")
    _verify_workbook(root / "reports.xlsx", version)
    _verify_dashboard(root / "reports_dashboard.html")


def _environment(work: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC", "LANG") if key in os.environ}
    env.update({key: str(work) for key in (
        "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR",
        "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
    )})
    env.update(PATH=os.defpath, QT_QPA_PLATFORM="offscreen", METROLIZA_STARTUP_SMOKE="1",
               METROLIZA_RELEASE_SMOKE_ROOT=str(work / "outputs"), METROLIZA_LAUNCHER_NO_UI="1")
    if os.name == "nt":
        windows = Path(env["SystemRoot"])
        env["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    return env


# Only closed diagnostic strings may reach disk or CI. Native streams can contain
# arbitrary paths, exception text and credentials even for a synthetic input.
_SAFE_MESSAGES = {
    "invalid release smoke request", "unexpected release smoke inputs",
    "unexpected release smoke export outcome", "release smoke teardown incomplete",
    "typed import incomplete", "typed controls changed", "incomplete PDF import",
    "unexpected imported reports",
}
_SAFE_ERRORS = {
    "AssertionError", "FileExistsError", "FileNotFoundError", "ImportError",
    "ModuleNotFoundError", "OSError", "PermissionError", "RuntimeError", "ValueError",
}
_LOG_LIMIT = 8192


def _safe_line(line: bytes) -> str:
    name, _, detail = line.decode("utf-8", errors="replace").partition(": ")
    if name not in _SAFE_ERRORS:
        return "[private output omitted]"
    return f"{name}: {detail}" if detail in _SAFE_MESSAGES else name


def _drain_output(pipe, tail: bytearray) -> None:
    try:
        while chunk := pipe.read(4096):
            tail.extend(chunk)
            del tail[:-_LOG_LIMIT]
    except (OSError, ValueError):
        # The owner may close the pipe during bounded timeout cleanup.
        return


def _save_log(work: Path, tail: bytearray) -> str:
    lines = [_safe_line(line) for line in bytes(tail).splitlines() if line]
    text = ("\n".join(lines) or "[no child output]")[-_LOG_LIMIT:]
    try:
        with (work / "smoke.log").open("xb") as stream:
            stream.write(text.encode("ascii"))
    except OSError:
        print("Reports smoke log unavailable", file=sys.stderr)
    return text[-1900:]


def _wait_for_smoke(process, job, timeout, tail):
    reader = threading.Thread(target=_drain_output, args=(process.stdout, tail), daemon=True)
    try:
        if job is not None:
            job.assign(process)
            job.resume(process)
        reader.start()
        deadline = time.monotonic() + timeout
        code = process.wait(timeout=timeout)
        reader.join(timeout=max(0, deadline - time.monotonic()))
        if reader.is_alive():
            raise subprocess.TimeoutExpired(process.args, timeout)
        return code
    except BaseException:
        try:
            _stop_child(process, job)
        except (OSError, subprocess.SubprocessError):
            print("Reports smoke process cleanup incomplete", file=sys.stderr)
        raise
    finally:
        if reader.ident is not None:
            reader.join(timeout=2)
        process.stdout.close()


def _run_smoke_child(command, *, cwd, env, check, timeout) -> str:
    tail = bytearray()
    job = _WindowsJob() if os.name == "nt" else None
    try:
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
            start_new_session=job is None, creationflags=4 if job is not None else 0,  # CREATE_SUSPENDED
        )
        code = _wait_for_smoke(process, job, timeout, tail)
        if check and code:
            raise subprocess.CalledProcessError(code, command)
    except BaseException:
        print("Reports smoke child tail:", _save_log(cwd, tail), file=sys.stderr)
        raise
    finally:
        if job is not None:
            job.close()
    return _save_log(cwd, tail)


def qualify_release_artifact(artifact: Path, expected_sha256: str | None, receipt: Path) -> None:
    artifact = artifact.resolve(strict=True)
    digest = _executable_sha256(artifact)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("release smoke executable identity mismatch")
    work = Path(tempfile.mkdtemp(prefix="mz920-")).resolve()
    try:
        shutil.copyfile(FIXTURE, work / FIXTURE.name)
        tail = _run_smoke_child([str(artifact)], cwd=work, env=_environment(work), check=True, timeout=240)
        try:
            verify_release_smoke(work / "outputs", packaged=True)
            if _executable_sha256(artifact) != digest:
                raise ValueError("release smoke executable changed")
        except Exception:
            print("Reports smoke child tail:", tail, file=sys.stderr)
            raise
    finally:
        try:
            shutil.rmtree(work)
        except OSError:
            print("Warning: Reports smoke temporary directory cleanup incomplete", file=sys.stderr)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with receipt.open("x", encoding="utf-8") as stream:
        json.dump({"journey": "reports-912", "status": "passed", "sha256": digest,
                   "version": current_identity(ROOT).label, "platform": sys.platform}, stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--expected-sha256")
    args = parser.parse_args()
    qualify_release_artifact(args.artifact, args.expected_sha256, args.receipt)
