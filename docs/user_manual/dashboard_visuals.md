# Dashboard Visuals

## What the dialog is for

The **Dashboard visuals** dialog changes how Plotly charts look in the exported HTML
dashboard. It changes chart presentation only. It does not change measurements, filters,
group assignments, statistics, or saved source data.

Open it from Export when **HTML dashboard** is enabled:

1. In the Export dialog, find **Dashboard style**.
2. Click **Change...**.
3. Choose a visual recipe, saved theme, or custom settings.

The exported dashboard also includes its own **Plot Visuals** dialog when interactive
Plotly charts are available. Use it for review-time changes inside the HTML file.

## Read a saved dashboard

The compact header shows the source and useful counts first. CSV Summary keeps
filters, grouping and aggregation in an always-visible scope row. **Run notes**
contains the technical interactivity/size-limit and unapplied layer choices.
Rendered/source row counts, applied static-layer facts, chart sampling notes,
missing specification limits and warnings remain available beside the evidence.
A missing value is shown as unavailable, rather than converted to zero. Use
**Key takeaways**, **Group comparison**, and the named chart links to reach the
results and detail tables. Saved snapshot and data-through facts retain their
reported meaning; an offline export does not become a live feed.

In **Find point**, press **Enter** for the next match or use **Next**. After
focusing the match-results list in Plot Visuals, or the inline match-navigation
strip beside a chart, **E** invokes that component's Next button. It acts only
inside that focused component and does nothing when there are no matches.

An enlarged chart or Plot Visuals can be closed with its **Close** button or
**Esc**. **Q** is an alternative while focus is inside that viewer, outside
editable controls. Closing returns focus to the opening control.
The local E/Q alternatives do not act while typing in an input, textarea,
select or editable content. Modified keys (including Shift and Ctrl+Alt/AltGr),
composition and key repeat are ignored, so browser commands and text editing
remain available. These alternatives do not apply to the whole page.

## Open and review offline

Open the exported `.html` file in Chromium or Firefox. If Metroliza created a
companion assets folder, keep it next to the HTML when you move or share the
export. A normal offline open loads the chart library and images from the export.

When scripts are blocked or an interactive chart fails, the dashboard shows a
status message. Where a chart image was exported, you can use that snapshot.
Summary and evidence tables remain available. Hover, zoom, point search and
point marking require an interactive chart. If the enlarged chart fails to
render, the viewer stays open and shows a message. Close it to return to the
dashboard and use the chart's image snapshot if one is available.

In a saved Reports dashboard, if a failed chart or its **Open large view**
button has focus, focus moves to the visible failure message. Continue
with **Tab**, or close an enlarged view with **Esc**. Focus returns to the
button that opened the view. If that chart failed while the view was open,
focus moves to its visible status message when the button is unavailable.

For dense CSV Summary and Excel data, check the rendered and source row counts
before interpreting individual chart points. Sampling affects the chart display.
The statistics and workbook still use all selected rows. A static snapshot keeps
the display produced at export time.

## Start with a recipe

Recipes are complete visual setups. They are the safest choice for routine users because
they adjust colors, group emphasis, markers, lines, and opacity together.

| Recipe | When to use it |
| --- | --- |
| **Metroliza default** | Keep the chart style saved at export, including its colors, lines and opacity. |
| **Corporate contrast** | Routine reports where comparison groups should stand out clearly from the population. |
| **Accessible groups** | Reviews where color alone should not carry the message, including color-vision accessibility. |
| **Dense group scan** | Many visible groups or busy dashboards where each group needs stronger separation. |
| **Executive report** | Management or customer-facing reports that need quieter, professional colors. |
| **Soft review** | Exploratory reviews and meetings where a calmer palette is easier to scan. |
| **Scientific sequential** | Ordered groups such as process stages, ranked batches, or low-to-high conditions. |
| **Nominal divergence** | Groups that should be read as deviations around a real nominal or target value. |
| **Print mono** | Printed reports, grayscale review, or PDFs where color may not survive. |
| **Highlight story** | A report that needs one highlight color to guide attention through the charts. |
| **Custom** | Exact brand colors, a saved local style, or a special case that recipes do not cover. |

For most exports, choose one recipe and stop there. If reviewers ask for a different
visual emphasis, choose another recipe before editing individual controls.

## Compare two styles

In an interactive dashboard, change a recipe in **Visuals**, then press **Show
exported style**. Press it again to return to your changes. The button reports
when the exported style is showing. Both views use the same result, filters and
axis definitions. Check the current zoom after switching. The comparison leaves
your settings, marks and the saved file intact. Editing a style ends comparison.

**Group comparison** compares subsets of the data. A reference population can
include rows from a comparison group. Separate plots can choose their own scales.
Where the export lacks per-group filter or scale evidence, the comparison says
**unverified**. Check the axes and group definitions before comparing magnitudes.

## Readability and compatibility

**Metroliza default** leaves the exported style unchanged. The other built-in
recipes use light and dark screen variants of their six swatches.
The desktop color buttons show the saved swatches for customization and theme
exchange. The chart preview shows the colors adjusted for a light background.
The chart also uses shapes for points and patterns for bars. After six groups,
check the legend labels because colors and shapes repeat. Ordered, diverging and
monochrome recipes rely on position, labels and shapes as well as color.
Custom and manually assigned colors can have lower contrast.

The built-in text and chart marks target contrast ratios of at least 4.5 to 1
and 3 to 1 respectively against the plot background. The categorical sets are
checked for pairwise CIELAB distance of at least 10 after simulating deuteranopia,
protanopia and tritanopia. This distance is a design check, separate from the
contrast thresholds.

If a chart family is unsupported, point coordinates are missing or series names
are ambiguous, the dashboard keeps the original chart style and explains why.
Check the series labels and fields before reusing a recipe.

## Customize versus recipes

Use a recipe when the goal is clear communication with minimal effort.

Use **Customize...** when you need a specific visual result, such as:

- a required company color,
- a group that must be quieter or more prominent than the others,
- a thicker nominal/specification line,
- marker shapes that make overlapping groups easier to separate, or
- a grayscale-safe chart for a printed package.

Selecting a recipe applies a complete set of choices. Manual per-element edits belong to
**Custom**. If you switch from **Custom** back to a recipe, expect the recipe to replace
many manual choices so the charts stay internally consistent.

## Share a visual theme

In the desktop **Dashboard visuals** dialog, use **Saved themes → Export theme...**
to share the visuals currently shown. You can select a saved theme first or start
from your current choices. Choose a new filename for the JSON file.

On the other workspace or computer, open the same dialog and use **Import theme...**.
The imported visuals replace the current choices in the preview. Select **OK** to
use them for the export. To keep them in your local theme list, enter a name that
you do not already use and select **Save**.

The versioned file carries the palette, markers, and common appearance settings
for groups and lines. Per-series and selected-line overrides, group names, point
marks, and analysis presets stay with their original context. If the file format
or version is unsupported, the preview keeps its current settings and shows an error.

When a named color set has changed since export, Metroliza can load the file's
saved swatches under **Custom**. Reference lines keep their individual widths
and saved precision until you adjust the shared **Reference width** control.

## Color controls

The dialog can control the chart palette in three common ways:

- **Use color set** keeps a fixed list of colors.
- **Generate gradient** builds a smooth ordered sequence.
- **Around highlight** builds the palette around one highlight color.

The **Differentiate** control decides when Metroliza should add non-color differences:

- **Color only** uses color as the main group signal.
- **When similar** adds markers or patterns when colors are close.
- **Always** uses extra distinction even when colors are already different.

Use color sets for unrelated groups. Use gradients for ordered groups. Use highlight
mode when the report has one main story and supporting groups should remain secondary.

## Lines, markers, and opacity

Fine tuning is for readability, not data editing.

- **Marker size** changes how prominent scatter and point-like traces look.
- **Marker symbol** can separate groups even when colors look similar.
- **Line width** changes statistic, trend, and reference-line emphasis.
- **Line dash** helps distinguish nominal, limit, mean, trend, or review lines.
- **Pattern** can make histogram/bar groups easier to separate in print or grayscale.
- **Opacity** controls how strongly an element shows through other elements.

Use lower opacity for background population points and higher opacity for comparison
groups that should be read first. Use thicker or solid lines for the one reference line
reviewers must notice, and lighter or dashed lines for supporting context.

## Selected chart elements

When the dashboard has interactive Plotly charts, the selected-element controls can style
one chart element at a time. The available controls depend on what you selected:

- histogram or bar elements can expose color, opacity, and pattern,
- scatter points can expose color, opacity, marker size, marker symbol, and outline,
- line-like elements can expose color, opacity, width, and dash, and
- reference or statistic lines can be edited without changing the underlying statistic.

Per-element opacity is useful when one group hides another. It lets you make a single
series lighter or stronger without changing the rest of the recipe.

## Marking Individual Points

In an exported interactive Plotly dashboard, click a point and open **Plot Visuals**. The
**Point marks** section shows the selected point, lets you choose a mark color, and can
add or clear a visible point marker. Point marks are saved in the browser for that HTML
dashboard and do not change the exported data, the source database, or trace styling.

Marks need a named series and an individual pair of x and y values. When the
dashboard cannot match a saved mark to one point, it skips the mark and tells you.

Marks belong to the export snapshot, whose identity includes its generation time.
Exporting the same data again at a different time creates a new snapshot, even
at the same file path. Marks stay with the earlier snapshot. Older marks without a snapshot
identifier stay in browser storage and are ignored. If storage is unavailable,
marks last only while the page is open. Use **Clear all marks** to remove marks
for the current snapshot.

Use **Find point** when you know a `TraceCode`, sample number, or another point value.
The **Search in** dropdown controls which point fields are searched. It defaults to
**TraceCode / record key** when point metadata is available, otherwise to **Any field**.
**Next** and **Previous** move through matches in chart order, then trace order, then
point order. The navigation wraps around at the end or beginning. Each selected match is
temporarily highlighted; click **Mark selected point** to save it as a persistent point
mark.

Point search can use the visible series name, x-axis value, y-axis value, and point
details carried by the dashboard. This is useful when a reviewer wants to call out one
assembly, sample, or TraceCode without changing the chart recipe for the whole series.

Point marks work on interactive Plotly charts. They do not repaint static image snapshots
or older dashboard files that were exported before point-mark controls existed. Export the
dashboard again when you need point marking in an older HTML file.

## Static and pre-rendered colors

Some dashboard visuals are pre-rendered before the HTML file is opened. This can happen
for image snapshots, static raw-point layers, or dashboards that fall back to snapshots
because of size limits, static mode, or missing interactive chart support.

The table lists the visual recipe options for each renderer. **yes** applies
to compatible interactive traces, **local** stays in this browser, **export**
is baked into the image when the dashboard is created, and **preview** is a
sample in the desktop dialog. **no** means that the renderer ignores that option.
For example, bar patterns apply to histograms and marker symbols apply to points.

<!-- renderer-capabilities -->
| Option | interactive_html | static_layers | csv_png | workbook_snapshot | preview_png |
| --- | --- | --- | --- | --- | --- |
| palette | yes | export | no | no | preview |
| opacity | yes | no | no | no | preview |
| marker_size | yes | no | no | no | preview |
| marker_symbol | yes | no | no | no | preview |
| outline | yes | no | no | no | preview |
| bar_pattern | yes | no | no | no | preview |
| stat_lines | yes | no | no | no | preview |
| reference_lines | yes | no | no | no | preview |
| point_marks | local | no | no | no | no |
| theme_switch | yes | no | no | no | no |
<!-- renderer-capabilities -->

**Static layers** are pre-rendered raw or group points inside an interactive
chart. Re-export to change their palette. **CSV PNG** images use the independent
CSV Summary or Excel data renderer, including manual group colors where supported.
**Workbook snapshots** retain the supplied report image. **Preview PNG** shows
sample styling on a light background. The HTML theme switch and **Visuals** cannot
repaint any of these images. The same table is available in the offline dashboard
configuration as `rendererCapabilities`.

## Practical choices

- For a routine grouped export, start with **Corporate contrast**.
- For many small groups, try **Dense group scan**.
- For a printed review, use **Print mono** and check that markers or patterns still
  separate the groups.
- For a process-stage story, use **Scientific sequential**.
- For a target-centered story, use **Nominal divergence**.
- For one important group, use **Highlight story** or **Custom** and keep supporting
  groups quieter.
