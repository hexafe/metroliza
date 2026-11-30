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

The current Reports parser measurement type and storage table have no unit
field. Add explicit unit representation in a later typed contract. Preserve
the declared unit when available, and require a known, compatible unit before
converting values across sources. Treat an unspecified unit as unknown in the
first typed consumer and in report labels. The policy for comparing or pooling
observations across sources with unknown units remains open. Resolve how to flag
or withhold those results before introducing the first typed analysis consumer.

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

Use the [synthetic Reports journey](../../tests/test_1089_acceptance_analytics.py),
[parser persistence tests](../../tests/test_parse_result_v2_persistence.py) and
[curated edge fixtures](../../tests/fixtures/edge_fixture_manifest.md) to compare
existing and migrated behavior. The existing dataset covers missing reference
metadata, selection exclusion, and publication. The SQLite persistence tests
cover explicit missing and invalid states, numeric eligibility and retained
row provenance. Source parsers still need to emit the states from actual report
input, and the specialized CMM writer needs to carry them through its own
persistence path. The first typed analysis consumer needs those parser fixtures,
selection exclusion and a decision on canonical units.
