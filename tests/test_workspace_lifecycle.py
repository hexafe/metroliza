"""Reproduce the canonical Reports analysis from a saved workspace, without a window."""

import ast
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from metroliza.app import workspace_file
from metroliza.app.workspace_session import WorkspaceConfiguration, WorkspaceSession
from metroliza.exporting.contracts import ExportOptions, validate_export_options
from metroliza.exporting.output_publication import OutputConsent
from metroliza.reports.db import SQLiteFileBinding
from metroliza.reports.report_grouping_rules import ReportGroupRule, ReportGroupingPreset
from metroliza.shared.filter_state import FilterState
from tests.report_analysis_fixtures import build_headless_report_analysis_fixture


ROOT = Path(__file__).resolve().parents[1]


def _draft():
    return ReportGroupingPreset("Dated batches", (
        ReportGroupRule("1" * 32, "Batch A", "#336699", "Date = 2026-05-01"),
        ReportGroupRule("2" * 32, "Batch B", "#995522", "Date = 2026-05-02"),
    ))


def test_canonical_reports_selection_survives_reopen(tmp_path):
    database, _ = build_headless_report_analysis_fixture(tmp_path)
    document = tmp_path / "analysis.metroliza-workspace"
    snapshot = SimpleNamespace(source_directory=tmp_path / "source", database_file=database)
    workspace_file.write_workspace(
        document, snapshot, "reports", report_grouping_draft=_draft(),
        database_binding=SQLiteFileBinding.capture(database), report_filter=FilterState(ax_values=("X",)),
    )
    saved, unresolved, binding = workspace_file.prepare_workspace(document)
    assert not unresolved
    binding.require(database)
    assert saved.report_filter == FilterState(ax_values=("X",))
    assert saved.report_grouping_draft == _draft()


@pytest.mark.parametrize("field", ["database", "source"])
@pytest.mark.parametrize("reason", ["missing", "changed"])
def test_reopen_identifies_input_and_action_without_using_another_copy(tmp_path, field, reason):
    database = tmp_path / "measurements.sqlite"
    source = tmp_path / "reports"
    source.mkdir()
    report = source / "reading.pdf"
    database.write_bytes(b"synthetic database")
    report.write_bytes(b"synthetic report")
    document = tmp_path / "run.metroliza-workspace"
    snapshot = SimpleNamespace(source_directory=source, database_file=database)
    workspace_file.write_workspace(document, snapshot, "reports")
    original = database if field == "database" else source
    duplicate = tmp_path / "other" / original.name
    duplicate.parent.mkdir()
    (shutil.copyfile if field == "database" else shutil.copytree)(original, duplicate)
    if reason == "missing":
        original.rename(tmp_path / "moved")
    else:
        (database if field == "database" else report).write_bytes(b"edited")

    prepared = workspace_file.prepare_workspace(document)
    state, unresolved, _ = prepared
    assert unresolved == [field]
    assert getattr(state, field).local_path == str(original.resolve())
    issue, = prepared.diagnostics
    assert (issue.field, issue.name, issue.code) == (field, original.name, reason)
    assert "unchanged copy" in issue.action
    assert prepared.locations[field] is None
    assert prepared.relink({field: duplicate}).locations[field] == duplicate


@pytest.mark.parametrize("version", [1, 2])
def test_reopen_does_not_accept_changed_legacy_data_on_inode_alone(tmp_path, version):
    database = tmp_path / "reports.sqlite"
    database.write_bytes(b"original")
    document = tmp_path / "project" / "analysis.metroliza-workspace"
    document.parent.mkdir()
    snapshot = SimpleNamespace(source_directory=None, database_file=database)
    workspace_file.write_workspace(document, snapshot, "reports")
    wire = json.loads(document.read_bytes())
    wire["version"] = version
    document.write_text(json.dumps(wire), encoding="utf-8")
    assert workspace_file.read_workspace(document).database.matches(database)
    database.write_bytes(b"modified")
    assert database.stat().st_ino == wire["state"]["database"]["inode"]

    state, unresolved, _ = workspace_file.prepare_workspace(document)
    assert unresolved == ["database"]
    with pytest.raises(ValueError, match="did not match the saved database"):
        workspace_file.verify_workspace_relinks(state, {"database": database})


def _reference_session(root):
    inputs = root / "data"
    inputs.mkdir(parents=True)
    database, _ = build_headless_report_analysis_fixture(inputs)
    options = validate_export_options(ExportOptions(
        preset="full_report", export_type="scatter", generate_summary_sheet=True,
        generate_html_dashboard=True, group_analysis_level="standard", group_analysis_scope="auto",
        dashboard_visual_settings={"recipe": "colorblind_distinct"},
    ))
    config = WorkspaceConfiguration(
        "reports", str(inputs), database, _draft(), FilterState(ax_values=("X",)), options,
    )
    return WorkspaceSession(config, database_binding=SQLiteFileBinding.capture(database))


def _analysis(session, root):
    from metroliza.exporting.export_grouping_utils import prepare_grouping_dataframe
    from metroliza.exporting.export_query_service import build_export_dataframe, build_measurement_export_dataframe
    from metroliza.exporting.report_group_analysis import prepare_report_group_analysis, run_report_group_analysis
    from metroliza.reports.db import read_sql_query_result, sqlite_readonly_connection_scope
    from metroliza.reports.report_grouping_rules import ReportGroupingSource, preview_grouping_preset

    config = session.configuration
    database = config.database_file
    session.database_binding.require(database)
    query = workspace_file.workspace_filter_query(config.report_filter)
    preview = preview_grouping_preset(config.report_grouping_draft, ReportGroupingSource.capture(database, query))
    assert preview.counts == (("Batch A", 1), ("Batch B", 1))
    with sqlite_readonly_connection_scope(database) as connection:
        preview.source.begin_snapshot(connection, database, query)
        preview.source.require_snapshot(connection, query)
        selected = read_sql_query_result(database, query, connection=connection)
        rows = build_measurement_export_dataframe(build_export_dataframe(selected.rows, selected.columns))
        prepared = prepare_report_group_analysis(
            rows, prepare_grouping_dataframe(preview.assignments),
            analysis_level=config.export_options.group_analysis_level,
            requested_scope=config.export_options.group_analysis_scope,
        )
        result = run_report_group_analysis(
            prepared, alias_db_path=database, alias_connection=connection,
            group_descriptors=preview.source.group_descriptors,
        )
    session.database_binding.require(database)
    assert result.payload["status"] == "ready"
    metric, = result.payload["metric_rows"]
    assert {row["group"]: row["mean"] for row in metric["descriptive_stats"]} == {
        "Batch A": 10.01, "Batch B": 10.07,
    }
    assert len(rows) == 5 and set(rows["AX"]) == {"X"} and list(rows["MEAS"]).count(None) == 2
    # SQLite retains the original import machine's paths as provenance. Only those
    # two columns are non-portable. Include every other column and row in order.
    exported = [
        {key: value for key, value in row.items() if key not in {"FILELOC", "ABSOLUTE_PATH"}}
        for row in rows.iter_rows(as_dict=True)
    ]
    configuration = asdict(config)
    for field in ("database_file", "source_directory"):
        configuration[field] = Path(configuration[field]).relative_to(root).as_posix()
    return {"configuration": configuration, "results": asdict(result), "export_rows": exported}


def _run_document(document, operation):
    if operation == "create":
        session = _reference_session(document.parent)
        result = _analysis(session, document.parent)
        assert session.dirty
        session.save(document)
        assert not session.dirty
        return result
    prepared = workspace_file.prepare_workspace(document)
    assert not prepared.diagnostics
    session = WorkspaceSession.from_prepared(prepared)
    assert not session.dirty
    return _analysis(session, document.parent)


def _in_fresh_process(document, operation):
    program = """
from contextlib import redirect_stdout
import importlib.abc
import json
from pathlib import Path
import sys

class NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, name, *args):
        if name.partition('.')[0] == 'PyQt6':
            raise AssertionError(name)

sys.meta_path.insert(0, NoQt())
with redirect_stdout(sys.stderr):
    from tests.test_workspace_lifecycle import _run_document
    result = _run_document(Path(sys.argv[1]), sys.argv[2])
sys.stdout.write(json.dumps(result, sort_keys=True, allow_nan=False, default=lambda scalar: scalar.item()))
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", program, str(document), operation],
        cwd=document.parent.parent,
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "src"), str(ROOT)))},
        capture_output=True, text=True, timeout=45, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_closed_canonical_analysis_reproduces_here_and_under_a_different_root(tmp_path):
    document = tmp_path / "machine-a" / "analysis.metroliza-workspace"
    expected = _in_fresh_process(document, "create")
    assert expected["configuration"]["database_file"] == "data/reports.sqlite"
    assert expected["configuration"]["source_directory"] == "data"
    assert _in_fresh_process(document, "reopen") == expected

    wire = json.loads(document.read_bytes())
    assert wire["version"] == 5
    assert wire["state"]["database"]["relative_path"] == "data/reports.sqlite"
    assert str(document.parent) not in json.dumps(wire)
    assert "measurements" not in wire["state"]["report_analysis"]
    copied = shutil.copytree(document.parent, tmp_path / "machine-b") / document.name
    document.parent.rename(tmp_path / "offline")
    assert _in_fresh_process(copied, "reopen") == expected


def test_machine_specific_reference_is_reported_and_foreign_paths_require_relink(tmp_path):
    database = tmp_path / "elsewhere.sqlite"
    database.write_bytes(b"synthetic database")
    document = tmp_path / "project" / "analysis.metroliza-workspace"
    document.parent.mkdir()
    session = WorkspaceSession(WorkspaceConfiguration("reports", database_file=str(database)))
    session.save(document)
    prepared = workspace_file.prepare_workspace(document)
    issue, = prepared.diagnostics
    assert (issue.field, issue.name, issue.code) == ("database", database.name, "machine_specific")
    assert issue.action and not issue.requires_relink

    wire = json.loads(document.read_bytes())
    foreign = "/other/elsewhere.sqlite" if os.name == "nt" else r"C:\other\elsewhere.sqlite"
    wire["state"]["database"]["path"] = foreign
    document.write_text(json.dumps(wire), encoding="utf-8")
    local = shutil.copyfile(database, document.parent / database.name)
    moved = workspace_file.prepare_workspace(document)
    issue, = moved.diagnostics
    assert issue.name == database.name and issue.code == "machine_specific" and issue.requires_relink
    assert moved.database is moved.database_binding is None
    with pytest.raises(ValueError, match="Relink"):
        WorkspaceSession.from_prepared(moved)
    session = WorkspaceSession.from_prepared(moved.relink({"database": local}))
    assert session.dirty and session.configuration.database_file == str(local)
    session.save(document.parent / "portable.metroliza-workspace")
    assert not session.dirty and not workspace_file.prepare_workspace(session.filename).diagnostics


def test_dirty_state_and_recovery_follow_atomic_publication(tmp_path, monkeypatch):
    from metroliza.exporting import output_publication

    session = _reference_session(tmp_path)
    document = session.save(tmp_path / "analysis.metroliza-workspace")
    previous = document.read_bytes()
    original = session.configuration
    assert not session.dirty
    for field, change in (
        ("page", "home"), ("source_directory", None), ("report_filter", workspace_file.REPORT_NOK_FILTER),
        ("report_grouping_draft", replace(_draft(), name="Revised")),
        ("export_options", replace(original.export_options, hide_ok_results=True)),
    ):
        session.update(**{field: change})
        assert session.dirty
        session.update(**{field: getattr(original, field)})
        assert not session.dirty
    session.update(report_filter=FilterState(ax_values=("Y",)))
    with pytest.raises(ValueError, match="separate"):
        session.save_recovery(document)
    recovery = session.save_recovery(tmp_path / "recovery.metroliza-workspace")
    assert session.dirty and session.filename == document and document.read_bytes() == previous
    assert WorkspaceSession.from_prepared(workspace_file.prepare_workspace(recovery)).configuration == session.configuration
    consent = OutputConsent.for_path(document)
    staged = []

    def interrupt(temporary, destination):
        assert destination == document and temporary.parent == document.parent
        assert workspace_file.read_workspace(temporary).report_filter == session.configuration.report_filter
        staged.append(temporary)
        raise InterruptedError("interrupted atomic replace")

    with monkeypatch.context() as patch:
        patch.setattr(output_publication.os, "replace", interrupt)
        with pytest.raises(InterruptedError, match="interrupted atomic replace"):
            session.save(consents=(consent,))
    assert len(staged) == 1 and not staged[0].exists()
    assert session.dirty and document.read_bytes() == previous
    assert WorkspaceSession.from_prepared(workspace_file.prepare_workspace(document)).configuration == original
    session.save(consents=(OutputConsent.for_path(document),))
    assert not session.dirty
    assert WorkspaceSession.from_prepared(workspace_file.prepare_workspace(document)).configuration == session.configuration


def test_edits_made_while_saving_remain_dirty(tmp_path, monkeypatch):
    session = WorkspaceSession()
    assert not session.dirty
    session.update(page="reports")
    publish = workspace_file.publish_output

    def edit_while_saving(*args, **kwargs):
        session.update(page="home")
        return publish(*args, **kwargs)

    monkeypatch.setattr(workspace_file, "publish_output", edit_while_saving)
    document = session.save(tmp_path / "session.metroliza-workspace")
    assert workspace_file.read_workspace(document).page == "reports"
    assert session.dirty and session.configuration.page == "home"
    session.update(page="reports")
    assert not session.dirty


@pytest.mark.parametrize("damage", [
    "unknown", "credentials", "fallback", "wrong_type", "empty_axis", "query", "external_target",
])
def test_invalid_analysis_cannot_silently_change_settings_or_access_inputs(tmp_path, monkeypatch, damage):
    document = _reference_session(tmp_path).save(tmp_path / "analysis.metroliza-workspace")
    wire = json.loads(document.read_bytes())
    analysis = wire["state"]["report_analysis"]
    if damage == "unknown":
        analysis["export"]["extra"] = True
    elif damage == "credentials":
        analysis["export"]["dashboard_visual_settings"]["credentials"] = "private"
    elif damage == "fallback":
        analysis["export"]["preset"] = "unknown"
    elif damage == "wrong_type":
        analysis["export"]["hide_ok_results"] = 0
    elif damage == "empty_axis":
        analysis["filter"]["ax_values"] = [" "]
    elif damage == "external_target":
        analysis["export"]["export_target"] = "google_sheets_drive_convert"
    else:
        analysis["filter"]["sql"] = "private"
    document.write_text(json.dumps(wire), encoding="utf-8")
    monkeypatch.setattr(workspace_file, "_fingerprint", lambda *_a, **_kw: pytest.fail("examined an input"))
    with pytest.raises(ValueError, match="supported Metroliza workspace"):
        workspace_file.prepare_workspace(document)


def test_workspace_shell_uses_the_application_contracts():
    """Keep parsing, verified selection, recents and the clean baseline out of Qt."""
    ui = ROOT / "src/metroliza/ui"
    imports = set()
    for module in ("workspace_files", "workspace_context", "recent_locations", "main_window"):
        tree = ast.parse((ui / f"{module}.py").read_text(encoding="utf-8"))
        if module == "main_window":
            # Do not constrain unrelated commands in the same window.
            tree.body = [
                node for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) or (
                    isinstance(node, ast.FunctionDef) and ("workspace" in node.name or "recent" in node.name)
                )
            ]
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imports.update((node.module, name.name) for name in node.names)
                assert node.module not in {"json", "hashlib"} or module == "main_window"
            if isinstance(node, ast.Import):
                assert not {name.name for name in node.names} & {"json", "hashlib"}
            if isinstance(node, ast.ClassDef):
                assert node.name not in {"WorkspaceSession", "SavedWorkspace", "RecentLocations", "WorkspaceConfiguration"}
            if isinstance(node, ast.FunctionDef):
                assert node.name not in {"read_workspace", "prepare_workspace", "verify_workspace_relinks", "is_dirty"}
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"read_bytes", "read_text", "write_bytes", "write_text", "loads", "dumps"}
                if isinstance(node.ctx, ast.Store):
                    assert "dirty" not in node.attr.lower() and node.attr != "_saved"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in {"relative_path", "report_analysis", "digest", "inode"}
    assert {
        ("metroliza.app.workspace_file", "prepare_workspace"),
        ("metroliza.app.workspace_session", "WorkspaceSession"),
        ("metroliza.app.workspace_session", "save_workspace"),
        ("metroliza.app.recent_locations", "RecentLocations"),
    } <= imports
