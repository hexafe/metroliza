"""Plotstats qualification failures must survive the closed child/host protocol."""
from importlib import import_module
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image
import pytest

from metroliza.app import windows_candidate_main_html as candidate
from metroliza.app import windows_candidate_qualification as core
from scripts import qualify_windows_candidate_core as driver


@pytest.fixture
def adapter():
    # The pandas-free import test can replace this module after collection.
    # Resolve the same module the probe imports at call time.
    return import_module("metroliza.charts.hexafe_plotstats_adapter")


def _spec(values):
    return {"metadata": {"backend": "plotly"}, "data": [{"type": "bar", "y": values}]}


@pytest.mark.parametrize("values", [
    (0.4, 0.2, 0.4),
    [0.4000000001, 0.1999999999, 0.4],
    np.array([0.4, 0.2, 0.4], dtype=np.float32),
])
def test_probe_accepts_equivalent_numeric_bins(monkeypatch, adapter, values):
    dashboard = Mock(return_value=_spec(values))
    monkeypatch.setattr(adapter, "build_plotstats_dashboard_spec", dashboard)
    candidate._require_plotstats_artifacts()
    dashboard.assert_called_once()


@pytest.mark.parametrize(("fault", "expected"), [
    ("dashboard", "main_html_plotstats_dashboard"),
    ("bins", "main_html_plotstats_bins"),
    ("workbook", "main_html_plotstats_workbook"),
    ("dimensions", "main_html_plotstats_dimensions"),
    ("corrupt", "main_html_plotstats_png"),
    ("unexpected", "main_html_checks_failed"),
])
def test_plotstats_failure_round_trips_through_real_slice(tmp_path, monkeypatch, adapter, fault, expected):
    sha = "1" * 40
    receipt = dict(schema="metroliza-windows-candidate-core-v1", schema_version=1, scenario="core",
                   source_sha=sha, status="failed", packaged=False, artifacts={}, facets={})
    core._record_core_stage(tmp_path, receipt, "main_html")
    monkeypatch.setattr(candidate, "_synthetic_database", lambda path: None)

    def dashboard(*args, **kwargs):
        if fault == "unexpected":
            raise RuntimeError("PRIVATE_SYNTHETIC_DETAIL")
        if fault == "dashboard":
            return None
        return _spec([0.4001, 0.2, 0.4] if fault == "bins" else [0.4, 0.2, 0.4])

    def workbook(*args, **kwargs):
        if fault == "workbook":
            return None
        buffer = BytesIO()
        Image.new("RGB", (10, 10)).save(buffer, "PNG")
        data = b"PRIVATE_SYNTHETIC_DETAIL" if fault == "corrupt" else buffer.getvalue()
        return SimpleNamespace(backend="hexafe-plotstats:matplotlib", png_bytes=data)

    dashboard_probe = Mock(side_effect=dashboard)
    monkeypatch.setattr(adapter, "build_plotstats_dashboard_spec", dashboard_probe)
    monkeypatch.setattr(adapter, "render_chart_artifact_png", workbook)
    with pytest.raises(core.ScenarioFailure) as caught:
        core._run_main_html_slice(tmp_path, receipt)
    dashboard_probe.assert_called_once()
    assert not receipt["artifacts"] and not receipt["facets"]
    failed = core._failed_core_receipt(receipt, str(caught.value))
    assert failed["failure"] == expected
    assert set(failed) == {"schema", "schema_version", "scenario", "source_sha", "stage", "status", "failure"}
    core._atomic_json(tmp_path / driver.SCENARIO_FILE, failed)
    child = driver._child_failure_observation(tmp_path, sha)
    assert child["receipt_state"] == "valid_allowlisted"
    assert child["reason"] == "package_scenario_nonzero_exit_" + expected
    retained = {}
    driver._retain_child_failure_observation(retained, child, driver._child_stage_observation(tmp_path, sha))
    diagnostic = driver._failed_diagnostic_payload(
        retained, {"name": "runtime_observation"}, driver.CandidateFailure(child["reason"]), sha,
    )
    driver._write_failed_diagnostic(tmp_path, diagnostic)
    raw = (tmp_path / driver.FAILED_DIAGNOSTIC_FILE).read_bytes()
    assert len(raw) <= driver.MAX_FAILED_DIAGNOSTIC_BYTES
    assert b"PRIVATE_SYNTHETIC_DETAIL" not in raw
    assert json.loads(raw)["allowlisted_failure"] == expected
    assert json.loads(raw)["producer_stage"] == "main_html"


@pytest.mark.parametrize("values", [
    [0.4, 0.2], [0.4, 0.2, 0.4, 0.0], [0.4, float("nan"), 0.4],
    [0.4, float("inf"), 0.4], ["0.4", "0.2", "0.4"], [[0.4], [0.2], [0.4]],
    [0.4, 0.2000001, 0.4], [0.4, 0.4, 0.2], None,
])
def test_probe_rejects_malformed_or_changed_bins(monkeypatch, adapter, values):
    monkeypatch.setattr(adapter, "build_plotstats_dashboard_spec", lambda *a, **kw: _spec(values))
    with pytest.raises(ValueError, match="^main_html_plotstats_bins$"):
        candidate._require_plotstats_artifacts()


def test_plotstats_codes_are_closed_and_bound_to_main_html(tmp_path):
    assert candidate.PLOTSTATS_FAILURES == driver._PLOTSTATS_FAILURES
    receipt = dict(schema="metroliza-windows-candidate-core-v1", schema_version=1, scenario="core",
                   source_sha="1" * 40, status="failed", stage="main_html")
    for code in ("PRIVATE_SYNTHETIC_DETAIL", ["main_html_plotstats_bins"]):
        receipt["main_html_failure"] = code
        failed = core._failed_core_receipt(receipt, "main_html_checks_failed")
        assert failed["failure"] == "main_html_checks_failed"
        assert "main_html_failure" not in failed
    receipt.update(stage="xlsx", main_html_failure="main_html_plotstats_bins")
    failed = core._failed_core_receipt(receipt, "main_html_checks_failed")
    assert failed["failure"] == "main_html_checks_failed"
    failed["failure"] = "main_html_plotstats_bins"
    core._atomic_json(tmp_path / driver.SCENARIO_FILE, failed)
    observed = driver._child_failure_observation(tmp_path, receipt["source_sha"])
    assert observed["receipt_state"] == "invalid"
    assert observed["allowlisted_failure"] == "unavailable"
