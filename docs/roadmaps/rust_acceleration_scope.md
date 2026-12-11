# Rust Acceleration Scope Decision Record

Status: Active decision record. Candidate re-evaluation is scoped in
[#908](https://github.com/hexafe/metroliza/issues/908) and the [project roadmap](../project/roadmap.md).

## Candidate decisions

The [runtime settings and rollback guide](../native_build_distribution.md#runtime-backend--fallback-behavior) documents how each path is selected.

| Candidate | Disposition | Evidence and remaining work |
| --- | --- | --- |
| CMM text parsing | Keep the established optional parser. | [Parser parity](../../tests/test_cmm_parser_parity.py) and the [required synthetic parser guardrail](../release_checks/cmm_parser_perf_guardrail.md) cover the parser boundary. Reports with measurement-status tokens use Python. A wider rollout needs representative import timings and exact-package evidence. |
| CMM measurement-row normalization | Experimental standalone bridge. `auto` uses Python by default. | [Normalization parity](../../tests/test_cmm_parser_parity.py) covers the bridge. Current imports use [the parser's Python normalization](../../src/metroliza/parsing/cmm_report_parser.py). A proposed integration needs current-schema parity and import timings that include conversion and write costs. |
| CMM legacy SQLite writer | Retire from rollout consideration for the current schema. | The Python repository owns current-schema writes. The [runtime persistence test](../../tests/test_cmm_native_parser_runtime.py) checks this routing even when native mode is requested. Any future writer would need current-schema transaction, duplicate, cancellation and rollback parity. |
| Group statistics coercion | Experimental. `auto` uses Python. | [Group statistics tests](../../tests/test_group_stats_tests.py) and the [mixed-input benchmark](../../scripts/benchmark_paths.py) exercise the boundary. Measure conversion and memory costs in a complete analysis before changing defaults. |
| Pairwise statistics and bootstrap intervals | Experimental. `auto` uses Python for both paths. | [Comparison tests](../../tests/test_comparison_stats.py) cover numerical results and seeded draw order. The [comparison benchmark](../../scripts/benchmark_comparison_stats.py) separates conversion costs. Current workload, memory and exact-package evidence are required for promotion. |
| Distribution fitting, AD/KS and Monte Carlo | Experimental. `auto` uses Python for all kernels. | [Blocking compiled parity](../../tests/test_distribution_fit_native_parity.py) checks numerical behavior. The [batch fitting benchmark](../../scripts/benchmark_distribution_fit_batch.py) is advisory. Promotion requires a representative blocking performance guardrail. |
| Workbook chart compositor | Experimental. Explicitly opt into native selection, subject to the per-chart rollout. | [Compiled-wheel smoke](../../tests/test_native_chart_renderer_smoke.py) and [checked-in geometry fixtures](../../tests/fixtures/chart_parity/README.md) exercise the compositor. Measure complete workbook export and verify visual parity and fallback by chart kind in the packaged app. |

The workbook compositor consumes chart geometry. Interactive dashboard rendering,
Qt workflows and worksheet I/O are outside the current Rust scope. A new
candidate needs a current profile, a stable interface and a declared performance
target on a representative workload.

## Workbook compositor measurement (#907)

Run the [workbook benchmark](../../scripts/benchmark_workbook_chart_families.py) from the worktree
with the chart wheel for that source installed in the selected Python environment.

```bash
ulimit -c 0
powerprofilesctl get
cat /proc/loadavg
env -u QT_QPA_PLATFORMTHEME QT_QPA_PLATFORM=offscreen PYTHONPATH=src:. \
  PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  python -m scripts.benchmark_workbook_chart_families
cat /proc/loadavg
```

The seeded Reports fixture has 80 reports, four references and two features per report, for 160
measurements and eight summary images per workbook. Each family runs the XLSX export with only
that summary chart enabled, from export initialization through workbook close. The script runs
one warm-up per backend and four timed exports per backend, alternating the order. It verifies
actual renderer usage and the saved workbook's image count and ZIP integrity. The Plotstats-first
route is disabled for both arms. The compiled wheel dispatches to the non-Matplotlib compositor,
so the comparison measures the alternate export path as a whole.

The 2026-12-11 attempt used a ThinkPad P15 with a Xeon W-10855M (12 logical CPUs), AC online,
platform profile `low-power`, governor `powersave` and energy performance preference `power`.
`powerprofilesctl get` exited 1 because the sandbox could not connect to the system daemon.
The worktree was based on `96a973591ce22f4759dc500805ea46e9c8854d53`, with the #907 changes
uncommitted. The CPython 3.11 chart wheel built offline from that source with `maturin 1.15.0`
and `--locked --offline`. Wheel SHA-256
`8d923bfd09aeb675a1b809cf770f8f6f9a2be344b9ebdced03486bb47d2f5eb9`.

No timing run was admitted. The first and last `/proc/loadavg` readings were `9.01 6.85 4.74`
and `6.06 5.83 4.94`. Across 250 seconds of preflight sampling, `/proc/stat` showed background
activity equivalent to 2.78–6.53 logical CPUs. Every sample exceeded the quiet-window limit of
one busy logical CPU used for this run.
An untimed check verified eight builds, one workbook for each family and backend combination.
Each workbook passed the renderer-count, image-count and ZIP checks.

| Chart family | Matplotlib median | Native median | Rollout decision |
| --- | --- | --- | --- |
| Histogram | Not measured | Not measured | Defer expansion until a quiet run establishes the workbook export cost. |
| Distribution (violin) | Not measured | Not measured | Defer until a quiet run establishes the workbook export cost and visual parity is verified. |
| IQR | Not measured | Not measured | Defer until a quiet run establishes the workbook export cost and visual parity is verified. |
| Trend | Not measured | Not measured | Defer until a quiet run establishes the workbook export cost and visual parity is verified. |

## Promotion gates

1. Compare Python and the actual compiled backend using the same representative
   inputs. Reproducibly meet the declared material speedup over the Python
   reference and the agreed peak-memory budget on the complete workflow.
   Measure cold and warm latency and throughput. Record input sizes,
   repetitions, the loaded binary and the cost of crossing the Python/Rust
   boundary.
2. Verify numerical results and observable behavior, including ordering, errors,
   cancellation where applicable, the reference backend and the documented
   forced-native error or fallback. Fix the tolerance and seed policy before
   measuring. Require blocking parity tests and a performance guardrail for a
   promoted path.
3. Use locked builds, check exact-source rebuilds and qualify the exact package on its intended platform,
   including clean-machine smoke and rollback with the reference backend.
   Account for platform support and build and maintenance costs.

Keep the existing rollout while any applicable gate is open. Synthetic
microbenchmarks and compiled-wheel smoke establish their measured scope.
[#918](https://github.com/hexafe/metroliza/issues/918) tracks reproducible
benchmarks and parity evidence for these paths.
