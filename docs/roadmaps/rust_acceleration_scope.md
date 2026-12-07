# Rust Acceleration Scope Decision Record

Status: Active decision record. Candidate re-evaluation is scoped in
[#908](https://github.com/hexafe/metroliza/issues/908) and the [project roadmap](../project/roadmap.md).

## Candidate decisions

The decisions preserve the existing backend defaults. [Runtime settings and rollback](../native_build_distribution.md#runtime-backend--fallback-behavior) document how each path is selected.

| Candidate | Disposition | Evidence and remaining work |
| --- | --- | --- |
| CMM text parsing | Keep the established optional parser. | [Parser parity](../../tests/test_cmm_parser_parity.py) and the [required synthetic parser guardrail](../release_checks/cmm_parser_perf_guardrail.md) cover the parser boundary. Reports with measurement-status tokens use Python. A wider rollout needs representative import timings and exact-package evidence. |
| CMM measurement-row normalization | Keep the standalone flat-row bridge optional. Defer integration into the import path. | [Normalization parity](../../tests/test_cmm_parser_parity.py) covers the bridge. Current imports use [the parser's Python normalization](../../src/metroliza/parsing/cmm_report_parser.py). A proposed integration needs current-schema parity and import timings that include conversion and write costs. |
| CMM legacy SQLite writer | Retire from rollout consideration for the current schema. | The Python repository owns current-schema writes. The [runtime persistence test](../../tests/test_cmm_native_parser_runtime.py) checks this routing even when native mode is requested. Any future writer would need current-schema transaction, duplicate, cancellation and rollback parity. |
| Group statistics coercion | Keep optional. Defer expansion beyond preparing measurement vectors. | [Group statistics tests](../../tests/test_group_stats_tests.py) and the [mixed-input benchmark](../../scripts/benchmark_paths.py) exercise the boundary. Measure conversion and memory costs in a complete analysis before changing defaults. |
| Pairwise statistics and bootstrap intervals | Keep optional. Defer wider rollout. | [Comparison tests](../../tests/test_comparison_stats.py) cover numerical results and seeded draw order. The [comparison benchmark](../../scripts/benchmark_comparison_stats.py) separates conversion costs. Current workload, memory and exact-package evidence are required for promotion. |
| Distribution fitting, AD/KS and Monte Carlo | Keep optional. Defer wider rollout. | [Distribution parity tests](../../tests/test_distribution_fit_native_parity.py) and the [batch fitting benchmark](../../scripts/benchmark_distribution_fit_batch.py) cover separate kernels. Check fit ranking, unavailable metrics, seeded statistics and fallback before considering a rollout. |
| Workbook chart compositor | Keep experimental behind the per-chart rollout. | [Compiled-wheel smoke](../../tests/test_native_chart_renderer_smoke.py) and [checked-in geometry fixtures](../../tests/fixtures/chart_parity/README.md) exercise the compositor. Measure complete workbook export and verify visual parity and fallback by chart kind in the packaged app. |

The workbook compositor consumes chart geometry. Interactive dashboard rendering,
Qt workflows and worksheet I/O are outside the current Rust scope. A new
candidate needs a current profile, a stable interface and a declared performance
target on a representative workload.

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
3. Use locked builds and qualify the exact package on its intended platform,
   including clean-machine smoke and rollback with the reference backend.
   Account for platform support and build and maintenance costs.

Keep the existing rollout while any applicable gate is open. Synthetic
microbenchmarks and compiled-wheel smoke establish their measured scope.
[#918](https://github.com/hexafe/metroliza/issues/918) tracks reproducible
benchmarks and parity evidence for these paths.
