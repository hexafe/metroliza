# Measurement and analysis model

**Status:** proposed for [#915](https://github.com/hexafe/metroliza/issues/915).
Acceptance precedes migration of additional consumers.

Keep the typed parser, storage and analysis boundaries separate. Use the
existing representations at those boundaries and convert explicitly between
them. DataFrames remain useful inside analytical implementations. SQLite rows
retain the accepted database format.

Two alternatives were considered. A shared DataFrame at every boundary would
leave types, units and provenance implicit. Replacing the parser, storage and
analysis models in one migration would tie unrelated version changes together
and make existing database compatibility harder to verify. Explicit adapters let
each contract evolve independently while keeping established formats readable.

| Boundary | Proposed canonical representation | Migration seam |
| --- | --- | --- |
| Source and parser output | [`ParseResultV2`](../../src/metroliza/parsing/parser_plugin_contracts.py), with parser provenance in `ParseMetaV2` and report identifiers in `ReportInfoV2` | The [V2 persistence adapter](../../src/metroliza/parsing/parse_result_v2_persistence.py) binds the inspected digest when it receives a `SourceInspectionContext` and builds the persisted report identity. It keeps row order, block identity, original tokens and line references. |
| Persistent report and measurement | [`CanonicalReportMetadata`](../../src/metroliza/reports/report_metadata_models.py) and the [versioned Reports schema](../../src/metroliza/reports/report_schema.py) | Repository queries project stored rows to a named analysis input. Tolerances and status codes remain distinct from measurement availability. |
| Selection and configuration | [`FilterState`](../../src/metroliza/shared/filter_state.py), stable [Reports grouping rules](../../src/metroliza/reports/report_grouping_rules.py), and [`ExportRequest`](../../src/metroliza/exporting/contracts.py) | `FilterState` and `ExportRequest` are in-memory contracts. Reuse the versioned [filter presets](../../src/metroliza/ui/report_filter_presets.py), [grouping presets](../../src/metroliza/reports/report_grouping_rules.py) and [recipe definitions](../../src/metroliza/recipes/contracts.py) for persistence. Resolve Reports rule membership at report level before computing statistics on eligible rows. |
| Analytical result and reports | The payload from [`build_group_analysis_payload`](../../src/metroliza/analytics/group_analysis_service.py) and [`ReportExportScope`](../../src/metroliza/exporting/report_export_context.py) | Project structured results and provenance into GUI, workbook and dashboard views under [#917](https://github.com/hexafe/metroliza/issues/917), [#933](https://github.com/hexafe/metroliza/issues/933) and [#934](https://github.com/hexafe/metroliza/issues/934). |

The first typed analysis input should distinguish a finite value, an absent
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
Selection also keeps its own meaning. Record a row excluded by selection with a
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

Treat the stored label as source evidence. A future typed analysis consumer must
establish compatible units before combining or converting observations from
different sources. The unit vocabulary, aliases, conversion precision and handling
of unknown or incompatible units in comparison results are open. This slice
carries unit provenance through the supported parser write path. The current
Reports query, workbook, dashboard and statistical calculations continue to use
the accepted #912 projection.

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
dashboard report group sample sizes of two and one. The one-observation pairwise
control retains `insufficient_n` and an empty p-value. [#912 disposition](https://github.com/hexafe/metroliza/issues/912#issuecomment-7298411751)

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
- Define report-ready result fields for values, warnings, assumptions, validation
  severity and recoverability. Specify error and version mapping at the Python and
  Rust boundary, with deterministic order and parity on the accepted fixture.
