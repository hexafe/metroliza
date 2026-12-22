# Native module build and distribution requirements

This project ships optional native extension modules:

- `_metroliza_cmm_native` (`src/metroliza/native/cmm_parser`)
- `_metroliza_group_stats_native` (`src/metroliza/native/group_stats_coercion`)
- `_metroliza_comparison_stats_native` (`src/metroliza/native/comparison_stats_bootstrap`)
- `_metroliza_distribution_fit_native` (`src/metroliza/native/distribution_fit_ad`)
- `_metroliza_chart_native` (`src/metroliza/native/chart_renderer`)

Each extension is optional at runtime. The app must keep deterministic Python-path behavior when native binaries are unavailable.

The [versioning policy](project/versioning_policy.md) owns the exact public version and separate
actual build date. The artifact names below use the full supported semantic label, such as
`0.8.0-dev.1`; they do not append a date counter. Historical calendar-named artifacts are unchanged.

## Supported platforms and architectures

Native wheels are built for CPython 3.14 on:

- Linux: `x86_64` (`manylinux`) and `aarch64`.
- Windows: `AMD64`.
- macOS: `x86_64` and `arm64`.

Source distributions (`sdist`) are published for unsupported combinations.
On unsupported platforms, the app defaults to pure-Python parsing.

## Wheel build pipeline

Build tooling requirements are tracked in `requirements-build.txt` (`maturin`, `cibuildwheel`, `build`).

Native crate manifests:

- `src/metroliza/native/cmm_parser/Cargo.toml`
- `src/metroliza/native/group_stats_coercion/Cargo.toml`
- `src/metroliza/native/comparison_stats_bootstrap/Cargo.toml`
- `src/metroliza/native/distribution_fit_ad/Cargo.toml`
- `src/metroliza/native/chart_renderer/Cargo.toml`

Each manifest has a versioned sibling `Cargo.lock`. Release and CI builds use
`--locked`; dependency updates must refresh the affected lockfiles and the
build's third-party inventory together.

Local developer commands:

```bash
# build binary wheel(s) for local interpreter
python -m maturin build --locked --manifest-path src/metroliza/native/cmm_parser/Cargo.toml --release
python -m maturin build --locked --manifest-path src/metroliza/native/group_stats_coercion/Cargo.toml --release
python -m maturin build --locked --manifest-path src/metroliza/native/comparison_stats_bootstrap/Cargo.toml --release
python -m maturin build --locked --manifest-path src/metroliza/native/distribution_fit_ad/Cargo.toml --release
python -m maturin build --locked --manifest-path src/metroliza/native/chart_renderer/Cargo.toml --release

# install extension in editable/dev mode
python -m maturin develop --locked --manifest-path src/metroliza/native/cmm_parser/Cargo.toml
python -m maturin develop --locked --manifest-path src/metroliza/native/group_stats_coercion/Cargo.toml
python -m maturin develop --locked --manifest-path src/metroliza/native/comparison_stats_bootstrap/Cargo.toml
python -m maturin develop --locked --manifest-path src/metroliza/native/distribution_fit_ad/Cargo.toml
python -m maturin develop --locked --manifest-path src/metroliza/native/chart_renderer/Cargo.toml
```

Windows/PowerShell helper for the full native-first packaging flow:

```powershell
# build all native extensions, verify them, then package with Nuitka
./packaging/build_native_and_package.ps1

# build all native extensions, verify them, then package with PyInstaller
./packaging/build_native_and_package.ps1 -Packager pyinstaller

# only build+verify native extensions, skip packaging
./packaging/build_native_and_package.ps1 -Packager none

# narrow the build to the parser/chart hot paths
./packaging/build_native_and_package.ps1 -NativeTargets cmm,chart -Packager nuitka
```

The helper script:

- installs `requirements-build.txt` into the active Python environment,
- builds the requested native modules with `python -m maturin develop --locked --release`,
- verifies backend availability in that same environment,
- then optionally hands off to `packaging/build_nuitka.ps1` or `python -m PyInstaller`.

On Windows, prefer CPython 3.14 x64 for release packaging. The helper warns on other interpreter versions because the project CI/wheel path is validated there first.

The required [native CI job](ci-policy.md) uses CPython 3.14.11 and Rust 1.95.0
to build all five Linux wheels with `maturin build --locked --release`. It
installs the wheels and checks imports, explicit fallbacks, chart dispatch and
parser parity. Release platform support also needs evidence from its own build
and package lanes.

For CMM, CI builds twice from clean extracts of the checkout commit with empty
Cargo targets and `SOURCE_DATE_EPOCH` set to the commit timestamp. The job compares
SHA-256 digests of the Linux extension inside the two wheels and installs the
first wheel for smoke and parity tests. This gate covers the CMM extension bytes
for one CI environment. Whole-wheel bytes and other crates or platforms require
their own evidence.

## Parity and performance evidence

| Extension | Boundary | Existing reference evidence |
| --- | --- | --- |
| CMM parser | Native block parsing for eligible reports and a standalone flat-row normalization bridge. The application normalizes imported rows in the Python parser and writes through the Python repository. | [Parser parity and persistence routing](../tests/test_cmm_parser_parity.py) and the [synthetic parser guardrail](release_checks/cmm_parser_perf_guardrail.md). |
| Group stats | Coercion of measurement vectors before computation in the shared analytics service | The mixed-type preprocessing scenario in [benchmark_paths.py](../scripts/benchmark_paths.py) compares the Python and native preparation paths. This is distinct from measuring end-to-end reports. |
| Comparison stats | Native pairwise statistics and bootstrap confidence intervals | [Python/native numerical and fallback cases](../tests/test_comparison_stats.py) and the [comparison benchmark](../scripts/benchmark_comparison_stats.py), which measures input marshaling separately. |
| Distribution fit | Candidate fitting and goodness-of-fit kernels | [Native parity cases](../tests/test_distribution_fit_native_parity.py) and the [batch fit benchmark](../scripts/benchmark_distribution_fit_batch.py). |
| Chart renderer | Native workbook chart compositor behind the renderer boundary | [Compiled-wheel smoke](../tests/test_native_chart_renderer_smoke.py) and the [Matplotlib geometry fixtures](../tests/fixtures/chart_parity/README.md). |

The historical performance branch's source is recoverable through
[PR #889](https://github.com/hexafe/metroliza/pull/889) at
`75f79b5a1c9211019c8b5d75ea61a904aad5fc55`. The
[March 2026 audit](archive/2026/performance_boost_audit_2026_03.md)
records its baseline in the environment used then. Run new comparisons on the
current source and record the actual backend, toolchain, fixture and repeat method.
Advisory timings and forced-mode parity cover the measured scenario. See the
[candidate decisions and promotion gates](roadmaps/rust_acceleration_scope.md)
and the [benchmark and parity work](https://github.com/hexafe/metroliza/issues/918).

### Required compiled parity

After installing all five locked release wheels, run the same selection as
the native-artifacts CI job from the repository root.

```bash
METROLIZA_REQUIRE_NATIVE_PARITY=1 PYTHONPATH=src:. python -m pytest -q \
  tests/test_comparison_stats.py tests/test_918_performance_evidence.py \
  tests/test_cmm_parser_parity.py tests/test_918_native_contracts.py
```

The [compiled contract tests](../tests/test_918_native_contracts.py) pin each
implementation separately and require actual extension functions. A missing
backend fails this job. Local source runs without the flag may skip unavailable
extensions. The two legacy SQLite writer cases remain conditional. The
[stage measurements](perf_baseline.md#native-call-stage-measurements)
exercise the five entry points independently of the wheel job.

## Runtime backend + fallback behavior

The CMM block parser uses Python in frozen `auto` mode. Set
`METROLIZA_ENABLE_NATIVE_IN_FROZEN=1` to allow availability-driven block parsing.
For the experimental paths below, an installed extension and the frozen-runtime
flag alone leave the default on Python. Each path has its own native opt-in.

### CMM parser/persistence (`src/metroliza/native_bridges/cmm_native_parser.py`)

`METROLIZA_CMM_PARSER_BACKEND` selects the backend for eligible block parsing:

- `auto` (default): use native backend when available; if extension import is unavailable, use pure Python.
- `native`: require native backend and raise if unavailable.
- `python`: force pure-Python backend (controlled operational rollback).

For [fixture parity](../tests/test_cmm_parser_parity.py), pin this setting separately for
each arm. Passing `use_native=False` in `auto` can still select the installed parser.
Compare serialized blocks, including the integer zero for inferred numeric defaults and
the text `"0"` for omitted bonuses in six-value DF and A rows. Explicit numeric inputs
remain floats. Compare normalized rows by serialized type and value independently
of writer availability. If the extension cannot extract a list of text lines, it
passes the original input to the Python parser before parsing. This preserves the
reference exception class and reason for malformed input.

Reports with measurement-status tokens use Python block parsing before backend
selection, including when `native` is requested. The single-stage and two-stage
import paths use the parser's Python `parse_measurements()` to normalize rows
and `ReportRepository` to write the current SQLite schema. [CMM import path](../src/metroliza/parsing/cmm_report_parser.py)

`METROLIZA_CMM_PERSIST_BACKEND` selects the standalone flat-row normalization
bridge. It is experimental and `auto` selects Python by default. Set the flag
to `native` to opt in and raise if the normalizer is unavailable. Direct callers
can also pass `use_native=True` in eligible `auto` runtimes. The Rust bulk writer
targets the legacy schema and is outside the current import route.

### Comparison stats (`src/metroliza/native_bridges/comparison_stats_native.py`)

- `METROLIZA_COMPARISON_STATS_CI_BACKEND` controls bootstrap CI native usage (`auto`/`native`/`python`).
- `METROLIZA_COMPARISON_STATS_BACKEND` controls pairwise native usage (`auto`/`native`/`python`).
- Both paths are experimental. The default `auto` and explicit `python` return
  `None` so callers run their Python implementations.
- In `native`, unavailable symbols raise `RuntimeError`.

When effect-size intervals are requested, `compute_metric_pairwise_stats` requires a finite
`ci_level` strictly between 0 and 1 and a positive integer `ci_bootstrap_iterations`
no greater than `sys.maxsize` (booleans are invalid). This bound fits both the native
index width and signed NumPy dimensions. Invalid settings raise `ValueError` naming the field before backend
selection. Disabled intervals ignore these settings. Empty groups retain their pair rows without
an interval. Other pairs keep their seeded intervals, even when a group has only missing values.
The [comparison regression tests](../tests/test_918_performance_evidence.py) run alongside
[reference comparisons](../tests/test_comparison_stats.py) in the native wheel job with
`METROLIZA_REQUIRE_NATIVE_PARITY=1`, which requires all five extensions.

The compatibility bootstrap kernel uses NumPy's generator with the reference seed and draw order.
Cohen's d, eta squared and omega squared draw one group at a time. Cliff's delta draws both
samples per replicate. Each call in a batch starts a fresh stream for its pair. The low-level
batch API reuses the supplied seed by default. Group analysis requests `advance_seed=True`
to match the pinned package, starting at 42 and advancing once per estimable pair. Older
extensions use the scalar kernel with explicit seeds. Rebuild the comparison extension
to pick up the `insufficient_n` result for groups with fewer than two observations.
The native kernel
processes one pair at a time and draws at most 32,768 indices per chunk, or one larger replicate
when a sample exceeds that size. Eta and omega squared replay the same draws to calculate
between-group sums of squares in the reference order after finding the grand means. The parity
tests compare the returned percentile endpoints with the Python implementation for the same draws.

### Chart renderer (`src/metroliza/charts/chart_renderer.py`)

- The experimental Metroliza compositor defaults to `matplotlib`. Setting
  `METROLIZA_CHART_RENDERER_BACKEND` explicitly to `auto` or `native` opts into rollout.
- For standard workbook summary charts rendered through the Metroliza chart renderer, eligible payloads try the `hexafe-plotstats` chart artifact path first by default. The configured renderer handles the fallback. Set `METROLIZA_PLOTSTATS_EXPORT_CHARTS=0` (or `false`/`off`/`legacy`) to skip that first attempt.
- Native rollout selection is controlled per chart kind by `METROLIZA_CHART_RENDERER_ROLLOUT_CHARTS` (comma-separated allowlist such as `histogram,distribution,iqr,trend`); when unset, all supported chart kinds are enabled whenever `auto` or `native` is selected.
- Native chart rendering is shipped when `_metroliza_chart_native` is available in the packaged build environment.
- The current native module covers histogram, distribution, IQR, and trend summary charts through the `_metroliza_chart_native` extension surface.
- The extension calls the Python compositor for these four charts. Its entry points return
  identical PNG bytes and propagate compositor exceptions with their original type and
  reason. The outer renderer retains its separate fallback policy.
- The native chart path is a payload-driven non-matplotlib compositor intended for workbook/export rendering, not an HTML/interactive chart stack.
- The optional HTML dashboard sidecar remains a separate Python-side export artifact rather than part of the native chart extension.
- The dashboard copies a vendored Plotly runtime into each exported `*_dashboard_assets/` folder, so interactive hover/zoom works offline and survives frozen Windows builds without a CDN dependency; the saved page also ships an Auto/Light/Dark theme control.
- A per-chart `native` request warns and selects Matplotlib when the native symbol is unavailable or the chart kind is disabled. A native render call that raises can also use its supplied Matplotlib figure. A caller without that figure gets an error.
- For those summary worksheet images, set `METROLIZA_PLOTSTATS_EXPORT_CHARTS=0` together with `METROLIZA_CHART_RENDERER_BACKEND=matplotlib` to select Matplotlib. The Industrial/CSV workbook's ungrouped histogram can still use its separate Plotstats adapter. [Industrial/CSV worksheet charts](../src/metroliza/industrial/industrial_analytics_workbook_charts.py)
- For standard HTML summary charts, the shared distribution and IQR Plotly builders run before the Plotstats flag gates the generic package attempt. The dashboard can still build Python Plotly specs when no earlier attempt returns a spec. The Group Analysis violin checks the flag before its separate package attempt and can fall back to its Python Plotly builder. [Dashboard chart dispatch](../src/metroliza/charts/export_html_dashboard.py)
- With the plotstats-first path disabled, `auto` re-enables native selection for enabled chart kinds when the extension is present and otherwise falls back to matplotlib.
- CI's native-artifacts job runs the [compiled-wheel smoke](../tests/test_native_chart_renderer_smoke.py), the [live histogram parity gate](../tests/test_histogram_visual_parity.py) and a focused export-runtime fast-path smoke.
- In the export runtime, histogram, distribution, IQR, and trend use planner-driven resolved specs on the native fast-path only when native mode is opted in and the chart kind is enabled for rollout.

The workbook histogram gate detects the axes frame separately in each 960 × 540 PNG. It checks
both horizontal edges of each bar, the fill height at interior columns, and the mean and limit
line positions within 2 px of the planned geometry. The planner starts the y-axis at zero and
omits empty bins. The gate checks their interior columns for fill. The drawing controls
omit the mean stroke, shorten a bar, and shift one bar 6 px horizontally during compositing.
[Mean and height controls](../tests/test_histogram_rendered_geometry.py) ·
[Horizontal shift control](../tests/test_histogram_shifted_bar.py)

The line mask accepts pixels with at least 25% of the stroke's configured opacity and at most
6 RGB levels of residual error per channel after blending over white or bar fill. With
Matplotlib 3.11.2 (Agg), partially covered stroke pixels matched at about 26% coverage with
residuals below 1.2 RGB levels in the measured fixtures. A single mean-line column must contain
matching pixels totaling at least half the axes height. The live fixtures measured at least
262 matching mean pixels in a 403 px frame for both renderers.

CI sets `METROLIZA_REQUIRE_NATIVE_HISTOGRAM=1` so a missing compiled histogram backend fails the gate.
The compiled Rust histogram entry point delegates rendering to
`metroliza.charts.native_chart_compositor` in Python. The gate exercises that packaged compositor
path. [Rust entry point](../src/metroliza/native/chart_renderer/src/lib.rs)

The 17.2% image-wide pixel cap is a smoke check. It counts pixels where any RGB channel differs
by more than 40 levels out of 255. The local Linux x86-64 CPython 3.11 run used the
`metroliza_chart_native` 0.1.0 wheel with Matplotlib 3.11.2 and Pillow 13.0.0. The differing-pixel
share was **8.2733%** (42,889 of 518,400) for the two-sided fixture and **8.5783%**
(44,470 of 518,400) for the upper-limit-only fixture.

#### Plotstats ownership and migration checks

`hexafe-plotstats` owns reusable chart payloads, plot construction and rendering. The
[Metroliza adapter](../src/metroliza/charts/hexafe_plotstats_adapter.py) supplies a chart mapping,
the target (`html_dashboard`, `workbook_image` or `excel_chart_data`), rendering options and theme
to the pinned package's `chart_artifact_from_metroliza_payload` function. The consumer checks the
requested result before using its Plotly data or PNG bytes. The package can also return editable
chart data, statistics tables and diagnostics. Inspect the target-specific result when updating
the exact SHA in [requirements.txt](../requirements.txt).

Metroliza owns measurement selection, report and workbook placement, dashboard assembly and its
offline assets. The adapter still adjusts display semantics such as histogram labels, axis scaling
and reference traces. `METROLIZA_PLOTSTATS_EXPORT_CHARTS=0` bypasses primary artifact selection
where that flag is used. The dashboard compatibility path can still use the package's older
Plotly adapter and has a local fallback for supported payloads if both package paths fail.

##### Chart decisions for [#907](https://github.com/hexafe/metroliza/issues/907)

The [synthetic measurements](../tests/test_plotstats_qualification.py) use
`hexafe-plotstats@1e2c72107d342f44a37e5fb78d7d76992ea60315` on Linux with Python 3.11.
**Go** keeps a route that already delivers a usable artifact. **Defer** keeps the indicated
work in Metroliza. No default, dependency or rollback switch changes. Re-run
`python -m pytest -q tests/test_plotstats_qualification.py` when changing the pin.
Compare the same inputs through the adapter and the local dashboard builder with the
primary attempt disabled. Trace counts describe the serialized output. Equal counts
alone cannot establish visual parity.

**Inventory and decision basis.** Each row names an output and the part that may move.
Unless a row cites a measured cost, its decision is **parity-based**. A missing output or
an unverified label, reference, or interaction is sufficient to defer migration. Timings
below are historical, with different fixtures. They cannot be added or attributed to a
single kind when the benchmark measured a complete export.

**Reports and Group Analysis.** The [summary dispatcher](../src/metroliza/charts/export_html_dashboard.py)
(`_build_plotly_chart_spec`) handles histogram, distribution, IQR and trend. Distribution
has two render modes. The [workbook renderer](../src/metroliza/charts/chart_renderer.py)
uses those same four families. The separate `_build_group_analysis_plotly_spec` and
[static asset loop](../src/metroliza/exporting/export_data_thread.py) select violin and histogram.

| Output | Decision and evidence |
| --- | --- |
| Summary histogram | **Go** for existing dashboard and workbook calls. The [image fixture](../tests/test_hexafe_plotstats_adapter.py) checks 1350 × 780 and figure cleanup. In [STEP3 PoC1](engineering/performance-boost-step3-audit.md), removing redundant histogram table measurements reduced the 216-group Extended run by 13%. |
| Distribution, violin | **Go** for existing workbook images. **Defer** replacing the summary dashboard builder. Two groups of three yield 20 package traces versus 14 local traces on the same 0.5–2.5 axis. The first label loses the sample count, changing from `A (n=3)` to `A`. |
| Distribution, scatter | **Go** for existing images. **Defer** dashboard replacement. All three coordinate pairs match, but two traces replace one and none of the three sample IDs survive. Preserve hover precision and IDs. |
| IQR, also called box | **Go** for existing images. **Defer** the summary dashboard switch. The same groups give 16 versus 14 traces. One package box labeled `IQR` replaces two individually named boxes with independent visibility. |
| Trend | **Go** for current calls with local axis and reference normalization. **Defer** further transfer. Three traces and all three points survive, but the point trace loses all three sample IDs. |
| Group Analysis violin | **Go** for the existing interactive attempt. **Defer** static replacement until group ticks, sample counts, median markers, annotations and [eligible image placement](../tests/test_group_analysis_writer.py) agree. |
| Group Analysis grouped histogram | **Go** for interactive output. The [geometry gate](../tests/test_histogram_visual_parity.py) checks heights, limits, group means and six overall statistic traces with their visibility. **Defer** the static path because the grouped target yields no PNG. |
| Group Analysis pairwise highlighting | **Defer**. The [worksheet writer](../src/metroliza/exporting/group_analysis_writer.py) formats adjusted p, effect and caution cells while skipping interleaved evidence rows. The square heatmaps belong to the comparison writer below. |

The four summary variants (violin, IQR, scatter and trend) each returned a 1140 × 720 PNG.
The [summary export tests](../tests/test_thread_flow_helpers.py) check PNGs, placement,
serialized HTML and assets on success and forced failure. All six successful configurations
avoid a second figure. [PoC2](engineering/performance-boost-step3-audit.md) measured the
Plotstats-first call order on top of PoC1 at 48.9/49.3 s versus 65.1/64.6 s with 864
identical PNGs. [T02](engineering/performance-boost-step3.md#rejestr-pakietów) recorded
cumulative reductions of 33.61% for Extended and 32.87% for HTML. [Per-family native
timings](roadmaps/rust_acceleration_scope.md) remain unmeasured. The separate [Group
Analysis run](engineering/performance-boost-step3.md#scenariusze-dodatkowe-poza-sumą-14)
produced 15,984 PNGs per export and about 1.23 GB of total files per version (one run
each). It does not isolate a violin or histogram speedup.

**Industrial and CSV.** The [selection](../src/metroliza/industrial/industrial_analytics_state.py)
and [manifest builder](../src/metroliza/industrial/industrial_analytics_dashboard.py)
cover four chart choices plus a group statistics table. The [analytics workbook](../src/metroliza/industrial/industrial_analytics_workbook_charts.py)
has its own image and editable chart paths. The [#1028 profile](perf_csv_pipeline_1028.json)
uses the same Plotstats pin. Its inclusive times overlap and describe costs, not savings.

| Output | Decision and evidence |
| --- | --- |
| Single histogram | **Go** for current Plotstats specs and eligible PNGs. **Defer** replacing the count-column fallback and local styling. [#1028](perf_csv_pipeline_1028.md#ranked-small-workload-diagnosis-and-scope) measured 48 histogram payloads across the workload at 10.22 s, including 10.02 s of fitting. |
| Grouped histogram | **Go** for interactive bars. **Defer** replacing editable share columns and tables. Two groups agree on shares across three bins with totals 3, 1, 2. Eight grouped artifact calls cost 5.08 s in the profile. The unavailable PNG path would repeat work without providing an image. |
| Violin (`distribution`) | **Go** for existing interactive and worksheet calls. **Defer** snapshot reuse until group color, sampling and extrema match. The [profile](perf_csv_pipeline_1028.md#ranked-small-workload-diagnosis-and-scope) measured 6.02 s for 12 distribution image renders across kinds. |
| Box (`iqr`) | **Go** for existing interactive and worksheet calls. **Defer** replacing local snapshots until outliers, group labels and [worksheet slot fit](../tests/test_industrial_analytics_workbook_charts.py) agree. No separate box timing was recorded. |
| Raw or bucketed `time_series` | **Go** for trace transport. The one-series probe preserves names and coordinates in Plotly and editable data. **Defer** moving sampling and static images because the trace request returns no PNG. |
| `time_series_raw_aggregate` | **Go** for existing overlay transport. Both raw and mean coordinates survive. **Defer** moving hybrid image layers until [time axes, markers and highlights](../tests/test_industrial_analytics_dashboard.py) agree. This request also returns no PNG. |
| Static group and population layers | **Defer**. `scatter` and `point_series` are also accepted by `_supports_static_population_layer`. Preserve group colors, density, bounds and legend toggles. These aliases do not add selectable chart families. |
| Workbook time-series scatter | **Defer**. Preserve local per-group x/y ranges, unconnected markers and selected-cohort diamonds. A trace list cannot prove those worksheet references. |
| Record count by group, column | **Defer**. The [cached Industrial export](../src/metroliza/industrial/industrial_export_service.py) references group and count cells in Industrial Summary and handles the empty result separately. |
| `groupstats` | **Defer** to Metroliza. `_render_groupstats` renders ordered omnibus and pairwise tables outside the Plotly chart list. |

**Editable Reports, comparison charts and overlays.** The [export contract](../src/metroliza/exporting/contracts.py)
permits `line` and `scatter` for [measurement series](../src/metroliza/charts/export_chart_writer.py).
The [legacy comparison writer](../src/metroliza/exporting/export_group_comparison_writer.py)
builds two charts and two conditionally formatted matrices. All decisions here are parity-based.

| Output | Decision and evidence |
| --- | --- |
| Measurement line | **Defer**. Keep the literal header cell and cache, category ranges, connected series and separate USL/LSL columns. |
| Measurement scatter | **Defer**. Keep numeric x/y references and limit endpoints. The [range tests](../tests/test_export_chart_writer.py) cover local cells and anchors. Package x/y values alone cannot verify them. |
| Ranked effects, bar | **Defer**. Two local rows yield no editable series for unsupported `ranked_effects`. Preserve absolute-effect ranking, tie order and the top-eight limit. |
| Effect vs adjusted p, scatter | **Defer**. Two pairs yield no editable series for unsupported `effect_vs_p`. Preserve metric grouping, markers and `-log10(max(adjusted p, 1e-12))`. |
| Significance heatmap | **Defer**. Preserve adjusted-p bands at 0.01 and 0.05, symmetric group ordering and blank self-comparisons. |
| Effect magnitude heatmap | **Defer**. Preserve absolute effects, effect-specific bands and legends, and [blank diagonals and conditional formats](../tests/test_export_group_comparison_sheet.py). |
| Dashboard scatter traces and line shapes | **Defer** moving annotations. Sample markers, fit curves, reference lines and statistic traces inherit their parent chart decision. Keep extent, precision, colors and legend behavior in the dashboard adapters. |
| [Visual previews](../src/metroliza/charts/dashboard_visual_options.py) | **Go** for existing histogram, violin and IQR adapter previews. **Defer** the local scatter preview until marker and group settings match. |

Before widening any route, compare numerical values, labels, axes, annotations, images
and offline dashboards for that kind with fallback available. Keep layout and publication local.

##### Qualifying the pinned package

1. Check [direct pins, Linux lock and CI sibling revisions](../tests/test_requirements_hygiene.py).
   Run `python scripts/security_audit.py --ci --sibling-root artifacts/security_siblings`
   with the pinned checkouts in CI. An offline run with `--skip-pip-audit` leaves advisory
   coverage open. Without the sibling root it also omits sibling verification and scans.
   A known advisory with no fixed release can be accepted only by an entry in
   `config/security/dependency_advisory_exceptions.json`. The entry names one package version
   and one advisory, and has an owner, a rationale and an expiry date. The audit fails again
   when the entry expires, PyPI lists a fixed release or the package version changes. Remove
   an expired entry even if its advisory no longer applies.
   The audit also looks up the exact versions in `packaging/windows-rc-constraints.txt`,
   `requirements-linux-py314.lock` and `requirements-anomaly.txt`. It does not cover Rust
   crates or libraries bundled inside wheels and Python itself, such as Qt, SQLite and OpenSSL.
2. Run the [packaging checks](../tests/test_packaging_spec_hiddenimports.py) and
   [Nuitka and PyInstaller contracts](../tests/test_packaged_pdf_parser_validation.py).
   Run the locked `native-artifacts` wheel job with the compiled histogram required.
3. On the exact candidate SHA use the owner-run [Windows candidate workflow](../.github/workflows/ci.yml)
   with `run_windows_candidate_acceptance=1`. Require the same onedir bytes at 100%, 125%
   and 150% in default mode and 100% in unavailable-native mode. Retain the source, launcher
   and package hashes, native observations and verified `main-html.zip` from each run.
   The [qualification step](../src/metroliza/app/windows_candidate_main_html.py) directly
   requires one Plotstats bar trace with three ordered shares (0.4, 0.2, 0.4, absolute
   tolerance `1e-8` per share) and decodes its
   1350 × 780 workbook PNG before the six fallback-capable exports. A missing or invalid
   target fails the main HTML step even if local fallback works. This checks package
   availability in both modes. Normal exports retain fallback. The [archive verifier](../scripts/verify_windows_candidate_main_html.py)
   independently checks the exported measurements and offline assets. The archive alone
   cannot prove which renderer produced each export.

For the `main_html` stage, the existing v1 child `failure` and host `allowlisted_failure`
fields retain one of five codes. `main_html_plotstats_dashboard` means the Plotly result
was unavailable or had the wrong backend. `main_html_plotstats_bins` means the trace count
or shares differed. `main_html_plotstats_workbook` means the image result was missing or
had the wrong backend. `main_html_plotstats_dimensions` means the size differed, and
`main_html_plotstats_png` means decoding failed. Other exceptions retain
`main_html_checks_failed`. The [receipt tests](../tests/test_plotstats_receipts.py) verify
that raw exception details stay private. The field set and the archive schema are unchanged.

### Distribution fit (`src/metroliza/native_bridges/distribution_fit_candidate_native.py`)

- `METROLIZA_DISTRIBUTION_FIT_KERNEL` controls experimental candidate fitting,
  candidate metrics, AD/KS and Monte Carlo kernels (`auto`/`native`/`python`).
- `auto` (default) and `python` use the reference implementations.
- The distribution-fit service requires native metrics, AD/KS and Monte Carlo
  symbols when called with `candidate_kernel_mode='native'`. It raises
  `RuntimeError` if those symbols are unavailable. Native mode selected only
  through the environment retains the availability fallbacks below.
- `native` requests the native candidate kernel. A missing symbol produces an explicit
  unsupported result at the bridge. The analysis service fills missing metrics
  through its existing fallback paths, including SciPy. The benchmark reports
  the requested candidate-kernel mode. Check backend diagnostics to confirm
  which native metrics and fit symbols are available.
- `_metroliza_distribution_fit_native` now exports native candidate metric kernels and native batch fit-parameter estimation.
- The low-level native fit-parameter symbol (`compute_candidate_fit_params_batch`) accepts
  `norm`, `skewnorm`, `halfnorm`, `foldnorm`, `gamma`, `weibull_min`, `lognorm`, and `johnsonsu`.
- When reference fitters are supplied, the bridge retries only unresolved native fits.
  The reference result determines both parameters and the final error flag for those
  entries, including unsupported distributions and failed fits. Raw kernel flags remain
  available from the low-level symbol.
- In native batch mode, the analysis service fits Johnson SU parameters per group with
  `scipy.stats.johnsonsu.fit` and uses the configured backend for its metrics. This preserves
  ranking parity on the default synthetic distribution benchmark. The remaining candidates
  use native batch fitting when available. [#918](https://github.com/hexafe/metroliza/issues/918)
- With native opted in, legacy batch mode uses the reference fitters for all
  candidate parameters and native batch kernels for metrics when available.
- Backend diagnostics expose both `metrics_available` and `fit_available` for the distribution-fit candidate bridge.
- In native mode, the separate AD/KS and Monte Carlo wrappers return control to
  the reference implementation if the corresponding native symbol is unavailable.

### Group stats coercion (`src/metroliza/native_bridges/group_stats_native.py`)

- Backend selection is controlled by `METROLIZA_GROUP_STATS_BACKEND` (`auto`/`native`/`python`).
- This path is experimental. `auto` (default) uses Python coercion.
- `native`: the coercion bridge raises if native coercion is unavailable. The
  group preprocessor catches helper failures and retries with Python coercion.
  [Group preprocessing](../src/metroliza/analytics/group_stats_tests.py)
- `python`: forces Python coercion and bypasses native dispatch.
- For sequences and NumPy object arrays, both paths use Python's `float(value)` once per
  element. This covers `bytes` such as `b'2.5'` and Python's text syntax, including accepted
  whitespace, digit separators and non-ASCII decimal digits. A `TypeError` or `ValueError`
  keeps the element's position as `NaN`. Other errors, such as the `OverflowError` for
  `10**400`, propagate. The native implementation reads exact Python floats directly.
- The bridge flattens NumPy arrays in row-major order. Non-object arrays use NumPy's
  existing array-level `float64` cast, so a failed cast can reject the array as a whole.
  Coercion returns a contiguous one-dimensional `float64` vector on success. The native
  path keeps its direct copy for one-dimensional `float64` arrays.

Check the actual backend at the caller boundary when recording native benchmark
or package evidence. The requested mode can resolve to Python through the
routing and fallback contracts above.

## PyInstaller inclusion rules and smoke checks

`packaging/metroliza_onefile.spec` and `packaging/metroliza_onedir.spec` share
the same collection rules through `packaging/pyinstaller_common.py`. They include:

- `hiddenimports=['_metroliza_cmm_native', '_metroliza_chart_native', '_metroliza_group_stats_native', '_metroliza_comparison_stats_native', '_metroliza_distribution_fit_native']`
- Windows Python runtime DLL collection (`libffi`, `python3*.dll`, `vcruntime`, `msvcp`) so onefile startup does not depend on a fragile ambient interpreter layout
- PyMuPDF/`fitz` data files, native libraries, and discovered submodules so packaged PDF parsing survives frozen builds
- RapidOCR, ONNX Runtime, OpenCV, NumPy, OCR adapter modules, and vendored
  `src/metroliza/resources/ocr_models/rapidocr/*.onnx` model assets so packaged header OCR does not
  depend on runtime downloads
- root `THIRD_PARTY_NOTICES.md` plus OCR package distribution metadata where available,
  so release artifacts retain the RapidOCR/ONNX/OpenCV/NumPy license and attribution
  notice set
- the vendored dashboard runtime asset at `src/metroliza/resources/html_dashboard_assets/plotly-2.27.0.min.js` so HTML sidecars can copy a local Plotly bundle into the export folder

Distribution audit status:

- `pyinstaller packaging/metroliza_onefile.spec` produces the single-file
  convenience artifact.
- `pyinstaller packaging/metroliza_onedir.spec` produces the faster-starting
  folder artifact under `dist/metroliza_P_<version>_onedir/`.
- direct PyInstaller onefile output is `metroliza_P_<version>.exe`; this is distinct from the
  public native-launcher and optional supervised portable envelope names below.
- Windows onefile builds include a PyInstaller bootloader splash image at
  `packaging/metroliza_bootloader_splash.png`. This splash is shown while the
  onefile bootloader extracts the bundle, before Python and the Qt splash can
  start. The app updates it through `pyi_splash` and closes it once the Qt
  startup splash or smoke path has taken over.
- the root `build_windows_exe.ps1` wrapper supports
  `-Mode onefile|onedir|both` and defaults to `both` for RC testing.
- PyInstaller builds embed `metroliza/app/build_provenance.json` with the full Git SHA,
  dirty state, UTC build time, release label, packager, and Python version. Startup logs
  include that identity together with the PID, executable path, runtime mode, and effective
  parser strict-matching setting.
- The supported build wrappers validate exact release-derived artifact paths and write
  `<artifact>.provenance.json` sidecars containing the binary SHA-256 and size. They do not
  discover or bless arbitrary older executables left in `dist/`.
- The spec explicitly preserves the known fragile runtime pieces for this app: optional native parser module, PyMuPDF backends, and Windows CPython runtime DLLs.
- The root `build_windows_exe.ps1` wrapper installs `requirements-build.txt`, then
  `requirements-ocr.txt`, and runs the packaged-dependency validator with
  `--require-header-ocr` before building, so missing build dependencies, RapidOCR
  dependencies, or model files fail before a broken EXE is produced.
- User builds (default, `METROLIZA_BUILD_FLAVOR` unset or `user`) exclude payload the
  product does not use: OpenVINO, `cv2/opencv_videoio_ffmpeg*.dll`, `cv2/data/*`,
  RapidOCR's bundled `rapidocr/models/*`, and `opengl32sw.dll`. Header OCR uses the
  ONNX Runtime models vendored under `src/metroliza/resources/ocr_models/rapidocr`.
  The backend passes that directory as `Global.model_root_dir`: RapidOCR 3.8.1 otherwise
  requires its own `rapidocr/models/` directory to exist even when every model path is
  explicit, and the packaged recognizer reads its character list from the vendored model's
  embedded metadata. The rules live in `packaging/pyinstaller_common.py`
  (`filter_payload_toc`) and are mirrored in `packaging/build_nuitka.ps1`. Set
  `METROLIZA_BUILD_FLAVOR=benchmark` (and install `requirements-ocr-benchmark.txt`) only
  for a dev/benchmark build that keeps OpenVINO and the unfiltered payload.
- In the supervised Windows onedir the filter is applied to both the application analysis
  and the Qt-free `metroliza_ocr_worker.exe` analysis before the single `COLLECT`, and
  OpenVINO is excluded from both analyses (and from the worker's hidden imports) unless the
  flavor is `benchmark`. `supervision_manifest.json` is written from the collected
  directory afterwards, so it only hashes files that were actually packaged. The portable
  onefile spec embeds that finished onedir unchanged and must not filter it again.
- Commercial or external distributions must keep `THIRD_PARTY_NOTICES.md` with the
  packaged artifact and retain the bundled package license/metadata files where the
  packager preserves them.
- Exported HTML dashboards no longer rely on internet access: the packaged app copies the bundled Plotly runtime into the dashboard asset folder next to the PNG snapshots.
- Confidence is still release-evidence based rather than absolute: the generated artifact must be smoke-launched on a clean target environment before calling it ready for non-technical users.

Smoke checks after build:

```bash
pyinstaller packaging/metroliza_onefile.spec
pyinstaller packaging/metroliza_onedir.spec
# smoke import from generated app environment
python -c "import metroliza.native_bridges.cmm_native_parser as p; print(p.native_backend_available())"
```

If hidden import resolution fails on a platform, release may proceed only if pure-Python mode is validated.

If packaged Windows executables fail at startup with `ImportError: DLL load failed while importing _ctypes`, verify all of the following before release:

- build with current tooling from `requirements-build.txt` (newer PyInstaller + hooks),
- the build interpreter is a full CPython install (not embeddable/minimal),
- Python runtime DLLs under `<python>/DLLs` (including `libffi*.dll`) are bundled into the executable.

If a source venv or packaged artifact fails with `ImportError: DLL load failed while importing QtCore`, first validate the Windows runtime venv:

```powershell
.\setup_windows_runtime.ps1 -Clean -InstallVcRedist
.\.venv\Scripts\python.exe scripts\validate_qt_runtime.py --compact
```

`-InstallVcRedist` automatically installs the approved Microsoft VC++ v14 x64
package `14.44.35211.0`. The script pins the direct HTTPS URL at
`download.visualstudio.microsoft.com` and the package's SHA-256 digest. When
updating the pin, resolve Microsoft's `https://aka.ms/vs/17/release/vc_redist.x64.exe`
over HTTPS, verify the new version and Windows Authenticode publisher, and update
the direct URL and digest together. The automatic download declines redirects and
starts the installer only after checking both the digest and a valid signature
for `Microsoft Corporation`. Approve the administrator prompt if Windows
displays it. Setup accepts exit codes `0` and `3010` and removes its unique
temporary copy after success or failure. If verification or elevation fails,
install the x64 package using the [Microsoft VC++ downloads page](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)
and rerun setup.

The Qt validator reports the installed `PyQt6`, `PyQt6-Qt6`, `PyQt6-sip`, Qt
library paths, and VC++ Redistributable registry status. Do not release a Windows
artifact from an environment where the PyQt wrapper and bundled Qt payload are
from different Qt major/minor lines.

Native launcher (single EXE with a persistent runtime cache):

`packaging/launcher` is a Rust launcher that replaces per-launch onefile extraction. For supervised
builds, `build_windows_portable_exe.ps1` builds the onedir and the distinct
`Metroliza-<version>-windows-x64-portable.exe` envelope. `build_windows_launcher_exe.ps1 -Supervised`
packs **the same onedir** (entry `metroliza.exe`, after the exact-head provenance and package
identity checks) into `dist/Metroliza-<version>-windows-x64.exe` with
`cargo build --release --locked` and an LZ4 payload. The public ZIP uses the same stem with `.zip`. On first start the payload is
unpacked once to `%LOCALAPPDATA%\Metroliza\runtime\<version>-<contenthash12>_<sha8>\`; the
cache key therefore contains the release label, the onedir content hash and the commit. Later
starts only check the cache and run the entry EXE recorded in the payload manifest.

Self-repair: the launcher starts the supervisor with `METROLIZA_RUNTIME_REPAIR_AVAILABLE=1`. When
the supervisor finds the package identity invalid it shows no notice and exits with code 75; the
launcher then re-extracts the runtime and starts the supervisor once more without the variable and
returns that run's exit code, so a second failure shows the user the precise notice and there is no
loop. Other exit codes pass through unchanged. (The supervisor side is specified in #1111.)

Optional Authenticode signing runs on the final EXE when `METROLIZA_SIGNING_*` variables are
configured (see the script); without them the step is skipped. Format, cache states, the repair
contract and security notes are in `packaging/launcher/README.md`. The launcher is a standalone Rust
binary, not a Python extension: it has no Python fallback, and the PyInstaller portable envelope
and onedir remain available as the fallback deliveries. To compare the deliveries on Windows, run
the `windows-startup-benchmark` job (`scripts/measure_windows_startup_routes.py`): the same startup
smoke through the envelope, the launcher cold, its one-time verification, and the launcher warm, with median wall time and
time to the first main-window paint.

PyInstaller onefile remains the closest turnkey single-file distribution for
non-technical users because it bundles the Python runtime into one artifact.
The older `packaging/metroliza_onefile.spec` starts the application directly and
does not provide the supervised incident history of the Windows onedir. For a
single user-facing EXE **with** that history, run
`build_windows_portable_exe.ps1`: it builds the current supervised onedir and
then embeds the complete onedir inside a versioned, windowed outer EXE. On each
launch the bootloader shows the splash while PyInstaller extracts the payload
to its temporary directory. The outer process verifies the child manifest and
launcher provenance, closes the splash, starts the existing supervisor, and
stays alive until the supervisor exits. This preserves the private incident
store under the user's application state. It does not reuse an installed cache,
so startup and temporary disk use can be higher than onedir. The portable build
stages the versioned EXE, its provenance and its notice bundle together.
It uses the accepted Windows runtime constraints and compares the frozen onedir
and its build environment against the committed inventory before creating the
envelope. A mismatched Python or Rust package stops the build and leaves an
inventory receipt for review.
The notice supplement verifies the exact Tcl/Tk DLLs shipped by CPython 3.11.9
on Windows x64 and includes their license terms. Full release inventory and
licensing review are separate gates.

Run `scripts/qualify_windows_portable_onefile.py` against the exact Windows
EXE. The splash receipt checks desktop artwork and visibility through extraction
and records the interval before Qt becomes visible. That interval is a
measurement without a release threshold. The separate native launcher verifies
the declared payload against the onedir manifest at packaging time and checks
each decompressed byte stream during its cold-start smoke. Retain exact binary
hashes with the resulting receipts.
For startup-sensitive Windows testing, prefer the onedir artifact: it avoids
bootloader extraction of the full scientific/OCR payload on every cold launch
and gives Windows Defender a more stable file set to cache. Treat both outputs
as contingent on packaged-artifact smoke runs and at least one clean-machine
launch check.

The onefile bootloader splash improves perceived responsiveness but does not
make extraction itself faster. To reduce actual startup time, compare onefile
against onedir, review the packaged payload size, and run targeted Windows
startup benchmarks before changing compression or bundled OCR/runtime assets.

Startup profiling:

```powershell
.\build_windows_exe.ps1 -Mode both
.\scripts\measure_windows_startup.ps1 `
  -ArtifactPath .\dist\metroliza_P_<version>.exe,.\dist\metroliza_P_<version>_onedir\metroliza.exe `
  -Iterations 3 `
  -WarmupRuns 1
```

The benchmark helper launches each artifact with `METROLIZA_STARTUP_PROFILE=1`
and `METROLIZA_STARTUP_UI_SMOKE=1`, writes JSONL timing profiles, and exits after
the first Qt event-loop tick. Python-side events start at `process_entry`; they
cannot include PyInstaller/Nuitka bootloader extraction time, so compare the
helper's wall-clock time against the first profile event to understand onefile
extraction and antivirus overhead.

Startup profile events also carry a wall-clock `epoch_ms`. `scripts/measure_windows_startup_routes.py`
uses it to time the shipped deliveries from process creation to the first main-window paint,
bootloader, extraction, launcher and supervisor included:

```powershell
.\build_windows_portable_exe.ps1
.\build_windows_launcher_exe.ps1 -Supervised
.\.venv-build\Scripts\python.exe scripts\measure_windows_startup_routes.py `
  --portable .\dist\Metroliza-<version>-windows-x64-portable.exe `
  --launcher .\dist\Metroliza-<version>-windows-x64.exe --runs 3
```

It runs the same `METROLIZA_STARTUP_UI_SMOKE=1` smoke through the portable envelope, the launcher
with an empty cache (a fresh `METROLIZA_RUNTIME_ROOT` per run), its second-launch verification,
and the launcher on a completed warm cache, and
writes `startup-benchmark.json` and `startup-benchmark.md`. The CI job
`windows-startup-benchmark` (`run_windows_startup_benchmark=1`) does exactly this.

For local diagnosis, run `python scripts/summarize_startup_profile.py
<profile.jsonl>` on a captured profile. The summary reports first feedback,
first main-window show, first event-loop tick, and post-paint feature warmup
module timings. The visual startup splash defaults to `METROLIZA_STARTUP_SPLASH=auto`
for normal GUI launches, stays visible until feature warmup finishes, and remains
disabled for offscreen UI smoke unless forced.


## Nuitka inclusion rules and smoke checks

`packaging/build_nuitka.ps1` now conditionally includes the native parser module when available in the build environment, auto-generates output naming from release metadata, and selects a healthy compiler strategy before invoking Nuitka:

- default output filename is `Metroliza-<version>-windows-x64-nuitka.exe` from canonical release metadata; no date-derived fallback
- still supports explicit override with `-OutputName`
- supports `-Mode onefile|standalone`; legacy `-FastDev` maps to
  `-Mode standalone`
- supports `-CompilerStrategy auto|gcc|clang` plus opt-in `-AutoInstallCompiler`
  / `-OpenInstallHelp`
- intentionally avoids MSVC/Visual Studio Build Tools, prefers MinGW-w64 GCC on
  Windows, and uses Clang as the non-MSVC fallback
- prints candidate diagnostics, selected compiler, selection reason, and whether an auto-install attempt ran before the build starts
- can try an opt-in compiler install flow (`winget` on Windows, conventional package-manager flows on Linux/macOS when available), otherwise prints exact install guidance
- auto-adds `--include-module=_metroliza_cmm_native` only when `_metroliza_cmm_native` is importable
- auto-adds `--include-module=_metroliza_chart_native` only when `_metroliza_chart_native` is importable
- auto-adds `--include-module=_metroliza_group_stats_native` only when `_metroliza_group_stats_native` is importable
- auto-adds `--include-module=_metroliza_comparison_stats_native` only when `_metroliza_comparison_stats_native` is importable
- auto-adds `--include-module=_metroliza_distribution_fit_native` only when `_metroliza_distribution_fit_native` is importable
- always includes the full `modules` package (`--include-package=modules`) so dynamic/compat imports are present in the executable
- explicitly includes `metroliza.parsing.cmm_report_parser`, the header OCR adapter modules,
  `metroliza.parsing.report_parser_factory`, and `metroliza.parsing.pdf_backend` because the parser/plugin
  refactor introduced dynamic paths that packagers may otherwise under-detect
- requires RapidOCR/ONNX/OpenCV/NumPy and the three vendored RapidOCR ONNX files by
  default; `-AllowMissingHeaderOcrBuild` exists only for unsafe local diagnostics and is
  not acceptable for release artifacts
- includes RapidOCR, ONNX Runtime, OpenCV, NumPy package data and the vendored OCR model
  files in the Nuitka data set
- includes RapidOCR, ONNX Runtime, OpenCV, and NumPy distribution metadata where
  available, and bundles the root `THIRD_PARTY_NOTICES.md` notice file as release data
- explicitly includes the vendored Plotly runtime as a data file so exported HTML dashboards can stay offline-capable in frozen builds
- requires PyMuPDF to be importable in the build environment and fails closed by default when it is not available
- always includes `pymupdf` / `fitz` package contents plus explicit PyMuPDF runtime submodules (`pymupdf._mupdf`, `pymupdf._extra`, `pymupdf.extra`, `pymupdf.mupdf`, table/utils helpers) so onefile builds do not silently omit parser internals
- validates the generated Nuitka report for PyMuPDF runtime modules and header OCR
  modules/model data plus `THIRD_PARTY_NOTICES.md` so packaged PDF parsing, OCR, or the
  OCR notice file cannot silently drop out of the artifact
- defaults to pure-Python fallback packaging when native module is absent
- supports `-EnableConsole` for troubleshooting startup failures by showing a Windows console with traceback
- supports `-RequireNative` to fail fast if native module is missing
- disables OAuth credential bundling by default; credentials are included only
  when an explicitly approved build passes both `-BundleCredentials` and
  `-CredentialsPath <path>`
- always applies `--noinclude-data-files` guards for `token.json` path variants so OAuth tokens are not bundled

Smoke checks after build:

```powershell
./packaging/build_nuitka.ps1 -Mode standalone
./packaging/build_nuitka.ps1 -FastDev
# strict mode: require native parser to be present in the build env
./packaging/build_nuitka.ps1 -RequireNative
# troubleshooting mode: show console and traceback if startup fails
./packaging/build_nuitka.ps1 -EnableConsole
# explicitly approved sandbox credential bundle, never the normal release default
./packaging/build_nuitka.ps1 -BundleCredentials -CredentialsPath .\sandbox.credentials.json
# compiler auto-detect (default)
./packaging/build_nuitka.ps1 -CompilerStrategy auto
# force GCC on Windows and open install guidance if missing
./packaging/build_nuitka.ps1 -CompilerStrategy gcc -OpenInstallHelp
# opt-in attempt to install the preferred compiler if none is healthy
./packaging/build_nuitka.ps1 -AutoInstallCompiler
# unsafe diagnostics-only override; never acceptable for release artifacts
./packaging/build_nuitka.ps1 -AllowBrokenPdfParserBuild
# unsafe diagnostics-only override; never acceptable for release artifacts
./packaging/build_nuitka.ps1 -AllowMissingHeaderOcrBuild
```

If the extension is missing in the executable, parser code must still run in pure-Python mode. PDF parsing remains required for packaged builds, so `packaging/build_nuitka.ps1` fails fast when PyMuPDF is unavailable and validates the build report for the packaged backends. On Windows, the script auto-detects compiler health, prefers MinGW-w64 GCC, and uses Clang as the non-MSVC fallback. If no healthy compiler is available, it either attempts an opt-in install flow or prints actionable guidance for MSYS2/MinGW-w64 or LLVM/Clang.

Each invocation creates a new directory under `build/nuitka/`. Automation can pass `-OutputDirectory` with a path that does not exist yet. Use the `Build output path` printed on success. Onefile puts the executable under `output/` and accepts a relative subdirectory in `-OutputName`. Standalone (`-Mode standalone` or `-FastDev`) requires a bare filename and puts the executable under `output/<entry>.dist/`. The report is `nuitka-build-report.xml` in the attempt directory. The script checks the reported mode, completion, executable path and size before staging sidecars. The `.provenance.json` beside the executable records the executable and report hashes. Failed attempts are cleaned up when the script can exit normally. If the process is killed, use a fresh path for the next build.

Nuitka release mode is also configured as onefile (`--onefile` by default,
`--standalone` for `-Mode standalone` or `-FastDev`). However, it is not yet a
guaranteed zero-touch Windows distribution path because target machines may
still need the Microsoft Visual C++ Redistributable installed. For
non-technical-user releases, treat that prerequisite as a deployment risk unless
your installer/bootstrapper handles it.

## Required CI checks for native artifacts

The native-artifacts CI job runs [the pinned Rust checks](ci-policy.md#run-the-native-rust-checks-locally)
for tracked Cargo manifests, including the launcher, before it builds wheels.
The job checks formatting, runs Clippy and runs locked Rust tests.

The job then validates all of the following:

1. wheel build succeeds for all native crate manifests,
2. wheel install succeeds for all built wheel artifacts,
3. each module imports and runs at least one minimal smoke function:
   - `metroliza.native_bridges.cmm_native_parser` (`parse_blocks_with_backend`)
   - `metroliza.native_bridges.group_stats_native` (`coerce_sequence_to_float64`)
   - `metroliza.native_bridges.comparison_stats_native` (`bootstrap_percentile_ci_native`, `pairwise_stats_native`)
   - `metroliza.native_bridges.distribution_fit_native` (`compute_ad_ks_statistics_native`, `estimate_ad_pvalue_monte_carlo_native`)
   - `metroliza.charts.chart_renderer` (native histogram renderer path via `build_chart_renderer`)
4. fallback behavior is explicitly smoke-validated for intentionally absent extensions (mocked-unavailable symbols):
   - CMM parser path continues in Python when not forced to native,
   - comparison/distribution wrappers return `None` when their Python fallback applies,
   - group-stats coercion returns Python-coerced `float64`/`NaN` output.
5. native chart planner parity smoke passes against the checked-in chart fixtures:
   - live planner builders match `tests/fixtures/chart_parity/*/planner_spec.json`,
   - native chart rendering stays within the configured image-diff thresholds against the checked-in matplotlib references,
   - the compiled-wheel smoke covers histogram, distribution scatter, distribution violin, IQR, and trend dispatch,
   - the export runtime fast-path contract is smoke-validated for the extended summary-sheet chart path.
6. parser parity tests pass when native backend is available.
