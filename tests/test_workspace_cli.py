from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from metroliza.app.workspace_file import write_workspace
from metroliza.app import cli
from metroliza.ui.workspace_context import WorkspaceSnapshot


ROOT = Path(__file__).resolve().parents[1]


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
