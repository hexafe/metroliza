# Characteristic Name Matching

## What name matching solves

Use **Characteristic Name Matching** when the same measured item appears under different report or export metric names.

This tool tells Metroliza that one metric name found in reports should be treated as another shared metric name during supported analysis outputs.

This is especially useful before export when inconsistent report naming would otherwise split the same measurement into separate Group Analysis rows.

A simple example:

- one report uses **TP GAP**,
- another report uses **AA-C11 - TP**.

If they mean the same measured item, create a match so Group Analysis uses one shared metric name.

## What changes, and what does not

Matches are stored in the selected Metroliza report database. They are lookup rules, not data-cleaning edits.

That means:

- the original parsed and stored report values are not rewritten,
- the broader workbook raw/measurement sheets keep the original stored values,
- currently, **Group Analysis** uses these matches when it builds metric identities,
- other export sheets only use these matches if a separate code change explicitly connects them to this mapping table.

## Main dialog overview

The main dialog contains:

- a **Database file** field showing the report database whose matches you are editing,
- **Browse DB** to choose a different Metroliza database,
- a searchable **Report/export names in this database** table,
- a **Saved name matches** table,
- action buttons:
  - **Add from selected**
  - **Add manually**
  - **Edit selected**
  - **Delete selected**
  - **Import matches**
  - **Export matches**
  - **Close**

The report/export names table shows names already found in the selected database, with counts for references, reports, and measurement rows. Select a row there when you want to avoid typing the original name manually.

The saved matches table shows:

- **Original export name** - the report/export metric name found in imported data,
- **Use this common name** - the shared metric name to use in supported analysis outputs,
- **Apply to**
- **Reference**

The list is database-backed. If you switch the database file, you are viewing and editing the matches stored in that database only.

## Creating a match

Use **Add from selected** after selecting a report/export name from the database-backed list.

Use **Add manually** only when you need to type a mapping that is not currently visible in the selected database.

**Add from selected** opens the same editor as manual add, but it pre-fills the original report/export name from the selected row. It also starts with the same name as the common name and **All references** selected, so you only change the fields that need to be different.

The editor includes these fields:

- **Original report/export name**
- **Use this common name**
- **All references / One reference only**
- **Reference**
- an impact preview showing how many rows, reports, and references the match would affect.

### Original report/export name

Select the report/export metric name exactly as it appears in the imported report data.

Use the specific name that needs replacement, for example `TP GAP`.

### Use this common name

Enter the shared metric name that should be used for supported analysis outputs, for example `AA-C11 - TP`.

### All references / One reference only

Choose whether the match applies across the database or only when the report belongs to one reference.

### Reference

This field is used when the match is limited to **One reference only**.

Use the exact reference value used in the database/export context.

### Clear, Cancel, and Save match

In the add/edit window:

- **Clear** empties the fields and returns the scope to **All references**. It does not delete saved matches.
- **Cancel** closes the add/edit window without saving the current entry.
- **Save match** validates the fields and stores the match in the selected database.

## Global vs single-reference scope

### All references

Use **All references** when the report metric name should always resolve to the same shared metric name.

Example:

If **TP GAP** should always be treated as **AA-C11 - TP** no matter which reference the report comes from, use **All references**.

### One reference only

Use **One reference only** when the same report metric name can mean different things for different references.

Example:

If **TP GAP** means **AA-C11 - TP** only for one reference, but means something else in another context, create a one-reference-only match and specify that reference.

Reference-specific matches are the safer choice when a short report name is reused in different contexts.

## Editing and deleting

### Edit selected

1. Select a row in the saved matches table.
2. Click **Edit selected**.
3. Update the fields.
4. Save the match.

### Delete selected

1. Select a row in the saved matches table.
2. Click **Delete selected**.
3. If you may need to recover the rule, choose **Export matches** and save a copy before continuing.
4. Confirm deletion after checking the alias, common name, and scope.

Deleting a match stops Metroliza from using that replacement rule in future work.
Confirmed deletions also keep the previous rule in the local database for recovery.
The database retains the latest 100 deleted rules. Import the saved JSON or CSV file to restore
a rule after checking its scope.

## Troubleshooting

### A button is disabled

Disabled buttons usually mean a required selection is missing.

- **Add manually**, **Import matches**, and **Export matches** need a selected database.
- **Add from selected** needs a selected database and a selected row in **Report/export names in this database**.
- **Edit selected** and **Delete selected** need a selected row in **Saved name matches**.

If the database path is empty, click **Browse DB** first.

### The search shows no report/export names

If the message says no names match the current search, clear or shorten the search text.

If the message says no report/export names were found in the database, check that you selected the database created by Parsing and that it contains parsed measurement rows. If the database is empty, parse reports first and reopen this dialog.

### Add from selected does nothing

Select one row in **Report/export names in this database** first. If no rows are visible, clear the search or choose the correct database.

## Move name matches between databases

Use **Export matches** and select **Metroliza name matches** to save a versioned JSON file
for reuse in another workspace or database. The file contains the saved original and shared
names and their global or reference scope. It carries no report measurements, database paths,
or credentials. Choose **Import matches** to preview and apply the file in the selected database.
Version 2 files record the lookup order. A reference match takes priority over a global
match. Version 1 files use the same order and can be imported and exported again as
version 2. Exported mappings are sorted by exact name and scope so the same matches
produce the same file regardless of the order in which you added them.
The JSON format supports up to 5,000 mappings and a 1 MiB file. Metroliza rejects files made
with an unsupported format version and asks you to resolve conflicting saved rules before export.
Each imported alias and scope can appear once. Replacing an existing JSON file requires
confirmation for the exact destination.

### Export CSV

Use **Export matches** and select **CSV files** for a spreadsheet or an external mapping system.

This is useful for:

- backup,
- reuse on another machine,
- reviewing/editing matches outside the app.

The exported CSV uses these columns:

```text
alias_name,canonical_name,scope_type,scope_value
```

### Import CSV

Use **Import matches** to load either a saved Metroliza JSON file or an existing CSV.

Before saving, review the Added / Replaced / Unchanged counts and the old → new names
for replacements. **Cancel** is the default and saves nothing. Choose **Import only new**
to keep existing matches or **Import and replace N** to allow replacements.
If affected rules change after preview, the
import aborts without saving. Preview the file again.
Export the current rules first if you may need to restore a rule that the import
replaces.

This is useful when you already maintain a mapping list externally or want to load many matches at once.

Use:

- `alias_name` for the original report/export metric name,
- `canonical_name` for the shared metric name,
- `scope_type` as `global` or `reference`,
- `scope_value` for the reference value when `scope_type` is `reference`.

## Validation and remediation reports

CSV import includes validation.

That means Metroliza checks the CSV data before importing it.

Possible validation issues include:

- wrong header/schema,
- missing original or shared metric names,
- invalid `scope_type`,
- missing `scope_value` for reference-scoped rows,
- duplicate collisions for the same alias/scope combination.

### If the CSV header is wrong

The app shows an import error explaining the expected header:

```text
alias_name,canonical_name,scope_type,scope_value
```

### If row validation fails

The app shows a validation summary and lets you inspect more detail.

If row-level issues exist, the app can also offer to save a **remediation CSV report**.

Use that remediation file as a to-do list for fixing the import data and retrying.

## Example scenarios

### Example 1: Global metric normalization

You have reports where the same feature appears as:

- **TP GAP**
- **AA-C11 - TP**

Create a match:

- **Original report/export name:** `TP GAP`
- **Use this common name:** `AA-C11 - TP`
- **Apply to:** `All references`

### Example 2: Reference-specific normalization

A short name is only safe for one reference.

Create a match:

- **Original report/export name:** the short/local report metric name
- **Use this common name:** the shared standard metric name
- **Apply to:** `One reference only`
- **Reference:** the exact reference where the rule should apply

## When to use this relative to export

If characteristic names need normalization, it is usually best to set up **Characteristic Name Matching** before running [Export overview](export_overview.md).

That helps the **Group Analysis worksheet** combine and label metrics using the common names you intended, while the raw stored report values remain unchanged.

A match for the report's reference takes priority over a match for all references. Group Analysis
uses the original name when neither scope has a match. Different original names can share one
common name. Multiple rows in the same scope that produce the same common name also work as one match.

If rules at the applicable scope give different common names, Group Analysis stops the export and
keeps the last complete output. Open **Characteristic Name Matching**, select the row whose common
name you want to keep, then choose **Resolve conflict** and confirm. All rows in that scope will
use the selected name. Later edits apply to the whole scope. **Delete selected** is available for
scopes with one saved row.

## Saving, closing and keyboard commands

Successful add, edit, delete and CSV import operations save immediately to the database
shown in this window. Close does not undo saved matches. The editor inside Add/Edit
uses **Ctrl+S** for Save match; the outer matching window has no separate Apply stage.
Use **Ctrl+E** for Add manually, **Ctrl+Shift+E** for Edit selected, **Ctrl+F** for
search and **Ctrl+W** or **Esc** for Close. Disabled actions stay disabled by keyboard.

The main window resumes one matching session. It can stay on its earlier database
when the main workspace changes; its database path remains authoritative and the
workspace shows a notice. Browse DB switches only after the normal workspace guards
accept the new database. An active CSV operation keeps its existing database.
A visible matching session blocks report review/import against that same database.

See the [keyboard command matrix](keyboard_shortcuts.md) for primary keys, active-window
behavior and secondary shortcuts.
