"""Regression controls for the #920 release review."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

from scripts import release_zip, run_release_smoke as driver, sync_release_metadata as sync
from tests.test_release_zip import _stage_release


@pytest.mark.parametrize("branch", ["dependabot/pip/foo-1.0.0rc1", "fix/920-rc-3-notes"])
def test_prerelease_dependency_or_topic_is_not_an_rc_branch(monkeypatch, branch):
    monkeypatch.setenv("GITHUB_REF", "refs/pull/42/merge")
    monkeypatch.setenv("GITHUB_HEAD_REF", branch)
    monkeypatch.setenv("GITHUB_BASE_REF", "dev")
    sync.check_release_ref("0.8.0-dev.12", candidate=False)


def test_pinned_input_digest_covers_entire_normalized_fixture(tmp_path, monkeypatch):
    from metroliza.app import release_smoke

    data = b"x" * 1024 + b"\r\n" + b"trailing"
    (tmp_path / "reference_reports.json").write_bytes(data)
    monkeypatch.setenv("METROLIZA_STARTUP_SMOKE", "1")
    monkeypatch.setenv("METROLIZA_RELEASE_SMOKE_ROOT", str(tmp_path / "outputs"))
    hashed = []

    def sha256(raw):
        hashed.append(raw)
        return hashlib.sha256(raw)

    monkeypatch.setattr(release_smoke, "hashlib", SimpleNamespace(sha256=sha256))
    with pytest.raises(ValueError, match="inputs"):
        release_smoke.run_release_smoke()
    assert hashed == [data.replace(b"\r\n", b"\n")]


def test_both_zip_checks_require_the_reports_receipt():
    jobs = yaml.load((driver.ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
    for job in ("windows-candidate-acceptance", "windows-release-zip-download-check"):
        steps = jobs[job]["steps"]
        verify, = [s for s in steps if "release_zip.py verify" in s.get("run", "")]
        assert "--reports-smoke" in verify["run"] and "reports-smoke.json" in verify["run"]
        assert "continue-on-error" not in verify
        transfer, = [s for s in steps if s.get("with", {}).get("name") == "windows-reports-smoke"]
        if job == "windows-candidate-acceptance":
            assert "upload-artifact@" in transfer["uses"]
            assert transfer["with"]["path"].endswith("/release/reports-smoke.json")
            assert transfer["with"]["if-no-files-found"] == "error"
        else:
            assert "download-artifact@" in transfer["uses"] and steps.index(transfer) < steps.index(verify)


def test_zip_cli_binds_the_actual_smoked_windows_launcher(tmp_path):
    version = "0.8.0-rc.3"
    exe = _stage_release(tmp_path, name=f"Metroliza-{version}-windows-x64.exe", label=version, version=version)
    archive = release_zip.assemble(exe, tmp_path / exe.with_suffix(".zip").name)
    smoke = tmp_path / "reports-smoke.json"
    output = tmp_path / "verified.json"
    args = ["verify", str(archive), "--reports-smoke", str(smoke), "--receipt", str(output)]
    record = {"journey": "reports-912", "status": "passed", "platform": "win32",
              "version": version, "sha256": hashlib.sha256(exe.read_bytes()).hexdigest()}
    assert release_zip.main(args) == 1
    for field in record:
        smoke.write_text(json.dumps({**record, field: "wrong"}), encoding="utf-8")
        assert release_zip.main(args) == 1
        assert not output.exists()
    smoke.write_text(json.dumps(record), encoding="utf-8")
    assert release_zip.main(args) == 0
    assert json.loads(output.read_text())["reports_smoke"] == record


def test_bounded_failure_tail_contains_no_raw_output(tmp_path, capsys):
    program = (
        "import sys; print('private-marker=' + 'x'*100000, flush=True); "
        "print('ValueError: unexpected release smoke export outcome', file=sys.stderr); "
        "print('RuntimeError: confidential-marker', file=sys.stderr); sys.exit(7)"
    )
    with pytest.raises(subprocess.CalledProcessError) as failure:
        driver._run_smoke_child([sys.executable, "-c", program], cwd=tmp_path,
                                env=driver._environment(tmp_path), check=True, timeout=10)
    assert failure.value.returncode == 7
    log = (tmp_path / "smoke.log").read_bytes()
    tail = capsys.readouterr().err
    assert 0 < len(log) <= 8192 and 0 < len(tail) <= 2048
    for text in (log.decode(), tail):
        assert "unexpected release smoke export outcome" in text
        assert "private-marker" not in text and "confidential-marker" not in text


@pytest.mark.parametrize("failed", [True, False])
def test_locked_cleanup_preserves_primary_result(tmp_path, monkeypatch, capsys, failed):
    artifact = tmp_path / "synthetic"
    artifact.write_bytes(b"fixture")
    receipt = tmp_path / "receipt.json"
    monkeypatch.setattr(driver, "_run_smoke_child", lambda *a, **kw: None)

    def verify(*a, **kw):
        if failed:
            raise ValueError("primary smoke failure")

    def locked(*a, **kw):
        raise PermissionError("private-path")

    monkeypatch.setattr(driver, "verify_release_smoke", verify)
    monkeypatch.setattr(driver.tempfile, "mkdtemp", lambda **kw: str(tmp_path))
    monkeypatch.setattr(driver.shutil, "rmtree", locked)
    if failed:
        with pytest.raises(ValueError, match="primary smoke failure"):
            driver.qualify_release_artifact(artifact, None, receipt)
    else:
        driver.qualify_release_artifact(artifact, None, receipt)
    assert receipt.exists() is not failed
    warning = capsys.readouterr().err
    assert "cleanup" in warning and "private-path" not in warning


@pytest.mark.parametrize("windows", [False, True])
def test_timeout_stops_the_owned_process_tree_before_return(tmp_path, monkeypatch, windows, capsys):
    from io import BytesIO
    from scripts import ocr_diagnostic_contract as ownership

    events = []
    timeout = subprocess.TimeoutExpired(["synthetic"], 1)

    def wait(**kw):
        if kw["timeout"] == 1:
            events.append("timeout")
            raise timeout
        events.append("reaped")

    child = SimpleNamespace(pid=4321, wait=wait, stdout=BytesIO(b"RuntimeError: private-path\n"),
                            poll=lambda: None, kill=lambda: events.append("kill"))
    job = SimpleNamespace(
        assign=lambda p: events.append(("assign", p.pid)),
        resume=lambda p: events.append(("resume", p.pid)),
        terminate_and_wait=lambda: events.append("stop job"),
        wait=lambda p: events.append(("wait job", p.pid)),
        close=lambda: events.append("close job"),
    )

    def launch(*args, **kw):
        assert kw["start_new_session"] is not windows
        assert kw["creationflags"] == (4 if windows else 0)
        return child

    platform = SimpleNamespace(name="nt" if windows else "posix",
                               killpg=lambda pid, sig: events.append(("stop group", pid)))
    monkeypatch.setattr(driver, "os", platform)
    monkeypatch.setattr(ownership, "os", platform)
    monkeypatch.setattr(driver, "_WindowsJob", lambda: job)
    monkeypatch.setattr(driver.subprocess, "Popen", launch)
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        driver._run_smoke_child(["synthetic"], cwd=tmp_path, env={}, check=True, timeout=1)
    assert caught.value is timeout and child.stdout.closed
    if windows:
        assert events[:3] == [("assign", child.pid), ("resume", child.pid), "timeout"]
        assert events[3:7] == ["stop job", "kill", "reaped", ("wait job", child.pid)]
        assert events[-1] == "close job"
    else:
        assert events == ["timeout", ("stop group", child.pid), "kill", "reaped"]
    assert "private-path" not in capsys.readouterr().err
