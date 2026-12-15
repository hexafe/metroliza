"""Release identities and the #912 journey must reach the actual delivery artifact."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

from scripts import sync_release_metadata as sync

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/reports/reference_reports.json"


def _metadata_check(monkeypatch, ref, *, version="0.8.0-rc.2", candidate=False, head="", base=""):
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("GITHUB_HEAD_REF", head)
    monkeypatch.setenv("GITHUB_BASE_REF", base)
    monkeypatch.setattr(sync, "load_metadata", lambda: sync.ReleaseMetadata(version, "", version, version, ""))
    monkeypatch.setattr(sync, "run_sync", lambda apply: 0)
    monkeypatch.setattr(sys, "argv", ["sync_release_metadata.py", "--check"] + (["--candidate"] if candidate else []))
    return sync.main()


@pytest.mark.parametrize("ref", [
    "refs/heads/rc1", "refs/heads/rc2", "refs/heads/release/2026.09-rc1",
    "refs/heads/release/v0.8.0-rc.2", "refs/heads/RC-3", "refs/tags/v0.8.0-rc.1",
    "refs/tags/0.8.0-rc.2", "refs/tags/v0.8.0-rc.02", "refs/tags/v0.8.0",
])
def test_metadata_rejects_numbered_rc_branches_and_wrong_tags(monkeypatch, ref):
    assert _metadata_check(monkeypatch, ref) == 1


@pytest.mark.parametrize("side", ["head", "base"])
def test_pull_merge_ref_cannot_mask_numbered_candidate_branch(monkeypatch, side):
    assert _metadata_check(monkeypatch, "refs/pull/42/merge", **{side: "rc3"}) == 1


@pytest.mark.parametrize(("ref", "version", "expected"), [
    ("refs/tags/v0.8.0-rc.2", "0.8.0-rc.2", 0),
    ("refs/heads/rc", "0.8.0-rc.2", 1),
    ("refs/heads/dev", "0.8.0-rc.2", 1),
    ("", "0.8.0-rc.2", 1),
    ("refs/tags/v0.8.0-rc.2", "0.8.0-dev.2", 1),
    ("refs/heads/feature/920-test", "0.8.0-dev.2", 0),
])
def test_candidate_requires_exact_tag_for_rc_only(monkeypatch, ref, version, expected):
    assert _metadata_check(monkeypatch, ref, version=version, candidate=True) == expected


def test_ci_runs_release_smoke_on_each_final_artifact_before_upload():
    jobs = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
    for job, artifact, after, before in (
        ("packaging-smoke", "steps.packaged-artifact.outputs.path", "pyinstaller packaging/", "actions/upload-artifact"),
        ("windows-candidate-acceptance", "$env:CANDIDATE_LAUNCHER", "--kind launcher", "release_zip.py assemble"),
    ):
        steps = jobs[job]["steps"]
        commands = [s.get("run", s.get("uses", "")) for s in steps]
        smoke, = [i for i, cmd in enumerate(commands) if "scripts/run_release_smoke.py" in cmd]
        assert artifact in commands[smoke] and "--receipt" in commands[smoke]
        assert next(i for i, cmd in enumerate(commands) if after in cmd) < smoke
        assert smoke < next(i for i, cmd in enumerate(commands) if before in cmd)
        assert not {"if", "continue-on-error"}.intersection(steps[smoke])
        if job == "packaging-smoke":
            assert any(s.get("with", {}).get("path") == "smoke-artifacts/reports-smoke.json"
                       and s.get("if") == "success()" for s in steps[smoke + 1:])
        if job == "windows-candidate-acceptance":
            assert "--expected-sha256 $env:CANDIDATE_LAUNCHER_SHA256" in commands[smoke]
            assert next(i for i, cmd in enumerate(commands) if "sync_release_metadata.py --check --candidate" in cmd) < next(
                i for i, cmd in enumerate(commands) if "build_windows_exe.ps1" in cmd
            )


def test_package_entry_runs_canonical_reports_and_host_rejects_drift(tmp_path):
    output = tmp_path / "outputs"
    shutil.copyfile(FIXTURE, tmp_path / FIXTURE.name)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("METROLIZA_", "PYTHON"))}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), QT_QPA_PLATFORM="offscreen",
               XDG_CONFIG_HOME=str(tmp_path), XDG_CACHE_HOME=str(tmp_path),
               METROLIZA_STARTUP_SMOKE="1", METROLIZA_RELEASE_SMOKE_ROOT=str(output))
    result = subprocess.run(
        [sys.executable, "-B", str(ROOT / "packaging/metroliza_package_entry.py")],
        cwd=tmp_path, env=env, capture_output=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-1000:]
    assert (output / "reports.xlsx").is_file()
    from scripts.run_release_smoke import verify_release_smoke

    verify_release_smoke(output, packaged=False)
    with pytest.raises(ValueError, match="identity"):
        verify_release_smoke(output, packaged=True)
    (output / "reports_dashboard.html").write_text("empty", encoding="utf-8")
    with pytest.raises(ValueError, match="dashboard"):
        verify_release_smoke(output, packaged=False)
    marker = json.loads((output / "completion.json").read_text())
    assert marker["packaged"] is False


def test_release_guard_allows_reviewed_preparation_and_blocks_branch_aliases(monkeypatch):
    assert _metadata_check(monkeypatch, "refs/heads/rc") == 0
    assert _metadata_check(monkeypatch, "refs/pull/42/merge", head="fix/920-release", base="rc") == 0
    assert _metadata_check(monkeypatch, "refs/heads/release-rc.3") == 1
    assert _metadata_check(monkeypatch, "refs/heads/release/rc/4") == 1


def test_smoke_refuses_untrusted_inputs_and_existing_output(tmp_path, monkeypatch):
    from metroliza.app.release_smoke import run_release_smoke

    output = tmp_path / "outputs"
    monkeypatch.setenv("METROLIZA_RELEASE_SMOKE_ROOT", str(output))
    monkeypatch.delenv("METROLIZA_STARTUP_SMOKE", raising=False)
    with pytest.raises(ValueError, match="request"):
        run_release_smoke()
    monkeypatch.setenv("METROLIZA_STARTUP_SMOKE", "1")
    fixture = tmp_path / FIXTURE.name
    fixture.write_text('[{"file":"../outside.pdf"}]', encoding="utf-8")
    with pytest.raises(ValueError, match="inputs"):
        run_release_smoke()
    assert not output.exists()
    shutil.copyfile(FIXTURE, fixture)
    output.mkdir()
    prior = output / "reports.xlsx"
    prior.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        run_release_smoke()
    assert prior.read_bytes() == b"keep"


def test_driver_rejects_wrong_executable_and_silent_success(tmp_path, monkeypatch):
    from scripts import run_release_smoke as driver

    artifact = tmp_path / "candidate"
    artifact.write_bytes(b"synthetic")
    receipt = tmp_path / "receipt.json"
    runs = []

    def no_outputs(command, *, cwd, env, check, timeout, **kwargs):
        runs.append(cwd)
        assert command == [str(artifact)] and check and 0 < timeout <= 240
        assert env["METROLIZA_STARTUP_SMOKE"] == "1"
        assert Path(env["METROLIZA_RELEASE_SMOKE_ROOT"]) == cwd / "outputs"
        assert (cwd / FIXTURE.name).read_bytes() == FIXTURE.read_bytes()
        assert "PYTHONPATH" not in env and env["HOME"] == str(cwd)

    monkeypatch.setattr(driver, "_run_smoke_child", no_outputs)
    with pytest.raises(ValueError, match="identity"):
        driver.qualify_release_artifact(artifact, "0" * 64, receipt)
    assert not runs
    with pytest.raises(FileNotFoundError):
        driver.qualify_release_artifact(artifact, None, receipt)
    assert len(runs) == 1 and not runs[0].exists()
    assert not receipt.exists()


def test_expected_missing_reference_must_not_hide_a_partial_chart_export(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from metroliza.app import release_smoke
    from metroliza.exporting import export_data_thread
    from metroliza.exporting.export_outcomes import ExportArtifactStatus, ExportRunStatus

    result = SimpleNamespace(
        status=ExportRunStatus.COMPLETE_WITH_OMISSIONS,
        artifacts=[
            SimpleNamespace(artifact_id=key, status=ExportArtifactStatus.PARTIAL
                            if key in {"group_analysis", "summary_charts"} else ExportArtifactStatus.COMPLETE,
                            diagnostic_ids=("group_analysis-1",) if key == "group_analysis" else ())
            for key in ("workbook", "summary_charts", "group_analysis", "html_dashboard")
        ],
    )
    monkeypatch.setattr(release_smoke, "build_headless_report_analysis_fixture",
                        lambda *_: (str(tmp_path / "synthetic.sqlite"), []))
    monkeypatch.setattr(export_data_thread, "ExportDataThread",
                        lambda request: SimpleNamespace(run=lambda: None, export_run_result=result))
    with pytest.raises(ValueError, match="export"):
        release_smoke._export_reference(tmp_path, [])
