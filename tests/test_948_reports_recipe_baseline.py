"""Reports recipe exports use the saved baseline and selected database rows."""
from contextlib import closing
from dataclasses import replace
from html import escape
import json
import re
import sqlite3

from openpyxl import load_workbook
import pytest

from metroliza.analytics import baseline_manifest as bm
from metroliza.app import baseline_store
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest, validate_export_options
from metroliza.recipes.bindings import resolve_plan
from metroliza.recipes.contracts import ParameterKey, RecipeError, StepKind
from metroliza.recipes.ports import ResultCode
from metroliza.recipes.report_configuration_adapter import build_export_request, capture_export_configuration
from metroliza.recipes.report_ports import ReportsRecipeService
from metroliza.recipes.run_state import RunState
from metroliza.recipes.runner import RecipeRunner
from metroliza.shared.filter_state import FilterState
from metroliza.ui.recipe_execution_adapter import RecipeExecutionAdapter
from tests.test_948_comparison_wiring_and_replay import NAME, _utc
from tests.test_export_data_thread_group_analysis import _seed_grouped_measurements


@pytest.fixture
def baseline_recipe(tmp_path, monkeypatch):
    monkeypatch.setattr(baseline_store, "local_metroliza_directory", lambda: tmp_path)
    database = tmp_path / "reports.sqlite"
    _seed_grouped_measurements(str(database))
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE report_measurements SET raw_measurement_json = ?", ('{"source_unit":"mm"}',))

    draft = bm.create_draft(
        creator="author", baseline_id="c" * 32, dataset_fingerprint="a" * 64,
        schema_fingerprint="b" * 64, data_mode="portable",
        characteristics=(bm.BaselineCharacteristic(NAME, "mm", '["FEATURE_1","X"]'),),
        embedded_summary={NAME: {"n": 300, "mean": 10.123456789, "sd": 0.023456789}},
        analysis_method="group-descriptive", analysis_method_version=1,
        data_from=_utc(1), data_through=_utc(3), now=_utc(7),
    )
    manifest = bm.approve(draft, approver="reviewer", now=_utc(7))
    baseline_store.save_baseline(manifest)
    recipe = capture_export_configuration(
        ExportRequest(AppPaths(str(database), str(tmp_path / "report.xlsx")),
                      validate_export_options(ExportOptions(generate_html_dashboard=True))),
        filter_state=FilterState(date_from="2024-01-04", date_to="2024-01-06"),
    )
    return recipe, manifest


def _plan(recipe, output, comparison=None):
    values = dict(recipe.binding.values)
    values[ParameterKey.OUTPUT_FILE] = str(output)
    if comparison is not None:
        options = json.loads(values[ParameterKey.EXPORT_OPTIONS])
        values[ParameterKey.EXPORT_OPTIONS] = json.dumps({**options, "baseline_comparison": comparison})
    return resolve_plan(recipe.definition, replace(recipe.binding, values=tuple(values.items())))


def _run_exports(plan):
    record = RecipeRunner(ReportsRecipeService(None, RecipeExecutionAdapter("export"))).start(plan)
    assert record.state in (RunState.COMPLETED, RunState.COMPLETED_WITH_WARNINGS), record
    return load_workbook(plan.output_file, read_only=True), plan.output_file.with_suffix(".html").read_text(
        encoding="utf-8"
    )


def test_recipe_baseline_exports_provenance_and_preserves_plain_export(
    baseline_recipe, tmp_path, qapplication_session,
):
    recipe, manifest = baseline_recipe
    plain, plain_html = _run_exports(_plan(recipe, tmp_path / "plain.xlsx"))
    with closing(plain):
        plain_sheets = plain.sheetnames
        assert "Baseline Comparison" not in plain_sheets
        assert "baseline-comparison" not in plain_html

    comparison = {"baseline_id": manifest.baseline_id, "version": 1, "band": 0.2, "alpha": 0.01}
    book, html = _run_exports(_plan(recipe, tmp_path / "compared.xlsx", comparison))
    with closing(book):
        assert [name for name in book.sheetnames if name != "Baseline Comparison"] == plain_sheets
        rows = dict(book["Baseline Comparison"].values)

    current = rows["Current dataset"]
    assert re.fullmatch(r"[a-f0-9]{64}", current) and current != manifest.dataset_fingerprint
    expected = {
        "Baseline ID": manifest.baseline_id,
        "Baseline version": "1",
        "Baseline dataset": manifest.dataset_fingerprint,
        "Baseline data range": "2024-01-01T00:00:00Z to 2024-01-03T00:00:00Z",
        "Current dataset": current,
        "Current data range": "2024-01-04T00:00:00Z to 2024-01-06T00:00:00Z",
        "Alpha": "0.01",
        f"{NAME} · Baseline mean": "10.1235",
        f"{NAME} · Baseline sample SD": "0.0234568",
        f"{NAME} · Welch p-value": "0.0007594",
        f"{NAME} · Engineering band": "0.2",
    }
    assert {label: rows[label] for label in expected} == expected
    assert 'href="#baseline-comparison"' in html
    section = html.split('id="baseline-comparison"', 1)[1].split("</section>", 1)[0]
    for label, value in expected.items():
        assert f"<td>{label}</td><td>{escape(value)}</td>" in section


@pytest.mark.parametrize("lifecycle", ["unknown", "retired", "superseded"])
def test_recipe_rejects_unavailable_baseline_before_reading_reports(baseline_recipe, tmp_path, lifecycle):
    recipe, manifest = baseline_recipe
    if lifecycle == "retired":
        baseline_store.save_baseline(bm.retire(manifest, now=_utc(8)))
    elif lifecycle == "superseded":
        successor = bm.approve(bm.revise(manifest, creator="author", now=_utc(8)),
                               approver="reviewer", now=_utc(8))
        baseline_store.save_baseline(successor)
        baseline_store.save_baseline(bm.mark_superseded(manifest, successor=successor))
    plan = _plan(recipe, tmp_path / "unavailable.xlsx", {
        "baseline_id": "d" * 32 if lifecycle == "unknown" else manifest.baseline_id,
        "version": 1, "band": 0.2, "alpha": 0.01,
    })
    missing_database = replace(plan, database_file=tmp_path / "missing.sqlite")
    with pytest.raises(RecipeError, match="baseline_unavailable"):
        build_export_request(missing_database, StepKind.EXPORT_MAIN)
    assert ReportsRecipeService(None, None).preflight(missing_database, None).code is ResultCode.BASELINE_UNAVAILABLE
