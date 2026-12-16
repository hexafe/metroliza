# Export Overview

## What Export is for

Use **Export** to create an **Output workbook** (XLSX), a **Dashboard** (HTML),
or both from the selected **Database**. Check **Launch request** while work is
running. **Last export** identifies the database used for that run even after
you select another database. Hover for full input and output paths.

This is the main reporting step after [Parsing](parsing.md). It can also use optional
filtering, optional grouping, and a preset before the export runs.
After importing reports, you can choose the latest batch directly in Reports.
Its button shows how many reports were saved in the batch. Choose **Eksportuj całą bazę**
to export from the full database using your usual filters and groups.
Reopening the export from Home or with **Ctrl+E** keeps the scope you already selected.
During an export you can open CSV Summary to work on a separate file. Use **Stop export**
to cancel the running export. If two copies of Metroliza try to replace the same workbook,
the second must confirm the changed file again. Metroliza keeps a small hidden lock file
beside each published workbook, HTML report, workspace file or analysis ZIP.
Keeping the file lets all running copies use the same lock.

For grouped exports, read the HTML dashboard first. Export group analysis is
**HTML dashboard only**: Metroliza does not add the standard group-analysis report as
extra Excel worksheets. The workbook remains the editable measurement package with the
main exported sheets and selected workbook charts.

If you are new to the app, think of Export like this:

- choose the source **database file**,
- choose the output **.xlsx workbook**,
- optionally filter the data,
- optionally group the data,
- choose the export preset,
- choose the output options,
- use the dashboard for grouped comparisons when grouping is applied,
- run the export.

## Before you start

Before export, you usually need:

- a database created by [Parsing](parsing.md), and
- an output location for the final **Excel workbook**.

If you plan to compare groups, also plan to open the generated HTML dashboard after
export. Grouped analysis is dashboard-first, and Metroliza enables the dashboard
automatically when grouping is applied.

Optional preparation steps:

- [Modify Database](modify_database.md) if labels in the database need cleanup,
- [Characteristic Name Matching](characteristic_name_matching.md) if characteristic names need normalization before grouped analysis,
- [Export filtering](export_filtering.md) if you only want part of the database in the export,
- [Export grouping](export_grouping.md) if you want grouped analysis/reporting.

### Large workbooks

Workbook generation scales with the number of readings and the number of selected
charts. These measured examples used Fast Diagnostics with one reference and
144 synthetic measurements per report. Each run used a fresh Linux application
process on a ThinkPad P15.

| Reports | Measurements | Export time | Peak process memory | Workbook size |
| ---: | ---: | ---: | ---: | ---: |
| 300 | 43,200 | 19.4–19.9 s across two runs | 383–388 MiB | 6.5 MiB |
| 1,500 | 216,000 | 68.9–76.1 s across two completed runs | 918–921 MiB | 32.0 MiB |

An additional 216,000-reading run exceeded the benchmark time limit. The largest
observed gap in interface updates in the completed runs was about six seconds.
Real exports vary with the selected data and chart options. Use reference or
date filters to shrink large exports and save smaller workbooks when you only
need part of the database.
[Reports workflow benchmark](../../scripts/benchmark_ui_flows.py)

## Files

### Select a database file

Choose the database you want to export from.

Important behavior: selecting a new database resets the export’s current filter and grouping context.

In practical terms, when you change the database:

- previous filter selections are cleared,
- previous grouping selections are cleared,
- the Export dialog goes back to **not applied** for those optional steps.

This helps prevent accidentally reusing filters or groups from a different database.

The dialog keeps the selected database in a compact read-only field so long file paths do not stretch the window.

### Select an output file

Choose where the output should be saved.

For workbook and Google Sheets exports, choose a local **.xlsx file**.

For **HTML dashboard only**, choose a **.html dashboard file** instead.

The **Export** button stays disabled until the required output file for the selected preset is selected.

Even if you also use Google Sheets export, the local **.xlsx file** is still required and is always kept.

The suggested output name is `<database stem>_YYYY-MM-DD.xlsx`, using today's local date,
or `<database stem>_YYYY-MM-DD_dashboard.html` for HTML dashboard only. Without a database,
the suggestion is `export_YYYY-MM-DD.xlsx` or `export_YYYY-MM-DD_dashboard.html` in your
home folder. Existing suggestions get a numbered suffix; a name you have selected is kept.

Path fields keep the filename visible by shortening the directory in the middle. Hover
to see the full path, or use Ctrl+C, Copy or Copy path in the context menu to copy it.

## Data

This section controls which data is included before the workbook and dashboard outputs
are built. In the Export dialog, the status rows show whether each step is **Applied** or
**Not applied**.

### Select filters (optional)

Click **Edit...** next to **Filters** to open the dedicated filtering dialog.

Use this when you want to limit the export by:

- **AX**,
- **REFERENCE**,
- **HEADER**,
- part/revision/template metadata,
- sample number and sample number kind,
- operator,
- status code,
- filename,
- parser/template family, and/or
- measurement date range.

See [Export filtering](export_filtering.md) for details.

### Group data (optional)

Click **Edit...** next to **Grouping** to open the grouping dialog.

Use this when you want to assign parts into named groups for grouped reporting and dashboard
group comparison.

See [Export grouping](export_grouping.md) for details.

Important behavior: if grouping is applied, Export automatically enables the HTML
dashboard and includes standard group analysis there. The Excel workbook stays focused on
the main export sheets and selected workbook charts.

## Output

This section controls the overall export style and optional or automatic sidecar outputs.
The Export dialog also shows a **Deliverables** summary before you run the export.
Read this row when you want to confirm what Metroliza will create:

- the selected database,
- the local workbook or dashboard file,
- whether an HTML dashboard will be created,
- whether Google Sheets conversion is enabled,
- whether grouping is active, and
- whether industrial context is included.

### Export preset

The preset is shown first in the dialog and changes several other export option fields for you.

Available presets are:

- **Main plots**
- **Extended plots**
- **HTML dashboard only**

#### Main plots

Use **Main plots** when you want the core charts for faster day-to-day review.

This is the simpler preset for regular use.

#### Extended plots

Use **Extended plots** when you want a deeper report with extra summary output.

This is better when you want a more analysis-heavy dashboard/workbook package.

Select a preset to preview the outputs and chart settings it will use. Choose **Apply preset** to activate it.
With both paths selected, the status line asks you to apply the selected preset before export.
Use **Save options as…** to name the current chart and output options. Saved profiles appear in the preset list.

Use **Profiles → Export saved preset…** to write the selected saved profile to a
`.json` file. To share options from a built-in preset, first use **Save options as…**.
Use **Profiles → Import preset…** to validate a file, save its profile locally,
and select it for preview. Choose **Apply preset** when you want to use those options.
If the name already belongs to a profile with different options, choose **Yes**
to replace the saved copy or **No** to keep it. An already-applied copy keeps its
current options until you apply the replacement. Import matches names regardless
of case or Unicode composition, and keeps the existing name when it finds one
match. If more than one saved name matches, rename the incoming profile and retry.

The profile carries chart options and output choices, including the Google Sheets
checkbox. Excel, the HTML dashboard and the workbook sent for Google conversion
use the same analysis settings, including sort order and chart limits. Conversion
runs only when you start an export with that option. An HTML-only profile cannot
request Google conversion because there is no workbook to send.

Version 2 profiles can also carry an ordered list of grouping columns. The supported
names are `REFERENCE`, `PART_NAME`, `REVISION`, `TEMPLATE_VARIANT`, `SAMPLE_NUMBER`
and `DATE`. Export checks these against the current selection and previews the
number of groups and reports. Use **Whole database** and local Excel or HTML,
without a typed filter or industrial context. Clear existing grouping first.
The preview supports up to 2,000 reports and 12 groups. If the selection changes,
review the refreshed preview and apply again.

Version 1 profiles open automatically with no grouping columns, preserving your
current grouping. Files from a newer, unsupported version are refused. If the
preview lists an incompatibility, applying leaves the current settings intact.
Restrictions that affect only presentation, such as a workbook-only chart
choice, remain visible after applying.

Profiles stay separate from workspace files, paths, filters, manual group
assignments, measurement values and credentials.

If a saved profile is invalid or uses an unsupported version, Export explains why it was skipped.
You can still apply valid profiles. Use a compatible Metroliza version to open profiles saved in a
different format, or recreate invalid settings with **Save options as…**.

### Google Sheets version

You can optionally check **Google Sheets version**.

This means:

- Metroliza still creates the local **.xlsx file**, and
- it also tries to create a Google Sheets version.

The local Excel workbook remains the base editable output. If Google conversion fails,
the result keeps the workbook and identifies its local path.
When conversion succeeds, the final success message includes the Google Sheet link.
Use **Open workbook** to open the local Excel file.

Standard packaged Windows builds include Google Sheets sign-in. If the app reports
that the build lacks Google OAuth support, use a distribution with Google Sheets support.
If you run Metroliza from source, install `requirements-google.txt` in the same Python
environment as the app to enable interactive sign-in. See the [Google conversion guide](../google_conversion_smoke_runbook.md).

### Choosing the right output

Use this guidance when deciding which outputs to create:

- **Excel workbook only** is enough for routine exports when you need editable
  measurement sheets, selected workbook charts, and no grouped comparison review.
- **HTML dashboard plus workbook** is the normal review package when you want browser
  navigation, larger chart viewing, offline sharing, or grouped comparisons.
- **Grouped export** is dashboard-first. If grouping is applied, Metroliza creates the
  dashboard automatically even if you did not manually check **HTML dashboard**.
- **Google Sheets version** is only for cloud sharing/sync. It does not replace the
  local workbook or the dashboard used for grouped analysis.

### HTML dashboard

You can optionally check **HTML dashboard**. If grouping is applied, Metroliza turns this
on automatically because grouped analysis is written to the dashboard.

This adds a local `*_dashboard.html` file and a matching asset folder next to the
exported workbook. Keep the HTML file and its asset folder together when you move,
archive, or share the dashboard; the asset folder contains the files needed for chart
snapshots and offline dashboard viewing.

Use it when you want:

- a browser view of the exported charts,
- larger click-to-enlarge chart viewing, and
- a simpler way to review results without opening Excel first.

For grouped exports, this is also where the standard group-analysis summary, comparison
sections, statistics, cautions, and interpretation notes are shown.

Extended summary sections include a report metadata panel when available. It can show report count, sample count, date range, part, revision, template variant, template family, operator, sample kind, comment, and source file context.

Use the metric jump buttons at the top of the dashboard to move between measurements. Each metric section includes a return button back to that jump list.

Interactive Plotly histograms use the same bin range as the workbook/native histogram snapshots. Plotly scatter and trend views show points only, without connecting lines between samples.

CSV Summary has a separate **Large group layers** setting for very dense grouped point layers. Export dashboards do not use that CSV Summary-only control; they keep workbook chart snapshots plus interactive Plotly views where available.

This option does not replace the workbook. It adds a review file alongside it. When
grouping is applied, that review file is required for the grouped-analysis output.

#### Dashboard visuals

When **HTML dashboard** is enabled, use **Dashboard style > Change...** to adjust how
exported Plotly charts look in the HTML dashboard. The main choices are visual recipes,
saved themes, color palettes, group differentiation, marker size,
stat/reference line styling, and selected chart elements.

For a full plain-English guide to that dialog, see [Dashboard visuals](dashboard_visuals.md).

Use the recipes first for routine output:

- **Metroliza default** keeps Metroliza's normal dashboard styling.
- **Corporate contrast** is the routine report recipe. It tones population/baseline
  points down and keeps comparison groups prominent.
- **Accessible groups** uses stronger non-color differentiation for grouped comparisons.
- **Dense group scan** favors many visible comparison groups in dense dashboards.
- **Executive report** uses muted professional colors while keeping small comparison groups
  readable against a large population baseline.
- **Soft review** is a calmer exploratory palette with outlined comparison points.
- **Scientific sequential** is intended for ordered process states or ranked groups.
- **Nominal divergence** is intended for deviation around a real target or nominal.
- **Print mono** favors monochrome-friendly output.
- **Highlight story** makes one selected comparison stand out in a presentation.
- **Custom** keeps your manual choices.

Fine-tuning controls are meant for visual review, not data changes. Sliders are used for
relative visual adjustments with immediate preview, such as marker emphasis and
selected-element opacity. Exact values, such as line width or marker size, are also shown
numerically so you can type or step to a precise value when needed.

The dialog opens with recipes, saved themes, and preview visible. Use **Customize...** to
show detailed color, line, per-element opacity, and selected-element controls when routine
recipes are not enough. Selected-element controls are chart-aware: histogram/bar elements
show color, opacity, and pattern controls; scatter markers show marker size/shape/border
controls; line-like elements show width and dash controls.

### Industrial context

You can optionally check **Industrial context**.

This adds cached production context from accepted local links to the measurement export and writes industrial context/diagnostics worksheets when linked production-process records exist in the selected Metroliza report database.

Before using this option, follow the cache-first flow in [Industrial Data](industrial_data.md). In short: open **Tools > Industrial Data...**, choose **Open...** and select the Metroliza report database, configure the production source, run **Check access**, use **Fetch to cache...**, and refresh links.

If the report reference and production reference are not the same value, open **Production links...** after sync. Manual links connect one Metroliza report to one cached production row and take priority over automatic exact-reference links.

Export uses only local cached industrial rows from the Metroliza report database. It does not connect to production line databases or query Oznak while the workbook is being created. The chain is: Oznak sync fills the local cache, automatic link refresh or manual links create accepted local links, and normal export joins one accepted production link per report, prioritizing manual links. If no industrial rows have been synced or no report links exist yet, the normal export still works, but no industrial context is added.

The industrial data launcher also opens cached-row workbook export and CSV Summary cache
dialogs. These cache-only workflows can use a temporary cache, an opened Metroliza report
database, or a persistent industrial cache database. The launcher does not query
production databases while creating a workbook. **Export workbook...** creates a workbook
from cached rows in the active local industrial cache. **CSV Summary...** loads cached
production rows into the CSV Summary workflow, so the same filtering, grouping, dashboard,
workbook, and export controls are available for industrial data. Each cached row carries a
**source** value, so dashboards and groups can separate rows from different configured
production databases. When multiple sources have been cached, choose all sources or one
source before opening CSV Summary.

### Chart type

Available chart types are:

- **Line**
- **Scatter**

Use **Line** when you want charts that keep the sample number sequence visible.

Use **Scatter** when you want points shown in a simpler sequential order.

### Sort by

You can sort by:

- **Date**, or
- **Sample #**.

Choose the option that best matches how you want to read the workbook.

## Group analysis

Group analysis is dashboard-first and automatic:

- if grouping is **Not applied**, group analysis is off;
- if grouping is **Applied**, standard group analysis is added to the HTML dashboard and
  the dashboard is enabled automatically.

Export group analysis is not added as extra workbook sheets. Use the dashboard for the
group summary, per-metric comparison blocks, pairwise tables, plots, diagnostics, and
caution notes. Use the workbook for editable exported measurement sheets and selected
workbook charts.

## Advanced options

These settings fine-tune chart behavior. They are collapsed by default in the Export dialog, so you only open them when you need them.

Enter a whole number of 2 or more for **Violin min n** and a whole number of 0 or more for **Y-limit x**.
An invalid value stays visible with its error. **Use chart defaults** restores the current preset values.

### Min samplesize to generate violin plot instead of scatter

This controls when the extended report prefers a violin plot rather than a simpler scatter style.

A practical reading:

- lower values allow violin plots more often,
- higher values require more data before those plots are used.

### Increase the limits on the y-axis by as many times

This controls how much extra vertical space is added to summary-plot y-axis limits.

A practical reading:

- **0** keeps automatic limits,
- larger numbers increase the visual margin.

### Hide OK results?

Use this if you want the workbook to hide columns that only show OK results.

This can help reduce clutter when you mainly want to focus on results that need attention.

## Running the export

1. Select the **database file**.
2. Select the output file: an **Excel file** for workbook presets, or an **HTML file** for **HTML dashboard only**.
3. Optionally click **Edit...** next to **Filters**.
4. Optionally click **Edit...** next to **Grouping**.
5. Choose the preset and output options.
6. If grouping is applied, plan to review the HTML dashboard for group analysis.
7. Expand **Show advanced options** if needed.
8. Click **Export**.

While export runs, Metroliza shows a progress dialog with:

- status text,
- a progress bar, and
- **Cancel**.

### Cancel behavior

Cancel is cooperative.

When you click **Cancel**, the app sends a cancel request and waits for the export thread to confirm the stop. It is not an instant force-stop.

While **Stopping** is shown, the progress bar can still move as the worker
finishes its current step. Wait for the final **Export cancelled** message or
completion summary. If the **Output workbook** was already published, it remains
available in **Last export**. This also applies when Google conversion falls
back to the local workbook. Check the surviving files before retrying.

## What files/results you get

### Local Excel output

For workbook presets, Metroliza creates a local **.xlsx file** with the main exported
measurement sheets and selected workbook charts.
The **REPORT SCOPE** sheet records the source database name, filters, grouping, chart settings,
analysis method and its version, the Metroliza version and warnings. **Selected source reports**
counts distinct reports in the saved selection. **Parser IDs** lists the first twelve available parser IDs,
and **Data through (report date)** shows the latest known report date in that selection and flags
any unavailable report dates. **Analysed measurement rows** counts the rows that reached analysis
after filtering. Each chart shows its own sample size. Workbook viewers can display reliable USL,
LSL and sample size values before recalculating formulas. The workbook computes its average from
readings stored to three decimal places and keeps a preview where rounding is unambiguous. Cells
with an unverified result stay blank in previews until a spreadsheet application recalculates
their formulas. The dashboard can use higher precision.

For **HTML dashboard only**, Metroliza creates the dashboard file directly and does not
create a workbook. Google Sheets conversion is not used for dashboard-only output.

### HTML dashboard output and assets

When **HTML dashboard** is selected, or when grouping makes it automatic, Metroliza writes
the dashboard HTML file and its matching asset folder next to the workbook. Keep both
together. If the asset folder is missing after moving files, dashboard chart snapshots,
styles, or offline resources may not load correctly.
The dashboard lists the same report scope and warnings before the measurement charts.

### Optional Google Sheets output

If you enabled Google Sheets export, Metroliza also attempts that extra output, but the local Excel file still remains the primary saved file on your machine.

### Completion message

When export finishes, Metroliza shows a completion message. Depending on the result, this
message offers **Open workbook**, **Open dashboard**, **Show in folder**, and **Copy paths** for the files
this run produced. File links open the file they name; Google Sheet links work as before.
The completion message includes the same analysed row count and warnings as the generated files.
Diagnostics and omission details remain available in the message.

After you acknowledge the message, the **Last export** row keeps the outcome, local time,
artifact names, and the same actions until the next export starts in this window. Use **Analysis history**
to reopen recorded results between sessions. If a file was moved or deleted, an action warns you with its
path; locate the file or export again. Keep dashboard HTML and its assets together.

**Copy paths** copies the full local path of each workbook or dashboard file in the message or
**Last export** row to the clipboard, one per line, in the order shown. It never copies a
Google Sheet or other web link. Metroliza checks every file again when you click; if one was
moved, deleted or replaced, it warns you and leaves the clipboard unchanged.

Reports without a reference can still be exported. Group Analysis omits those measurements
from comparisons that require a reference and reports the omission. Add a reference to the
report metadata if those measurements should take part in a reference comparison.

When an export fails or omits requested output and has diagnostic details, use
**Show Details** or **Copy diagnostics** to inspect them. In the main window, **Help > Report a problem…**
lets you [preview and save a diagnostic ZIP](diagnostic_incidents.md#save-the-current-preview).
**Diagnostic incidents guide** explains how to work with saved incidents from supervised sessions.

## Keyboard shortcuts

**F1** opens the manual for the active window. In the Export filtering and Export
grouping windows, **Ctrl+F** focuses and selects the search text for the focused
list. From other controls it selects the first available search on the visible
tab. In grouping, Ctrl+F also selects the scope expression when that field has
focus; it does not apply the expression. Disabled controls do not run commands,
and a modal window owns its shortcuts until closed.

Use **Alt+letter** for the underlined letter on a button. Tooltips show these
shortcuts. The Export window uses:

| Shortcut | Button |
| --- | --- |
| Alt+B | Browse (database) |
| Alt+R | Browse (output) |
| Alt+E | Edit... (filters) |
| Alt+F | Clear filters |
| Alt+D | Edit... (grouping) |
| Alt+G | Clear grouping |
| Alt+N | Change... (dashboard visuals) |
| Alt+A | Show / Hide advanced options |
| Alt+X | Export |
| Alt+C | Close |

In Export filtering: **Alt+A** applies filters, **Alt+S** resets the draft,
**Alt+C** cancels, **Alt+N** toggles Reports with at least one NOK, **Alt+T** selects today, and
**Alt+B** selects the beginning of time. **Alt+R** keeps its existing Date range
command.

In Export grouping: **Alt+A** creates or adds, **Alt+R** renames a group,
**Alt+M** removes from a group, **Alt+D** deletes a group, **Alt+U** uses grouping,
**Alt+S** resets changes, and **Alt+C** cancels. Existing Enter, Space and Delete
behaviour in the lists is unchanged.

## Which manual to read next

Use these follow-up pages based on what you need:

- [Export filtering](export_filtering.md) — how filtering choices work.
- [Export grouping](export_grouping.md) — how to create and save groups.
- [Group Analysis guide](group_analysis/user_manual.md) — how to read grouped statistical output.
