from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipExtFile, ZipFile

import pytest

from metroliza.app.workspace_file import (
    WorkspaceFormatInspection, inspect_workspace, read_workspace, write_workspace,
)
from metroliza.app import cli
from metroliza.ui.workspace_context import WorkspaceSnapshot


ROOT = Path(__file__).resolve().parents[1]
REPORT_FIXTURE = ROOT / "tests/fixtures/pdf/cmm_smoke_fixture.pdf"


_READ_ONLY_CLI_SUBPROCESS = """
import importlib.abc
import os
from pathlib import Path
import runpy
import sys

attempts = []
forbidden_imports = {'PyQt6', 'rapidocr', 'rapidocr_onnxruntime', 'mupdf_cppyy'}
if sys.argv[1] == 'diagnostics':
    forbidden_imports.update({'pymupdf', 'fitz'})

def deny(event):
    attempts.append(event)
    raise AssertionError(event)

class ForbiddenImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition('.')[0] in forbidden_imports:
            deny(fullname)

def deny_side_effects(event, args):
    if event.startswith(('socket.', 'sqlite3.connect')) or event in {
        'subprocess.Popen', 'os.fork', 'os.exec', 'os.posix_spawn', 'os.system',
        'os.mkdir', 'os.rename', 'os.truncate', 'os.remove', 'os.rmdir', 'tempfile.mkstemp',
    }:
        deny(event)
    if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        deny('open for writing')

if denied_folder := os.environ.get('METROLIZA_TEST_DENIED_FOLDER'):
    original_scandir = os.scandir

    def deny_folder(path):
        if not isinstance(path, int) and os.fspath(path) == denied_folder:
            raise PermissionError(13, 'Access denied', denied_folder)
        return original_scandir(path)

    os.scandir = deny_folder

if denied_file := os.environ.get('METROLIZA_TEST_DENIED_FILE'):
    original_stat = Path.stat

    def deny_file(path, *args, **kwargs):
        if os.fspath(path) == denied_file:
            raise PermissionError(13, 'Access denied', denied_file)
        return original_stat(path, *args, **kwargs)

    Path.stat = deny_file

sys.meta_path.insert(0, ForbiddenImports())
sys.addaudithook(deny_side_effects)
try:
    runpy.run_module('metroliza.app.cli', run_name='__main__', alter_sys=True)
finally:
    assert not attempts, attempts
"""


def _reports_analysis_job():
    return {
        "version": 1,
        "analysis_level": "light",
        "reference_scope": "single_reference",
        "measurements": [
            dict(REPORT_ID=report_id, REFERENCE="private-reference", HEADER="private-header",
                 AX="X", MEAS=measurement, NOM=10, **{"+TOL": 2, "-TOL": -2})
            for report_id, measurement in enumerate((9, 10, 11, 12), 1)
        ],
        "assignments": [
            {"REPORT_ID": report_id, "GROUP": group}
            for report_id, group in enumerate(("private-A", "private-A", "private-B", "private-B"), 1)
        ],
    }


def _run_reports_analysis_module(path, *options):
    env = {key: value for key, value in os.environ.items()
           if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME"}}
    env["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, "-B", "-m", "metroliza.app.cli", "analyze-reports", str(path), *options],
        cwd=path.parent, env=env, text=True, capture_output=True, timeout=30, check=False,
    )


@pytest.mark.parametrize("measurements,nominals,wanted_status,wanted_means", [
    pytest.param((1e308, -1e308), (None, None), "numerical_unavailable", None, id="singleton-overflow"),
    pytest.param((1e308, 1e308, -1e308, -1e308), (None, None), "descriptive_only", (None, None),
                 id="repeated-overflow-means"),
    pytest.param((8, 10, 11, 12), (None, None), "descriptive_only", (9.0, 11.5), id="available-no-spec-means"),
    pytest.param((0.0004, -0.0004), (None, None), "descriptive_only", (0.0, 0.0), id="small-rounded-means"),
    pytest.param((9, 9.5, 10, 10.5, 24, 24.5, 25, 25.5), (10, 25), "descriptive_only", (9.75, 24.75),
                 id="nominal-mismatch"),
    pytest.param((9, 9.5, 10, 10.5, 10, 10.5, 11, 11.5), (10, 10), "ready", (9.75, 10.75),
                 id="pairwise-eligible"),
])
def test_analyze_reports_module_distinguishes_numeric_availability_and_pairwise_policy(
    tmp_path, measurements, nominals, wanted_status, wanted_means,
):
    job = _reports_analysis_job()
    first_group = len(measurements) // 2
    job["measurements"] = []
    job["assignments"] = []
    for index, value in enumerate(measurements):
        group = int(index >= first_group)
        nominal = nominals[group]
        job["measurements"].append({
            "REPORT_ID": index + 1, "REFERENCE": "private-reference", "HEADER": "private-header",
            "AX": "X", "MEAS": value, "NOM": nominal,
            "+TOL": 2 if nominal is not None else None, "-TOL": -2 if nominal is not None else None,
        })
        job["assignments"].append({"REPORT_ID": index + 1, "GROUP": f"private-{group}"})
    path = tmp_path / "private-job.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    before = path.read_bytes()

    result = _run_reports_analysis_module(path, "--json", "--include-statistics")

    assert not result.stderr and "private" not in result.stdout
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == before
    payload = json.loads(result.stdout)
    assert payload["status"] == wanted_status
    if wanted_means is None:
        assert result.returncode == 2
        assert payload["summary"] is None and payload["statistics"] is None
    else:
        assert result.returncode == 0
        pairwise_eligible = wanted_status == "ready"
        assert payload["summary"]["descriptive_metric_count"] == 1
        assert payload["summary"]["pairwise_eligible_metric_count"] == int(pairwise_eligible)
        assert payload["statistics"] == [{
            "pairwise_eligible": pairwise_eligible,
            "groups": [
                {"group_number": number, "n": first_group, "mean": mean,
                 "mean_status": "unavailable" if mean is None else "available"}
                for number, mean in enumerate(wanted_means, 1)
            ],
        }]


def test_analyze_reports_default_is_headless_read_only_and_redacted(tmp_path):
    job = tmp_path / "private-job.json"
    job.write_text(json.dumps(_reports_analysis_job()), encoding="utf-8")
    before = job.read_bytes()
    env = {key: value for key, value in os.environ.items()
           if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME"}}
    env["PYTHONPATH"] = str(ROOT / "src")

    result = subprocess.run(
        [sys.executable, "-B", "-c", _READ_ONLY_CLI_SUBPROCESS, "analyze-reports", str(job), "--json"],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30, check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stderr == ""
    assert "private" not in result.stdout
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "command": "analyze-reports",
        "status": "ready",
        "summary": {
            "effective_scope": "single_reference",
            "descriptive_metric_count": 1,
            "pairwise_eligible_metric_count": 1,
            "group_count": 2,
            "reference_count": 1,
            "warning_count": 0,
        },
    }
    assert list(tmp_path.iterdir()) == [job]
    assert job.read_bytes() == before


def test_analyze_reports_statistics_matches_the_desktop_worker(tmp_path):
    from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
    from metroliza.exporting.export_data_thread import ExportDataThread
    from metroliza.reports.db import read_sql_query_result, sqlite_readonly_connection_scope
    from metroliza.reports.report_query_service import build_measurement_filter_query
    from metroliza.reports.report_repository import ReportRepository
    from metroliza.reports.report_schema import ensure_report_schema
    from metroliza.shared.grouping_contracts import GroupingAssignment
    from tests.test_1089_acceptance_analytics import _persist_report

    database = str(tmp_path / "private.sqlite")
    ensure_report_schema(database)
    repository = ReportRepository(database)
    for report_id, measurement in enumerate((9, 10, 11, 12, 100), 1):
        _persist_report(
            repository, tmp_path, number=report_id, reference="private-reference",
            header="private-header", ax="Y" if report_id == 5 else "X", meas=measurement,
        )
    query = build_measurement_filter_query(ax_values=("X",))
    job = _reports_analysis_job()
    job["analysis_level"] = "standard"
    assignments = tuple(
        GroupingAssignment(report_id=row["REPORT_ID"], group=row["GROUP"]) for row in job["assignments"]
    )
    worker = ExportDataThread(ExportRequest(
        AppPaths(database, str(tmp_path / "unused.xlsx")),
        ExportOptions(generate_html_dashboard=True, group_analysis_level="standard",
                      group_analysis_scope="single_reference"),
        filter_query=query, grouping_df=assignments,
    ))
    with sqlite_readonly_connection_scope(database) as connection:
        selection = read_sql_query_result(database, query, connection=connection)
        columns = job["measurements"][0].keys()
        job["measurements"] = [
            {column: row[selection.columns.index(column)] for column in columns}
            for row in selection.rows
        ]
        worker._db_connection = connection
        try:
            worker._write_group_analysis_outputs(None)
        finally:
            worker._db_connection = None

    job_file = tmp_path / "private-job.json"
    job_file.write_text(json.dumps(job), encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    result = _run_reports_analysis_module(job_file, "--json", "--include-statistics")

    assert result.returncode == 0, result.stderr or result.stdout
    assert not result.stderr and "private" not in result.stdout
    payload = json.loads(result.stdout)
    desktop = worker._html_group_analysis_payload
    assert payload["summary"]["effective_scope"] == desktop["effective_scope"] == "single_reference"
    assert payload["summary"]["warning_count"] == desktop["diagnostics"]["warning_summary"]["count"]
    cli_metric, = payload["statistics"]
    desktop_metric, = desktop["metric_rows"]
    assert cli_metric["pairwise_eligible"] is desktop_metric["pairwise_allowed"] is True
    group_numbers = {"private-A": 1, "private-B": 2}
    assert cli_metric["groups"] == [
        {"group_number": group_numbers[row["group"]], "n": row["n"], "mean": row["mean"],
         "mean_status": "available"}
        for row in desktop_metric["descriptive_stats"]
    ] == [{"group_number": 1, "n": 2, "mean": 9.5, "mean_status": "available"},
          {"group_number": 2, "n": 2, "mean": 11.5, "mean_status": "available"}]
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("case", [
    "unsupported_version", "duplicate_field", "missing_assignment", "duplicate_assignment", "extra_assignment",
    "extra_column", "nonfinite_number", "report_reference_conflict", "too_large", "too_many_measurements",
    "invalid_level", "invalid_scope", "no_file", "directory",
])
def test_analyze_reports_rejects_invalid_jobs_before_analysis(monkeypatch, capsys, tmp_path, case):
    from metroliza.app import report_analysis_cli

    job = _reports_analysis_job()
    measurements = job["measurements"]
    assignments = job["assignments"]
    if case == "unsupported_version":
        job["version"] = True
    elif case == "missing_assignment":
        assignments.pop()
    elif case == "duplicate_assignment":
        assignments.append(assignments[0])
    elif case == "extra_assignment":
        assignments.append({"REPORT_ID": 500, "GROUP": "private-A"})
    elif case == "extra_column":
        measurements[0]["private-column"] = "private-value"
    elif case == "nonfinite_number":
        measurements[0]["MEAS"] = float("nan")
    elif case == "report_reference_conflict":
        measurements.append({**measurements[0], "REFERENCE": "private-conflicting-reference"})
    elif case == "too_many_measurements":
        job["measurements"] = measurements * 501
    elif case == "invalid_level":
        job["analysis_level"] = "off"
    elif case == "invalid_scope":
        job.pop("reference_scope")
    raw = json.dumps(job)
    if case == "duplicate_field":
        raw = raw.replace('"REPORT_ID": 1,', '"REPORT_ID": 1, "REPORT_ID": 1,', 1)
    elif case == "too_large":
        raw += " " * (1024 * 1024)
    path = tmp_path / "private-job.json"
    if case == "directory":
        path.mkdir()
    elif case != "no_file":
        path.write_text(raw, encoding="utf-8")
    calls = []
    monkeypatch.setattr(report_analysis_cli, "prepare_report_group_analysis", lambda *a, **k: calls.append(a))

    assert cli.main(["analyze-reports", str(path), "--json"]) == 2
    stdout, stderr = capsys.readouterr()
    assert not stderr and not calls
    assert json.loads(stdout) == {
        "schema_version": 1, "command": "analyze-reports", "status": "invalid", "summary": None,
    }


def test_analyze_reports_skips_a_valid_selection_without_comparable_metrics(tmp_path, capsys):
    job = _reports_analysis_job()
    for row in job["measurements"]:
        row["MEAS"] = None
    path = tmp_path / "private.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    assert cli.main(["analyze-reports", str(path), "--json", "--include-statistics"]) == 2
    stdout, stderr = capsys.readouterr()
    assert not stderr and "private" not in stdout
    result = json.loads(stdout)
    assert result["status"] == "skipped"
    assert result["summary"]["descriptive_metric_count"] == result["summary"]["pairwise_eligible_metric_count"] == 0
    assert result["statistics"] == []


def test_analyze_reports_accepts_a_job_with_a_utf8_byte_order_mark(tmp_path, capsys):
    content = json.dumps(_reports_analysis_job()).encode("utf-8")
    plain, marked = tmp_path / "private-plain.json", tmp_path / "private-bom.json"
    plain.write_bytes(content)
    marked.write_bytes(b"\xef\xbb\xbf" + content)  # Windows PowerShell 5: Set-Content -Encoding UTF8

    assert cli.main(["analyze-reports", str(plain), "--json"]) == 0
    expected = capsys.readouterr()
    assert cli.main(["analyze-reports", str(marked), "--json"]) == 0
    stdout, stderr = capsys.readouterr()
    assert not stderr and stdout == expected.out
    assert json.loads(stdout)["status"] == "ready"


def test_analyze_reports_text_summary_omits_input_names_and_statistics(tmp_path, capsys):
    path = tmp_path / "private-job.json"
    path.write_text(json.dumps(_reports_analysis_job()), encoding="utf-8")

    assert cli.main(["analyze-reports", str(path)]) == 0
    stdout, stderr = capsys.readouterr()
    assert not stderr
    assert stdout == (
        "Reports Group Analysis complete. Descriptive metrics: 1, eligible for pairwise analysis: 1,"
        " groups: 2, references: 1, warnings: 0.\n"
    )

    with pytest.raises(SystemExit) as failure:
        cli.main(["analyze-reports", str(path), "--include-statistics"])
    stdout, stderr = capsys.readouterr()
    assert failure.value.code == 2
    assert not stdout and "Invalid command-line arguments." in stderr and "private" not in stderr


@pytest.mark.parametrize("failure_kind,status,exit_code", [
    ("interrupt", "cancelled", 130),
    ("analysis_cancelled", "cancelled", 130),
    ("unexpected", "error", 1),
])
def test_analyze_reports_redacts_failures_and_preserves_input(
    monkeypatch, capsys, tmp_path, failure_kind, status, exit_code,
):
    from metroliza.analytics.group_analysis_service import GroupAnalysisCancelled
    from metroliza.app import report_analysis_cli

    failure = {"interrupt": KeyboardInterrupt, "analysis_cancelled": GroupAnalysisCancelled, "unexpected": RuntimeError}

    def fail(_prepared):
        sys.stderr.write("private stderr")
        raise failure[failure_kind]("private failure")

    monkeypatch.setattr(report_analysis_cli, "analyze_report_groups", fail)
    path = tmp_path / "private-job.json"
    path.write_text(json.dumps(_reports_analysis_job()), encoding="utf-8")
    before = path.read_bytes()
    assert cli.main(["analyze-reports", str(path), "--json", "--include-statistics"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert not stderr
    assert json.loads(stdout) == {
        "schema_version": 1, "command": "analyze-reports", "status": status,
        "summary": None, "statistics": None,
    }
    assert path.read_bytes() == before


def test_runtime_diagnostics_reads_package_metadata_without_loading_the_pdf_backend(tmp_path):
    import platform
    from metroliza.app.version import VERSION_LABEL

    log_path = tmp_path / "secret-path-pymupdf.log"
    env = {key: value for key, value in os.environ.items()
           if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"}}
    env.update(PYTHONPATH=str(ROOT / "src"), PYMUPDF_LOG=str(log_path))
    result = subprocess.run(
        [sys.executable, "-B", "-c", _READ_ONLY_CLI_SUBPROCESS, "diagnostics", "--json"],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=10, check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "command": "diagnostics",
        "status": "ok",
        "runtime": {
            "metroliza_version": VERSION_LABEL,
            "python_version": platform.python_version(),
            "platform": sys.platform,
            "mode": "source",
            "pymupdf_metadata": "present",
        },
    }
    assert not log_path.exists()
    assert "secret-path-pymupdf" not in result.stdout


@pytest.mark.parametrize("failure,status,exit_code,pdf_metadata", [
    (PackageNotFoundError("private package details"), "issues", 2, "missing"),
    (KeyboardInterrupt(), "cancelled", 130, None),
    (RuntimeError("private metadata path"), "error", 1, None),
])
def test_runtime_diagnostics_redacts_failure_details(monkeypatch, capsys, failure, status, exit_code, pdf_metadata):
    def fail(_name):
        raise failure

    monkeypatch.setattr(cli, "distribution", fail)
    assert cli.main(["diagnostics", "--json"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert stderr == ""
    assert "private" not in stdout
    payload = json.loads(stdout)
    assert set(payload) == {"schema_version", "command", "status", "runtime"}
    assert (payload["schema_version"], payload["command"], payload["status"]) == (1, "diagnostics", status)
    if pdf_metadata is None:
        assert payload["runtime"] is None
    else:
        assert payload["runtime"]["pymupdf_metadata"] == pdf_metadata


@pytest.mark.parametrize("case,exit_code", [("valid", 0), ("unsupported", 2), ("missing", 2)])
def test_validate_workspace_cli_uses_desktop_format_without_qt(tmp_path, case, exit_code):
    folder = tmp_path / "private reports"
    folder.mkdir()
    (folder / "measurement.pdf").write_bytes(b"synthetic report")
    workspace = tmp_path / "private analysis.metroliza-workspace"
    write_workspace(workspace, WorkspaceSnapshot(1, str(folder), None), "reports")
    if case == "unsupported":
        workspace.write_text('{"version": 999, "state": {}}', encoding="utf-8")
    elif case == "missing":
        workspace.unlink()
    before = workspace.read_bytes() if workspace.exists() else None

    result = subprocess.run(
        [sys.executable, "-c", """
import importlib.abc
import runpy
import sys

class NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "PyQt6" or fullname.startswith("PyQt6."):
            raise AssertionError("CLI must not load PyQt6")

sys.meta_path.insert(0, NoQt())
runpy.run_module("metroliza.app.cli", run_name="__main__", alter_sys=True)
""", "validate-workspace", str(workspace), "--json"],
        cwd=tmp_path,
        env={
            **{key: value for key, value in os.environ.items()
               if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"}},
            "PYTHONPATH": str(ROOT / "src"),
        },
        text=True, capture_output=True, timeout=10, check=False,
    )

    assert result.returncode == exit_code, result.stderr or result.stdout
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "command": "validate-workspace",
        "status": "valid" if exit_code == 0 else "invalid",
    }
    assert result.stderr == ""
    assert (workspace.read_bytes() if workspace.exists() else None) == before


@pytest.mark.parametrize("failure,status,exit_code", [
    (KeyboardInterrupt(), "cancelled", 130),
    (RuntimeError("private path"), "error", 1),
])
def test_workspace_cli_sanitizes_execution_failure(monkeypatch, capsys, failure, status, exit_code):
    def fail(_workspace):
        raise failure

    monkeypatch.setattr(cli, "read_workspace", fail)
    assert cli.main(["validate-workspace", "private.metroliza-workspace", "--json"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout) == {"schema_version": 1, "command": "validate-workspace", "status": status}
    assert stderr == ""


_INSPECTION_SUBPROCESS = """
import importlib.abc
import os
import runpy
import sys

attempts = []
references = os.environ['METROLIZA_TEST_REFERENCES']

def deny(event):
    attempts.append(event)
    raise AssertionError(event)

class ForbiddenImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition('.')[0] in {'PyQt6', 'matplotlib'} or fullname.startswith(
            ('metroliza.reports', 'metroliza.parsing', 'metroliza.ui', 'metroliza.charts')
        ):
            deny(fullname)

def audit(event, args):
    if event.startswith(('socket.', 'sqlite3.')) or event in {
        'subprocess.Popen', 'os.fork', 'os.exec', 'os.posix_spawn', 'os.system', 'os.mkdir', 'os.rename',
        'os.truncate', 'os.remove', 'os.rmdir', 'os.chmod', 'os.utime', 'os.symlink', 'os.link',
        'shutil.copyfile', 'tempfile.mkstemp',
    }:
        deny(event)
    if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        deny('open for writing')
    if event in {'open', 'os.listdir', 'os.scandir'} and isinstance(args[0], (str, bytes)):
        if os.fsdecode(args[0]).startswith(references):
            deny('access to a saved reference')

sys.meta_path.insert(0, ForbiddenImports())
sys.addaudithook(audit)
try:
    runpy.run_module('metroliza.app.cli', run_name='__main__', alter_sys=True)
finally:
    assert not attempts, attempts
"""


@pytest.fixture(scope="module")
def published_results_bundle(tmp_path_factory):
    from openpyxl import Workbook

    from metroliza.app.analysis_history import bundle_analysis, record_analysis

    root = tmp_path_factory.mktemp("results-bundle")
    outputs = root / "private-953-artifacts"
    outputs.mkdir()
    workbook_path = outputs / "Wyniki-Łódź.xlsx"
    workbook = Workbook()
    workbook.active.append(["SYNTHETIC_953", 1.25])
    workbook.save(workbook_path)
    workbook.close()
    assets = outputs / "diagram-assets"
    assets.mkdir()
    (assets / "script.js").write_bytes(b"/* private-953-marker */\n" + b" " * (1024**2 + 25))
    dashboard = outputs / "diagram.html"
    dashboard.write_text('<script src="diagram-assets/script.js"></script>', encoding="utf-8")
    receipt = record_analysis(
        {"kind": "reports", "artifacts": [workbook_path, dashboard, assets]}, directory=root / "history",
    )
    return bundle_analysis(receipt, root / "private-953-results.zip"), outputs


@pytest.mark.parametrize("case,status", [
    ("valid", "verified"),
    ("missing_member", "member_mismatch"),
    ("extra_member", "member_mismatch"),
    ("modified_member", "hash_mismatch"),
    ("missing_manifest", "invalid"),
    ("newer", "unsupported"),
    ("bad_manifest", "invalid"),
    ("bad_crc", "invalid"),
    ("not_zip", "invalid"),
    ("missing_zip", "invalid"),
])
def test_verify_results_bundle_cli_reads_current_outputs_without_qt_or_writes(
    tmp_path, published_results_bundle, case, status,
):
    published, outputs = published_results_bundle
    archive_path = tmp_path / "private-953-check.zip"
    if case == "valid":
        archive_path = published
    elif case == "not_zip":
        archive_path.write_bytes(b"private-953-not-a-zip")
    elif case != "missing_zip":
        with ZipFile(published) as source:
            members = {name: source.read(name) for name in source.namelist()}
        if case == "missing_member":
            del members["diagram-assets/script.js"]
        elif case == "extra_member":
            members["extra.txt"] = b"private-953-extra"
        elif case == "modified_member":
            members["Wyniki-Łódź.xlsx"] = b"private-953-modified-workbook"
        elif case == "missing_manifest":
            del members["metroliza-results.json"]
        elif case == "newer":
            members["metroliza-results.json"] = b'{"version": 2, "components": []}'
        elif case == "bad_manifest":
            members["metroliza-results.json"] = b'{"version": true, "sha256": {}}'
        with ZipFile(archive_path, "w", compression=ZIP_STORED if case == "bad_crc" else ZIP_DEFLATED) as target:
            for name, content in members.items():
                target.writestr(name, content)
        if case == "bad_crc":
            data = archive_path.read_bytes()
            assert data.count(b"private-953-marker") == 1
            archive_path.write_bytes(data.replace(b"private-953-marker", b"private-953-marKer"))
    original = archive_path.read_bytes() if archive_path.exists() else None

    check = subprocess.run(
        [sys.executable, "-B", "-c", _INSPECTION_SUBPROCESS, "verify-results-bundle", str(archive_path), "--json"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "METROLIZA_TEST_REFERENCES": str(outputs)},
        text=True, capture_output=True, timeout=10, check=False,
    )

    assert check.returncode == (0 if case == "valid" else 2), check.stderr
    assert check.stderr == ""
    assert json.loads(check.stdout) == {"schema_version": 1, "command": "verify-results-bundle", "status": status}
    assert (archive_path.read_bytes() if archive_path.exists() else None) == original


def test_verify_results_bundle_bounds_manifest_before_interpreting_it(tmp_path, monkeypatch):
    from metroliza.app import analysis_history

    archive_path = tmp_path / "results.zip"
    with ZipFile(archive_path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("metroliza-results.json", '{"version": 2}' + " " * 1024)

    assert analysis_history.verify_results_bundle(archive_path) == "unsupported"
    monkeypatch.setattr(analysis_history, "_MAX_BUNDLE_METADATA_BYTES", 1024)
    assert analysis_history.verify_results_bundle(archive_path) == "invalid"


@pytest.mark.parametrize("overflow,status", [(False, "verified"), (True, "invalid")])
def test_verify_results_bundle_limits_manifest_decompression(published_results_bundle, monkeypatch, overflow, status):
    from metroliza.app import analysis_history

    archive_path, _ = published_results_bundle
    budget = 8192
    manifest_reads = []
    original_read = ZipExtFile.read

    def observe_read(stream, size=-1):
        if stream.name == "metroliza-results.json":
            manifest_reads.append(size)
            if overflow:
                return b'{"version": 2}'.ljust(budget + 1)
        return original_read(stream, size)

    monkeypatch.setattr(analysis_history, "_MAX_BUNDLE_METADATA_BYTES", budget)
    monkeypatch.setattr(ZipExtFile, "read", observe_read)
    result = analysis_history.verify_results_bundle(archive_path)
    assert (manifest_reads, result) == ([budget + 1], status)


def test_verify_results_bundle_bounds_the_zip_directory_before_reading_members(published_results_bundle, monkeypatch):
    from metroliza.app import analysis_history

    archive_path, _ = published_results_bundle
    assert analysis_history.verify_results_bundle(archive_path) == "verified"

    def unexpected_manifest_read(*_args):
        pytest.fail("The ZIP directory exceeded the budget before the manifest could be read")

    monkeypatch.setattr(analysis_history, "_MAX_BUNDLE_METADATA_BYTES", 128)
    monkeypatch.setattr(analysis_history, "_read_bundle_manifest", unexpected_manifest_read)
    assert analysis_history.verify_results_bundle(archive_path) == "invalid"


def test_verify_results_bundle_cli_text_redacts_archive_path(tmp_path, capsys):
    assert cli.main(["verify-results-bundle", str(tmp_path / "private-953-missing.zip")]) == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert stderr == "Could not read a valid Metroliza results bundle.\n"


@pytest.mark.parametrize("failure,status,exit_code", [
    (KeyboardInterrupt(), "cancelled", 130),
    (RuntimeError("private-953-error"), "error", 1),
])
def test_verify_results_bundle_cli_sanitizes_execution_failure(monkeypatch, capsys, failure, status, exit_code):
    from metroliza.app import analysis_history

    def fail(_path):
        raise failure

    monkeypatch.setattr(analysis_history, "verify_results_bundle", fail)
    assert cli.main(["verify-results-bundle", "private-953-results.zip", "--json"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert stderr == ""
    assert json.loads(stdout) == {"schema_version": 1, "command": "verify-results-bundle", "status": status}


@pytest.mark.parametrize("case,status,version", [("current", "supported", 3), ("future", "newer", 99)])
def test_inspect_workspace_cli_reports_version_without_loading_state(tmp_path, case, status, version):
    references = tmp_path / "references"
    folder = references / "private-token-926 reports"
    folder.mkdir(parents=True)
    (folder / "measurement.pdf").write_bytes(b"synthetic report")
    database = references / "private-token-926.sqlite"
    database.write_bytes(b"synthetic database")
    workspace = tmp_path / "workspaces" / "analysis.metroliza-workspace"
    workspace.parent.mkdir()
    if case == "current":
        write_workspace(workspace, WorkspaceSnapshot(1, str(folder), str(database)), "reports")
    else:
        workspace.write_text(json.dumps({
            "version": version,
            "private-token-926": ["unknown", {"nested": "private-token-926"}],
            "state": {
                "page": "private-token-926",
                "source": {"path": str(folder), "digest": "private-token-926", "unknown": True},
                "database": {"relative_path": database.name, "path": str(database)},
                "credentials": "private-token-926",
            },
        }), encoding="utf-8")
    originals = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    entries = sorted(tmp_path.rglob("*"))

    result = subprocess.run(
        [sys.executable, "-B", "-c", _INSPECTION_SUBPROCESS, "inspect-workspace", str(workspace), "--json"],
        cwd=tmp_path,
        env={
            **{key: value for key, value in os.environ.items()
               if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"}},
            "PYTHONPATH": str(ROOT / "src"),
            "METROLIZA_TEST_REFERENCES": str(references),
        },
        text=True, capture_output=True, timeout=10, check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stderr == ""
    assert "private-token-926" not in result.stdout
    assert json.loads(result.stdout) == {
        "schema_version": 1, "command": "inspect-workspace", "status": status, "format_version": version,
    }
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == originals
    assert sorted(tmp_path.rglob("*")) == entries


@pytest.mark.parametrize("version,outcome", [
    (1, "has a reader"), (3, "has a reader"), (4, "has a reader"), (5, "has a reader"), (6, "is newer"),
])
def test_inspect_workspace_cli_text_output_states_only_the_format(tmp_path, capsys, version, outcome):
    workspace = tmp_path / "private-token-926.metroliza-workspace"
    workspace.write_text(json.dumps({"version": version, "state": {"page": "private-token-926"}}), encoding="utf-8")
    assert cli.main(["inspect-workspace", str(workspace)]) == 0
    stdout, stderr = capsys.readouterr()
    assert f"Workspace format version {version} {outcome}" in stdout
    assert "private-token-926" not in stdout
    assert stderr == ""


_NOT_A_WORKSPACE = [
    b"", b"\xff", b"null", b"[]", b'"workspace"', b"{",
    b'{"state": {}}', b'{"version": 3}', b'{"version": 4}', b'{"version": 4, "state": []}',
    b'{"version": 4, "state": null}', b'{"version": 0, "state": {}}', b'{"version": -4, "state": {}}',
    b'{"version": true, "state": {}}', b'{"version": 3.0, "state": {}}', b'{"version": "3", "state": {}}',
    b'{"version": 3, "version": 3, "state": {}}', b'{"version": 4, "version": 5, "state": {}}',
    b'{"version": 4, "state": {"unknown": 1, "unknown": 2}}',
    b"[" * 30000,
    b'{"version": 4, "state": {}, "padding": "' + b"x" * (64 * 1024) + b'"}',
]


@pytest.mark.parametrize("raw", _NOT_A_WORKSPACE, ids=[str(index) for index in range(len(_NOT_A_WORKSPACE))])
def test_inspect_workspace_rejects_non_workspace_content_like_the_strict_reader(tmp_path, capsys, raw):
    workspace = tmp_path / "private-token-926.metroliza-workspace"
    workspace.write_bytes(raw)
    with pytest.raises(ValueError, match="not a Metroliza workspace"):
        inspect_workspace(workspace)
    with pytest.raises(ValueError, match="supported Metroliza workspace"):
        read_workspace(workspace)

    assert cli.main(["inspect-workspace", str(workspace), "--json"]) == 2
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout) == {
        "schema_version": 1, "command": "inspect-workspace", "status": "invalid", "format_version": None,
    }
    assert stderr == ""
    assert workspace.read_bytes() == raw


@pytest.mark.parametrize("target", ["missing", "folder"])
def test_inspect_workspace_cli_reports_unreadable_path_without_traceback(tmp_path, capsys, target):
    workspace = tmp_path / "private-token-926.metroliza-workspace"
    if target == "folder":
        workspace.mkdir()
    assert cli.main(["inspect-workspace", str(workspace)]) == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert stderr == "Could not inspect a Metroliza workspace.\n"


def test_inspection_does_not_make_a_newer_or_extended_workspace_loadable(tmp_path, capsys):
    newer = tmp_path / "newer.metroliza-workspace"
    newer.write_text('{"version": 6, "state": {"unknown": "private-token-926"}}', encoding="utf-8")
    assert inspect_workspace(newer) == WorkspaceFormatInspection(6, False)
    with pytest.raises(ValueError, match="supported Metroliza workspace"):
        read_workspace(newer)
    assert cli.main(["validate-workspace", str(newer), "--json"]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 1, "command": "validate-workspace", "status": "invalid",
    }

    extended = tmp_path / "extended.metroliza-workspace"
    extended.write_text(
        '{"version": 3, "unknown": 1, "state": {"page": "reports", "source": null, "database": null}}',
        encoding="utf-8",
    )
    assert inspect_workspace(extended) == WorkspaceFormatInspection(3, True)
    with pytest.raises(ValueError):
        read_workspace(extended)


@pytest.mark.parametrize("failure,status,exit_code", [
    (KeyboardInterrupt(), "cancelled", 130),
    (RuntimeError("private path"), "error", 1),
])
def test_inspect_workspace_cli_sanitizes_execution_failure(monkeypatch, capsys, failure, status, exit_code):
    def fail(_workspace):
        raise failure

    monkeypatch.setattr(cli, "inspect_workspace", fail)
    assert cli.main(["inspect-workspace", "private.metroliza-workspace", "--json"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout) == {
        "schema_version": 1, "command": "inspect-workspace", "status": status, "format_version": None,
    }
    assert stderr == ""


@pytest.mark.parametrize("case,status,exit_code", [
    ("valid", "ready", 0), ("mixed", "issues", 2),
    ("denied", "issues", 2), ("denied-file", "issues", 2), ("denied-root", "issues", 2),
    ("missing", "issues", 2), ("empty", "empty", 2),
])
def test_source_preflight_cli_is_read_only_and_uses_builtins(tmp_path, case, status, exit_code):
    source = tmp_path / "private-token-1872 report source"
    if case != "missing":
        source.mkdir()
    denied_file = source if case == "denied-root" else source / "private-token-1872 denied.pdf"
    report_folder = source
    if case == "denied-file":
        denied_file.write_bytes(REPORT_FIXTURE.read_bytes())
        report_folder = source / "readable"
        report_folder.mkdir()
    has_reports = case in {"valid", "mixed", "denied", "denied-file"}
    if has_reports:
        for name in ("private-token-1872 first.pdf", "private-token-1872 copy.pdf"):
            (report_folder / name).write_bytes(REPORT_FIXTURE.read_bytes())
    if case == "mixed":
        (source / "private-token-1872 invalid.pdf").write_bytes(b"not a PDF")
        (source / "private-token-1872 empty.pdf").touch()
    denied_folder = source / "private-token-1872 denied folder"
    if case == "denied":
        denied_folder.mkdir()

    user_home = tmp_path / "home"
    profile_store = user_home / ".metroliza" / "parser_plugins"
    profile_store.mkdir(parents=True)
    configured_plugin = tmp_path / "configured_parser.py"
    sentinel = tmp_path / "unexpected-plugin-execution"
    configured_plugin.write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n",
        encoding="utf-8",
    )
    originals = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    result = subprocess.run(
        [sys.executable, "-B", "-c", _READ_ONLY_CLI_SUBPROCESS, "preflight", str(source), "--json"],
        cwd=tmp_path,
        env={
            **{key: value for key, value in os.environ.items()
               if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"}},
            "HOME": str(user_home),
            "USERPROFILE": str(user_home),
            "PYTHONPATH": str(ROOT / "src"),
            "PARSER_EXTERNAL_PLUGIN_PATHS": str(configured_plugin),
            "PYMUPDF_MESSAGE": f"path:{tmp_path / 'unexpected-pdf-messages'}",
            "PYMUPDF_LOG": f"path:{tmp_path / 'unexpected-pdf-log'}",
            "MUPDF_CPPYY": str(configured_plugin),
            "METROLIZA_TEST_DENIED_FOLDER": str(denied_folder) if case == "denied" else "",
            "METROLIZA_TEST_DENIED_FILE": str(denied_file) if case in {"denied-file", "denied-root"} else "",
        },
        text=True, capture_output=True, timeout=15, check=False,
    )

    assert result.returncode == exit_code, result.stderr or result.stdout
    assert result.stderr == ""
    assert "private-token-1872" not in result.stdout
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "command": "preflight",
        "status": status,
        "counts": {
            "ready": int(has_reports), "duplicate": int(has_reports),
            "unsupported": 0, "ambiguous": 0,
            "unreadable": {"mixed": 2, "denied": 1, "denied-file": 1, "denied-root": 1, "missing": 1}.get(case, 0),
        },
    }
    assert not sentinel.exists()
    assert not list(profile_store.iterdir())
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == originals


@pytest.mark.parametrize("failure,status,exit_code", [
    (KeyboardInterrupt(), "cancelled", 130),
    (RuntimeError("private-token-1872"), "error", 1),
])
def test_source_preflight_cli_sanitizes_execution_failure(monkeypatch, capsys, failure, status, exit_code):
    def fail(_source):
        raise failure

    monkeypatch.setattr(cli, "_scan_builtin_source", fail)
    assert cli.main(["preflight", "private-token-1872.pdf", "--json"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout) == {
        "schema_version": 1, "command": "preflight", "status": status, "counts": None,
    }
    assert stderr == ""


@pytest.mark.parametrize("arguments", [
    ["preflight", "reports", "private-token-1872"],
    ["--json", "preflight", "reports", "private-token-1872"],
    ["private-token-1872", "preflight", "reports"],
    ["validate-workspace", "file.metroliza-workspace", "private-token-1872", "--json"],
    ["inspect-workspace", "file.metroliza-workspace", "private-token-1872", "--json"],
    ["private-token-1872", "reports"],
])
def test_cli_usage_errors_omit_arguments(capsys, arguments):
    with pytest.raises(SystemExit) as exc:
        cli.main(arguments)
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert "Invalid command-line arguments." in stderr
    assert "private-token-1872" not in stderr


@pytest.mark.parametrize("variant", ["preloaded", "cold", "cancelled"])
def test_source_preflight_pdf_diagnostics_are_isolated_and_restored(tmp_path, variant):
    script = """
import io
import json
import logging
import os
from pathlib import Path
import sys

from metroliza.app import cli

source = Path(sys.argv[1])
variant = sys.argv[2]
assert 'pymupdf' not in sys.modules
messages = io.StringIO()
logs = io.StringIO()

if variant == 'preloaded':
    import pymupdf

    pymupdf.set_messages(stream=messages)
    pymupdf.set_log(stream=logs)

    def must_not_open(*args, **kwargs):
        pymupdf.message('private PDF message')
        pymupdf.log('private PDF log')
        raise AssertionError('The preloaded PDF backend inspected a source')

    pymupdf.open = must_not_open
else:
    os.environ['PYMUPDF_LOG'] = 'path:must-not-create.log'

if variant == 'cancelled':
    original_resolve = Path.resolve

    def interrupted(path, *args, **kwargs):
        if path == source:
            assert sys.dont_write_bytecode
            assert 'PYMUPDF_LOG' not in os.environ
            logging.getLogger('test').warning('private PDF warning')
            print('private PDF stderr', file=sys.stderr)
            raise KeyboardInterrupt
        return original_resolve(path, *args, **kwargs)

    Path.resolve = interrupted

stdout, stderr = sys.stdout, sys.stderr
bytecode, disabled_logs = sys.dont_write_bytecode, logging.root.manager.disable
exit_code = cli.main(['preflight', str(source), '--json'])
assert exit_code == {'preloaded': 1, 'cold': 0, 'cancelled': 130}[variant]
assert (sys.stdout, sys.stderr) == (stdout, stderr)
assert sys.dont_write_bytecode == bytecode
assert logging.root.manager.disable == disabled_logs
assert not messages.getvalue() and not logs.getvalue()

import pymupdf

pymupdf.message('diagnostics restored')
pymupdf.log('logs restored')
if variant == 'preloaded':
    assert 'diagnostics restored' in messages.getvalue()
    assert 'logs restored' in logs.getvalue()
else:
    assert os.environ['PYMUPDF_LOG'] == 'path:must-not-create.log'
    assert not Path('must-not-create.log').exists()
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(REPORT_FIXTURE), variant],
        cwd=tmp_path,
        env={
            **{name: value for name, value in os.environ.items()
               if name not in {"PYMUPDF_LOG", "PYMUPDF_MESSAGE", "MUPDF_CPPYY"}},
            "PYTHONPATH": str(ROOT / "src"),
        },
        text=True, capture_output=True, timeout=15, check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stderr == ""
    output = result.stdout.splitlines()
    payload = json.loads(output[0])
    assert payload["status"] == {"preloaded": "error", "cold": "ready", "cancelled": "cancelled"}[variant]
    if variant == "preloaded":
        assert payload["counts"] is None
        assert len(output) == 1
    else:
        assert output[1] == "diagnostics restored"
        assert output[2].endswith("logs restored")
