from __future__ import annotations

import ast
from datetime import date
import http.client
import io
import json
from pathlib import Path
import subprocess

import pytest

from scripts import security_audit


def test_requirements_declare_all_runtime_import_packages():
    result = security_audit.audit_import_coverage(security_audit.REPO_ROOT)

    assert not result.errors


def test_security_audit_scans_canonical_source_tree():
    assert "src/metroliza" in security_audit.IMPORT_SCAN_DIRS
    assert "src/metroliza" in security_audit.BANDIT_SCAN_DIRS


def test_internal_hexafe_dependencies_are_full_sha_pins():
    result = security_audit.audit_internal_dependency_pins(security_audit.REPO_ROOT, sibling_root=None)

    errors_without_checkout = [
        error for error in result.errors if "Sibling repo" not in error and "checkout" not in error
    ]
    assert not errors_without_checkout


def test_security_tool_dependencies_are_declared():
    packages = security_audit.declared_packages(security_audit.REPO_ROOT)

    assert security_audit.normalize_package_name("Pillow") in packages
    assert security_audit.normalize_package_name("pip-audit") in packages
    assert security_audit.normalize_package_name("bandit") in packages


def test_candidate_host_dependency_remains_declared_and_vulnerability_audited(tmp_path):
    for name in security_audit.REQUIREMENT_FILES:
        (tmp_path / name).write_text("")
    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "host.py").write_text("from playwright.sync_api import sync_playwright\n")
    missing = security_audit.audit_import_coverage(tmp_path)
    assert any("not declared" in error for error in missing.errors)
    (tmp_path / "requirements-windows-candidate-host.txt").write_text("playwright==1.63.0\n")
    assert security_audit.audit_import_coverage(tmp_path).errors == []
    lines, _ = security_audit.build_public_audit_requirements(tmp_path, sibling_root=None)
    assert "playwright==1.63.0" in lines


def test_public_audit_requirements_exclude_internal_git_pins():
    lines, warnings = security_audit.build_public_audit_requirements(
        security_audit.REPO_ROOT, sibling_root=None
    )
    joined = "\n".join(lines)

    assert "git+https://github.com/hexafe" not in joined
    assert "hexafe-groupstats" not in joined
    assert "hexafe-plotstats" not in joined
    assert "oznak" not in joined
    assert "Pillow==13.0.0" in lines
    assert "google-auth-oauthlib==1.5.0" in lines
    assert warnings


def test_secret_scan_covers_supported_text_formats_without_echoing_values(tmp_path):
    secret_value = "AbCdEfGhIjKlMnOpQrStUvWxYz123456"
    paths = []
    for index, suffix in enumerate(
        (
            ".py",
            ".yaml",
            ".toml",
            ".ini",
            ".json",
            ".env",
            ".env.production",
            ".cfg",
            ".conf",
            ".ps1",
            ".sh",
            ".txt",
            "",
        )
    ):
        name = suffix if suffix.startswith(".env") else f"config_{index}{suffix}"
        path = tmp_path / name
        path.write_text(f'client_secret = "{secret_value}"\n', encoding="utf-8")
        paths.append(name)

    result = security_audit.scan_secret_paths(tmp_path, paths, waivers={})

    assert len(result.errors) == len(paths)
    assert all(secret_value not in error for error in result.errors)


def test_secret_scan_checks_concrete_patterns_in_any_small_utf8_file(tmp_path):
    private_key_marker = "-----BEGIN " + "PRIVATE KEY-----"
    github_token = "ghp_" + ("A" * 30)
    paths_and_content = {
        "release-signing.pem": private_key_marker,
        "release-signing.key": private_key_marker,
        "Containerfile": github_token,
        "opaque.custom-extension": github_token,
    }
    for name, content in paths_and_content.items():
        (tmp_path / name).write_text(content, encoding="utf-8")

    result = security_audit.scan_secret_paths(
        tmp_path,
        paths_and_content,
        waivers={},
    )

    assert len(result.errors) == len(paths_and_content)
    assert all(
        content not in error
        for error in result.errors
        for content in paths_and_content.values()
    )


def test_secret_scan_fails_closed_for_invalid_text_candidate_in_ci_mode(tmp_path):
    candidate = tmp_path / "secrets.env"
    candidate.write_bytes(b"\xff\xfe\x00")

    local_result = security_audit.scan_secret_paths(
        tmp_path,
        (candidate.name,),
        waivers={},
    )
    ci_result = security_audit.scan_secret_paths(
        tmp_path,
        (candidate.name,),
        waivers={},
        fail_on_unreadable=True,
    )

    assert local_result.errors == []
    assert any("not valid UTF-8" in warning for warning in local_result.warnings)
    assert any("not valid UTF-8" in error for error in ci_result.errors)


def test_secret_scan_fails_closed_for_oversized_text_candidate_in_ci_mode(tmp_path):
    candidate = tmp_path / "secrets.env"
    candidate.write_bytes(b"x" * (security_audit.MAX_SECRET_SCAN_BYTES + 1))

    result = security_audit.scan_secret_paths(
        tmp_path,
        (candidate.name,),
        waivers={},
        fail_on_unreadable=True,
    )

    assert result.errors == [
        f"secrets.env: secret-scan text candidate exceeds "
        f"{security_audit.MAX_SECRET_SCAN_BYTES} byte limit"
    ]


def test_github_actions_environment_enables_strict_secret_scan(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    assert security_audit._running_in_ci() is True


def test_secret_scan_rejects_short_hex_and_marker_substring_credentials(tmp_path):
    secret_values = {
        "short.json": "A1!x",
        "hex.env": "0123456789abcdef0123456789abcdef",
        "short.env": "A1!x",
        "marker.toml": "sample-AbCdEf0123456789!",
    }
    for name, secret_value in secret_values.items():
        if name.endswith(".json"):
            text = json.dumps({"access_token": secret_value})
        elif name.endswith(".env"):
            text = f"access_token={secret_value}\n"
        else:
            text = f'access_token = "{secret_value}"\n'
        (tmp_path / name).write_text(text, encoding="utf-8")

    result = security_audit.scan_secret_paths(tmp_path, secret_values, waivers={})

    assert len(result.errors) == len(secret_values)
    assert all(
        secret_value not in error
        for error in result.errors
        for secret_value in secret_values.values()
    )


def test_secret_scan_preserves_explicit_placeholder_fixtures(tmp_path):
    placeholder_values = (
        "<redacted>",
        "YOUR_CLIENT_SECRET",
        "diagnostic-access-token",
        "json-secret",
        "secret123",
        "should-not-persist",
        "test-only-token",
        "${{ secrets.API_KEY }}",
        "{secret_value}",
        "abcdefghijklmnopqrstuvwxyz012345",
    )
    paths = []
    for index, placeholder_value in enumerate(placeholder_values):
        name = f"placeholder_{index}.json"
        (tmp_path / name).write_text(
            json.dumps({"access_token": placeholder_value}),
            encoding="utf-8",
        )
        paths.append(name)

    result = security_audit.scan_secret_paths(tmp_path, paths, waivers={})

    assert result.errors == []


def test_secret_scan_ignores_python_runtime_credential_expressions(tmp_path):
    source_path = tmp_path / "runtime.py"
    source_path.write_text(
        "access_token = credentials.token\n"
        "refresh_token = token_payload.get('refresh_token')\n"
        "password = env_password\n",
        encoding="utf-8",
    )

    result = security_audit.scan_secret_paths(tmp_path, (source_path.name,), waivers={})

    assert result.errors == []


def test_secret_scan_allows_only_fixture_or_example_waivers(tmp_path):
    result = security_audit.scan_secret_paths(
        tmp_path,
        (),
        waivers={"src/metroliza/runtime.py": "too noisy"},
    )

    assert result.errors == [
        "Secret-scan waiver must be fixture/example-only: "
        "src/metroliza/runtime.py (too noisy)"
    ]


def test_secret_scan_ignores_deleted_blocked_credential_paths(tmp_path):
    result = security_audit.scan_secret_paths(
        tmp_path,
        ("config/token.json", "config/credentials.json"),
        waivers={},
    )

    assert result.errors == []


def test_secret_scan_blocks_suffixed_credential_filenames(tmp_path):
    credential_path = tmp_path / "customer.token.json"
    credential_path.write_text("{}", encoding="utf-8")

    result = security_audit.scan_secret_paths(
        tmp_path,
        (credential_path.name,),
        waivers={},
    )

    assert result.errors == [
        "customer.token.json: filename is reserved for untracked credentials"
    ]


def test_ci_bandit_medium_gate_accepts_only_reviewed_unexpired_fingerprints(tmp_path):
    source_path = tmp_path / "src" / "query.py"
    source_path.parent.mkdir(parents=True)
    source_path.write_text("query = f'SELECT {column}'\n", encoding="utf-8")
    finding = {
        "filename": str(source_path),
        "line_number": 1,
        "test_id": "B608",
        "issue_severity": "MEDIUM",
        "issue_text": "Possible SQL injection vector",
        "code": "1 query = f'SELECT {column}'\n",
    }
    fingerprint = security_audit.bandit_issue_fingerprint(
        tmp_path,
        finding,
        repository="metroliza",
    )
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "repository": "metroliza",
                        "fingerprint": fingerprint,
                        "test_id": "B608",
                        "path": "src/query.py",
                        "owner": "Security",
                        "rationale": "Identifier is allowlisted before interpolation.",
                        "expires_on": "2099-12-31",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    accepted = security_audit._audit_medium_bandit_results(
        tmp_path,
        [finding],
        repository="metroliza",
        baseline_path=baseline_path,
    )
    changed = dict(finding, code="1 query = f'DELETE {column}'\n")
    rejected = security_audit._audit_medium_bandit_results(
        tmp_path,
        [changed],
        repository="metroliza",
        baseline_path=baseline_path,
    )

    assert accepted.errors == []
    assert accepted.warnings
    assert any("Unbaselined Bandit medium finding" in error for error in rejected.errors)


def _vulnerability(*identifiers, fixes=()):
    return {"id": "GHSA-test", "aliases": list(identifiers), "fix_versions": list(fixes)}


APPROVED = "CVE-2026-137940"


def _report(*vulnerabilities, name="pillow", version="13.0.0"):
    return {
        "dependencies": [
            {"name": "scipy", "version": "1.17.1", "vulns": []},
            {"name": name, "version": version, "vulns": list(vulnerabilities)},
        ]
    }


def _pillow_exception():
    return security_audit.AdvisoryException(
        package="pillow",
        package_version="13.0.0",
        advisory=APPROVED,
        owner="owner",
        rationale="reviewed",
        expires_on=date(2027, 1, 19),
    )


def _evaluate(report, *, today=date(2026, 12, 23), published_fixes=lambda entry, identifiers: []):
    return security_audit.evaluate_pip_audit_report(
        report, [_pillow_exception()], today=today, published_fixes=published_fixes
    )


def test_reviewed_advisory_exception_is_accepted_through_its_last_day():
    result = _evaluate(_report(_vulnerability(APPROVED)), today=date(2027, 1, 19))
    assert result.errors == []
    assert "accepted until 2027-01-19" in result.warnings[0]


@pytest.mark.parametrize(
    "report",
    [
        _report(_vulnerability(APPROVED, fixes=["13.0.1"])),
        _report(_vulnerability(APPROVED), version="12.9.0"),
        _report(_vulnerability("CVE-2026-999999")),
        _report(_vulnerability(APPROVED, "CVE-2026-999999")),
        _report(_vulnerability()),
        _report(_vulnerability(APPROVED), name="numpy"),
        {"dependencies": [{"name": "pillow", "skip_reason": "not found"}]},
        {"dependencies": [{"name": "pillow"}]},
        {"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": None}]},
        {"dependencies": [None]},
        _report({"id": APPROVED, "aliases": []}),
        _report({"id": APPROVED, "aliases": [], "fix_versions": None}),
        {"dependencies": []},
        [],
    ],
    ids=[
        "fix-released",
        "other-version",
        "other-advisory",
        "merged-with-other-cve",
        "no-cve",
        "other-package",
        "skipped",
        "no-version",
        "null-vulns",
        "null-entry",
        "no-fix-field",
        "null-fix-field",
        "empty",
        "not-a-report",
    ],
)
def test_advisory_exception_does_not_cover_anything_else(report):
    assert _evaluate(report).errors


def test_a_second_vulnerability_is_reported_next_to_the_accepted_one():
    result = _evaluate(_report(_vulnerability(APPROVED), _vulnerability("CVE-2026-999999")))
    assert len(result.errors) == 1
    assert "CVE-2026-999999" in result.errors[0]


def test_expired_exception_fails_even_when_its_advisory_is_gone():
    assert "expired" in _evaluate(_report(), today=date(2027, 1, 20)).errors[0]
    expired = _evaluate(_report(_vulnerability(APPROVED)), today=date(2027, 1, 20))
    assert len(expired.errors) == 2
    assert expired.warnings == []


def test_fix_hidden_by_merged_pip_audit_records_is_found_on_pypi(monkeypatch):
    records = [
        {"id": "PYSEC-1", "aliases": [APPROVED], "fixed_in": []},
        {"id": "GHSA-test", "aliases": ["PYSEC-1"], "fixed_in": ["13.0.1"]},
        {"id": "GHSA-2", "aliases": ["CVE-2026-999999"], "fixed_in": ["99"]},
    ]
    requested = []

    def urlopen(url, timeout):
        requested.append(url)
        return io.BytesIO(json.dumps({"vulnerabilities": records}).encode())

    monkeypatch.setattr(security_audit.urllib.request, "urlopen", urlopen)
    fetch = security_audit.fetch_published_fixes
    result = _evaluate(_report(_vulnerability(APPROVED)), published_fixes=fetch)
    assert requested == ["https://pypi.org/pypi/pillow/13.0.0/json"]
    assert "has a fixed release (13.0.1)" in result.errors[0]
    records[:] = [records[2]]
    assert _evaluate(_report(_vulnerability(APPROVED)), published_fixes=fetch).errors


def test_unreachable_pypi_does_not_accept_the_exception():
    for failure in (OSError("offline"), http.client.IncompleteRead(b"")):

        def unavailable(entry, identifiers, failure=failure):
            raise failure

        result = _evaluate(_report(_vulnerability(APPROVED)), published_fixes=unavailable)
        assert "could not confirm" in result.errors[0]
        assert result.warnings == []


def _exceptions_json(**changes):
    entry = {
        "package": "Pillow",
        "package_version": "13.0.0",
        "advisory": APPROVED,
        "owner": "owner",
        "rationale": "reviewed",
        "expires_on": "9999-12-31",
        **changes,
    }
    return json.dumps({"version": 1, "entries": [entry]})


@pytest.mark.parametrize(
    "content",
    [
        "{",
        "[]",
        '{"version": 2, "entries": []}',
        '{"version": 1, "entries": [{}]}',
        '{"version": 1, "entries": ["pillow"]}',
        _exceptions_json(owner=" "),
        _exceptions_json(owner=None),
        _exceptions_json(rationale=None),
        _exceptions_json(expires_on="soon"),
    ],
)
def test_invalid_advisory_exceptions_fail_closed(tmp_path, content):
    path = tmp_path / "exceptions.json"
    path.write_text(content, encoding="utf-8")
    exceptions, errors = security_audit.load_advisory_exceptions(path)
    assert exceptions == []
    assert errors


def test_committed_advisory_exceptions_are_valid():
    _, errors = security_audit.load_advisory_exceptions(security_audit.ADVISORY_EXCEPTIONS_PATH)
    assert errors == []


@pytest.fixture
def run_gate(monkeypatch, tmp_path):
    def run(returncode, report, *, exceptions=_exceptions_json()):
        path = tmp_path / "exceptions.json"
        if exceptions is not None:
            path.write_text(exceptions, encoding="utf-8")
        stdout = report if isinstance(report, str) else json.dumps(report)
        monkeypatch.setattr(
            security_audit,
            "run_command",
            lambda command, cwd: subprocess.CompletedProcess(command, returncode, stdout, "note"),
        )
        records = [{"id": APPROVED, "aliases": [], "fixed_in": []}]
        monkeypatch.setattr(
            security_audit.urllib.request,
            "urlopen",
            lambda url, timeout: io.BytesIO(json.dumps({"vulnerabilities": records}).encode()),
        )
        return security_audit.run_pip_audit(
            security_audit.REPO_ROOT, None, exceptions_path=path
        )

    return run


def test_gate_passes_only_the_approved_advisory(run_gate):
    accepted = run_gate(1, _report(_vulnerability(APPROVED)))
    assert accepted.errors == []
    assert any("accepted until" in warning for warning in accepted.warnings)
    assert run_gate(0, _report()).errors == []


@pytest.mark.parametrize(
    ("returncode", "report", "expected"),
    [
        (1, _report(_vulnerability("CVE-2026-999999"), name="numpy"), "CVE-2026-999999"),
        (
            1,
            _report(_vulnerability(APPROVED), _vulnerability("CVE-2026-999999")),
            "CVE-2026-999999",
        ),
        (1, "", "no readable report"),
        (2, _report(), "exit code 2"),
        (1, _report(), "exit code 1"),
        (2, _report(_vulnerability(APPROVED)), "exit code 2"),
    ],
    ids=["other", "approved-and-other", "no-report", "tool-failure", "unexplained", "failed-run"],
)
def test_gate_reports_everything_else(run_gate, returncode, report, expected):
    errors = run_gate(returncode, report).errors
    assert any(expected in error for error in errors), errors


def test_gate_fails_without_a_readable_exceptions_file(run_gate):
    assert run_gate(0, _report(), exceptions=None).errors


def test_sources_do_not_use_the_excepted_pillow_module():
    offenders = [
        path.relative_to(security_audit.REPO_ROOT).as_posix()
        for path in security_audit.iter_python_files(
            security_audit.REPO_ROOT, ("src/metroliza", "modules", "scripts")
        )
        if _mentions_imagemath(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def _mentions_imagemath(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] + [getattr(node, "module", None) or ""]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value]
        else:
            continue
        if any("ImageMath" in name for name in names):
            return True
    return False


@pytest.mark.parametrize(
    "source",
    ["from PIL import ImageMath", "import PIL.ImageMath", "PIL.ImageMath", "f('PIL.ImageMath')"],
)
def test_imagemath_detector_sees_every_import_form(source):
    assert _mentions_imagemath(source)


def test_exact_windows_and_lock_versions_are_looked_up_without_internal_packages():
    names = {}
    for path in security_audit.PINNED_CLOSURE_FILES:
        lines = security_audit.pinned_closure_requirements(security_audit.REPO_ROOT, path)
        assert lines, path
        assert all("==" in line for line in lines), path
        names[path] = {line.split("==")[0].lower() for line in lines}
    windows = names["packaging/windows-rc-constraints.txt"]
    assert {"oauthlib", "urllib3", "pillow"} <= windows
    assert not {"oznak", "hexafe-groupstats", "hexafe-plotstats"} & windows


def test_vulnerable_transitive_windows_pin_fails_the_gate(monkeypatch, tmp_path):
    def run_command(command, cwd):
        requirements = Path(command[-1]).read_text(encoding="utf-8")
        vulnerable = "--no-deps" in command and "urllib3==" in requirements
        found = [_vulnerability("CVE-2026-999999")] if vulnerable else []
        report = json.dumps(_report(*found, name="urllib3", version="1"))
        return subprocess.CompletedProcess(command, int(vulnerable), report, "")

    monkeypatch.setattr(security_audit, "run_command", run_command)
    path = tmp_path / "exceptions.json"
    path.write_text('{"version": 1, "entries": []}', encoding="utf-8")
    result = security_audit.run_pip_audit(security_audit.REPO_ROOT, None, exceptions_path=path)
    assert len(result.errors) == 1
    assert "urllib3 1: CVE-2026-999999" in result.errors[0]
