# Measurement and analysis model

**Status:** proposed for [#915](https://github.com/hexafe/metroliza/issues/915).
Acceptance precedes migration of additional consumers.

Keep the typed parser, storage and analysis boundaries separate. Use the
existing representations at those boundaries and convert explicitly between
them. DataFrames remain useful inside analytical implementations. SQLite rows
retain the accepted database format.

| Boundary | Proposed canonical representation | Migration seam |
| --- | --- | --- |
| Source and parser output | [`ParseResultV2` and `ParseMetaV2`](../../src/metroliza/parsing/parser_plugin_contracts.py), with parser/version, report identity and source digest binding | The [V2 persistence adapter](../../src/metroliza/parsing/parse_result_v2_persistence.py) owns the conversion to repository rows. It keeps row order, block identity, original tokens and line references. |
| Persistent report and measurement | [`CanonicalReportMetadata`](../../src/metroliza/reports/report_metadata_models.py) and the [versioned Reports schema](../../src/metroliza/reports/report_schema.py) | Repository queries project stored rows to a named analysis input. Tolerances and status codes remain distinct from measurement availability. |
| Selection and configuration | [`FilterState`](../../src/metroliza/shared/filter_state.py), stable [Reports grouping rules](../../src/metroliza/reports/report_grouping_rules.py), and [`ExportRequest`](../../src/metroliza/exporting/contracts.py) | Reuse the saved filter, grouping and recipe wire versions. Resolve group membership before computing statistics. |
| Analytical result and reports | The [shared Group Analysis result](../../src/metroliza/analytics/group_analysis_service.py) and [`ReportExportScope`](../../src/metroliza/exporting/report_export_context.py) | Project structured results and provenance into GUI, workbook and dashboard views under [#917](https://github.com/hexafe/metroliza/issues/917), [#933](https://github.com/hexafe/metroliza/issues/933) and [#934](https://github.com/hexafe/metroliza/issues/934). |

One numeric field needs a finite value when available. A missing field has no
source value. An invalid field had a source value that failed validation.
Exclusion is a separate selection decision, with a reason, and can apply to an
otherwise valid measurement. Preserve these distinctions in an analysis input.
A reported out-of-tolerance status is an engineering result and can apply to a
valid, selected measurement. Preserve the declared unit. When the source lacks a
unit, represent it as unknown and require a known, compatible unit before
converting values across sources.

Derive identity from the source/report/row provenance and the accepted grouping
rules. Keep display names as presentation metadata. For compatibility, carry the
existing row order, numeric tolerances and parser provenance through migration.
Native engines receive validated numerical arrays and return method/result data.
Keep source tokens, exclusions, and structured diagnostics at the Python
boundary. Conformance must compare the same eligible rows and grouping.

Use the [synthetic Reports journey](../project/development_workflow.md#tier-2--subsystem-integration),
[parser persistence tests](../../tests/test_parse_result_v2_persistence.py) and
[curated edge fixtures](../../tests/fixtures/edge_fixture_manifest.md) to compare
existing and migrated behavior. The first typed consumer must cover a missing
measurement, a present invalid measurement, an excluded valid measurement,
unit identity and stable source/row provenance. Storage treatment for invalid
rows and the canonical unit representation still need a decision before those
expectations can be made part of the reference fixture in
[#912](https://github.com/hexafe/metroliza/issues/912).
