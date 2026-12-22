import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.vendored_plotly import PLOTLY_ASSET_DIRECTORY, PLOTLY_ASSET_HASHES, PLOTLY_NOTICE_FILENAME


def test_onefile_spec_includes_builtin_cmm_parser_hiddenimport():
    spec_text = Path("packaging/metroliza_onefile.spec").read_text(encoding="utf-8")
    common_text = Path("packaging/pyinstaller_common.py").read_text(encoding="utf-8")

    assert "build_pyinstaller_collection" in spec_text
    assert 'metroliza_package_entry.py' in spec_text
    assert 'pathex=[str(ROOT_DIR / "src"), str(ROOT_DIR)]' in spec_text
    assert "metroliza.parsing.cmm_report_parser" in common_text
    assert "metroliza.parsing.report_parser_factory" in common_text
    assert "metroliza.reports.header_ocr_corrections" in common_text
    assert "metroliza.charts.native_chart_compositor" in common_text
    assert "modules.cmm_report_parser" in common_text
    assert "modules.native_chart_compositor" in common_text
    assert "_metroliza_cmm_native" in common_text
    assert "_metroliza_chart_native" in common_text
    assert "_metroliza_group_stats_native" in common_text
    assert "_metroliza_comparison_stats_native" in common_text
    assert "_metroliza_distribution_fit_native" in common_text
    assert "modules.header_ocr_backend" in common_text
    assert "modules.header_ocr_geometry" in common_text
    assert "modules.header_ocr_corrections" in common_text


def test_onefile_spec_collects_hexafe_groupstats_hiddenimports():
    spec_text = Path("packaging/pyinstaller_common.py").read_text(encoding="utf-8")

    assert 'collect_required_runtime_assets("hexafe_groupstats")' in spec_text
    assert '"hexafe_groupstats"' in spec_text
    assert "*hexafe_groupstats_hiddenimports" in spec_text


def test_onefile_spec_collects_hexafe_plotstats_hiddenimports():
    spec_text = Path("packaging/pyinstaller_common.py").read_text(encoding="utf-8")

    assert 'collect_required_runtime_assets("hexafe_plotstats")' in spec_text
    assert 'collect_optional_distribution_metadata("hexafe-plotstats")' in spec_text
    assert '"hexafe_plotstats"' in spec_text
    assert "*hexafe_plotstats_hiddenimports" in spec_text


def test_onefile_spec_collects_optional_oznak_hiddenimports():
    spec_text = Path("packaging/pyinstaller_common.py").read_text(encoding="utf-8")

    assert 'collect_required_runtime_assets("oznak")' in spec_text
    assert 'collect_optional_distribution_metadata("oznak")' in spec_text
    assert '"oznak"' in spec_text
    assert "*oznak_hiddenimports" in spec_text


def test_onefile_spec_collects_ocr_runtime_assets_and_model_data():
    spec_text = Path("packaging/pyinstaller_common.py").read_text(encoding="utf-8")

    assert "copy_metadata" in spec_text
    assert 'collect_required_runtime_assets(\n        "rapidocr"\n    )' in spec_text
    assert 'collect_required_runtime_assets("onnxruntime")' in spec_text
    assert 'collect_required_runtime_assets(\n            "openvino"\n        )' in spec_text
    assert "flavor_includes_openvino(resolve_build_flavor())" in spec_text
    assert 'collect_required_runtime_assets("cv2")' in spec_text
    assert 'collect_required_runtime_assets("numpy")' in spec_text
    assert 'collect_optional_distribution_metadata("rapidocr")' in spec_text
    assert 'collect_optional_distribution_metadata("onnxruntime")' in spec_text
    assert 'openvino_metadata = collect_optional_distribution_metadata("openvino")' in spec_text
    assert 'collect_optional_distribution_metadata("opencv-python")' in spec_text
    assert 'collect_optional_distribution_metadata("numpy")' in spec_text
    assert "collect_optional_vendored_model_data(root_dir)" in spec_text
    assert 'root_dir / "ocr_models"' in spec_text
    assert 'root_dir / "modules" / "ocr_models"' in spec_text
    assert 'root_dir / "src" / "metroliza" / "resources" / "ocr_models"' in spec_text
    assert "THIRD_PARTY_NOTICES.md" in spec_text
    assert "third_party_notice_datas" in spec_text
    assert "*rapidocr_hiddenimports" in spec_text
    assert "*onnxruntime_hiddenimports" in spec_text
    assert "*openvino_hiddenimports" in spec_text
    assert "*cv2_hiddenimports" in spec_text
    assert "*numpy_hiddenimports" in spec_text


def test_windows_pyinstaller_build_validates_ocr_packaging_inputs():
    script_text = Path("build_windows_exe.ps1").read_text(encoding="utf-8")

    assert "@('-3.14', '-m', 'venv', $venvDir)" in script_text
    assert "@('-3', '-m', 'venv', $venvDir)" not in script_text
    assert "sys.version_info[:2] == (3, 11)" in script_text
    assert "Assert-BuildPythonVersion" in script_text
    assert "[ValidateSet('onefile', 'onedir', 'both')]" in script_text
    assert "[string]$Mode = 'both'" in script_text
    assert "packaging/metroliza_onefile.spec" in script_text
    assert "packaging/metroliza_onedir.spec" in script_text
    assert "requirements-build.txt" in script_text
    assert "requirements-ocr.txt" in script_text
    assert "scripts/validate_packaged_pdf_parser.py" in script_text
    assert "--require-header-ocr" in script_text
    assert "Validating Oznak packaging inputs" in script_text
    assert "importlib.util.find_spec('oznak')" in script_text


def test_nuitka_includes_all_native_acceleration_modules_when_available():
    script = Path("packaging/build_nuitka.ps1").read_text(encoding="utf-8")

    for module_name in (
        "_metroliza_cmm_native",
        "_metroliza_chart_native",
        "_metroliza_group_stats_native",
        "_metroliza_comparison_stats_native",
        "_metroliza_distribution_fit_native",
    ):
        assert f"find_spec('{module_name}')" in script
        assert f"'--include-module={module_name}'" in script


@pytest.fixture
def nuitka_build(tmp_path, monkeypatch):
    powershell = shutil.which("pwsh")
    if powershell is None:
        pytest.skip("PowerShell Core is not installed")
    clang_commands = ("clang-cl", "clang") if sys.platform == "win32" else ("clang", "clang++")
    if not any(shutil.which(name) for name in clang_commands):
        pytest.skip("A Clang executable is needed by the build script's compiler probe")

    root = Path(__file__).resolve().parents[1]
    for relative in (
        "packaging/build_nuitka.ps1", "THIRD_PARTY_NOTICES.md",
        "scripts/build_provenance.py", "scripts/validate_packaged_pdf_parser.py", "src/metroliza/app/version.py",
    ):
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, destination)
    asset_dir = Path("src") / PLOTLY_ASSET_DIRECTORY
    shutil.copytree(root / asset_dir, tmp_path / asset_dir)
    monkeypatch.setenv("PYTHONPATH", str(root / "src"))
    monkeypatch.setenv("METROLIZA_BUILD_GIT_SHA", "1" * 40)
    monkeypatch.setenv("METROLIZA_BUILD_GIT_DIRTY", "false")
    monkeypatch.setenv("METROLIZA_BUILD_FLAVOR", "user")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252:strict")
    monkeypatch.setenv("METROLIZA_TEST_NUITKA_PYTHON", sys.executable)
    monkeypatch.setenv("METROLIZA_TEST_NUITKA_STAGER", str(root / "scripts/stage_release_notices.py"))

    # The fake compiler consumes Nuitka's flags and emits independently controlled outputs.
    (tmp_path / "compile-fixture.py").write_text(
        """
import os
from pathlib import Path
import sys
from xml.etree import ElementTree as ET

entry, *flags = sys.argv[1:]
options = dict(flag[2:].split('=', 1) for flag in flags if '=' in flag)
output = Path(options['output-dir'])
report = Path(options['report'])
assert (output.parent / 'build_provenance.json').is_file(), 'provenance must precede compilation'
assert ('--standalone' in flags) != ('--onefile' in flags)
mode = 'standalone' if '--standalone' in flags else 'onefile'
behavior = os.environ['METROLIZA_TEST_NUITKA_BEHAVIOR']
if behavior == 'wrong-mode':
    mode = 'standalone' if mode == 'onefile' else 'onefile'
name = Path(options['output-filename'])
if sys.platform == 'win32' and name.suffix.lower() != '.exe':
    name = name.with_name(name.name + '.exe')
artifact = output / name
if mode == 'standalone':
    folder = options.get('output-folder-name', Path(entry).stem + '.dist')
    artifact = output / folder / name.name
content = os.environ['METROLIZA_TEST_NUITKA_PAYLOAD'].encode('utf-8')
if behavior == 'empty-executable':
    content = b''
if behavior != 'missing-executable':
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(content[:-1] if behavior == 'truncated-executable' else content)
if behavior != 'missing-report':
    report_mode = mode
    if behavior == 'wrong-mode-report':
        report_mode = 'standalone' if mode == 'onefile' else 'onefile'
    completion = 'no' if behavior == 'incomplete-report' else 'yes'
    document = ET.Element('nuitka-compilation-report', completion=completion, mode=report_mode)
    node = 'python_binary' if report_mode == 'standalone' else 'onefile_binary'
    ET.SubElement(document, node, filename=artifact.name, size=str(len(content)))
    reported_path = artifact.with_name('wrong.exe') if behavior == 'wrong-report-path' else artifact
    recorded = Path('${cwd}') / reported_path.relative_to(Path.cwd())
    ET.SubElement(document, 'output', run_filename=str(recorded))
    ET.ElementTree(document).write(report, encoding='utf8')
if behavior == 'compiler-error':
    sys.exit(12)
if behavior == 'source-edit':
    Path('tracked-source.txt').write_text('changed during build', encoding='utf-8')
""",
        encoding="utf-8",
    )
    wrapper = tmp_path / "run-test.ps1"
    wrapper.write_text(
        r"""
param([string]$EntryPoint, [string]$OutputName, [string]$OutputDirectory,
      [string]$Mode, [switch]$FastDev)

function python {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq '-c') {
        if ($args[1] -match 'PyQt5|_metroliza_|openvino') { $global:LASTEXITCODE = 1 }
        return
    }
    [IO.File]::AppendAllText((Join-Path $PSScriptRoot 'calls.jsonl'),
        (ConvertTo-Json -InputObject @($args) -Compress) + [Environment]::NewLine)
    if ($args[0] -eq '-m' -and $args[1] -eq 'nuitka') {
        $compilerArgs = @($args | Select-Object -Skip 2)
        & $env:METROLIZA_TEST_NUITKA_PYTHON ./compile-fixture.py @compilerArgs
        return
    }
    $command = Split-Path $args[0] -Leaf
    $scriptArgs = @($args | Select-Object -Skip 1)
    if ($command -eq 'build_provenance.py') {
        & $env:METROLIZA_TEST_NUITKA_PYTHON $args[0] @scriptArgs
    } elseif ($command -eq 'stage_release_notices.py') {
        & $env:METROLIZA_TEST_NUITKA_PYTHON $env:METROLIZA_TEST_NUITKA_STAGER @scriptArgs
    } elseif ($command -notin @('vendored_plotly.py', 'validate_packaged_pdf_parser.py')) {
        throw "Unexpected command in the isolated Nuitka build test: $command"
    }
}
$encodingBefore = $env:PYTHONIOENCODING
try {
    & ./packaging/build_nuitka.ps1 -CompilerStrategy clang @PSBoundParameters
} finally {
    if ($env:PYTHONIOENCODING -cne $encodingBefore) {
        throw 'Nuitka build changed the caller Python output encoding'
    }
}
""",
        encoding="utf-8",
    )

    def run(
        *mode_args, entry_name="application.py", output_name="example.exe", output_directory=None,
        behavior="success", payload="compiled fixture", timestamp="2026-01-02T03:04:05Z",
    ):
        (tmp_path / "packaging" / entry_name).touch()
        monkeypatch.setenv("METROLIZA_TEST_NUITKA_BEHAVIOR", behavior)
        monkeypatch.setenv("METROLIZA_TEST_NUITKA_PAYLOAD", payload)
        monkeypatch.setenv("METROLIZA_BUILD_TIMESTAMP_UTC", timestamp)
        calls_path = tmp_path / "calls.jsonl"
        calls_path.unlink(missing_ok=True)
        output_args = [] if output_directory is None else ["-OutputDirectory", str(output_directory)]
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-File", str(wrapper),
             "-EntryPoint", f"packaging/{entry_name}", "-OutputName", output_name,
             *output_args, *mode_args],
            cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=45, check=False,
        )
        calls = []
        if calls_path.exists():
            calls = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()]
        return result, calls

    return run


def _nuitka_option(arguments, flag):
    index = arguments.index(flag)
    return arguments[index + 1]


def _assert_nuitka_build(result, calls, attempt, expected_relative, mode, payload=b"compiled fixture"):
    assert result.returncode == 0, result.stdout + result.stderr
    assert [Path(call[0]).name for call in calls] == [
        "vendored_plotly.py", "build_provenance.py", "-m", "validate_packaged_pdf_parser.py",
        "build_provenance.py", "stage_release_notices.py",
    ]
    _, generate, compile_args, validate, stage, notices = calls
    output = attempt / "output"
    report = attempt / "nuitka-build-report.xml"
    manifest_path = attempt / "build_provenance.json"
    artifact = output / expected_relative
    assert generate[1] == "generate"
    assert Path(_nuitka_option(generate, "--output")) == manifest_path
    assert _nuitka_option(generate, "--packager") == "nuitka"
    assert f"--output-dir={output}" in compile_args
    assert f"--report={report}" in compile_args
    assert Path(_nuitka_option(validate, "--report")) == report
    assert stage[1] == "stage-nuitka"
    assert _nuitka_option(stage, "--mode") == mode
    assert Path(_nuitka_option(stage, "--report")) == report
    assert Path(_nuitka_option(stage, "--manifest")) == manifest_path
    assert Path(_nuitka_option(stage, "--artifact")) == artifact
    assert Path(_nuitka_option(notices, "--artifact")) == artifact
    assert Path(_nuitka_option(notices, "--dist-dir")) == attempt
    assert artifact.read_bytes() == payload

    provenance = json.loads(manifest_path.read_text(encoding="utf-8"))
    sidecar_path = artifact.with_name(f"{artifact.name}.provenance.json")
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert sidecar.pop("artifact") == {
        "name": artifact.name, "sha256": hashlib.sha256(payload).hexdigest(), "size_bytes": len(payload),
    }
    assert sidecar.pop("mode") == mode
    assert sidecar.pop("report_sha256") == hashlib.sha256(report.read_bytes()).hexdigest()
    assert sidecar == provenance
    license_dir = artifact.with_name(f"{artifact.name}.licenses")
    manifest = json.loads((license_dir / "NOTICE_MANIFEST.json").read_text(encoding="utf-8"))
    actual_notice_sha = hashlib.sha256((license_dir / PLOTLY_NOTICE_FILENAME).read_bytes()).hexdigest()
    assert actual_notice_sha == PLOTLY_ASSET_HASHES[PLOTLY_NOTICE_FILENAME]
    assert {"name": PLOTLY_NOTICE_FILENAME, "sha256": actual_notice_sha} in manifest["files"]
    return provenance


def _snapshot_nuitka_attempt(directory):
    return {
        path.relative_to(directory): path.read_bytes() if path.is_file() else None
        for path in directory.rglob("*")
    }


def _seed_legacy_nuitka_outputs(root, entry_name, executable_name):
    paths = (
        root / executable_name,
        root / f"{Path(entry_name).stem}.dist" / executable_name,
        root / "nuitka-build-report.xml",
        root / "build_provenance.json",
        root / "dist/release-notices/NOTICE_MANIFEST.json",
    )
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"previous attempt: {path.name}", encoding="utf-8")
    return paths


@pytest.mark.parametrize(
    ("mode_args", "mode", "entry_name", "output_name", "expected_relative"),
    [
        (("-Mode", "standalone"), "standalone", "application.py", "example.exe",
         "application.dist/example.exe"),
        (("-FastDev",), "standalone", "alternate.app.py", "własny program.exe",
         "alternate.app.dist/własny program.exe"),
        ((), "onefile", "application.py", "folder z plikami/onefile.exe", "folder z plikami/onefile.exe"),
        pytest.param(
            ("-Mode", "standalone"), "standalone", "application.py", "custom",
            "application.dist/custom.exe",
            marks=pytest.mark.skipif(sys.platform != "win32", reason="Nuitka adds .exe on Windows"),
        ),
    ],
)
def test_nuitka_stages_notices_for_the_exact_compiler_output(
    tmp_path, nuitka_build, mode_args, mode, entry_name, output_name, expected_relative,
):
    legacy_paths = _seed_legacy_nuitka_outputs(tmp_path, entry_name, Path(expected_relative).name)
    legacy_before = {path: path.read_bytes() for path in legacy_paths}
    relative_attempt = Path("build próby") / "próba & wynik"
    result, calls = nuitka_build(
        *mode_args, entry_name=entry_name, output_name=output_name, output_directory=relative_attempt,
    )
    _assert_nuitka_build(result, calls, tmp_path / relative_attempt, expected_relative, mode)
    assert {path: path.read_bytes() for path in legacy_paths} == legacy_before
    assert not list((tmp_path / "dist").rglob("*.licenses"))
    for path in legacy_paths[:2]:
        assert not path.with_name(f"{path.name}.licenses").exists()
        assert not path.with_name(f"{path.name}.provenance.json").exists()


@pytest.mark.parametrize(
    ("mode", "behavior", "error"),
    [
        ("onefile", "missing-executable", "Expected fresh Nuitka executable is missing or empty"),
        ("standalone", "missing-executable", "Expected fresh Nuitka executable is missing or empty"),
        ("onefile", "wrong-mode", "Expected fresh Nuitka executable is missing or empty"),
        ("standalone", "wrong-mode", "Expected fresh Nuitka executable is missing or empty"),
        ("standalone", "empty-executable", "Expected fresh Nuitka executable is missing or empty"),
        ("onefile", "missing-report", "Nuitka output requires a regular executable and report"),
        ("onefile", "incomplete-report", "Nuitka report does not record a completed onefile build"),
        ("standalone", "wrong-mode-report", "Nuitka report does not record a completed standalone build"),
        ("standalone", "truncated-executable", "Nuitka executable size or filename does not match"),
        ("onefile", "wrong-report-path", "Nuitka report does not identify the expected executable"),
    ],
)
def test_nuitka_rejects_incomplete_attempts_with_stale_legacy_outputs(
    tmp_path, nuitka_build, mode, behavior, error,
):
    legacy_paths = _seed_legacy_nuitka_outputs(tmp_path, "application.py", "example.exe")
    legacy_before = {path: path.read_bytes() for path in legacy_paths}
    attempt = tmp_path / "failed attempt"
    result, calls = nuitka_build("-Mode", mode, output_directory=attempt, behavior=behavior)

    assert result.returncode != 0, result.stdout + result.stderr
    assert error in result.stderr
    assert any(call[:2] == ["-m", "nuitka"] for call in calls)
    assert all(Path(call[0]).name != "stage_release_notices.py" for call in calls)
    assert not attempt.exists()
    assert {path: path.read_bytes() for path in legacy_paths} == legacy_before
    assert not list(tmp_path.rglob("*.licenses"))
    assert not list(tmp_path.rglob("*.provenance.json"))


def test_nuitka_custom_output_inside_checkout_is_not_a_source_change(tmp_path, monkeypatch, nuitka_build):
    monkeypatch.delenv("METROLIZA_BUILD_GIT_SHA")
    monkeypatch.delenv("METROLIZA_BUILD_GIT_DIRTY")
    (tmp_path / ".gitignore").write_text("calls.jsonl\n__pycache__/\n", encoding="utf-8")
    (tmp_path / "packaging/application.py").touch()
    source = tmp_path / "tracked-source.txt"
    source.write_text("original source", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Build Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"],
        cwd=tmp_path, check=True,
    )

    attempt = tmp_path / "unignored custom output"
    result, calls = nuitka_build(output_directory=attempt)
    provenance = _assert_nuitka_build(result, calls, attempt, "example.exe", "onefile")
    assert provenance["dirty"] is False

    # Keep the first successful result while testing a genuinely changed input.
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Build Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "first build"],
        cwd=tmp_path, check=True,
    )
    second_attempt = tmp_path / "source-change attempt"
    result, _ = nuitka_build(output_directory=second_attempt, behavior="source-edit")
    assert result.returncode != 0
    assert "Nuitka build provenance no longer matches the source checkout" in result.stderr
    assert source.read_text(encoding="utf-8") == "changed during build"
    assert not second_attempt.exists()


def test_nuitka_rejects_standalone_subdirectory_in_output_name(tmp_path, nuitka_build):
    attempt = tmp_path / "unused attempt"
    result, calls = nuitka_build("-FastDev", output_name="folder/executable.exe", output_directory=attempt)
    assert result.returncode != 0
    assert "-OutputName must be a filename without directories in standalone mode" in result.stderr
    assert not calls
    assert not attempt.exists()


def test_nuitka_default_attempts_remain_isolated_across_compiler_failure_and_retry(tmp_path, nuitka_build):
    attempts = tmp_path / "build" / "nuitka"
    result, calls = nuitka_build()
    assert result.returncode == 0, result.stdout + result.stderr
    (first,) = attempts.iterdir()
    first_manifest = _assert_nuitka_build(result, calls, first, "example.exe", "onefile")
    first_snapshot = _snapshot_nuitka_attempt(first)

    failed, failed_calls = nuitka_build(behavior="compiler-error", payload="failed compiler output")
    assert failed.returncode != 0, failed.stdout + failed.stderr
    assert "Nuitka build failed" in failed.stderr
    assert failed_calls[-1][:2] == ["-m", "nuitka"]
    assert list(attempts.iterdir()) == [first]
    assert _snapshot_nuitka_attempt(first) == first_snapshot

    newer_payload = "fresh retry"
    retried, retry_calls = nuitka_build(payload=newer_payload, timestamp="2026-01-02T03:04:06Z")
    assert retried.returncode == 0, retried.stdout + retried.stderr
    (second,) = set(attempts.iterdir()) - {first}
    second_manifest = _assert_nuitka_build(
        retried, retry_calls, second, "example.exe", "onefile", newer_payload.encode("utf-8"),
    )
    assert second_manifest["built_at_utc"] != first_manifest["built_at_utc"]
    assert _snapshot_nuitka_attempt(first) == first_snapshot


def test_nuitka_preserves_preexisting_read_only_attempt(tmp_path, nuitka_build):
    attempt = tmp_path / "previous attempt"
    attempt.mkdir()
    artifact = attempt / "example.exe"
    artifact.write_bytes(b"previous build")
    artifact.chmod(0o444)
    attempt.chmod(0o555)
    try:
        result, calls = nuitka_build(output_directory=attempt)
        assert result.returncode != 0, result.stdout + result.stderr
        assert not any(call[:2] == ["-m", "nuitka"] for call in calls)
        assert _snapshot_nuitka_attempt(attempt) == {Path("example.exe"): b"previous build"}
    finally:
        if attempt.exists():
            attempt.chmod(0o755)
        if artifact.exists():
            artifact.chmod(0o644)


def test_windows_runtime_setup_and_diagnostic_scripts_cover_ocr_prerequisites():
    setup_text = Path("setup_windows_runtime.ps1").read_text(encoding="utf-8")
    diagnose_text = Path("diagnose_windows_ocr.ps1").read_text(encoding="utf-8")
    runtime_diag_text = Path("scripts/windows_ocr_runtime_diagnostics.py").read_text(encoding="utf-8")

    assert "[string]$PythonVersion = '3.14'" in setup_text
    assert "requirements.txt" in setup_text
    assert "requirements-ocr.txt" in setup_text
    assert "vc_redist.x64.exe" in setup_text
    assert "scripts/validate_qt_runtime.py" in setup_text
    assert "diagnose_windows_ocr.ps1" in setup_text
    assert "Required OCR diagnostic validation failed" in setup_text

    assert "scripts/windows_ocr_runtime_diagnostics.py" in diagnose_text
    assert "--pdf" in diagnose_text
    assert "--db-file" in diagnose_text
    assert "--output" in diagnose_text

    assert "_selected_config" in runtime_diag_text
    assert "_selected_models" in runtime_diag_text
    assert "_engine_smoke_check" in runtime_diag_text



def test_onefile_spec_uses_release_metadata_pyinstaller_output_name():
    spec_text = Path("packaging/metroliza_onefile.spec").read_text(encoding="utf-8")
    onedir_text = Path("packaging/metroliza_onedir.spec").read_text(encoding="utf-8")

    assert 'OUTPUT_NAME = f"metroliza_P_{VERSION_LABEL}"' in spec_text
    assert "name=OUTPUT_NAME" in spec_text
    assert 'OUTPUT_DIR_NAME = f"metroliza_P_{VERSION_LABEL}_onedir"' in onedir_text
    assert 'EXE_NAME = "metroliza"' in onedir_text
    assert 'metroliza_package_entry.py' in onedir_text


def test_onefile_spec_enables_windows_bootloader_splash_only():
    spec_text = Path("packaging/metroliza_onefile.spec").read_text(encoding="utf-8")
    onedir_text = Path("packaging/metroliza_onedir.spec").read_text(encoding="utf-8")
    splash_asset = Path("packaging/metroliza_bootloader_splash.png")

    assert splash_asset.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert 'SPLASH_IMAGE_PATH = SPEC_DIR / "metroliza_bootloader_splash.png"' in spec_text
    assert 'if sys.platform == "win32":' in spec_text
    assert "splash = Splash(" in spec_text
    assert 'text_default="Metroliza is loading..."' in spec_text
    assert "*splash_target" in spec_text
    assert "splash.binaries" in spec_text
    assert "Splash(" not in onedir_text
    assert "metroliza_bootloader_splash.png" not in onedir_text


def test_nuitka_preserves_legacy_hidden_imports():
    script = Path('packaging/build_nuitka.ps1').read_text(encoding='utf-8')

    assert "'--include-package=modules'" in script
    assert "'--include-module=modules.cmm_report_parser'" in script
    assert "'--include-module=modules.header_ocr_backend'" in script
    assert "'--include-module=modules.header_ocr_geometry'" in script
    assert "'--include-module=modules.header_ocr_corrections'" in script
    assert "'--include-module=modules.report_parser_factory'" in script
    assert "'--include-module=modules.pdf_backend'" in script


def test_pyinstaller_preserves_legacy_hidden_imports():
    common = Path('packaging/pyinstaller_common.py').read_text(encoding='utf-8')

    assert '"modules.cmm_report_parser"' in common
    assert '"modules.native_chart_compositor"' in common
