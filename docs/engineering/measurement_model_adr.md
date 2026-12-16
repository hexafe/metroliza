# Measurement and analysis model

**Status** — Selected for the internal Python contract of [#915](https://github.com/hexafe/metroliza/issues/915).
Formal ADR acceptance is pending. Before migrating another consumer, the
product/architecture owner must review the decision and the #912 fixture below,
record acceptance against the reviewed revision in #915 and update this status.
No database migration, new replay format or change to published reports follows
from introducing this projection.

## Decision and migration map

Use one typed representation per concept at each boundary. An adapter maps a
source record to the next boundary while retaining the evidence needed to
identify it. Keep DataFrames inside analytical implementations and SQLite rows
in their existing format.

### Alternatives considered

**A shared DataFrame at every boundary.** This would simplify some analytical
calls, but a column name and inferred dtype cannot establish the source unit,
the difference between invalid and missing readings, or which occurrence was
selected. Every consumer would have to reconstruct those rules.

**One replacement model for parsing, storage and analysis.** A single class
would remove several adapters. It would also tie changes in parser evidence
to SQLite migrations and report compatibility. The existing contracts can
instead evolve at separate rates, with each adapter tested against its inputs.

### Canonical representations and migration seams

| Concept | Canonical representation and migration seam |
| --- | --- |
| Source occurrence | [`SourceInspectionContext`](../../src/metroliza/parsing/source_inspection.py) binds inspected bytes. The [V2 adapter](../../src/metroliza/parsing/parse_result_v2_persistence.py) verifies the digest when supplied. Preserve ordered occurrences even for identical bytes. |
| Parser output and provenance | [`ParseResultV2`](../../src/metroliza/parsing/parser_plugin_contracts.py) carries `ParseMetaV2` (plugin ID/version, template and parse time), `ReportInfoV2`, ordered blocks, tokens and line references. |
| Report metadata | [`CanonicalReportMetadata`](../../src/metroliza/reports/report_metadata_models.py) holds selected fields, with `MetadataCandidate` evidence in the [Reports schema](../../src/metroliza/reports/report_schema.py). |
| Characteristic and sample | `MeasurementBlockV2.header_normalized` and `MeasurementV2.axis_code` project to header and axis. Keep the original header for display. Resolve aliases within the reference before analysis. Identify samples within the report occurrence by sample number, with optional report date/time and stored row order. |
| Observation, availability and exclusion | [`ReportMeasurementSelection`](../../src/metroliza/reports/report_measurement_selection.py) joins the snapshot-local report and measurement IDs to source identity, source state, unit, current value, tolerance status and selection reason. Use `row_order` then measurement ID. |
| Requested selection and grouping rationale | [`FilterState`](../../src/metroliza/shared/filter_state.py) and ordered [`ReportGroupRule`](../../src/metroliza/reports/report_grouping_rules.py) predicates define selection and assignment. Resolve at report level. [`GroupDescriptor`](../../src/metroliza/shared/grouping_labels.py) identifies each effective group by ID and role, retaining label and color for display. Legacy manual assignments use their snapshot group keys. |
| Effective analytical configuration | [`GroupAnalysisConfiguration`](../../src/metroliza/analytics/group_analysis_result.py) identifies the method, options and scope. Keep the existing versioned [filter presets](../../src/metroliza/ui/report_filter_presets.py), grouping presets and [recipes](../../src/metroliza/recipes/contracts.py) as persistence formats for their respective inputs. |
| Validation and warnings | `AnalysisIssue` has code, severity and recovery. The containing run, metric, group or pair supplies context. Parser `ParseWarning` and `ParseError` and metadata `MetadataWarning` retain their source field and detail locally. A parse error blocks that import, a warning requires review. |
| Statistical results | `GroupAnalysisResult` contains ordered `GroupMetricResult` records with `GroupStatistics`, `AssumptionCheck`, `OmnibusComparison` and `PairComparison`. Project from the actual engine run once. |
| Report context | [`ReportExportScope`](../../src/metroliza/exporting/report_export_context.py) freezes population, presentation metadata and rendered warnings from the [export request](../../src/metroliza/exporting/contracts.py) and snapshot. Existing workbook and dashboard projections continue to read the compatibility payload. |

The typed analysis input distinguishes a finite value, an absent
source value and a present value that failed validation. The decision for
[#912](https://github.com/hexafe/metroliza/issues/912) retains both unavailable
states in the measurement records. The generic V2 persistence adapter accepts an
optional `MeasurementV2.source_value_state` and stores its explicit `valid`,
`missing` or `invalid` value in the row's `raw_measurement_json`. Missing and
invalid values both store SQL `NULL` in `meas`, so they add no numeric observation
to statistics for the measured value. An explicit valid value requires a finite
number, and contradictory records fail before writing. Legacy records without
the field remain unclassified. The field describes the imported source value;
the current numeric value can be edited separately.

The existing tolerance status of `ok`, `nok` or `unknown` keeps its own meaning.
Selection also keeps its own meaning. The selection records an excluded row with a
reason, distinct from the existing metric-level `metric_excluded` comparability
status.

## Units at the parser and SQLite boundary

`MeasurementV2.source_unit` carries the unit text declared for the measured value.
A declarative profile with `schema_version: 2` can capture that source text in a
named `source_unit` group. Version 1 profiles keep their original interpretation
of extra groups as raw tokens. A row ending in `10.02 UNIT=µm` can capture `10.02` as `measured`
and `µm` as `source_unit`. The generic V2 writer stores the label in
`raw_measurement_json.source_unit` alongside the existing block, raw tokens and
line references. It accepts nonblank printable text up to 128 characters and
preserves the captured text as supplied, including case, spacing and symbols.
The same check applies to sample validation before profile approval and to the
V2 payload before the repository writes it.

A missing, unmatched or blank capture yields `None`, which represents an unknown
unit. The writer omits the JSON key for unknown units, including older parser
objects that lack the field. The `meas` column still holds `10.02` in the example.
The change uses the existing SQLite schema and leaves source digest binding,
tolerance outcomes, current value edits and row selection independent of the unit.

Keep unit labels verbatim. No implicit conversion, alias expansion or
inference from magnitude is permitted. A new unit-aware comparison must
establish compatibility before pooling values. Unknown or different units
require exclusion or explicit validation. [Baseline comparison](../../src/metroliza/analytics/baseline_comparison.py)
already requires exclusion for a changed unit. Existing Reports calculations
retain the #912 numeric population and make no unit compatibility claim.

In the current Reports schema, Modify Database accepts a numeric `MEAS` correction
in the existing row context. The edit service passes the numeric value to the
repository, which updates `meas` and records `manual_overrides.meas`. The row retains the
imported raw tokens, source value state and verbatim `source_unit` as source
evidence. The edit carries only the numeric value for `MEAS`, including for rows
whose imported unit is unknown. A correction in a different unit or a conversion
requires an explicit contract for the edited unit and conversion provenance.
[Edit service](../../src/metroliza/reports/report_edit_service.py) [Repository](../../src/metroliza/reports/report_repository.py)

Derive identity from the source/report/row provenance and the accepted grouping
rules. Keep display names as presentation metadata. For compatibility, carry the
existing row order, numeric tolerances and parser provenance through migration.
Declarative profiles report their declared plugin version in `ParseMetaV2`.
The proposed replay record also binds the inspected source digest to the exact
revision of the profile used for the run, using a digest of the profile definition.
Replaying with a different revision requires revalidation before comparing results.

Native engines receive validated numerical arrays and return method/result data.
Keep source tokens, exclusions, and structured diagnostics at the Python
boundary. Conformance must compare the same eligible rows and grouping.

## Proposed persisted analysis-run identity

Bind a persisted Reports analysis request to its approved inputs and resolved
analysis. A repeated execution of the same request keeps the request identity and
has its own execution receipt. Outcome, build, timing and output paths belong
to the receipt. `ReportExportScope` projects facts for presentation and has its
own schema evolution. The run manifest and history belong to the existing
[reproducibility contract](../project/product_specification.md#825-run-history-and-reproducibility-manifest--949).

Freeze these inputs in the read transaction that supplies the analysis. Run the
analysis on that snapshot or on the frozen projection from it.

- **Source and row provenance.** Bind each approved report occurrence to its
  verified content digest and parser ID/version, including the exact approved
  profile revision where applicable. Use the existing parsed report and
  sample/characteristic provenance, preserving repeated occurrences and row
  order. Preserve the approved report sequence across databases. Project each
  report by stored row order and measurement ID as the local tie-breaker.
  For portable comparison, describe a row by its source/report
  provenance and occurrence in that verified ordered projection. Report and
  measurement IDs locate rows within the local snapshot. Paths locate sources.
  A path, digest or revision alone cannot establish that the same occurrences
  were approved or that the projected rows match.
- **Requested and effective selection.** Reuse the closed `FilterState` and the
  versioned filter preset semantics for typed conditions. Keep the validated
  settings and the ordered row membership from the Reports measurement filter.
  Bind the current values and other inputs used by the method, including
  tolerances where consumed, and preserve the independent source value states,
  unit evidence, tolerance status and selection exclusions. An observation can
  be selected with no finite current value. Keep the snapshot or a reference
  that can recover and verify it. Default manifests carry provenance and
  fingerprints under #949's privacy rules.
- **Requested and effective grouping and method.** Use the accepted ordered
  Reports rules and resolve membership at report level. Bind stable group IDs,
  roles and order, including population membership, and the effective analysis
  scope and ordered eligible observations that reach the method. Overlapping
  rules require resolution before a request can bind that grouping. Bind the
  method identity, semantic version and resolved analytical options, such as
  alpha and multiple-comparison correction. Preset names, display labels and
  colors are presentation metadata when they leave grouping and calculation
  semantics intact.

Compare the complete validated typed request with deterministic ordering and
resolved defaults. A fingerprint may index that comparison if it binds the
versioned representation and its ordered snapshot evidence. A changed approved
source revision or content, typed selection, membership, consumed current value,
group definition or assignment, effective order or scope, or analytical method
yields a new request. Coincidentally equal result values or row counts leave
those differences intact. Reformatting a preset or moving a source preserves
the identity when the same provenance, filter, membership, order and method can
be verified. For example, a rename can change membership in a filename filter.

Record the versions used for the parser and profile, Reports schema and
measurement projection, filter and grouping definitions, analysis method, and
any recipe or workspace used to supply the request. The [recipe format and
method](../../src/metroliza/recipes/contracts.py) and [workspace
format](../../src/metroliza/app/workspace_file.py) keep their own versions.
Decode known formats using their declared versions. A format-only change can
preserve request identity through an explicit lossless adapter to the same
typed semantics. A changed population, eligibility or calculation contract
needs its own semantic version and a new request identity. A receipt format
change governs receipt readability independently of request equivalence.
Legacy records with missing identity evidence, unsupported versions, or an
unresolved snapshot remain readable where supported and cannot bind replay.
In particular, a synthesized legacy source identity cannot verify a source
revision. Keep the historical record and create a fresh request if the inputs
can be selected and validated again.

### Proposed replay acceptance cases

These are checks for a future implementation, using synthetic data. The
[typed selection fixture](../../tests/test_parse_result_v2_persistence.py)
supplies six ordered rows from one report for the first two projection and
request identity checks. Analytical execution cases use separate synthetic
setups with the populated groups required by Reports Group Analysis.

| Change under test | Expected result |
| --- | --- |
| Project the same axis X selection twice, varying only the palette or output path in the request settings. | The projected request inputs compare equal. Rows 1–5 are selected, with finite current values `[0.0, 10.07, 9.94]`. Row 6 is `outside_selection`. |
| Edit row 4 to `3.0` and project axis X again. Then restore row 4 and project axis Y. | Each change produces different request inputs. After the edit the finite selected values are `[0.0, 10.07, 9.94, 3.0]`. Row 4 still records source state `missing` and tolerance status `unknown`. The Y projection selects only row 6, with finite current value `2.0`. |
| Relink the same approved occurrences with different local IDs, preserving two observations with the same stored row order and current values `[2.0, 3.0]`. Then change only their tie order. | Equivalent after the relink, with both observations present. The order `[3.0, 2.0]` makes a new request. An unverifiable order yields unavailable replay. |
| Change the approved content or use a different approved profile definition with the same declared plugin version. Then restore the source and add the `S1` sample constraint to axis X. | Each change makes a new request, even when the ordered numerical observations match. |
| Swap two reports' effective assignments between the same two stable group IDs, preserving group counts and selected rows. Separately change the correction from Holm (`holm`) to Benjamini–Hochberg (`bh`). [Group Analysis service test](../../tests/test_group_analysis_service.py#L820) | Each change makes a new request. An overlap yields no replayable grouping until resolved. |
| Read equivalent settings through a supported workspace or recipe format adapter, then change the eligibility or method version alone. | Equivalent typed settings under the lossless format adapter keep the request identity. A changed semantic version makes a new request. An unknown version, missing source revision evidence or unavailable snapshot yields unavailable replay. |

## Acceptance evidence and follow-up

The accepted #912 reference fixture covers missing reference metadata, selection
exclusion, and publication. It retains distinct missing and invalid source states
in SQLite and selects five X rows with three finite observations. The workbook and
dashboard report chart sample sizes of two and one. The two one-observation
groups in the pairwise control retain `insufficient_n` and an empty p-value. [#912 disposition](https://github.com/hexafe/metroliza/issues/912#issuecomment-7298411751)

The declarative profile regression exercises approval, discovery, parsing and
SQLite import with a declared unit and unknown-unit controls. The persistence
regression applies the Reports axis filter to stored rows and checks source state,
tolerance status and numeric eligibility independently. The stored row and source
digest provide provenance for the unit. [Profile test](../../tests/test_declarative_parser_profiles.py) [Persistence test](../../tests/test_parse_result_v2_persistence.py)

The [typed Reports measurement selection](../../src/metroliza/reports/report_measurement_selection.py)
streams one report in stored row order, breaking ties by measurement ID. Use the `MEASUREMENT_ID`
column of the existing Reports measurement filter on the same connection in the same read transaction.
For example, the axis X filter selects five rows in the synthetic persistence fixture. The three
current finite readings, two unavailable source observations and excluded Y row remain distinguishable.
`outside_selection` means the row did not appear in the filter result. Report and measurement IDs
are local to that database snapshot. The stored source identity is the file digest for inspected
imports and a synthesized identity for migrated legacy sources. The sample number and the Reports
header/axis identify the sample and characteristic in that scope. The same fixture exercises
numeric corrections to a finite reading with a declared unit and to a missing reading. After the
edit batch, the projection retains selection membership, row identity, imported source evidence
and tolerance status alongside the corrected current value.

Resolve the following before approving wider migration under #915.

- Establish authoritative CMM body-column layouts for missing and invalid values
  before adapting the specialized CMM extractor and writer. The characterized
  plain text can hide which source cell was blank. [#912 parser evidence](https://github.com/hexafe/metroliza/issues/912#issuecomment-7289505898)
- Define the edited unit and conversion provenance before supporting unit changes or cross-unit corrections.
- Validate the proposed analysis-run identity and version rules before adopting a
  persisted run format.

## Group Analysis result v1

Read `payload["analysis_result"]` from
[`build_group_analysis_payload`](../../src/metroliza/analytics/group_analysis_service.py).
[`run_report_group_analysis`](../../src/metroliza/exporting/report_group_analysis.py)
also includes Reports-level issues such as missing reference metadata. The
[typed schema](../../src/metroliza/analytics/group_analysis_result.py) uses
ordinary JSON values and requires no Qt, worksheet or engine objects.

- `configuration_id` is the lowercase SHA-256 of `configuration` encoded with
  Python `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`
  and ASCII. Method `reports.group_analysis` version 1 binds the installed
  `hexafe_groupstats.__version__` as `engine_version`, requested and
  effective scope, level, ordered group IDs and roles, eligible metric set,
  fit policy and [resolved engine options](../../src/metroliza/analytics/hexafe_groupstats_adapter.py)
  including alpha, correction, CI, simulation seed and requested backend.
  Chart inclusion, palette and output path stay outside this identity.
  The actual backend belongs to the metric. A grouping mismatch stops before
  resolution and records null effective scope and options.
- `input_digest` identifies data separately from the configuration. SHA-256
  starts with the same compact JSON encoding of the array
  `[canonical metric name, specification status, ordered field names]`.
  Keep only present columns, in this order — `REPORT_ID`, `MEASUREMENT_ID`,
  `PARSER_ID`, `REFERENCE`, `SAMPLE_NUMBER`, `HEADER`, `AX`, `ROW_ORDER`,
  `SOURCE_IDENTITY`, `SOURCE_UNIT`, `MEAS`, `LSL`, `NOMINAL`, `USL`.
  Stream finite eligible occurrences in projection order, including duplicates.
  Each tuple starts with the resolved group key followed by those field values.
  Non-SQL callers may supply unsupported scalars such as decimal sample
  numbers. Convert those scalars to text before encoding.
  Encode lists of up to 256 entries with Python `marshal.dumps(batch, 2)`
  to retain scalar types and nulls without encoding object sharing. Only the
  digest survives. These local bytes are never loaded or used as a replay format.
- The [Reports group query](../../src/metroliza/reports/report_query_service.py)
  joins the selected measurement and report IDs to the stored file identity
  (`source_files.sha256`) and verbatim text `source_unit` in
  `report_measurements.raw_measurement_json` in the same read. Missing joins,
  malformed JSON or a non-text unit yield null for the affected evidence.
  The grouped export snapshot and database CLI keep these fields private.
  The raw worksheet and public CLI measurement shape stay unchanged. Custom
  selections and inline jobs may lack these columns. A digest cannot establish
  unit compatibility or authorize replay. The proposed persisted request above
  requires more evidence.
- Read `status`, run `issues`, `excluded_measurements` and `skipped_metrics`
  before reading the ordered `metrics`. A readiness skip has no metric results.
  A completed run can omit individual metrics. Exclusion counts describe
  current numeric eligibility. Options and nested exclusion counts are copied
  so edits to the compatibility payload cannot change the result. Use the
  typed selection for imported states.
- Keep service metric order and descriptor order, falling back to ordered
  group keys. Sort pairs by lower then higher rank while preserving the
  evaluated orientation, signed difference and unrounded probabilities.
  Interpret unavailable quantities as null. A variance status of `failed`
  without a computed p-value leaves `passed` null. Use the engine's actual
  checks and selection mode. No second statistical test is run.
- Within each subject, order distinct codes lexically. `info` marks a
  small-sample normality skip, `warning` a limitation, and `error` a failed
  test or input mismatch. Recovery names the condition for re-evaluation.
  `review_inputs` requires inspection before retry. Exception detail stays
  internal. Only known codes are exposed. Only `test_error` and `posthoc_error`
  accept engine error details. Unrecognized text, including a metric name
  followed by a removal warning, becomes `engine_warning`. A skip or warning
  never supplies a substitute number.
- Decode schema 1 only. Reject an unknown schema until a lossless adapter
  exists. Bump the method version for changes to eligibility, calculation
  or effective defaults, independently of changes to the result shape.
  The measurement chart method in `ReportExportScope` has its own version.

The [reference regression](../../tests/test_group_analysis_result.py) imports
the [#912 synthetic Reports fixture](../../tests/report_analysis_fixtures.py)
and filters axis X. Five rows remain. Two have unavailable readings and
one lacks a reference. Batch A and B contribute one reading each to
`SMOKE FEATURE - X` at `REF-SHARED`. The result is ready with means 10.01
and 10.07. Each normality check has status `skipped_n_lt_3` and recovery
`at_least_3_per_group`. The following excerpt shows the pair before display
rounding. Both groups need at least two finite eligible observations to retry.

```json
{
  "group_a": "Batch A", "group_b": "Batch B", "n_a": 1, "n_b": 1,
  "delta_mean": -0.0600000000000005, "test_used": "insufficient_n",
  "p_value": null, "adjusted_p_value": null, "effect_size": null,
  "issues": [{"code": "insufficient_n", "severity": "warning", "recovery": "at_least_2_per_group"}]
}
```

The [publication journey](../../tests/test_1089_acceptance_analytics.py)
retains the two chart populations of size two and one. The pair keeps its
existing low-sample display and empty inference cells.

## Native boundary and separate qualification

At the native boundary, the Rust group coercer reads a `float64` vector or
applies Python `float()` semantics to each element. Scalar `TypeError` and
`ValueError` yield `NaN`. Other conversion and iteration errors propagate.
The helper drops `NaN`, and Reports separately admits only finite `MEAS` values.
The bridge raises `RuntimeError` for a forced, unavailable native backend, and
the Python preprocessing caller has a defensive fallback. Derive a report
reason from the actual condition after fallback and eligibility checks. Keep
the helper's `test_error:<exception text>` diagnostic internal. [Rust coercion](../../src/metroliza/native/group_stats_coercion/src/lib.rs) [Python bridge](../../src/metroliza/native_bridges/group_stats_native.py) [Fallback](../../src/metroliza/analytics/group_stats_tests.py) [Finite eligibility](../../src/metroliza/analytics/group_analysis_service.py) [Exception string](../../src/metroliza/analytics/group_stats_tests.py)

The distribution fit bridges supply optional fitted parameters and numerical
primitives, including NLL, AIC, BIC and AD/KS statistics. Candidate flags describe
conditions such as empty or non-finite samples, unsupported candidates, invalid
parameters or a failed computation. A missing forced metrics kernel can also
yield `ERROR_UNSUPPORTED_DISTRIBUTION`, so Python needs the call context before
assigning a reason. Apply the existing Python fallback and map any remaining
unavailable value from the resulting condition. Keep raw flags, native candidate
names and exception text internal. Python's fit service handles candidate
selection and exits early for fewer than three observations in this fixture.
Severity and recovery for other conditions need their own evidence. [Candidate bridge](../../src/metroliza/native_bridges/distribution_fit_candidate_native.py) [Unavailable kernel](../../src/metroliza/native_bridges/distribution_fit_candidate_native.py) [Parameter fallback](../../src/metroliza/native_bridges/distribution_fit_candidate_native.py) [Rust metrics](../../src/metroliza/native/distribution_fit_ad/src/lib.rs) [Python metrics fallback](../../src/metroliza/analytics/distribution_fit_service.py) [Fit sample gate](../../src/metroliza/analytics/distribution_fit_service.py) [Python selection](../../src/metroliza/analytics/distribution_fit_service.py)

Compiled Python/Rust parity remains pending.
Compare the same fixture in confirmed Python and compiled runs for exact status,
reason codes, severity, recovery, row identity, ordering and unavailable values.
Use the fixture's numeric tolerance for finite values. Cover each reached native
boundary with confirmed backend execution. This low-sample fixture exits before
candidate fitting, so separate synthetic cases are needed to verify that
boundary. [Fixture tolerance](../../tests/test_1089_acceptance_analytics.py) [Native qualification](../project/architecture.md#8-native-architecture)
