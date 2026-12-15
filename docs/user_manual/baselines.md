# Baselines (preview)

A baseline records the data and analysis settings that define a reference for
comparison. Metroliza has no desktop controls or CLI commands to create,
approve, list, or select these baselines.

## Versions and approval

A baseline has a stable ID and starts at version 1. The ID and version together
identify the exact reference.

- **Draft** — Editable and awaiting approval.
- **Approved** — Records the approver name and approval time. Approval locks the
  contents of that version. A revision starts as a draft with the same ID and
  the next version number, while the original contents remain intact.
- **Superseded** — Replaced by the next approved version.
- **Retired** — Withdrawn from routine use and kept for traceability.

The baseline store keeps superseded and retired versions in its listing and
excludes them from default selection. Default selection returns at most the newest
approved version of each baseline, and can return none: an older approval stays hidden
when a newer version was approved at any time, even if that newer version was later
retired, and when a newer version's file cannot be read.

Approval records a SHA-256 content digest to detect accidental changes to the
baseline contents. The digest provides neither authentication nor a digital
signature. Anyone who changes the file can recalculate the digest.

## What a baseline keeps

Both data modes record dataset and schema fingerprints, characteristic names,
units and mappings, filters, grouping, and the analysis method and its version.

- **Reference-only** — Stores the reference details without an embedded data
  summary. Names, labels and settings can still contain identifying information.
- **Portable** — Can also include a size-limited summary with measurement values
  or statistics derived from them.

## Comparing current data with a baseline

A saved [Reports recipe](recipes.md#reports-baseline-comparison) can compare its
filtered measurements with an approved portable baseline. The workbook and HTML
dashboard show the baseline ID and version, both dataset fingerprints, and the
date ranges in UTC. Missing baseline dates appear as “unknown”.

- **Engineering mean-shift band.** The current mean minus the baseline mean is
  compared with the configured absolute band in the same unit. This descriptive
  check needs at least one usable value per sample. It assumes representative
  samples and uses neither normality nor independence as a test requirement.
- **Two-sided Welch t-test.** Use independent observations within each sample and
  independent, non-overlapping baseline and current samples. Each sample needs
  at least two usable values and a sample standard deviation. At least one
  sample must have nonzero spread. Small samples should come from approximately
  normal populations. Larger samples tolerate more departure from normality when
  the mean is well behaved. The comparison uses summary statistics and cannot
  verify these assumptions. Welch allows unequal variances. The p-value is per
  characteristic, with no adjustment for multiple tests. A result above the
  significance threshold leaves the difference unresolved.

The fresh-process replay test reopens a saved workspace and a portable baseline
with counts, means and sample standard deviations. It reproduces a single
characteristic's result using the saved current start date, engineering band
and alpha. It also checks that changing alpha invalidates the saved result.

## Misuse risks

- **Approving unrepresentative data.** Check that the source data and filters
  represent the process and conditions you want to use as a reference.
- **Sharing a portable baseline with measurements.** Review the embedded summary
  and identifying details, and confirm the recipient is allowed to see them.
- **Treating a digest as a signature.** Verify the source and approver separately
  before relying on the baseline.
- **Comparing across changed units or mappings.** A person must resolve any
  change in units or in how a characteristic is mapped, and any characteristic
  missing from the new data, before comparing results. The compatibility check
  flags these differences without resolving them.
