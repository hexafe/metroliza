"""Compare the CLI and Reports Group Analysis on the shared #912 fixture."""

import json
import os
from pathlib import Path
import subprocess
import sys

from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
from metroliza.exporting.export_query_service import build_export_dataframe
from metroliza.exporting.report_group_analysis import analyze_report_groups, prepare_report_group_analysis
from metroliza.reports.db import read_sql_query_result, sqlite_readonly_connection_scope
from metroliza.reports.report_query_service import build_measurement_filter_query
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


def test_analyze_reports_matches_the_canonical_fixture(tmp_path):
    database, assignments = build_headless_report_analysis_fixture(tmp_path)
    with sqlite_readonly_connection_scope(database) as connection:
        query = build_measurement_filter_query(ax_values=("X",))
        selected = read_sql_query_result(database, query, connection=connection)
        rows = build_export_dataframe(selected.rows, selected.columns)
        prepared = prepare_report_group_analysis(
            rows, prepare_grouping_dataframe(assignments), analysis_level="standard", requested_scope="auto",
        )
        desktop, warnings = analyze_report_groups(prepared, alias_db_path=database, alias_connection=connection)

    assert len(rows) == 5 and set(rows["AX"]) == {"X"}
    assert sum(value is None for value in rows["MEAS"]) == 2
    assert desktop["status"] == "ready"
    assert any("without a reference" in warning for warning in warnings)
    desktop_metric, = desktop["metric_rows"]
    pair, = desktop_metric["pairwise_rows"]
    assert (pair["n_a"], pair["n_b"], pair["test_used"], pair["p_value"]) == (1, 1, "insufficient_n", None)

    columns = ("REPORT_ID", "REFERENCE", "HEADER", "AX", "MEAS", "NOM", "+TOL", "-TOL")
    measurements = [
        {**{column: row[column] for column in columns}, "REFERENCE": row["REFERENCE"] or None}
        for row in rows.iter_rows(as_dict=True)
    ]
    assigned_ids = {row["REPORT_ID"] for row in assignments}
    unassigned_ids = {row["REPORT_ID"] for row in measurements} - assigned_ids
    assert len(unassigned_ids) == 2
    job = {
        "version": 1,
        "analysis_level": "standard",
        "reference_scope": "auto",
        "measurements": measurements,
        "assignments": [*assignments, *(
            {"REPORT_ID": report_id, "GROUP": None} for report_id in sorted(unassigned_ids)
        )],
    }
    job_file = tmp_path / "job.json"
    job_file.write_text(json.dumps(job, allow_nan=False), encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if key not in {"DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME"}}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-B", "-m", "metroliza.app.cli", "analyze-reports",
         str(job_file), "--json", "--include-statistics"],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30, check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    assert not result.stderr
    cli = json.loads(result.stdout)
    assert cli["status"] == desktop["status"]
    diagnostics = desktop["diagnostics"]
    assert cli["summary"] == {
        "effective_scope": desktop["effective_scope"],
        "descriptive_metric_count": diagnostics["metric_count"],
        "pairwise_eligible_metric_count": int(desktop_metric["pairwise_allowed"]),
        "group_count": diagnostics["group_count"],
        "reference_count": diagnostics["reference_count"],
        "warning_count": diagnostics["warning_summary"]["count"],
    }
    group_numbers = {assignment["GROUP"]: number for number, assignment in enumerate(assignments, 1)}
    assert cli["statistics"] == [{
        "pairwise_eligible": desktop_metric["pairwise_allowed"],
        "groups": [
            {"group_number": group_numbers[row["group"]], "n": row["n"], "mean": row["mean"],
             "mean_status": "available"}
            for row in desktop_metric["descriptive_stats"]
        ],
    }]
