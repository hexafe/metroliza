# Help, Startup, and License

## Startup and license checks

**Verification is off by default** for public and internal/enterprise installations.
You can start offline without a license file. Leave `METROLIZA_LICENSE_VERIFICATION`
unset for ordinary use. Only an authorized deployment administrator should enable
it for an internal or enterprise launch. The app reads the setting from its parent
process on every start, including launches from shortcuts and scripts.

| Setting | What happens when you start Metroliza |
| --- | --- |
| Unset, empty, unrecognized, `0`, `false`, `no` or `off` | The desktop skips verification and opens without checking the file, device ID or expiry. |
| `1`, `true`, `yes` or `on` | The desktop checks the signature, hardware ID and expiry of `license.key` in the launch working directory. Failure shows a dialog and prevents this launch. |

Capitalization and surrounding spaces do not matter. Verification works locally.
It needs no account or activation service. A network outage alone cannot reject
a valid license.

During a normal desktop launch, Metroliza can show a small startup splash so the
user gets immediate feedback while the main window and tools load. The splash
stays visible until startup warmup is complete, so the main window is ready for
input when it becomes available. Automated startup smoke checks disable that
splash by default.

## Invalid license / hardware ID dialog

With verification enabled, a missing, unreadable, invalid or expired file, a changed
network adapter or an unavailable device ID can prevent startup. Verification uses
the local clock and accepts a license through its expiry instant, with no grace
period. A fast clock can make a license appear expired. Dismissing the dialog ends
this launch. You can try again immediately.

The **Hardware ID** can identify your network adapter. It may show **Unavailable**
if the app cannot read it. Both the ID and the file can identify your device.
Keep them private, including in screenshots. The app sends neither to a service.

### What to do if license validation fails

1. Close the dialog. Leave your data and `license.key` in place. Check whether
   the shortcut, launcher or parent terminal sets `METROLIZA_LICENSE_VERIFICATION`.
2. **Unexpected setting on an unmanaged installation** — remove the accidental
   setting from the launch environment or set it to `0` for that launch. Restart
   from the corrected launcher or a fresh terminal. On Windows, you can run
   `$env:METROLIZA_LICENSE_VERIFICATION = "0"` in a new PowerShell window and
   launch the executable from that same window. Close the window afterwards.
3. **Managed installation** — ask the administrator to confirm the launch directory,
   correct an inaccurate clock, or arrange renewal or reissue after expiry or a
   hardware change. Keep the approved setting. Restart after the correction.
   No reset or data deletion is required.

If the problem persists, report the version, launch method and symptom. Omit
keys, hardware IDs, screenshots and raw logs. Never turn back the clock to extend a license.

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
