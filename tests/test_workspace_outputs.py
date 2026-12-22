"""Saved workspace relinking and bundled outputs from private run history."""

from contextlib import closing
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import os
import shutil
import sqlite3
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from metroliza.app.analysis_history import (
    AnalysisListing, analysis_is_stale, bundle_analysis, capture_source_stamp,
    load_recent_analyses, recent_analyses,
    record_analysis, result_still_matches,
)
from metroliza.app.workspace_file import (
    WorkspaceLocation, read_workspace, verify_workspace_relinks, write_workspace,
)
from metroliza.reports.db import SQLiteFileBinding
from metroliza.reports.report_grouping_rules import ReportGroupRule, ReportGroupingPreset
from metroliza.shared.file_identity import volume_and_file
from metroliza.ui.workspace_context import WorkspaceSnapshot


def test_saved_workspace_matches_unchanged_copy_and_refuses_same_name_replacement(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    (source / "sample.pdf").write_bytes(b"REPORT ORIGINAL")
    database = tmp_path / "source.sqlite"
    database.write_bytes(b"DATABASE")
    project = tmp_path / "project"
    project.mkdir()
    location = project / "report.metroliza-workspace"
    write_workspace(location, WorkspaceSnapshot(1, str(source), str(database)), "reports")
    saved = read_workspace(location)
    wire = json.loads(location.read_bytes())
    assert wire["version"] == 3
    assert wire["state"]["source"]["path"] == str(source.resolve())
    assert wire["state"]["database"]["path"] == str(database.resolve())
    assert saved.report_grouping_draft is None

    moved_directory = shutil.copytree(source, tmp_path / "elsewhere")
    moved_database = tmp_path / "copy.sqlite"
    shutil.copyfile(database, moved_database)
    assert saved.page == "reports"
    assert saved.source.matches(moved_directory)
    assert saved.database.matches(moved_database)

    (moved_directory / "sample.pdf").write_bytes(b"REPORT MODIFIED")
    moved_database.write_bytes(b"DIFFERENT")
    assert not saved.source.matches(moved_directory)
    assert not saved.database.matches(moved_database)


def test_new_workspace_checks_same_path_content_with_absolute_locations(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    report = source / "sample.pdf"
    report.write_bytes(b"REPORT ORIGINAL")
    database = tmp_path / "reports.sqlite"
    database.write_bytes(b"DATABASE ORIGINAL")
    documents = tmp_path / "documents"
    documents.mkdir()
    document = documents / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, str(source), str(database)), "reports")

    saved = read_workspace(document)
    assert saved.source.local_path == str(source.resolve())
    assert saved.database.local_path == str(database.resolve())
    assert saved.source.matches(source)
    assert saved.database.matches(database)
    database_inode = database.stat().st_ino
    source_inode = source.stat().st_ino

    report.write_bytes(b"REPORT REPLACED")
    database.write_bytes(b"DATABASE REPLACED")
    assert database.stat().st_ino == database_inode
    assert source.stat().st_ino == source_inode
    assert not saved.source.matches(source)
    assert not saved.database.matches(database)


def _rule_draft():
    return ReportGroupingPreset("Sample groups", (
        ReportGroupRule("2" * 32, "First", "#aAbB99", 'Reference = "001"'),
        ReportGroupRule("1" * 32, "Second", "#778899", 'Reference = "1"'),
    ))


def test_saved_workspace_embeds_only_the_versioned_ordered_rule_definition(tmp_path):
    database = tmp_path / "source.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    snapshot = WorkspaceSnapshot(1, None, str(database))
    project = tmp_path / "project"
    project.mkdir()
    output = project / "grouping.metroliza-workspace"
    draft = _rule_draft()
    with pytest.raises(ValueError, match="Select the Reports database"):
        write_workspace(output, snapshot, "reports", report_grouping_draft=draft)
    write_workspace(output, snapshot, "reports", report_grouping_draft=draft,
                    database_binding=SQLiteFileBinding.capture(database))

    saved = read_workspace(output)
    assert saved.report_grouping_draft == draft
    assert saved.database.matches(database)
    wire = json.loads(output.read_bytes())
    assert wire["version"] == 3
    assert set(wire["state"]) == {"page", "source", "database", "report_grouping_draft"}
    embedded = wire["state"]["report_grouping_draft"]
    assert embedded["version"] == 2
    assert embedded["policy"] == {"overlap": "reject", "unassigned": "confirm_population"}
    assert [item["id"] for item in embedded["groups"]] == ["2" * 32, "1" * 32]
    assert set(embedded["groups"][0]) == {"id", "label", "color", "expression", "filter"}
    assert embedded["groups"][0]["filter"]["expression"]["values"] == ["001"]
    assert str(database) not in json.dumps(embedded)

    # Older workspaces embedded v1 definitions. Opening one must never rewrite it.
    embedded["version"] = 1
    del embedded["policy"]
    legacy = json.dumps(wire).encode()
    output.write_bytes(legacy)
    assert read_workspace(output).report_grouping_draft == draft
    assert output.read_bytes() == legacy


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("change", ["future", "nested_future", "tampered_rule", "duplicate", "missing_database"])
def test_workspace_rejects_incompatible_or_ambiguous_drafts(tmp_path, version, change):
    database = tmp_path / "source.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    project = tmp_path / "project"
    project.mkdir()
    output = project / "grouping.metroliza-workspace"
    write_workspace(output, WorkspaceSnapshot(1, None, str(database)), "reports", report_grouping_draft=_rule_draft(),
                    database_binding=SQLiteFileBinding.capture(database))
    payload = json.loads(output.read_bytes())
    payload["version"] = version
    if change == "future":
        payload["version"] = 5
    elif change == "nested_future":
        payload["state"]["report_grouping_draft"]["version"] = 99
    elif change == "tampered_rule":
        payload["state"]["report_grouping_draft"]["groups"][0]["expression"] = 'Reference = "1"'
    elif change == "missing_database":
        payload["state"]["database"] = None
    raw = json.dumps(payload)
    if change == "duplicate":
        raw = raw.replace('"id":', '"id": "bad", "id":', 1)
    output.write_text(raw, encoding="utf-8")

    with pytest.raises(ValueError, match="supported Metroliza workspace|grouping draft is invalid"):
        read_workspace(output)


@pytest.mark.parametrize("analysis", [
    None,
    {"filter": {}},
    {"filter": {"status_code_values": ["ok"]}},
    {"filter": {"status_code_values": ["nok"], "expression_text": "private"}},
    {"filter": {"status_code_values": ["nok"]}, "credentials": "private"},
])
def test_v4_rejects_unsupported_filter_settings_before_fingerprinting(tmp_path, monkeypatch, analysis):
    from metroliza.app import workspace_file

    database = tmp_path / "source.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    output = tmp_path / "session.metroliza-workspace"
    write_workspace(output, WorkspaceSnapshot(1, None, str(database)), "reports")
    payload = json.loads(output.read_bytes())
    payload["version"] = 4
    payload["state"]["report_analysis"] = analysis
    output.write_text(json.dumps(payload), encoding="utf-8")

    def forbid_fingerprint(*_args, **_kwargs):
        pytest.fail("Unsupported analysis settings reached source fingerprinting")

    monkeypatch.setattr(workspace_file, "_fingerprint", forbid_fingerprint)
    with pytest.raises(ValueError, match="not a supported Metroliza workspace") as error:
        workspace_file.prepare_workspace(output)
    assert "private" not in str(error.value.__cause__)


def test_workspace_filter_cannot_be_saved_without_its_approved_database(tmp_path):
    from metroliza.shared.filter_state import FilterState

    database = tmp_path / "source.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    output = tmp_path / "session.metroliza-workspace"
    snapshot = WorkspaceSnapshot(1, None, str(database))
    write_workspace(output, snapshot, "reports")
    previous = output.read_bytes()
    with pytest.raises(ValueError, match="Select the Reports database again before saving its filter"):
        write_workspace(output, snapshot, "reports", report_filter=FilterState(status_code_values=("nok",)))
    with pytest.raises(ValueError, match="Only NOK measurements filter"):
        write_workspace(output, snapshot, "reports", report_filter=FilterState(status_code_values=("ok",)),
                        database_binding=SQLiteFileBinding.capture(database))
    assert output.read_bytes() == previous


@pytest.mark.parametrize("journal_mode", ("delete", "wal"))
def test_workspace_v4_keeps_previous_file_after_in_place_sqlite_commit(tmp_path, monkeypatch, journal_mode):
    from metroliza.app import workspace_file
    from metroliza.exporting.output_publication import OutputConsent
    from metroliza.reports.db import DatabaseSourceChanged
    from metroliza.shared.filter_state import FilterState

    database = tmp_path / "source.sqlite"
    output = tmp_path / "session.metroliza-workspace"
    with closing(sqlite3.connect(database)) as connection:
        pragma = "PRAGMA journal_mode=WAL" if journal_mode == "wal" else "PRAGMA journal_mode=DELETE"
        assert connection.execute(pragma).fetchone() == (journal_mode,)
        with connection:
            connection.execute("CREATE TABLE changes(text TEXT)")
        snapshot = WorkspaceSnapshot(1, None, str(database))
        binding = SQLiteFileBinding.capture(database)
        filter_state = FilterState(status_code_values=("nok",))
        write_workspace(output, snapshot, "reports", database_binding=binding, report_filter=filter_state)
        previous = output.read_bytes()
        publish = workspace_file.publish_output

        def publish_after_commit(*args, **kwargs):
            with connection:
                connection.execute("INSERT INTO changes VALUES ('same inode')")
            assert SQLiteFileBinding.capture(database) == binding
            return publish(*args, **kwargs)

        monkeypatch.setattr(workspace_file, "publish_output", publish_after_commit)
        with pytest.raises(DatabaseSourceChanged, match="database changed"):
            write_workspace(output, snapshot, "home", consents=(OutputConsent.for_path(output),),
                            database_binding=binding, report_filter=filter_state)
        assert output.read_bytes() == previous


def test_portable_workspace_reopens_unchanged_copy_with_grouping_draft(tmp_path):
    project = tmp_path / "original"
    source = project / "inputs" / "Zażółć reporty"
    source.mkdir(parents=True)
    (source / "sample.pdf").write_bytes(b"SYNTHETIC REPORT")
    database = project / "reports.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = project / "run.metroliza-workspace"
    binding = SQLiteFileBinding.capture(database)
    write_workspace(document, WorkspaceSnapshot(1, str(source), str(database)), "reports",
                    report_grouping_draft=_rule_draft(), database_binding=binding)

    wire = json.loads(document.read_bytes())
    assert wire["version"] == 3
    assert wire["state"]["source"]["relative_path"] == "inputs/Zażółć reporty"
    assert wire["state"]["database"]["relative_path"] == "reports.sqlite"
    assert "path" not in wire["state"]["source"] and "path" not in wire["state"]["database"]
    assert str(project.resolve()) not in document.read_text(encoding="utf-8")
    copied = shutil.copytree(project, tmp_path / "copied")
    copied_document = copied / document.name
    assert copied_document.read_bytes() == document.read_bytes()

    reopened = read_workspace(copied_document)
    assert reopened.page == "reports"
    assert reopened.report_grouping_draft == _rule_draft()
    copied_source = copied / source.relative_to(project)
    copied_database = copied / database.name
    assert reopened.source.path == str(copied_source.resolve())
    assert reopened.database.path == str(copied_database.resolve())
    assert reopened.source.matches(reopened.source.path)
    assert reopened.database.matches(reopened.database.path)

    (copied_source / "sample.pdf").write_bytes(b"EDITED REPORT")
    copied_database.write_bytes(b"EDITED DATABASE")
    assert not reopened.source.matches(reopened.source.path)
    assert not reopened.database.matches(reopened.database.path)



@pytest.mark.parametrize(("with_grouping", "with_filter"), [(True, False), (False, True), (True, True)])
def test_workspace_relink_service_can_open_and_validate_without_qt(tmp_path, with_grouping, with_filter):
    from metroliza.shared.filter_state import FilterState

    source = tmp_path / "input"
    source.mkdir()
    (source / "sample.pdf").write_bytes(b"SYNTHETIC REPORT")
    database = tmp_path / "reports.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, str(source), str(database)), "reports",
                    report_grouping_draft=_rule_draft() if with_grouping else None,
                    database_binding=SQLiteFileBinding.capture(database),
                    report_filter=FilterState(status_code_values=("nok",)) if with_filter else None)
    moved_source = source.rename(tmp_path / "moved-input")
    moved_database = database.rename(tmp_path / "moved.sqlite")
    wrong_database = tmp_path / "unmatched.sqlite"
    wrong_database.write_bytes(b"DIFFERENT SYNTHETIC DATABASE")

    program = '''import importlib.abc
from pathlib import Path
import sys

class NoQt(importlib.abc.MetaPathFinder):
    def find_spec(self, name, *args):
        if name == 'PyQt6' or name.startswith('PyQt6.'):
            raise AssertionError(f'Qt import attempted: {name}')

sys.meta_path.insert(0, NoQt())
from metroliza.app.workspace_file import prepare_workspace, verify_workspace_relinks
from metroliza.shared.filter_state import FilterState

document, source, database, wrong_database = map(Path, sys.argv[1:5])
workspace, missing, binding = prepare_workspace(document)
assert missing == ['source', 'database']
assert binding is None
assert (workspace.report_grouping_draft is not None) == (sys.argv[5] == 'True')
expected_filter = FilterState(status_code_values=('nok',)) if sys.argv[6] == 'True' else None
assert workspace.report_filter == expected_filter
try:
    verify_workspace_relinks(workspace, {'source': source, 'database': wrong_database})
except ValueError as exc:
    assert 'did not match the saved database' in str(exc)
else:
    raise AssertionError('The workspace service accepted a changed database')

selection = {'source': source, 'database': database}
verified, state, binding = verify_workspace_relinks(workspace, selection)
assert verified == {'source': source, 'database': database}
assert state is workspace
assert binding is not None and binding.identity is not None
binding.require(database)
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    result = subprocess.run(
        [sys.executable, "-B", "-c", program, str(document), str(moved_source),
         str(moved_database), str(wrong_database), str(with_grouping), str(with_filter)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def _relink_workspace(tmp_path, *, source=True, database=True):
    """Save a workspace and return it with unchanged copies to use as relink choices."""
    original_source = tmp_path / "input"
    original_source.mkdir()
    (original_source / "sample.pdf").write_bytes(b"SYNTHETIC REPORT")
    original_database = tmp_path / "reports.sqlite"
    original_database.write_bytes(b"SYNTHETIC DATABASE")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(
        1, str(original_source) if source else None, str(original_database) if database else None,
    ), "reports")
    copied_source = shutil.copytree(original_source, tmp_path / "copied-input")
    copied_database = shutil.copyfile(original_database, tmp_path / "copied.sqlite")
    return read_workspace(document), copied_source, Path(copied_database)


def _forbid_fingerprints(monkeypatch):
    from metroliza.app import workspace_file

    def unexpected(*_args, **_kwargs):
        raise AssertionError("A fingerprint was read for an invalid relink selection.")

    monkeypatch.setattr(workspace_file, "_match_location", unexpected)
    monkeypatch.setattr(workspace_file, "_fingerprint", unexpected)


@pytest.mark.parametrize("build, message", [
    pytest.param(lambda source, database: {"database": database}, "Choose the source", id="omitted-source"),
    pytest.param(lambda source, database: {"source": source}, "Choose the database", id="omitted-database"),
    pytest.param(lambda source, database: {"source": None, "database": database},
                 "Choose the source", id="none-source"),
    pytest.param(lambda source, database: {"source": source, "database": None},
                 "Choose the database", id="none-database"),
    pytest.param(lambda source, database: {"source": source, "database": ""},
                 "Choose the database", id="empty-database"),
    pytest.param(lambda source, database: {"source": 1, "database": database},
                 "source location must be a path", id="non-path-source"),
    pytest.param(lambda source, database: {"source": source, "database": database, "page": source},
                 "Unsupported relink field: 'page'", id="unsupported-key"),
])
def test_workspace_relink_rejects_an_invalid_selection_before_reading_files(
    tmp_path, monkeypatch, build, message,
):
    workspace, source, database = _relink_workspace(tmp_path)
    selection = build(source, database)
    before = dict(selection)
    _forbid_fingerprints(monkeypatch)

    with pytest.raises(ValueError, match=message):
        verify_workspace_relinks(workspace, selection)
    assert selection == before


@pytest.mark.parametrize("unsaved", ["source", "database"])
def test_workspace_relink_rejects_a_path_for_a_location_that_was_not_saved(tmp_path, monkeypatch, unsaved):
    workspace, source, database = _relink_workspace(
        tmp_path, source=unsaved != "source", database=unsaved != "database",
    )
    assert getattr(workspace, unsaved) is None
    _forbid_fingerprints(monkeypatch)

    with pytest.raises(ValueError, match=f"no {unsaved} to relink"):
        verify_workspace_relinks(workspace, {"source": source, "database": database})


@pytest.mark.parametrize("unsaved", ["source", "database"])
def test_workspace_relink_accepts_omitted_or_none_for_unsaved_location_and_returns_a_snapshot(
    tmp_path, unsaved,
):
    workspace, source, database = _relink_workspace(
        tmp_path, source=unsaved != "source", database=unsaved != "database",
    )
    saved = "database" if unsaved == "source" else "source"
    path = {"source": source, "database": database}[saved]

    for selection in ({saved: path}, {saved: path, unsaved: None}):
        verified, state, binding = verify_workspace_relinks(workspace, selection)
        assert verified == {saved: path, unsaved: None}
        assert verified is not selection
        assert state is workspace
        assert binding is None

    selection = {saved: path}
    verified, _, _ = verify_workspace_relinks(workspace, selection)
    selection[saved] = tmp_path / "other"
    selection[unsaved] = tmp_path / "unexpected"
    assert verified == {saved: path, unsaved: None}


@pytest.mark.parametrize("relative", [Path("input"), Path(".")], ids=["relative-name", "cwd"])
def test_workspace_relink_requires_absolute_choices_for_legacy_locations(tmp_path, monkeypatch, relative):
    from metroliza.app.workspace_file import SavedWorkspace

    source = tmp_path / "input"
    source.mkdir()
    (source / "sample.pdf").write_bytes(b"REPORT")
    workspace = SavedWorkspace("reports", WorkspaceLocation.capture(source, portable=False), None)
    monkeypatch.chdir(source if relative == Path(".") else tmp_path)
    assert workspace.source.matches(relative)

    with pytest.raises(ValueError, match="Choose an absolute source location"):
        verify_workspace_relinks(workspace, {"source": relative})
    verified, _state, _binding = verify_workspace_relinks(workspace, {"source": source})
    assert verified == {"source": source, "database": None}


def test_workspace_relink_still_reports_a_source_that_does_not_match(tmp_path):
    workspace, source, database = _relink_workspace(tmp_path)
    verified, _, binding = verify_workspace_relinks(workspace, {"source": source, "database": database})
    assert verified == {"source": source, "database": database}
    assert binding is None

    (source / "sample.pdf").write_bytes(b"CHANGED REPORT")
    with pytest.raises(ValueError, match="did not match the saved source"):
        verify_workspace_relinks(workspace, {"source": source, "database": database})


def test_portable_workspace_folder_digest_is_independent_of_native_path_order(tmp_path, monkeypatch):
    source = tmp_path / "input"
    source.mkdir()
    (source / "Z.pdf").write_bytes(b"REPORT Z")
    (source / "a.pdf").write_bytes(b"REPORT A")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, str(source), None), "reports")

    copied_source = shutil.copytree(source, tmp_path / "copy")
    native_path = type(copied_source)
    monkeypatch.setattr(native_path, "__lt__", lambda left, right: left.name.casefold() < right.name.casefold())
    assert [path.name for path in sorted(copied_source.iterdir())] == ["a.pdf", "Z.pdf"]
    copied_document = copied_source.parent / "copy.metroliza-workspace"
    write_workspace(copied_document, WorkspaceSnapshot(1, str(copied_source), None), "reports")

    expected = sha256()
    for name in ("Z.pdf", "a.pdf"):
        expected.update(json.dumps((name, sha256((source / name).read_bytes()).hexdigest())).encode("utf-8"))
        expected.update(b"\n")
    assert read_workspace(document).source.digest == expected.hexdigest()
    assert read_workspace(copied_document).source.digest == expected.hexdigest()
    assert read_workspace(document).source.matches(copied_source)


@pytest.mark.parametrize("version", [1, 2, 3])
def test_workspace_identity_does_not_override_the_portable_fingerprint(tmp_path, version):
    source = tmp_path / "input"
    source.mkdir()
    report = source / "sample.pdf"
    report.write_bytes(b"REPORT ORIGINAL")
    database = tmp_path / "database.sqlite"
    database.write_bytes(b"DATABASE ORIGINAL")
    project = tmp_path if version == 3 else tmp_path / "project"
    project.mkdir(exist_ok=True)
    document = project / "run.metroliza-workspace"
    draft = _rule_draft() if version == 2 else None
    binding = SQLiteFileBinding.capture(database) if draft is not None else None
    write_workspace(document, WorkspaceSnapshot(1, str(source), str(database)), "reports",
                    report_grouping_draft=draft, database_binding=binding)

    if version < 3:
        payload = json.loads(document.read_bytes())
        payload["version"] = version
        for field, path in (("source", source), ("database", database)):
            location = asdict(WorkspaceLocation.capture(path, portable=False))
            del location["portable"]
            payload["state"][field] = location
        document.write_text(json.dumps(payload), encoding="utf-8")
    moved_source = source.rename(tmp_path / "moved-input")
    moved_database = database.rename(tmp_path / "moved.sqlite")
    saved = read_workspace(document)
    for location, path in ((saved.source, moved_source), (saved.database, moved_database)):
        assert (location.device, location.inode) == volume_and_file(path.stat())
        assert location.matches(path)

    (moved_source / report.name).write_bytes(b"REPORT REPLACED")
    moved_database.write_bytes(b"DATABASE REPLACED")
    assert saved.source.matches(moved_source) == (version < 3)
    assert saved.database.matches(moved_database) == (version < 3)


def test_workspace_can_reference_its_own_report_folder_and_an_external_database(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "sample.pdf").write_bytes(b"SYNTHETIC REPORT")
    database = tmp_path / "external.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = project / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, str(project), str(database)), "reports")

    wire = json.loads(document.read_bytes())
    assert wire["version"] == 3
    assert wire["state"]["source"]["relative_path"] == "."
    assert wire["state"]["database"]["path"] == str(database.resolve())
    copied_document = shutil.copytree(project, tmp_path / "copied") / document.name
    reopened = read_workspace(copied_document)
    assert reopened.source.path == str(copied_document.parent.resolve())
    assert reopened.source.matches(reopened.source.path)
    assert reopened.database.path == str(database.resolve())


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot create this filename.")
def test_nonportable_native_filename_keeps_its_absolute_path(tmp_path):
    database = tmp_path / "example:local.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, None, str(database)), "reports")

    wire = json.loads(document.read_bytes())
    assert wire["version"] == 3
    assert wire["state"]["database"]["path"] == str(database.resolve())
    assert read_workspace(document).database.matches(database)


@pytest.mark.parametrize("relative", [
    None, "", ".", "..", "../outside.sqlite", "data/../database.sqlite", "data/.. /database.sqlite",
    "data//database.sqlite", "/database.sqlite", "//host/share/db", r"\\host\share\db",
    r"\database.sqlite", "C:database.sqlite", "C:/database.sqlite", r"C:\database.sqlite",
    r"data\database.sqlite", "data/db.sqlite:stream", "data/AUX.sqlite", "data/a\x00b",
])
def test_workspace_rejects_unsafe_relative_database_paths(tmp_path, relative):
    database = tmp_path / "database.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, None, str(database)), "reports")
    assert read_workspace(document).database.path == str(database.resolve())

    wire = json.loads(document.read_bytes())
    wire["state"]["database"]["relative_path"] = relative
    document.write_text(json.dumps(wire), encoding="utf-8")

    with pytest.raises(ValueError, match="supported Metroliza workspace"):
        read_workspace(document)


def test_workspace_rejects_two_locations_and_relative_fields_in_legacy_versions(tmp_path):
    database = tmp_path / "database.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, None, str(database)), "reports")
    wire = json.loads(document.read_bytes())

    for legacy in (1, 2):
        document.write_text(json.dumps({**wire, "version": legacy}), encoding="utf-8")
        with pytest.raises(ValueError, match="supported Metroliza workspace"):
            read_workspace(document)

    wire["state"]["database"]["path"] = str(database.resolve())
    document.write_text(json.dumps(wire), encoding="utf-8")
    with pytest.raises(ValueError, match="supported Metroliza workspace"):
        read_workspace(document)


@pytest.mark.parametrize("absolute", ["database.sqlite", r"C:database.sqlite", r"\database.sqlite", "/a\0b"])
def test_portable_workspace_rejects_invalid_absolute_fallback(tmp_path, absolute):
    database = tmp_path / "database.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = tmp_path / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, None, str(database)), "reports")

    wire = json.loads(document.read_bytes())
    del wire["state"]["database"]["relative_path"]
    wire["state"]["database"]["path"] = absolute
    document.write_text(json.dumps(wire), encoding="utf-8")
    with pytest.raises(ValueError, match="supported Metroliza workspace"):
        read_workspace(document)


def test_workspace_rejects_relative_symlink_escape_but_keeps_missing_paths_for_relink(tmp_path):
    project = tmp_path / "project"
    data = project / "data"
    data.mkdir(parents=True)
    database = data / "database.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    document = project / "run.metroliza-workspace"
    write_workspace(document, WorkspaceSnapshot(1, None, str(database)), "reports")
    assert read_workspace(document).database.matches(database)

    outside = tmp_path / "outside"
    data.rename(outside)
    missing = read_workspace(document).database
    assert missing.path == str(database.resolve())
    assert not missing.matches(missing.path)
    assert missing.matches(outside / database.name)

    try:
        data.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks are unavailable: {exc}")
    with pytest.raises(ValueError, match="supported Metroliza workspace") as error:
        read_workspace(document)
    assert str(error.value.__cause__) == "The workspace relative path leaves its folder."

    saved_external = project / "external.metroliza-workspace"
    write_workspace(saved_external, WorkspaceSnapshot(1, None, str(database)), "reports")
    wire = json.loads(saved_external.read_bytes())
    assert wire["version"] == 3
    assert wire["state"]["database"]["path"] == str((outside / database.name).resolve())


def test_workspace_size_limit_leaves_previous_file_intact(tmp_path, monkeypatch):
    from metroliza.app import workspace_file

    database = tmp_path / "source.sqlite"
    database.write_bytes(b"SYNTHETIC DATABASE")
    snapshot = WorkspaceSnapshot(1, None, str(database))
    output = tmp_path / "session.metroliza-workspace"
    write_workspace(output, snapshot, "reports")
    previous = output.read_bytes()
    monkeypatch.setattr(workspace_file, "_MAX_WORKSPACE_BYTES", len(previous))
    with pytest.raises(ValueError, match="file limit"):
        write_workspace(output, snapshot, "reports", report_grouping_draft=_rule_draft(),
                        database_binding=SQLiteFileBinding.capture(database))
    assert output.read_bytes() == previous
    assert read_workspace(output).report_grouping_draft is None


def test_history_keeps_real_settings_and_bundle_resources_and_keeps_source_private(tmp_path):
    source = tmp_path / "private.sqlite"
    source.write_bytes(b"PRIVATE SOURCE DATA")
    dashboard = tmp_path / "Overview.html"
    dashboard.write_text('<script src="Overview-assets/plotly-2.27.0.min.js"></script>', encoding="utf-8")
    assets = tmp_path / "Overview-assets"
    assets.mkdir()
    script = assets / "plotly-2.27.0.min.js"
    script.write_text("const result = 123;", encoding="utf-8")
    notice = assets / "plotly.min.js.LICENSE.txt"
    notice.write_text("SYNTHETIC COMPANION NOTICE", encoding="utf-8")
    (assets / "private.txt").write_text("UNRELATED TEXT", encoding="utf-8")
    workbook = tmp_path / "Overview.xlsx"
    workbook.write_bytes(b"SYNTHETIC WORKBOOK")
    private = tmp_path / "private-history"
    record_analysis({
        "kind": "reports", "artifacts": [workbook, dashboard, assets], "source": source,
        "settings": {"Reference": "Ref ABC"},
    }, directory=private)

    (private / "bad.json").write_text("[]", encoding="utf-8")
    saved, = recent_analyses(directory=private)
    assert saved["settings"] == {"Reference": "Ref ABC"}
    assert not analysis_is_stale(saved)
    package = tmp_path / "published.zip"
    bundle_analysis(saved, package)
    with ZipFile(package) as archive:
        expected = {"Overview.html", "Overview.xlsx", "README.txt", "run-manifest.json",
                    f"Overview-assets/{script.name}", f"Overview-assets/{notice.name}"}
        assert set(archive.namelist()) == expected | {"metroliza-results.json"}
        manifest = json.loads(archive.read("metroliza-results.json"))["sha256"]
        assert manifest == {name: sha256(archive.read(name)).hexdigest() for name in expected}
        assert "Ref ABC" not in manifest
    source.write_bytes(b"UPDATED SOURCE")
    assert analysis_is_stale(saved)

    script.write_text("const result = 4567;", encoding="utf-8")
    changed_package = tmp_path / "changed.zip"
    with pytest.raises(ValueError, match="changed after export"):
        bundle_analysis(saved, changed_package)
    assert not changed_package.exists()
    assert result_still_matches(saved, workbook)
    workbook.write_bytes(b"A DIFFERENT WORKBOOK")
    assert not result_still_matches(saved, workbook)


def test_history_rejects_a_dashboard_missing_its_generated_script(tmp_path):
    dashboard = tmp_path / "report.html"
    dashboard.write_text('<script src="assets/plotly.js"></script>', encoding="utf-8")
    saved = record_analysis({"kind": "csv", "artifacts": [dashboard]}, directory=tmp_path / "history")
    assert analysis_is_stale(saved) is False
    package = tmp_path / "package.zip"
    with pytest.raises(ValueError, match="resource is missing"):
        bundle_analysis(saved, package)
    assert not package.exists()


def test_history_optout_preserves_saved_receipts_and_skips_input_inspection(tmp_path, monkeypatch):
    from metroliza.app import analysis_history as history
    from metroliza.app.analysis_history_policy import set_history_recording_enabled

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    output = tmp_path / "result.html"
    output.write_text("<h1>Synthetic analysis</h1>", encoding="utf-8")
    receipt = {"kind": "reports", "artifacts": [output]}
    saved = record_analysis(receipt)
    assert saved is not None
    history_path = tmp_path / "metroliza" / "analysis-history"
    (saved_file,) = history_path.iterdir()
    saved_bytes = saved_file.read_bytes()
    output_bytes = output.read_bytes()

    set_history_recording_enabled(False)

    def unexpected_inspection(*args):
        pytest.fail("Recording must be disabled before inspecting analysis inputs")

    monkeypatch.setattr(history, "_output_entries", unexpected_inspection)
    monkeypatch.setattr(history, "capture_source_stamp", unexpected_inspection)
    assert record_analysis(receipt, directory=tmp_path / "new-history") is None
    assert not (tmp_path / "new-history").exists()
    assert list(history_path.iterdir()) == [saved_file]
    assert saved_file.read_bytes() == saved_bytes
    assert output.read_bytes() == output_bytes
    assert load_recent_analyses().receipts[0]["files"] == [str(output)]


@pytest.mark.parametrize("policy", [
    b"{",
    b'{"version":1,"enabled":0}',
    b'{"version":true,"enabled":true}',
    b'{"version":2,"enabled":true}',
    b'{"version":1,"enabled":false,"enabled":true}',
    b" " * 1025,
])
def test_unreadable_history_policy_does_not_record(tmp_path, monkeypatch, policy):
    from metroliza.app.analysis_history_policy import history_recording_enabled

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    root = tmp_path / "metroliza"
    root.mkdir()
    (root / "analysis-history-policy.json").write_bytes(policy)

    assert history_recording_enabled() is None
    assert record_analysis({}) is None
    assert not (root / "analysis-history").exists()


def test_history_marks_a_source_that_changed_during_the_run(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("code\n001\n", encoding="utf-8")
    source_stamp = capture_source_stamp(source)
    source.write_text("code\n002,updated\n", encoding="utf-8")
    output = tmp_path / "analysis.xlsx"
    output.touch()
    saved = record_analysis({"kind": "csv", "artifacts": [output], "source": source,
                             "source_stamp": source_stamp}, directory=tmp_path / "history")
    assert saved["source_changed_during_run"] is True
    source.unlink()
    assert analysis_is_stale(saved) is True


def test_history_distinguishes_unavailable_and_replaced_database(tmp_path):
    database = tmp_path / "input.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE observations (value INTEGER)")
    output = tmp_path / "analysis.xlsx"
    output.touch()
    history = tmp_path / "history"
    record_analysis({"kind": "reports", "source": database, "artifacts": [output]}, directory=history)
    saved, = recent_analyses(directory=history)
    assert analysis_is_stale(saved) is False

    moved = database.rename(tmp_path / "moved.sqlite")
    assert analysis_is_stale(saved) is None
    moved.rename(database)
    assert analysis_is_stale(saved) is False

    replacement = tmp_path / "replacement.sqlite"
    shutil.copyfile(database, replacement)
    replacement.replace(database)
    assert analysis_is_stale(saved) is True


def test_history_keeps_a_submitted_stamp_when_the_source_disappears_before_recording(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("value\n1\n", encoding="utf-8")
    submitted = capture_source_stamp(source)
    assert submitted is not None
    source.unlink()
    output = tmp_path / "analysis.xlsx"
    output.touch()
    saved = record_analysis({"kind": "csv", "source": source, "source_stamp": submitted,
                             "artifacts": [output]}, directory=tmp_path / "history")
    assert saved["source_stamp"] == submitted
    assert saved["source_changed_during_run"] is False
    assert analysis_is_stale(saved) is None


def test_history_dialog_keeps_outputs_accessible_when_named_source_is_unverified(
    tmp_path, monkeypatch, qapplication_session,
):
    from openpyxl import Workbook
    from PyQt6.QtGui import QDesktopServices
    from PyQt6.QtWidgets import QPushButton

    from metroliza.app import analysis_history
    from metroliza.ui import analysis_history_dialog as ui

    source = tmp_path / "input.csv"
    output = tmp_path / "analysis.xlsx"
    Workbook().save(output)
    history = tmp_path / "history"
    saved = record_analysis({"kind": "csv", "source": source, "artifacts": [output]}, directory=history)
    assert saved["source_stamp"] is None
    monkeypatch.setattr(analysis_history, "_history_directory", lambda: history)
    opened = []

    def open_output(url):
        opened.append(Path(url.toLocalFile()))
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_output)
    dialog = ui.AnalysisHistoryDialog(None)
    try:
        _finish_history_task(dialog._listing_task)
        assert "Published · source freshness unavailable" in dialog.result.summary.text()
        assert dialog.pack.isEnabled()
        button, = (button for button in dialog.result.findChildren(QPushButton)
                   if button.accessibleName() == "Open workbook")
        assert button.isEnabled()
        button.click()
        assert opened == [output.resolve()]

        source.write_text("value\n1\n", encoding="utf-8")
        assert analysis_is_stale(saved) is None
    finally:
        dialog.close()


def test_report_folder_history_detects_an_in_place_same_stat_change(tmp_path, monkeypatch):
    import os

    from metroliza.parsing import report_folder_revision as revision
    from metroliza.parsing.preflight import ParseFilePreflight, ParsePreflightStatus

    monkeypatch.setattr(revision, "supported_report_file_extensions", lambda: {".pdf", ".xlsx"})
    source = tmp_path / "input"
    nested = source / "nested"
    nested.mkdir(parents=True)
    report = nested / "private-name.pdf"
    report.write_bytes(b"original")
    scan = ParseFilePreflight(
        "nested/private-name.pdf", str(report), ParsePreflightStatus.READY, "pdf",
        "sha256:" + sha256(b"original").hexdigest(),
    )
    output = source / "published.xlsx"
    expected = revision.revision_from_preflight((scan,), (output,))
    output.write_bytes(b"OUR OWN OUTPUT")
    history = tmp_path / "history"
    record_analysis({"kind": "recipe", "artifacts": [output], "source": source,
                     "report_folder_revision": expected}, directory=history)

    saved, = recent_analyses(directory=history)
    assert len(saved["report_folder_revision"]) == 64
    assert "private-name.pdf" not in next(history.glob("*.json")).read_text()
    assert analysis_is_stale(saved) is False
    (nested / "ignored.txt").touch()
    assert analysis_is_stale(saved) is False
    (nested / "new.pdf").write_bytes(b"new")
    assert analysis_is_stale(saved) is True
    (nested / "new.pdf").unlink()
    assert analysis_is_stale(saved) is False

    old_stat = report.stat()
    report.write_bytes(b"modified")
    os.utime(report, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    assert report.stat().st_size == old_stat.st_size
    assert report.stat().st_mtime_ns == old_stat.st_mtime_ns
    assert analysis_is_stale(saved) is True
    report.unlink()
    assert analysis_is_stale(saved) is True


def test_report_folder_history_does_not_guess_when_evidence_is_unavailable(tmp_path, monkeypatch):
    from metroliza.parsing import report_folder_revision as revision
    from metroliza.parsing.preflight import ParseFilePreflight, ParsePreflightStatus

    source = tmp_path / "input"
    source.mkdir()
    overlap = source / "report.xlsx"
    overlap.write_bytes(b"report")
    report = ParseFilePreflight(
        overlap.name, str(overlap), ParsePreflightStatus.DUPLICATE, "xlsx",
        "sha256:" + sha256(b"report").hexdigest(),
    )
    assert revision.revision_from_preflight((report,), (overlap,)) is None
    assert analysis_is_stale({"kind": "recipe", "source": str(source),
                              "source_stamp": capture_source_stamp(source)}) is None
    assert analysis_is_stale({"kind": "recipe", "source": str(source),
                              "report_folder_revision": None}) is None
    saved = {"kind": "recipe", "source": str(source), "files": [],
             "report_folder_revision": revision.revision_from_preflight((report,))}
    assert analysis_is_stale(saved, cancelled=lambda: True) is None
    monkeypatch.setattr(revision, "_MAX_ENTRIES", 1)
    (source / "ignored.txt").touch()
    assert analysis_is_stale(saved) is None


def test_history_discards_late_folder_check_after_selection_changes(
    tmp_path, monkeypatch, qapplication_session,
):
    from threading import Event
    from time import monotonic

    from PyQt6.QtCore import QThread
    from PyQt6.QtTest import QTest

    from metroliza.ui import analysis_history_dialog as ui

    source = tmp_path / "source"
    source.mkdir()
    one = tmp_path / "first.xlsx"
    two = tmp_path / "second.xlsx"
    one.touch()
    two.touch()
    history = tmp_path / "history"
    folder_run = record_analysis({"kind": "recipe", "artifacts": [one], "source": source,
                                  "report_folder_revision": "a" * 64}, directory=history)
    csv_run = record_analysis({"kind": "csv", "artifacts": [two]}, directory=history)
    monkeypatch.setattr(ui, "load_recent_analyses", lambda **_kwargs: AnalysisListing((folder_run, csv_run)))
    entered, release = Event(), Event()
    on_gui = []

    def check_folder(_run, _generation):
        on_gui.append(QThread.currentThread() is qapplication_session.thread())
        entered.set()
        release.wait(3)
        return True

    monkeypatch.setattr(ui, "_check_report_source", check_folder)
    dialog = ui.AnalysisHistoryDialog(None)
    try:
        _finish_history_task(dialog._listing_task)
        assert entered.wait(2)
        assert on_gui == [False]
        dialog.runs.setCurrentRow(1)
        release.set()
        deadline = monotonic() + 3
        while dialog._source_task is not None and monotonic() < deadline:
            QTest.qWait(10)
        assert dialog._source_task is None
        assert "second.xlsx" in dialog.result.summary.text()
        assert "Source changed" not in dialog.result.summary.text()
    finally:
        release.set()
        dialog.close()



@pytest.fixture
def results_zip(tmp_path):
    workbook = tmp_path / "sample.xlsx"
    workbook.write_bytes(b"synthetic workbook contents")
    receipt = record_analysis({"kind": "reports", "artifacts": [workbook]}, directory=tmp_path / "history")
    return bundle_analysis(receipt, tmp_path / "results.zip")


def test_bundle_verification_cancels_between_reads(results_zip, monkeypatch):
    from metroliza.app import analysis_history

    monkeypatch.setattr(analysis_history, "_BUNDLE_CHUNK_BYTES", 4)
    checks = iter((False, False, True))
    result = analysis_history.verify_results_bundle(results_zip, cancelled=lambda: next(checks))
    assert result is analysis_history.BundleVerification.CANCELLED
    assert analysis_history.verify_results_bundle(results_zip) is analysis_history.BundleVerification.VERIFIED


@pytest.fixture
def bundle_verification_window(qapplication_session, tmp_path):
    from PyQt6.QtCore import QSettings
    from metroliza.ui.main_window import MainWindow
    from metroliza.ui.ui_preferences import UiPreferences

    settings = QSettings(str(tmp_path / "verification-ui.ini"), QSettings.Format.IniFormat)
    window = MainWindow("verification test", None, ui_preferences=UiPreferences(settings))
    try:
        yield window
    finally:
        window.close()
        qapplication_session.processEvents()


@pytest.mark.parametrize("outcome,expected", [
    ("verified", "Results bundle matches its manifest."),
    ("modified", "A results bundle file does not match its saved checksum."),
    ("failed", "Could not verify the results bundle."),
])
def test_file_menu_verifies_bundle_and_displays_only_fixed_messages(
    outcome, expected, bundle_verification_window, results_zip, monkeypatch,
):
    from PyQt6.QtCore import QThread
    from PyQt6.QtWidgets import QApplication, QFileDialog

    from metroliza.ui import bundle_verification_dialog as ui, detached_threads

    if outcome == "modified":
        with ZipFile(results_zip) as bundle:
            members = {name: bundle.read(name) for name in bundle.namelist()}
        members["sample.xlsx"] = b"revised synthetic workbook"
        with ZipFile(results_zip, "w") as bundle:
            for name, content in members.items():
                bundle.writestr(name, content)
    before = results_zip.read_bytes(), results_zip.stat().st_mtime_ns
    window = bundle_verification_window
    action = window.verify_bundle_action
    assert action in window.file_menu.actions()
    assert action.text() == "Verify results bundle…"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: ("", ""))
    action.trigger()
    assert action.isEnabled()
    window_id = "results_bundle_verification"
    assert window.window_coordinator.get(window_id) is None

    observed = []
    verify = ui.verify_results_bundle

    def observe(path, *, cancelled):
        observed.append((path, QThread.currentThread() == QApplication.instance().thread()))
        if outcome == "failed":
            raise RuntimeError(f"private diagnostic {path}")
        return verify(path, cancelled=cancelled)

    monkeypatch.setattr(ui, "verify_results_bundle", observe)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(results_zip), ""))
    action.trigger()
    dialog = window.window_coordinator.get(window_id)
    task, = [thread for thread in detached_threads.running_threads() if getattr(thread, "operation", None) is ui._verify_bundle]
    _finish_history_task(task)
    assert observed == [(str(results_zip), False)]
    assert dialog.status.text() == expected
    assert dialog.progress.isHidden()
    assert action.isEnabled()
    assert (results_zip.read_bytes(), results_zip.stat().st_mtime_ns) == before


@pytest.mark.parametrize("close_owner", [False, True])
def test_bundle_verification_close_requests_interruption_and_discards_late_result(
    close_owner, bundle_verification_window, results_zip, monkeypatch,
):
    from threading import Event
    from PyQt6.QtWidgets import QFileDialog

    from metroliza.ui import bundle_verification_dialog as ui, detached_threads

    window = bundle_verification_window
    entered, release = Event(), Event()
    interruptions, messages, selections = [], [], []

    def delayed_verify(_path, *, cancelled):
        entered.set()
        release.wait(3)
        interruptions.append(cancelled())
        return ui.BundleVerification.VERIFIED

    def choose(*_args):
        selections.append(True)
        return str(results_zip), ""

    monkeypatch.setattr(ui, "verify_results_bundle", delayed_verify)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose)
    window.verify_bundle_action.trigger()
    dialog = window.window_coordinator.get("results_bundle_verification")
    monkeypatch.setattr(dialog.status, "setText", messages.append)
    task, = [thread for thread in detached_threads.running_threads() if getattr(thread, "operation", None) is ui._verify_bundle]
    try:
        assert entered.wait(2)
        assert not window.verify_bundle_action.isEnabled()
        if close_owner:
            assert window.close()
        else:
            dialog.reject()
        window._verify_bundle()
        assert selections == [True]
    finally:
        release.set()
        _finish_history_task(task)
    assert interruptions == [True]
    assert not messages
    assert window.verify_bundle_action.isEnabled()


def _finish_history_task(task):
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer

    assert task is not None
    loop, watchdog = QEventLoop(), QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(loop.quit)
    task.finished.connect(loop.quit)
    if not task.isFinished():
        watchdog.start(3000)
        loop.exec()
        watchdog.stop()
    QCoreApplication.processEvents()


def test_recent_history_limits_large_malformed_ledger_without_pruning(tmp_path, monkeypatch):
    from metroliza.app import analysis_history

    root = tmp_path / "large-history"
    root.mkdir()
    folder = tmp_path / "retained.xlsx"
    folder.touch()
    valid = record_analysis({"kind": "recipe", "artifacts": [folder]}, directory=root)
    for index in range(180):
        receipt = {**valid, "settings": {"order": index}}
        (root / f"20280101T000000{index:06}Z-synthetic.json").write_text(json.dumps(receipt))
    corrupt = root / "20290101T000000000000Z-corrupt.json"
    corrupt.write_text("[" * 2000)
    names = sorted(path.name for path in root.iterdir())

    full = load_recent_analyses(directory=root)
    assert full.partial is False
    assert [row["settings"]["order"] for row in full.receipts] == list(range(179, 80, -1))

    monkeypatch.setattr(analysis_history, "_MAX_LIST_ENTRIES", 10)
    limited = load_recent_analyses(directory=root)
    assert limited.partial is True
    assert len(limited.receipts) <= 10

    monkeypatch.setattr(analysis_history, "_MAX_LIST_ENTRIES", 1000)
    monkeypatch.setattr(analysis_history, "_MAX_LIST_BYTES", 10)
    assert load_recent_analyses(directory=root) == AnalysisListing((), partial=True)
    assert load_recent_analyses(directory=root, cancelled=lambda: True) == AnalysisListing((), partial=True)
    assert sorted(path.name for path in root.iterdir()) == names
    assert corrupt.read_text() == "[" * 2000
    assert folder.exists()


def test_history_date_search_finds_receipts_outside_recent_limit(tmp_path, monkeypatch):
    from metroliza.app import analysis_history

    root = tmp_path / "history"
    output = tmp_path / "analysis.xlsx"
    output.touch()
    newest = record_analysis({"kind": "csv", "artifacts": [output]}, directory=root)
    day = date(2024, 1, 2)
    before = datetime.combine(day, time.min).astimezone(timezone.utc) - timedelta(microseconds=1)
    first = before + timedelta(microseconds=1)
    after = datetime.combine(day + timedelta(days=1), time.min).astimezone(timezone.utc)
    for order, timestamp in enumerate((before, first, after)):
        receipt = {**newest, "at": timestamp.isoformat(), "settings": {"order": order}}
        name = f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{order:032x}.json"
        (root / name).write_text(json.dumps(receipt), encoding="utf-8")

    monkeypatch.setattr(analysis_history, "_RECENT_LIMIT", 1)
    assert [row["at"] for row in load_recent_analyses(directory=root).receipts] == [newest["at"]]
    listing = load_recent_analyses(directory=root, day=day)
    assert [row["settings"]["order"] for row in listing.receipts] == [1]
    assert listing.partial is False

    last = after - timedelta(microseconds=1)
    name = f"{last.strftime('%Y%m%dT%H%M%S%fZ')}-{'4' * 32}.json"
    (root / name).write_text(json.dumps({**newest, "at": last.isoformat()}), encoding="utf-8")
    assert load_recent_analyses(directory=root, day=day).partial is True
    assert load_recent_analyses(directory=root, day=day, cancelled=lambda: True).partial is True


def test_history_dialog_filters_without_mutating_saved_receipts(
    tmp_path, monkeypatch, qapplication_session,
):
    from PyQt6.QtCore import QDate, QSignalBlocker

    from metroliza.app import analysis_history
    from metroliza.ui import analysis_history_dialog as ui

    root = tmp_path / "history"
    old, new = tmp_path / "earlier.xlsx", tmp_path / "newest.xlsx"
    old.touch()
    new.touch()
    earlier = record_analysis({"kind": "csv", "artifacts": [old]}, directory=root)
    timestamp = datetime(2024, 3, 1, 12).astimezone(timezone.utc)
    earlier_name = f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{'1' * 32}.json"
    previous, = root.glob("*.json")
    earlier_receipt = root / earlier_name
    previous.rename(earlier_receipt)
    earlier_receipt.write_text(json.dumps({**earlier, "at": timestamp.isoformat()}), encoding="utf-8")
    record_analysis({"kind": "csv", "artifacts": [new]}, directory=root)
    monkeypatch.setattr(analysis_history, "_history_directory", lambda: root)
    dialog = ui.AnalysisHistoryDialog(None)
    try:
        _finish_history_task(dialog._listing_task)
        assert dialog.runs.count() == 2
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        assert dialog.history_date.accessibleName() == "Analysis date"
        assert not dialog.history_date.isEnabled()
        with QSignalBlocker(dialog.history_date):
            dialog.history_date.setDate(QDate(2024, 3, 1))
        QTest.keyClick(dialog.date_filter, Qt.Key.Key_Space)
        assert dialog.date_filter.isChecked()
        assert dialog.history_date.isEnabled()
        _finish_history_task(dialog._listing_task)
        assert dialog.runs.count() == 1
        assert "earlier.xlsx" in dialog.runs.currentItem().text()

        assert earlier_receipt.exists()
        assert len(tuple(root.glob("*.json"))) == 2
        assert old.exists() and new.exists()
    finally:
        dialog.close()


def test_history_refresh_rejects_previous_listing_and_displays_partial_state(
    tmp_path, monkeypatch, qapplication_session,
):
    from threading import Event

    from PyQt6.QtCore import QThread

    from metroliza.ui import analysis_history_dialog as ui

    prior = tmp_path / "previous.xlsx"
    current = tmp_path / "current.xlsx"
    prior.touch()
    current.touch()
    history = tmp_path / "history"
    first = record_analysis({"kind": "recipe", "artifacts": [prior]}, directory=history)
    second = record_analysis({"kind": "csv", "artifacts": [current]}, directory=history)
    entered, release = Event(), Event()
    called = []
    def load(*, cancelled, day):
        called.append(QThread.currentThread() is qapplication_session.thread())
        assert day is None
        if len(called) == 1:
            entered.set()
            release.wait(3)
            assert cancelled()
            return AnalysisListing((first,))
        return AnalysisListing((second,), partial=True)

    monkeypatch.setattr(ui, "load_recent_analyses", load)
    dialog = ui.AnalysisHistoryDialog(None)
    observed = []
    original_set_result = dialog.result.set_result

    def observe(_outcome, paths, **kwargs):
        observed.extend(paths)
        return original_set_result(_outcome, paths, **kwargs)

    monkeypatch.setattr(dialog.result, "set_result", observe)
    try:
        assert entered.wait(2)
        assert called == [False]
        initial = dialog._listing_task
        dialog.reload()
        assert initial.isInterruptionRequested()
        assert "Reading" in dialog.listing_notice.text()
        release.set()
        _finish_history_task(initial)
        if dialog._listing_task is not None:
            _finish_history_task(dialog._listing_task)
        assert called == [False, False]
        assert observed == [str(current)]
        assert dialog.runs.count() == 1
        assert "Partial history list" in dialog.listing_notice.text()
    finally:
        release.set()
        dialog.close()
