# Diagnostic incidents

Metroliza can keep a small, private history of supervised startup and approved workflow states. This history uses generated identifiers, fixed status values, bounded counters, and build information. It does not contain imported report data, SQL, file paths, free-form logs, or native stack dumps.

A supervised launch runs the application through Metroliza's diagnostic supervisor. Only this launch path can create an incident report. Starting the application directly remains available, but a direct launch does not create supervised incident reports.

In the main window, choose **Help > Diagnostic incidents…** when it is available to open the incident viewer.

The incident viewer distinguishes a complete recording from one with rejected, dropped, coalesced, or evicted events. It also reports when the diagnostic channel ended incompletely. A workflow result can say **Domain validation: Not performed** because the recorder observes workflow boundaries and does not replace a domain validator. Native stack collection is unavailable in this version.

When a timing or loss counter reaches its recording limit, the viewer shows **At least**. That value is a lower bound, and the exported incident uses the same meaning.

An unresolved session marker means that Metroliza could not verify a clean end for that supervised session. Its cause is unknown. The marker alone is not proof of a crash.

Incidents remain only on the local computer unless you export one. **Export selected** creates a ZIP bundle for the selected incident with its safe summary and manifest. Cancellation creates nothing, and an existing destination is never replaced. The export does not include raw marker files or unrelated incidents.

Exported copies remain where you chose to save them and are outside automatic incident retention.

Storage is bounded to 20 reports, 32 MiB in total, and 14 days. Each report is at most 3 MiB. In-memory recording is bounded to 2 MiB, 2,000 events, and 300 seconds; the viewer states when those limits caused history loss.

## Troubleshooting

Read the failed step and **Show Details** if available. Check the source selection
and filters. For a write error, close the workbook, check free space and try a new
file name. Check [CSV input](csv_summary.md#troubleshooting) or
[industrial access and cache](industrial_data.md#troubleshooting) for those workflows.
After an interrupted import, review the saved rows before retrying.

If the problem persists, use **Help → Report a problem…** in the main window.
Check the preview and choose **Save diagnostic ZIP…**. This works even without a
supervised incident. Keep the bundle private and share only with an authorized
contact. Never post inputs, raw logs or the ZIP on a public issue.

## Save the current preview

Open **Help > Report a problem…**, select **Affected module** and **Symptom**, and
read **Report preview**. **Copy report** copies the preview to the clipboard.
**Save diagnostic ZIP…** writes the preview as `report.md` with a
`manifest.json` containing its size and SHA-256 checksum. You can cancel the file
picker. Choose an unused filename to save the ZIP.

The preview includes the application version, build facts and approved diagnostic
codes. Its generated diagnostic identifiers and relative times can connect events
from the same operation or session. Paths, report and customer identifiers, passwords, SQL and measurement
values are excluded. Keep the ZIP local unless an authorized contact requests it.
Review the contents and follow your organization's sharing rules before sending it.
Keep original input files and raw logs private.
