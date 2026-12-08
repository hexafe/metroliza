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

Derive identity from the source/report/row provenance and the accepted grouping
rules. Keep display names as presentation metadata. For compatibility, carry the
existing row order, numeric tolerances and parser provenance through migration.
Declarative profiles report their declared plugin version in `ParseMetaV2`.
The proposed replay record also binds the inspected source digest to the exact
revision of the profile used for the run, using a digest of the profile definition.
Replaying with a different revision requires revalidation before comparing results.

The measurement projection, database schema, presets, recipe format and analysis
method versions evolve independently. A persisted analysis run binds the relevant
versions in its provenance. Consumers can validate that combination before replay.
Native engines receive validated numerical arrays and return method/result data.
Keep source tokens, exclusions, and structured diagnostics at the Python
boundary. Conformance must compare the same eligible rows and grouping.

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
header/axis identify the sample and characteristic in that scope. A stored edit can change the
current value without changing the imported source state or unit. Tolerance status stays independent.

Resolve the following before approving wider migration under #915.

- Establish authoritative CMM body-column layouts for missing and invalid values
  before adapting the specialized CMM extractor and writer. The characterized
  plain text can hide which source cell was blank. [#912 parser evidence](https://github.com/hexafe/metroliza/issues/912#issuecomment-7289505898)
- Confirm whether stored edits and source observations need separate units when edits are allowed.
- Select the persisted analysis configuration identity and schema evolution rules
  for runs. The current presets capture requested settings, and replay also needs
  effective grouping, source revisions, eligible rows and method versions.
- Define report-ready result fields for values, warnings, assumptions, validation
  severity and recoverability. Specify error and version mapping at the Python and
  Rust boundary, with deterministic order and parity on the accepted fixture.
