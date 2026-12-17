# Main Window

## What this window is

The main window groups work into **Home**, **Reports**, the domain workspaces and
**Tools**. Use the sidebar in a large window or the workspace selector in a compact window.

## Reading the current context

**Source** is the input, such as a Reports folder or archive, a CSV file or an
Excel sheet. **Database** is the local SQLite file used by the named window.
**Cache** identifies the local copy of industrial data. Check whether storage
is temporary before closing. **Output workbook** means the XLSX file and
**Dashboard** means the HTML output.

After a database change, **Last switch** summarizes what happened to the windows
that were open. Hover over the heading for the full selected path. For later
changes inside a window, check that window's own path before starting work.

| Window | What to check |
| --- | --- |
| Reports | The switch summary shows Reports only when open. Check its actual Database. An active import or export can block a switch. |
| Export and Match Characteristic Names | These can keep their previous database and drafts. Finish there or select the intended database in that window. |
| Modify Database, backup and restore | The shell requests closure. **Close pending** means the window still owns work or needs a decision. Return there to resolve it. |
| CSV Summary | Independent of Reports. Its file and worksheet remain selected. |
| Industrial Data | If pending work or temporary data blocks the change, the entire switch is cancelled and the cache stays open. |
| Realtime Monitor | The monitor can keep its previous database while Reports moves. Resolve any pending work or temporary data in the monitor. Clearing the Reports selection keeps the monitor’s store without requiring a decision. |

**Apply** or **Use** returns a draft to its workflow. **Cancel** in a draft
editor leaves the applied settings alone. **Save** writes changes after any
required confirmation. **Close** uses the window's normal checks for edits
and active work. **Stop**, including **Cancel** in a progress window, requests
cancellation. Wait for the result to see which work completed.

## Choose a workflow

Press **F1** or open **Help** for the selected page or active dialog. Start with
**Reports** for a folder of inspection reports, **CSV Summary** for spreadsheets,
or **Industrial Data** (**Tools > Industrial Data...**) to fetch a local copy of production rows.
**Realtime Monitor** (**Tools > Realtime Monitor...**)
watches configured sources. For a repeatable task, open **Receptury** and select
a [recipe](recipes.md). Use **Parser Profiles** (**Tools > Parser Profiles...**) for unfamiliar formats and **Tools**
for metadata enrichment. Hover over a disabled command to see what it needs.

If an operation fails, start with [Troubleshooting](diagnostic_incidents.md#troubleshooting).

### Validate a workspace from the command line

From a source checkout using the [development setup](../../CONTRIBUTING.md#setup),
run this command to check a saved workspace format without opening the desktop:

```sh
PYTHONPATH=src python -B -m metroliza.app.cli validate-workspace "analysis.metroliza-workspace"
```

In PowerShell, set `$env:PYTHONPATH = "src"` before running the same Python command.
Add `--json` for a single result with schema version 1, command name and status.
Exit code 0 means the workspace format is supported, 2 means it could not be
read or is unsupported, 1 indicates an unexpected error, and 130 means
validation was interrupted. The command reads only the workspace file. Opening
it in Reports checks whether its referenced inputs are still available and match.

### Open a workspace and check inputs from the command line

```sh
PYTHONPATH=src python -B -m metroliza.app.cli open-workspace "analysis.metroliza-workspace"
```

This command checks the inputs and opens a session in memory. It runs no analysis and
writes no workspace. Exit 0 means the inputs matched or you explicitly accepted changes.
Exit 2 means the file or a selection needs attention. Exit 1 indicates an unexpected
error and 130 means interruption. Add `--json` for the status, diagnostic codes by input and guidance.
Like CLI preflight, folder checks cover built-in PDF reports without loading parser
plugins. If you saved a folder with additional parser formats, open it in Reports
with those parsers enabled to check the same set of files.

Use `--database PATH` or `--source PATH` with an absolute path to an unchanged copy.
If you intend to use the current contents of **all changed inputs at their saved paths**,
run the command again with `--accept-changed-inputs`. Results may differ. This choice
applies to this run only. It cannot approve a missing, unreadable or still-changing
input, a file in place of a folder, or a mismatched replacement.

### Inspect a workspace format from the command line

Use this from a source checkout to check which format version a workspace uses
and whether this build has a reader for it.

```sh
PYTHONPATH=src python -B -m metroliza.app.cli inspect-workspace "analysis.metroliza-workspace" --json
```

With `--json`, the result contains `schema_version`, `command`, `status` and
`format_version`. The plain-text form reports the same outcome. The command
reads only the workspace document. Its output contains only format metadata.

- Exit 0 means the envelope was inspected. `supported` means this build has a
  reader for the format. Run `validate-workspace` to validate the saved state,
  then open it in Reports to check the inputs. `newer` means you need a release
  that reads the reported format version.
- Exit 2 and `invalid` mean the file is unreadable, exceeds 64 KiB, contains
  duplicate fields or lacks a positive integer version and a state object.
- Exit 1 and `error` indicate an unexpected problem. Exit 130 and `cancelled`
  indicate interruption. In all failure results, `format_version` is null.

### Check a report source from the command line

```sh
PYTHONPATH=src python -B -m metroliza.app.cli preflight "reports" --json
```

Supply a PDF, folder, or an archive supported by Reports. Preflight uses the built-in CMM
PDF parser. Configured plugins and profiles are skipped. The command checks source content
and counts identical copies within that source. It uses no database, starts no import or OCR,
and removes any temporary archive extraction. Omit `--json` for a human-readable summary.
Run the command in a fresh Python process. If its PDF backend was already loaded at startup,
preflight stops with an unexpected error before reading the source.

JSON uses schema version 1 and includes status counts only, without paths or report data.
Exit code 0 (`ready`) means all discovered reports are ready or duplicates within the source.
Exit code 2 means no supported reports (`empty`) or there are files that need review (`issues`),
including a missing source or unreadable files or folders. Exit code 1 means an unexpected error,
and 130 means cancellation. Counts are `null` when the command could not return a scan result.

### Analyze selected Reports measurements from the command line

```sh
PYTHONPATH=src python -B -m metroliza.app.cli analyze-reports "job.json" --json
```

Supply a UTF-8 JSON file (a byte-order mark, as Windows PowerShell 5 writes, is accepted)
with measurements you have already selected and a group assignment entry
for each report. The command uses the same Group Analysis calculation as Reports.
It reads the job file and returns a result on stdout, without opening a database,
applying saved workspace filters or grouping rules, looking up characteristic
aliases, or generating an export. Omit `--json` for a summary in the terminal.

```json
{
  "version": 1,
  "analysis_level": "light",
  "reference_scope": "single_reference",
  "measurements": [
    {"REPORT_ID": 1, "REFERENCE": "REF-1", "HEADER": "Diameter", "AX": "X", "MEAS": 9.9, "NOM": 10, "+TOL": 0.5, "-TOL": -0.5},
    {"REPORT_ID": 2, "REFERENCE": "REF-1", "HEADER": "Diameter", "AX": "X", "MEAS": 10.1, "NOM": 10, "+TOL": 0.5, "-TOL": -0.5}
  ],
  "assignments": [
    {"REPORT_ID": 1, "GROUP": "Batch A"},
    {"REPORT_ID": 2, "GROUP": "Batch B"}
  ]
}
```

Choose `light` or `standard` for `analysis_level` and `single_reference`,
`multi_reference` or `auto` for `reference_scope`. `auto` uses the number of
known references to choose the scope. List exactly one assignment per selected
report and use one to twelve distinct group names. As in Reports, names that differ
only in letter case or Unicode form (for example full-width letters) count as the
same name and are refused. Set `"GROUP": null` for an
unassigned report. As in Reports, these reports form the default population,
which is compared like a group but does not count toward the twelve names, so one
named group can be compared with the unassigned reports. At least two groups are
needed in total. The names `POPULATION`, `Population points` and `Ungrouped` are
reserved in any letter case or Unicode form.
Report IDs are positive integers up to 2⁶³ − 1. Multiple measurements for one
report must use the same reference. Use `null` for a missing reference, axis,
reading or specification value. Numeric values must be finite JSON numbers.
Names are printable, trimmed strings of up to 160 characters. The job limit is
1 MiB and 2,000 measurements. All shown fields are required.

JSON uses schema version 1 and reports `command`, `status` and `summary`.
The summary contains the effective scope and counts of descriptive metrics,
pairwise-eligible metrics, groups, references and warnings. Pairwise eligibility
follows the Reports specification policy. An eligible metric may still have too
few samples for a statistical test. Default output omits paths, names and measurements.

Add `--json --manifest` to `analyze-reports`, `analyze-reports-db` or
`analyze-reports-batch` to include a versioned `manifest` in the result. A batch
has one per attempted item. Jobs marked `not_run` have no run ID. Keep the
returned JSON with the original job if you plan to [compare runs](#analysis-history).
The CLI writes to stdout only. It creates no history entry or output files.
The CLI rejects `--manifest` without `--json`. Keep the manifest private.
Someone can guess small inputs such as a parser ID, a configuration or a
short set of readings and check those guesses against the hashes.
Explicitly requested measurements and statistics elsewhere in that JSON can
contain sensitive data even when the manifest itself contains only metadata.

With `--json --include-statistics`, `statistics` lists the descriptive metrics in
analysis order with a `pairwise_eligible` flag and Reports' `n` and `mean` for each
group. `group_number` starts at 1 and follows the first occurrence of each group
in `assignments`, with all null assignments sharing one group number.
Reports rounds available means to three decimal places, so a
small nonzero reading in a group with `n` of 1 can have a displayed mean of `0.0`.
`mean_status` is `unavailable` when `mean` is `null`, and `available` for a
numeric mean, including `0.0`.

- Exit 0 (`ready`) means there is at least one pairwise-eligible metric.
  Exit 0 (`descriptive_only`) means the analysis returned descriptive metrics and
  its specification policy allowed no pairwise comparisons. Both statuses include
  the warning count.
- Exit 2 (`invalid`) means the file is unreadable or the job violates the input
  format. Exit 2 (`skipped`) means the selection yielded no descriptive metrics.
  Exit 2 (`numerical_unavailable`) means arithmetic overflow interrupted the
  shared calculation.
- Exit 1 (`error`) indicates an unexpected failure. Exit 130 (`cancelled`)
  indicates interruption. The job file is opened for reading only.

`summary` and requested `statistics` are `null` when the command cannot
return an analysis result. A skipped result has an empty `statistics` list
when requested.

### Analyze a closed Reports database from the command line

From the source checkout, use the Python runtime installed by
[`setup_windows_runtime.ps1`](../../setup_windows_runtime.ps1) or the
[development setup](../../CONTRIBUTING.md#setup). On PowerShell set
`$env:PYTHONPATH = "src"` first and run the command starting at `python`.

```sh
PYTHONPATH=src python -B -P -m metroliza.app.cli analyze-reports-db "reports.sqlite" "groups.json" --json
```

Use a standalone, closed copy of a current Reports database. Keep it unchanged
throughout the run. The command opens it read-only and refuses snapshots with
`-wal`, `-shm` or `-journal` sidecars. If you see these files, close the writer
and obtain a consistent backup. Never delete sidecars to make a copy pass.
The command reads the job and the database, including saved characteristic
aliases. It rejects a changed snapshot before returning results. It writes only
to the terminal, without importing, migrating or exporting.

For one report selected by SHA-256, see [Reproduce a scheduled result](local_jobs.md#reproduce-a-single-report-from-a-closed-database).
The following instructions cover group comparisons.

The version 1 job uses the same limits and group rules as `analyze-reports`.
Replace `measurements` with one exact `axis`. Assign every report selected by
that axis exactly once, including reports with only null readings. For example,
if only reports 1 and 2 have X measurements, use this UTF-8 `groups.json` file.

```json
{
  "version": 1,
  "analysis_level": "standard",
  "reference_scope": "auto",
  "axis": "X",
  "assignments": [
    {"REPORT_ID": 1, "GROUP": "Batch A"},
    {"REPORT_ID": 2, "GROUP": "Batch B"}
  ]
}
```

Plain text and schema version 1 JSON give the same summary and exit codes
as `analyze-reports`. Exit 0 means `ready` or `descriptive_only`. Exit 2 means
`invalid` (including unreadable snapshots, empty selections, selections over
2,000 rows and SQLite rows over 128 KiB), `skipped` or `numerical_unavailable`.
Exit 1 means `error` and 130
means `cancelled`. Additional fields require explicit options with `--json`.

- `--include-statistics` includes the group statistics above and a `pairs` list
  for each metric. Each pair reports group numbers `group_a` and `group_b`,
  sample sizes `n_a` and `n_b`, `test_used`, `p_value` and `adjusted_p_value`.
  Unavailable p-values are null.
- `--include-measurements` discloses **sensitive data**. The `measurements` list
  contains the eight fields in the `analyze-reports` example in measurement ID
  order. Empty references become null. Repeated and null readings are preserved.
  The projection omits machine-specific source paths (`FILELOC`, `ABSOLUTE_PATH`),
  raw parser provenance and other export metadata. Keep this output private.

Requested fields are null when no result can be returned. The
[shared fixture test](../../tests/test_cli_reports_database.py) runs the
[synthetic reports](../../tests/fixtures/reports/reference_reports.json) and
[database job](../../tests/fixtures/reports/canonical_analysis.json) against the
same Reports selection and Group Analysis services used by the desktop.

### Analyze multiple Reports jobs

```sh
PYTHONPATH=src python -B -m metroliza.app.cli analyze-reports-batch "job-a.json" "job-b.json" --json
```

Supply one or more files in the same format as `analyze-reports`. Each job is read
and analyzed independently in argument order. Duplicate paths are rejected before
any job runs. Redundant `./` segments and repeated separators count as the same
path. Unexpected job errors are recorded and the remaining jobs are attempted.

JSON uses schema version 1. `items` lists each job by its argument position as `item`
(starting at 1), its `status`, `exit_code`, and the same analysis `summary` as `analyze-reports`.
With `--json --include-statistics`, each item also includes `statistics`.
The batch `summary` counts items per status. A rejected duplicate batch has
empty `items` and `summary`. Plain text lists each job number and status, then the totals.
Like the single-job commands, batch output does not repeat job paths, job contents or
exception messages.

| Exit code | Batch status | Meaning |
| --- | --- | --- |
| 0 | `ready` | Every job returned `ready` or `descriptive_only`, including jobs with warnings. |
| 3 | `partial` | At least one job succeeded and at least one failed. |
| 1 | `error` | Every job had an unexpected error. |
| 2 | `invalid` | Duplicate job paths, or no successful job and at least one job with exit code 2. |
| 130 | `cancelled` | Analysis was interrupted. Completed jobs keep their results, the interrupted job, if any, is `cancelled`, and remaining jobs are `not_run` with a null `exit_code`. |

### Check CLI runtime information

```sh
PYTHONPATH=src python -B -m metroliza.app.cli diagnostics --json
```

This command takes no input paths. It reports the Metroliza and Python versions,
platform, execution mode, and whether Python can find the PyMuPDF package
metadata needed to diagnose PDF preflight setup. It reads no workspace, reports,
profiles or logs, and does not load PyMuPDF. Package metadata can be present even
when a binary dependency prevents import. Use `preflight` on a test report to
check the installed parser.

The JSON result has schema version 1. Exit code 0 (`ok`) means the metadata was
found. Exit 2 (`issues`) means it is missing. Exit 1 (`error`) reports an
unexpected error, and 130 (`cancelled`) reports interruption. The `runtime`
field is `null` on error or interruption. Omit `--json` for text output.

### Share a result for offline review

1. In **File → Analysis history…**, select a run and choose **Create ZIP of results…**.
   For older runs without recorded output hashes, the button is disabled. Its tooltip says
   **Run the analysis again to create a verifiable bundle**. You can still open the saved files.
2. Select the workbooks and HTML dashboards to share. Review the exact file names, byte
   count before compression, run ID, workflow, application version and checksums. Required
   dashboard images, scripts, styles and notices travel with the selected HTML. A warning
   appears at 100 MiB. Choose shorter, distinct output names if a name is unsafe on Windows.
3. Check labels, measurements and identifiers in the outputs themselves. The ZIP is
   unencrypted and the files retain their contents. Metroliza excludes the private history,
   workspace and original inputs, and rejects some recognizable credential patterns.
   If a check fails, review the indicated file for the reported kind of credential.
   You remain responsible for reviewing the files before sharing.
4. Leave **Include a sanitized CSV…** off for outputs only. To add data, first prepare a
   separate sanitized UTF-8 CSV and select it explicitly. Metroliza copies its bytes unchanged
   as `data/sanitized.csv`. Only the local preview shows the original filename.
   The selection applies to this ZIP only.
5. Click **Choose ZIP location…**. Metroliza checks that the files still match the preview
   before publishing the ZIP. If a file changed, review a fresh export.

For Reports runs with extension evidence, review `extensions` in the preview of
`run-manifest.json`. Each entry identifies a parser revision or a bundled analysis or
report method used by the run. The ZIP replaces parser IDs with SHA-256 fingerprints.
A matching fingerprint can link two runs. A missing hash or version means the revision
could not be established. Older results and custom queries may lack this list.

An incomplete inventory keeps your history entry and verified output files.
`extension_issues.invalid_rows` lists the positions of omitted revisions, counting
from 1. `truncated` flags a list that exceeded the recording limit. Keep the original
run and repeat the import and export under a verified profile if you need complete
provenance. A method marked “different from current build” belongs to another catalog.
You can still verify and share the recorded run without recalculating it.

Metroliza checks dashboard references and common remote URL strings statically. It does
not execute scripts, so it can miss addresses built at runtime. Current dashboards embed
their chart data in HTML. Standalone JSON assets are excluded to avoid sharing unrelated
data or settings, and a dashboard that references one cannot be bundled.

With Metroliza installed, use **File → Verify results bundle…** on the original ZIP. Extract the entire
archive into a short folder path, read `README.txt` and open the HTML file in a local browser.
Keep the folders together. Review chart notes for sampling, static layers and interpretation
limits before using a plot to support a decision.

### Verify a results ZIP from the command line

Use the source CLI to check a ZIP created with **Create ZIP of results…** in **Analysis history**.

```sh
PYTHONPATH=src python -B -m metroliza.app.cli verify-results-bundle "results.zip" --json
```

The command reads the ZIP without extracting it and checks the file list and SHA-256
checksums against `metroliza-results.json`. Version 2 requires both `README.txt` and
`run-manifest.json` and checks the published outputs against the recorded run hashes.
Older version 1 ZIPs can pass with only a checksum index. Their filenames may be
incompatible with your system. The index is unsigned. Someone can remove both files
and rebuild the index as version 1, which verifies without a run record. Confirm the
sender and expected run separately before relying on the results.

JSON contains `schema_version`, `command` and `status`. Exit 0 (`verified`) means
all files match. Exit 2 means the ZIP or manifest is unreadable or damaged
(`invalid`), the manifest version is unsupported (`unsupported`), files are
missing or unexpected (`member_mismatch`), or a file differs from its checksum
(`hash_mismatch`). Exit 1 (`error`) means an unexpected error, and exit 130
(`cancelled`) means interruption. Omit `--json` for text output.

For any command, invalid command-line arguments exit 2 with a generic message
on stderr. No JSON is emitted when argument parsing fails.

## Home and Reports

**Home** shows the current source and database, the active report task or last result,
and one recommended next action. Paths are read-only, selectable, and offer **Copy path** in their context menu
with the full path on hover. After a successful import or opening a database containing
reports, **Export Workbook** becomes the primary action; **Review / import reports** stays
available. When starting with no source, choose a folder or archive directly from Home.
After you choose it, Reports opens so you can review the files.

**Reports** contains the [report planner](parsing.md): choose the source and database,
review the files, select ready reports and import exactly that selection. Changing pages
preserves the review, filters, selection, task and outcome. Source/database changes take
effect only when accepted; they clear the old review. Changes are rejected while a report
operation is active. Database workflow actions wait for the report operation to finish, while
navigation and cancellation remain available. Open Export and Database editor windows keep
their current work; changing their database also waits until Reports is idle. Opening another
report database in Industrial Data follows the same guard and preserves its current cache.
The editor
opened from Reports allows navigation back to the main window. Finish active exports and close database editors or industrial windows using the same
database before starting another report operation. An idle export form can stay open
with its current settings.
Closing the main window requests cancellation and waits for the worker.

**File** opens a workspace or database and lets you choose a report folder. Recent
workspaces, databases and report folders are stored locally (up to eight each, most recent
first). Hover for the full path. Opening a recent workspace checks the inputs again.
Missing entries are removed with guidance to select their new location. **Clear recent
lists** clears all three lists. **Exit** uses the normal close guards. Recent paths are excluded
from diagnostic support exports.

**CSV Summary**, **Industrial Data**, **Realtime Monitor** and **Parser Profiles** keep
their own primary pages. Their **Tools** menu shortcuts open the named workflow directly,
raising an existing coordinated window when available; page actions open the same workflows. **Tools** also offers metadata enrichment
for the current database. **Help** provides manuals, release notes and support actions.

## Move or copy a saved Reports workspace

An asterisk next to **File → Save workspace…** marks changes to the report
folder or database location. Export tracks changes to preset options separately
with an asterisk next to **Save options as…**. Opening or saving a workspace
leaves these options unsaved. Use **Save options as…** to keep them in a named profile.

Use **File → Save workspace…** to save the Reports source and database locations,
the current page, and any Reports grouping rule draft. For the whole Reports database,
you can save an **Axis** selection or **Only NOK measurements** as the sole applied filter.
An axis selection also saves the local export preset, chart options, dashboard style
and Group Analysis settings. For NOK these options are saved with a grouping draft.
Choose local output and use grouping rules for this workflow. Choose the output filename
on the machine where you export. Opening the workspace shows the saved filter in Export for
the verified database. If Export is open on another database, close Export and
open the workspace again. In an Export window already using the saved database,
close the filter and grouping editors and clear applied grouping before reopening.
If the database changes while the restored filter is active, reopen the workspace
and review the change or apply the filter again to the current database.
Save other filters as presets. Preview and apply reopened grouping drafts again.
After relinking, save the workspace again to keep the new locations. If a replacement
save is interrupted before publication, reopen the previous file and retry the save.
For a portable workspace,
save the file beside your report folder or archive and SQLite database. You can
also keep those items in subfolders. Finish any work using the database before
saving and copying the workspace. Copy the whole folder without rearranging its
contents, then use **File → Open workspace…** on the copied workspace file.
Metroliza checks the copied inputs and can open an unchanged copy without asking
you to locate each file.

Sources or databases outside that folder and paths with names that cannot be
used on both Windows and Linux are saved as machine-specific absolute locations.
All new workspaces use the version 3 content check for relative and absolute
paths. A notice identifies verified machine-specific paths. If an input is missing
or its path belongs to another operating system, locate the original or an unchanged copy.
If an input has changed, **Cancel** leaves the current session alone. Choose
**Locate another copy** to keep the original analysis inputs. If the database has
received new reports and you want to include them, choose **Use current content**.
Results may differ. The workspace stays marked as changed until you save it.
The next successful save records the new input identity.
Metroliza also checks the contents of inputs for older workspace files. A workspace
with an axis selection or saved export options requires version 5 support. The NOK
filter alone uses version 4. Location and grouping-only files use version 3.

Opening may take longer for a large report folder or database. The content check
reads the database file and any non-empty SQLite write-ahead log. A checkpoint
can change those files even when the report rows stay the same. If that affects
reopening or copying, wait until the inputs are idle and review the change before saving.

The workspace file holds references and configuration. Your reports and database
stay in their own files, and credentials stay in their own settings. Share the
workspace file and its inputs only with people authorized to see them.

Opening a workspace replaces the current locations and grouping draft. A saved
filter can replace the active Reports filter. Save your current workspace first
to keep those settings. Declining the replacement leaves your work in place.

## Database copies

Use **File → Back up Reports database…** to make a verified copy. Both backup
and **Restore database copy…** require a new destination. If the file already
exists, choose a different name. An optional upgrade affects only the restored
copy. The current database stays open until you choose a different one.

## Analysis history

Open **File → Analysis history…** and choose a saved run. Use **Filter by date**
to find an older entry by local calendar day. Reports exports record a run ID
and versioned manifest when **File → Record analysis history** is checked.
Turning recording off leaves existing entries intact. **Delete entry…** asks
before removing only the local receipt. It keeps the database, input files,
workbooks, dashboards, resources and previously created ZIPs.
If the receipt changed or was replaced since the list loaded, refresh the
list and review the current entry before deleting it.

The report date under **Data through** describes the selected source reports.
It stays unknown if dates are missing or invalid. Analysis start and finish are
UTC instants. Each saved artifact has a separate UTC generation estimate from
its last-write time. Cancellation can leave no output, or a workbook can
survive a later cancellation or failed Google conversion. Check the outcome,
warning count and fallback indicator before using any surviving file.
The private details panel also shows available parser IDs, report scope,
version, counts and chart options. Free-text filters and group names stay out
of these new receipts. If manifest creation fails, published files remain
available and the entry cannot be compared.

To check a rerun, keep the original inputs and workspace or job. Repeat the
same Reports workflow with a new output name. Refresh the list, select the
original run, choose **Compare from here**, then select the new run.

| Comparison | Meaning |
| --- | --- |
| `equivalent` | Both completed runs agree on the recorded input, configuration and method identities. |
| `changed-input` | The selected data, its order or the recorded characteristic aliases differed. |
| `changed-config` | Input matched but the analysis settings, selection or grouping differed. |
| `changed-method` | The recorded application, calculation code, schema or method identity differed. |
| `unavailable` | Evidence is missing, the workflows differ, or a run did not finish fully. |

Comparison checks recorded identities in that order. Desktop Reports compares
the frozen export rows (including stored report metadata) and the database's
characteristic aliases. Copying the database or touching its timestamp alone
does not change that selection. Edits outside the selection may go undetected.
The CLI database command also includes the closed database file revision.

Check the current source status separately. File metadata can change even when
the selected data stays the same, and edits that preserve file stamps can
escape this quick check. If the selected run's source is unavailable, the
dialog withholds an equivalent result. Rerun to check the current data.
A match cannot guarantee identical output bytes, restore a missing source or
reconstruct private settings. Keep the original application build when exact
replay matters. Older entries remain browsable.

Open surviving results from the selected entry. **Create ZIP of results…**
rechecks the original files and their SHA-256 hashes. If they moved or changed,
locate the originals or rerun. No automatic relinking takes place. Keep local
history private because it contains file paths. The manifest omits paths,
credentials, raw measurements, queries and warning text. Parser, configuration
and input hashes only link runs. Small inputs can be guessed by hashing likely
values and comparing the results. Hashes provide no confidentiality or proof
of authorship. Review exported files themselves before sharing.

## Verify a results bundle

Choose **File → Verify results bundle…** and select a results ZIP. Verification
checks file names and checksums without extracting files. Ask the sender about
missing or unexpected files. Verify the sender separately before trusting the data.

## Keyboard shortcuts

Commands apply to the active window. Disabled commands do nothing. Main-window
commands pause while a modal dialog is open; F1 opens that dialog's own manual
when it has a Help menu. Existing Alt mnemonics remain optional alternatives for buttons and menus.

| Shortcut | Action |
|---|---|
| Ctrl+1 | Home |
| Ctrl+2 | Reports |
| Ctrl+3 | CSV Summary |
| Ctrl+4 | Industrial Data |
| Ctrl+5 | Realtime Monitor |
| Ctrl+Shift+F | Parser Profiles |
| Ctrl+Shift+T | Tools |
| Ctrl+O | Open database… |
| Ctrl+D | Select/create database in Reports; open database elsewhere |
| Ctrl+Shift+D | Choose Reports source… |
| Ctrl+Shift+S | Cancel report operation |
| Ctrl+R | Review reports |
| Ctrl+S | Import selected reports |
| Ctrl+E | Export Workbook |
| F1 | Manual of the active window |

Review and Import use the current Reports selection and readiness, even from
another page. Review starts the existing review/preflight action; Import requires
an approved selection. Export opens the workbook workflow for the selected database.
Ctrl+D uses the Reports database button while Reports is active (select/create, disabled
until a source is selected). On Home and other pages it opens an existing database,
including database-only Export workflows. Ctrl+O always opens an existing database.
Ctrl+Shift+D opens the report folder chooser. Use the archive button to select an archive.
Ctrl+Shift+S cancels the active Reports operation from the main window; Alt+L is secondary.
Ctrl+I remains a legacy alternative for Import.
Ctrl+1…5 are the only numbered commands. The keys are displayed beside navigation
and primary commands; Ctrl+A/C/X/V/Z and Polish AltGr typing keep their usual behavior.
All shell commands belong to the main window and do not run inside another dialog.
Reports search uses Ctrl+F only while Reports is visible; standard text editing remains available.

Home offers all main modules. Click a navigation item, choose its View menu command,
use its shortcut, or press the page's Open/Resume button to activate the same work.
Arrow keys preview a launcher; Enter opens it. Repeating activation raises the existing
session. Previous-page restoration selects the saved page without opening a child window.
The Tools page is database maintenance; the broader Tools menu also opens work modules.

If Metroliza finds invalid display settings, it starts with defaults and shows a notice.
Use **View** to choose display settings. If the notice identifies settings from a newer release,
display choices apply for this session. Open the newer version to use your saved settings.

Reports Tab order follows source, destination, metadata mode, Review, search/filters,
selection/table, metadata actions, Import, outcome and downstream database actions.
Shift+Tab reverses it; hidden and disabled controls are skipped.

## Report preparation and output

The actions below the Reports planner open the existing database workflows.

### Modify Database

Opens the [Modify Database](modify_database.md) dialog.

Use this when you want to rename stored values already saved in the database, such as:

- **REFERENCE** values,
- **SAMPLE NUMBER** values, or
- **HEADER** values.

This is optional. Use it when the database needs cleanup before export.

### Export Workbook

Opens the [Export overview](export_overview.md) dialog.

Use this when you already have a database file and want to create an **Excel file**. This is the main reporting/export workflow.

### Tools > CSV Summary...

Opens the [CSV Summary](csv_summary.md) workflow directly.

This works directly from a CSV or Excel file and does **not** require the normal
parse-to-database workflow. It can create dashboards, grouped statistics, and optional
Excel workbooks with separate sheets for selected parameters.

### Tools > Industrial Data...

Opens or raises the compact [Industrial Data](industrial_data.md) launcher directly. It keeps cache storage
and production database access separate:

- **Active local cache**: a temporary SQLite cache, an opened Metroliza report database,
  or a persistent industrial cache database. This is where fetched production rows are
  stored.
- **Production line database**: an existing MySQL/MSSQL source that Oznak reads from. It belongs to the production line and can contain sensor/process rows for many years of assemblies.

Use this when you want to fetch assembly-process data from Oznak-supported production
line databases, then filter, group, export, or dashboard those rows in CSV Summary.
Choose an opened Metroliza report database only when you also need report-to-production
links or industrial context in the normal Metroliza export.

The launcher shows a simple progress strip:

```text
Source -> Access -> Cache -> CSV Summary
```

Use it as the non-technical path through the module:

1. configure or select a production source,
2. check production database access,
3. fetch rows into the active local industrial cache, and
4. open cached rows in CSV Summary.

The launcher also shows the last sync/cache outcome, including the source, status,
row count, timestamp, and a redacted warning/error detail when one exists.

The launcher opens separate workflows:

- **Temp**, **Open...**, and **Create...** choose where fetched rows are cached: a
  session temporary cache, an existing Metroliza report database, or a persistent
  industrial cache database.
- **Production sources...** edits non-secret production line connection setup such as database type, host, database name, table/view, columns, record key, and timestamp column. This stays available even before a Metroliza report database is selected.
- **Fetch to cache...** asks for the production database username/password for the current session, checks production database access with a one-row read that saves nothing, and can fetch rows by guided filters, row limit, explicit fetch-all confirmation, or a reviewed SQL query into the active local industrial cache.
- **Fetch to CSV Summary** in the fetch dialog runs the same fetch, stores the rows in the active local cache, and then opens them in CSV Summary for filtering, grouping, dashboards, and optional workbook output.
- **Production links...** lets you manually link a Metroliza report to a cached production row when both systems use different reference values.
- **Export workbook...** creates a workbook from cached industrial rows in the active local industrial cache.
- **CSV Summary...** opens cached production rows in the CSV Summary workflow without
  requiring CMM measurements. Use the CSV Summary filters, grouping, dashboards, workbook,
  and export options; the loaded table includes a **source** column for the configured
  production database that produced each row.
- **Refresh links** refreshes local report-to-process links before the main Metroliza export.
- **Diagnostics...** contains maintenance actions such as **Initialize cache**. Normal
  users usually do not need this button; Metroliza prompts for cache initialization when
  it is required.

There are two ways to configure production line databases:

- Edit the YAML config file directly. By default, Metroliza uses `~/.metroliza/industrial_sources.yaml` with the same top-level `databases:` format as Oznak.
- Use **Production sources...**. The dialog reads and writes that config file, and when a Metroliza report database is selected it also synchronizes the non-secret source profiles into the local cache tables.

Each production source can disable server-side `ORDER BY` for limited SQL reads. Leave it enabled for deterministic rows; turn it off when a low-memory SQL Server cannot run the sort.

Metroliza stores fetched rows and sync diagnostics in the active local industrial cache.
Report-to-production links are stored only when that cache is an opened Metroliza report
database. Metroliza does not store the production database username or password in the
report database, industrial cache database, or config file.

If you check **Remember on this computer** in the fetch/access dialog, Metroliza saves
the production database username/password only after the access check or fetch succeeds
or completes with warnings. The dialog shows where remembered credentials are stored and
includes **Forget saved credentials** for the selected source.

Industrial export from cached data does not connect directly to the production line database. Live production database access happens only when the user explicitly runs **Check access** or **Fetch to cache** in the fetch dialog opened from **Fetch to cache...**.

**Check access** reads up to one production row to verify credentials, table, columns, and query access. It does not save rows into the Metroliza cache.

**Fetch to cache** can fetch by guided reference/source-column filters, by a row limit, by a reviewed SQL query, or by explicit fetch-all confirmation. Fetch-all shows a warning first because a production source may contain a large historical table.

Use **Edit filters...** in the fetch dialog to paste reference/ID values quickly as a comma-separated, semicolon-separated, space-separated, tab-separated, or line-separated list. You can also add simple source-column filters such as station, status, work order, or date. If no guided filter is set, **Fetch to cache** uses the configured row limit by default.

Use the **SQL query** tab only when guided filters are not enough or when IT/MES support gives you a reviewed read-only query. **Preview SQL** reads a small sample first; the default preview is `5` rows. Use **Open recipe...** and **Save recipe...** for reusable SQL queries such as a shift, station, work order, or date range.

If the Metroliza report reference and production reference are different, use **Production links...** after sync. Select one Metroliza report, select one cached production row, then click **Link selected**. Manual links take priority over automatic exact-reference links during export.

Use **CSV Summary...** when you need production-line grouping fields such as station, line, work order, batch/lot, operator, process status, or source. It opens all cached rows or the selected cached source in CSV Summary, where every fetched source column can be used for filtering and grouping.

### Tools > Realtime Monitor...

Opens or raises the
[Realtime Monitor](realtime_industrial_monitoring.md) dialog using the local realtime sample/event store. Selecting a Metroliza report
database first is optional. Metroliza uses a temporary session store until you open
an existing database or import into a new one in Reports. After an import creates
a new database, open or reopen Industrial Data or Realtime Monitor to use it. You
can still use temporary storage and save a separate copy of your realtime session
when switching databases or closing Metroliza.

Use this when production sources are already configured and you want Metroliza to poll
one or more enabled sources on a timer, record samples/events, and refresh a local
operator dashboard. For normal monitoring, select a persistent database before opening
the monitor so saved source configs and events remain available after the session.

### Tools > Parser Profiles...

Opens or raises the
[Parser Profiles](parser_profiles.md) handoff dialog.

Use this when a new supplier report template needs parser support. The dialog shows the local profile store status and can create a local handoff folder with:

- a `profile.yaml` template,
- a `samples/` folder,
- an `expected_results.csv` file for every parsed row checked by hand,
- an `llm_handoff.md` note for an approved external LLM or human review workflow,
- `contracts/`, compact contract snippets, microtask prompts, a manifest, and a privacy-redaction checklist.

Metroliza does not call an LLM from this dialog. It only prepares local files. After creating a folder, use **Open Folder** or **Copy Path** to get to the hidden profile workspace. Use **Check Package**, **Validate**, **Diagnose**, and **Repair Prompt** before **Install**. A parser profile is not active until an operator validates and approves it.

### Match Characteristic Names

Opens the [Characteristic Name Matching](characteristic_name_matching.md) dialog.

Use this when the same characteristic appears under different names in different reports or references and you want export/grouped analysis to treat them as the same characteristic.

## Menu actions

### Tools > Enrich existing database metadata...

Runs OCR metadata enrichment on reports already saved in the selected database.

Use this as a maintenance action when an existing database was imported with fast metadata and you want to fill in richer report metadata later.

While enrichment runs, the main window shows progress and a **Cancel** button. If no database is selected, the main window shows a message asking you to select a database first.

### Help > Diagnostic incidents…

Opens the local diagnostic viewer when this build includes it. The action is disabled
when the feature is unavailable. A problem loading an installed viewer produces an error
message. Select a saved incident to see its safe summary and up to 40 of the latest recorded
events in their stored order. The viewer shows how many earlier retained events were
left out of the timeline. Use **Export selected** to save the selected incident locally.
Use **Capture current state…** to open the same local preview as **Help > Report a
problem…** with a fresh activity snapshot.

### Help > Report a problem…

Choose a problem category, affected module, symptom, expected behaviour and
observed behaviour using the closed choices. Unspecified details remain unknown;
no free-text field collects company information. Use **Copy report** to copy the
displayed text or **Save diagnostic ZIP…** to save the same preview locally with
its integrity manifest. [Diagnostic ZIP guidance](diagnostic_incidents.md#save-the-current-preview)

The report contains fixed activity
codes and selected true/false checks across application
workflows, including reports, database editing, CSV Summary, export, industrial
data, monitoring and parser profiles. Coverage is selective: not every click,
option, or failure can be recorded. It does not include input files, worksheet or
column names, filter values, paths, measurements, exception text, or screenshots.
It also includes validated technical build facts, relative event timing, explicitly
correlated workflow stages and error categories where observed, and bounded option
snapshots captured at selected operation boundaries. Earlier option snapshots can
survive the recent-activity ring filling up. Missing observations remain unknown.
It cannot by itself establish that a reported error has been reproduced.

Opening the dialog captures a fixed snapshot. Background operations do not change
the text you are reviewing. **Refresh snapshot** explicitly captures later activity.
Changing the problem choices updates the description of that same snapshot. An
explicit history clear invalidates earlier snapshots before copying.

Recent activity is kept in a bounded local history. Earlier activity may be offered
after startup; that offer does not mean the previous session crashed. Forced exits
can lose events still waiting to be saved, and the report marks known lost events.
If local storage is unavailable, the application can continue with incomplete
history. The report is not sent automatically.

Use **Clear activity history** to start a fresh local history. Wait for the
confirmation before repeating the workflow; an unsuccessful clear is reported
and is not presented as complete. Clearing local history does not erase text you
already copied to the system clipboard or reports exported elsewhere.

### Help > About

Opens the [Help, startup, and license](help_startup_and_license.md) reference page’s **About** dialog.

This dialog shows version information and project attribution.

### Help > Release notes

Opens the [Help, startup, and license](help_startup_and_license.md) reference page’s **Release notes** dialog.

Use it when you want to see what changed in the current release.

## Recommended workflow

For a new user, the simplest workflow is:

1. Open **Reports**, review the files and import the selected reports into a **database file**.
2. If needed, use **Modify Database** to clean up stored values.
3. If needed, use **Match Characteristic Names** so equivalent characteristics use a common name.
4. If needed, open **Tools > Industrial Data...**, test/sync industrial data, and refresh links.
5. If needed, open **Tools > Realtime Monitor...** after production sources are configured.
6. Open **Export Workbook** and create the final **Excel file**.

A practical version is:

- **Parse data** first.
- **Optionally modify the database**.
- **Optionally match characteristic names**.
- **Optionally sync industrial data**.
- **Optionally monitor enabled production sources**.
- **Export**.
- Use **Tools** for utility workflows such as **CSV Summary**, **Industrial Data...**, **Realtime Monitor...**, or **Enrich existing database metadata...**.
- Use **Tools > Parser Profiles...** when a supplier sends a report layout that Metroliza does not recognize yet.
- Use **Help** for manuals, **Release notes**, and **About**.

## Typical user journeys

### I just received new measurement reports

Use:

1. [Parsing](parsing.md)
2. [Export overview](export_overview.md)

### My references or headers are inconsistent

Use:

1. [Parsing](parsing.md)
2. [Modify Database](modify_database.md)
3. [Export overview](export_overview.md)

### The same characteristic has different names in different reports

Use:

1. [Parsing](parsing.md)
2. [Characteristic Name Matching](characteristic_name_matching.md)
3. [Export overview](export_overview.md)

### I only have a CSV and want a quick Excel summary

Use:

1. [CSV Summary](csv_summary.md)

### A supplier sent a report layout Metroliza does not recognize

Use:

1. [Parser Profiles](parser_profiles.md)
2. Create a handoff folder.
3. Add sample reports and checked expected values.
4. Send the handoff folder through the approved review process.

## Common confusion points

### Some dialogs are modal and some are not

Metroliza uses both modal and modeless dialogs.

- **Modal dialogs** stay in front and block other app interaction until you close them. Examples include **About**, **Release notes**, and **Characteristic Name Matching**.
- **Reports** remains embedded in the main window. **CSV Summary**, **Export** and other modeless workflows can stay open while you navigate.
- CSV Summary keeps one session with its own CSV/XLSX input, settings and last result.
  Changing the Reports database does not change that input. Close or Cancel keeps the
  existing wait-for-worker guard; return to the CSV window to finish or cancel active work.

In practice, this means some windows behave like a temporary popup, while others behave more like a separate workspace. **Modify Database** has its own editing window. Save and confirm the edits, or use Close and decide whether to discard them.

### Working across pages and windows

Opening another workspace does not close or recreate Reports. Review and selection stay
with its current source/database. When the selected database changes, already-open export
or editing windows may keep their previous database; the main window identifies those
windows. Check their displayed database before continuing.

### Context and navigation during a session

The main window and Reports share accepted source/database changes. Navigation preferences remember the chosen page; report selection and active operations remain session state. Check the current paths before starting work.

Reports also follows the selected application theme when you change it during the same session.

## Migrate from legacy tools

The legacy Group Comparison worksheet API and BOM Manager are deprecated.
Both remain available while the [proposed changes](../project/legacy_surfaces.md)
are under review. The final supported version will be announced in the
release notes. Keep your original workbooks, workspaces and BOM database.

### Recover settings that Export cannot apply

If Export cannot read your preference or recognize the selected preset,
it shows a warning and starts with **Main plots**. Opening the dialog leaves
that file unchanged. Check the preset and grouping before you apply a preset
or export. Either action saves your selection and replaces an unreadable
preference. To keep the old file, copy `~/.metroliza/.export_dialog_config.json`
first. For a legacy preset, Export keeps the old name in the file alongside
the new selection. Saved profiles are stored separately.

Workspaces that refer to a legacy page open on **Home**. Saving keeps the
original page name. If Metroliza warns that unknown fields will not be
saved, save a **new** workspace and keep the original for use with the
version that created it. For new comparisons, recreate the grouping in
Reports and check the groups and pairwise results in Group Analysis.
A workspace cannot reconstruct a BOM database.

### Export a legacy BOM Manager database

If the database is busy, wait for the other operation to finish and choose
**Try again**. Editing resumes when the table loads successfully.

If the editor cannot load the complete table, it disables editing. Keep
the original database and try a copy with the version that created it.
If the export fails, check that you selected the correct file and that
it contains the six fields listed below. Avoid creating a new empty
database in place of a missing one.

From a source checkout using the [development setup](../../CONTRIBUTING.md#setup),
pass the legacy BOM Manager database (usually `bom.db`) and a new `.json` filename
in an existing folder. In PowerShell, set `$env:PYTHONPATH = "src"` and run the
command starting at `python`.

```sh
PYTHONPATH=src python -B -m metroliza.app.legacy_bom_export "bom.db" "bom-export.json"
```

The UTF-8 export contains `schema_version` 1 and a `rows` array sorted by
`id`. Each row includes `id`, `product_reference`, `description`,
`part_reference`, `part_description` and `parent_id`. Parent IDs refer to
the original row IDs, and missing values are represented by JSON `null`.
The command reads the source database without modifying its tables and requires
an unused destination filename. Keep the SQLite database as your original.

If the command warns about cleanup, temporary files may remain in a
`.metroliza-bom-*` directory in the output folder. After an interruption,
check the selected filename before retrying. Publication may have finished
before the command reported the interruption.

### Find the replacement for Group Comparison

Use the **Group comparison** section of the exported HTML dashboard or the
**Group Analysis** workbook sheet when included in the export.
The [Group Analysis guide](group_analysis/README.md) explains how to read the
current output.
