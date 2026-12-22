# Release candidate checklist

This is the timeless, authoritative release-promotion gate. It intentionally does
not carry checked boxes from older builds. Exact commands, counts, commit SHAs,
workflow runs, artifacts, waivers, and sign-offs belong in a dated file under
`docs/release_checks/` and must identify the build being promoted.

The [versioning policy](../project/versioning_policy.md) distinguishes development `-dev.N`
packages, frozen `-rc.N` candidates and accepted stable scope, with actual dates recorded separately.
Its two additional `1.0.0` product targets do not replace these applicable release gates.
Use its [platform matrix](../project/versioning_policy.md#platform-support) to define the
candidate's supported environment and the intended clean-machine test target.

Canonical release identity comes from `src/metroliza/app/version.py`. Run
`python scripts/sync_release_metadata.py --check` before recording evidence; do
not copy an older build identifier into this checklist.

Prepare on `rc`, reconcile to `dev` and reserve `main` for separately approved production promotion.
Follow the [candidate lifecycle](branching_strategy.md#candidate-lifecycle) even for a rejected RC.

## 1. Scope, ownership, and freeze

- [ ] Release owner, QA owner, release engineer, and backups are named.
- [ ] Verify branch and tag protection, approvals and immutable `vX.Y.Z-rc.N` tag resolution
  to the reviewed SHA/tree. Dispatch Combined on that tag for RC qualification.
- [ ] Scope is frozen; every late change has rationale, owner, test evidence, and rollback plan.
- [ ] Every open defect is classified as release-blocking or explicitly deferred with owner approval.
- [ ] The dated evidence file records branch, exact commit SHA, public version label, build ID, and artifact IDs.
- [ ] `README.md`, `CHANGELOG.md`, `docs/README.md`, and relevant runbooks describe the current behavior.
- [ ] In-app release notes distinguish new features, behavior changes, migrations, known limitations,
  and manual gates. Separate the current version from earlier highlights. Use the exact candidate's
  evidence for build-specific instructions and gate status.
- [ ] Versioned release notes include installation, supported environment, migration and rollback
  compatibility, including how to preserve user data.
- [ ] Dependency pins and sibling checkout SHAs agree across requirements, CI, and hygiene tests.

## 2. Clean Python 3.14 local gate

Use a fresh environment resolved from `requirements-dev.txt`. Record Python,
Ruff, Qt, PyMuPDF, cryptography, and pinned sibling-package versions plus
`python -m pip check` output in the dated evidence file.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip check
PYTHONPATH=src:. python -m ruff check .
PYTHONPATH=src:. python -m compileall -q -x '^\./\.git/' .
python scripts/sync_release_metadata.py --check
python scripts/check_release_hygiene.py
python scripts/security_audit.py --ci --sibling-root /home/hexaf/Projects
QT_QPA_PLATFORM=offscreen PYTHONPATH=src:. python -m pytest tests -q \
  --cov=src/metroliza --cov=modules --cov=scripts --cov-report= --cov-fail-under=0
```

- [ ] Full tests pass without unexpected skips or first-party import failures.
- [ ] Coverage threshold from `unit-tests` passes.
- [ ] The `unit-test-coverage` artifact `coverage.xml` is reviewed for the exact commit.
- [ ] Ruff, compileall, metadata sync, release hygiene, and CI-mode security audit pass.
- [ ] Dependency audit reports no unapproved known vulnerabilities.
- [ ] Focused performance/query-plan guards pass for every changed hot path.

## 3. Automatic GitHub CI gate

All automatic jobs must reach terminal success for the exact pushed commit:

- [ ] `static-checks`
- [ ] `unit-tests`
- [ ] `windows-core-smoke`
- [ ] `native-artifacts`
- [ ] `cmm-parser-perf-gate`
- [ ] `perf-benchmarks` completes and any advisory regression is reviewed

Record the workflow run URL/ID and exact SHA. A green run for an older commit is
not evidence for the promoted build.

## 4. Packaging and clean-machine gate

For the supported Windows ZIP, follow the clean-build command, fixture and Combined job in the
[Windows acceptance procedure](./windows_candidate_acceptance.md). Bind the qualified onedir,
smoked native launcher and re-verified download to the same source and payload.

- [ ] Match the [Reports smoke](windows_candidate_acceptance.md#canonical-reports-smoke)
  receipt to the EXE SHA-256 in the verified downloaded ZIP. Repeat the journey on the intended
  clean Windows x64 desktop and record its environment and result or the existing specific waiver.
- [ ] PyInstaller onefile artifact builds, is versioned correctly, and launches on clean Windows.
- [ ] PyInstaller onedir artifact builds and launches on clean Windows.
- [ ] Nuitka artifact builds and launches, or a dated release-owner waiver explains why it is excluded.
- [ ] Native wheels build for release targets and native plus pure-Python fallback smoke tests pass.
- [ ] Every native wheel resolves with the versioned `Cargo.lock`; lockfiles and the recorded Rust notice inventory match.
- [ ] Representative report parse, SQLite load, dashboard export, and optional workbook export pass from packaged artifacts.
- [ ] Startup evidence covers onefile extraction, Qt splash handoff, first event-loop tick, and feature warmup.
- [ ] `THIRD_PARTY_NOTICES.md` and a visible notices/licenses sidecar ship beside every executable/archive.
- [ ] The resolved Python and Rust dependency/license inventory is attached to the build evidence.
- [ ] Release-owner/legal confirmation is recorded for PyQt/Qt and PyMuPDF distribution obligations.

The hosted `packaging-smoke` and `windows-startup-benchmark` lanes may support
this evidence, but manual clean-machine launch and core-flow checks remain
release-blocking unless the release owner records a specific waiver.

## 5. Google conversion gate

Google conversion smoke is release-blocking for promoted RC artifacts; green CI does not satisfy that gate.
It runs only on a secure local workstation with
a sandbox account because OAuth client and token files are never materialized
on hosted runners.

- [ ] The command in `docs/google_conversion_smoke_runbook.md` runs against the exact build commit.
- [ ] Upload/conversion returns a matching file ID and HTTPS spreadsheet URL.
- [ ] Converted tab titles exactly match the generated workbook (`MEASUREMENTS`, `REF_A` for the smoke fixture).
- [ ] Warnings are empty and the local `.xlsx` fallback remains available.
- [ ] Evidence is recorded in `docs/release_checks/google_conversion_smoke.md` without secrets.

## 6. Product and data-integrity smoke

- [ ] For affected desktop and dashboard workflows, attach a completed
  [accessibility smoke record](accessibility_smoke_template.md) for the exact Windows artifact.
  Include independent keyboard-only and mouse-plus-left-hand passes, physical Polish input,
  DPI and text scaling, screen reader and offline browser observations, and the product owner's decision.

- [ ] CMM parser native/Python parity and mutation detection pass on representative fixtures.
- [ ] CSV Summary remains dashboard-first; workbook output is explicit opt-in.
- [ ] No eager/direct pandas startup coupling is introduced. Packaging may still include pandas through pinned runtime dependencies.
- [ ] Report edits, grouping assignments, exports, and industrial sync preserve SQLite transaction and rollback behavior.
- [ ] Realtime polling, anomaly events, dashboard snapshots, stale-writer protection, replay, cancellation, and shutdown pass.
- [ ] Google cancel/timeout/fatal-validation paths leave no orphaned converted file.
- [ ] Legacy `modules.*` compatibility imports and documented public paths still resolve.
- [ ] Deprecated Group Comparison and BOM entry points remain compatible for their announced window and emit the expected notice.

## 7. Security and privacy gate

- [ ] Secret scanning covers all tracked text/decodable files, private keys, extensionless files, shell, and PowerShell content.
- [ ] No real reports, databases, logs, exported workbooks, `credentials.json`, or `token.json` are tracked or bundled unintentionally.
- [ ] OAuth/token storage permissions, redaction, migration, and symlink protections pass.
- [ ] CI Actions use immutable reviewed SHAs, least-privilege permissions, disabled checkout credential persistence, bounded timeouts, and concurrency cancellation.
- [ ] Industrial credentials, connection strings, raw SQL, and source payloads remain redacted from diagnostics and logs.

## 8. Promotion decision and rollback

- [ ] No unresolved release-blocking defect remains.
- [ ] QA, release engineering, release owner, and required legal/compliance owners sign the dated evidence.
- [ ] Known issues and tester communication are ready.
- [ ] Previous stable tag/artifact, source and checksums are recorded and the artifact is verified
  runnable. Keep the retained copy and its provenance, notices and receipts retrievable.
- [ ] Rollback owner, previous package location, backup location and data compatibility are recorded.
  Follow [Rollback without overwriting user data](#rollback-without-overwriting-user-data).
- [ ] Before the approved promotion, compare the proposed merge source and reviewed candidate
  tag to the exact SHA in the ledger. Stop on movement. The orchestrator owns the reviewed merge.
  Check the production base before handing off.

```bash
git checkout main
git pull --ff-only origin main
git rev-parse 'refs/tags/v0.8.0-rc.1^{commit}' # Substitute the approved candidate tag.
```

- [ ] The release tag is created from the reviewed merge commit and pushed.
- [ ] The production result is reconciled into `dev` through a reviewed PR.
- [ ] Final artifact hashes, publication location, announcement, and post-release monitoring owner are recorded.

### Candidate closeout

- [ ] Record promotion, supersession or withdrawal. Retain the immutable evidence and close
  stabilization. Reconcile fixes and record each temporary head's retirement or live consumer
  under the [exact-ref cleanup gate](branching_strategy.md#cleanup-gate).

### Rollback without overwriting user data

1. Before upgrade, make a verified pre-upgrade backup of each Reports database via the
   [Reports backup workflow](../user_manual/modify_database.md#back-up-or-restore-a-reports-database).
   Preserve source reports, saved workspaces, and completed exports outside the application or
   launcher cache directory. Keep a private backup of the corresponding Windows per-user stores,
   including the native Qt registry preferences for `Hexafe/Metroliza` and Metroliza's local app
   data and profile directories. Keep credentials and private profile backups out of release
   artifacts. Record affected formats and compatibility steps in the migration notes.
2. If rollback is needed, close Metroliza and wait for active jobs to finish or cancel.
   Preserve a separate verified copy of the newer data, outputs and per-user stores, including
   changes made since the pre-upgrade backup. Verify the previous stable ZIP against its
   recorded SHA-256.
3. Use a fresh Windows user account with its own profile, or an isolated Windows environment
   with independent per-user registry and app-data stores. Extract the previous stable ZIP
   there and verify the EXE against its recorded SHA-256 before launching it. Keep both versions'
   original profile stores intact and give the validation environment access only to working
   copies of the affected data. If a database was migrated
   or compatibility is unknown, prepare a copy of the verified pre-upgrade backup at a new path
   using the documented restore workflow where available. Leave **Upgrade to the current
   Reports schema** clear when restoring the older format.
4. Before loading a saved workspace or profile, check where every referenced input, database and
   output path resolves. Explicitly rebind saved absolute locations to the verification copies
   and put every output and database write target inside the verification directory. Use the
   [workspace copy procedure](../user_manual/main_window.md#move-or-copy-a-saved-reports-workspace)
   where available. When a reference cannot be safely checked or rebound before load, start
   with an empty workspace and select the copied inputs and destinations directly. Verify the
   restored data and core workflow in isolation. If returning to work on the previous version,
   keep using the isolated profile and the verified compatible copies.
5. If the required artifact, compatible backup or isolation cannot be verified, stop before
   replacing files and record the recovery gap with the release owner. Record the artifact,
   data copy, isolated environment and rollback result in the release evidence. Published
   tags and artifacts retain their identities. Any corrective distribution uses the normal
   release procedure.
