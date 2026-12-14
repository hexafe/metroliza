"""Run the #912 Reports database through two independent, headless entry points."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
import yaml

from metroliza.app import cli, report_analysis_cli
from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import build_export_dataframe
from metroliza.exporting.report_group_analysis import prepare_report_group_analysis, run_report_group_analysis
from metroliza.reports.db import read_sql_query_result, sqlite_readonly_connection_scope
from metroliza.reports.report_query_service import build_measurement_filter_query
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


ROOT = Path(__file__).resolve().parents[1]
COMMAND = "analyze-reports-db"
JOB = ROOT / "tests/fixtures/reports/canonical_analysis.json"


def _run_cli(database, job, *options):
    env = {key: value for key, value in os.environ.items()
           if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME"}}
    env["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, "-B", "-m", "metroliza.app.cli", COMMAND, str(database), str(job), *options],
        cwd=database.parent, env=env, text=True, capture_output=True, timeout=30, check=False,
    )


def test_canonical_reports_database_matches_desktop(tmp_path):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    snapshot = Path(database)
    before = snapshot.read_bytes()
    files = set(tmp_path.iterdir())
    result = _run_cli(snapshot, JOB, "--json", "--include-measurements", "--include-statistics")
    assert result.returncode == 0, result.stderr or result.stdout
    assert not result.stderr
    assert snapshot.read_bytes() == before and set(tmp_path.iterdir()) == files

    # The desktop query runs after the CLI. No desktop selection feeds the job.
    with sqlite_readonly_connection_scope(database) as connection:
        query = build_measurement_filter_query(ax_values=("X",))
        selected = read_sql_query_result(database, query, connection=connection)
        rows = build_export_dataframe(selected.rows, selected.columns)
        prepared = prepare_report_group_analysis(
            rows, prepare_grouping_dataframe(assignments), analysis_level="standard", requested_scope="auto",
        )
        desktop = run_report_group_analysis(prepared, alias_db_path=database, alias_connection=connection)

    # Compare every occurrence in persisted order, including both typed nulls.
    # FILELOC and ABSOLUTE_PATH depend on the machine. Source provenance and
    # export metadata are outside the eight-column normalized analysis contract.
    columns = ("REPORT_ID", "REFERENCE", "HEADER", "AX", "MEAS", "NOM", "+TOL", "-TOL")
    measurements = [
        {**{key: row[key] for key in columns}, "REFERENCE": row["REFERENCE"] or None}
        for row in sorted(rows.iter_rows(as_dict=True), key=lambda row: row["MEASUREMENT_ID"])
    ]
    assert [row["MEAS"] for row in measurements] == [10.01, 10.07, 9.94, None, None]
    assert {row["AX"] for row in measurements} == {"X"}
    assert measurements[2]["REFERENCE"] is None
    payload = desktop.payload
    diagnostics = payload["diagnostics"]
    assert payload["status"] == "ready" and payload["effective_scope"] == "single_reference"
    assert diagnostics["excluded_measurements"]["count"] == 2
    assert "reports_missing_reference" in {warning.code for warning in desktop.warnings}
    metric, = payload["metric_rows"]
    pair, = metric["pairwise_rows"]
    assert (pair["test_used"], pair["p_value"]) == ("insufficient_n", None)
    assert [(row["group"], row["n"], row["mean"]) for row in metric["descriptive_stats"]] == [
        ("Batch A", 1, 10.01), ("Batch B", 1, 10.07),
    ]
    numbers = {row["GROUP"]: i for i, row in enumerate(assignments, 1)}
    assert json.loads(result.stdout) == {
        "schema_version": 1, "command": COMMAND, "status": payload["status"],
        "measurements": measurements,
        "summary": {
            "effective_scope": payload["effective_scope"],
            "descriptive_metric_count": diagnostics["metric_count"],
            "pairwise_eligible_metric_count": int(metric["pairwise_allowed"]),
            "group_count": diagnostics["group_count"],
            "reference_count": diagnostics["reference_count"],
            "warning_count": diagnostics["warning_summary"]["count"],
        },
        "statistics": [{
            "pairwise_eligible": metric["pairwise_allowed"],
            "groups": [
                {"group_number": numbers[row["group"]], "n": row["n"], "mean": row["mean"],
                 "mean_status": "available"} for row in metric["descriptive_stats"]
            ],
            "pairs": [{
                "group_a": numbers[pair["group_a"]], "group_b": numbers[pair["group_b"]],
                "n_a": pair["n_a"], "n_b": pair["n_b"], "test_used": pair["test_used"],
                "p_value": pair["p_value"], "adjusted_p_value": pair["adjusted_p_value"],
            }],
        }],
    }


def test_snapshot_aliases_and_independent_disclosure_options(tmp_path, capsys):
    database, _ = build_headless_report_analysis_fixture(tmp_path)
    # Without the saved alias these two groups are no longer comparable.
    # Add replicates so this control also exercises numeric p-values.
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "INSERT INTO report_measurements(report_id, row_order, header, ax, meas, nominal, "
            "tol_plus, tol_minus, status_code) VALUES (?, ?, 'SMOKE FEATURE', 'X', ?, 10.0, 0.1, -0.1, 'ok')",
            [(1, 2, 10.02), (1, 3, 10.03), (2, 2, 10.05), (2, 3, 10.06)],
        )
        connection.execute("UPDATE report_measurements SET header = 'PRIVATE' WHERE report_id = 2")
        connection.execute(
            "INSERT INTO CHARACTERISTIC_ALIASES(alias_name, canonical_name, scope_type) "
            "VALUES ('PRIVATE - X', 'SMOKE FEATURE - X', 'global')"
        )
    args = [COMMAND, database, str(JOB)]
    assert cli.main(args) == 0
    stdout, stderr = capsys.readouterr()
    assert not stderr and "Descriptive metrics: 1" in stdout
    assert all(value not in stdout for value in ("PRIVATE", "10.07", database, "REF-SHARED"))

    for options in ([], ["--include-statistics"], ["--include-measurements"]):
        assert cli.main([*args, "--json", *options]) == 0
        stdout, stderr = capsys.readouterr()
        payload = json.loads(stdout)
        assert not stderr and payload["status"] == "ready"
        assert ("statistics" in payload) == ("--include-statistics" in options)
        assert ("measurements" in payload) == ("--include-measurements" in options)
        assert ("PRIVATE" in stdout) == ("--include-measurements" in options)
        assert "Batch A" not in stdout and database not in stdout
        if "statistics" in payload:
            metric, = payload["statistics"]
            pair, = metric["pairs"]
            assert (pair["n_a"], pair["n_b"]) == (3, 3)
            assert 0 < pair["p_value"] < 1 and pair["adjusted_p_value"] == round(pair["p_value"], 4)


@pytest.mark.parametrize("options", [
    ["--include-measurements"], ["--include-statistics"], ["--json", "--include-meas"],
])
def test_snapshot_details_require_explicit_json_options(options, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([COMMAND, "private.sqlite", "private.json", *options])
    stdout, stderr = capsys.readouterr()
    assert exc.value.code == 2 and not stdout and "private" not in stderr


@pytest.mark.parametrize("event,status,code", [
    ("changed", "invalid", 2), ("interrupted", "cancelled", 130), ("unexpected", "error", 1),
])
def test_snapshot_failure_closes_reader_and_withholds_details(tmp_path, capsys, monkeypatch, event, status, code):
    database, _ = build_headless_report_analysis_fixture(tmp_path)
    analyze = report_analysis_cli.analyze_report_groups
    readers = []

    def during_analysis(prepared, **options):
        readers.append(options["alias_connection"])
        if event == "changed":
            result = analyze(prepared, **options)
            stamp = Path(database).stat().st_mtime_ns
            os.utime(database, ns=(stamp, stamp + 2_000_000_000))
            return result
        if event == "interrupted":
            raise KeyboardInterrupt
        raise RuntimeError("private failure")

    monkeypatch.setattr(report_analysis_cli, "analyze_report_groups", during_analysis)
    assert cli.main([COMMAND, database, str(JOB), "--json", "--include-measurements", "--include-statistics"]) == code
    stdout, stderr = capsys.readouterr()
    assert not stderr and json.loads(stdout) == {
        "schema_version": 1, "command": COMMAND, "status": status,
        "summary": None, "measurements": None, "statistics": None,
    }
    reader, = readers
    with pytest.raises(sqlite3.ProgrammingError):
        reader.execute("SELECT 1")


@pytest.mark.parametrize("case", [
    "missing", "malformed", "-wal", "-shm", "-journal", "wrong_view", "overflow",
    "missing_assignment", "ambiguous", "empty_axis", "wrong_axis", "unknown_version",
])
def test_snapshot_rejects_invalid_input_without_analyzing_or_writing(tmp_path, case, capsys, monkeypatch):
    database, _ = build_headless_report_analysis_fixture(tmp_path)
    snapshot = Path(database)
    job = json.loads(JOB.read_text(encoding="utf-8"))
    if case == "missing":
        snapshot = tmp_path / "does-not-exist.sqlite"
    elif case == "malformed":
        snapshot.write_bytes(b"not a database")
    elif case.startswith("-"):
        Path(database + case).write_bytes(b"sidecar")
    elif case == "wrong_view":
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DROP VIEW vw_measurement_export")
            connection.execute("CREATE VIEW vw_measurement_export AS SELECT 1")
    elif case == "overflow":
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.executemany(
                "INSERT INTO report_measurements(report_id, row_order, header, ax, meas, status_code) "
                "VALUES (1, ?, 'SMOKE FEATURE', 'X', 10.0, 'ok')", ((i,) for i in range(2, 1998)),
            )
    elif case == "missing_assignment":
        job["assignments"].pop()
    elif case == "ambiguous":
        job["measurements"] = []
    elif case == "empty_axis":
        job["axis"] = " "
    elif case == "wrong_axis":
        job["axis"] = "X' OR 1=1 --"
    elif case == "unknown_version":
        job["version"] = 2
    path = tmp_path / "private-job.json"
    path.write_text(json.dumps(job), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    monkeypatch.setattr(report_analysis_cli, "prepare_report_group_analysis", lambda *a, **k: pytest.fail("analyzed"))
    assert cli.main([COMMAND, str(snapshot), str(path), "--json", "--include-measurements",
                     "--include-statistics"]) == 2
    stdout, stderr = capsys.readouterr()
    assert not stderr and json.loads(stdout) == {
        "schema_version": 1, "command": COMMAND, "status": "invalid",
        "summary": None, "measurements": None, "statistics": None,
    }
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before


def test_packaging_smoke_runs_source_cli_after_install():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["packaging-smoke"]["steps"]
    smoke, = [step for step in steps if step["name"] == "Smoke test source CLI installation"]
    assert steps.index(smoke) > next(i for i, step in enumerate(steps) if step["name"] == "Install build dependencies")
    assert "continue-on-error" not in smoke and "if" not in smoke
    assert smoke["working-directory"] == "src"
    assert smoke["run"].splitlines() == [
        "python -B -m metroliza.app.cli diagnostics --json",
        "python -B -m metroliza.app.cli preflight ../tests/fixtures/pdf/cmm_smoke_fixture.pdf --json",
    ]


def test_windows_setup_checks_source_cli_with_installed_interpreter():
    setup = (ROOT / "setup_windows_runtime.ps1").read_text(encoding="utf-8")
    validation = setup.split("if (-not $SkipValidation) {", 1)[1].split("\n    }", 1)[0]
    assert setup.index("Installing runtime requirements") < setup.index(validation)
    assert "Push-Location (Join-Path $repoRoot 'src')" in validation
    assert "Invoke-Checked -Executable $venvPython -Arguments @('-B', '-m', 'metroliza.app.cli', 'diagnostics', '--json')" in validation
    assert "finally" in validation and "Pop-Location" in validation
