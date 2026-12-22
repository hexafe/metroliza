from __future__ import annotations

from pathlib import Path
import re

import pytest

CI_WORKFLOW_PATH = Path('.github/workflows/ci.yml')
CI_POLICY_PATH = Path('docs/ci-policy.md')
FEATURE_CATALOG_PATH = Path('docs/project/feature_catalog.md')
NATIVE_BUILD_DISTRIBUTION_PATH = Path('docs/native_build_distribution.md')
RC_CHECKLIST_PATH = Path('docs/release_checks/release_candidate_checklist.md')
RELEASE_STATUS_PATH = Path('docs/release_checks/release_status.md')
OPEN_TESTING_RUNBOOK_PATH = Path('docs/release_checks/open_testing_runbook.md')
BRANCHING_STRATEGY_PATH = Path('docs/release_checks/branching_strategy.md')
RELEASE_BRANCHING_PLAYBOOK_PATH = Path('docs/release_checks/release_branching_playbook.md')
BEGINNER_RELEASE_PLAYBOOK_PATH = Path('docs/release_checks/release_playbook_beginner.md')
GOOGLE_SMOKE_LOG_PATH = Path('docs/release_checks/google_conversion_smoke.md')
GOOGLE_SMOKE_RUNBOOK_PATH = Path('docs/google_conversion_smoke_runbook.md')
NATIVE_DIAGNOSTIC_CONDITION = "${{ !cancelled() && steps.windows-core-dependencies.outcome == 'success' }}"


@pytest.mark.parametrize("job_id", ["static-checks", "unit-tests"])
def test_bug_sweep_validation_jobs_can_resolve_historical_snapshots(job_id):
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    checkout = next(
        step for step in workflow["jobs"][job_id]["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    )
    assert checkout["with"]["fetch-depth"] == "0"


def test_native_crates_are_checked_and_tested_before_wheel_builds():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    steps = workflow['jobs']['native-artifacts']['steps']
    setup = next(step for step in steps if step['name'] == 'Setup Rust toolchain')
    checks = next(step for step in steps if step['name'] == 'Check and test native Rust crates')
    builds = [step for step in steps if 'maturin build' in step.get('run', '')]
    assert setup['with'] == {'toolchain': '1.95.0', 'components': 'rustfmt, clippy'}
    assert builds and steps.index(setup) < steps.index(checks) < min(steps.index(build) for build in builds)
    assert checks['shell'] == 'bash'
    assert {'continue-on-error', 'if'}.isdisjoint(checks)
    assert "git ls-files -z -- ':(top,glob)**/Cargo.toml'" in checks['run']
    assert '"$manifest" == packaging/launcher/Cargo.toml' in checks['run']
    assert '"$launcher_tested" != true' in checks['run']
    assert Path('packaging/launcher/Cargo.toml').is_file()
    commands = (
        'cargo fmt --manifest-path "$manifest" --check',
        'cargo clippy --locked --all-targets --manifest-path "$manifest"',
        'cargo test --locked --manifest-path "$manifest"',
    )
    for command in commands:
        assert command in checks['run'] and command in CI_POLICY_PATH.read_text()


def test_native_launcher_fixture_uses_supported_identity_and_actual_pinned_pe_writer():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["windows-launcher-qualification"]["steps"]
    writer = next(step for step in steps if "literal PyInstaller build pin" in step.get("run", ""))
    package = next(step for step in steps if "build_windows_launcher_exe.ps1" in step.get("run", ""))
    assert steps.index(writer) < steps.index(package)
    assert "Get-Content requirements-build.txt" in writer["run"]
    assert "python -m pip install --disable-pip-version-check $pins[0]" in writer["run"]
    assert "if ($LASTEXITCODE -ne 0) { throw" in writer["run"]
    assert "-ReleaseLabel '0.0.0-dev.1'" in package["run"]
    assert "qualification/Metroliza-0.0.0-dev.1-windows-x64.exe" in package["run"]


def test_combined_candidate_workflow_preserves_authority_and_same_package_gate(tmp_path):
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["windows-candidate-acceptance"]
    assert job["if"] == (
        "github.event_name == 'workflow_dispatch' && inputs.run_windows_candidate_acceptance == '1' "
        "&& github.actor == github.repository_owner && github.event.repository.private == false"
    )
    assert workflow["on"]["workflow_dispatch"]["inputs"]["run_windows_candidate_acceptance"]["default"] == "0"
    assert job["timeout-minutes"] == "60"
    assert job["concurrency"] == {"group": "windows-candidate-acceptance-${{ github.repository }}",
                                   "cancel-in-progress": "false"}
    for field in ("group", "cancel-in-progress"):
        assert "inputs.run_windows_candidate_acceptance == '1'" in workflow["concurrency"][field]
    steps = job["steps"]
    checkout = next(step for step in steps if "actions/checkout@" in step.get("uses", ""))
    assert checkout["with"]["persist-credentials"] == "false"
    builds = [step for step in steps if "build_windows_exe.ps1" in step.get("run", "")]
    assert len(builds) == 1 and "-Clean -WithNative -Mode onedir" in builds[0]["run"]
    host = next(step for step in steps if "pip install" in step.get("run", ""))
    assert steps.index(host) > steps.index(builds[0])
    assert "requirements-windows-candidate-host.txt" in host["run"]
    core = [step for step in steps if "scripts/qualify_windows_candidate_core.py" in step.get("run", "")]
    assert len(core) == 2
    assert "foreach ($scale in @('1.0', '1.25', '1.5'))" in core[0]["run"]
    assert "--native-mode default" in core[0]["run"]
    assert "if ($scale -eq '1.0') { $profileProbe += '--profile-import-probe' }" in core[0]["run"]
    assert "--output-dir $receiptDir @profileProbe" in core[0]["run"]
    assert "Join-Path $receiptDir 'profile-import-probe.json'" in core[0]["run"]
    assert "throw 'Packaged profile import receipt missing'" in core[0]["run"]
    assert "--dpi-scale 1.0 --native-mode unavailable" in core[1]["run"]
    assert "--profile-import-probe" not in core[1]["run"]
    diagnostics = next(step for step in steps if "scripts/qualify_windows_diagnostics.py" in step.get("run", ""))
    for step in [diagnostics, *core]:
        assert "--artifact-dir $env:CANDIDATE_PACKAGE" in step["run"]
        assert "if ($LASTEXITCODE -ne 0) { throw" in step["run"]
    for step in core:
        assert "--expected-source-sha $env:GITHUB_SHA" in step["run"]
    final = next(step for step in steps if "scripts/finalize_windows_candidate_receipts.py" in step.get("run", ""))
    assert "--expected-source-sha $env:GITHUB_SHA --expected-source-tree $tree" in final["run"]
    assert "if ($LASTEXITCODE -ne 0) { throw" in final["run"]
    uploads = [step for step in steps if "actions/upload-artifact@" in step.get("uses", "")]
    receipts = next(step for step in uploads if step["with"]["name"] == "windows-candidate-acceptance-receipts")
    receipt_root = "${{ runner.temp }}/metroliza-candidate-acceptance/**/*"
    assert set(receipts["with"]["path"].splitlines()) == {
        *(f"{receipt_root}.{extension}" for extension in ("json", "sqlite", "xlsx", "html")),
        "${{ runner.temp }}/metroliza-candidate-acceptance/**/main-html.zip",
        "${{ runner.temp }}/metroliza-candidate-acceptance/**/uiux-*.png",
        "${{ runner.temp }}/metroliza-candidate-acceptance/**/tabular/analysis_assets/plotly-2.27.0.min.js",
        "${{ runner.temp }}/metroliza-candidate-acceptance/**/tabular/analysis_assets.generation-*/plotly-2.27.0.min.js",
        "${{ runner.temp }}/metroliza-candidate-acceptance/**/tabular/analysis_assets/plotly.min.js.LICENSE.txt",
        "${{ runner.temp }}/metroliza-candidate-acceptance/**/tabular/analysis_assets.generation-*/plotly.min.js.LICENSE.txt",
    }
    archives = set()
    for run in ('core-dpr-1.0', 'core-dpr-1.25', 'core-dpr-1.5', 'core-native-unavailable'):
        directory = tmp_path / run
        directory.mkdir()
        archive = directory / 'main-html.zip'
        archive.touch()
        archives.add(archive)
        (directory / 'unrelated.zip').touch()
    (tmp_path / 'qualified-windows-development-package.zip').touch()
    archive_pattern = next(path for path in receipts['with']['path'].splitlines() if path.endswith('/main-html.zip'))
    relative_pattern = archive_pattern.removeprefix('${{ runner.temp }}/metroliza-candidate-acceptance/')
    assert set(tmp_path.glob(relative_pattern)) == archives
    package = next(step for step in uploads if step["with"]["path"].endswith(".zip"))
    assert receipts["if"] == "always()" and package["if"] == "success()"
    assert package["with"]["if-no-files-found"] == "error"
    assert steps.index(core[-1]) < steps.index(final) < steps.index(package)
    assert "continue-on-error" not in job and all("continue-on-error" not in step for step in steps)


def test_combined_candidate_packs_the_qualified_onedir_into_one_verified_user_zip():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["windows-candidate-acceptance"]["steps"]

    def index(fragment: str) -> int:
        matches = [i for i, step in enumerate(steps) if fragment in step.get("run", "") or fragment in step.get("uses", "")]
        assert len(matches) == 1, fragment
        return matches[0]

    build = index("build_windows_exe.ps1 -Clean -WithNative -Mode onedir")
    native_receipt = index("-m scripts.build_native_component_receipt --verify")
    inventory = index("scripts/verify_third_party_inventory.py")
    host = index("requirements-windows-candidate-host.txt")
    before = index('"CANDIDATE_CONTENT_SHA256=')
    diagnostics = index("scripts/qualify_windows_diagnostics.py")
    final = index("scripts/finalize_windows_candidate_receipts.py")
    unchanged = index("The qualified onedir changed during acceptance")
    pack = index("build_windows_launcher_exe.ps1")
    smoke = index("scripts/qualify_windows_portable_onefile.py")
    zip_gate = index("scripts/release_zip.py verify")
    enforce = index("Third-party inventory does not match this build")
    clean = index("dirty after packing")
    # Inventory evidence comes from the frozen build venv, before host packages are installed into it.
    assert build + 1 == native_receipt < inventory < host
    native_check = steps[native_receipt]["run"]
    assert "--verify --onedir $onedir" in native_check and "--module" not in native_check
    assert native_check.index("Candidate native component receipt verification failed") < native_check.index("Copy-Item")
    assert "Join-Path $onedir '_internal/metroliza/app/native_component_receipt.json'" in native_check
    assert "CANDIDATE_PACKAGE=$onedir" in native_check
    assert "CANDIDATE_RECEIPTS=$receipts" in native_check
    assert host < before < diagnostics < final < unchanged < pack < smoke < zip_gate < enforce < clean
    assert steps[enforce]["if"] == "${{ !cancelled() && env.INVENTORY_EVIDENCE != '' }}"
    assert "exit 0" in steps[inventory]["run"] and "INVENTORY_EXIT=$code" in steps[inventory]["run"]

    # One application build: the launcher packs the qualified onedir and never rebuilds it.
    assert steps[pack]["run"] == ".\\build_windows_launcher_exe.ps1 -Supervised -OnedirPath $env:CANDIDATE_PACKAGE"
    assert sum("build_windows_exe.ps1" in step.get("run", "") or "-BuildOnedir" in step.get("run", "") for step in steps) == 1
    assert "--kind launcher" in steps[smoke]["run"]
    for flag in ("--expected-content-sha256 $env:CANDIDATE_CONTENT_SHA256", "--expected-source-sha $env:GITHUB_SHA",
                 "--expected-exe-sha256 $env:CANDIDATE_LAUNCHER_SHA256", "--source-root $env:GITHUB_WORKSPACE"):
        assert flag in steps[zip_gate]["run"]
    assert "if ($LASTEXITCODE -ne 0) { throw 'Release ZIP completeness gate failed' }" in steps[zip_gate]["run"]
    assert "--generated" in steps[inventory]["run"] and "throw" in steps[inventory]["run"]

    uploads = {step["with"]["name"]: step for step in steps if "actions/upload-artifact@" in step.get("uses", "")}
    release = uploads["windows-release-zip"]
    assert release["if"] == "success()" and release["with"]["if-no-files-found"] == "error"
    assert release["with"]["path"] == "${{ runner.temp }}/metroliza-release/Metroliza-*-windows-x64.zip"
    # Release receipts land below the receipt root, which is uploaded with if: always().
    assert "Join-Path $env:CANDIDATE_RECEIPTS 'release/release-zip.json'" in steps[zip_gate]["run"]

    # The uploaded artifact is downloaded and verified again in a separate job.
    job = workflow["jobs"]["windows-candidate-acceptance"]
    assert job["outputs"]["content_sha256"] == "${{ steps.onedir-content.outputs.sha256 }}"
    check = workflow["jobs"]["windows-release-zip-download-check"]
    assert check["needs"] == "windows-candidate-acceptance" and check["if"] == "success()"
    download = next(step for step in check["steps"] if "actions/download-artifact@" in step.get("uses", ""))
    assert download["with"]["name"] == "windows-release-zip"
    verify = next(step for step in check["steps"] if "release_zip.py verify" in step.get("run", ""))
    assert verify["env"]["CONTENT_SHA256"] == "${{ needs.windows-candidate-acceptance.outputs.content_sha256 }}"
    assert job["outputs"]["launcher_sha256"] == "${{ steps.launcher-smoke.outputs.sha256 }}"
    assert verify["env"]["LAUNCHER_SHA256"] == "${{ needs.windows-candidate-acceptance.outputs.launcher_sha256 }}"
    for flag in ('--expected-content-sha256 "$CONTENT_SHA256"', '--expected-exe-sha256 "$LAUNCHER_SHA256"',
                 '--expected-source-sha "$GITHUB_SHA"', "--source-root"):
        assert flag in verify["run"]


def test_portable_tester_launcher_upload_keeps_its_notices():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["windows-portable-onefile"]["steps"]
    upload = next(step for step in steps if step.get("with", {}).get("name") == "windows-supervised-launcher-exe")
    assert "dist/Metroliza-*-windows-x64.exe.licenses/**" in upload["with"]["path"].splitlines()


def test_candidate_required_native_contracts_include_actual_closeout_owners():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    step = next(step for step in workflow["jobs"]["windows-core-smoke"]["steps"]
                if step.get("name") == "Run Windows candidate receipt and ownership contracts")
    assert step["env"]["QT_QPA_PLATFORM"] == "windows"
    assert step["env"]["METROLIZA_EXPECT_QT_PLATFORM"] == "windows"
    assert "Set-DisplayResolution -Width 1920 -Height 1080 -Force" in step["run"]
    for name in ("shell_checks", "lifecycle_checks", "privacy_checks", "closeout", "final_receipts", "launch_ownership", "uiux_reports", "uiux_tabular", "uiux_controls", "uiux"):
        assert f"tests/test_windows_candidate_{name}.py" in step["run"]
    assert "if" not in step and "continue-on-error" not in step and " -k " not in step["run"]
    geometry = next(item for item in workflow["jobs"]["windows-core-smoke"]["steps"]
                    if "tests/test_industrial_native_geometry.py" in item.get("run", ""))
    assert "tests/test_csv_progress_nonmodal.py" in geometry["run"]


def test_native_windows_report_planner_step_preserves_real_platform_and_scope() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    name = 'Run native Windows report planner tests'
    step = workflow.split(f'- name: {name}', 1)[1].split('- name:', 1)[0]
    assert 'QT_QPA_PLATFORM: windows' in step
    assert 'METROLIZA_EXPECT_QT_PLATFORM: windows' in step
    assert 'Set-DisplayResolution -Width 1920 -Height 1080 -Force' in step
    assert 'METROLIZA_EXPECT_PLANNER_SCREEN: 1920x1080' in step
    for test in ('model', 'integration', 'geometry'):
        assert f'tests/test_report_planner_{test}.py' in step
    assert name in policy
    assert 'scale factors 1, 1.25, 1.5 and 2' in policy
    assert 'do not qualify a packaged EXE' in policy


def test_native_windows_report_workspace_step_keeps_one_real_owner_and_dpi_gate() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    name = 'Run native Windows report workspace tests'
    step = workflow.split(f'- name: {name}', 1)[1].split('- name:', 1)[0]
    assert 'QT_QPA_PLATFORM: windows' in step
    assert 'METROLIZA_EXPECT_QT_PLATFORM: windows' in step
    assert 'METROLIZA_EXPECT_WORKSPACE_SCREEN: 1920x1080' in step
    assert 'Set-DisplayResolution -Width 1920 -Height 1080 -Force' in step
    assert 'pytest -vv -s' in step
    for test in ('report_workspace_shell', 'report_workspace_geometry', 'main_window_metadata_ui',
                 'active_dialog_close_guards', 'database_restore_dialog'):
        assert f'tests/test_{test}.py' in step
    assert name in policy


def test_native_windows_realtime_step_keeps_the_complete_dialog_contract() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    name = 'Run native Windows realtime dashboard scheduling tests'
    step = workflow.split(f'- name: {name}', 1)[1].split('- name:', 1)[0]
    assert 'QT_QPA_PLATFORM: windows' in step
    assert 'METROLIZA_EXPECT_QT_PLATFORM: windows' in step
    assert 'python -m pytest -vv -s --tb=short --show-capture=no' in step
    assert 'tests/test_realtime_monitoring_dialog.py' in step
    parent_node = 'tests/test_main_window_metadata_ui.py::TestMainWindowMetadataUi::'
    assert parent_node + 'test_realtime_private_cleanup_failure_keeps_parent_and_correct_retry_notice' in step
    assert parent_node + 'test_realtime_deferred_private_cleanup_failure_notifies_parent_and_retries' in step
    assert parent_node + 'test_dirty_realtime_source_cancel_never_arms_automatic_root_close' in step
    assert ' -k ' not in step
    assert 'continue-on-error' not in step
    assert 'METROLIZA_EXPECT_PRIVACY_PYTHON: 3.14.11' in step
    windows = workflow.split('  windows-core-smoke:', 1)[1].split('  windows-startup-benchmark:', 1)[0]
    assert "python-version: '3.14.11'" in windows
    assert 'Windows owner/DACL/effective access' in policy
    assert 'restricted_current_user' in policy
    assert name in policy
    assert 'controlled deferred-dispatch' in policy
    assert 'real QThread/SQLite/HTML' in policy


def test_native_windows_grouping_preview_step_keeps_complete_file_and_order() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    name = 'Run native Windows grouping-preview lifecycle tests'
    ocr_name = 'Run safe OCR diagnostics and native PowerShell contract tests'
    step = workflow.split(f'- name: {name}', 1)[1].split('- name:', 1)[0]
    assert 'QT_QPA_PLATFORM: windows' in step
    assert 'METROLIZA_EXPECT_QT_PLATFORM: windows' in step
    assert 'python -m pytest -vv -s --tb=short --show-capture=no' in step
    assert 'tests/test_tabular_analytics_grouping_dialog.py' in step
    assert ' -k ' not in step
    assert 'continue-on-error' not in step
    assert f'if: {NATIVE_DIAGNOSTIC_CONDITION}' in step
    assert workflow.index(f'- name: {name}') < workflow.index(f'- name: {ocr_name}')
    assert name in policy
    assert 'complete `tests/test_tabular_analytics_grouping_dialog.py` file' in policy
    assert 'independent OCR/PowerShell contract step' in policy


def test_native_windows_cache_publication_preserves_required_real_lifecycle() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    publication = workflow.split(
        '- name: Run native Windows cache publication tests', 1
    )[1].split('- name:', 1)[0]
    lifecycle = workflow.split(
        '- name: Run native Windows cache lifecycle tests', 1
    )[1].split('  windows-startup-benchmark:', 1)[0].split('- name:', 1)[0]
    assert 'tests/test_industrial_cache_publication.py' in publication
    assert 'tests/test_industrial_cache_lifecycle.py' in lifecycle
    assert 'QT_QPA_PLATFORM: windows' in lifecycle
    assert 'METROLIZA_EXPECT_QT_PLATFORM: windows' in lifecycle
    for test in ('save_preserves_copy_before_rebind', 'rebind_cancel_keeps_operator_data',
                 'archive_cannot_replace_active_database'):
        assert f'::test_realtime_temp_session_{test}' in lifecycle
    for step in (publication, lifecycle):
        assert 'continue-on-error' not in step
        assert 'if:' not in step
        assert ' -k ' not in step
    assert 'Run native Windows cache publication tests' in policy
    assert 'Run native Windows cache lifecycle tests' in policy


def test_windows_filesystem_matrix_is_owner_dispatch_only() -> None:
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    inputs = workflow['on']['workflow_dispatch']['inputs']
    assert inputs['run_windows_cache_filesystem_matrix']['default'] == '0'
    job = workflow['jobs']['windows-cache-filesystem-matrix']
    assert job['runs-on'] == 'windows-latest'
    assert job['if'] == (
        "github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_cache_filesystem_matrix == '1' && github.actor == github.repository_owner"
    )
    assert any('qualify_windows_cache_filesystems.ps1' in step.get('run', '') for step in job['steps'])
    assert 'continue-on-error' not in job
    assert job['concurrency']['cancel-in-progress'] == 'false'
    script = Path('scripts/qualify_windows_cache_filesystems.ps1').read_text(encoding='utf-8')
    assert "$save -eq 'published'" in script
    assert "$collision -ne 'rejected_existing'" in script
    assert "$save -ne 'refused_safely' -or $receipt.requested -eq 'NTFS'" in script
    assert "$flushRefused = $save -eq 'refused_safely' -and $saveStage -eq 'flush'" in script
    assert "foreach ($entry in @('main', '-wal', '-shm', '-journal'))" in script
    assert "$check -ne 'rejected_existing' -and -not ($flushRefused -and $check -eq 'not_reached')" in script
    assert "$collision -ne 'not_reached' -or $commit.stage -ne 'flush'" in script
    assert "$commit.winerror -ne $receipt.unused_destination.winerror" in script


def test_ci_workflow_keeps_coverage_visibility_contract() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')

    assert '--cov=src/metroliza' in workflow
    assert '--cov=modules' in workflow
    assert '--cov=scripts' in workflow
    assert 'COVERAGE_MINIMUM_THRESHOLD: \'80\'' in workflow
    assert '--cov-append' in workflow
    assert 'python -m coverage report --fail-under="${COVERAGE_MINIMUM_THRESHOLD:-80}"' in workflow
    assert 'python -m coverage xml -o coverage.xml' in workflow
    assert 'QT_QPA_PLATFORM: offscreen' in workflow
    assert 'Install Qt runtime system libraries' in workflow
    assert 'libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0' in workflow
    assert 'name: unit-test-coverage' in workflow
    assert 'coverage.xml' in workflow


def test_docs_remain_aligned_with_coverage_visibility_contract() -> None:
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    checklist = RC_CHECKLIST_PATH.read_text(encoding='utf-8')

    assert 'Coverage Threshold Policy' in ci_policy
    assert 'Blocking threshold stage' in ci_policy
    assert 'unit-test-coverage' in ci_policy
    assert 'coverage.xml' in ci_policy

    assert 'Coverage threshold from `unit-tests` passes' in checklist
    assert '`unit-test-coverage` artifact `coverage.xml`' in checklist


def test_ci_workflow_enforces_coverage_threshold_status() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')

    assert 'COVERAGE_MINIMUM_THRESHOLD' in workflow
    assert 'Report coverage threshold status' in workflow
    assert 'Coverage threshold status' in workflow
    assert 'Canonical source line coverage' in workflow
    assert 'src/metroliza/' in workflow
    assert "pathlib.Path('src/metroliza') / filename" in workflow
    assert '::error title=Canonical coverage below threshold::' in workflow
    assert '::error title=Coverage below threshold::' in workflow
    assert 'sys.exit(1)' in workflow


def test_ci_policy_keeps_coverage_threshold_governance_self_contained() -> None:
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')

    assert 'Coverage Threshold Policy' in ci_policy
    assert 'Coverage threshold changes require an explicit threshold update' in ci_policy
    assert 'coverage threshold is blocking' in ci_policy
    assert 'canonical `src/metroliza` line coverage' in ci_policy
    assert 'Qt runtime system libraries' in ci_policy


def test_active_docs_use_canonical_test_pythonpath() -> None:
    active_docs = [
        Path('CONTRIBUTING.md'),
        RC_CHECKLIST_PATH,
    ]

    for doc_path in active_docs:
        text = doc_path.read_text(encoding='utf-8')
        assert 'PYTHONPATH=. python -m pytest tests -q' not in text
        assert 'PYTHONPATH=src:. python -m pytest tests -q' in text


def test_ci_workflow_keeps_packaging_manual_and_google_local_only() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')

    assert "name: Packaging smoke (manual/opt-in)" in workflow
    assert "if: github.event_name == 'workflow_dispatch' && inputs.run_packaging_smoke == '1'" in workflow
    assert "name: Google conversion smoke (manual/opt-in)" not in workflow
    assert 'run_google_conversion_smoke' not in workflow
    assert 'name: Windows core smoke' in workflow
    assert 'METROLIZA_PDF_PARSER_SMOKE_FIXTURE: tests/fixtures/pdf/cmm_smoke_fixture.pdf' in workflow
    assert 'METROLIZA_PDF_PARSER_SMOKE_EXPECTED_TEXT: METROLIZA PDF PARSER SMOKE' in workflow
    assert 'requirements-ocr.txt' in workflow
    assert 'python scripts/validate_packaged_pdf_parser.py --require-header-ocr' in workflow
    assert "find dist -maxdepth 1 -type f -name 'metroliza_P_*'" in workflow
    assert 'timeout 60s "${{ steps.packaged-artifact.outputs.path }}"' in workflow
    assert 'name: packaging-smoke-artifacts' in workflow
    assert 'name: packaging-smoke-release-artifact' in workflow
    assert 'python scripts/stage_release_notices.py' in workflow
    assert 'third_party_inventory.json' in workflow
    assert 'NOTICE_MANIFEST.json' in workflow


def test_nuitka_notice_qualification_is_owner_only_and_uploads_one_bound_receipt():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    dispatch = workflow['on']['workflow_dispatch']['inputs']['run_windows_nuitka_qualification']
    assert dispatch['default'] == '0' and dispatch['required'] == 'false'
    job = workflow['jobs']['windows-nuitka-qualification']
    assert job['if'] == (
        "github.event_name == 'workflow_dispatch' && inputs.run_windows_nuitka_qualification == '1' && "
        "github.ref_type == 'branch' && github.event.repository.private == false && "
        "github.actor == github.repository_owner && github.triggering_actor == github.repository_owner"
    )
    checkout, python, prepare, build, verification, upload = job['steps']
    assert checkout['with'] == {'ref': '${{ github.sha }}', 'persist-credentials': 'false'}
    assert job['runs-on'] == 'windows-2025' and python['with'] == {'python-version': '3.14.11', 'architecture': 'x64'}
    assert 'git rev-parse HEAD' in prepare['run'] and 'git rev-parse HEAD' in verification['run']
    assert "$tree -cne $env:NUITKA_SOURCE_TREE" in verification['run']
    assert job['env']['NUITKA_OUTPUT_DIRECTORY'] == '${{ github.workspace }}/build/nuitka/qualification'
    assert build['run'] == (
        r'.\packaging\build_nuitka.ps1 -Mode standalone -CompilerStrategy clang '
        r'-OutputDirectory $env:NUITKA_OUTPUT_DIRECTORY'
    )
    assert "'provenance_sha256': digest(provenance_path)" in verification['run']
    assert all('continue-on-error' not in step for step in job['steps'])
    assert [step for step in job['steps'] if 'actions/upload-artifact@' in step.get('uses', '')] == [upload]
    assert upload['with']['path'] == '${{ runner.temp }}/nuitka-standalone-notices.json'
    assert upload['with']['if-no-files-found'] == 'error'
    assert '`run_windows_nuitka_qualification=1`' in CI_POLICY_PATH.read_text(encoding='utf-8')


def _synthetic_amd64_image(mutation):
    import struct

    pe = 0x40
    optional = pe + 24
    section = optional + 0xF0
    image = bytearray(0x400)
    image[:2] = b'MZ'
    struct.pack_into('<I', image, 0x3C, pe)
    struct.pack_into('<4sHHIIIHH', image, pe, b'PE\0\0', 0x8664, 1, 0, 0, 0, 0xF0, 0x22)
    struct.pack_into('<H', image, optional, 0x20B)
    struct.pack_into('<IIQII', image, optional + 16, 0x1000, 0x1000, 0x140000000, 0x1000, 0x200)
    struct.pack_into('<II', image, optional + 56, 0x2000, 0x200)
    struct.pack_into('<H', image, optional + 68, 3)
    struct.pack_into('<I', image, optional + 108, 16)
    struct.pack_into('<8sIIIIIIHHI', image, section, b'.text', 1, 0x1000, 0x200, 0x200, 0, 0, 0, 0, 0x60000020)
    image[0x200] = 0xC3
    if mutation == 'partial-coff':
        return image[:pe + 6]
    if mutation == 'partial-section-table':
        return image[:section + 39]
    if mutation == 'entry-outside-section':
        struct.pack_into('<I', image, optional + 16, 0x1010)
    if mutation == 'non-executable-section':
        struct.pack_into('<I', image, section + 36, 0x40000020)
    if mutation == 'raw-data-past-eof':
        return image[:-1]
    if mutation == 'pe32-magic':
        struct.pack_into('<H', image, optional, 0x10B)
    return image


@pytest.mark.parametrize(('mutation', 'failure'), [
    ('none', None),
    ('relative-output', None),
    ('absolute-output', None),
    ('incorrect-output', 'report does not identify'),
    ('outside-output', 'report does not identify'),
    ('unc-output', 'report does not identify'),
    ('drive-relative-output', 'report does not identify'),
    ('prefixed-relative-output', 'report does not identify'),
    ('traversal-output', 'report does not identify'),
    ('partial-coff', 'Invalid Windows x64 PE executable'),
    ('partial-section-table', 'Invalid Windows x64 PE executable'),
    ('entry-outside-section', 'Invalid Windows x64 PE executable'),
    ('non-executable-section', 'Invalid Windows x64 PE executable'),
    ('raw-data-past-eof', 'Invalid Windows x64 PE executable'),
    ('pe32-magic', 'Invalid Windows x64 PE executable'),
    ('compiled-license', 'unexpected SHA-256'),
    ('serialized-manifest', 'does not describe the staged files'),
    ('wrong-provenance', 'artifact provenance does not match'),
])
def test_nuitka_notice_lane_verifies_compiled_and_visible_notice_bytes(tmp_path, monkeypatch, mutation, failure):
    from hashlib import sha256
    from importlib import metadata
    import json
    import shutil
    import sys
    from xml.sax.saxutils import quoteattr

    import yaml

    from metroliza.app.release_identity import ReleaseIdentity
    from scripts.release_zip import NOTICE_MANIFEST, REQUIRED_NOTICES
    from scripts.stage_release_notices import stage_release_notices
    from scripts.vendored_plotly import PLOTLY_ASSET_DIRECTORY, PLOTLY_ASSET_HASHES, PLOTLY_NOTICE_FILENAME

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    verification = workflow['jobs']['windows-nuitka-qualification']['steps'][-2]['run']
    script = verification.split("@'\n", 1)[1].split("\n'@ | python -", 1)[0]
    code = compile(script, '<nuitka-notice-qualification>', 'exec')

    for source in REQUIRED_NOTICES.values():
        destination = tmp_path / source
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    metadata_path = tmp_path / 'src/metroliza/app/version.py'
    metadata_path.parent.mkdir(parents=True)
    release = ReleaseIdentity.parse('1.2.3-dev.4')
    metadata_path.write_text(f'RELEASE_VERSION = {release.label!r}\n', encoding='utf-8')
    attempt = tmp_path / 'build/nuitka/qualification'
    distribution = attempt / 'output' / 'metroliza_package_entry.dist'
    assets = distribution / PLOTLY_ASSET_DIRECTORY
    shutil.copytree(Path('src') / PLOTLY_ASSET_DIRECTORY, assets)
    exe = distribution / release.nuitka_name
    pe_image = _synthetic_amd64_image(mutation)
    exe.write_bytes(pe_image)
    manifest = stage_release_notices(dist_dir=tmp_path / 'dist', artifacts=(exe,))[-1]
    assert manifest.name == NOTICE_MANIFEST
    recorded_relative = exe.relative_to(tmp_path).as_posix()
    recorded_exe = {
        'relative-output': recorded_relative,
        'absolute-output': str(exe),
        'incorrect-output': f'${{cwd}}/{distribution.name}/stale.exe',
        'outside-output': f'R:/unrelated/{recorded_relative}',
        'unc-output': f'//server/share/{recorded_relative}',
        'drive-relative-output': f'R:{recorded_relative}',
        'prefixed-relative-output': f'other/{recorded_relative}',
        'traversal-output': f'${{cwd}}/../{recorded_relative}',
    }.get(mutation, '${cwd}/' + recorded_relative)
    report_path = attempt / 'nuitka-build-report.xml'
    report_path.write_text(
        '<nuitka-compilation-report completion="yes" mode="standalone" nuitka_version="4.3.1">'
        f'<output run_filename={quoteattr(recorded_exe)}/>'
        '</nuitka-compilation-report>', encoding='utf-8',
    )
    provenance_path = exe.with_name(f'{exe.name}.provenance.json')
    provenance_path.write_text(json.dumps({
        'git_sha': 'a' * 40, 'dirty': False, 'mode': 'standalone',
        'report_sha256': sha256(report_path.read_bytes()).hexdigest(),
        'artifact': {
            'name': exe.name, 'size_bytes': len(pe_image),
            'sha256': sha256(b'stale' if mutation == 'wrong-provenance' else pe_image).hexdigest(),
        },
    }), encoding='utf-8')
    if mutation == 'compiled-license':
        (assets / PLOTLY_NOTICE_FILENAME).write_bytes(b'altered license')
    if mutation == 'serialized-manifest':
        manifest.write_text('{"files": []}', encoding='utf-8')

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(metadata, 'version', lambda name: '4.3.1')
    for key, value in {
        'RUNNER_TEMP': str(tmp_path), 'RUNNER_OS': 'Windows', 'RUNNER_ARCH': 'X64',
        'GITHUB_SHA': 'a' * 40, 'NUITKA_SOURCE_TREE': 'b' * 40, 'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1',
        'NUITKA_OUTPUT_DIRECTORY': str(attempt),
    }.items():
        monkeypatch.setenv(key, value)
    receipt_path = tmp_path / 'nuitka-standalone-notices.json'
    namespace = {}
    with monkeypatch.context() as platform:
        platform.setattr(sys, 'platform', 'win32')
        if failure:
            error = ValueError if mutation == 'compiled-license' else SystemExit
            with pytest.raises(error, match=failure):
                exec(code, {})
            assert not receipt_path.exists()
            return
        exec(code, namespace)
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    assert receipt['source_sha'] == 'a' * 40 and receipt['source_tree'] == 'b' * 40
    assert receipt['exe']['name'] == exe.name and receipt['exe']['bytes'] == len(pe_image)
    assert receipt['provenance_sha256'] == sha256(provenance_path.read_bytes()).hexdigest()
    assert {Path(asset['path']).name: asset['sha256'] for asset in receipt['plotly_assets']} == PLOTLY_ASSET_HASHES
    assert receipt['notice_manifest'] == json.loads(manifest.read_text(encoding='utf-8'))['files']
    if mutation == 'none':
        match = namespace['report_output_matches']
        windows_root = r'D:\a\checkout'
        exact_windows_path = rf'{windows_root}\{recorded_relative}'
        assert match(exact_windows_path.lower(), exact_windows_path, windows_root)
        assert not match(exact_windows_path.replace('checkout', 'sibling'), exact_windows_path, windows_root)


def test_static_checks_verify_the_pinned_release_docs_ref(tmp_path, monkeypatch) -> None:
    import subprocess

    import yaml

    from scripts import check_release_docs_ref

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    job = workflow['jobs']['static-checks']
    steps = job['steps']
    checkout = next(step for step in steps if step.get('name') == 'Checkout')
    fetch = next(step for step in steps if step.get('name') == 'Fetch the pinned release docs commit')
    docs_ref = next(step for step in steps if step.get('name') == 'Release docs ref is immutable and complete')

    # Full branch history can omit a pin retained only through a pull-request ref.
    assert checkout['with']['fetch-depth'] == '0'
    assert checkout['with']['persist-credentials'] == 'false'
    assert steps.index(fetch) < steps.index(docs_ref)
    assert 'if' not in fetch and 'continue-on-error' not in fetch
    assert docs_ref['run'] == 'python scripts/check_release_docs_ref.py'
    assert 'if' not in docs_ref
    prefix, suffix = "python - <<'PY'\n", '\nPY\n'
    assert fetch['run'].startswith(prefix) and fetch['run'].endswith(suffix)
    code = compile(fetch['run'][len(prefix):-len(suffix)], '<docs-ref-fetch-step>', 'exec')
    pin_file = tmp_path / check_release_docs_ref.DOCS_LINKS_PATH
    pin_file.parent.mkdir(parents=True)
    commands = []

    def fetch_commit(command, *, check):
        assert check is True
        commands.append(command)

    with monkeypatch.context() as patch:
        patch.chdir(tmp_path)
        patch.setattr(subprocess, 'run', fetch_commit)
        pin = 'a' * 40
        pin_file.write_text(f'DEFAULT_RELEASE_DOCS_REF = {pin!r}\n')
        exec(code, {})
        assert commands == [['git', 'fetch', '--no-tags', '--no-write-fetch-head', 'origin', pin]]
        for invalid in ('main', 'a' * 7, '--all', 'A' * 40, 'a' * 41):
            commands.clear()
            pin_file.write_text(f'DEFAULT_RELEASE_DOCS_REF = {invalid!r}\n')
            with pytest.raises(SystemExit, match='not a full commit SHA'):
                exec(code, {})
            assert not commands
        pin_file.write_text('DEFAULT_RELEASE_DOCS_REF = "a" * 40\n')
        with pytest.raises(ValueError, match='must be a string literal'):
            exec(code, {})
        assert not commands


def test_ci_and_precommit_run_release_hygiene_scan() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    precommit_config = Path('.pre-commit-config.yaml').read_text(encoding='utf-8')
    gitignore = Path('.gitignore').read_text(encoding='utf-8')

    assert 'name: Release hygiene scan' in workflow
    assert 'python scripts/check_release_hygiene.py' in workflow
    assert 'id: release-hygiene' in precommit_config
    assert 'logs/release_checks/' in gitignore
    release_hygiene = Path('scripts/check_release_hygiene.py').read_text(encoding='utf-8')
    assert 'artifacts/parser_plugin_workspace_ci/' in gitignore
    assert 'artifacts/parser_profile_self_service_ci/' in gitignore
    assert 'artifacts/parser_profile_self_service_home/' in gitignore
    assert '"artifacts/parser_profile_self_service_ci/"' in release_hygiene
    assert '"artifacts/parser_profile_self_service_home/"' in release_hygiene
    assert 'smoke-artifacts/' in gitignore
    assert 'nuitka-build-report.xml' in gitignore
    assert 'src/metroliza/native/**/target/' in gitignore
    assert 'src/metroliza/native/**/Cargo.lock' not in gitignore
    assert '.coverage' in gitignore
    assert 'coverage.xml' in gitignore
    assert 'htmlcov/' in gitignore


def test_ruff_hook_and_ci_share_the_development_pin() -> None:
    import yaml

    requirements = Path('requirements-dev.txt').read_text(encoding='utf-8')
    pins = re.findall(r'^ruff==([^\s#]+)$', requirements, flags=re.MULTILINE)
    assert len(pins) == 1

    precommit = yaml.safe_load(Path('.pre-commit-config.yaml').read_text(encoding='utf-8'))
    hook_repo = next(repo for repo in precommit['repos']
                     if repo['repo'] == 'https://github.com/astral-sh/ruff-pre-commit')
    assert hook_repo['rev'] == f'v{pins[0]}'
    assert hook_repo['hooks'] == [{'id': 'ruff-check'}]

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    steps = workflow['jobs']['static-checks']['steps']
    install = next(step for step in steps if 'pip install -r requirements-dev.txt' in step.get('run', ''))
    lint = next(step for step in steps if step.get('name') == 'Ruff lint (full repository)')
    assert lint['run'] == 'python -m ruff check .'
    assert steps.index(install) < steps.index(lint)
    assert install['if'] == lint['if']


def test_precommit_security_tools_match_ci_and_development_policy() -> None:
    precommit_config = Path('.pre-commit-config.yaml').read_text(encoding='utf-8')
    assert 'id: security-secret-scan' in precommit_config
    assert 'entry: python scripts/security_audit.py --secret-scan-only' in precommit_config
    assert 'pass_filenames: false' in precommit_config
    assert 'id: detect-basic-credential-patterns' not in precommit_config


def test_ci_workflow_runs_declarative_parser_profile_self_service_smoke() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')

    assert 'name: Parser profile self-service smoke' in workflow
    assert 'scripts/parser_plugin_self_service.py init' in workflow
    assert 'scripts/parser_plugin_self_service.py validate' in workflow
    assert 'scripts/parser_plugin_self_service.py diagnose' in workflow
    assert 'scripts/parser_plugin_self_service.py --home "${home_dir}" install' in workflow
    assert 'scripts/parser_plugin_self_service.py --home "${home_dir}" evidence ci_smoke' in workflow
    assert '--source-format csv' in workflow
    assert 'sample_report_01.csv' in workflow
    assert 'artifacts/parser_profile_self_service_ci' in workflow
    assert 'artifacts/parser_profile_self_service_home' in workflow
    assert 'Parser profile self-service smoke' in ci_policy
    assert 'synthetic CSV sample' in ci_policy
    assert 'data-only' in ci_policy


def test_ci_workflow_keeps_static_typing_narrow_and_blocking() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    requirements_dev = Path('requirements-dev.txt').read_text(encoding='utf-8')

    assert 'mypy==2.2.0' in requirements_dev
    assert 'name: Narrow static type boundary' in workflow
    assert 'src/metroliza/integrations/google_credentials_hygiene.py' in workflow
    assert 'src/metroliza/industrial/anomaly/contracts.py' in workflow
    assert 'src/metroliza/industrial/realtime/stream_contracts.py' in workflow


def test_ci_workflow_keeps_native_chart_planner_parity_smoke_step() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    native_build_distribution = NATIVE_BUILD_DISTRIBUTION_PATH.read_text(encoding='utf-8')

    assert 'name: Native chart planner parity smoke' in workflow
    assert 'name: Export runtime native fast-path contract smoke' in workflow
    assert 'planner_built_resolved_specs_match_checked_in_parity_references' in workflow
    assert 'tests/test_native_chart_parity_fixtures.py' in workflow
    assert 'tests/test_export_data_thread_group_analysis.py -k runtime_native_fast_path_contract_is_behavioral' in workflow
    assert 'native chart planner/parity smoke checks' in ci_policy
    assert 'export-runtime fast-path contract smoke for extended summary charts' in ci_policy
    assert 'native chart planner parity smoke passes against the checked-in chart fixtures' in native_build_distribution
    assert 'export runtime fast-path contract is smoke-validated for the extended summary-sheet chart path' in native_build_distribution
    assert 'distribution scatter, distribution violin, IQR, and trend dispatch' in native_build_distribution


def test_ci_workflow_keeps_manual_smoke_inputs_opt_in_by_default() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')

    assert 'run_packaging_smoke:' in workflow
    assert 'description: "Set to 1 to run manual packaging smoke build"' in workflow
    assert 'run_google_conversion_smoke:' not in workflow
    assert 'run_windows_startup_benchmark:' in workflow
    assert workflow.count('default: "0"') >= 2


def test_ci_workflow_pins_actions_and_uses_least_privilege_defaults() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    action_refs = re.findall(r'^\s*uses:\s+([^\s#]+)', workflow, flags=re.MULTILINE)

    assert action_refs
    assert all(re.fullmatch(r'[^@]+@[0-9a-f]{40}', ref) for ref in action_refs)
    assert 'permissions:\n  contents: read' in workflow
    assert 'concurrency:' in workflow
    assert (
        "cancel-in-progress: ${{ !(github.event_name == 'workflow_dispatch' && "
        "(inputs.run_windows_wrapper_diagnostics == '1' || inputs.run_windows_diagnostic_qualification == '1' || "
        "inputs.run_windows_candidate_acceptance == '1' || inputs.run_windows_portable_onefile == '1' || "
        "inputs.run_windows_nuitka_qualification == '1' || inputs.run_windows_cache_filesystem_matrix == '1')) }}"
    ) in workflow
    assert workflow.count('uses: actions/checkout@') == workflow.count(
        'persist-credentials: false'
    )
    assert workflow.count('runs-on:') == workflow.count('timeout-minutes:')
    assert 'toolchain: 1.95.0' in workflow
    maturin_builds = [line for line in workflow.splitlines() if 'maturin build' in line]
    assert maturin_builds
    assert all('--locked' in line for line in maturin_builds)


def test_supervised_portable_onefile_requires_owner_opt_in_and_native_smoke() -> None:
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-portable-onefile']
    gate = job['if']
    assert "github.event_name == 'workflow_dispatch'" in gate
    assert "inputs.run_windows_portable_onefile == '1'" in gate
    assert 'github.actor == github.repository_owner' in gate
    assert workflow['on']['workflow_dispatch']['inputs']['run_windows_portable_onefile'][
        'default'
    ] == '0'
    assert job['runs-on'] == 'windows-latest'
    assert job['concurrency']['cancel-in-progress'] == 'false'
    steps = '\n'.join(step.get('run', '') for step in job['steps'])
    assert 'build_windows_portable_exe.ps1' in steps
    assert 'qualify_windows_portable_onefile.py' in steps
    assert job['steps'][-1]['if'] == 'success()'


def test_portable_onefile_job_records_package_identity_discriminator_after_the_build() -> None:
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-portable-onefile']
    steps = job['steps']
    build = next(i for i, step in enumerate(steps) if 'build_windows_portable_exe.ps1' in step.get('run', ''))
    record = next(i for i, step in enumerate(steps)
                  if 'scripts/qualify_package_identity.py' in step.get('run', ''))
    upload = next(i for i, step in enumerate(steps)
                  if step.get('with', {}).get('name') == 'windows-package-identity-receipt')
    smoke = next(i for i, step in enumerate(steps)
                 if 'qualify_windows_portable_onefile.py' in step.get('run', ''))
    assert build < record < upload < smoke < len(steps) - 1
    assert '--receipt' in steps[record]['run'] and 'RUNNER_TEMP' in steps[record]['run']
    assert 'if ($LASTEXITCODE -ne 0) { throw' in steps[record]['run']
    assert 'continue-on-error' not in steps[record]
    assert steps[upload]['uses'].startswith('actions/upload-artifact@')
    assert steps[upload]['if'] == 'always()'
    assert steps[upload]['with']['path'].endswith('package-identity-receipt.json')



def test_portable_job_qualifies_and_retains_the_launcher_beside_the_envelope() -> None:
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-portable-onefile']
    steps = job['steps']
    commands = '\n'.join(step.get('run', '') for step in steps)
    assert '.\\build_windows_launcher_exe.ps1 -Supervised' in commands
    assert commands.index('build_windows_portable_exe.ps1') < commands.index('build_windows_launcher_exe.ps1')
    # The same qualification script, once per delivery, each against its own EXE name.
    assert commands.count('qualify_windows_portable_onefile.py') == 2
    assert '--kind launcher' in commands
    assert "Where-Object { $_.Name -eq $artifactNames.launcher }" in commands
    uploads = {
        step['with']['name']: step['with']['path']
        for step in steps if step.get('uses', '').startswith('actions/upload-artifact@')
    }
    envelope = uploads['windows-supervised-portable-onefile']
    launcher = uploads['windows-supervised-launcher-exe']
    # The envelope upload must never pick up the launcher EXE (and vice versa).
    portable_exe = 'dist/Metroliza-*-windows-x64-portable.exe'
    assert envelope.splitlines() == [
        portable_exe,
        f'{portable_exe}.provenance.json',
        f'{portable_exe}.licenses/**',
    ]
    assert '--require-splash --splash-receipt $splashReceipt' in commands
    assert uploads['windows-portable-splash-receipt'].endswith('/portable-splash/portable-splash.json')
    assert 'dist/Metroliza-*-windows-x64.exe' in launcher.splitlines()
    assert 'Where-Object { $_.Name -eq $artifactNames.portable }' in commands
    # User-facing EXEs are retained only from a fully qualified run; diagnostic receipts
    # (e.g. the #1111 package identity receipt) are uploaded with if: always().
    exe_uploads = ('windows-supervised-portable-onefile', 'windows-supervised-launcher-exe')
    assert all(step['if'] == 'success()' for step in steps
               if step.get('uses', '').startswith('actions/upload-artifact@')
               and step['with']['name'] in exe_uploads)
    assert steps[-1]['with']['name'] == 'windows-supervised-launcher-exe'
    assert steps[-1]['if'] == 'success()'
    verify = next(i for i, step in enumerate(steps) if 'remains at the exact clean head' in step['name'])
    assert verify > max(i for i, step in enumerate(steps) if 'qualify' in step['name'].lower())


def test_portable_build_checks_actual_inventory_before_creating_the_envelope() -> None:
    import yaml

    root = CI_WORKFLOW_PATH.parents[2]
    builder = (root / "build_windows_portable_exe.ps1").read_text(encoding="utf-8")
    assert "packaging/windows-rc-constraints.txt" in builder
    assert "$env:PIP_CONSTRAINT = $previousPipConstraint" in builder
    verify = builder.index("scripts/verify_third_party_inventory.py --onedir $onedir")
    wrap = builder.index("packaging/metroliza_portable_onefile.spec")
    assert builder.index("build_windows_exe.ps1 -Clean -WithNative -Mode onedir") < verify < wrap
    assert "if ($LASTEXITCODE -ne 0) { throw" in builder[verify:wrap]
    workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["windows-portable-onefile"]["steps"]
    inventory = next(step for step in steps if step.get("with", {}).get("name") == "windows-portable-payload-inventory")
    assert inventory["if"] == "always()"
    assert inventory["with"]["path"] == "build/provenance/portable-inventory/*.json"


def test_first_run_timeline_selects_only_the_launcher_when_both_routes_exist() -> None:
    from fnmatch import fnmatchcase
    import json
    import re
    import subprocess
    import sys

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    step = next(step for step in workflow['jobs']['windows-first-run-timeline']['steps']
                if step['name'] == 'Pack the same onedir with the baseline launcher and a next-version PoC EXE')
    command = step['run']
    names = json.loads(subprocess.check_output(
        [sys.executable, 'scripts/release_identity.py', 'names'], cwd=CI_WORKFLOW_PATH.parents[2], text=True,
    ))
    # Exercise the workflow's declared selection with the envelope and unrelated EXEs present.
    pattern = re.search(r"\$launcher = .*?-Filter '([^']+)'", command).group(1)
    files = [names['portable'], names['launcher'], names['nuitka'], 'Metroliza-unrelated.exe']
    selected = [name for name in files if fnmatchcase(name, pattern)]
    predicate = re.search(r'Where-Object \{ \$_\.Name -eq \$artifactNames\.(\w+) \}', command)
    if predicate:
        selected = [name for name in selected if name == names[predicate.group(1)]]
    assert selected == [names['launcher']]


def test_startup_benchmark_measures_the_shipped_route_not_the_legacy_onefile_spec() -> None:
    import yaml

    text = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    workflow = yaml.load(text, Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-startup-benchmark']
    assert workflow['on']['workflow_dispatch']['inputs']['run_windows_startup_benchmark'][
        'default'
    ] == '0'
    assert "inputs.run_windows_startup_benchmark == '1'" in job['if']
    # An opt-in measurement must not be skipped because an unrelated required job failed (run
    # 39084988780: "needs: unit-tests" turned a failed unit test into a skipped benchmark).
    assert 'needs' not in job
    commands = '\n'.join(step.get('run', '') for step in job['steps'])
    assert 'build_windows_portable_exe.ps1' in commands
    assert 'build_windows_launcher_exe.ps1 -Supervised' in commands
    assert 'scripts/measure_windows_startup_routes.py' in commands
    for flag in ('--portable', '--launcher', '--runs 3', '--output-dir startup-artifacts'):
        assert flag in commands
    # The legacy single-process spec and its measurement are not part of this job any more.
    assert 'build_windows_exe.ps1' not in commands
    assert 'measure_windows_startup.ps1' not in commands
    assert 'onefile.spec' not in commands
    assert any(
        step.get('env', {}).get('METROLIZA_BUILD_FLAVOR') == 'user' for step in job['steps']
    )
    upload = job['steps'][-1]
    assert upload['with']['name'] == 'windows-startup-artifacts'
    assert upload['with']['path'] == 'startup-artifacts'
    # Packaging smoke still builds the legacy spec; only this job stopped using it.
    assert 'pyinstaller packaging/metroliza_onefile.spec' in text


def test_ci_workflow_runs_blocking_windows_core_smoke() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')

    assert 'windows-core-smoke:' in workflow
    assert 'name: Windows core smoke' in workflow
    assert 'runs-on: windows-latest' in workflow
    assert 'tests/test_db_utils.py' in workflow
    assert 'tests/test_packaging_spec_hiddenimports.py' in workflow
    assert '| Windows core smoke | `windows-core-smoke` |' in ci_policy


def test_windows_core_collects_independent_ui_evidence_after_failure_but_stays_blocking() -> None:
    import shlex

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-core-smoke']
    steps = job['steps']
    install = next(step for step in steps if step.get('name') == 'Install dependencies')
    assert install['id'] == 'windows-core-dependencies'
    assert sum(step.get('id') == install['id'] for step in steps) == 1
    assert install['run'].splitlines() == [
        'python -m pip install --upgrade pip',
        'python -m pip install -r requirements-dev.txt',
        "python -m pip install (Select-String -Path requirements-build.txt -Pattern '^setuptools==').Line",
    ]
    assert 'if' not in install
    independent = {
        'Run native Windows recipe flow contracts',
        'Run the synthetic Reports reference journey on Windows',
        'Run native Windows report workspace tests',
        'Run native Windows specialist geometry tests',
        'Run native Windows grouping-preview lifecycle tests',
        'Run native Windows source CLI subprocess contracts',
    }
    assert {step['name'] for step in steps if 'if' in step} == independent
    for step in steps:
        assert 'continue-on-error' not in step
        if step['name'] in independent:
            # No implicit success() gate: earlier failures still yield evidence.
            # Cancelled/failed/skipped installation cannot run these processes.
            assert step['if'] == NATIVE_DIAGNOSTIC_CONDITION
            assert steps.index(step) > steps.index(install)
            assert 'python -m pytest' in step['run']
    # Failures retain the existing required job; no job-level waiver or new job.
    assert job['name'] == 'Windows core smoke'
    assert 'continue-on-error' not in job
    assert job['if'] == "${{ !cancelled() && needs.classify-changes.outputs.docs_only != 'true' }}"
    recipes = next(step for step in steps if step['name'] == 'Run native Windows recipe flow contracts')
    assert 'tests/test_recipe_analytics_publication.py' in recipes['run']
    reference = next(step for step in steps if step['name'] == 'Run the synthetic Reports reference journey on Windows')
    assert reference['env']['QT_QPA_PLATFORM'] == 'windows'
    assert reference['env']['METROLIZA_EXPECT_QT_PLATFORM'] == 'windows'
    assert reference['run'].split() == [
        'python', '-m', 'pytest', '-v',
        'tests/test_1089_acceptance_analytics.py::test_reports_import_filter_grouping_and_published_output_scope',
    ]
    # Native Python source subprocesses need no desktop Qt, so this step sets no Qt platform.
    source_cli = next(step for step in steps if step['name'] == 'Run native Windows source CLI subprocess contracts')
    assert source_cli['env'] == {'PYTHONPATH': 'src;.'}
    # Run the blocking CLI cases after the existing smoke probes.
    step_names = [step['name'] for step in steps]
    cache_lifecycle = step_names.index('Run native Windows cache lifecycle tests')
    assert step_names.index(source_cli['name']) > cache_lifecycle
    cli_tests = 'tests/test_workspace_cli.py::'
    validate = cli_tests + 'test_validate_workspace_cli_uses_desktop_format_without_qt'
    inspect = cli_tests + 'test_inspect_workspace_cli_reports_version_without_loading_state'
    preflight = cli_tests + 'test_source_preflight_cli_is_read_only_and_uses_builtins'
    assert shlex.split(source_cli['run']) == [
        'python', '-m', 'pytest', '-v',
        cli_tests + 'test_runtime_diagnostics_reads_package_metadata_without_loading_the_pdf_backend',
        validate + '[valid-0]', validate + '[unsupported-2]',
        inspect + '[current-supported-3]', inspect + '[future-newer-99]',
        preflight + '[valid-ready-0]', preflight + '[mixed-issues-2]',
        'tests/test_cli_reports_database.py::test_canonical_reports_database_matches_desktop',
    ]
    assert 'Run native Windows source CLI subprocess contracts' in CI_POLICY_PATH.read_text(encoding='utf-8')


def test_ci_workflow_keeps_native_windows_specialist_geometry_contract() -> None:
    import shlex

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    steps = workflow['jobs']['windows-core-smoke']['steps']
    specialist = next(
        step for step in steps
        if step.get('name') == 'Run native Windows specialist geometry tests'
    )

    assert specialist['env'] == {
        'PYTHONPATH': 'src;.',
        'QT_QPA_PLATFORM': 'windows',
        'METROLIZA_EXPECT_QT_PLATFORM': 'windows',
        'METROLIZA_EXPECT_INDUSTRIAL_SCREEN': '1920x1080',
        'METROLIZA_FILTER_TEST_SCREEN': '1920x1080',
        'METROLIZA_FILTER_SCOPE_SCREEN': '1920x1080',
        'METROLIZA_FILTER_SCOPE_DPR': '1',
    }
    assert specialist['if'] == NATIVE_DIAGNOSTIC_CONDITION
    assert 'continue-on-error' not in specialist
    assert 'Set-DisplayResolution -Width 1920 -Height 1080 -Force' in specialist['run']
    assert 'python -m pytest -vv -s tests/test_industrial_native_geometry.py' in specialist['run']
    assert shlex.split(specialist['run'].splitlines()[-1]) == [
        'python', '-m', 'pytest', '-vv', '-s',
        'tests/test_industrial_native_geometry.py',
        'tests/test_output_request_presentation.py',
        'tests/test_filter_presentation.py',
        'tests/test_curation_presentation.py',
        'tests/test_wave0_modifydb_mapping.py::test_stored_report_review_filters_and_selected_context_are_read_only',
        'tests/test_wave0_modifydb_mapping.py::test_external_record_update_keeps_pending_modify_db_draft',
        'tests/test_parser_profile_onboarding.py',
        'tests/test_industrial_onboarding_presentation.py',
        'tests/test_industrial_onboarding_delta.py',
        'tests/test_pyqt_ui_geometry_audit.py::test_tabular_filter_dialog_geometry_handles_multi_column_filters',
        'tests/test_csv_progress_nonmodal.py',
    ]

    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')
    assert 'Run native Windows specialist geometry tests' in ci_policy
    assert 'DPR 1, 1.25, 1.5, and 2' in ci_policy
    assert 'packaged-EXE and clean-machine acceptance remain separate' in ci_policy

    catalog = FEATURE_CATALOG_PATH.read_text(encoding='utf-8')
    assert 'Corrective quality trackers' in catalog
    assert '[#1018]' in catalog
    assert 'supports the existing #940 and #946 capability rows' in catalog
    assert '#926–#957 inventory and dependency graph remain unchanged' in catalog


def test_windows_core_runs_complete_startup_diagnostics_selection() -> None:
    import shlex

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-core-smoke']
    assert job['runs-on'] == 'windows-latest'
    assert job['if'] == "${{ !cancelled() && needs.classify-changes.outputs.docs_only != 'true' }}"
    step_name = 'Run native Windows startup diagnostics tests'
    steps = [step for step in job['steps'] if step['name'] == step_name]
    assert len(steps) == 1
    step = steps[0]
    assert 'if' not in step
    assert 'continue-on-error' not in step
    assert step['env']['PYTHONPATH'] == 'src;.'
    assert shlex.split(step['run']) == [
        'python', '-m', 'pytest', '-v',
        'tests/test_bootstrap_startup.py',
        'tests/test_diagnostic_events.py',
        'tests/test_logging_utils.py',
        'tests/test_build_provenance.py',
    ]
    assert step_name in CI_POLICY_PATH.read_text(encoding='utf-8')


def test_windows_wrapper_discriminator_is_exclusively_manual_and_bounded() -> None:
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-wrapper-diagnostics']
    gate = job['if']
    assert "github.event_name == 'workflow_dispatch'" in gate
    assert "inputs.run_windows_wrapper_diagnostics == '1'" in gate
    assert 'github.actor == github.repository_owner' in gate
    assert 'github.event.repository.private == false' in gate
    assert workflow['on']['workflow_dispatch']['inputs']['run_windows_wrapper_diagnostics'][
        'default'
    ] == '0'
    assert job['runs-on'] == 'windows-latest'
    assert int(job['timeout-minutes']) <= 30
    assert job['concurrency']['cancel-in-progress'] == 'false'
    assert job['concurrency']['group'] == 'windows-wrapper-discriminator-${{ github.repository }}'
    assert workflow['permissions'] == {'contents': 'read'}
    assert workflow['concurrency']['group'] == (
        "ci-${{ github.workflow }}-${{ github.ref }}"
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_wrapper_diagnostics == '1' && '-wrapper' || '' }}"
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_diagnostic_qualification == '1' && '-diagnostics' || '' }}"
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_candidate_acceptance == '1' && '-candidate' || '' }}"
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_portable_onefile == '1' && '-portable' || '' }}"
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_nuitka_qualification == '1' && '-nuitka' || '' }}"
        "${{ github.event_name == 'workflow_dispatch' && "
        "inputs.run_windows_cache_filesystem_matrix == '1' && '-cache-filesystems' || '' }}"
    )  # Opted-in experiments get separate groups; ordinary CI keeps its key.
    assert workflow['concurrency']['cancel-in-progress'] == (
        "${{ !(github.event_name == 'workflow_dispatch' && "
        "(inputs.run_windows_wrapper_diagnostics == '1' || inputs.run_windows_diagnostic_qualification == '1' || "
        "inputs.run_windows_candidate_acceptance == '1' || inputs.run_windows_portable_onefile == '1' || "
        "inputs.run_windows_nuitka_qualification == '1' || inputs.run_windows_cache_filesystem_matrix == '1')) }}"
    )
    for step in job['steps']:
        assert 'actions/upload-artifact@' not in step.get('uses', '')
        assert 'actions/cache@' not in step.get('uses', '')
        assert 'cache' not in step.get('with', {})
        if step.get('uses', '').startswith('actions/checkout@'):
            assert step['with']['persist-credentials'] == 'false'
    invocation = job['steps'][-1]['run']
    assert 'timeout=1500' in invocation  # Five minutes remain for owner/job cleanup.
    assert 'stdout=subprocess.DEVNULL' in invocation
    assert 'stderr=subprocess.DEVNULL' in invocation
    assert 'TemporaryDirectory(' in invocation
    assert "'--basetemp=' + str(root / 'fixtures')" in invocation
    assert 'sys.exit(result)' in invocation
    assert "'-x'" in invocation
    assert invocation.index("'tests/test_windows_ocr_wrapper_completion.py'") < invocation.index(
        "'tests/test_windows_ocr_powershell.py'"
    )
    for path in ('test_windows_ocr_runtime_diagnostics.py',
                 'test_header_ocr_diagnostics_script.py', 'test_windows_ocr_invoke.py'):
        assert path in invocation
    assert 'METROLIZA_WINDOWS_WRAPPER_BASELINE' not in invocation


@pytest.mark.parametrize('mutation', ['valid', 'extra', 'domain', 'boolean', 'huge', 'missing',
                                    'invoke_reason', 'invoke_cleanup', 'invoke_process_exit_code',
                                    'fixture_phase'])
def test_windows_wrapper_receipts_reject_uncontrolled_fields(tmp_path, mutation) -> None:
    import ast
    import json

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    code = workflow['jobs']['windows-wrapper-diagnostics']['steps'][-1]['run']
    function = next(node for node in ast.parse(code).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'safe_receipts')
    namespace = {'json': json}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<receipt-validator>', 'exec'),
         namespace)
    value = {'schema_version': 1, 'shell': 'pwsh', 'scenario': 'retained_pipes',
             'stage': 'completion', 'result': 'bounded_failure', 'reason': 'timeout',
             'elapsed_ms': 1500, 'shell_exited_before_timeout': True,
             'stdout_pipe': True, 'stderr_pipe': False,
             'shell_state': 'exited', 'fixture_stage': 'child_ready',
             'fixture_phase': 'child_created',
             'invoke_state': 'unobserved', 'invoke_reason': 'unobserved',
             'invoke_cleanup': 'unobserved', 'invoke_process_exit_code': None,
             'cleanup_complete': True, 'outer_exit_code': 1, 'invoke_exit_code': None}
    if mutation == 'extra':
        value['raw_output'] = 'SYNTHETIC_PRIVATE_CANARY'
    elif mutation == 'domain':
        value['shell'] = 'SYNTHETIC_PRIVATE_CANARY'
    elif mutation == 'boolean':
        value['elapsed_ms'] = True
    elif mutation in {'invoke_reason', 'invoke_cleanup', 'fixture_phase'}:
        value[mutation] = 'SYNTHETIC_PRIVATE_CANARY'
    elif mutation == 'invoke_process_exit_code':
        value[mutation] = True
    path = tmp_path / 'windows-ocr-wrapper-receipts.jsonl'
    if mutation != 'missing':
        path.write_text('x' * 32769 if mutation == 'huge' else json.dumps(value), encoding='utf-8')
    if mutation == 'valid':
        assert namespace['safe_receipts'](tmp_path) == [value]
    else:
        with pytest.raises(ValueError) as caught:
            namespace['safe_receipts'](tmp_path)
        assert 'SYNTHETIC_PRIVATE_CANARY' not in str(caught.value)


@pytest.mark.parametrize('failure', ['cleanup', 'timeout'])
def test_windows_wrapper_lane_never_prints_private_failure_context(
    tmp_path, monkeypatch, capsys, failure
) -> None:
    import subprocess
    import tempfile
    from types import SimpleNamespace

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    code = workflow['jobs']['windows-wrapper-diagnostics']['steps'][-1]['run']

    class PrivateScope:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return str(tmp_path)

        def __exit__(self, *_args):
            if failure == 'cleanup':
                raise PermissionError('SYNTHETIC_PRIVATE_CANARY')

    def runner(*_args, **_kwargs):
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(['SYNTHETIC_PRIVATE_CANARY'], 1500)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tempfile, 'TemporaryDirectory', PrivateScope)
    monkeypatch.setattr(subprocess, 'run', runner)
    with pytest.raises(SystemExit) as caught:
        exec(compile(code, '<native-lane>', 'exec'), {})
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert 'SYNTHETIC_PRIVATE_CANARY' not in output.out + output.err
    assert 'private_cleanup_failed' in output.out if failure == 'cleanup' else 'outer_timeout' in output.out


@pytest.mark.parametrize('stage,code,expected', [
    ('invoke_returned', 1, 'bounded_failure'),
    ('invoke_failed', None, 'bounded_failure'),
    ('timeout_returned', None, 'bounded_failure'),
    ('invoke_returned', 0, 'completed'),
])
def test_windows_wrapper_receipt_cannot_hide_inner_failure(
    tmp_path, monkeypatch, stage, code, expected
):
    import json

    from tests.test_windows_ocr_wrapper_completion import _record
    from tests.windows_ocr_process import OwnedProcessResult

    monkeypatch.setenv('METROLIZA_WRAPPER_RECEIPTS', str(tmp_path))
    _record('pwsh', 'live_shell', OwnedProcessResult(0, 'completed', True, True, False, 2),
            ready={'stage': 'shell_ready'}, outcome=[{
                'stage': stage, 'returncode': code, 'reason': 'completed',
                'cleanup_complete': True, 'tree_empty': True, 'process_returncode': code,
                'output_limited': False,
            }], phase='shell_initialized')
    row = json.loads((tmp_path / 'windows-ocr-wrapper-receipts.jsonl').read_text())
    assert row['result'] == expected
    assert row['outer_exit_code'] == 0 and row['invoke_exit_code'] == code


@pytest.mark.parametrize('contradiction', [
    {'process_returncode': 17}, {'output_limited': True},
    {'cleanup_complete': False}, {'tree_empty': False},
])
def test_windows_wrapper_receipt_rejects_contradictory_success(
    tmp_path, monkeypatch, contradiction
):
    import json

    from tests.test_windows_ocr_wrapper_completion import _record
    from tests.windows_ocr_process import OwnedProcessResult

    monkeypatch.setenv('METROLIZA_WRAPPER_RECEIPTS', str(tmp_path))
    outcome = {
        'stage': 'invoke_returned', 'returncode': 0, 'reason': 'completed',
        'process_returncode': 0, 'output_limited': False,
        'cleanup_complete': True, 'tree_empty': True, **contradiction,
    }
    _record('pwsh', 'live_shell', OwnedProcessResult(0, 'completed', True, True, False, 2),
            ready={'stage': 'shell_ready'}, outcome=[outcome], phase='shell_initialized')
    row = json.loads((tmp_path / 'windows-ocr-wrapper-receipts.jsonl').read_text())
    assert row['result'] == 'bounded_failure'


def test_windows_wrapper_real_receipt_producer_matches_private_lane(tmp_path, monkeypatch):
    import ast
    import json

    import yaml

    from tests.test_windows_ocr_wrapper_completion import _record
    from tests.windows_ocr_process import OwnedProcessResult

    monkeypatch.setenv('METROLIZA_WRAPPER_RECEIPTS', str(tmp_path))
    _record(
        'pwsh', 'retained_pipes',
        OwnedProcessResult(1, 'timeout', True, True, False, 2.0),
        ready={'stage': 'SYNTHETIC_PRIVATE_CANARY', 'stdout_pipe': True, 'stderr_pipe': False},
        probe=[{'stage': 'timeout_before_kill', 'shell_state': 'SYNTHETIC_PRIVATE_CANARY'}],
        outcome=[{'stage': 'SYNTHETIC_PRIVATE_CANARY'}],
    )
    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    code = workflow['jobs']['windows-wrapper-diagnostics']['steps'][-1]['run']
    function = next(node for node in ast.parse(code).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'safe_receipts')
    namespace = {'json': json}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<receipt-validator>', 'exec'),
         namespace)
    rows = namespace['safe_receipts'](tmp_path)
    assert len(rows) == 1
    assert rows[0]['stdout_pipe'] is True and rows[0]['stderr_pipe'] is False
    assert rows[0]['shell_state'] == rows[0]['fixture_stage'] == rows[0]['invoke_state'] == 'unobserved'
    assert 'SYNTHETIC_PRIVATE_CANARY' not in json.dumps(rows)


def test_perf_benchmark_trend_filters_to_baseline_backed_scenarios() -> None:
    workflow = CI_WORKFLOW_PATH.read_text(encoding='utf-8')
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')

    assert 'name: Performance benchmark trend check (non-blocking)' in workflow
    assert 'name: Trend comparison against checked-in baseline\n        continue-on-error: true' in workflow
    assert '--require-baselines' in workflow
    assert '--require-observed' in workflow
    assert '--export-stage-metrics' in workflow
    assert (
        '--scenarios pdf_parse_path cmm_parser_backend_compare excel_export_path '
        'excel_export_high_header_cardinality_compare csv_summary_export_path '
        'distribution_fit_monte_carlo_path distribution_fit_batch_compare '
        'group_preprocess_mixed_types_compare comparison_stats_ci_flow '
        'comparison_stats_pairwise_flow'
    ) in workflow
    assert 'trend comparison is scoped to scenario keys that have checked-in baseline' in ci_policy
    assert 'scenarios without baselines' in ci_policy
    assert 'not treated as trend rows' in ci_policy
    assert 'Export stage metrics remain advisory' in ci_policy


def test_ci_policy_keeps_manual_smoke_lane_semantics_explicit() -> None:
    ci_policy = CI_POLICY_PATH.read_text(encoding='utf-8')

    assert 'Optional/manual checks (non-blocking)' in ci_policy
    assert '| Packaging smoke build + packaged PDF parser check (release-only) | `packaging-smoke` |' in ci_policy
    assert '| Google conversion smoke (release-only) | Local secure workstation command' in ci_policy
    assert 'Not a hosted CI job; **release-blocking** evidence' in ci_policy
    assert '**Non-blocking** for regular PRs and pushes' in ci_policy
    assert 'Packaging smoke parser semantics' in ci_policy


def test_release_status_and_runbook_keep_gate_semantics_aligned() -> None:
    release_status = RELEASE_STATUS_PATH.read_text(encoding='utf-8')
    open_testing_runbook = OPEN_TESTING_RUNBOOK_PATH.read_text(encoding='utf-8')
    release_checklist = RC_CHECKLIST_PATH.read_text(encoding='utf-8')
    google_runbook = GOOGLE_SMOKE_RUNBOOK_PATH.read_text(encoding='utf-8')
    google_log = GOOGLE_SMOKE_LOG_PATH.read_text(encoding='utf-8')

    assert '**PR-blocking CI gates** are defined in [`../ci-policy.md`](../ci-policy.md)' in release_status
    assert (
        '**Release-blocking manual evidence gates** are defined in '
        '[`release_candidate_checklist.md`](./release_candidate_checklist.md)'
    ) in release_status
    assert 'Google conversion smoke is intentionally local-only' in release_status

    assert 'local secure-workstation Google conversion smoke' in open_testing_runbook
    assert 'Google conversion smoke is release-blocking for promoted RC artifacts' in release_checklist
    assert 'green CI does not satisfy that gate' in release_checklist
    assert 'does **not** count as smoke evidence' in google_runbook
    assert 'not executed / promotion blocked' in google_runbook
    assert 'green CI run does not satisfy this gate' in google_log


def test_active_release_docs_use_main_dev_rc_without_retired_branch_commands() -> None:
    docs = {
        BRANCHING_STRATEGY_PATH: BRANCHING_STRATEGY_PATH.read_text(encoding='utf-8'),
        RELEASE_BRANCHING_PLAYBOOK_PATH: RELEASE_BRANCHING_PLAYBOOK_PATH.read_text(encoding='utf-8'),
        BEGINNER_RELEASE_PLAYBOOK_PATH: BEGINNER_RELEASE_PLAYBOOK_PATH.read_text(encoding='utf-8'),
        RC_CHECKLIST_PATH: RC_CHECKLIST_PATH.read_text(encoding='utf-8'),
    }

    for path, text in docs.items():
        for role in ('main', 'dev', 'rc'):
            assert f'`{role}`' in text or f'git checkout {role}' in text, f'{path} omits {role}'
        # Historical prose and immutable refs keep original names; current commands must not.
        assert not re.search(
            r'git (?:checkout|switch) (?:-b )?(?:master|develop|rc2|release/)[^\n]*', text
        ), f'{path} still selects or creates a retired branch'
        assert not re.search(r'origin (?:master|develop|rc2|release/)[^\n]*', text), path
        assert 'merge into `master`' not in text, f'{path} still documents master as merge target'
        assert 'release/2026.03-rc1' not in text, f'{path} still uses stale 2026.03 RC examples'

    assert '`main`: current production-ready branch' in docs[BRANCHING_STRATEGY_PATH]
    for path in (RC_CHECKLIST_PATH, RELEASE_BRANCHING_PLAYBOOK_PATH,
                 BEGINNER_RELEASE_PLAYBOOK_PATH):
        assert 'git checkout main' in docs[path]
    for path in (BRANCHING_STRATEGY_PATH, RELEASE_BRANCHING_PLAYBOOK_PATH,
                 BEGINNER_RELEASE_PLAYBOOK_PATH):
        assert 'git checkout rc' in docs[path]
        assert 'git checkout -b rc' not in docs[path]
    # Renaming cannot rewrite the historical June decision or release tag identity.
    assert 'archive/2026.06-rc2/final' in docs[BRANCHING_STRATEGY_PATH]
    assert '`master` promotion/stable tag: **No-Go pending #901**' in docs[BRANCHING_STRATEGY_PATH]
    assert 'v0.8.0-rc.N' in docs[RELEASE_BRANCHING_PLAYBOOK_PATH]
    assert '../project/versioning_policy.md' in docs[RELEASE_BRANCHING_PLAYBOOK_PATH]


def test_dependabot_version_updates_target_daily_dev_branch() -> None:
    import yaml

    config = yaml.safe_load(Path('.github/dependabot.yml').read_text(encoding='utf-8'))
    assert {update['package-ecosystem'] for update in config['updates']} == {'pip', 'github-actions'}
    assert all(update['target-branch'] == 'dev' for update in config['updates'])


def test_dependabot_keeps_ruff_out_of_grouped_python_updates() -> None:
    from fnmatch import fnmatch

    import yaml

    config = yaml.safe_load(Path('.github/dependabot.yml').read_text(encoding='utf-8'))
    update = next(update for update in config['updates'] if update['package-ecosystem'] == 'pip')
    grouped = [
        name
        for name, group in update['groups'].items()
        if any(fnmatch('ruff', pattern) for pattern in group['patterns'])
        and 'ruff' not in group.get('exclude-patterns', [])
    ]
    assert grouped == []


def test_dependabot_respects_the_held_pdf_and_qt_lines() -> None:
    import yaml

    config = yaml.safe_load(Path('.github/dependabot.yml').read_text(encoding='utf-8'))
    update = next(update for update in config['updates'] if update['package-ecosystem'] == 'pip')
    ignored = {entry['dependency-name']: entry for entry in update['ignore']}
    # `versions` would also hide security updates, so only `update-types` may be used here.
    assert all(set(entry) == {'dependency-name', 'update-types'} for entry in ignored.values())
    assert ignored['pymupdf']['update-types'] == ['version-update:semver-major']
    assert set(ignored['pyqt6*']['update-types']) == {
        'version-update:semver-major',
        'version-update:semver-minor',
        'version-update:semver-patch',
    }


def test_release_status_keeps_current_release_line_metadata() -> None:
    release_status = RELEASE_STATUS_PATH.read_text(encoding='utf-8')

    assert 'Release line metadata is canonical in `src/metroliza/app/version.py`' in release_status
    assert '`RELEASE_VERSION`' in release_status
    assert '`VERSION_DATE`' in release_status
    assert '`CURRENT_RELEASE_HIGHLIGHT`' in release_status


def test_windows_incident_qualification_is_bounded_and_native_selection_is_blocking():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = workflow['jobs']['windows-diagnostic-qualification']
    gate = job['if']
    assert "github.event_name == 'workflow_dispatch'" in gate
    assert "inputs.run_windows_diagnostic_qualification == '1'" in gate
    assert 'github.actor == github.repository_owner' in gate
    assert 'github.event.repository.private == false' in gate
    assert workflow['on']['workflow_dispatch']['inputs']['run_windows_diagnostic_qualification']['default'] == '0'
    assert job['runs-on'] == 'windows-latest'
    assert int(job['timeout-minutes']) <= 45
    assert job['concurrency']['cancel-in-progress'] == 'false'
    assert all('continue-on-error' not in step for step in job['steps'])
    runs = '\n'.join(step.get('run', '') for step in job['steps'])
    assert '.\\build_windows_exe.ps1 -Clean -WithNative -Mode onedir' in runs
    assert 'scripts/qualify_windows_diagnostics.py' in runs
    uploads = [step for step in job['steps']
               if step.get('uses', '').startswith('actions/upload-artifact@')]
    assert {path for step in uploads for path in step['with']['path'].splitlines()} == {
        'diagnostic-qualification-receipts/*.json',
        'native-identity-receipts/*.json',
        'diagnostic-qualification-receipts/qualified-windows-development-package.zip',
    }
    control_index = next(index for index, step in enumerate(job['steps'])
                         if '--identity-control-executable' in step.get('run', ''))
    application_index = next(index for index, step in enumerate(job['steps'])
                             if step['name'] == 'Qualify actual packaged incident flow with public synthetic inputs')
    assert control_index < application_index
    controls = job['steps'][control_index]
    mode = workflow['on']['workflow_dispatch']['inputs']['diagnostic_mode']
    assert mode['default'] == 'full'
    assert mode['options'] == ['full', 'identity', 'startup']
    assert controls['if'] == "inputs.diagnostic_mode == 'identity'"
    assert '--onedir --windowed' in controls['run']
    assert 'scripts/windows_native_identity_control.py' in controls['run']
    assert 'if ($LASTEXITCODE -ne 0)' in controls['run']
    assert job['steps'][application_index]['if'] == (
        "inputs.diagnostic_mode == 'full' || inputs.diagnostic_mode == 'startup'"
    )
    assert job['steps'][application_index]['env']['METROLIZA_DIAGNOSTIC_STARTUP_PROBE'] == (
        "${{ inputs.diagnostic_mode == 'startup' && '1' || '0' }}"
    )
    receipt_upload = next(step for step in uploads if 'native-identity-receipts' in step['with']['path'])
    assert receipt_upload['if'] == 'always()'
    package_upload = next(step for step in uploads if step['with']['path'].endswith('.zip'))
    # Neither failure nor an identity-only result can publish a qualified package.
    assert package_upload['if'] == "success() && inputs.diagnostic_mode == 'full'"
    assert package_upload['with']['if-no-files-found'] == 'error'
    selected = [step for step in workflow['jobs']['windows-core-smoke']['steps']
                if step['name'] == 'Run native Windows supervised incident tests']
    assert len(selected) == 1
    assert 'if' not in selected[0] and 'continue-on-error' not in selected[0]
    assert selected[0]['env']['QT_QPA_PLATFORM'] == 'windows'
    assert selected[0]['env']['METROLIZA_EXPECT_QT_PLATFORM'] == 'windows'
    assert selected[0]['run'].split() == [
        'python', '-m', 'pytest', '-v',
        'tests/test_diagnostic_wire.py', 'tests/test_diagnostic_ring.py',
        'tests/test_diagnostic_incident.py', 'tests/test_diagnostic_store.py',
        'tests/test_diagnostic_transport.py', 'tests/test_diagnostic_supervisor.py',
        'tests/test_diagnostic_launcher.py', 'tests/test_diagnostic_package.py',
        'tests/test_workflow_diagnostics.py', 'tests/test_incident_dialog.py',
        'tests/test_diagnostic_qualification.py', 'tests/test_windows_diagnostic_qualification.py',
        'tests/test_diagnostic_startup_probe.py',
        'tests/test_packaging_setuptools_hook.py',
        'tests/test_windows_runtime_audit.py',
    ]


@pytest.mark.parametrize('outcome', ['absent', 'passed', 'failure', 'error', 'skipped', 'duplicate'])
def test_windows_primary_thread_receipt_publishes_only_known_node_status(outcome):
    import ast
    import xml.etree.ElementTree as ET

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    code = workflow['jobs']['windows-wrapper-diagnostics']['steps'][-1]['run']
    function = next(node for node in ast.parse(code).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'safe_native_controls')
    namespace = {}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<native-controls>', 'exec'), namespace)
    report = ET.Element('testsuite')
    ET.SubElement(report, 'testcase', {'classname': 'SYNTHETIC_PRIVATE_CANARY',
                                     'name': 'test_native_resumed_thread_matches_child_initial_thread'})
    if outcome != 'absent':
        case = ET.SubElement(report, 'testcase', {
            'classname': 'tests.test_windows_ocr_wrapper_completion',
            'name': 'test_native_resumed_thread_matches_child_initial_thread',
            'file': 'SYNTHETIC_PRIVATE_CANARY',
        })
        if outcome in {'failure', 'error', 'skipped'}:
            ET.SubElement(case, outcome).text = 'SYNTHETIC_PRIVATE_CANARY'
        if outcome == 'duplicate':
            report.append(case)
            with pytest.raises(ValueError, match='duplicate_native_control'):
                namespace['safe_native_controls'](report)
            return
    expected = {'absent': 'unobserved', 'passed': 'passed', 'failure': 'failed',
                'error': 'failed', 'skipped': 'skipped'}[outcome]
    assert namespace['safe_native_controls'](report) == {
        'primary_thread_identity': expected, 'interrupted_creation': 'unobserved',
    }
    assert "if result == 0 and set(controls.values()) != {'passed'}:" in code


def test_portable_job_requires_frozen_compute_equivalence_receipt():
    import yaml

    workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text())
    job = workflow['jobs']['windows-portable-onefile']
    steps = job['steps']
    trial = next(step for step in steps if 'qualify_windows_compute_workers.py' in step.get('run', ''))
    assert '--artifact-dir $onedir[0].FullName --receipt $receipt' in trial['run']
    assert "if ($LASTEXITCODE -ne 0) { throw" in trial['run']
    assert 'continue-on-error' not in trial
    assert steps.index(trial) > next(i for i, step in enumerate(steps) if '--kind launcher' in step.get('run', ''))
    receipt = next(step for step in steps if step.get('with', {}).get('name') == 'windows-compute-worker-receipt')
    assert receipt['if'] == 'always()'
    assert receipt['with']['path'].endswith('/compute-worker-receipt/compute-workers.json')


def test_cmm_performance_job_binds_each_measured_run_to_the_built_wheel():
    import yaml

    workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text())
    steps = workflow["jobs"]["cmm-parser-perf-gate"]["steps"]
    install = next(step["run"] for step in steps if "maturin build --locked" in step.get("run", ""))
    measured = next(step["run"] for step in steps if "--enforce-cmm-parser-guardrail" in step.get("run", ""))
    wheel_glob = "dist/native/metroliza_cmm_native-*.whl"
    assert wheel_glob in install and wheel_glob in measured
    assert 'pip install --force-reinstall "${wheels[0]}"' in install
    assert 'for run_idx in 1 2 3; do' in measured
    assert '--cmm-native-wheel "${wheels[0]}"' in measured
    assert "--cmm-native-min-speedup-ratio 1.00" in measured
    assert "--cmm-native-min-usage-rate 0.95" in measured


AUTOMATIC_CHECK_NAMES = {
    'static-checks': 'Static checks',
    'unit-tests': 'Unit tests',
    'native-artifacts': 'Native wheel build and smoke checks',
    'windows-core-smoke': 'Windows core smoke',
    'cmm-parser-perf-gate': 'CMM parser perf guardrail',
    'perf-benchmarks': 'Performance benchmark trend check (non-blocking)',
}
FULL_CI_GATE = "${{ !cancelled() && needs.classify-changes.outputs.docs_only != 'true' }}"


def test_tier_zero_keeps_required_names_and_full_lane_dependencies():
    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    jobs = workflow['jobs']
    for job_id, name in AUTOMATIC_CHECK_NAMES.items():
        job = jobs[job_id]
        assert job['name'] == name
        assert 'classify-changes' in job['needs']
        if job_id == 'static-checks':
            assert job['if'] == '${{ !cancelled() }}'
        elif job_id in {'cmm-parser-perf-gate', 'perf-benchmarks'}:
            assert job['needs'] == ['classify-changes', 'static-checks', 'unit-tests']
            assert job['if'] == (
                FULL_CI_GATE[:-3] + " && needs.static-checks.result == 'success'"
                " && needs.unit-tests.result == 'success' }}"
            )
        else:
            assert job['if'] == FULL_CI_GATE
        assert ('continue-on-error' in job) is (job_id == 'perf-benchmarks')
    classifier = jobs['classify-changes']
    assert classifier['outputs'] == {'docs_only': '${{ steps.classify.outputs.docs_only }}'}
    assert classifier['steps'][0]['with']['fetch-depth'] == '0'
    assert classifier['steps'][-1]['run'] == 'python scripts/ci_change_classifier.py'
    assert classifier['steps'][-1]['id'] == 'classify'
    assert 'continue-on-error' not in classifier
    assert workflow['permissions'] == {'contents': 'read'}


@pytest.mark.parametrize(('result', 'docs_only', 'expected'), [
    ('success', 'true', 0), ('success', 'false', 0),
    ('failure', '', 1), ('skipped', '', 1), ('cancelled', 'true', 1),
    ('success', '', 1), ('failure', 'true', 1), ('success', 'invalid', 1),
])
def test_classifier_failure_cannot_skip_existing_required_static_check(result, docs_only, expected):
    import os
    import subprocess

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    guard = workflow['jobs']['static-checks']['steps'][0]
    assert guard['env'] == {
        'CLASSIFIER_RESULT': '${{ needs.classify-changes.result }}',
        'DOCS_ONLY': '${{ needs.classify-changes.outputs.docs_only }}',
    }
    assert 'if' not in guard and 'continue-on-error' not in guard
    completed = subprocess.run(
        ['bash', '-e', '-c', guard['run']], check=False,
        env={**os.environ, 'CLASSIFIER_RESULT': result, 'DOCS_ONLY': docs_only},
    )
    assert completed.returncode == expected


def test_tier_zero_runs_focused_policy_release_and_secret_checks_only():
    import shlex

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    steps = workflow['jobs']['static-checks']['steps']
    shared = {'Require a successful classification', 'Checkout', 'Setup Python',
              'Release metadata consistency', 'Fetch the pinned release docs commit',
              'Release docs ref is immutable and complete',
              'Secret scan (diff + repository)', 'Release hygiene scan'}
    focused = {'Install focused documentation dependencies', 'Focused documentation and policy checks'}
    for step in steps:
        if step['name'] in shared:
            assert 'if' not in step
        else:
            op = '==' if step['name'] in focused else '!='
            assert step['if'] == f"needs.classify-changes.outputs.docs_only {op} 'true'"
        assert 'continue-on-error' not in step
    docs = next(step for step in steps if step['name'] == 'Focused documentation and policy checks')
    selected = set(shlex.split(docs['run']))
    for name in ('docs_markdown_links', 'docs_policy_repo_metrics_hygiene', 'ci_policy_sync',
                 'ci_change_classifier', 'release_metadata_sync', 'release_hygiene'):
        assert f'tests/test_{name}.py' in selected
    assert 'git diff --check "$base" "$HEAD_REF" --' in docs['run']
    assert 'git merge-base "$BASE_REF" "$HEAD_REF"' in docs['run']
    assert docs['env'] == {
        'EVENT_NAME': '${{ github.event_name }}',
        'BASE_REF': '${{ github.event.pull_request.base.sha || github.event.before }}',
        'HEAD_REF': '${{ github.event.pull_request.head.sha || github.event.after }}',
    }
    install = next(step for step in steps if step['name'] == 'Install focused documentation dependencies')
    assert 'requirements' not in install['run']
    assert all(package in install['run'] for package in ('pytest', 'PyYAML', 'defusedxml'))


def test_topic_push_deduplication_preserves_integration_and_dispatch_qualification():
    from fnmatch import fnmatchcase

    import yaml

    workflow = yaml.load(CI_WORKFLOW_PATH.read_text(), Loader=yaml.BaseLoader)
    triggers = workflow['on']
    assert set(triggers) == {'pull_request', 'push', 'workflow_dispatch'}
    assert not triggers['pull_request']  # No path/base filter can strand a required check.
    assert set(triggers['push']) == {'branches'}
    branches = triggers['push']['branches']
    assert branches == ['master', 'main', 'dev', 'rc', 'develop', 'rc2', 'integrate/**',
                        'release/**', 'hotfix/**', 'build/**']
    for branch in ('main', 'dev', 'rc', 'master', 'develop', 'rc2',
                   'integrate/2026.09-rc1-into-develop',
                   'integrate/nested/branch', 'release/2026.09-rc1', 'hotfix/urgent',
                   'build/onefile-20260927'):
        assert any(fnmatchcase(branch, pattern) for pattern in branches)
    for branch in ('ci/1061-docs-only-path', 'docs/example', 'feature/code', 'fix/mixed'):
        assert not any(fnmatchcase(branch, pattern) for pattern in branches)
    assert 'paths-ignore' not in CI_WORKFLOW_PATH.read_text()
    # Manual jobs retain their own opt-in predicates and bypass docs classification.
    for job_id in ('windows-portable-onefile', 'windows-candidate-acceptance',
                   'windows-diagnostic-qualification', 'windows-wrapper-diagnostics'):
        assert 'needs' not in workflow['jobs'][job_id]
    policy = CI_POLICY_PATH.read_text()
    for text in ('docs-only', 'README.md', 'CHANGELOG.md', 'tests/fixtures/',
                 'workflow_dispatch', 'classify-changes', 'neutral', '#1061', '#976',
                 'build/**', 'Pushes always run the full lane', 'EXECUTABLE_INPUT_DOCS'):
        assert text in policy
