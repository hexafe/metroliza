"""Issue #951. Stable extension seams exercised through their production consumers."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import sqlite3
from zipfile import ZipFile

import pytest

from metroliza.parsing import parser_plugin_contracts as pc
from metroliza.parsing import report_parser_factory as factory
from metroliza.parsing.base_report_parser import BaseReportParser
from metroliza.parsing.parse_result_v2_persistence import ParseResultContractError, build_persistence_payload
from metroliza.parsing.parser_plugin_validation import validate_plugin_contract


class Supplier(BaseReportParser, pc.BaseReportParserPlugin):
    manifest = pc.PluginManifest("supplier", "Supplier", "1.2.3", ("pdf",), interface_version=2)
    calls = []

    @classmethod
    def probe(cls, input_ref, context):
        cls.calls.append("probe")
        return pc.ProbeResult("supplier", True, 93, semantic_row_count=1)

    def open_report(self):
        pass

    def split_text_to_blocks(self):
        pass

    def parse_to_v2(self):
        return parsed()

    @staticmethod
    def to_legacy_blocks(result):
        return []


def parsed(value=1.0, version="1.2.3"):
    measurement = pc.MeasurementV2("X", 1.0, 0.1, -0.1, None, value, 0.0, 0.0)
    return pc.ParseResultV2(
        pc.ParseMetaV2("sample.pdf", "pdf", "supplier", version, None, "2026-01-01", None, 93),
        pc.ReportInfoV2("REF", "2026-01-01", "001", "sample.pdf", "."),
        (pc.MeasurementBlockV2(("Width",), "Width", (measurement,), 0),),
    )


@pytest.mark.parametrize("result", [parsed(version="2.0"), parsed(float("nan")), parsed(True), parsed("1")])
def test_authoring_and_persistence_reject_same_invalid_v2(result):
    report = validate_plugin_contract(Supplier, parse_invoker=lambda _: result)
    assert not report.passed, "authoring accepted incompatible V2 output"
    with pytest.raises(ParseResultContractError):
        build_persistence_payload(result, source_path="sample.pdf", manifest=Supplier.manifest)


@pytest.mark.parametrize("version", [True, 1.0, "1", 3])
def test_parser_version_rejected_before_probe_or_registration(monkeypatch, version):
    monkeypatch.setattr(Supplier, "manifest", replace(Supplier.manifest, interface_version=version))
    monkeypatch.setattr(Supplier, "calls", [])
    report = validate_plugin_contract(Supplier, parse_invoker=lambda _: pytest.fail("parsed"))
    assert not report.passed and "interface version" in report.checks[-1].detail
    assert not Supplier.calls
    with pytest.raises(factory.ParserRegistrationError, match="interface version"):
        factory.register_parser(Supplier)
    assert not Supplier.calls


def test_dashboard_fit_cannot_replace_canonical_statistics():
    from metroliza.charts.export_html_dashboard import _normalize_combined_sample

    stats = dict(n=3, mean=2.0, std=1.0, min=1.0, max=3.0)
    assert _normalize_combined_sample(stats, {"mean": 99.0}) == _normalize_combined_sample(stats, {})


@pytest.mark.parametrize("groups, expected", [
    (((1.0, 5.0), (9.0, 9.0, 9.0, 9.0)), (6, 7.0, (56 / 5) ** 0.5, 1.0, 9.0)),
    (((1.0,),), (1, 1.0, None, 1.0, 1.0)),
    (((),), (0, None, None, None, None)),
    (((-1.5e308, 1.5e308),), (2, 0.0, None, -1.5e308, 1.5e308)),
])
def test_numerical_contract_and_projection(groups, expected, monkeypatch):
    from metroliza.shared import extension_interfaces as api

    analysis, report = api.discover_extensions()
    assert analysis.kind == "analysis" and report.kind == "report"
    assert analysis.assumptions and analysis.version == "1.0.0"
    result = api.analyze(api.AnalysisRequest(groups))
    assert result.method == analysis
    assert tuple(result.as_payload().values()) == expected
    monkeypatch.setattr(api.statistics, "mean", lambda *_: pytest.fail("recalculated"))
    monkeypatch.setattr(api.statistics, "stdev", lambda *_: pytest.fail("recalculated"))
    section = api.project_section(result)
    assert section.table.values == expected
    assert section.chart.values == (expected[3], expected[1], expected[4])
    with pytest.raises(api.ExtensionError, match="result"):
        api.project_section(replace(result, n=True))
    with pytest.raises(api.ExtensionError, match="interface version"):
        api.project_section(result, interface_version=2)


def test_analysis_contract_has_no_callback_or_widget_escape(monkeypatch):
    from metroliza.shared import extension_interfaces as api

    class Widget:
        def __float__(self):
            pytest.fail("consulted widget")

    for item in (True, float("inf"), float("nan"), Widget(), lambda: 5):
        with pytest.raises(api.ExtensionError, match="request"):
            api.analyze(api.AnalysisRequest(((item,),)))
    with pytest.raises(api.ExtensionError, match="interface version"):
        api.analyze(api.AnalysisRequest(((1.0,),), interface_version=True))
    monkeypatch.setattr(api.statistics, "mean", lambda *_: float("nan"))
    with pytest.raises(api.ExtensionError, match="result"):
        api.analyze(api.AnalysisRequest(((1.0,),)))


def test_run_manifest_uses_selected_parser_and_consumed_extensions(tmp_path, monkeypatch):
    from metroliza.app import analysis_history as history
    from metroliza.exporting.report_export_context import parser_extensions_from_snapshot
    from metroliza.shared import extension_interfaces as api

    digest = sha256(b"approved revision").hexdigest()
    manifest = replace(Supplier.manifest, content_sha256=digest)
    payload = build_persistence_payload(parsed(), source_path="sample.pdf", manifest=manifest)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE parsed_reports(id, parser_id, parser_version, raw_report_json)")
        db.execute("INSERT INTO parsed_reports VALUES(1, 'supplier', '1.2.3', ?)", (json.dumps(payload.raw_report_json),))
        db.execute("INSERT INTO parsed_reports VALUES(2, 'unused', '2.0', '{}')")
        db.execute("CREATE TEMP TABLE selected(REPORT_ID, PARSER_ID)")
        db.executemany("INSERT INTO selected VALUES(?, ?)", [(1, "supplier")] * 2)
        parsers = parser_extensions_from_snapshot(db, "selected")
    assert len(parsers) == 1
    assert parsers[0].version == "1.2.3" and parsers[0].sha256 == digest
    output = tmp_path / "report.html"
    output.write_text("<html>Dashboard</html>")
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    receipt = history.record_analysis({
        "kind": "reports", "artifacts": [output], "extensions": parsers + api.discover_extensions(),
    }, directory=tmp_path / "history")
    assert receipt["extensions"][0]["id"] == "supplier"
    archive = history.bundle_analysis(receipt, tmp_path / "result.zip")
    with ZipFile(archive) as bundle:
        run = json.loads(bundle.read("run-manifest.json"))
    assert {row["kind"] for row in run["extensions"]} == {"parser", "analysis", "report"}
    assert run["extensions"][0]["sha256"] == digest
    assert "unused" not in str(run) and "supplier" not in str(run)
    assert history.verify_results_bundle(archive) is history.BundleVerification.VERIFIED


def test_path_discovery_checks_version_before_import_and_isolates_missing_dependency(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    marker = tmp_path / "ran"
    (tmp_path / "old.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        "from metroliza.parsing.parser_plugin_contracts import PluginManifest\n"
        "manifest = PluginManifest('old', 'Old', '1', ('pdf',), interface_version=3)\n"
    )
    (tmp_path / "optional.py").write_text("import absent_optional_dependency_951\n")
    (tmp_path / "valid.py").write_text(
        "from metroliza.parsing.parser_plugin_contracts import BaseReportParserPlugin, PluginManifest\n"
        "class Good(BaseReportParserPlugin):\n"
        "    manifest = PluginManifest('good', 'Good', '1', ('pdf',), interface_version=1)\n"
        "    def __init__(self, path, database=None, **kwargs): pass\n"
        "    @classmethod\n    def probe(cls, source, context): pass\n"
        "    def parse_to_v2(self): pass\n"
        "    @staticmethod\n    def to_legacy_blocks(result): pass\n"
    )
    registrations, result = factory._collect_python_path_registrations((str(tmp_path),), disabled_ids=frozenset())
    assert not marker.exists()
    assert any("interface version" in error for error in result.errors)
    assert any("absent_optional_dependency_951" in error for error in result.errors)
    good, = registrations
    assert good.manifest.content_sha256 == sha256((tmp_path / "valid.py").read_bytes()).hexdigest()


def test_approved_profile_hash_and_strict_approval_version(tmp_path):
    from metroliza.app.windows_candidate_profile import _prepare_inputs
    from metroliza.parsing.declarative_parser_profiles import install_profile, load_approved_profile_parsers

    profile, expected, sample = _prepare_inputs(tmp_path / "scratch")
    installed = install_profile(profile, sample_paths=(sample,), expected_results_ref=expected, home=tmp_path)
    parsers, errors = load_approved_profile_parsers(home=tmp_path)
    assert not errors
    assert parsers[0][1].manifest.content_sha256 == installed.sha256
    approval = json.loads(installed.approval_path.read_text())
    approval["schema_version"] = True
    installed.approval_path.write_text(json.dumps(approval))
    parsers, errors = load_approved_profile_parsers(home=tmp_path)
    assert not parsers and "schema version" in errors[0]


def test_profile_interface_checked_before_sample_probe(monkeypatch):
    import yaml
    from metroliza.app.windows_candidate_profile import PROFILE
    from metroliza.parsing import declarative_parser_profiles as profiles

    payload = yaml.safe_load(PROFILE)
    payload["plugin"]["interface_version"] = False
    monkeypatch.setattr(profiles, "profile_probe", lambda *_: pytest.fail("probe ran"))
    result = profiles.validate_profile_payload(payload)
    assert not result.passed and any(check.name == "interface_version_supported" for check in result.checks)


def test_entry_point_metadata_rejected_before_loading():
    from types import SimpleNamespace

    point = SimpleNamespace(
        name="future_api", value="supplier:Plugin",
        dist=SimpleNamespace(metadata={"Metroliza-Parser-Interface": "3"}),
        load=lambda: pytest.fail("entry point loaded"),
    )
    registrations, result = factory._collect_entry_point_registrations((point,), disabled_ids=frozenset())
    assert not registrations and "interface version" in result.errors[0]


def test_frozen_catalog_and_projection_without_gui_renderers_or_optional_engines():
    import subprocess
    import sys

    code = """
import sys
sys.frozen = True
from metroliza.shared.extension_interfaces import AnalysisRequest, analyze, discover_extensions, project_section
analysis, report = discover_extensions()
result = analyze(AnalysisRequest(((1.0, 3.0),)))
assert result.method == analysis and project_section(result).extension == report
assert result.mean == 2.0
assert not {'PyQt6', 'numpy', 'pandas', 'matplotlib', 'hexafe_plotstats', 'scipy'} & sys.modules.keys()
"""
    subprocess.run([sys.executable, "-S", "-c", code], check=True, timeout=30)


@pytest.mark.parametrize("change", [{"sha256": "bad"}, {"id": "../raw"}, {"interface_version": True},
                                    {"unknown": "private"}, {"version": "private-name"}])
def test_reindexed_zip_rejects_malformed_extension_inventory(tmp_path, monkeypatch, change):
    from metroliza.app import analysis_history as history
    from metroliza.shared.extension_interfaces import discover_extensions

    output = tmp_path / "report.xlsx"
    output.write_bytes(b"fixture")
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    receipt = history.record_analysis({
        "kind": "reports", "artifacts": [output], "extensions": discover_extensions(),
    }, directory=tmp_path / "history")
    path = history.bundle_analysis(receipt, tmp_path / "result.zip")
    with ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    run = json.loads(members[history.RUN])
    run["extensions"][0].update(change)
    members[history.RUN] = json.dumps(run).encode()
    index = json.loads(members[history.INDEX])
    index["sha256"][history.RUN] = sha256(members[history.RUN]).hexdigest()
    members[history.INDEX] = json.dumps(index).encode()
    with ZipFile(path, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    assert history.verify_results_bundle(path) is history.BundleVerification.INVALID


@pytest.mark.parametrize("result", [
    replace(parsed(), meta=replace(parsed().meta, confidence=True)),
    replace(parsed(), report=replace(parsed().report, sample_number=123)),
    replace(parsed(), warnings=(pc.ParseWarning("warning", {"untyped": 1}),)),
    replace(parsed(), blocks=(replace(parsed().blocks[0], dimensions=(
        replace(parsed().blocks[0].dimensions[0], raw_line_refs=(True,)),
    )),)),
])
def test_v2_nested_fields_are_typed_before_conversion(result):
    with pytest.raises(ParseResultContractError):
        build_persistence_payload(result, source_path="sample.pdf", manifest=Supplier.manifest)


def test_unknown_or_wrong_family_cannot_run_a_different_method(monkeypatch):
    from metroliza.shared import extension_interfaces as api

    analysis, report = api.discover_extensions()
    request = api.AnalysisRequest(((1.0, 3.0),), method_id=analysis.id)
    result = api.analyze(request)
    assert api.project_section(result, report_id=report.id).extension == report
    monkeypatch.setattr(api.statistics, "mean", lambda *_: pytest.fail("ran fallback method"))
    for name in (report.id, "unreviewed", object()):
        with pytest.raises(api.ExtensionError, match="Unknown analysis") as error:
            api.analyze(replace(request, method_id=name))
        assert error.value.code == "unknown_extension"
    with pytest.raises(api.ExtensionError, match="Unknown report"):
        api.project_section(result, report_id=analysis.id)
