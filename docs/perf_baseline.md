# Performance Baseline (Canonical Scenarios)

This document defines canonical benchmark scenarios and pass/fail policy for CI performance trend monitoring.

## Policy Summary

- **Warmup:** run each benchmark script once and discard results.
- **Measured runs:** run each benchmark script **3** times after warmup.
- **Statistic used for regression gate:** median wall time (`wall_time_s`) per scenario across measured runs.
- **Regression threshold:** flag a scenario if median wall time regresses beyond the percentage threshold vs `docs/perf_baseline_snapshot.json` and beyond the configured absolute slowdown floor.
- **Current CI status:** the shared benchmark trend job and its trend-comparison
  step are intentionally **non-blocking** (`continue-on-error: true`) during
  rollout so advisory benchmark drift does not publish a red PR check.
- **Shared benchmark noise floor:** the non-blocking shared benchmark job uses a `12%` median-regression threshold plus a `0.100s` absolute slowdown floor. This keeps sub-100 ms hosted-runner jitter from producing red advisory jobs while preserving the trend report values for review.
- **Export stage metrics:** the shared non-blocking benchmark job also records
  canonical export stage medians in `stage_metric_results`. These stage medians
  are advisory diagnostics only; they do not add failure conditions beyond the
  existing scenario wall-time trend comparison.
- **Startup profile diagnostics:** startup JSONL files can be summarized with
  `python scripts/summarize_startup_profile.py <profile.jsonl>` to report first
  feedback, first main-window show, event-loop tick, and post-paint feature
  warmup spans.

## Performance claims

Use the **Performance evidence** section of the [PR template](../.github/pull_request_template.md)
for each performance claim. The author supplies the measurements and the coordinator checks the
[published body](project/development_workflow.md#pr-template-publication). Use **No performance claim**
for correctness changes, instrumentation alone or inconclusive results. Keep adverse observations
in the validation evidence.

1. Define the workflow, timer start and stop, units, material improvement threshold and memory
   budget before measuring. Identify the synthetic or approved sanitized fixture, digest or seed,
   actual cardinalities, requested outputs and confidentiality status.
2. Record both commits, actual implementations and backend use, wheel or binary hashes if applicable,
   hardware, host load and power profile, OS, Python and Rust versions, dependency pins and build
   mode. Mark inapplicable fields explicitly. Include the exact command, cache state, warmup,
   repetitions, trial order, raw samples and exclusions with reasons.
3. Check equal work and outputs, ordering, missing or excluded values, tolerances, errors,
   cancellation and fallback where applicable. A mismatch disqualifies the comparison. Keep
   diagnostics separate from uninstrumented trials. Record medians, candidate minus baseline
   in time and percent, and peak memory with units and measurement method for both arms.
4. For native claims, separate the kernel, input/output conversion and full Python call from the
   end-to-end workflow. Identify any unmeasured stages. Only claim a workflow gain from comparable
   complete runs. Report the decision against the declared threshold and any limitations. An
   uncontrolled host or missing parity evidence leaves the gain unverified.

Existing examples include the [pre-change CSV through XLSX and offline HTML measurements](perf_csv_pipeline_1028.md#candidate-bc-measurements)
and their [samples and parity records](perf_csv_pipeline_1028.json), and the CMM conversion study
below. These describe their recorded sources and conditions. Establish a fresh comparable baseline
before optimizing a different source or workload.

## Canonical Scenarios

## 1) CMM parse path (`scripts/benchmark_paths.py`)

- Scenario key: `pdf_parse_path`
- Purpose: end-to-end report discovery + parse loop path.
- Fixture sizes:
  - `--pdf-count 20`
- Bench config (shared run):
  - `--report-count 40`
  - `--headers-per-report 6`
  - `--csv-rows 300`
  - `--csv-columns 4`
  - `--fit-group-count 12`
  - `--fit-sample-size 90`
  - `--fit-monte-carlo-samples 40`
  - `--group-preprocess-groups 10`
  - `--group-preprocess-values 1500`
  - `--cmm-bench-report-count 120`
  - `--cmm-bench-measurements-per-report 120`
- Expected telemetry in output:
  - `parse_python_backend_rate`, `parse_native_backend_rate`
  - `persistence_python_backend_rate`, `persistence_native_backend_rate`

### CMM existing-fingerprint SQLite state probe

- Scenario key: `cmm_fingerprint_sqlite_state_probe`
- Purpose: measure existing-report fingerprint loading against indexed
  `report_parse_state` columns instead of scanning `report_metadata.metadata_json`
  with `LIKE` predicates.
- Expected telemetry in output:
  - `complete_fingerprints`, `complete_expected_fingerprints`
  - `light_fingerprints`, `light_expected_fingerprints`
  - `complete_fingerprint_query_plan_*`, `light_fingerprint_query_plan_*`

### CMM native parser guardrail baselines

For CI quality-gate enforcement on `cmm_parser_backend_compare`:

- When the Rust extension is available, the ordered parser blocks for the same
  generated lines must compare equal under Python `==`. For example, numeric
  `0` and `0.0` compare equal. This check runs directly after native parsing,
  outside the timer and before native normalization or storage. The separate
  [fixture-level parity tests](../tests/test_cmm_parser_parity.py) cover exact
  serialized parser output and inputs beyond this generator.
- `--cmm-native-min-speedup-ratio 1.00`
- `--cmm-native-min-usage-rate 0.95`
- trend median regression threshold: `12%` for the dedicated `cmm-parser-perf-gate` CI job
- trend absolute regression floor: `0.050s` for the dedicated `cmm-parser-perf-gate` CI job

These values are pinned in CI and should only change with a dedicated baseline-governance PR that includes fresh trend evidence and explicit threshold-change justification.

### CMM parser conversion and kernel time

On 2026-12-01, the `cmm_parser_backend_compare` generator supplied two synthetic
workloads of 120 reports, with 12 or 120 measurement lines per report before
the additional true-position lines. Three independent processes each ran two
warm-up pairs and seven measured pairs, alternating the order of the normal and
profiled calls. The host used an Intel Xeon W-10855M, Linux x86_64, CPython 3.11.16,
Rust 1.95.0 and maturin 1.15.0. The profiling wheel used a locked release build
starting from `dev@21392dad1946f168f1aa8fcb44bd60b8b1dea907`. The uninstrumented
CMM Rust source blob is `bdf9eeadfd50f8d2d58eb708a72b087a358952c4`.

The scratch wheel added a profiling entry point around input string extraction,
`parse_raw_lines_to_blocks_native`, and Python output conversion in the
[CMM parser](../src/metroliza/native/cmm_parser/src/lib.rs). The existing
`parse_blocks` entry point supplied the normal call time from the same wheel.
Each workload first verified ordered block equality under Python `==` for the
Python parser and both native entry points. Both native entry points raised
`TypeError` for a non-string input item.

| Parsed rows | Normal native call median | Instrumented native call median | Rust kernel median | Input conversion median | Output conversion median | Conversion share median |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,560 | 8.04 ms | 8.16 ms | 6.11 ms | 0.17 ms | 1.32 ms | 17.3% |
| 15,600 | 94.59 ms | 88.16 ms | 67.24 ms | 2.05 ms | 14.88 ms | 19.0% |

The medians pool 21 measurements per workload from three processes with seven
measured pairs each. In each trial, the conversion share divides combined input
and output conversion time by the wall time of the instrumented native entry
point as called from Python. The share column is the median of those ratios.
The independently calculated time medians need not reproduce that ratio.
Conversion took about 17–19% of the instrumented native call at these scales.
The instrumented and normal call times varied between trials. The unmeasured
remainder includes interpreter calls, result allocation outside the measured
stages, Rust cleanup and profiling overhead. Each process peaked below 74 MiB.

The comparison isolates raw-line parsing. PDF extraction, SQLite persistence
and report publication have separate benchmarks. The local profiling bundle
for [#918](https://github.com/hexafe/metroliza/issues/918) records the source diff,
runner, fixture digests, exact toolchain and individual trials. The profiling
patch SHA-256 is `355cd52ca8fa38ec6b07a4415b7624e8b2c3c826a2cc8f0a02d169a19061542c`
and the wheel SHA-256 is `545ea4393c7e41afc2184cf664de79b687cfef8588f9a0db4543bf5ef640eb1f`.

### Native call stage measurements

Run the [Linux profiler](../scripts/benchmark_native_crossing.py) from the worktree
with the project Python environment and cached locked Cargo dependencies. Use a
new output path for each run. The script builds all five crates in a temporary
directory, without installing wheels or exposing profiling functions in shipped code.

```bash
PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg \
  OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  python scripts/benchmark_native_crossing.py --output crossing.json
```

**Decision rule.** This is a diagnostic under contention. Investigate boundary
cost when the median input plus output share exceeds 10% at both scales.
Reject a run on parity failure. Treat a combined peak above 512 MiB as a signal
to investigate memory before using this workload. No rollout or workflow speed
claim follows from the instrumented measurements.

**Inputs.** All fixtures are synthetic and contain no customer data. For each
trial the profiler sums calls over the following work, with generation and
reference checks outside the timers.

| Entry point | Small and large trials | What the stage clocks cover |
| --- | --- | --- |
| CMM `parse_blocks` | 120 reports with 12 or 120 X rows each plus one TP per 12 X rows, totaling 1,560 or 15,600 rows | Extract strings, parse blocks, construct Python lists with typed fields. |
| Comparison `bootstrap_percentile_ci` | Three Cohen's d intervals, each with two groups of 40 or 160, 600 draws at 95%, bootstrap seed 42 | Extract and copy contiguous arrays, compute percentiles including NumPy RNG calls, convert the endpoint pair. |
| Group `coerce_sequence_to_float64` | Ten mixed groups of 1,500 or 15,000 values with decimal strings, missing and invalid entries | Extract the sequence handle and check the array fast path, run the scalar loop, transfer the vector to NumPy. Per-element Python iteration and `float()` conversions are the kernel itself. |
| Distribution `compute_candidate_fit_params_batch` | Five batches of 6 or 240 normal fits, 120 values per fit, free location | Extract names, array views and flags, validate and fit, convert nested parameters and flags. |
| Chart `render_histogram_png` | One 960 × 540 histogram of 160 or 15,000 values, 20 bins | Borrow the payload and look up the compositor, call the Python renderer including PNG encoding, return the existing bytes handle. There is no separate Rust drawing kernel. |

CMM uses consecutive report IDs. Other inputs use the comparison or mixed-group
generators or normal samples (mean 10, SD 0.8), with seed 2026 plus zero-based
call index. Every measured and warmup call must match the Python reference.
CMM compares ordered serialized fields, groups compare float64 values including
NaNs, and charts compare PNG bytes. Fits and bootstrap endpoints use relative
tolerance `1e-10` and absolute tolerance `1e-12`, with exact fit flags. The
[compiled error tests](../tests/test_918_native_contracts.py) exercise invalid
inputs separately. These synchronous entry points have no cancellation protocol.

**Method.** The baseline is the ordinary export. The diagnostic export in the
same locked release binary measures the three stages with Rust `Instant`.
Python `perf_counter_ns` surrounds each complete extension call, including
dispatch and return. The diagnostic wrapper extracts the arguments inside the
timer and returns three extra counts. Wall time also includes untimed cleanup
and interpreter work. Stage sums need not equal either wall time. A single
warm process alternates call order, discards two warmup pairs per size and
retains seven pairs without exclusions. The share is the median of each pair's
(input + output) / diagnostic wall ratio. The independent wall medians and
their difference are sensitive to host scheduling. Peak RSS is the running
Linux `ru_maxrss` for both arms together including fixtures and references,
excluding the compiler. Separate arm memory deltas are unavailable.

**2026-12-15 results.** Both exports used the same working tree on
`d5e8c6f38c60fcf67b1d9f6ab15d710188220108` with the uncommitted #918
changes, including the updated CMM field conversion. The [raw receipt](perf_native_crossing_918.json)
records source, fixture, instrumented library and binary SHA-256 values, per-case
host observations, and individual nanosecond samples. The command above ran
with the project virtual environment and a fresh Cargo target using cached
dependencies. All ten workloads passed on both exports for all seven measured
pairs and both warmups. No timing from the earlier CMM build enters this table.

The shared host ran Linux 7.3.6-11-omarchy x86_64 on an Intel Xeon W-10855M
(12 logical CPUs), CPython 3.11.16, NumPy 2.4.6, SciPy 1.17.1, Pillow 13.0.0,
Rust and Cargo 1.98.0. Other agents were active during this task. Load eased
before timing. From 16:01:01 to 16:01:04 UTC, `/proc/loadavg` changed from
`3.47 10.49 20.19 2/4489 2299` to `3.44 10.37 20.10 1/4512 2299`.
The ACPI platform profile was `performance` throughout. Combined peak RSS
reached 139,556 KiB (136.3 MiB), below the diagnostic limit.

Medians are microseconds per trial. Each label gives calls × size, using
the sizes defined above. The difference column compares the profiled and
ordinary wall medians for the same work.

| Work per trial | Input µs | Kernel µs | Output µs | Normal µs | Profiled µs | Profiled − normal µs (%) | Conversion share |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CMM 120 × 12 | 61.615 | 1,712.955 | 195.792 | 2,095.269 | 2,100.602 | +5.333 (+0.3%) | 12.152% |
| CMM 120 × 120 | 639.681 | 18,328.814 | 2,448.222 | 22,263.495 | 22,467.745 | +204.250 (+0.9%) | 13.763% |
| Bootstrap 3 × 40 | 5.817 | 935.375 | 0.488 | 944.870 | 946.093 | +1.223 (+0.1%) | 0.659% |
| Bootstrap 3 × 160 | 7.377 | 3,013.270 | 0.550 | 3,003.265 | 3,027.546 | +24.281 (+0.8%) | 0.255% |
| Coercion 10 × 1,500 | 1.849 | 678.564 | 3.404 | 690.273 | 690.956 | +0.683 (+0.1%) | 0.757% |
| Coercion 10 × 15,000 | 3.129 | 6,814.256 | 5.239 | 6,876.886 | 6,835.145 | -41.741 (-0.6%) | 0.122% |
| Distribution fit 5 × 6 | 10.292 | 14.502 | 2.677 | 30.621 | 30.910 | +0.289 (+0.9%) | 41.818% |
| Distribution fit 5 × 240 | 527.802 | 592.678 | 71.143 | 1,283.604 | 1,200.019 | -83.585 (-6.5%) | 49.844% |
| Histogram 1 × 160 | 7.521 | 31,453.942 | 0.019 | 31,550.167 | 31,465.147 | -85.020 (-0.3%) | 0.024% |
| Histogram 1 × 15,000 | 7.507 | 32,416.140 | 0.018 | 32,844.790 | 32,428.052 | -416.738 (-1.3%) | 0.023% |

Only CMM and batch fitting crossed the 10% threshold at both scales.
Investigate CMM output construction and fit argument extraction first.
Group conversion happens mostly inside the mixed-value loop. The histogram
output stage only transfers a reference and its tens of nanoseconds are near
timer overhead. Prefer the within-pair shares on this shared machine. The
large fit's negative wall difference illustrates why subtracting two medians
cannot isolate conversion. These measurements exclude the outer Python service,
file I/O, persistence and publication. They do not establish an application
speedup or change default backends.

### Full Reports journey baseline

The [synthetic Reports acceptance test](../tests/test_1089_acceptance_analytics.py)
exercises production PDF import, SQLite, filtering and grouping, and reads back
the published workbook and offline dashboard. Run it with Qt offscreen and
record the elapsed time:

```bash
QT_QPA_PLATFORM=offscreen python -m pytest -q \
  tests/test_1089_acceptance_analytics.py::test_reports_import_filter_grouping_and_published_output_scope
```

Use one warmup and the median of three measured runs. Record the source
commit, fixture, host, interpreter, optional native modules and peak process
memory alongside the timings. A timing counts only when the fixture assertions
pass. This baseline measures the whole command, including Python and pytest
startup. The parser guardrail measures a separate stage and uses its own CI
thresholds.

## Export benchmark stage coverage (`scripts/benchmark_paths.py`)

All export benchmark fixtures are synthetic. Do not add real report files,
real report-derived names, or customer-derived CSV values to these scenarios.

Canonical export scenario keys:
- `excel_export_path`
- `export_sqlite_materialization_probe`
- `excel_export_write_vs_shape_path`
- `excel_export_high_header_cardinality_compare`
- `csv_summary_export_path`

Expected stage-level timings include:
- Excel workbook path: `transform_grouping`, `worksheet_write_planning`,
  `worksheet_writes`, `chart_payload_preparation`, `chart_rendering`,
  and `workbook_close`.
- SQLite materialization probe: `dataframe_materialize`, `dataframe_groupby`,
  `sqlite_aggregate`, `query_plan_probe`, dataframe cell counts, SQLite group
  counts, and `*_query_plan_*` metrics for the export view and aggregate query.
- Excel write-vs-shape path: `data_load`, `dataframe_grouping`,
  `data_sorting`, `write_bundle_planning`, `write_measurement_blocks`,
  `write_only_worksheet_ops`, and `workbook_close`.
- High-header-cardinality path: before/after sampling and chart-payload
  timings for distribution, histogram, and trend payloads.
- CSV summary path: `groupstats_analysis`, `transform_grouping`,
  `detail_sheet_to_excel`, `worksheet_writes`, `chart_generation`,
  `overview_sheet_write`, `workbook_write`, and `workbook_close`.
- Dashboard writer subspans use the `dashboard_writer_` prefix, including
  `dashboard_writer_plotly_json_measurement`, `dashboard_writer_html_rendering`,
  and `dashboard_writer_html_write`. Production dashboard scenarios also record
  `dashboard_writer_static_population_layer` and
  `dashboard_writer_plotly_budget_resolution`.
- Static POPULATION render probe: `array_generation`, `full_density_render`,
  and `sampled_marker_render`.

CI trend reporting uses `scripts/benchmark_trend_compare.py
--export-stage-metrics` to include these export stage keys in the uploaded
non-blocking trend report. Missing stage keys are reported as `missing` in the
JSON output rather than failing the job.

Manual release-scale dashboard probes:

```bash
PYTHONPATH=src:. python scripts/benchmark_paths.py \
  --scenarios population_static_render_probe \
  --population-static-render-rows 10000000

PYTHONPATH=src:. python scripts/benchmark_paths.py \
  --scenarios csv_summary_large_data_probe \
  --large-csv-rows 10000000 \
  --large-csv-columns 20 \
  --large-csv-materialize-columns 5
```

Manual SQLite-first analytics probe:

```bash
PYTHONPATH=src:. python scripts/benchmark_paths.py \
  --scenarios tabular_sqlite_aggregate_probe \
  --grouping-high-cardinality-rows 1000000 \
  --grouping-high-cardinality-groups 20000 \
  --grouping-high-cardinality-materialize-columns 5
```

The tabular SQLite aggregate probe compares grouped SQLite aggregation, bounded
row-batch streaming, and compatibility materialization on the same synthetic
SQLite-backed CSV Summary store. Expected telemetry includes
`sqlite_grouped_aggregate`, `sqlite_row_batch_stream`,
`materialize_required_columns`, `materialize_to_sqlite_aggregate_ratio`,
streamed/materialized cell counts, and materialization RSS delta.

The 10M-point static POPULATION probe is opt-in and is not part of default CI.
It records full-density render time, sampled-marker comparison time, PNG size,
non-empty pixel count, and peak RSS when the platform exposes it.

## 2) Distribution fit batch path (`scripts/benchmark_distribution_fit_batch.py`)

- Scenario key: `distribution_fit_batch_compare`
- Purpose: per-group distribution-fit vs batch ndarray flow parity/performance.
- Fixture sizes:
  - `--metrics 40`
  - `--groups 6`
  - `--samples 120`
- Required parity check:
  - `parity_mismatches` must remain `0`.
  - When enabled, `--candidate-kernel-benchmark` and `--batch-native-benchmark`
    require zero ranking mismatches for every group, including groups without
    specification limits. Risk estimates are checked separately when available.
    The kernel-only comparison uses the metric tolerances with the same fit
    on each side. The native-batch comparison also allows variation in fitted
    parameters within the native-fit tolerances.
- The top-level timings compare the per-group baseline with the standard batch
  path. The optional native comparison reports its legacy-batch and native-batch
  timings separately under `batch_native` in the JSON file.

## 3) Comparison-stats CI and pairwise flows

Sources:
- `src/metroliza/analytics/comparison_stats.py`
- `src/metroliza/native_bridges/comparison_stats_native.py`
- benchmark driver: `scripts/benchmark_comparison_stats.py`

Canonical scenario keys:
- `comparison_stats_ci_flow`
- `comparison_stats_pairwise_flow`

Fixture sizes:
- `--groups 8`
- `--samples 160`
- `--ci-iterations 600`

The CI flow includes bootstrap effect-size confidence intervals. The pairwise
flow covers assumption-driven tests and multiplicity correction. Both use the
same seeded synthetic groups, with the pairwise and CI switches pinned together
for each backend. The CI scenario wall time remains the sum of the measured
backend flow times. When only Python runs, the receipt omits native timings.

To require a compiled comparison extension installed from a locked release build,
run the strict comparison from the same checkout and Python environment.

```bash
PYTHONPATH=src:. python scripts/benchmark_comparison_stats.py --require-native \
  --groups 8 --samples 160 --seed 2026 --ci-iterations 600 --ci-level 0.95 \
  --marshal-repeats 2000 --output-json /tmp/comparison-stats.json
```

For native comparisons, an untimed preflight checks actual native calls and
sample counts. It requires the complete ordered pair rows, with exact methods,
status and warnings, relative/absolute tolerance `0.02` for numerical results and
`0.03` for interval endpoints, matching the existing parity tests. Timed outputs must also match. Failed
qualification exits nonzero before writing timing results. The receipt records
fixture counts and the Python, NumPy and platform versions. Record the checkout,
wheel, build mode, dependency versions and host conditions alongside each series.
The script takes one observation per backend and flow after the preflight.
Repeat with the same environment and options for a timing comparison.

The marshaling scenario measures Python-side bridge input normalization on the
same groups and reports seconds per call for lists and contiguous NumPy arrays.
The flow timings cover the entire service call, including assumptions, bridge
work and result assembly.

The opt-in Rust microbenchmark calls only the existing Cohen's d and asymptotic
Mann–Whitney kernels. Its synthetic fixture `pairwise-grid-v1` uses two fixed
permutations of the integer grid `0..159`, with the second shifted by `16.25`.
The harness checks the analytical effect size and a SciPy reference p-value
before timing. It prints the first measured batch after those checks and seven
raw warm batches per kernel, each in nanoseconds for 1,000 calls. The warm
batches follow 1,000 untimed warmup calls.

```bash
crate=src/metroliza/native/comparison_stats_bootstrap
git rev-parse HEAD HEAD^{tree}
rustc -Vv
cargo --version
uname -srm
sha256sum "$crate/Cargo.lock"
cargo test --locked --release --manifest-path "$crate/Cargo.toml" --lib \
  pairwise_kernel_benchmark::benchmark_pairwise_rust_kernels -- \
  --exact --ignored --nocapture --test-threads=1
```

Record the CPU and host conditions alongside the raw batches. The kernel run
excludes PyO3 argument conversion, NumPy-based bootstrap and report generation.
Keep its samples separate from the Python normalization and compiled service
timings above. End-to-end application timing requires a separate workflow and
fixture.

## Baseline Snapshot

Checked-in baseline medians are stored in:
- `docs/perf_baseline_snapshot.json`

Baseline provenance:
- The snapshot should be captured from canonical runs on the same CI runner class (`ubuntu-latest`) used by the trend job to avoid host-to-host skew.

Update process:
1. Run canonical warmup + measured benchmark sequence on CI runner class (`ubuntu-latest`) using the same scenario args enforced in CI.
2. Validate parity and stability, and preserve CMM guardrail checks (`--cmm-native-min-usage-rate 0.95`, trend thresholds unchanged).
3. Capture evidence from measured runs: per-run `benchmark-paths.json`, `trend-report.json`, and a PR summary table of old/new medians with percent + absolute deltas.
4. If changing any threshold (for example, `--cmm-native-min-speedup-ratio`), include explicit rationale for why the previous threshold is no longer appropriate and why the new threshold is safe.
5. Update baseline medians in `docs/perf_baseline_snapshot.json` in the same dedicated governance PR as any threshold changes.

## Frozen compute qualification

The synthetic packaged compute comparison uses the same fixed chart policy in
the serial and worker trials. It verifies worker use, database rows, workbook
parts and cleanup while changing only the worker configuration. Normal
Reports exports adapt chart density to measured rendering time and may replay
queued groups under the updated policy. The summary render-pool tests exercise
that behavior.
