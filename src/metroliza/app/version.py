RELEASE_VERSION = "0.8.0-dev.14"
# Deprecated import compatibility only; actual build time is provenance.built_at_utc.
VERSION_DATE = ""
VERSION_LABEL = RELEASE_VERSION
CURRENT_RELEASE_HIGHLIGHT = (
    "Update the built-in Python to 3.14 and fix known security issues in several libraries."
)
PUBLIC_VERSION_LABEL = VERSION_LABEL

# One template for the in-app release notes and the current changelog entry.
CURRENT_RELEASE_SECTIONS = {
    "New features": "- Update the built-in Python to 3.14 and fix known security issues in several libraries",
    "Behavior changes": "- Keep analysis history, workspaces and recipes saved by earlier versions valid after the Python update",
    "Migrations": (
        "The changelog lists no migration steps for this version.\n"
        "No migration is required for Group Comparison or BOM Manager. Both remain available. "
        "Proposals to retire the legacy worksheet API and move BOM Manager to a separate tool are under review. "
        "Final decisions will be announced in the release notes. Use Group Analysis in Reports for new comparisons. "
        "Keep your BOM database. You can export JSON with metroliza.app.legacy_bom_export."
    ),
    "Known limitations": (
        "The online manuals need access to GitHub.\n"
        "On Windows drives that use ReFS, saved history and recipes from earlier versions can look outdated and need a new check."
    ),
    "Manual gates": (
        "Release qualification checks startup and core workflows on a clean Windows machine using the exact package."
    ),
}


def render_current_notes():
    from html import escape

    sections = [f"<br><b>Current version {PUBLIC_VERSION_LABEL}:</b><br>"]
    for heading, content in CURRENT_RELEASE_SECTIONS.items():
        sections.append(f"<br><b>{heading}:</b><br>")
        sections.extend(f"{escape(line)}<br>" for line in content.splitlines())
    return "\n".join(sections)


release_notes = render_current_notes() + """
    <br><b>Earlier development highlights:</b><br>
    <br><b>Features:</b><br>
    - Run Reports analysis from the command line or a watched folder, reopen complete workspaces with their run history, compare results with approved baselines and share verifiable evidence bundles<br>
    - Continue by keyboard from the visible status when an offline Reports chart fails<br>
    - Reconnect moved files when reopening a Reports workspace<br>
    - Check report sources and inspect saved projects from the command line<br>
    - Open contextual help from Reports, Production analytics, Realtime Monitor and CSV Summary<br>
    - See the Metroliza splash while the Windows portable EXE unpacks<br>
    - Run a CSV recipe on several files and see both output names up front<br>
    - Choose between reports containing NOK and only NOK measurements<br>
    - Reopen a saved workspace, restore a database backup to a new file, and find recent results in analysis history<br>
    - Share Excel and HTML results together with their offline charts and resources<br>
    - Pin and reorder recipes on Home and open them directly when the app starts on Home<br>
    - Open recipe forms immediately and review missing report metadata in a larger table<br>
    - Return to a running recipe or open its finished Excel workbook, dashboard and folder from Home<br>
    - Open a recipe with Enter and see which input needs attention before you can start<br>
    - Append reports to an existing database and export the chosen folder to Excel<br>
    - Pass one or more sample reports to the parser validation, install and repair commands<br>
    - Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace<br>
    - Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated<br>
    - Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages<br>
    - Industrial Data shows source setup, access checks, cache readiness and the next available action<br>
    - Help opens manuals pinned to this build, including the shared keyboard reference<br>
    <br><b>Behavior changes:</b><br>
    - Group Analysis shows pooled statistics, capability details and each warning on its own row; effect-size intervals after the first pair and adjusted distribution-test results can differ from earlier builds, while the first pair and the overall interval stay the same<br>
    - Preserve distribution ranking when using native batch fitting<br>
    - Filter dialogs show hidden selection counts; groups have explicit column and member controls<br>
    - Keep compatible CSV recipe settings when refreshing the input<br>
    - Keep report corrections after reviewing again<br>
    - Main Reports HTML dashboards keep complete long measurement labels while using bounded asset names<br>
    - Export failures identify the affected stage and safe next action without sharing paths or measurement details<br>
    - Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys<br>
    - After import, keep per-report saved, skipped and failed results in view, then review again before importing more<br>
    - Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review<br>
    - Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints<br>

    <br><b>Archive:</b><br>
    <br><b>Version 2026.09rc1 (build 261115), superseded candidate build:</b><br>
    - Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace<br>
    - Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys<br>
    - After import, keep per-report saved, skipped and failed results in view, then review again before importing more<br>
    - Filter dialogs show hidden selection counts; groups have explicit column and member controls<br>
    - Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated<br>
    - Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages<br>
    - Industrial Data shows source setup, access checks, cache readiness and the next available action<br>
    - Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review<br>
    - Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints<br>
    - Help opens manuals pinned to this build, including the shared keyboard reference<br>

    <br><b>Version 2026.09rc1 (build 261114), superseded candidate build:</b><br>
    - Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace<br>
    - Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys<br>
    - After import, keep per-report saved, skipped and failed results in view, then review again before importing more<br>
    - Filter dialogs show hidden selection counts; groups have explicit column and member controls<br>
    - Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated<br>
    - Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages<br>
    - Industrial Data shows source setup, access checks, cache readiness and the next available action<br>
    - Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review<br>
    - Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints<br>
    - Help opens manuals pinned to this build, including the shared keyboard reference<br>

    <br><b>Version 2026.09rc1 (build 261113), superseded candidate build:</b><br>
    - Open or resume Reports, CSV Summary, Industrial Data and Realtime from the main workspace<br>
    - Visible Ctrl/Shift commands follow the active window, while editors and modal children keep their own keys<br>
    - After import, keep per-report saved, skipped and failed results in view, then review again before importing more<br>
    - Filter dialogs show hidden selection counts; groups have explicit column and member controls<br>
    - Choose HTML dashboards and optional workbooks with visible paths and the scope that will be generated<br>
    - Parser Profiles separates installed profiles from adding a format, with preparation, check, validation and installation stages<br>
    - Industrial Data shows source setup, access checks, cache readiness and the next available action<br>
    - Realtime separates polling, last-snapshot freshness and dashboard state, with visible Stop and event review<br>
    - Offline dashboards use a compact overview, retain sampling warnings, and show local Enter/E/Esc/Q hints<br>
    - Help opens manuals pinned to this build, including the shared keyboard reference<br>

    <br><b>Version 2026.09rc1 (build 261112), historical source build:</b><br>
    - Help opens the manuals that match this version<br>
    - The Windows download is one ZIP: extract it and start the EXE; build identity and third-party notices sit next to the EXE<br>
    - Exporting to an existing workbook asks whether to save a copy (the default) or replace it; a workbook open in Excel is not overwritten<br>
    - Metadata enrichment reports canceled, failed and skipped reports instead of a green 100%<br>
    - Opening an existing .sqlite, .sqlite3 or .DB database uses exactly the file you chose<br>
    - Copy to checked shows hidden and overwritten values and can be undone<br>
    - Filter searches keep selected headers, All and specific values cannot be mixed, and a From date after To is blocked<br>
    - Modify Database accepts an unambiguous decimal comma, blocks invalid numbers and saves all changes or none<br>
    - Mapping CSV import previews added and replaced names and imports only new ones by default<br>
    - CSV Summary applies a search with Enter before assigning rows, keeps groups when nothing changed, and keeps manual limits of metrics you switch off and on again<br>
    - Much faster start on Windows: the app unpacks once per version, and later starts open the main window in about a second<br>
    - A smaller download: unused OCR acceleration and video components are no longer bundled<br>
    - Fast report import is about 2.5 times faster<br>
    - After review, report metadata (reference, part name, sample number, date) is read automatically into the import table, where you can correct it or run OCR for selected reports; your corrections are kept<br>
    - The dark theme is applied correctly when the app starts<br>
    - The splash screen closes as soon as the main window is visible<br>
    - A missing or damaged program file is repaired automatically, or the message names the affected file<br>
    - Modify Database opens instantly and searches quickly, even with hundreds of thousands of measurements<br>
    - Excel exports are about twice as fast and use much less memory; Extended plots export uses several processor cores and CSV Summary export is faster too<br>
    - Importing reports on Windows saves them to the database much faster<br>
    - Multi-page reports in very large imports (more than 2048 reports at once) are read the same way as other imports, without extra measurement groups at page breaks<br>
    - The filter window opens instantly, loads its choices in the background and reuses them while the database is unchanged<br>
    - Canceling an export right after it starts stops at once, without loading all measurements first<br>
    - Creating an analysis in CSV Summary works after applying groups to Industrial Data, and a renamed default group is kept in the dashboard and workbook<br>
    - Industrial Data temporary storage shows how many rows were fetched, and opening CSV Summary for different sources no longer makes the temporary file grow each time<br>
    - A refreshed Windows workspace keeps report review, import, analysis, and export in one place<br>
    - Choose PDF reports before import and reopen saved measurements without repeating completed work<br>
    - Filters and grouping keep numeric results consistent between the table and analysis views<br>
    - Excel exports preserve chart titles and series names as literal text<br>
    - Reports follow the selected app theme, including after a theme change<br>
    - Reports without a reference remain exportable, while group comparisons identify missing references<br>
    - The Help menu opens private incident reports for preview and export when a supervised run fails<br>
    - Canceling active work protects completed database and workbook output<br>

    <br><b>Version 2026.06rc2 (build 260711):</b><br>
    - Large Google Sheets conversions now use bounded resumable chunks, retry transient failures, and clean up created Drive files when cancellation or validation prevents a usable result<br>
    - Parser profile installs and reloads now publish one locked generation at a time, so concurrent imports never observe half-written profile or approval state<br>
    - Realtime dashboard refreshes now read one consistent SQLite snapshot, batch related lookups, bound timeline rows before joins, and reject stale source-health updates<br>
    - CSV Summary group edits now use an isolated session-local assignment store, avoiding source-table pollution and database-lock failures when multiple dialogs or previews are active<br>
    - Packaged release artifacts now carry a generated Python/Rust dependency inventory, visible third-party notice sidecars, and a hash manifest for release review<br>
    - Legacy Group Comparison worksheet and BOM Manager entry points now emit deprecation notices while remaining compatible for this release window<br>
    - Excel and industrial workbook exports now keep imported formula-like and URL-like text literal, preventing source data from becoming active workbook formulas or links<br>
    - Google OAuth tokens now use an atomic private application file, exclude client secrets, reject symlink targets, and migrate legacy local tokens only after a secure write succeeds<br>
    - HTML and realtime dashboards now publish atomically, use private session output where appropriate, and preserve the last complete generation when publication fails<br>
    - Parser resolution now reuses one bounded source inspection, validates source content during metadata enrichment, caps declarative regex work, and stores bounded provenance instead of duplicate parse trees<br>
    - Report paths, typed membership filters, report identifiers, tabular numeric shadows, and measurement summaries now preserve stricter ownership and data-integrity invariants<br>
    - CMM import now processes a valid final line without requiring a trailing newline and rejects empty parses without recording a successful fingerprint<br>
    - Realtime industrial sync now stages streamed rows until atomic promotion, recovers abandoned staging at startup, quarantines permanent poison events, and keeps source health current even when no rows arrive<br>
    - Realtime timestamps now use fixed-width UTC storage with explicit source timezones, detector inputs and identifiers are validated strictly, and legacy pickle model loading is disabled without deserialization<br>
    - Realtime polling now commits samples, stream events, and monotonic offsets together, rejects stale pollers, handles bounded catch-up and late data, and streams replay files in bounded batches<br>
    - Realtime shutdown now waits for database workers before removing session files, and test isolation guards prevent module-scope Qt stubs from contaminating later tests<br>
    - Packaging now reports missing required components instead of silently producing incomplete builds, while automated security checks block newly introduced findings<br>
    - CSV Summary and Excel inputs now use one consistent local row store, keeping large files responsive while avoiding extra data copies<br>
    - CSV Summary filters, grouping, and dashboard preparation can stream selected rows in smaller batches, reducing memory pressure on large tables<br>
    - Grouped metric summaries now calculate directly from stored rows, so large CSV Summary analysis spends less time preparing intermediate tables<br>
    - Export and industrial analytics paths now share lighter table helpers, improving stability when optional spreadsheet packages are unavailable<br>
    - Parser and report data paths now use clearer reusable row-query contracts for filtering, counting, and streaming report-backed results<br>
    - Magic filter expressions now accept field names and AND, OR, IN, and NOT IN wording in any letter case, including shorthand ranges<br>
    - Industrial Data now opens cached rows in CSV Summary from indexed local metadata, so filter lists and simple grouping previews respond faster on large production caches<br>
    - Industrial Data workbook export can now include raw cached data directly without first loading the full cache into the interactive table<br>
    - Industrial export filters now apply consistently to cached and live exports, including additional production-field filters entered in the filter dialog<br>
    - Industrial cache updates now refresh same-session filter lists more reliably, even when rows and production field values change within the same second<br>
    - Industrial Data now clears abandoned temporary tabular views before preparing a new cache handoff, keeping long sessions lighter<br>
    - Large SQL fetches now report saved rows clearly when rows were already streamed before a later read or save warning occurs<br>
    - Realtime monitoring now reloads only newly inserted sample rows for anomaly review, keeping polling cycles quicker as monitoring history grows<br>
    - Realtime diagnostics now keep source status messages more specific when a polling or dashboard refresh step fails<br>
    - Realtime Industrial Monitoring now has a separate foundation for append-only samples, signal definitions, stream offsets, explainable anomaly events, replay, and dashboard review<br>
    - Deterministic anomaly detectors now cover specification limits, warning limits, IQR fences, MAD robust z-score, rolling z-score, and stale-source checks with operator-readable explanations<br>
    - Realtime polling now uses generated bounded queries, cursor offsets, chunk limits, safe diagnostics, and offset advancement only after local persistence succeeds<br>
    - Industrial Data fetches can now save rows into the local cache while large guided or SQL reads are still running, with clearer progress for saving rows, refreshing links, and updating summaries<br>
    - Industrial Data can now run the same guided filters or SQL query across checked production sources, then report one batch result for all successful and failed sources<br>
    - Industrial source setup now accepts copied CSV headers or an approved all-columns marker when a reviewed table or view is allowed to expose simple columns<br>
    - SQL query work now has a larger editor with a preview table for reviewed production queries before fetching rows<br>
    - Realtime Industrial Monitoring now opens an operator dialog with checked-source selection, polling interval and timeout settings, row limits, status, diagnostics, and dashboard output controls<br>
    - Realtime source selection now keeps disabled production sources out of polling and separates saving one source from intentionally applying settings to all checked sources<br>
    - Realtime Industrial Monitoring can now import the shared production source YAML file, reload source changes, and open the shared source editor from the monitor<br>
    - Realtime dashboard snapshots now refresh in the background after polling, and Open Dashboard queues safely when a refresh is already running<br>
    - Interactive HTML dashboards can now find points by TraceCode, record key, series, axis value, or point details, then save browser-local point marks without changing source data<br>
    - Realtime dashboard review can open without selecting a Metroliza report database first; the app uses a temporary session SQLite store unless a persistent database is selected<br>
    - Synthetic realtime fixtures and replay validation are available for pre-live testing without a production database<br>
    - Optional advanced anomaly tooling stays separate from normal app startup, so standard users do not need extra ML packages<br>
    - Industrial diagnostics now redact nested credentials, URI passwords, token-like fields, and raw SQL text from operator-facing status and persisted diagnostics<br>
    - CMM parser probing now uses marker-based confidence so generic PDFs no longer look like perfect CMM report matches<br>
    - CMM report import now rechecks encoded PDF page text before rejecting valid reports whose markers are hidden in compressed PDF bytes<br>
    - Parser plugin handoff packages now have stronger tests that require local API contract content and small step-by-step prompts for LLM-assisted plugin work<br>
    - Realtime rollout docs now include operator concepts, production safety checks, synthetic replay evidence, source lag review, and rollback steps<br>
    - The About dialog now stays focused on the duck animation, version, author, and GitHub project link<br>

    <br><b>Version 2026.05rc5 (build 260612):</b><br>
    - Saved report updates are safer if a database write fails partway through<br>
    - HTML dashboard-only exports now report a failure instead of success when dashboard creation fails<br>
    - CSV Summary filters and multi-file exports behave more consistently across regular and large-file paths<br>
    - Packaging, startup timing, and performance checks now fail when required release evidence is missing<br>
    - Parser profiles can now be prepared from Tools > Parser profiles... for new supplier report templates without writing Python code<br>
    - Parser profile handoff folders now include self-contained LLM contracts, small step-by-step prompts, and a manifest for local or inexpensive model workflows<br>
    - Parser profile workflows now include package integrity checks, validation evidence, diagnose output, repair prompts, and install actions in the app and CLI<br>
    - Parser handoff instructions now require expected results for every parsed approval row and include a privacy-redaction checklist for external LLM use<br>
    - CSV and Excel parser profiles are now discovered by normal report import, and parser persistence failures are isolated to the failed file instead of stopping the batch<br>
    - Advanced generated parser plugins now persist ParseResultV2 output through Metroliza's existing SQLite repository path<br>
    - Google Sheets export now checks converted workbook tabs and warns when a local Excel fallback should be used<br>
    - Canceling long parsing, export, and metadata tasks is more reliable from progress windows<br>
    - Dashboard plot visuals can now be customized<br>
    - CSV Summary dashboards can turn very large group point layers into static images automatically, with thresholds still adjustable in Dashboard interactivity<br>
    - CSV Summary and Export dashboard visual settings now focus on per-element styling instead of one shared opacity control<br>
    - CSV Summary can auto-create one group per selected CSV file name without adding a POPULATION group<br>
    - CSV Summary dashboards can render dense POPULATION background layers as static images while keeping smaller groups interactive<br>
    - CSV Summary static POPULATION layers now remain visible when all selected rows belong to POPULATION and no random sampling is needed<br>
    - Oznak Check access no longer requests a reference column unless reference filtering is configured<br>
    - Industrial data sync can fetch by filters, row limits, or explicit fetch-all confirmation, then analyze cached rows through the CSV Summary tools<br>
    - Industrial data now presents Oznak access as fetch-to-cache first, then opens cached source rows in CSV Summary for filtering, grouping, dashboards, and optional workbooks<br>
    - Industrial data dashboards can group and filter by fetched columns plus source, so rows from multiple production databases stay traceable<br>
    - Industrial SQL recipes now reject unsafe read-lock and write-output queries, and large SQL fetch-all operations save rows to the local cache in chunks<br>
    - Industrial-only temporary caches no longer create report-link tables unless an opened Metroliza report database is the active target<br>
    - Guided Industrial source setup now uses simple table/view names for Oznak compatibility; two-part database object names belong in SQL recipes or IT-provided views<br>
    - Industrial Data and grouping release checks now include extra large-data performance probes for cache loading, CSV Summary handoff, static multi-group rendering, and high-cardinality grouping previews<br>
    - Industrial data source switching now refreshes stored credentials for the selected source and rejects invalid column-list config values<br>
    - Industrial data filters and cache refreshes now handle missing or removed production fields more predictably<br>
    - CSV Summary and Export dashboards now use clearer run notes, image snapshot wording, and group comparison takeaways<br>
    - CSV Summary now uses Edit groups for selected-reference comparisons and keeps dashboard rendering controls in Dashboard interactivity<br>
    - Grouped Export runs now add standard group analysis to the HTML dashboard instead of adding extra workbook sheets<br>

    <br><b>Version 2026.05rc4 (build 260609):</b><br>
    - Parser profiles can now be prepared from Tools > Parser profiles... for new supplier report templates without writing Python code<br>
    - CSV Summary can auto-create one group per selected CSV file name without adding a POPULATION group<br>
    - CSV Summary dashboards can render dense POPULATION background layers as static images while keeping smaller groups interactive<br>
    - CSV Summary and Export dashboards now use clearer run notes, image snapshot wording, and group comparison takeaways<br>
    - Grouped Export runs now add standard group analysis to the HTML dashboard instead of adding extra workbook sheets<br>

    <br><b>Version 2026.05rc2 (build 260517):</b><br>
    - CSV Summary can load multiple CSV files and handles large CSV files more reliably<br>
    - CSV Summary filters and grouping stay in sync with the loaded data, including date filters and numeric-looking group names<br>
    - Grouped statistics now compare groups overall and pair-by-pair instead of showing only separate group summaries<br>
    - HTML dashboards use clearer grouping labels and smaller datapoints for large datasets<br>
    - Oznak integration can fetch and export industrial database data directly without selecting a Metroliza database first<br>
    - Database credentials can be remembered locally after a successful Oznak export<br>
    - Export, parsing, filtering, and grouping screens were tightened so routine actions fit more cleanly in compact windows<br>

    <br><b>Version 2026.05rc1 (build 260512):</b><br>
    - CSV Summary revamp<br>
    - Oznak integration: connect and fetch data from industrial databases<br>
    - UI revamp<br>

    <br><b>Version 2026.04 (build 260421):</b><br>
    - Re-running parsing on an existing database refreshes older CMM report rows so OCR header metadata can replace filename-only values<br>
    - Packaged builds include OCR model files, so the executable does not depend on runtime model downloads<br>
    - HTML dashboard histograms now use the same bin range as the workbook/native histogram snapshots<br>
    - Plotly scatter and trend views show points only, without connecting lines between samples<br>
    - Metric sections include return buttons back to the dashboard jump list, and grouped metrics return to Group Analysis<br>
    - Dashboard documentation now describes the richer report metadata panel shown beside summary charts<br>
    - Filtering now uses tabs and grouped sections for Measurement, Report metadata, and Source so the dialog stays compact and fits laptop screens<br>
    - Filter choices refresh report metadata views before loading, preventing stale-view measurement ID errors<br>
    - Report-scoped filters are translated safely back to measurement export rows when export data is loaded<br>

    <br><b>Version 2026.04rc2 (build 260415):</b><br>
    - Export setup is more compact on smaller laptops and keeps the main choices visible in one window<br>
    - Database, Excel, filter, and grouping rows fit more cleanly, even when file paths are long<br>
    - Advanced export settings are collapsed by default, so routine exports need less scrolling<br>
    - Filters and grouping use clearer in-dialog actions, and dependent options only appear when they apply<br>

    <br><b>Version 2026.04rc1 (build 260414):</b><br>
    - Group Analysis exports are easier to review during routine checks<br>
    - Standard exports now keep plots on a separate Group Analysis Plots sheet so the main results sheet stays cleaner<br>
    - Grouped comparison and capability summaries are shown more consistently across the workbook<br>
    - When a capability confidence interval cannot be shown from a small sample, the worksheet now says so more clearly<br>

    <br><b>Version 2026.03rc3 (build 260329):</b><br>
    - Faster export/report generation<br>
    - Export setup screens are easier to use, with fewer layout issues in common window sizes<br>
    - Saved export presets now load more reliably for repeat workflows<br>
    - The updated Group Analysis sheet is easier to scan, compare, and interpret during routine review<br>
    - Added optional HTML dashboard output with extended plots and group analysis, when selected<br>

    <br><b>Version 2026.03rc2 (build 260322):</b><br>
    - Group Analysis became easier to read and interpret in grouped export workflows<br>
    - User manuals were expanded for clearer grouped export setup and worksheet reading<br>

    <br><b>Version 2026.03rc1 (build 260319):</b><br>
    - Histogram tables and chart layouts became easier to read in dense views<br>
    - Capability results and caution messages became clearer during grouped analysis<br>
    - Low-sample safeguards and quality warnings were improved to reduce misleading conclusions<br>
    - Group names can be renamed more easily during grouped export preparation<br>

    <br><b>Version 2026.03 (build 260301):</b><br>
    - Google Sheets export implementation with safe `.xlsx` fallback<br>
    - Performance optimizations across reporting and CSV Summary workflows<br>

    <br><b>Version 2026.02 (build 260223):</b><br>
    - Performance improvements<br>

    <br><b>Version 2026.02 (build 260216):</b><br>
    - Bug fixes and module-level integration improvements<br>

    <br><b>Version 2024.02 (build 240225):</b><br>
    - Added CSV Summary module (prototype release)<br>

    <br><b>Version 2024.02 (build 240218):</b><br>
    - First release<br>
    """
