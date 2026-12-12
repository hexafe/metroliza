# Export Grouping

## What grouping is for

The **Data grouping** dialog lets you assign exported parts into named groups.

Open it from the Export dialog by clicking **Edit...** next to **Grouping**.

Use grouping when you want to:

- compare named groups in the export,
- prepare data for dashboard group analysis, or
- organize a mixed population into smaller logical sets.

Grouping affects the export workflow. It does not replace filtering.

## Reusing grouping rules

In Reports, select **Whole database**, open **Grouping**, and choose **Grouping rules…**.
Enter a preset name and add a name, color and rule for each group. Use **Up** and **Down**
to set the order in the preset and preview. Rules use the report fields `Reference`,
`Part`, `Revision`, `Template`, `Sample` and `Date`. For example, use
`Reference = "001" AND Date >= 2026-01-01`. References and sample numbers are text,
so `"001"` and `"1"` select different values.

In the rule editor, press **F1** or choose **Help → Grouping rule help** for the syntax and preview.

**Preview** evaluates the reports with measurements in the current export selection
in the background. You can edit the draft or cancel while it runs. Editing a rule
discards the pending result. Choose **Preview** again for the changed draft.
The **Filter rows** search in the manual grouping dialog only narrows that dialog's lists.
The rule preview shows the count for each group, overlaps and unassigned reports.
Edit overlapping rules before using the grouping. If any report matches no rule,
edit the rules or select **Assign remaining reports to POPULATION** to enable **Use rule grouping**.
The status confirms when unassigned reports will join POPULATION.
**Use rule grouping** replaces the current grouping for local XLSX and HTML exports.
Preview again if you change the database or Export filter. If the selected reports
or their grouping fields change before export, the export asks for a fresh preview.

**Save preset…** writes a version 2 JSON file with the ordered definitions, group IDs
and styles. Renaming, recoloring or moving a group keeps its ID. A new group gets
a new ID even if you reuse a deleted name. Editing and previewing leave source rows
unchanged. Each open editor keeps its own draft.
**Open preset…** opens those definitions as a draft and requires a fresh preview.
Version 1 presets and workspace drafts still open. Saving them again records the
same rules for overlaps and unassigned reports in version 2. You must still confirm
**POPULATION** for the current selection.
The change is one-way: older Metroliza versions cannot open version 2 presets or
workspaces that contain a version 2 grouping draft, and report them as unsupported.
The export selection and report membership are resolved afresh in the current database.
Files with unsupported versions or fields show an error and leave the current draft available.

To keep the rule definition with the current Reports workspace, choose **Keep draft**
or **Use rule grouping**. Close **Grouping**, then choose **File → Save workspace…**.
When you open that workspace, reopen **Grouping → Grouping rules…** to edit the saved
definition. Use **Preview** and then **Use rule grouping** to assign reports in the
currently selected export scope. If the workspace asks you to locate a moved database,
choose the original database or an unchanged copy.

This workflow supports up to 12 groups and 2,000 reports per preview. Narrow the Export
filters or simplify the rules if the preview exceeds its work budget. The Reports typed
measurement filter and industrial context are separate modes. Use the other **Grouping**
controls to assign reports manually.

For rule grouping, **Group Analysis** lists each group's ID, label, role and color.
The workbook and HTML use the preset order for those definitions and descriptive stats.
If you assigned unmatched reports to **POPULATION**, its definition appears last.
For a paired XLSX and HTML export, the workbook has the analysis tables and the HTML
has the analysis plots.

## Understanding the four panes

The dialog is built around four main panes.

### REFERENCE

This pane lists references in the current export scope.

Use it to focus the **PART #** pane on one reference at a time.

Double-clicking a reference is also a shortcut into group creation.

### PART #

This pane lists the available parts/rows for the selected reference.
Search by part name, sample number or file name across all reports in that reference.
The pane shows how many matches are displayed. Refine the search to reach reports outside the preview.

Rows are shown with identifying details so you can tell items apart.

The label now includes more report metadata when it is available, such as:

- sample number and date,
- part name,
- revision,
- template variant,
- status or NOK count,
- operator name, and
- file name.

You can multi-select parts here.

Double-clicking a part is a shortcut into group creation.

## Filtering rows in the grouping dialog

Use **Filter rows** to narrow the rows shown in the dialog before assigning groups.

If you already applied Export filters, the grouping dialog starts from that same export scope.
Reference and part filters limit the report list directly. Dimension, header, AX, status,
date, NOK-only, and combined filter-expression filters limit grouping to reports that have
matching measurement rows.

The filter accepts clear field names when those fields are available:

- `Reference`
- `Sample`
- `Date`
- `Part`
- `Status`
- `Supplier`

Example: `Supplier=SUPPLIER AND Date>=2026-05-01`

Use `*` as a text wildcard and `IN` for multiple allowed values. For example:
`Supplier IN (SUPPLIER, Partner*) AND Part IN (body*, cap)`.

### GROUPS

This pane lists existing groups.

A default group named **POPULATION** always exists.

- **POPULATION** means unassigned/default rows.
- User-created groups are color-coded.
- The list also shows a count, such as `Group A (n=12)`.

Double-clicking a group opens the rename flow.

### PART IN SELECTED GROUP

This pane shows the parts that belong to the currently selected group.

Use it to review or remove members from a group.

## Understanding POPULATION

**POPULATION** is the default/unassigned group.

If a part is not assigned to one of your custom groups, it belongs to **POPULATION**.

If you remove a part from a custom group, it goes back to **POPULATION**.

If you delete a custom group, its parts also go back to **POPULATION**.

## Creating groups

### Create a new group from selected parts

1. In **PART #**, select one or more parts.
2. Click **Create or add**.
3. Enter the group name.
4. Confirm.

If the group name is new, a new group is created.

If the group name already exists, the selected parts are added to that existing group.

### Create a group from the selected reference

To group the visible parts for one reference:

1. Select the reference in **REFERENCE**.
2. Check the rows currently visible in **PART #**.
3. Double-click the reference, or press **Enter** while **REFERENCE** has focus.
4. The group name is prefilled from the reference name.
5. Confirm the name or type a clearer name.

This uses the selected reference's visible **PART #** rows as the target set. If you used
**Filter rows** or a **PART #** search, review the visible rows first so you do not group
less than you intended.

If the Export filter scope contains exactly one reference and one header/dimension, the
group name is prefilled as `REFERENCE-DIMENSION`. For example, after filtering Export with
`Reference=REF1 AND Dimension=VAL1`, double-clicking `REF1` suggests `REF1-VAL1`.

You can also select visible rows in **PART #** directly and press **Enter** or click
**Create or add**. That is better when one reference contains rows that belong to
different groups.
Create or add uses the last active parts pane even after focus moves to its button.
The name prompt states the selected count and source pane.

### Simple examples

- To compare suppliers, select rows from `Supplier A`, click **Create or add**, and name
  the group `Supplier A`. Repeat for `Supplier B`.
- To compare two revisions of one part, filter rows to `Part=Housing`, select the Rev A
  rows, and create group `Rev A`. Then select the Rev B rows and create group `Rev B`.
- To put one complete reference into a group, select it in **REFERENCE** and press
  **Enter**. Confirm the prefilled group name or replace it with a friendlier name.

### Color-coded groups

Custom groups are automatically color-coded so they are easier to distinguish in the dialog.

**POPULATION** keeps the default background color.

## Renaming, removing, and deleting

### Rename group

1. Select a group in **GROUPS**.
2. Click **Rename group**.
3. Enter the new name.

You can also double-click the group to open the rename flow.
New and existing names are compared after trimming, with case sensitivity as in Create or add. Renaming
to an existing name is rejected, including for POPULATION; the same name does nothing.

### Remove from group

1. Select a custom group.
2. In **PART IN SELECTED GROUP**, select the part or parts you want to remove.
3. Click **Remove from group**.

The removed items return to **POPULATION**.

### Delete group

1. Select a custom group in **GROUPS**.
2. Click **Delete group**.
3. Confirm deletion.

Deleting the group does not delete the parts. It only removes that custom group assignment and returns its members to **POPULATION**.

You cannot delete **POPULATION**.

## Saving grouping into Export

The bottom of the dialog has two important actions:

### Use grouping

This saves the current grouping setup back into the Export dialog.

When you click **Use grouping**:

- the grouping dialog closes,
- Export stores the current grouping data,
- the Export dialog marks grouping as applied.

Important behavior: if grouping is applied while **Group analysis** was **Off**, Export automatically switches it to **Standard** so grouped analysis can be included.

### Clear grouping

This closes the dialog and tells Export not to use grouping.

If you choose this, Export clears the saved grouping context and marks grouping as not applied.

## How grouping affects exported reports

Grouping matters because it changes how the export can compare data.

In practical terms, grouping lets the dashboard compare named groups rather than treating
everything as one undivided population.

This is especially important for the Export HTML dashboard, where standard group analysis is
added automatically when grouping is applied.

The grouping dialog still keys rows by `report_id`; the richer labels are only for display.

When grouping is applied, the existing Group Analysis output uses those group assignments
for separated statistics and plots in the dashboard. To compare `REF1-VAL1` against another
reference/dimension slice, create one group for each scoped slice, click **Use grouping**,
and run the export with grouping applied.

## Keyboard and double-click shortcuts

The dialog includes several shortcuts.

### Double-click shortcuts

- Double-click a **REFERENCE** item to select the visible **PART #** rows for that
  reference and start group creation with the reference name prefilled.
- Double-click a **PART #** item to start group creation from the selected visible parts.
- Double-click a **GROUPS** item to rename that group.

### Keyboard shortcuts

- Press **Enter** while the **REFERENCE** list has focus to select the visible **PART #**
  rows for that reference and start group creation with the reference name prefilled.
- Press **Enter** while the **PART #** list has focus to start group creation for the
  selected visible parts.
- Press **Enter** while the **GROUPS** list has focus to rename the selected group.
- Press **Enter** while **PART IN SELECTED GROUP** has focus to keep focus in that pane; it does not apply or clear grouping.
- Press **Delete** or **Backspace** in **PART #** to remove the selected parts from their current custom group and return them to **POPULATION**.
- Press **Delete** or **Backspace** in **PART IN SELECTED GROUP** to remove those selected items from the current group.
- Press **Delete** or **Backspace** in **GROUPS** to delete the selected custom group.

Applying or clearing grouping remains explicit: use **Use grouping** or **Clear grouping** buttons.

The result depends on which pane currently has focus, so make sure the correct list is active before using Enter, Delete, or Backspace.

## Common mistakes

### I expected filtering, but grouping did not remove rows

That is expected.

Grouping assigns rows to groups. It does not filter rows out of the export. Use [Export filtering](export_filtering.md) if you need to narrow the data itself.

### I removed a part and thought it was deleted

Removing from a group sends it back to **POPULATION**. It does not delete the part from the export data.

### I created grouping but do not see it in Export

Make sure you clicked **Use grouping**. If you close the dialog or click **Clear grouping**, Export will not use the grouping setup.

See the [keyboard command matrix](keyboard_shortcuts.md) for primary keys, active-window
behavior and secondary shortcuts.
