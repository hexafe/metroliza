from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from hexafe_groupstats import AnalysisConfig, analyze_metric
from openpyxl import load_workbook
import pytest

from metroliza.analytics import baseline_comparison as bc
from metroliza.analytics import baseline_manifest as bm
from metroliza.app.baseline_store import load_baselines, save_baseline
from metroliza.app.workspace_file import prepare_workspace, write_workspace
from metroliza.exporting.contracts import AppPaths, ExportOptions, ExportRequest
from metroliza.exporting.export_data_thread import ExportDataThread
from metroliza.reports.db import execute_select_with_columns
from metroliza.reports.report_query_service import build_measurement_filter_query
from metroliza.ui.workspace_context import WorkspaceSnapshot
from tests.test_export_data_thread_group_analysis import _seed_grouped_measurements


ROOT = Path(__file__).resolve().parents[1]
NAME = "FEATURE_1 - X"
CHARACTERISTICS = (bm.BaselineCharacteristic(NAME, "mm", "feature-1-x"),)


def _utc(day):
    return datetime(2024, 1, day, tzinfo=timezone.utc)


def _baseline(*, summary=None, fingerprint="a" * 64):
    return bm.approve(bm.create_draft(
        creator="author", baseline_id="c" * 32, dataset_fingerprint=fingerprint,
        data_mode="portable" if summary is not None else "reference_only",
        embedded_summary=summary, schema_fingerprint="b" * 64, characteristics=CHARACTERISTICS,
        analysis_method="group-descriptive", analysis_method_version=1,
        data_from=_utc(1), data_through=_utc(3), now=_utc(7),
    ), approver="reviewer", now=_utc(7))


def test_reports_exports_show_both_dataset_identities_and_ranges(tmp_path, qapplication_session):
    database = tmp_path / "reports.sqlite"
    _seed_grouped_measurements(str(database))
    workbook, dashboard = tmp_path / "comparison.xlsx", tmp_path / "comparison.html"
    result = bc.compare_baseline(bc.ComparisonInputs(
        _baseline(), bm.DatasetDescriptor(
            CHARACTERISTICS, dataset_fingerprint="d" * 64, data_from=_utc(4), data_through=_utc(6),
        ), "e" * 64, (bc.CharacteristicStatistics(
            NAME, bc.SampleStatistics(3, 10.1, 0.02), bc.SampleStatistics(3, 10.4, 0.02),
        ),),
    ))
    worker = ExportDataThread(ExportRequest(
        AppPaths(str(database), str(workbook), str(dashboard)),
        ExportOptions(generate_html_dashboard=True), baseline_comparison=result,
    ))
    worker.run()

    expected = {
        "Baseline dataset": "a" * 64,
        "Baseline data range": "2024-01-01T00:00:00Z to 2024-01-03T00:00:00Z",
        "Current dataset": "d" * 64,
        "Current data range": "2024-01-04T00:00:00Z to 2024-01-06T00:00:00Z",
    }
    book = load_workbook(workbook, read_only=True)
    try:
        rows = dict(book["Baseline Comparison"].values)
        assert {label: rows[label] for label in expected} == expected
        assert rows[f"{NAME} · Current mean"] == "10.4"
        assert rows[f"{NAME} · Welch p-value"] == "< 0.0001"
    finally:
        book.close()
    html_section = dashboard.read_text(encoding="utf-8").split('id="baseline-comparison"', 1)[1].split("</section>", 1)[0]
    for label, value in expected.items():
        assert f"<td>{label}</td><td>{value}</td>" in html_section
    assert f"<td>{NAME} · Current mean</td><td>10.4</td>" in html_section
    assert f"<td>{NAME} · Welch p-value</td><td>&lt; 0.0001</td>" in html_section


def _analyse(database, *, date_from, date_to=None):
    rows, columns = execute_select_with_columns(
        str(database), build_measurement_filter_query(date_from=date_from, date_to=date_to),
    )
    selected = sorted((row[columns.index("DATE")], row[columns.index("MEAS")]) for row in rows)
    canonical = analyze_metric(NAME, {"selected": [value for _, value in selected]},
                               config=AnalysisConfig(backend="python"))
    digest = sha256(bm.to_json_text(selected).encode()).hexdigest()
    return canonical.descriptive_stats[0], digest, selected[0][0], selected[-1][0]


def _rebuild(root):
    workspace, missing, _ = prepare_workspace(root / "replay.metroliza-workspace")
    assert not missing
    config = json.loads((root / "comparison-config.json").read_bytes())
    current, fingerprint, start, end = _analyse(workspace.database.local_path, date_from=config["date_from"])
    dataset = bm.DatasetDescriptor(
        CHARACTERISTICS, dataset_fingerprint=fingerprint, schema_fingerprint="b" * 64,
        analysis_method="group-descriptive", analysis_method_version=1,
        data_from=datetime.fromisoformat(start).replace(tzinfo=timezone.utc),
        data_through=datetime.fromisoformat(end).replace(tzinfo=timezone.utc),
    )
    (baseline,) = load_baselines(directory=root / "baselines").manifests
    inputs = bc.ComparisonInputs.from_analysis(
        baseline, dataset, sha256(bm.to_json_text(config).encode()).hexdigest(), {NAME: current},
        bands={NAME: config["band"]}, alpha=config["alpha"],
    )
    comparison = bc.compare_baseline(inputs).compared[0]
    assert (comparison.current.n, comparison.current.mean, comparison.current.sd) == (current.n, current.mean, current.std)
    return inputs


def test_replay_from_saved_baseline_and_workspace_in_fresh_process(tmp_path):
    database = tmp_path / "reports.sqlite"
    _seed_grouped_measurements(str(database))
    write_workspace(tmp_path / "replay.metroliza-workspace", WorkspaceSnapshot(1, None, str(database)), "reports")
    config = {"date_from": "2024-01-04", "band": 0.2, "alpha": 0.01}
    (tmp_path / "comparison-config.json").write_text(json.dumps(config), encoding="utf-8")
    stats, fingerprint, _, _ = _analyse(database, date_from="2024-01-01", date_to="2024-01-03")
    baseline = _baseline(summary={NAME: asdict(bc.SampleStatistics.from_descriptive_stats(stats))}, fingerprint=fingerprint)
    save_baseline(baseline, directory=tmp_path / "baselines")
    first = bc.compare_baseline(_rebuild(tmp_path))
    row = first.compared[0]
    assert (row.baseline.n, row.baseline.mean, row.baseline.sd) == (stats.n, stats.mean, stats.std)
    assert first.baseline_dataset.dataset_fingerprint != first.current_dataset.dataset_fingerprint
    assert first.method_version == bc.COMPARISON_METHOD_VERSION
    assert row.engineering.verdict == "outside_band" and row.statistical.p_value is not None
    receipt = tmp_path / "comparison.json"
    receipt.write_bytes(first.to_json_bytes())

    replay = subprocess.run(
        [sys.executable, "-c", """
from pathlib import Path
import sys
from tests.test_948_comparison_wiring_and_replay import _rebuild, bc

assert Path(bc.__file__).resolve().is_relative_to(Path(sys.argv[1]) / 'src')
sys.stdout.buffer.write(bc.compare_baseline(_rebuild(Path.cwd())).to_json_bytes())
""", str(ROOT)], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}"},
        check=True, capture_output=True, timeout=30,
    )
    assert replay.stdout == receipt.read_bytes()

    (tmp_path / "comparison-config.json").write_text(json.dumps({**config, "alpha": 0.02}), encoding="utf-8")
    with pytest.raises(bc.ComparisonMismatchError):
        bc.verify_comparison(receipt.read_bytes(), _rebuild(tmp_path))
