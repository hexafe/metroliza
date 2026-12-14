# Help, Startup, and License

## Startup and license checks

This is a short support/reference page for small dialogs and startup behavior.

Metroliza can perform an optional license validation step when the app starts.

If license verification is not enabled, the app opens normally.

If license verification is enabled and the license check fails, the app does not continue into the main window.

During a normal desktop launch, Metroliza can show a small startup splash so the
user gets immediate feedback while the main window and tools load. The splash
stays visible until startup warmup is complete, so the main window is ready for
input when it becomes available. Automated startup smoke checks disable that
splash by default.

## Invalid license / hardware ID dialog

If there is no valid license, Metroliza can show a blocking dialog that includes a **Hardware ID** field.

This dialog is there so the user can copy the machine’s hardware ID and send it to the app author when requesting or resolving a license.

In practical terms:

- the app shows the license problem,
- it shows the hardware ID,
- app launch is prevented until the license issue is resolved.

### What to do if license validation fails

1. Copy the **Hardware ID** exactly as shown.
2. Send the hardware ID, your Metroliza version if you know it, and the license error text to support or the app author.
3. After you receive a corrected license, install or replace the license file using the support instructions you were given.
4. Restart Metroliza.

If the computer hardware changed, the license may no longer match the machine. Request a new license for the current **Hardware ID**.

If the license expired, request a renewed license. If the license should still be valid, check that the computer date is correct before contacting support.

## About

The **About** dialog is available from **Help > About** in the main window.

It shows:

- the Metroliza version,
- author/project attribution,
- the project GitHub link.

Use it when you need a quick version check or project reference.

## Release notes

The **Release notes** dialog is also available from **Help > Release notes** in the main window.

The current version lists new features, behavior changes, migrations, known
limitations and manual gates. Check **Migrations** for actions you need to take.
**Manual gates** lists checks that require a person or the packaged application.
Earlier development highlights follow the current version.

## Report a problem

Search for an existing report, then choose **New issue** to submit a public bug
report. Include steps to reproduce the problem with synthetic data, the expected
and actual behavior, your operating system, and the Metroliza version shown under
**Help > About**. [Metroliza Issues](https://github.com/hexafe/metroliza/issues) · [Bug report outline](https://github.com/hexafe/metroliza/blob/dev/.github/ISSUE_TEMPLATE/bug_report.yml)

GitHub offers the structured form once it is on the default branch. Use the
outline as a guide if GitHub opens a blank issue.

For optional diagnostic context, open **Help > Report a problem…** and select
**Affected module** and **Symptom**. Read **Report preview** before you choose
**Copy report**. Copying puts the preview on your clipboard for you to share manually.

Anyone can read public issues and their attachments. Keep confidential reports,
measurement data, credentials, private paths, diagnostic ZIPs, and raw logs
out of the issue. Keep diagnostic ZIPs local unless an authorized contact requests
one. Review its contents before sharing. [Diagnostic ZIP guidance](diagnostic_incidents.md#save-the-current-preview)

## Opening manuals

Use **F1** or the first contextual entry under **Help**. On the main window the
entry follows the selected workspace. Dialogs open their own section.
**Manual index** lists all available guides, including [troubleshooting](diagnostic_incidents.md#troubleshooting).

The viewer reads the manual supplied with the build and displays its version and
source commit. Source runs use the checkout's guides. In supported PyInstaller
packages, **Help → Offline user manual…** opens the verified index directly.
Links outside the manual stay unavailable in this viewer.

When a section is unavailable locally, the browser fallback needs GitHub access.
Its link carries the version and points to the packaged commit when known or
the pinned documentation revision for source runs. If the browser does not open,
copy the displayed link into your browser. Opening help sends no report data.
