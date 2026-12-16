"""Compatibility of historical parsers and extension evidence across releases."""
from contextlib import closing
from dataclasses import replace
import json
import sqlite3

import pytest

from metroliza.app import analysis_history as history, evidence_bundle as bundle
from metroliza.parsing import parser_plugin_contracts as pc, report_parser_factory as factory
from metroliza.parsing.parse_result_v2_persistence import (
    ParseResultContractError, build_persistence_payload, persist_parse_result_v2,
)
from metroliza.parsing.parser_plugin_validation import validate_plugin_contract
from metroliza.parsing.parser_profile_handoff import _shareable_repair_check
from metroliza.shared import extension_interfaces as api
from tests.test_extension_interfaces import Supplier, parsed


class Legacy(Supplier):
    manifest = pc.PluginManifest("supplier", "Supplier", "1.2.3", ("pdf",))

    def parse_to_v2(self):
        result = parsed()
        return replace(result, report=replace(result.report, reference=None, report_date=None, sample_number=None))


def _import(tmp_path, result, manifest):
    source = tmp_path / "sample.pdf"
    source.write_bytes(b"fixture")
    database = tmp_path / "reports.sqlite"
    assert persist_parse_result_v2(result, source_path=source, database=str(database), manifest=manifest) > 0
    with closing(sqlite3.connect(database)) as db:
        return db.execute("SELECT ax, meas, raw_measurement_json FROM report_measurements ORDER BY row_order").fetchall()


def test_v1_python_plugin_defaults_import_but_strict_producer_must_supply_text(tmp_path):
    report = validate_plugin_contract(Legacy, parse_invoker=lambda parser: parser.parse_to_v2())
    assert report.passed
    result = Legacy("sample.pdf", ":memory:").parse_to_v2()
    assert _import(tmp_path, result, Legacy.manifest)[0][:2] == ("X", 1.0)
    strict = replace(Legacy.manifest, interface_version=2)
    with pytest.raises(ParseResultContractError):
        build_persistence_payload(result, source_path="sample.pdf", manifest=strict)


@pytest.mark.parametrize("value,stored", [
    ("not measured", None), ("1.25", 1.25), (float("inf"), float("inf")), (float("nan"), None),
])
def test_unstated_v1_measurement_preserves_original_sqlite_behavior(tmp_path, value, stored):
    result = parsed(value)
    payload = build_persistence_payload(result, source_path="sample.pdf", manifest=Legacy.manifest)
    assert payload.measurements[0]["meas"] is value
    assert _import(tmp_path, result, Legacy.manifest)[0][1] == stored


def test_v1_list_sequences_import_with_raw_provenance(tmp_path):
    result = parsed()
    block = result.blocks[0]
    row = replace(block.dimensions[0], raw_tokens=["X", "1"], raw_line_refs=[7])
    result = replace(result, blocks=[replace(block, dimensions=[row], header_raw=["Width"])])
    raw = json.loads(_import(tmp_path, result, replace(Legacy.manifest, interface_version=1))[0][2])
    assert raw["raw_tokens"] == ["X", "1"] and raw["raw_line_refs"] == [7]


def test_profile_without_axis_group_imports_v1_only(tmp_path):
    from metroliza.app.windows_candidate_profile import _prepare_inputs
    from metroliza.parsing import declarative_parser_profiles as profiles

    path, _, sample = _prepare_inputs(tmp_path / "input")
    payload = profiles.load_profile_payload(path)
    block = payload["extraction"]["blocks"][0]
    block["pattern"] = block["pattern"].replace("(?P<axis_code>", "(?:")
    assert profiles.validate_profile_payload(payload, sample_paths=(sample,)).passed
    parser = profiles.build_parser_class_from_profile(payload)
    result = parser(str(sample), ":memory:").parse_to_v2()
    assert [row[0] for row in _import(tmp_path, result, parser.manifest)] == ["", ""]
    payload["plugin"]["interface_version"] = 2
    assert profiles.validate_profile_payload(payload).passed
    assert not profiles.validate_profile_payload(payload, sample_paths=(sample,)).passed


def test_v2_accepted_by_authoring_registry_and_entry_point(monkeypatch):
    from types import SimpleNamespace

    class Strict(Legacy):
        manifest = replace(Legacy.manifest, interface_version=2)

    assert validate_plugin_contract(Strict, parse_invoker=lambda _: parsed()).passed
    point = SimpleNamespace(name="strict", value="supplier:Strict",
                            dist=SimpleNamespace(metadata={"Metroliza-Parser-Interface": "2"}), load=lambda: Strict)
    monkeypatch.setattr(factory, "_ENTRY_POINT_LOAD_CACHE", {})
    registrations, result = factory._collect_entry_point_registrations((point,), disabled_ids=frozenset())
    assert not result.errors and registrations[0].manifest.interface_version == 2
    with pytest.raises(ValueError, match="interface version"):
        build_persistence_payload(parsed(), source_path="sample.pdf", manifest=replace(Strict.manifest, interface_version=3))


@pytest.mark.parametrize("result,code", [
    (replace(parsed(), blocks=()), "parse_result_has_measurements"),
    (replace(parsed(), meta=replace(parsed().meta, plugin_id="wrong")), "parse_result_plugin_id_matches_manifest"),
    (replace(parsed(), errors=(pc.ParseError("broken", "blocked"),)), "parse_result_no_blocking_errors"),
])
def test_repair_keeps_specific_and_expected_row_failures(tmp_path, result, code):
    expected = tmp_path / "expected.csv"
    expected.write_text(
        "sample_file,reference,report_date,sample_number,block_index,header_normalized,axis_code,"
        "nominal,tol_plus,tol_minus,bonus,measured,deviation,out_of_tolerance\n"
        "sample.pdf,REF,2026-01-01,001,0,Width,X,1,0.1,-0.1,,99,0,0\n"
    )
    report = validate_plugin_contract(Legacy, parse_invoker=lambda _: result, expected_results_ref=expected)
    failed = {_shareable_repair_check(c.name) for c in report.checks if not c.passed}
    assert code in failed
    assert any(name.startswith("expected_results_row_") for name in failed)


@pytest.mark.parametrize("code", ["interface_version_supported", "unsupported_interface"])
def test_interface_diagnostics_survive_repair_projection(code):
    assert _shareable_repair_check(code) == code


def test_nonliteral_versions_checked_after_import_before_registration(tmp_path):
    for name, version in (("current", 1), ("future", 3)):
        (tmp_path / f"{name}.py").write_text(
            "from metroliza.parsing.parser_plugin_contracts import BaseReportParserPlugin, PluginManifest\n"
            f"API = {version}\n"
            "class Dynamic(BaseReportParserPlugin):\n"
            f"    manifest = PluginManifest('{name}', 'Dynamic', '1', ('pdf',), interface_version=API)\n"
            "    def __init__(self, path, database=None, **kwargs): pass\n"
            "    @classmethod\n    def probe(cls, source, context): raise AssertionError\n"
            "    def parse_to_v2(self): pass\n"
            "    @staticmethod\n    def to_legacy_blocks(result): pass\n"
        )
    registrations, result = factory._collect_python_path_registrations((str(tmp_path),), disabled_ids=frozenset())
    assert [reg.plugin_id for reg in registrations] == ["current"]
    assert len(result.errors) == 1 and "interface version" in result.errors[0]


@pytest.mark.parametrize("alias", ["supplier", "alias"])
def test_registered_manifest_copies_capabilities(monkeypatch, alias):
    captured = {}
    monkeypatch.setattr(factory, "_commit_parser_registration", lambda **kwargs: captured.update(kwargs))
    source = replace(Legacy.manifest, capabilities={"ocr": True})
    factory.register_parser(alias, Legacy, manifest=source)
    source.capabilities.clear()
    assert captured["manifest"].capabilities == {"ocr": True}


def _receipt(tmp_path, monkeypatch, extensions):
    monkeypatch.setattr(history, "history_recording_enabled", lambda: True)
    output = tmp_path / "report.xlsx"
    output.write_bytes(b"fixture")
    return history.record_analysis({"kind": "reports", "artifacts": [output], "extensions": extensions},
                                   directory=tmp_path / "history")


def test_later_catalog_is_informational_for_existing_zip_and_receipt(tmp_path, monkeypatch, caplog):
    import logging

    original = api.discover_extensions()
    receipt = _receipt(tmp_path, monkeypatch, original)
    archive = history.bundle_analysis(receipt, tmp_path / "original.zip")
    later = replace(original[0], version="2.0.0", sha256="d" * 64, assumptions=("Revised",))
    monkeypatch.setattr(api, "discover_extensions", lambda: (later, original[1]))
    with caplog.at_level(logging.INFO):
        assert history.verify_results_bundle(archive) is history.BundleVerification.VERIFIED
    assert "different from current build" in caplog.text
    assert bundle.has_bundle_identity(receipt)
    assert "different from current build" in history.plan_results_bundle(receipt).preview
    assert history.verify_results_bundle(history.bundle_analysis(receipt, tmp_path / "again.zip")) is (
        history.BundleVerification.VERIFIED
    )


@pytest.mark.parametrize("bad", [True, False])
def test_receipt_marks_incomplete_inventory_without_losing_verified_outputs(tmp_path, monkeypatch, bad):
    good = api.discover_extensions()[0]
    extra = ([api.Extension("parser", "../private", "1", "broken"), object()] if bad else
             [api.Extension("parser", f"p{i}", "1", None) for i in range(256)])
    receipt = _receipt(tmp_path, monkeypatch, [good, *extra])
    assert receipt["extensions"][0]["id"] == good.id
    assert len(receipt["extensions"]) <= 256
    assert receipt["extension_issues"] == ({"invalid_rows": [2, 3]} if bad else {"truncated": True})
    assert "private" not in json.dumps(receipt)
    assert bundle.has_bundle_identity(receipt)
    assert "incomplete" in history.plan_results_bundle(receipt).preview.lower()
    assert history.verify_results_bundle(history.bundle_analysis(receipt, tmp_path / "report.zip")) is (
        history.BundleVerification.VERIFIED
    )


def test_invalid_snapshot_interface_is_marked_instead_of_becoming_unknown(tmp_path, monkeypatch):
    from metroliza.exporting.report_export_context import parser_extensions_from_snapshot

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE parsed_reports(id INTEGER PRIMARY KEY, parser_id, parser_version, raw_report_json)")
        db.execute("CREATE TEMP TABLE selected(REPORT_ID, PARSER_ID)")
        db.executemany("INSERT INTO parsed_reports VALUES(?, 'p', '1', ?)",
                       [(1, '{}'), (2, '{"parser_interface_version":true}'), (3, 'broken')])
        db.execute("INSERT INTO selected SELECT id,parser_id FROM parsed_reports")
        receipt = _receipt(tmp_path, monkeypatch, parser_extensions_from_snapshot(db, "selected"))
    assert receipt["extension_issues"]["invalid_rows"]
    assert len(receipt["extensions"]) == 1 and receipt["extensions"][0]["interface_version"] is None


def test_packed_group_extrema_do_not_scan_in_python(monkeypatch):
    import numpy as np
    from metroliza.analytics.group_analysis_service import _pooled_descriptive_stats

    monkeypatch.setattr(api, "min", lambda *_: pytest.fail("Python min on packed samples"), raising=False)
    monkeypatch.setattr(api, "max", lambda *_: pytest.fail("Python max on packed samples"), raising=False)
    data = {"a": np.array([3., 1.]), "b": np.array([2.])}
    assert _pooled_descriptive_stats(data) == {"n": 3, "min": 1., "max": 3., "mean": 2., "std": 1.}
    with pytest.raises(api.ExtensionError, match="finite"):
        api.analyze(api.AnalysisRequest(((np.array([np.nan]).tobytes()),)))


def test_original_five_field_receipt_is_portable_under_later_catalog(tmp_path, monkeypatch):
    original = api.discover_extensions()
    receipt = _receipt(tmp_path, monkeypatch, original)
    for row in receipt["extensions"]:
        row.pop("identity_sha256", None)
        assert set(row) == {"kind", "id", "version", "interface_version", "sha256"}
    monkeypatch.setattr(api, "discover_extensions", lambda: ())
    assert bundle.has_bundle_identity(receipt)
    path = history.bundle_analysis(receipt, tmp_path / "historical.zip")
    assert history.verify_results_bundle(path) is history.BundleVerification.VERIFIED
    receipt["extensions"][0]["sha256"] = "a" * 64
    assert not bundle.has_bundle_identity(receipt)


@pytest.mark.parametrize("change", [{"sha256": "a" * 64}, {"version": "2.1.0"}, {"identity_sha256": "b" * 64}])
def test_recorded_identity_cannot_be_substituted_after_catalog_change(tmp_path, monkeypatch, change):
    receipt = _receipt(tmp_path, monkeypatch, api.discover_extensions())
    monkeypatch.setattr(api, "discover_extensions", lambda: ())
    assert bundle.has_bundle_identity(receipt)
    receipt["extensions"][0].update(change)
    assert not bundle.has_bundle_identity(receipt)


def test_damaged_only_inventory_is_shareable_without_private_diagnostics(tmp_path, monkeypatch):
    receipt = _receipt(tmp_path, monkeypatch, [api.Extension("parser", "invalid private id", "1", [])])
    assert receipt["extension_issues"] == {"invalid_rows": [1]}
    assert receipt["extensions"] == []
    plan = history.plan_results_bundle(receipt)
    assert "invalid private id" not in plan.preview
    assert "incomplete" in plan.preview
    receipt["extension_issues"]["private"] = "arbitrary"
    assert not bundle.has_bundle_identity(receipt)


def test_packed_fallback_preserves_finite_extremes_without_numpy(monkeypatch):
    from array import array
    import sys

    monkeypatch.setitem(sys.modules, "numpy", None)
    packed = array("d", [-1.5e308, 1.5e308]).tobytes()
    result = api.analyze(api.AnalysisRequest((b"", packed)))
    assert (result.min, result.mean, result.max, result.std) == (-1.5e308, 0., 1.5e308, None)
    with pytest.raises(api.ExtensionError, match="finite"):
        api.analyze(api.AnalysisRequest((array("d", [float("inf")]).tobytes(),)))


def test_snapshot_uses_distinct_indexed_report_ids_and_checks_each_parser():
    from metroliza.exporting.report_export_context import parser_extensions_from_snapshot

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE parsed_reports(id INTEGER PRIMARY KEY, parser_id, parser_version, raw_report_json)")
        db.executemany("INSERT INTO parsed_reports VALUES(?, 'p', ?, '{}')", [(1, "1"), (2, "2"), (3, "3")])
        db.execute("CREATE TEMP TABLE selected(REPORT_ID INTEGER, PARSER_ID TEXT)")
        db.executemany("INSERT INTO selected VALUES(?, ?)", [(1, "other"), (1, "p"), (2, "wrong")] * 200)
        unindexed = parser_extensions_from_snapshot(db, "selected")
        assert [row.version for row in unindexed] == ["1"]
        db.execute("CREATE INDEX temp.selected_report_idx ON selected(REPORT_ID)")
        statements = []
        db.set_trace_callback(statements.append)
        assert parser_extensions_from_snapshot(db, "selected") == unindexed
        query, = [sql for sql in statements if "FROM main.parsed_reports AS p" in sql]
        plan = list(db.execute("EXPLAIN QUERY PLAN " + query))
        assert any("COVERING INDEX selected_report_idx" in row[-1] for row in plan)
