# Keyboard and assistive technology smoke for #946

Copy this template into the dated release evidence for each affected build.
The product owner records the decision after the walkthroughs. All observations
start as **NOT_RUN**. Use **PASS**, **FAIL** or **BLOCKED** per observation and
attach a sanitized reference. Give a reason and owner for each gap. Repeat a
failed step on the repaired artifact with a new identity and keep the first result.

## Candidate and environment

| Required evidence | Record |
| --- | --- |
| Date, tester, product owner | |
| Product version, build ID, full source commit and tree | |
| Packaging run and artifact ID, executable or archive SHA-256, launch path within the package | |
| Windows edition and build, display resolution, work area, DPI scale and Windows text size | |
| Keyboard model, Polish (Programmers) layout, assistive technology and version | |
| Offline browser and version, zoom, contrast mode, motion preference | |
| Public synthetic inputs, expected report and measurement counts, expected warnings | |
| Generated XLSX and HTML identities, matching assets, sanitized evidence location | |

Use an empty local destination and synthetic CMM reports. Include a second
reference or group, an out-of-tolerance measurement and a rejected input. Keep
cloud upload off. Save only sanitized observations. Exclude real paths, report
contents, settings, credentials and diagnostic logs.

## Two separate passes on the same package

Run the following steps once without touching a pointer. Repeat with the right
hand on the mouse and only the left hand invoking commands. Record every reach
across the keyboard, ambiguous label, lost focus, collision, or inaccessible action.
Record the actual scale and observed result for each pass. Duplicate rows for
additional affected workflows or browsers.

| Observation | Keyboard only | Mouse and left hand | Evidence or finding |
| --- | --- | --- | --- |
| Home → Reports, choose folder and database, cancel and retry each picker | NOT_RUN | NOT_RUN | |
| Review, search, select by keyboard, edit metadata, import, verify saved and rejected counts | NOT_RUN | NOT_RUN | |
| Export all or the last batch, verify scope, choose output, cancel and reopen | NOT_RUN | NOT_RUN | |
| Whole database, apply a filter, assign a named group, check selected parts and NOK status without color | NOT_RUN | NOT_RUN | |
| Generate, inspect the workbook rows and groups, check success, warning and validation messages | NOT_RUN | NOT_RUN | |
| Generate offline HTML, check skip link, section links, theme, Visuals, Customize and point selection | NOT_RUN | NOT_RUN | |
| Open image and interactive viewers, wrap Tab and Shift+Tab, close with Escape, verify return to each opener | NOT_RUN | NOT_RUN | |
| CSV columns and members, focused E/R and local Enter/Delete/Backspace, edit searches without mutation | NOT_RUN | NOT_RUN | |

Check the [command catalog](../user_manual/keyboard_shortcuts.md) at the point
of use. Try Ctrl+1 through Ctrl+5, Ctrl+O/I and secondary mnemonics. Check
Ctrl+6/7 remain unassigned. Try Ctrl+A/C/X/V/Z/Y and physical right Alt with
A/C/E/L/N/O/S/X/Z for **ąćęłńóśźż**, including Shift for capitals. Hold a
mutating command and verify a single action. Check browser Ctrl+F/W/R/T in a
disposable tab. A modal child must never trigger the parent's commands.

## Windows and screen reader observations

| Check | Result | Observed behavior and evidence |
| --- | --- | --- |
| Windows 100% DPI, normal text, compact and restored sizes | NOT_RUN | |
| Windows 125% DPI and text scaling, primary actions and full labels | NOT_RUN | |
| Windows 150% DPI and text scaling, initial focus and scrolling | NOT_RUN | |
| Windows 200% DPI and text scaling, smallest usable window, no overlapping or clipped primary actions | NOT_RUN | |
| Visible focus in light, dark and Windows contrast themes, forward and reverse order, keyboard scrolling | NOT_RUN | |
| Narrator or NVDA announces names, roles, state, report table headers, selected rows, group names and validation | NOT_RUN | |
| Screen reader announces progress, outcome, chart fallback, dialog titles and point selection in offline HTML | NOT_RUN | |
| Browser reduced motion and keyboard operation with the local Plotly runtime unavailable on a disposable copy | NOT_RUN | |

Record DPI and text size independently. Repeat with desktop display scale fixed
when changing only text size. Verify confirmation, cancel and retry paths. Use
the exact same packaged bytes for each observation. The [automated Windows
procedure](windows_candidate_acceptance.md) has its own scale matrix and receipts.

## Decision

- Open defects, severity, owner, workaround, target and retest evidence —
- Product owner, date, decision and rationale — **NOT_RUN**
- Remaining release restrictions —

Source tests and screenshots alone cannot establish physical keyboard,
screen-reader or Windows acceptance. This smoke does not certify conformance.
