# Group Analysis User Manual

This guide explains how to read exported **Group Analysis** output in plain English.
For standard grouped Export, the active reading surface is the **HTML dashboard**.
Do not expect standard grouped Export to add separate Group Analysis workbook sheets.
Use workbook details only as a secondary, legacy, technical, or internal/debug surface
when they are present.

Printable companion: [user_manual.pdf](user_manual.pdf).

If you are setting up grouping or export options, start with [Export grouping](../export_grouping.md)
and [Export overview](../export_overview.md). This page focuses on reading the result after export.

## What Group Analysis Answers

Group Analysis helps you compare named groups for each measured characteristic.

Use it when you want to answer practical questions such as:

- Are the groups behaving similarly or differently?
- If they differ, is the difference probably real or just noise?
- Is the gap large enough to matter in practice?
- Are any groups moving toward a specification limit?
- Which metric deserves attention first?

Grouped exports add Group Analysis to the HTML dashboard automatically. Without grouping, Group
Analysis is off.

## Fast Dashboard Reading Path

If you only have a minute, read the dashboard in this order:

1. Open the exported HTML dashboard.
2. Go to **Group comparison** from the dashboard jump list.
3. Read the top summary: status, analysis level, scope, metric count, group count, reference count,
   and warning count.
4. Read any **Warnings**, **Run notes**, or skipped-analysis message before interpreting metrics.
5. Use the metric jump list to open the measured characteristic you care about.
6. In the metric block, read **Key takeaways** first.
7. Read **Metric summary** next for spec status, restrictions, the main takeaway, recommended
   action, and flags.
8. Review the plots as visual confirmation.
9. Open **Detailed tables** only when you need the supporting numbers.

That sequence usually tells you:

- whether there is evidence of a group difference,
- whether the difference is practically important,
- whether the result is safe to act on now, and
- which follow-up question to ask next.

## A Quick Real-World Example

Imagine you measure the same feature from three production lines: **Line A**, **Line B**, and
**Line C**.

Open the dashboard and jump to **Group comparison**. The section summary tells you whether the
analysis ran, how many metrics and groups were compared, and whether warnings exist. Then choose
the metric for the feature you care about.

Inside that metric block, start with **Key takeaways**. If the takeaway says one line is separated
from the others and the recommended action points to review, then check the plot and the detailed
pairwise table. If the detailed table also shows a small adjusted p-value and a meaningful effect
size, the difference is more likely to be both statistically supported and operationally relevant.

## Dashboard Section Map

### Group comparison summary

The **Group comparison** section is the dashboard home for grouped statistics. It shows:

- **Level**: how much Group Analysis detail was produced.
- **Scope**: whether the comparison was treated as single-reference or multi-reference.
- **Metrics**: how many metric blocks are available.
- A summary table with status, level, scope, metrics, groups, references, and warnings.

Read this before any metric block. It confirms that you are looking at the expected export and
shows whether the analysis was complete, skipped, or warning-heavy.

### Warnings and run notes

Warnings and run notes tell you when the result needs caution. Do not treat them as cosmetic text.
They may explain:

- small or uneven group counts,
- missing numeric measurements,
- metrics excluded by comparability policy,
- chart or histogram coverage limits,
- grouping assignments that did not match exported rows, or
- scope mismatches between the requested analysis and exported data.

Measurements that cannot be used (blank, non-numeric, NaN or infinite values) are left out of the
analysis. When the analysis runs, each affected metric gets a warning such as "excluded 3 measurements (2 missing,
1 non-finite) before analysis", so the number of compared values can differ from the number of
exported rows.

If a warning disagrees with a strong-looking chart, trust the warning and inspect the detail before
acting.

### Metric jump list

When metrics are available, the dashboard provides a jump list for the metric blocks. Use it instead
of scrolling through the whole dashboard.

Each metric block includes a **Back to group comparison** control. Use it to return to the jump list
after reading one metric.

### Metric blocks

Each metric block keeps one measured characteristic together. Depending on the export and data, it
can include:

- **Key takeaways**,
- **Metric summary**,
- plots,
- **Detailed tables**,
- descriptive statistics,
- pairwise comparisons,
- distribution difference context, and
- distribution pairwise comparisons.

A metric block also lists **Cautions** when the statistics engine flagged that metric, for example
a small sample or an approximate confidence interval. Cautions are not added to the warning count.

The dashboard is designed so routine users can stop after the takeaways, summary, notes, and plots.
The detailed tables are there for verification, review, and deeper investigation.

## Reading A Metric Block

### Key takeaways

Read **Key takeaways** first. These cards convert the statistical result into a plain-language
signal. They may describe the main difference, the comparison that matters most, or why the result
is limited.

Use them as orientation, not as a replacement for judgment. A takeaway can tell you where to look;
the warnings, metric summary, and detailed table tell you how much confidence to place in it.

### Metric summary

The **Metric summary** is the next stop. It can show:

- **Spec status**: how the groups relate to specification limits.
- **Restrictions**: whether the metric is fully comparable or limited.
- **Takeaway**: the main reading for the metric.
- **Recommended action**: what the dashboard suggests you review next.
- **Flags**: compact indicators for caution, risk, or notable behavior.

This block is the best place to decide whether the metric is routine, needs review, or should be
escalated.

### Plots

Plots give a fast visual check of the numeric result. Use them to see group separation, spread,
tails, and possible outliers.

Important habits:

- Do not act from a plot alone.
- Compare the plot with the key takeaway and metric summary.
- If the chart is skipped or sparse, use the detailed tables and warnings instead.
- Treat visible overlap as a reason to read the effect size and Delta mean carefully.

### Detailed tables

Open **Detailed tables** when you need the supporting numbers. The dashboard may include:

- **Descriptive stats**: per-group counts, means, spread, medians, ranges, capability fields, fit
  model, fit quality, and flags.
- **Pairwise comparisons**: group A, group B, Delta mean, adjusted p-value, effect size, difference
  label, comment, takeaway, and test rationale.
- **Distribution difference**: context for how the full distributions differ.
- **Distribution pairwise comparison**: pair-by-pair distribution-shape detail when available.

For Reports exports using grouping rules, each comparison shows **N A** and **N B**, the number
of finite measurements used from each group for that metric. These counts exclude missing and
non-finite values. **Group A ID** and **Group B ID** match the entries under **Group definitions**,
even if a group was renamed. The dashboard shows these fields in the comparison table. The
**Group Analysis** worksheet puts them directly under the corresponding comparison row.

Most training and routine review should start in the dashboard summary and metric blocks. Detailed
tables are secondary unless you are validating a decision, investigating a warning, or preparing a
technical review.

## How To Read Group Comparisons

Pairwise comparisons answer:

> Which specific groups differ from which other groups?

Read the main fields in this order:

1. **Adjusted p-value**
2. **Effect size**
3. **Delta mean**
4. **Difference/comment/takeaway**
5. **Test rationale**

### Adjusted p-value

The **adjusted p-value** answers:

> How strong is the evidence of a difference under the test assumptions, after accounting for the
> comparisons in that analysis?

Simple reading guide (the default significance level is 0.05):

- **< 0.05**: the adjusted result is flagged as statistically significant.
- **>= 0.05**: the test leaves the comparison unflagged.

Important: **not significant** does not automatically mean **the groups are equivalent**. It can
also mean the sample is small, noisy, or uneven.
The threshold describes statistical evidence under the selected method; it does not determine
whether the difference matters to the process or authorizes an engineering change.

### Effect size

The **effect size** tells you how large the difference looks in practical terms. Think of it as the
size of the gap, not just whether a test detected it.

Simple reading guide:

- **Small effect**: a detectable difference may exist, but it may not matter much operationally.
- **Moderate effect**: the gap is more noticeable and may matter.
- **Large effect**: the groups are meaningfully separated and usually deserve attention.

Different statistical methods can use different effect-size formulas. You do not need to memorize
the formulas. Read effect size as the dashboard's practical-importance signal.

**Effect size CI** shows how uncertain that estimate is. The dashboard shows it in the pairwise
table, and the worksheet shows it below the comparison. When the analysis computed an interval,
you can read the confidence level, the lower and upper bounds, and the percentile bootstrap
method. Wider bounds indicate greater uncertainty about the effect's magnitude.

The default Reports export does not compute effect-size intervals, so these exports show
**Unavailable**. An analysis that requests an interval can also report **Unavailable** when it
has no usable bounds. The interval describes the effect size. Use the separately reported
adjusted p-value for the multiple-comparison significance decision.

### Delta mean

**Delta mean** is the difference between average values.

It answers:

> By how much did one group's average move relative to the other?

Simple reading guide:

- **Near zero**: averages are very similar.
- **Positive**: the first group average is higher than the comparison group.
- **Negative**: the first group average is lower than the comparison group.
- **Larger absolute values** mean a bigger average shift.

Delta mean is easy to understand, but it should not be used alone. Two groups can have similar
averages and still differ in spread or shape.

### Difference, comment, and takeaway

These fields translate the statistical result into a short interpretation. They are useful for
quick review, but they depend on the data quality and comparison context.

If the comment says the result is approximate, limited, or cautionary, do not reduce the decision to
the adjusted p-value alone.

### Test rationale

Metroliza chooses the comparison method automatically based on the data. The **Test rationale**
explains why that method was selected or why the result needs caution.

Read the test name, the sample size for each group and the corrected p-value together.
The method depends on the number of usable groups and the checked assumptions. When the report
uses Holm, it controls the risk of any false positive across the eligible comparisons for that
characteristic. Benjamini–Hochberg controls the expected fraction of false discoveries among
flagged comparisons and is labelled exploratory. Use the effect size and difference in the
original units to judge practical importance.

## Statistical Contract In This Report

Reports Group Analysis uses the finite numeric `MEAS` values assigned to each group. It evaluates
characteristics separately within the selected scope and separates references in multi-reference
analysis. Missing, non-numeric, NaN, positive-infinity and
negative-infinity measurements are excluded before the per-group sample count (`N`) is calculated.
A usable group has at least one finite measurement. The project contract is
[ANA-001](../../project/product_specification.md#95-analysis).

Method selection is automatic and shared across the groups for a characteristic. The engine checks
normality with Shapiro–Wilk for each populated group where the check is available, and checks spread
with the median-centred Brown–Forsythe test. A check at the default alpha of 0.05 passes when its
p-value is at least 0.05. Shapiro–Wilk is skipped for groups with fewer than 3 or more than 5,000
values, and for groups whose standard deviation is effectively zero. A skipped or failed normality
check selects the rank-based path when the groups meet the minimum size. When every usable group
passes normality, a passing Brown–Forsythe check selects the equal-variance path. A failed or
unavailable spread check selects the unequal-variance path.

| Scope | Equal-variance parametric | Unequal-variance parametric | Rank-based |
|---|---|---|---|
| Overall and pairwise, two usable groups | Student t-test | Welch t-test | Two-sided Mann–Whitney U |
| Overall, three or more usable groups | One-way ANOVA | Welch ANOVA | Kruskal–Wallis |
| Automatic post-hoc, three or more usable groups | Tukey HSD or Tukey–Kramer | Games–Howell | Dunn |

For eligible two-group and pairwise fallback comparisons, and for Dunn, the default Holm
correction covers the p-values produced for that characteristic. Tukey and Games–Howell supply
p-values adjusted by their own procedures, with the same value in the raw and adjusted fields.
Read the reported comparison method before interpreting its p-value. A group with one finite value
makes the overall result unavailable. If automatic post-hoc cannot produce a result, the package can
fall back to pairwise comparisons and retain an unavailable row and warning for an undersized pair.

The current report rows omit the degrees of freedom (`df`) of the reference distributions.
For two-group Student tests, `df = nA + nB - 2`. Welch tests use the
Welch–Satterthwaite approximation. For three or more groups, one-way ANOVA uses numerator `df = k - 1`
and denominator `df = N - k`. Welch ANOVA uses numerator `df = k - 1` and an approximate denominator
df. Here `k` is the number of usable groups and `N` is their total finite sample count. Kruskal–Wallis
uses a chi-square reference with `k - 1` df. Mann–Whitney U is rank-based and has no t-test df.
Read the reported method and finite sample counts when interpreting these results.

The analysis configuration can enable a pairwise effect-size confidence interval. It uses
percentiles from a group-wise bootstrap, with a default 95% level and 1,000 resamples. The
bootstrap helper uses seed `42`. The normal Reports path leaves this option off. Parametric
pairwise effects use Cohen's d. The rank-based path uses Cliff's delta. An effect interval requires a calculable
estimate. For example, Cohen's d needs at least two values in each group and nonzero pooled variance.
Degenerate or insufficient samples can leave the interval unavailable.

The Reports path defaults to the Python backend (`backend="auto"` with Rust excluded from automatic
selection). The dependency is pinned in [`requirements.txt`](../../../requirements.txt); its
version-bound engine source is [hexafe-groupstats](https://github.com/hexafe/hexafe-groupstats/tree/14cc60e7412fa2647a8906f3f8833d0d789fc552/src/hexafe_groupstats).
The Metroliza [adapter](../../../src/metroliza/analytics/hexafe_groupstats_adapter.py) and
[group-analysis service](../../../src/metroliza/analytics/group_analysis_service.py) show the options
and result rows used here.

The pinned package's selected Rust/Python parity tests use two-group fixtures. The parametric
fixture requires its adjusted p-value and effect within `rel_tol=1e-12`, `abs_tol=1e-12`.
The rank-based fixture checks the same values for exact equality through the Python fallback.
The 16-resample interval fixture requires exact equality through the Python bootstrap fallback.
These checks run when the Rust backend is available.

See the [pinned package parity tests](https://github.com/hexafe/hexafe-groupstats/blob/14cc60e7412fa2647a8906f3f8833d0d789fc552/tests/test_rust_backend_parity.py).

## Reading Spec And Capability Context

### Spec status

Spec status connects the statistical result to a manufacturing decision. Even if a difference is
statistically supported, the practical urgency depends on whether the process is comfortably inside
spec, moving toward a limit, or already showing risk.

Typical safe interpretation:

- **Comfortable / within spec**: values appear well inside the required limits.
- **Near limit / watch**: performance may still be acceptable, but margin is getting tight.
- **At risk / out of spec**: this metric needs prompt review.
- **Unavailable / not applicable**: spec limits were not suitable for this calculation.

### Cp / Cpk / capability

Capability metrics describe how comfortably the process fits inside specification limits.

Practical reading guide:

- **Below 1.00**: process performance is usually not comfortably within spec.
- **Around 1.00**: borderline capability; watch closely.
- **Around 1.33 or higher**: often treated as healthier capability in many manufacturing settings.
- **Much higher than 1.33**: more comfort relative to the spec window, assuming the data is
  representative.

Helpful reminders:

- **Cp** reflects potential capability when the process is centered well.
- **Cpk** reflects actual capability after centering is considered.
- For one-sided specs, the dashboard may show a one-sided capability form instead of the usual
  two-sided pair. `Cpu` uses the upper limit and `Cpl` uses the lower limit.
- Group Analysis needs comparable specifications to show capability. When limits differ across
  groups, capability values and intervals are unavailable. Descriptive statistics and any
  permitted pairwise comparisons are still shown.
- In the Group Analysis worksheet and the HTML dashboard, each group row states which limits its
  capability uses: "Two-sided limits", "Upper limit only" or "Lower limit only". When no value can
  be given, the row says "Not available" with the reason: no specification limits, zero spread,
  or not enough data (fewer than two usable values). The worksheet also shows the 95% confidence
  interval of the estimate (Cpk, and Cp for two-sided limits), or "95% CI unavailable" when it
  cannot be computed; the HTML dashboard keeps its simplified view without intervals. The metric
  summary names the capability strategy used. A good capability value or a narrow interval does
  not by itself accept a process; read it together with the data quality, the distribution context
  and the specification status.
- Plots comparing groups show specification reference lines only when all displayed groups share
  the same valid specification. The measured values remain visible when these lines are omitted.
- A metric plot names the group with the lowest capability value. It uses Cpk for a two-sided
  specification and the corresponding one-sided capability for a one-sided specification. Any Cp
  in the same summary comes from the named group. The descriptive table lists the group results.
- A `Cpk (ref)` label flags a reference estimate. Check the fitted model, the number of usable
  observations and the quality warning before using it to make a process decision.
- Read observed NOK separately from estimated NOK. The first counts measured failures in the
  selected data. The second estimates tail risk with the displayed model and specification limits.
  See [Distribution fit and NOK fields](#distribution-fit-and-nok-fields).

## Reading Distribution Context

Two groups can have similar averages but still behave differently.

For example, one group may:

- have a wider spread,
- be more skewed,
- have heavier tails, or
- contain more extreme values.

That is why distribution context matters. It helps explain differences that the mean alone would
hide. Treat distribution difference as supporting context alongside adjusted p-value, effect size,
Delta mean, and spec status.

### Distribution fit and NOK fields

The extended summary histogram in the workbook's `_summary` sheet and the HTML dashboard uses
one pool of selected measurements for the displayed metric. The model uses the histogram
sample, which can be downsampled for large charts. **Samples** and the observed NOK figures use
the metric's full summary sample. In **Group Analysis**, each fit in **Descriptive stats** uses
one group's finite measurements for that metric.

A distribution fit needs at least three finite numeric measurements with variation. A fit can
also fail if every candidate model fails. The fitting service can select a model without
specification limits. Estimating the share outside specification requires a fitted model and at
least one active limit.

| Histogram field | Meaning and inputs | When unavailable or withheld |
| --- | --- | --- |
| **Model** | The distribution selected from the candidates fitted to this metric's histogram sample. The service chooses the lowest Bayesian information criterion (BIC), which penalizes extra model parameters, among candidates that pass the goodness-of-fit check. If none pass, it chooses the lowest BIC among all fitted candidates. | `N/A` if no model was selected. A selected model can have Weak or Unreliable quality. |
| **Fit quality** | How closely the selected distribution fits the measurements, based on the reported AD p-value and goodness-of-fit check. With the default check, Strong starts at 0.10, Medium at 0.05, and Weak at 0.01. Smaller or missing p-values give Unreliable. The histogram also applies the sample-size limits below. | A failed fit shows Unreliable. |
| **Warning** | A caution based on the displayed fit quality and the full summary sample count. It can flag a weak or unreliable fit, a small sample, or uncertain capability. An unreliable fit warns that the table shows observed NOK only. | The row is omitted when neither the sample size nor fit quality triggers a warning. |
| **Est. NOK %** | The selected model's estimated percentage outside the active specification limits. It adds the model probabilities below LSL (lower specification limit) and above USL (upper specification limit) for a two-sided spec. A one-sided spec uses only the active tail. | The row is omitted for Weak or Unreliable displayed fit quality. When the row is shown and there is no estimate, it displays `N/A`. |
| **L / U** | Tail breakdown within **Est. NOK %**. L is the model percentage below LSL and U is the percentage above USL. A zero lower bound treated as the edge of a positive-only distribution contributes no lower tail. | An inactive side is omitted. A missing probability for a displayed side is `N/A`. The breakdown is omitted when the numeric total is below 0.0001%. Within a displayed breakdown, a positive tail smaller than 0.0001% is shown as `<0.0001%`. |
| **NOK** | The observed count of measurements outside the limits used by the summary. L and U beside the count show measured failures below LSL and above USL, respectively, when that side contributes failures. | A missing limit contributes no failures. The count stays visible when modeled NOK is withheld. |
| **NOK %** | The observed NOK count divided by **Samples**, shown as a percentage. It uses measured values and the summary's limits. | The summary uses a zero ratio when the sample is empty. A displayed zero can also result when no limit was available to count failures against. |
| **Samples** | The number of measurements used for the metric's summary and the denominator for observed NOK %. | An empty summary sample has a count of zero. |

For the histogram, 1–9 summary measurements cap **Fit quality** at Unreliable, while 10–24 cap
it at Medium. The cap can only lower the quality. When the displayed quality is Weak or
Unreliable, every modeled risk value is withheld: **Est. NOK %**, modeled PPM and yield, and the
chart's modeled tail shading. The fitted curve stays visible, with the warning, as context.

Group Analysis shows the fit service's quality rating for each group. Its **Best fit model**
column (**Fit model** in the Group Analysis worksheet) names that group's selected model. A
failed group fit shows `Not available` and
`unreliable`. The Reports export skips group fits for a metric with more than 10,000 finite
measurements across its groups and shows `Skipped by policy` and `not run`. The fit caution
in **Shape caution** or the worksheet **Notes** describes the skipped or failed fit, or gives
guidance on an available result.

The legacy **Distribution Shape Profile By Group** worksheet table can also show these
diagnostics for the fit of each metric within one group. They use that group's finite
measurements and fitted model. The distribution difference and pairwise tables report
separate tests that compare groups with each other.

| Group fit field | Meaning and inputs | When unavailable or withheld |
| --- | --- | --- |
| **AD p-value** | Anderson–Darling goodness-of-fit p-value, based on disagreement between the measurements and the fitted distribution, with emphasis on the tails. The export defaults use the KS p-value as an approximation for this field. | Blank when the fit failed or was skipped, or when no AD p-value was obtained. |
| **KS p-value** | One-sample Kolmogorov–Smirnov goodness-of-fit p-value, based on the largest gap between the sample and fitted cumulative distributions. | Blank when the fit failed or was skipped, or when no KS p-value was obtained. |
| **GOF acceptable?** | `YES` when the reported AD p-value meets the goodness-of-fit threshold (0.05 by default). | `NO` when the p-value is below the threshold or is missing, including failed or skipped fits. |
| **Support mode** | The range assumed for fitting. The group fit uses the measurement values to infer a signed or positive zero-bound mode. | `not assessed` when skipped by policy. With no usable measurements the mode is `unknown`. |
| **Warning / notes summary** | Guidance about the fit, including whether it is approximate. | Indicates the fit is unavailable or skipped when either condition applies. |

## Skipped Or Insufficient-Data Messages

Sometimes Group Analysis cannot produce a full comparison. That is still a useful result, because
the dashboard tells you why the comparison should not be trusted or cannot be run.

Common messages include:

- **Group Analysis skipped: at least 2 groups are required.**
- **Group Analysis skipped: no numeric MEAS values are available.**
- **Group Analysis skipped: no eligible metrics are available.**
- **Group Analysis skipped: grouping assignments could not be matched to the exported measurement
  rows.**
- **Single-reference group analysis skipped: grouped rows span multiple references.**
- **Multi-reference group analysis skipped: grouped rows span only one reference.**

How to respond:

- If there are fewer than 2 populated groups, fix the grouping or export more data.
- If numeric MEAS values are missing, check parsing and filters.
- If no eligible metrics are available, check characteristic names, aliases, and whether the export
  contains comparable measurements.
- If grouping assignments could not be matched, revisit [Export grouping](../export_grouping.md)
  and confirm that the grouping was built for the exported rows.
- If the selected scope conflicts with the data, use automatic scope or choose the scope that
  matches the number of references in the export.

Do not treat a skipped message as a failed app run. Treat it as a data-readiness message.

## Workbook Details Are Secondary

The normal grouped Export reading path is the dashboard. Standard grouped Export adds
Group Analysis to the HTML dashboard rather than adding extra Group Analysis workbook
sheets.

The workbook remains useful for:

- the main exported measurement sheets,
- selected workbook charts,
- records that need spreadsheet review,
- technical verification of detailed numbers, and
- legacy or internal/debug diagnostics when explicitly enabled.

If a workbook includes a **Group Analysis** sheet or **Group Analysis Plots** sheet, treat it as
a secondary or legacy/debug view of the same analysis. Start with the dashboard first, then open
workbook details only when you need spreadsheet-level review, audit evidence, or troubleshooting.

If a separate **Diagnostics** worksheet appears, treat it as internal/debug information. Routine
users should use the dashboard warnings, run notes, and metric blocks instead. Its **Metric
cautions** section lists the statistics engine's notes for each metric in plain language, for
example a small sample or an approximate confidence interval. These notes are not added to the
warning count.

## Safe Interpretation Checklist

Before you make a process decision, run through this checklist:

- Confirm you are reading the correct metric and correct groups.
- Check warnings and run notes before reading charts.
- Check the sample counts. Very small or very uneven groups need extra caution.
- Read the key takeaway and metric summary before opening detailed tables.
- Read the adjusted p-value first in pairwise rows.
- Read the effect size next.
- Check Delta mean so you know the direction and size of the average shift.
- Look at distribution context if shown; averages are not the whole story.
- Review spec status and capability before deciding operational urgency.
- If the result is borderline, treat it as a signal to review more data, not as proof.
- If significance and practical importance disagree, slow down and investigate.

## Final Takeaway

Group Analysis is meant to help you move from **"Are these groups different?"** to
**"Does that difference matter, and what should I do next?"**

The safest dashboard reading pattern is:

1. **Group comparison summary** for scope, status, and warnings.
2. **Metric jump list** to choose the characteristic.
3. **Key takeaways** for the plain-language signal.
4. **Metric summary** for spec status, restrictions, action, and flags.
5. **Plots** for visual confirmation.
6. **Detailed tables** for adjusted p-value, effect size, Delta mean, and technical review.

If those signals point in the same direction, you can usually act with more confidence. If they
disagree, the dashboard is telling you to slow down, review the cautions, and gather context before
making a decision.
