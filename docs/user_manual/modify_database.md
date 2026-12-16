# Modify Database

## Keyboard shortcuts

**Ctrl+F** focuses and selects the search field on the current tab, including
each Normalize values subtab, Report records, and Measurement rows.
**Ctrl+S** opens the confirmation for Save changes. **Ctrl+W** or **Esc** closes with
the same unsaved-change guard. **F1** opens this manual. **Alt+B**, **Alt+A**
and **Alt+C** remain secondary alternatives for database selection, Save changes and Close. Disabled buttons do nothing. Button tooltips show their
Alt shortcuts; an open modal dialog owns its own keyboard commands.

## What this tool changes

Use **Modify Database** when you want to edit stored metadata values that are already inside a Metroliza **database file**.

This tool supports two kinds of cleanup:

- normalizing repeated text values across the database, and
- correcting individual report or measurement records.

Use it for saved values such as:

- **REFERENCE**,
- **SAMPLE NUMBER**, and
- **HEADER**,
- report date/time,
- part name and revision,
- operator and comment fields,
- measurement characteristics, and
- measurement values/tolerances/status.

These edits change the stored values in the database itself. They are not temporary display-only changes.

## Before you start

You must select a **database file** before you can save changes.

If the dialog was opened from the main window with a database already selected, it may already be filled in. If not, use **Select database**.

Choose the `.db` file that was created or updated by [Parsing](parsing.md). If you select the wrong file, the tables may be empty or may show values from another job.

## Tabs

The dialog has three tabs.

### Normalize values

This tab keeps the original global cleanup workflow.

It is split into three field tabs:

#### REFERENCE

This table shows the distinct **REFERENCE** values stored in the database.

Use it when reference names need to be corrected or standardized.

#### SAMPLE NUMBER

This table shows the distinct **SAMPLE NUMBER** values stored in the database.

Use it when part or sample identifiers need cleanup.

#### HEADER

This table shows the distinct **HEADER** values stored in the database.

Use it when measurement headers need to be renamed or standardized.

Each field tab has:

- a search box,
- **Original value**,
- **New value**, and
- **Occurrences**.

Edit **New value**. **Original value** stays read-only, and **Occurrences** shows how many rows currently use that value.

Because this tab edits distinct values, a change applies everywhere that old value appears.

### Report records

This tab edits one report row at a time.

Editable fields include:

- **REFERENCE**,
- **DATE**,
- **TIME**,
- **PART_NAME**,
- **REVISION**,
- **SAMPLE_NUMBER**,
- **OPERATOR_NAME**, and
- **COMMENT**.

Read-only context columns such as **REPORT_ID**, **FILENAME**, and **TEMPLATE_VARIANT** help identify the row.

Search by source path, reference, sample number, date, parser or metadata profile.
Use **With warnings** to find saved reports with warnings that may need attention.
Select a report and open **Report details** to see its source, parser, measurement
counts, stored warnings and selected metadata evidence. A warning can still be
useful context after you have corrected a field.

Changing report identity fields such as reference, date, time, part name, revision, or sample number also refreshes the report identity hash used for duplicate detection.

### Measurement rows

This tab edits one measurement row at a time.

Editable fields include:

- **HEADER**,
- **SECTION_NAME**,
- **FEATURE_LABEL**,
- **CHARACTERISTIC_NAME**,
- **CHARACTERISTIC_FAMILY**,
- **DESCRIPTION**,
- **AX**,
- **NOM**,
- **+TOL**,
- **-TOL**,
- **BONUS**,
- **MEAS**,
- **DEV**,
- **OUTTOL**, and
- **STATUS_CODE**.

Read-only **MEASUREMENT_ID** and **REPORT_ID** columns identify the measurement and its report.

Changing **OUTTOL** or **STATUS_CODE** refreshes the stored NOK/status summary for the owning report.

The report and measurement tabs also include a search field above the table. The search matches the current text of every column (including cells you have edited but not saved) and updates shortly after you stop typing.

These two tabs load their rows the first time you open them, so a large database opens immediately. A progress bar shows while the rows are being read.

## How editing works

Values are edited **in place**.

That means you click directly in a table cell and change the text there. You do not open a separate editor for normal one-by-one edits.

The tool supports row selection in the visible table.

### Empty cells and numeric fields

In **Report records** and **Measurement rows**, clearing an editable cell saves that value as empty/`NULL`.

In **Normalize values**, an empty **New value** means "rename this stored text to blank" for every matching occurrence. Use that only when you really want the stored text cleared everywhere.

For numeric measurement fields such as **NOM**, **+TOL**, **-TOL**, **BONUS**, **MEAS**, **DEV**, and **OUTTOL**, enter plain numbers. A blank numeric cell clears the value. Do not type units, comments, commas as thousands separators, or words into numeric cells.

## How to rename one value

1. Open **Modify Database**.
2. Select the correct **database file** if needed.
3. Find the value you want to change in the correct table.
4. Edit the cell directly.
5. Repeat for any other values.
6. Click **Save changes**.
7. Review the confirmation message.
8. Confirm to write the changes to the database.

## How to rename many values at once

This dialog also supports bulk renaming.

### Multi-selection

You can select multiple rows in a table.

Useful selection patterns include:

- selecting multiple separate rows, and
- using **Shift** to select a range.

### Bulk rename with Enter / Return

If you have multiple rows selected in one table:

1. Select the rows you want to rename.
2. Press **Enter** or **Return**.
3. A rename prompt appears.
4. Type the new value.
5. Confirm.

The selected rows in that normalization table are updated to the same new value.

This is useful when several old labels should all become one standardized label.

Bulk rename is intended for the **Normalize values** tab. Use direct cell edits for report and measurement record corrections.

## Saving changes safely

### Save changes

**Save changes** does not write each edit immediately as you type.

The confirmation previews up to 12 changes across the normalization and record
tabs. The warning **Save includes all pending changes** means **OK** saves every
pending change to the selected database, including those outside the preview.
**Cancel** keeps your draft open without writing it.
The existing **Changes applied** message confirms a successful save. If you
close with **Unsaved database changes**, choose **Cancel** to keep editing
or **Discard** to lose those edits.

### Close

**Close** asks before discarding pending changes. Choose **Cancel** to keep editing
or **Discard** to close without saving them.

If you have typed edits but have not clicked **Save changes**, those edits are not written to the database.

## Recovery and validation

### Back up or restore a Reports database

1. Open the Reports database you want to protect. Check its name in the main window.
2. Choose **File > Back up Reports database…**. Confirm the source shown in the dialog and choose a new backup file.
3. Click **Verify and back up** and wait for confirmation. The backup contains committed database changes. Save any edits you want to keep before starting the backup.

To recover, choose **File > Restore database copy…**. Select the saved backup and an unused destination, then click **Verify and restore**. After verification succeeds, use **File > Open database…** to inspect the restored copy before returning to work. The backup and the currently open database remain available throughout the restore.

If verification fails or the destination already exists, keep the original files and read the error shown in the dialog. Retry with a verified Reports backup and a new filename. Keep Industrial cache backups in the Industrial workflow.

To open a supported older Reports database, choose **File > Restore database copy…**. Select the older database or its backup, check **Upgrade to the current Reports schema**, and choose a new destination. The copy includes committed changes still in the original database's write-ahead log. When verification succeeds, use **File > Open database…** to open the upgraded copy. Use the same restore dialog with the checkbox clear when you need a copy in the older database format.

If a Reports operation upgrades an older database in place, Metroliza first saves a verified copy in the same folder. Look for `metroliza-reports-pre-migration-<id>.sqlite`. If verification or the upgrade fails, keep the original files and use the verified recovery copy with **File > Restore database copy…**.

### I selected the wrong database

Click **Select database** and choose the correct `.db` file. Check that the values in the tables match the reports you meant to edit before saving changes.

If you already saved changes to the wrong database, close the dialog, reopen the correct database, and restore the wrong database from a backup or re-parse the original reports if needed.

### The database is invalid or cannot be read

Select the `.db` file created by Metroliza Parsing. Do not select an Excel workbook, CSV file, archive, report PDF, or unrelated SQLite file.

If the file should be a Metroliza database but still will not load, close the dialog and try opening the database from the main window workflow. If it still fails, keep the file unchanged and contact support with the error message.

### The tables are empty

Empty tables usually mean one of these:

- the selected database has no parsed reports yet,
- the search box is filtering all rows out,
- the selected file is not the database you intended to edit, or
- the selected database contains a schema Metroliza cannot use for these tables.

Clear the search box first. If the tables are still empty, choose the database created by Parsing or parse reports into a new `.db` file.

### Save changes says there are no changes

This means Metroliza did not detect any edited cells.

Check that you changed an editable cell, not a read-only identifier column such as **REPORT_ID** or **MEASUREMENT_ID**. If you changed a value and then changed it back to the original text, there is nothing to save.

### Saving changes fails

Do not keep editing the same open dialog after a failed save. Note the error message, close the dialog, and reopen the database to check what was saved.

Common causes are a read-only database file, a database opened by another process, an invalid value such as an unsupported **STATUS_CODE**, or a file that is not a Metroliza report database.

## Notes and cautions

### This updates stored values in the database

Be careful with broad renames and record edits. Once saved, these changes affect the stored data that later exports, filtering, grouping, workbook output, and HTML dashboard output will use.

Before saving a broad normalization or replacing values across several records, keep a separate backup of the database. Review the record IDs, occurrence counts and before/after values in **Save changes**. Keep the original PDF, CSV or Excel files to verify the source values or import them again.

Run any analysis that used the edited database again to refresh its results.

### Match the command to the change you need

- Use **Modify Database** to correct the values Metroliza has already stored, such as a report reference. A measurement edit also changes the stored measurement used in future analyses.
- Use [Characteristic Name Matching](characteristic_name_matching.md) to group different characteristic names under the same name for analysis or export while retaining the stored names.
- Use [Export filtering](export_filtering.md) to include or exclude records for one export or analysis while retaining them in the database.
- To replace source data, correct a copy of the original file in the appropriate editor and import it through Reports. Modify Database writes to SQLite and leaves the source file intact.

### Do not rely on hidden controls

The dialog contains an internal **Undo** button in code, but it is not part of the active visible layout. Treat **Save changes** and **Close** as the real user actions available in this tool.

## Export a legacy BOM

Follow the [development setup](../../CONTRIBUTING.md#setup), then run the
export command from the repository root.

```sh
PYTHONPATH=src python -B -m metroliza.app.legacy_bom_export SOURCE OUTPUT
```

In PowerShell, run these two commands from the same directory.

```powershell
$env:PYTHONPATH = "src"
python -B -m metroliza.app.legacy_bom_export SOURCE OUTPUT
```

Supply the path to the existing SQLite database containing the legacy `bom` table as `SOURCE`. The old default was `bom.db` in the directory where you ran BOM Manager. Supply a new `.json` filename in an existing folder as `OUTPUT`. The command refuses an occupied filename.

The export uses read-only SQLite access and includes committed data from the write-ahead log. The version 1 JSON contains the BOM rows' `id`, `product_reference`, `description`, `part_reference`, `part_description`, and `parent_id` fields. Use the JSON to inspect or transfer those fields. Keep the original BOM database for recovery.

## Pending edits

Bold cells and their before/after tooltips mark unsaved changes. The footer counts
record cells and normalization values separately: one normalization value can affect
all its listed occurrences. Searches can hide pending edits without removing them.
The database path above the tabs identifies the database owned by this editor.

**Save changes** validates every changed record field, then shows up to 12 changes with bounded
values and record IDs or normalization occurrence counts. The save includes every pending
change, including entries outside that sample. Friendly headers keep the technical
field name in their tooltip. A successful save closes the window. A failed transaction keeps the edits. Close offers Discard or Cancel while edits remain.

If another operation changed a cell you are editing, changed the number of matches
for a normalization, or replaced the selected database, reopen the editor to review
the latest data. For overlapping normalizations that change the shown counts, save
one replacement at a time.

Each successful save stores a sample of up to 12 changes, including before and after
values where available, in the edited database. Metroliza keeps the latest 100 such
records per database. Anyone who receives a copy of the database also receives its
edit samples. Keep a separate backup if you need to restore an entire edit.
