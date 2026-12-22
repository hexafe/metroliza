# Changelog (for end users)

## 0.8.0-dev.14 — current version

### New features

- Update the built-in Python to 3.14 and fix known security issues in several libraries.

### Behavior changes

- Keep analysis history, workspaces and recipes saved by earlier versions valid after the Python update.

### Migrations

The changelog lists no migration steps for this version.
No migration is required for Group Comparison or BOM Manager. Both remain available. Proposals to retire the legacy worksheet API and move BOM Manager to a separate tool are under review. Final decisions will be announced in the release notes. Use Group Analysis in Reports for new comparisons. Keep your BOM database. You can export JSON with metroliza.app.legacy_bom_export.

### Known limitations

The online manuals need access to GitHub.
On Windows drives that use ReFS, saved history and recipes from earlier versions can look outdated and need a new check.

### Manual gates

Release qualification checks startup and core workflows on a clean Windows machine using the exact package.

## 0.8.0-dev.13 — previous development version

- Run Reports analysis from the command line or a watched folder, reopen complete workspaces with their run history, compare results with approved baselines and share verifiable evidence bundles.
- Group Analysis shows pooled statistics, capability details and each warning on its own row; effect-size intervals after the first pair and adjusted distribution-test results can differ from earlier builds, while the first pair and the overall interval stay the same.

## 0.8.0-dev.12 — previous development version

- Continue by keyboard from the visible status when an offline Reports chart fails.
- Preserve distribution ranking when using native batch fitting.

## 0.8.0-dev.11 — previous development version

- Reconnect moved files when reopening a Reports workspace.
- Check report sources and inspect saved projects from the command line.
- Open contextual help from Reports, Production analytics, Realtime Monitor and CSV Summary.

## 0.8.0-dev.10 — previous development version

- See the startup splash while the Windows portable EXE unpacks.

## 0.8.0-dev.8 — previous development version

- Run recipes across several CSV files and see the expected Excel and HTML outputs before starting.
- Keep compatible CSV settings after a reload and preserve report corrections during another review.
- Find older alarms, tell when local production data was updated, and see the monitor's saved position.
- Save and reopen a Reports workspace, restore database copies, and package local analysis results for offline use.

## 0.8.0-dev.7 — previous development version

- Fix explicit sample selection in the parser profile validation, install and repair commands.
- Keep the Home recipe shortcuts, review layout and progress reset from the previous development build.

## 0.8.0-dev.6 — previous development version

- Pin built-in and saved recipes directly on Home and choose their order.
- Open recipe forms before loading execution services.
- Review report metadata in a larger, filterable table that highlights items requiring attention.
- Use Enter to open the selected recipe and get pointed to missing inputs before starting.
- Return to the active recipe from Home and open its verified result files or containing folder.
- Save CSV recipes once their settings are ready and start Realtime Monitor setup from a single primary action.
- Append to an existing database and export reports from the chosen folder to Excel.

## 0.8.0-dev.5 — previous diagnostics version

- Preserve detailed local bug reports and output-publication checks from the previous diagnostics source version.
- Qualification update. Analysis and export results retain their existing contract.

## 0.8.0-dev.4 — previous diagnostics source version

- Preview and copy detailed local bug reports with closed request options, technical build facts and safe failure stages.
- Keep confidential input data and free text excluded. Verify published output presence and preserve the last complete analytics output when staging fails.

## 0.8.0-dev.3 — previous diagnostics source version

- Extend local bug reports to selected, predefined actions across application modules with bounded activity history and boolean options.

## 0.8.0-dev.2 — previous diagnostics source version

- Generate a local bug report with a bounded activity history and selected options; input data, paths, names and configuration values are excluded.
- Match closed report codes to a predefined scenario and check its workflow with synthetic data; this validates a reference workflow, not the user's incident.

## 0.8.0-dev.4 — previous recipe version

- Allocate a fresh package identity after the global inventory found an earlier diagnostics package already using `0.8.0-dev.3`.
- Keep the qualified recipe implementation unchanged and retain earlier EXE/ZIP bytes and receipts with their original source identities.

## 0.8.0-dev.3 — previous recipe qualification candidate

- Wait for visible recipe controls before qualification form captures and Start.
- Keep the existing Home command-center checks aligned with the added recipe launchers.
- Preserve the earlier `0.8.0-dev.2` EXE/ZIP bytes and qualification receipts under their original identity.

## 0.8.0-dev.2 — previous development candidate

- Add local report recipe quick flows, private revision-safe storage and a shared execution view.
- Capture supported analysis settings and configure larger typed flows with dates, groups and outputs.
- Add CSV/XLSX and Industrial cache adapters using the existing computation services.
- Preserve previous outputs, cooperative cancellation and runtime-only diagnostic correlation.
- Source validation, CI, Windows package qualification and PO acceptance remain separate gates.

## 0.8.0-dev.1 — previous development version
- Adopt development package versions `dev.N`, frozen candidates `rc.N` and accepted stable scope `0.8.0`; the actual build date is recorded separately.
- Keep earlier `2026.09rc1(261119)` packages, identifiers and receipts as history; this naming transition does not rename or requalify their bytes.
- Reserve `1.0.0` for both a complete external-LLM parser authoring package and fully unified, complete reports, with the existing issue contracts and release gates retained.
- This versioning change does not by itself claim new functionality, a qualified new Windows package or private/manual acceptance. See [versioning policy](docs/project/versioning_policy.md).

## 2026.09 RC1 (build 261119) — previous delivered build
- Main Reports HTML dashboards retain complete long measurement labels while bounding generated asset names.
- Export failures report a safe stage, original operating-system error codes and next action without exposing paths or measurement details.
- Workbook, realtime dashboard, saved-cache and analytics exports use short working filenames while keeping the output name you choose.
- Return or Enter searches CSV filter values without applying the draft; use Apply or Ctrl+S to commit it.
- Compact CSV grouping wraps long hints, keeps paging controls together and makes footer actions reachable with Tab.
- Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace.
- Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys.
- After import, keep per-report saved, skipped and failed results in view, then review again before importing more.
- Filter dialogs show hidden selection counts; groups have explicit column and member controls.
- Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated.
- Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages.
- Industrial Data shows source setup, access checks, cache readiness and the next available action.
- Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review.
- Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints.
- Help opens manuals pinned to this build, including the shared keyboard reference.

## 2026.09 RC1 (build 261115) — superseded candidate build
- Return or Enter searches CSV filter values without applying the draft; use Apply or Ctrl+S to commit it.
- Compact CSV grouping wraps long hints, keeps paging controls together and makes footer actions reachable with Tab.
- Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace.
- Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys.
- After import, keep per-report saved, skipped and failed results in view, then review again before importing more.
- Filter dialogs show hidden selection counts; groups have explicit column and member controls.
- Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated.
- Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages.
- Industrial Data shows source setup, access checks, cache readiness and the next available action.
- Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review.
- Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints.
- Help opens manuals pinned to this build, including the shared keyboard reference.

## 2026.09 RC1 (build 261114) — superseded candidate build
- Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace.
- Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys.
- After import, keep per-report saved, skipped and failed results in view, then review again before importing more.
- Filter dialogs show hidden selection counts; groups have explicit column and member controls.
- Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated.
- Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages.
- Industrial Data shows source setup, access checks, cache readiness and the next available action.
- Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review.
- Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints.
- Help opens manuals pinned to this build, including the shared keyboard reference.

## 2026.09 RC1 (build 261113) — superseded candidate build
- Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace.
- Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys.
- After import, keep per-report saved, skipped and failed results in view, then review again before importing more.
- Filter dialogs show hidden selection counts; groups have explicit column and member controls.
- Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated.
- Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages.
- Industrial Data shows source setup, access checks, cache readiness and the next available action.
- Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review.
- Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints.
- Help opens manuals pinned to this build, including the shared keyboard reference.

## 2026.09 RC1 (build 261112) — historical source build
- Help menu entries open the manuals that match this version, without any setup.
- The Windows download is one ZIP. Extract all of it and start the EXE; the build identity file and the third-party notices folder sit next to the EXE.

## 2026.09 RC1 (build 261029)
- Exporting to an existing workbook asks you to Save a copy (the default, such as `name (2).xlsx`), Replace, or Cancel; a workbook open in Excel is not overwritten.
- Report metadata enrichment now reports canceled, failed, and skipped reports instead of showing a green 100% completion.
- Opening an existing `.sqlite`, `.sqlite3`, or `.DB` database keeps the exact file you selected.
- Copy to checked shows how many hidden values will be copied and existing values overwritten, and you can undo the change.
- Searching filter choices keeps selected headers; All and specific values cannot be selected together, and a From date later than To is blocked.
- Renaming a group to an existing name is rejected, and Create-or-add uses the last active pane.
- Modify Database accepts an unambiguous decimal comma and shows the interpreted value before saving; invalid numbers are blocked and all changes are saved together or none are saved.
- Mapping CSV import previews Added, Replaced, and Unchanged entries and imports only new entries by default.
- CSV Summary requires Enter to apply a filter before assigning matching rows, keeps groups when Apply makes no changes, and keeps the manual limits of metrics you deselect and select again.

## 2026.09 RC1 (build 261020)
- Much faster start on Windows: the app unpacks once per version into the local app data folder; later starts open the main window in about a second.
- Smaller download: unused OCR acceleration (OpenVINO), video and software-OpenGL components are no longer bundled.
- Fast report import is about 2.5 times faster.
- After review, report metadata (reference, part name, sample number, date) is read automatically into the import table; you can correct values, run OCR for selected reports, and your corrections always win.
- The dark theme is applied correctly at start-up.
- The splash screen closes as soon as the main window is visible.
- A missing or damaged program file is repaired automatically, or the message names the affected file and what to do.
- Modify Database opens instantly and filters quickly on large databases, and uses far less memory.
- Excel export (Main plots) is about twice as fast and uses much less memory; Extended plots and CSV Summary exports are faster; the output is unchanged.
- The filter window opens instantly, loads its choices in the background and reuses them while the database is unchanged.
- Canceling an export right after it starts stops at once, without loading all measurements first.
- Creating an analysis in CSV Summary works after applying groups to Industrial Data, and a renamed default group is kept in the dashboard and workbook.
- Industrial Data temporary storage shows how many rows were fetched, and opening CSV Summary for different sources no longer makes the temporary file grow each time.
- Import reads each report file fewer times, which helps most with large reports.
- Importing reports on Windows saves them to the database much faster: the database is written through to disk every few seconds instead of after every report. After a sudden power loss during an import, re-running the import adds any reports from those last seconds.
- Multi-page reports in very large imports (more than 2048 reports at once) are read the same way as other imports, without extra measurement groups at page breaks
- Extended plots export uses several processor cores in the Windows app.
- Metadata you clear before import stays empty, also after background metadata enrichment.

Also in this release candidate (first published as build 260927):
- A refreshed Windows workspace brings report review, selected PDF import, analysis, and export together.
- Completed imports remain in SQLite and can be reopened without duplicating saved measurements.
- Numeric filters and grouping agree between the table, analysis, and workbook output.
- Excel chart titles and series names preserve literal report text.
- Reports follow the selected app theme, including changes made while the app is open.
- Reports with missing reference metadata remain exportable; Group Analysis identifies omitted rows instead of treating them as a shared reference.
- Supervised runs retain private incident reports that can be previewed and exported from the Help menu.
- Canceling active work protects completed database and workbook output.

## 2026.06 RC2 (build 260711)
- Parser selection now validates and atomically refreshes plugin generations,
  recognizes report families from decoded measurement rows rather than file
  names, retries transient inspection failures, and rejects ambiguous or empty
  parser results before database writes.
- Large Google Sheets conversions now use bounded resumable chunks, retry transient failures, and clean up created Drive files when cancellation or validation prevents a usable result.
- Parser profile installs and reloads now publish one locked generation at a time, so concurrent imports never observe half-written profile or approval state.
- Realtime dashboard refreshes now read one consistent SQLite snapshot, batch related lookups, bound timeline rows before joins, reject stale source-health updates, and preserve intentionally cleared context or segment fields.
- CSV Summary group edits now use an isolated session-local assignment store, avoiding source-table pollution and database-lock failures when multiple dialogs or previews are active.
- Packaged release artifacts now carry a generated Python/Rust dependency inventory, visible third-party notice sidecars, and a hash manifest for release review.
- Legacy Group Comparison worksheet and BOM Manager entry points now emit deprecation notices while remaining compatible for this release window.
- Excel and industrial workbook exports now keep imported formula-like and URL-like text literal, preventing source data from becoming active workbook formulas or links.
- Google OAuth tokens now use an atomic private application file, exclude client secrets, reject symlink targets, and migrate legacy local tokens only after a secure write succeeds.
- HTML and realtime dashboards now publish atomically, same-path HTML exporters serialize generation cleanup, private session output is used where appropriate, and the last complete generation survives publication failures.
- Parser resolution now reuses one bounded source inspection, rechecks source content before persistence, preserves approved multiline report fields while capping declarative regex work, and stores bounded provenance instead of duplicate parse trees.
- Report paths, typed membership filters, report identifiers, tabular numeric shadows, and measurement summaries now preserve stricter ownership and data-integrity invariants.
- CMM import now processes a valid final line without requiring a trailing newline and rejects empty parses without recording a successful fingerprint.
- Realtime industrial sync now stages streamed rows until atomic promotion, reclaims only stale heartbeat-leased staging at startup, quarantines permanent poison events, and keeps source health current even when no rows arrive.
- Realtime timestamps now use fixed-width UTC storage with explicit source timezones, detector inputs and identifiers are validated strictly, and legacy pickle model loading is disabled without deserialization.
- Realtime polling now atomically commits samples, stream events, and monotonic compare-and-swap offsets without stale failures overwriting newer progress; supports bounded multi-chunk catch-up and allowed lateness; and validates replay order before writing bounded batches.
- Realtime shutdown now waits for database workers before removing session files, and test isolation guards prevent module-scope Qt stubs from contaminating later tests.
- Packaging now distinguishes required and optional runtime assets, while CI scans short and cross-format credential assignments and uses an expiring Bandit baseline to turn new security findings into blocking failures.
- CSV Summary and Excel inputs now use one consistent local row store, keeping large files responsive while avoiding extra data copies.
- CSV Summary filters, grouping, and dashboard preparation can stream selected rows in smaller batches, reducing memory pressure on large tables.
- Grouped metric summaries now calculate directly from stored rows, so large CSV Summary analysis spends less time preparing intermediate tables.
- Export and industrial analytics paths now share lighter table helpers, improving stability when optional spreadsheet packages are unavailable.
- Parser and report data paths now use clearer reusable row-query contracts for filtering, counting, and streaming report-backed results.
- Magic filter expressions now accept field names and AND, OR, IN, and NOT IN wording in any letter case, including shorthand ranges.
- Industrial Data now opens cached rows in CSV Summary from indexed local metadata, so filter lists and simple grouping previews respond faster on large production caches.
- Industrial Data workbook export can now include raw cached data directly without first loading the full cache into the interactive table.
- Industrial export filters now apply consistently to cached and live exports, including additional production-field filters entered in the filter dialog.
- Industrial cache updates now refresh same-session filter lists more reliably, even when rows and production field values change within the same second.
- Industrial Data now clears abandoned temporary tabular views before preparing a new cache handoff, keeping long sessions lighter.
- Large SQL fetches now report saved rows clearly when rows were already streamed before a later read or save warning occurs.
- Realtime monitoring now reloads only newly inserted sample rows for anomaly review, keeping polling cycles quicker as monitoring history grows.
- Realtime diagnostics now keep source status messages more specific when a polling or dashboard refresh step fails.
- Realtime Industrial Monitoring now has a separate foundation for append-only samples, signal definitions, stream offsets, explainable anomaly events, replay, and dashboard review.
- Deterministic anomaly detectors now cover specification limits, warning limits, IQR fences, MAD robust z-score, rolling z-score, and stale-source checks with operator-readable explanations.
- Realtime polling now uses generated bounded queries, cursor offsets, chunk limits, safe diagnostics, and offset advancement only after local persistence succeeds.
- Industrial Data fetches can now save rows into the local cache while large guided or SQL reads are still running, with clearer progress for saving rows, refreshing links, and updating summaries.
- Industrial Data can now run the same guided filters or SQL query across checked production sources, then report one batch result for all successful and failed sources.
- Industrial source setup now accepts copied CSV headers or an approved all-columns marker when a reviewed table or view is allowed to expose simple columns.
- SQL query work now has a larger editor with a preview table for reviewed production queries before fetching rows.
- Realtime Industrial Monitoring now opens a configurable monitor dialog with source checkboxes, polling interval and timeout settings, bounded row limits, raw or aggregated dashboard mode, status, diagnostics, and dashboard output controls.
- Realtime source selection now keeps disabled production sources out of polling and separates saving one source from intentionally applying settings to all checked sources.
- Realtime Industrial Monitoring can now import the shared production source YAML file, reload source changes, and open the shared source editor from the monitor.
- Realtime dashboard snapshots now refresh in the background after polling, and Open Dashboard queues safely when a refresh is already running.
- Interactive HTML dashboards can now find points by TraceCode, record key, series, axis value, or point details, then save browser-local point marks without changing source data.
- Realtime dashboard review still works without selecting a Metroliza report database first; the app uses a temporary session SQLite store unless a persistent database is selected.
- Synthetic realtime fixtures and replay validation are available for pre-live testing without a production database.
- Optional advanced anomaly tooling stays separate from normal app startup, so standard users do not need extra ML packages.
- Industrial diagnostics now redact nested credentials, URI passwords, token-like fields, and raw SQL text from operator-facing status and persisted diagnostics.
- CMM parser probing now uses marker-based confidence so generic PDFs no longer look like perfect CMM report matches.
- CMM report import now rechecks encoded PDF page text before rejecting valid reports whose markers are hidden in compressed PDF bytes.
- Parser plugin handoff packages now have stronger tests that require local API contract content and small step-by-step prompts for LLM-assisted plugin work.
- Realtime rollout docs now include operator concepts, production safety checks, synthetic replay evidence, source lag review, and rollback steps.
- The About dialog now stays focused on the duck animation, version, author, and GitHub project link.

## 2026.05 RC5 (build 260612)
- Saved report updates are safer if a database write fails partway through.
- HTML dashboard-only exports now report a failure instead of success when dashboard creation fails.
- CSV Summary filters and multi-file exports behave more consistently across regular and large-file paths.
- Packaging, startup timing, and performance checks now fail when required release evidence is missing.
- Parser profiles can now be prepared from **Tools > Parser profiles...** for new supplier report templates without writing Python code.
- Parser profile handoff folders now include self-contained LLM contracts, small step-by-step prompts, and a manifest so local or inexpensive models can complete profiles with less context.
- Parser profile workflows now include package integrity checks, profile validation evidence, diagnose output, repair-prompt generation, and install actions in the app and CLI.
- Parser handoff instructions now require expected results for every parsed approval row and include a privacy-redaction checklist for external LLM use.
- CSV and Excel parser profiles are now discovered by normal report import, and parser persistence failures are isolated to the failed file instead of stopping the batch.
- Advanced generated parser plugins now persist `ParseResultV2` output through Metroliza's existing SQLite repository path, so generated parsers feed CSV Summary, filtering, grouping, exports, and dashboards consistently.
- Google Sheets export now checks converted workbook tabs and warns when a local Excel fallback should be used.
- Canceling long parsing, export, and metadata tasks is more reliable from progress windows.
- Dashboard plot visuals can now be customized.
- CSV Summary dashboards can turn very large group point layers into static images automatically, with thresholds still adjustable in Dashboard interactivity.
- CSV Summary and Export dashboard visual settings now focus on per-element styling instead of one shared opacity control.
- CSV Summary can auto-create one group per selected CSV file name without adding a POPULATION group.
- CSV Summary dashboards can render dense POPULATION background layers as static images while keeping smaller groups interactive.
- CSV Summary static POPULATION layers now remain visible when all selected rows belong to POPULATION and no random sampling is needed.
- Oznak Check access no longer requests a reference column unless reference filtering is configured.
- Industrial data sync can fetch by filters, row limits, or explicit fetch-all confirmation, then analyze cached rows through the CSV Summary tools.
- Industrial data now presents Oznak access as fetch-to-cache first, then opens cached source rows in CSV Summary for filtering, grouping, dashboards, and optional workbooks.
- Industrial data dashboards can group and filter by fetched columns plus source, so rows from multiple production databases stay traceable.
- Industrial SQL recipes now reject read-lock/write-output `SELECT` forms, and fallback SQL fetches stream rows into the local cache in chunks for large fetch-all operations.
- Industrial-only temporary caches no longer create report-link schema unless an opened Metroliza report database is the active target.
- Guided Industrial source setup now uses simple table/view identifiers for pinned Oznak compatibility; schema-qualified access belongs in SQL recipes or IT-provided views.
- Industrial Data and grouping release checks now include advisory benchmark probes for cache ingest, cache-to-CSV Summary handoff, static multi-group rendering, and high-cardinality grouping previews.
- Industrial data source switching now refreshes stored credentials for the selected source and rejects invalid column-list config values.
- Industrial data filters and cache refreshes now handle missing or removed production fields more predictably.
- CSV Summary and Export dashboards now use clearer run notes, image snapshot wording, and group comparison takeaways.
- CSV Summary now uses Edit groups for selected-reference comparisons and keeps dashboard rendering controls in Dashboard interactivity.
- Grouped Export runs now add standard group analysis to the HTML dashboard instead of adding extra workbook sheets.

## 2026.05 RC4 (build 260609)
- Parser profiles can now be prepared from **Tools > Parser profiles...** for new supplier report templates without writing Python code.
- CSV Summary can auto-create one group per selected CSV file name without adding a POPULATION group.
- CSV Summary dashboards can render dense POPULATION background layers as static images while keeping smaller groups interactive.
- CSV Summary and Export dashboards now use clearer run notes, image snapshot wording, and group comparison takeaways.
- Grouped Export runs now add standard group analysis to the HTML dashboard instead of adding extra workbook sheets.

## 2026.05 RC3 (build 260519)
- CSV Summary and Export grouping filters now apply after pressing Enter, keeping large row sets responsive while typing.
- Export grouping filters now narrow Reference and Parts lists without hiding existing groups.
- CSV Summary can assign all rows matching the active filter, including rows outside the visible page.
- HTML dashboard annotations for limits and means stay visible on Plotly charts.
- Interactive histogram legends and overlays now use clearer names and percent-axis scaling.

## 2026.05 RC2 (build 260517)
- CSV Summary can load multiple CSV files and handles large CSV files more reliably.
- CSV Summary filters and grouping stay in sync with the loaded data, including date filters and numeric-looking group names.
- Grouped statistics now compare groups overall and pair-by-pair instead of showing only separate group summaries.
- HTML dashboards use clearer grouping labels and smaller datapoints for large datasets.
- Oznak integration can fetch and export industrial database data directly without selecting a Metroliza database first.
- Database credentials can be remembered locally after a successful Oznak export.
- Export, parsing, filtering, and grouping screens fit more cleanly in compact windows.

## 2026.05 RC1 (build 260512)
- CSV Summary revamp.
- Oznak integration: connect and fetch data from industrial databases.
- UI revamp.

## 2026.04 (build 260421)
- Re-running parsing on an existing database refreshes older CMM report rows so OCR header metadata can replace filename-only values.
- Packaged builds include OCR model files so the executable does not depend on runtime model downloads.
- HTML dashboard histograms now use the same bin range as the workbook/native histogram snapshots.
- Plotly scatter and trend views show points only, without connecting lines between samples.
- Metric sections include return buttons back to the dashboard jump list, and grouped metrics return to Group Analysis.
- Dashboard documentation now describes the richer report metadata panel shown beside summary charts.
- Filtering now uses tabs and grouped sections for Measurement, Report metadata, and Source so the dialog stays compact and fits laptop screens.
- Filter choices refresh report metadata views before loading, preventing stale-view measurement ID errors.
- Report-scoped filters are translated safely back to measurement export rows when export data is loaded.

## 2026.04rc2(260415)
- Export setup is more compact on smaller laptops and keeps the main choices visible in one window.
- Database, Excel, filter, and grouping rows fit more cleanly, even when file paths are long.
- Advanced export settings are collapsed by default, so routine exports need less scrolling.
- Filters and grouping use clearer in-dialog actions, and dependent options only appear when they apply.

## 2026.04rc1(260414)
- Group Analysis exports are easier to review during routine checks.
- Standard exports now place grouped-analysis plots on a separate `Group Analysis Plots` sheet so the main results sheet stays cleaner.
- Grouped comparison and capability summaries are shown more consistently across the workbook.
- When a capability confidence interval cannot be shown from a small sample, the worksheet now says so clearly.
- Group Analysis help text and in-app release notes were refreshed for faster non-technical reading.

## 2026.03rc3(260329)
- Faster export/report generation.
- Export setup usability improved, with fewer layout/clipping issues at common window sizes.
- Saved export presets load more reliably for repeat export workflows.
- Updated Group Analysis sheet presentation improves readability and metric-by-metric comparison flow.
- Added optional HTML dashboard output with extended plots and group analysis, when selected.

## 2026.03rc2(260322)
- Group Analysis is now the main release focus, with the grouped export presented as the primary worksheet for comparing groups metric-by-metric.
- Expanded user manuals now cover Group Analysis reading order, plain-English interpretation, and the surrounding export workflow more clearly for end users.
- The Group Analysis manual set now more explicitly supports non-technical readers who need to understand adjusted p-values, effect size, Delta mean, and caution notes.
- Existing grouped-analysis, chart-readability, and capability-safeguard improvements remain part of the current release-candidate baseline.

## 2026.03rc1(260319)
- Completed the parser module naming cleanup: parser imports now use canonical snake_case modules only, and legacy CamelCase parser shims were removed.
- Histogram table polishing improved readability and visual consistency in end-user reports/exports.
- Grouping analysis prototype v2 was added to extend grouped-data analysis workflows.
- Histogram dashboards and chart layouts were improved for readability (cleaner side tables, taller rows, clearer title/x-axis visibility).
- Capability reporting now includes confidence intervals in rendered analytics/exports for better statistical interpretation.
- Low-sample safeguards were added for capability and distribution-fit metrics to reduce overconfident conclusions.
- Capability labels are clearer by spec type (`Cp/Cpk`, `Cpu`, `Cpl`), and symbol-rendering issues in chart labels were fixed.
- Added observed-vs-estimated NOK discrepancy warnings to highlight practical quality gaps.
- Group names can be renamed instantly via double-click in the group list.

## 2026.02 (build 260223)
- Performance improvements during report generation.
- Additional stability improvements in export and grouping flows.

## 2026.02 (build 260216)
- Bug fixes and improved module interoperability.

## 2024.02 (build 240225)
- Added the first CSV Summary module version.

## 2024.02 (build 240218)
- First public release.
