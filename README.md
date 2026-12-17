# Metroliza

[![CI](https://github.com/hexafe/metroliza/actions/workflows/ci.yml/badge.svg)](https://github.com/hexafe/metroliza/actions/workflows/ci.yml)

Metroliza is a Python desktop app for industrial metrology workflows: parsing measurement
reports, organizing data in SQLite, and creating analysis-ready Excel summaries,
dashboard-first grouped analysis, and CSV/production dashboards.

## Repository and release status

The accepted [versioning policy](docs/project/versioning_policy.md) uses development packages
`0.8.0-dev.N`, frozen candidates `0.8.0-rc.N` and the accepted current-scope release `0.8.0`.
Actual build dates and qualification receipts are separate. The development candidate identity is `0.8.0-dev.9`;
version assignment does not claim a new package passed or was delivered. See
[release status](docs/release_checks/release_status.md) for exact evidence and the separate `1.0.0` targets.
Normal work targets `dev`; `main` remains the production/history default. Historical June RC2
evidence is preserved through immutable recovery refs; promotion to `main` is separately gated.

## Quickstart

```bash
python3.11 -m venv .venv  # Windows: py -3.11 -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
python metroliza.py
```

## Configuration essentials

- Local Excel export works with the standard install. To enable interactive Google Sheets
  sign-in when running from source, run `python -m pip install -r requirements-google.txt`
  in the app's Python environment. Standard packaged Windows builds include it.
- Set up a local Google OAuth client before first use. When conversion fails, Metroliza
  keeps the local workbook and shows its path.
- Keep Google OAuth secrets local only: `credentials.json` and generated `token.json` should stay on your machine and must never be committed.
- For complete setup, validation, and troubleshooting, use the dedicated runbook: [`docs/google_conversion_smoke_runbook.md`](docs/google_conversion_smoke_runbook.md).

### License verification mode

Public and internal/enterprise startup defaults to **verification off**. An authorized
deployment administrator can opt in to offline checks for an internal launch with
`METROLIZA_LICENSE_VERIFICATION`. Values are case-insensitive and trimmed.

- `1`, `true`, `yes`, `on` require a valid local `license.key` for this device.
  If verification fails, the dialog explains recovery and startup exits with code 1.
- `0`, `false`, `no`, `off`, missing and unrecognized values disable verification.
  If a setting was inherited accidentally, clear it in the launch environment and restart.
  See the [recovery guide](docs/user_manual/help_startup_and_license.md) and
  [proposed licensing decision](docs/project/licensing_policy.md).
- `METROLIZA_STARTUP_SMOKE` remains available for non-interactive startup smoke checks.
- `METROLIZA_STARTUP_SPLASH=auto|1|0` controls launch feedback. The default `auto`
  shows an animated "Metroliza is loading..." splash during normal GUI launch,
  keeps it visible until feature warmup is complete, and disables it for
  headless UI-smoke runs.

Dependency files:
- `requirements.txt` - runtime
- `requirements-dev.txt` - development/testing
- `requirements-build.txt` - packaging with Google Sheets sign-in support
- `requirements-google.txt` - source install opt-in for Google Sheets sign-in
- `requirements-ocr.txt` - packaged header OCR runtime (ONNX Runtime; user builds)
- `requirements-ocr-benchmark.txt` - adds OpenVINO for OCR benchmarks and the explicit
  `METROLIZA_BUILD_FLAVOR=benchmark` build; user builds never ship OpenVINO

## Windows Runtime Setup And OCR Diagnostics

On Windows, header OCR needs Python packages plus native DLL prerequisites. The
expected baseline is Windows x64, CPython 3.11 x64, Microsoft Visual C++
Redistributable 2015-2022 x64, and the packages/model files listed above.

To create or refresh a local Windows runtime venv from the repo root:

```powershell
.\setup_windows_runtime.ps1 -Clean -InstallVcRedist
```

For a new venv, the script selects CPython 3.11 when the Windows `py` launcher
is available. Without the launcher, make sure `python --version` reports 3.11
before running the command. When reusing an existing venv, check its interpreter
or use `-Clean` to recreate it. The script installs `requirements.txt` and `requirements-ocr.txt`,
checks for the VC++ Redistributable, validates the PyQt/Qt DLL runtime, runs
[source CLI diagnostics](docs/user_manual/main_window.md#check-cli-runtime-information), validates
the vendored RapidOCR model files, and runs isolated ONNX/OpenCV/RapidOCR smoke
tests. If the VC++ Redistributable is missing, either install it from
`https://aka.ms/vs/17/release/vc_redist.x64.exe` or rerun with `-InstallVcRedist`.
If startup fails with `DLL load failed while importing QtCore`, run
`python scripts\validate_qt_runtime.py --compact` inside the activated venv.

To diagnose OCR for one PDF without relying on PowerShell output redirection:

```powershell
.\diagnose_windows_ocr.ps1 `
  -PdfPath "C:\path\to\report.pdf" `
  -DbFile "C:\path\to\reports.db" `
  -OutputPath "$env:USERPROFILE\Desktop\ocr_diag.json"
```

Diagnostics use safe schema version 1: controlled check IDs, required/advisory
classification, pass/fail/skipped status and reason, validated numeric runtime
versions, model counts, extraction mode and metadata-source counts. Document/DB
values, paths, hashes, environment values, raw child output and exception text
are omitted. There is no raw-output mode.

The selected OCR configuration is tested (default: ONNX Runtime CPU), including
its configured model files, imports, engine construction and synthetic inference.
Unselected alternatives are skipped/advisory. Required failures and incomplete
requested PDF/DB inspections return nonzero while preserving completed safe
results. Missing optional metadata is an observation; a missing or unsupported
DB is a failure. Database inspection never creates/migrates a DB, and refuses
active WAL/journal sidecars to avoid stale inspection or sidecar changes.

`--output` / `-OutputPath` publishes complete UTF-8 JSON atomically. Publication
failure returns nonzero and preserves the earlier complete file. Output cannot
alias the PDF, DB or their sidecars. Without an output path the safe result is
printed to stdout. The standalone header script supports the same safe contract.
Direct Python CLI input/output paths are relative to the calling directory;
each input is resolved there before inspection and output protection. The
PowerShell wrapper retains its repository-relative input/output convention.
PowerShell propagates failure and required setup validation stops before setup
completion. Explicit `-SkipOcr` / `-SkipValidation` remains skipped, not tested/pass.
These source diagnostics do not establish clean-Windows packaged acceptance (#901).

## Build Windows EXE

For a simple PyInstaller onefile build on Windows, run from the repo root:

```powershell
.\build_windows_exe.ps1
```

Or double-click/run:

```bat
build_windows_exe.bat
```

The script creates `.venv-build`, installs runtime, PyInstaller, and OCR dependencies,
validates the vendored RapidOCR model files, builds `packaging/metroliza_onefile.spec`,
bundles `THIRD_PARTY_NOTICES.md`, and prints the generated `dist\*.exe` path. Use `.\build_windows_exe.ps1 -Clean` to
remove previous `build`/`dist` output first, or `.\build_windows_exe.ps1 -WithNative` to
use the native-module packaging helper.

For a single-file delivery that starts fast after the first run, pack the onedir with the
native launcher instead of using the PyInstaller onefile. It unpacks the application once per
version into `%LOCALAPPDATA%\Metroliza\runtime` and reuses it on every later start:

```powershell
.\build_windows_portable_exe.ps1              # supervised onedir + portable envelope
.\build_windows_launcher_exe.ps1 -Supervised  # the same onedir -> native launcher EXE
```

The public Windows delivery uses `Metroliza-<version>-windows-x64.exe` and
`Metroliza-<version>-windows-x64.zip`; the optional supervised envelope is distinct as
`Metroliza-<version>-windows-x64-portable.exe`. The actual build date stays in provenance rather
than being encoded as a release counter. Older calendar-named artifacts retain their names. See
`packaging/launcher/README.md` for the format, cache
layout, self-repair contract, benchmark and fallbacks; `scripts/qualify_windows_launcher.py`
qualifies the launcher with a synthetic payload and `scripts/qualify_windows_portable_onefile.py
--kind launcher` the real packaged application.

If the OCR model files are missing, refresh them before building:

```powershell
python scripts/fetch_rapidocr_models.py
```

Official EXE builds include the OCR Python packages, RapidOCR model files, and
`THIRD_PARTY_NOTICES.md`. End users do not need to download OCR model files
separately when using an official EXE.

For a packaged parser smoke check, set a real OCR-needed PDF fixture and an
expected text fragment before launching the EXE:

```powershell
$env:METROLIZA_PDF_PARSER_SMOKE_FIXTURE = "C:\path\to\report.pdf"
$env:METROLIZA_PDF_PARSER_SMOKE_EXPECTED_TEXT = "expected text"
.\dist\metroliza.exe
```

The smoke path verifies that the packaged app can start, open the PDF parser
path, and find the expected text in the fixture. For an OCR-specific fixture,
also confirm the generated parser diagnostics report
`header_extraction_mode="ocr"`.


## Core workflow

1. Parse metrology PDFs/ZIPs and CSV data.
2. Store normalized records in SQLite.
3. Apply grouping labels where needed (default POPULATION rows stay white; user-created groups are auto color-coded with persistent pastel backgrounds).
4. Export local Excel workbooks with editable measurement sheets, summaries, and plots.
5. Review grouped Export analysis in the HTML dashboard; grouping enables dashboard output
   automatically.
6. Optionally generate a Google Sheets version while always keeping a local `.xlsx` fallback.
   - OAuth uses the minimal Drive scope: `https://www.googleapis.com/auth/drive.file`.
7. Optionally analyze CSV/Excel files or cached production-line rows with dashboard-first
   grouped analytics and optional Excel workbooks.
8. Optionally generate an HTML dashboard sidecar with offline Plotly interactions, an
   Auto/Light/Dark theme switch, and workbook-matching PNG snapshots.


## CMM parser backend policy

- Default (`METROLIZA_CMM_PARSER_BACKEND=auto`): native parser when extension is available.
- Automatic fallback to pure Python only when extension is missing.
- Controlled rollback: set `METROLIZA_CMM_PARSER_BACKEND=python`.
- Strict native mode: set `METROLIZA_CMM_PARSER_BACKEND=native` to fail fast if native extension is unavailable.

Parity between native and Python backends is enforced through fixture-based tests in `tests/test_cmm_parser_parity.py`.

## Chart renderer backend policy

- `METROLIZA_CHART_RENDERER_BACKEND` accepts `matplotlib` (default), `auto`, or `native`.
- `METROLIZA_PLOTSTATS_EXPORT_CHARTS=1` enables the release-candidate path that asks `hexafe-plotstats` to produce export chart artifacts first, then falls back to the current Metroliza/native renderer when the package cannot produce a given chart.
- Native chart rendering via `_metroliza_chart_native` is included when the native extension is built/installed in the packaging environment.
- `METROLIZA_CHART_RENDERER_ROLLOUT_CHARTS` accepts a comma-separated allowlist such as `histogram,distribution,iqr,trend`; when unset, all supported chart kinds are enabled whenever native mode is opted in via `auto` or `native`.
- Matplotlib is the current default export path while native chart parity is still being tuned.
- In `auto`, the runtime export path re-enables native selection for enabled chart kinds whose native extension symbols are available.
- If `native` is forced while the native module is unavailable, Metroliza warns and falls back to matplotlib rendering.
- If `native` is forced for a chart kind that is not allowlisted for rollout, Metroliza warns and falls back to matplotlib rendering for that chart kind.
- Runtime export rendering is split into three layers:
  - `runtime` decides whether a chart kind may use the native backend.
  - `oracle` means the export path has already resolved matplotlib-derived geometry/spec data for parity-sensitive charts.
  - `fast-path` means the native compositor can render from that resolved payload without re-running matplotlib layout.
- Histogram, distribution, IQR, and trend use planner-driven native fast-path payloads in the export runtime only when native mode is opted in, the chart kind is allowlisted, and the native backend is available.
- The lower-level `_metroliza_chart_native` compositor entrypoints remain backward-compatible and can still synthesize fallback geometry/metadata for legacy payloads when called directly.
- For deterministic rollback behavior, either leave `METROLIZA_CHART_RENDERER_BACKEND` unset or set it explicitly to `matplotlib`.

## Additional native backend controls

- `METROLIZA_CMM_PERSIST_BACKEND`: controls CMM persistence backend (`auto`/`native`/`python`).
- `METROLIZA_COMPARISON_STATS_CI_BACKEND`: controls comparison bootstrap CI backend (`auto`/`native`/`python`).
- `METROLIZA_COMPARISON_STATS_BACKEND`: controls comparison pairwise backend (`auto`/`native`/`python`).
- `METROLIZA_DISTRIBUTION_FIT_KERNEL`: controls distribution-fit candidate kernel backend (`auto`/`native`/`python`).
- `METROLIZA_GROUP_STATS_BACKEND`: controls group-stats coercion backend (`auto`/`native`/`python`).
- See [`docs/native_build_distribution.md`](docs/native_build_distribution.md) for full backend semantics and packaging requirements.

### Local native chart extension build (optional)

```bash
python -m maturin develop --locked --manifest-path src/metroliza/native/chart_renderer/Cargo.toml
# or build wheel artifacts
python -m maturin build --locked --manifest-path src/metroliza/native/chart_renderer/Cargo.toml --release
```

## Parser plugin resolver controls

- End-user drop-in folder: Metroliza automatically discovers parser plugins placed in `~/.metroliza/parser_plugins/`.
- File suffixes admit a transport candidate; report-family recognition comes from decoded content and semantic measurement-row evidence.
- Default selection is strict and accepts parser probes only with confidence `>=80`. Set `PARSER_STRICT_MATCHING=false` only for compatibility testing that needs the legacy `>=1` threshold.
- Semantic matches rank ahead of legacy probes, then by confidence and plugin priority. An unresolved tie is rejected as ambiguous instead of being decided by a plugin id or file name.
- Match and no-match probes are cached by source content and registry generation. Inspection errors remain retryable.
- Normal report import discovers parser-supported `.pdf`, `.csv`, `.xlsx`, and `.xls` files, so approved CSV/Excel declarative profiles feed the same SQLite, CSV Summary, export, and dashboard path as PDF parsers.
- Advanced override: `PARSER_EXTERNAL_PLUGIN_PATHS` can point to extra plugin files or directories.
- Active parser plugin onboarding docs live under [`docs/parser_plugins/README.md`](docs/parser_plugins/README.md).
- Parser profile and generated-plugin handoff folders include self-contained LLM contracts, contract snippets, small prompts, a privacy checklist, and a manifest so external/local models do not need repository access.

## Group Analysis

Grouped Export analysis is dashboard-first. When grouping is applied, Export enables the
HTML dashboard automatically and writes the standard group comparison there. The workbook
stays focused on the main exported measurement sheets and selected workbook charts; do not
look for the standard group-analysis report as extra workbook worksheets.

Use Export grouping when you want named groups compared in the browser dashboard. Without
grouping, group analysis is off.

Current end-user training lives in the manuals:

- Export workflow and output choices:
  [`docs/user_manual/export_overview.md`](docs/user_manual/export_overview.md)
- CSV/Excel dashboard workflow, large-dataset options, sampling, snapshots, and
  troubleshooting: [`docs/user_manual/csv_summary.md`](docs/user_manual/csv_summary.md)
- Group analysis interpretation guide:
  [`docs/user_manual/group_analysis/user_manual.md`](docs/user_manual/group_analysis/user_manual.md)
- Printable group analysis companion:
  [`docs/user_manual/group_analysis/user_manual.pdf`](docs/user_manual/group_analysis/user_manual.pdf)

A practical reading order for grouped dashboard output is: start with the dashboard
summary, open the metric section you care about, then use the pairwise table, plots,
diagnostics, and caution notes for deeper review.

## Capability metrics legend (summary report)

Histogram statistics tables now use capability terminology aligned with common SPC notation:

- **Two-sided specs**: `Cp` and `Cpk` are shown.
- **One-sided upper specs**: `Cp` is shown as not defined (`Cp (not defined for one-sided) ⓘ`), and capability is shown as **`Cpu`**.
- **One-sided lower specs**: `Cp` is shown as not defined (`Cp (not defined for one-sided) ⓘ`), and capability is shown as **`Cpl`**.

Examples of metric availability by spec type:

- `Spec type: two-sided` → `Cp`, `Cpk`.
- `Spec type: one-sided upper` → `Cp (not defined for one-sided) ⓘ`, `Cpu`.
- `Spec type: one-sided lower` → `Cp (not defined for one-sided) ⓘ`, `Cpl`.

## Documentation map

### User manuals

- User manual hub: [`docs/user_manual/README.md`](docs/user_manual/README.md)
- Main window guide: [`docs/user_manual/main_window.md`](docs/user_manual/main_window.md)
- Parsing guide: [`docs/user_manual/parsing.md`](docs/user_manual/parsing.md)
- Modify Database guide: [`docs/user_manual/modify_database.md`](docs/user_manual/modify_database.md)
- Export overview: [`docs/user_manual/export_overview.md`](docs/user_manual/export_overview.md)
- CSV Summary guide: [`docs/user_manual/csv_summary.md`](docs/user_manual/csv_summary.md)
- Group analysis interpretation guide: [`docs/user_manual/group_analysis/user_manual.md`](docs/user_manual/group_analysis/user_manual.md)
- Group analysis printable companion: [`docs/user_manual/group_analysis/user_manual.pdf`](docs/user_manual/group_analysis/user_manual.pdf)

### Other repository docs

- Release highlights: [`CHANGELOG.md`](CHANGELOG.md)
- Third-party notices for packaged distributions: [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)
- Contribution guide: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Docs policy and lifecycle: [`docs/documentation_policy.md`](docs/documentation_policy.md)
- Release runbooks/checklists: [`docs/release_checks/`](docs/release_checks/)
- Google conversion smoke runbook: [`docs/google_conversion_smoke_runbook.md`](docs/google_conversion_smoke_runbook.md)
- Parser plugin generation and onboarding: [`docs/parser_plugins/README.md`](docs/parser_plugins/README.md)
- Historical plans and retired docs: [`docs/archive/`](docs/archive/)

## Read-only CMM database check

To check existing imports for extra page-break blocks, close Metroliza and use a
checkpointed database (no WAL/SHM/journal sidecars) plus the original report folders
or ZIP/TAR archives. From an installed source environment:

```bash
PYTHONPATH=src:. python scripts/detect_cmm_page_breaks.py reports.db original_reports/ reports.zip --output comparison.json
```

On Windows (PowerShell): `$env:PYTHONPATH = "src;."; python scripts\detect_cmm_page_breaks.py reports.db original_reports\ --output comparison.csv`.
Run it on a copy: close Metroliza normally (closing checkpoints the database), then copy the
`.db` file. Archives are extracted to a temporary directory, so leave free disk space.

Use `.csv` for CSV output; the output must be a new file. Every stored report gets
counts and a verdict. SHA-256 identifies sources; missing sources and weak identity
remain explicit. `EXTRA_BLOCKS_SUSPECTED` needs investigation; `MATCH` confirms
counts only. The script never repairs, re-imports or migrates the database. Keep
the database closed throughout the check. See the script docstring for limits.

## Release metadata

Current release highlight (`0.8.0-dev.13`): Run Reports analysis from the command line or a watched folder, reopen complete workspaces and compare results with approved baselines.

Historical build `261119` contains the main Reports HTML export and safe diagnostics correction
on the unchanged RC1 line. Exact source, CI, Windows package and delivery evidence is
recorded in the [release status hub](docs/release_checks/release_status.md) and its linked
issue ledger. Earlier builds retain their original source/package outcomes; a current
version label does not change those historical receipts. The current
[workflow manuals](docs/user_manual/README.md) include the
[keyboard reference](docs/user_manual/keyboard_shortcuts.md).

Canonical release metadata is in `src/metroliza/app/version.py`. The root `VersionDate.py`
module remains as a compatibility import for existing scripts.

### Changelog highlights (release `0.8.0-dev.13`)

- Run Reports analysis from the command line or a watched folder, reopen complete workspaces with their run history, compare results with approved baselines and share verifiable evidence bundles.
- Group Analysis shows pooled statistics, capability details and each warning on its own row; effect-size intervals after the first pair and adjusted distribution-test results can differ from earlier builds, while the first pair and the overall interval stay the same.
- See [`CHANGELOG.md`](CHANGELOG.md) for end-user release notes and version history.

Sync docs from release metadata:

```bash
python scripts/sync_release_metadata.py
```

Validate metadata consistency:

```bash
python scripts/sync_release_metadata.py --check
```
