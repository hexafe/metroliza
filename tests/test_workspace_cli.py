from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import subprocess
import sys

import pytest

from metroliza.app.workspace_file import write_workspace
from metroliza.app import cli
from metroliza.ui.workspace_context import WorkspaceSnapshot


ROOT = Path(__file__).resolve().parents[1]
REPORT_FIXTURE = ROOT / "tests/fixtures/pdf/cmm_smoke_fixture.pdf"


_PREFLIGHT_SUBPROCESS = """
import importlib.abc
import os
import runpy
import sys

attempts = []

def deny(event):
    attempts.append(event)
    raise AssertionError(event)

class ForbiddenImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition('.')[0] in {'PyQt6', 'rapidocr', 'rapidocr_onnxruntime', 'mupdf_cppyy'}:
            deny(fullname)

def deny_side_effects(event, args):
    if event.startswith(('socket.', 'sqlite3.connect')) or event in {
        'subprocess.Popen', 'os.fork', 'os.exec', 'os.posix_spawn', 'os.system',
        'os.mkdir', 'os.rename', 'os.truncate', 'os.remove', 'os.rmdir', 'tempfile.mkstemp',
    }:
        deny(event)
    if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        deny('open for writing')

sys.meta_path.insert(0, ForbiddenImports())
sys.addaudithook(deny_side_effects)
try:
    runpy.run_module('metroliza.app.cli', run_name='__main__', alter_sys=True)
finally:
    assert not attempts, attempts
"""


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


@pytest.mark.parametrize("case,status,exit_code", [
    ("valid", "ready", 0), ("mixed", "issues", 2),
    ("missing", "issues", 2), ("empty", "empty", 2),
])
def test_source_preflight_cli_is_read_only_and_uses_builtins(tmp_path, case, status, exit_code):
    source = tmp_path / "private-token-1872 report source"
    if case != "missing":
        source.mkdir()
    if case in {"valid", "mixed"}:
        for name in ("private-token-1872 first.pdf", "private-token-1872 copy.pdf"):
            (source / name).write_bytes(REPORT_FIXTURE.read_bytes())
    if case == "mixed":
        (source / "private-token-1872 invalid.pdf").write_bytes(b"not a PDF")
        (source / "private-token-1872 empty.pdf").touch()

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
        [sys.executable, "-B", "-c", _PREFLIGHT_SUBPROCESS, "preflight", str(source), "--json"],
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
            "ready": int(case in {"valid", "mixed"}), "duplicate": int(case in {"valid", "mixed"}),
            "unsupported": 0, "ambiguous": 0, "unreadable": {"mixed": 2, "missing": 1}.get(case, 0),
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
    from metroliza.parsing.preflight import ParsePreflightService

    original_log_level = logging.root.manager.disable
    original_bytecode = sys.dont_write_bytecode
    monkeypatch.setenv("PYMUPDF_LOG", "test-log-override")

    def fail(_self, _source):
        assert "PYMUPDF_LOG" not in os.environ
        assert sys.dont_write_bytecode
        logging.getLogger(__name__).warning("private-token-1872")
        print("private-token-1872", file=sys.stderr)
        raise failure

    monkeypatch.setattr(ParsePreflightService, "scan_builtin_source", fail)
    assert cli.main(["preflight", "private-token-1872.pdf", "--json"]) == exit_code
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout) == {
        "schema_version": 1, "command": "preflight", "status": status, "counts": None,
    }
    assert stderr == ""
    assert logging.root.manager.disable == original_log_level
    assert sys.dont_write_bytecode == original_bytecode
    assert os.environ["PYMUPDF_LOG"] == "test-log-override"


def test_source_preflight_usage_errors_omit_arguments(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["preflight", "reports", "private-token-1872"])
    assert exc.value.code == 2
    stdout, stderr = capsys.readouterr()
    assert stdout == ""
    assert "Invalid report preflight arguments." in stderr
    assert "private-token-1872" not in stderr
