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

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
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


def qualify_release_artifact(artifact: Path, expected_sha256: str | None, receipt: Path) -> None:
    artifact = artifact.resolve(strict=True)
    digest = _executable_sha256(artifact)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("release smoke executable identity mismatch")
    with tempfile.TemporaryDirectory(prefix="mz920-") as directory:
        work = Path(directory).resolve()
        shutil.copyfile(FIXTURE, work / FIXTURE.name)
        subprocess.run([str(artifact)], cwd=work, env=_environment(work), check=True, timeout=240,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        verify_release_smoke(work / "outputs", packaged=True)
        if _executable_sha256(artifact) != digest:
            raise ValueError("release smoke executable changed")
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
