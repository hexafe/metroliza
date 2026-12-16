# Group Comparison and BOM Manager decision record (#956)

Status: Proposed — awaiting product-owner approval

Owner: Product Owner

Last reviewed: 2026-12-15

## Decisions requested

| Surface | Recommendation | Rationale and condition |
| --- | --- | --- |
| Legacy Group Comparison worksheet API | **Remove after migration.** | Reports already computes group statistics and pairwise evidence through Group Analysis. The old writer duplicates analysis and formatting, and no active export calls it. First confirm that external scripts and spreadsheet consumers can move off its specific layout, matrices and cell addresses. |
| BOM Manager | **Extract the editor to a separate tool.** | People maintaining assemblies may need to edit parent links. Reports has no dependency on that hierarchy and the JSON transfer is read-only. Require a named maintainer and prove the extracted editor can reopen a copy with the same IDs and relationships before retiring anything in Metroliza. |

Keep both surfaces and their readers available until a decision and migration have been approved.
Neither recommendation authorizes removal. **Final supported version/date: TBD** for each.
The [versioning policy](versioning_policy.md#adopted-product-versions) requires an explicit migration
decision for breaking changes and sets no sunset for either surface. The 2026.06 RC2 notice dates
deprecation. Neither that date nor the current release target is a deadline.

## Inventory and evidence

Inventory base: dev `79a82514b356ba7c494c72a2ae1bf1b5df9bdf13`. The #956 history contains
`e1981481` (#1356), the source-only BOM export and recovery instructions. This inventory measures
repository dependencies. External Python callers, installed databases and workbook consumers
cannot be counted from the repository. No production data or usage telemetry was consulted.
Paths below are relative to `src/metroliza/` unless prefixed with `modules/` or `tests/`.

### Legacy worksheet

- **Callers.** No menu, dialog, preset or live Reports worker requests the legacy sheet.
  The disabled call in `exporting/export_data_thread.py` has no runtime effect. Explicit callers
  use `prepare_group_comparison_payload` and `write_group_comparison_sheet` in
  `exporting/export_group_comparison_writer.py`. The former consumes grouped rows, optional
  characteristic aliases and a correction method (default Holm). It uses `hexafe_groupstats`,
  comparison statistics and distribution shape helpers. The latter writes summaries, pairwise
  rows, matrices, interpretation and charts to a supplied worksheet. Existing XLSX files are
  finished outputs. No workbook rewrite or reimport of the old sheet is required on upgrade.
- **Replacement.** Reports → Export → Grouping supplies assignments to
  `exporting/report_group_analysis.py` and `analytics/group_analysis_service.py` (#933).
  Check the reference scope, sample sizes, pairwise results, corrections and warnings.
  `ExportDataThread._write_group_analysis_outputs` sends the result to
  `charts/export_html_dashboard.py` (#937, **Group comparison**, anchor `group-analysis`).
  With a companion dashboard, manual grouping puts analysis there and rule descriptors also
  produce **Group Analysis** tables in XLSX. Workbook-only callers can request Group Analysis.
  Keep old workbooks if automation relies on their exact cells. The dashboard section, Export
  preview, Help link and Industrial Analytics group comparisons remain current features.
- **Evidence.** `tests/test_export_group_comparison_sheet.py` covers aliases, matrices, warning
  and persisted legacy XLSX. `tests/test_934_closure_metric_inventory_and_pooled_scope.py`
  exercises the distribution display helper. `tests/test_analytics_exporting_boundary.py`
  accounts for the writer's analytics dependencies. `tests/test_export_data_thread_group_analysis.py`,
  `tests/test_report_grouping_rules.py` and `tests/test_phase4_integration_happy_path.py` check
  supported outputs and the absence of the old sheet. See the [Group Analysis guide](../user_manual/group_analysis/user_manual.md)
  and [historical XLSX plans](../archive/2026/feature-group-comparison-xlsx/README.md).

### BOM Manager

- **Callers.** `ui/bom_manager.py` exposes the standalone `BOMManager(database_path='bom.db')`
  window for Python callers. The [desktop inventory](../engineering/performance-boost-step2-flows.md)
  and [UI review](../engineering/ui-ux-review-2026-10/README.md) found no main-menu route.
  Users can list, add, edit and confirm deletion of rows and select parents by ID.
  Reopening now reads the six fields in one query and resolves parents by ID before any edit.
  If SQLite reports a busy or locked database during startup or refresh, **Try again**
  reloads the table and restores editing after a successful read. Missing fields or
  incompatible values disable edits and show recovery instructions. Neither Reports grouping nor measurement import, matching or export consumes this table.
- **Storage.** The default is relative to the caller's working directory. Callers may supply
  another SQLite path. Opening the editor can create the table. Prefer the
  [read-only export](../user_manual/modify_database.md#export-a-legacy-bom) for recovery.
  `reports.db` mediates editor reads and writes. The `bom` table has integer primary key
  `id`, text `product_reference`, `description`, `part_reference`, `part_description` and
  nullable `parent_id` referencing `bom.id`. No Reports workspace stores these rows.
  `app/legacy_bom_export.py` reads a snapshot including committed WAL changes and writes
  these six fields sorted by ID to a new UTF-8 JSON v1 file, preserving nulls. Retain the
  original database. JSON transfers metadata only and has no built-in editor or restore command.
- **Evidence.** `tests/test_bom_manager_parent_selection.py`, `tests/test_bom_manager_delete.py`
  and `tests/test_phase2_db_migration.py` cover editor behavior and database ownership.
  `tests/test_legacy_bom_export.py` covers source preservation, Unicode, relationships, WAL,
  collisions, invalid inputs, interruption and cleanup.

### Saved settings and import compatibility

| Contract | What survives and how failures surface |
| --- | --- |
| Export preference | `exporting/export_preset_utils.py` defines only `fast_diagnostics`, `full_report` and `html_dashboard_only`. Neither legacy name is a shipped preset ID. The dialog checks the file at load and before writing. It normalizes recognized IDs on open and retains extra keys. An unknown ID or unreadable file triggers a warning and defaults without a write. Apply or export replaces malformed preferences and saves the selected ID. A recognized legacy name survives verbatim in `legacy_selected_preset` (numbered if occupied). Writes use a temporary file beside the target and atomic replacement. See `tests/test_export_presets.py` and `tests/test_956_legacy_surfaces.py`. |
| Profiles, grouping and recipes (#935) | `ui/export_option_profiles.py` validates base presets in local INI and portable JSON profiles. It reads v1 and v2, preserves the current grouping when applying a v1 profile and writes v2. Invalid profiles are reported. `reports/report_grouping_rules.py` reads v1/v2 rule JSON with stable IDs, expressions and labels. `recipes/validation.py` rejects unsupported export preset bindings. Ordinary labels can contain legacy names. See `tests/test_report_preset_contract.py`, `tests/test_export_dialog_behavior.py`, `tests/test_report_grouping_rules.py` and `tests/test_recipe_contracts.py`. |
| Workspaces (#926) | `app/workspace_file.py` reads v1 locations/page, v2 grouping drafts, v3 portable paths, v4 Reports filter and v5 analysis/export settings. Desktop and CLI open legacy page references with a notice. Desktop shows Home and saves the original page string unchanged. Unknown v1 fields trigger a generic warning because saving drops them. Save a separate copy. Later schemas already reject unsupported fields and lossy export defaults. Inspection still reads only the envelope. See `tests/fixtures/workspaces/`, `tests/test_workspace_reopen.py`, `tests/test_workspace_lifecycle.py` and `tests/test_956_legacy_surfaces.py`. |
| Python aliases | `modules/export_group_comparison_writer.py` resolves directly to the writer. `modules/bom_manager.py` and `shared/bom_manager.py` each resolve directly to the UI owner. No copied globals, second registry or new adapters. Preserve module and callable identity, mutable Qt bindings and one deprecation warning per surface per process. The shim suite exercises both legacy entry points in process and checks import identity in a fresh interpreter. `tests/test_bom_manager_compatibility.py`, `tests/test_legacy_shim_compatibility.py` and `tests/test_directory_reorganization_architecture.py` guard the aliases and reduced import budgets. |

## Before any retirement

1. Record the owner's disposition and final supported version or date for each surface in
   [#956](https://github.com/hexafe/metroliza/issues/956) and the release policy. Update both
   notices, the [user guide](../user_manual/main_window.md#migrate-from-legacy-tools),
   [changelog](../../CHANGELOG.md) and in-app notes together. Keep the compatibility window
   open if dependencies remain unresolved.
2. On copies, compare a representative grouped export and any downstream formulas with the
   replacement. Verify BOM row counts, IDs, nulls and parent links against the source and test
   the successor's read/edit cycle. Reopen original files with the previous compatible version
   if checks fail. No automatic data conversion is part of this proposal.
3. At actual retirement, move still-relevant assertions to the successor first. Retire only
   obsolete writer/editor cases, alias expectations and historical UI instructions together
   with the approved surface. Preserve output, migration, rejection and recovery fixtures.
   Follow the [release checklist](../release_checks/release_candidate_checklist.md#6-product-and-data-integrity-smoke)
   for exact-package qualification. No retirement or package acceptance is recorded here.
