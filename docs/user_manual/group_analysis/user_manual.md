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

Open **Warning details** in the dashboard or the Group Analysis worksheet. Find the
characteristic and, for a multi-reference comparison, its reference. Match the group label and
**Group ID** to the group definitions and pair rows. Manual groups use their labels alone.
The table lists one row per affected group, even when every measurement in the group was
excluded. The summary counts each warning once. A skipped characteristic can have a warning
without a results table.

Reports grouping presets allow **12 rules** plus the unassigned population. Manual groups
can exceed that count. Each additional group adds a comparison with every existing group.
For example, 40 populated manual groups produce 780 pairs for a fully comparable characteristic.
Larger comparisons take more time and memory. You can cancel an export and keep the last
completed workbook and dashboard.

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

The desktop preview shows one pair from the same result. **UNRESOLVED** means the test
could not supply an adjusted p-value. Check the sample sizes, ties and flags before drawing
a conclusion. The distribution table tests shape separately for the same eligible pairs.
Holm correction uses only those pairs, so adjusted p-values can differ from earlier builds
that tested every pair. When pairwise comparisons are blocked, the metric summary and
Excel notes explain why both the overall and pairwise distribution tests are absent.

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
bootstrap helper uses seed `42` for the first estimable pair and adds one for each subsequent
estimable pair in result order. With `include_effect_size_ci` enabled, intervals after the
first eligible pair can therefore differ from earlier builds. The first pair and the overall
(omnibus) interval are unchanged. The normal Reports path leaves this option off. Parametric
pairwise effects use Cohen's d. The rank-based path uses Cliff's delta. Both require at least
two values in each group. Cohen's d also requires nonzero pooled variance.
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
  cannot be computed. The HTML descriptive table shows the engine’s Cp and Cpk bounds in the
  `Cp Ci` and `Cpk Ci` columns when available. The metric summary names the capability strategy
  used. Interpret capability and intervals alongside data quality, distribution context and
  specification status.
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
the selected measurements for the displayed metric. Its model can use a downsampled chart
sample. The histogram's observed NOK uses the full summary sample.

In **Group Analysis**, the **Descriptive stats** rows use each group's finite measurements.
The separate **Combined sample** row uses all eligible finite measurements of the same
characteristic and reference, with each measurement contributing once. Its fit uses that full
pool. Both reports show the combined row inside the corresponding Group Analysis metric.
The combined row has no group ID. Distribution difference tests compare separate groups.
In the dashboard, hover over a rounded combined mean, sample SD, minimum or maximum to
see the full value. The workbook stores these as numeric cells.

A fit needs at least three finite numeric measurements with variation and at least one successful
candidate. Risk needs common valid specification limits in Group Analysis. The histogram and
combined fit cap displayed quality at Unreliable for 1–9 measurements and at Medium for 10–24.
Weak or Unreliable quality withholds modeled risk. Reports skips fits in Group Analysis for
metrics with more than 10,000 finite measurements across their groups.

### Capability, distribution and risk inventory

In the table, **histogram** refers to both the workbook summary and the dashboard histogram.
**Combined** refers to the pooled Group Analysis row in XLSX and HTML. **Group** refers to
the group-specific rows or the legacy workbook's Distribution Shape Profile By Group.
**Comparison** refers to the groups within one metric, either together or in pairs.
LSL and USL are the lower and upper specification limits.

| Display field | Definition | Required inputs | Scope and view | Unavailable or withheld |
| --- | --- | --- | --- | --- |
| `Metric`, `Group`, `Group A`, `Group B` | Characteristic identity and the labels of the groups being described or compared. | Selected characteristic, reference in multi-reference analysis, and group assignments. | Group, comparison, workbook coverage. | The combined row inherits the metric identity and has no group label. Skipped metrics are reported in diagnostics. |
| `Samples`, `N` | Number of usable measurements. This is the denominator of observed NOK %. | Finite measurements in the selected scope. | Group, combined, histogram. | Zero for an empty sample. Group Analysis may omit the row or metric. |
| `Mean` | Arithmetic average. | At least one finite measurement. | Group, combined, histogram. | Blank in Group Analysis or `N/A` in the histogram. |
| `Median` | Middle measurement, or mean of the middle two. | At least one finite measurement. | Group, histogram. | Blank or `N/A`. |
| `Q1`, `Q3` | 25th and 75th percentiles, respectively. | Finite group measurements. | Group, HTML. | Blank when unavailable. |
| `IQR` | 75th percentile minus 25th percentile. | Finite group measurements. | Group. | Blank when unavailable. |
| `Min`, `Max` | Smallest and largest usable measurements, respectively. | At least one finite measurement. | Group, combined, histogram. | Blank or `N/A`. |
| `Std`, `Std dev`, `Std Dev`, `Sample SD` | Sample standard deviation, using N − 1. Combined SD includes variation within and between groups. | At least two finite measurements for sample SD. | Group, combined, histogram. | Blank in Group Analysis when unavailable. The histogram uses zero spread for fewer than two observations. |
| `Cp`, `Cp (ref)` | Specification width (USL − LSL) divided by six sample standard deviations. | Two active valid limits and nonzero sample spread. | Group and histogram. The histogram's `(ref)` suffix flags a reference estimate when fit is non-normal or modeled risk is withheld. | Blank or `N/A`. The histogram omits Cp for one-sided specs. |
| `Cpk`, `Cpk (ref)` | The smaller of USL − mean and mean − LSL, divided by three sample standard deviations. | Two active valid limits, mean and nonzero sample spread. | Group and histogram. The histogram uses the same reference convention as Cp. | Blank or `N/A`. A one-sided specification uses the applicable one-sided index. |
| `Cpu`, `Cpu (ref)`, `Cpk+` | Upper-limit distance (USL − mean) divided by three sample standard deviations. | Active upper limit, mean and nonzero sample spread. | Group HTML and histogram (`Cpu`). Group Analysis uses `Cpk+` as the upper-only index name. | Blank or `N/A` when unavailable. |
| `Cpl`, `Cpl (ref)`, `Cpk-` | Lower-limit distance (mean − LSL) divided by three sample standard deviations. | Active lower limit, mean and nonzero sample spread. | Group HTML and histogram (`Cpl`). Group Analysis uses `Cpk-` as the lower-only index name. | Blank or `N/A` when unavailable. |
| `Capability`, `Cap type`, `Capability type` | The applicable index value and its name. | The same inputs as Cpk, Cpu or Cpl. | Group. HTML can put the index name in the numeric column heading. | Blank when unavailable. Group Analysis disables capability for noncomparable specs. |
| `Capability limits` | Limits used by the index, or the reason the index is unavailable. | Stored capability mode and status. | Group. XLSX includes this text in Notes. | Reports no specification limits, zero spread or insufficient data when known. Omitted when capability is disabled for the metric. |
| `Capability CI` | 95% confidence bounds for Cpk or the one-sided index, plus Cp for two-sided limits. | Available index, sample count and a supported interval calculation. | Group, XLSX. | `95% CI unavailable` for a named index without bounds, or `N/A` when there is no index. |
| `Cp Ci`, `Cpk Ci` | Lower and upper 95% confidence bounds from the engine’s Cp and Cpk fields. | An applicable index and at least 25 group measurements for the engine interval. | Group, HTML descriptive table. | Blank when the engine interval is unavailable. |
| `Capability summary` | Metric-level capability readout, including its readiness tier or availability. Capable starts at 1.67, Good is above 1.33, Marginal starts at 1.00, and lower values are Risk. | Comparable specs and the capability result for the metric's groups. | Comparison, XLSX. Plot summaries can identify the lowest-capability group. | Explains disabled or inapplicable capability. |
| `Capability method` | Strategy used to compute capability. | Available capability strategy. | Comparison, XLSX and HTML. | Omitted if disabled or unavailable. |
| `Model`, `Fit model`, `Best fit model` | Candidate with the lowest Bayesian information criterion (BIC) among candidates that pass goodness of fit. If none pass, the service uses the candidate with the lowest BIC overall. | A usable sample and at least one fitted candidate. | Histogram, group, combined. | `N/A` in the histogram, `Not available` on a failed group or combined fit, or `Skipped by policy`. |
| `Selected model curve` | Density curve of the selected distribution over the chart range. | Fitted model and its density values. | Histogram. | Omitted if no curve is available. The curve remains for weak or unreliable fits. |
| `Fit quality` | Rating of the selected fit. Under the default check, Strong starts at 0.10 and Medium at 0.05. Both require passing goodness of fit. Weak starts at 0.01. The default reported AD p-value uses the KS p-value as a proxy. | Selected fit, reported p-value, acceptance threshold and, for histogram and combined displays, sample count. | Histogram, group, combined. | Unreliable below 0.01 or for a failed fit or missing p-value. `not run` for a policy skip. |
| `LSL`, `USL`, `Nominal` | Lower specification limit, upper specification limit and target value, respectively. | The metric’s specification. | Histogram context and group plot reference lines. | Missing limits are omitted. Comparison charts suppress limits when the groups lack a common specification. |
| `Warning` | Caution about limited sample size, fit quality or capability uncertainty. | Displayed fit quality and full summary sample count. | Histogram. | Omitted when no relevant warning applies. |
| `NOK` | Observed count strictly outside the active limits. The histogram can break out failures below LSL and above USL. | Finite measurements and active limits. | Histogram, combined. | Combined is blank without common valid limits. In the histogram a missing side adds no failures. Weak fit leaves the observed count visible. |
| `NOK %` | Observed NOK count divided by sample size, expressed as a percentage. | Observed NOK and sample size. | Histogram, combined. | Combined is blank without common valid limits. The histogram uses zero for an empty sample or when no failures can be counted. |
| `Est. NOK %` | Modeled probability outside specification, expressed as a percentage. It sums the active tails. | Medium or Strong displayed fit and at least one active limit. | Histogram, combined. | In the histogram, omitted for Weak or Unreliable fit and `N/A` when a displayed estimate is missing. In the combined row, blank when withheld or unavailable. |
| `Est. PPM` | Expected number outside specification per million measurements, equal to modeled outside probability × 1,000,000. | Medium or Strong fit and at least one active common limit. | Combined. | Blank when the fit is weak, unavailable or skipped, or common limits are unavailable. |
| `Yield %` | Modeled percentage inside specification, equal to 100% minus Est. NOK %. | Medium or Strong fit and at least one active common limit. | Combined. | Blank when the fit is weak, unavailable or skipped, or common limits are unavailable. |
| `L / U`, `Tail shading` | Lower and upper tails. L and U show measured counts inside NOK and modeled tail probabilities inside Est. NOK %. The histogram may shade active modeled tails. | Observed counts or a displayed risk estimate, plus the relevant limit. | Histogram. | Inactive sides are omitted. The modeled breakdown is hidden below 0.0001% total. A positive displayed probability below that threshold reads `<0.0001%`. |
| `AD p-value` | Anderson–Darling goodness-of-fit p-value, emphasizing tail discrepancies. The default fit uses the KS p-value as an approximation. | Group sample and fitted model. | Group, legacy profile. | Blank if missing, failed or skipped. |
| `KS p-value` | One-sample Kolmogorov–Smirnov p-value, based on the largest gap between empirical and fitted cumulative distributions. | Group sample and fitted model. | Group, legacy profile. | Blank if missing, failed or skipped. |
| `GOF acceptable?` | Whether the reported AD p-value meets the goodness-of-fit threshold, 0.05 by default. | Reported AD p-value and threshold. | Group, legacy profile. | `NO` for a missing p-value, a failed or skipped fit, or a result below threshold. |
| `Support mode` | Range assumed by the fitting service, such as signed or positive zero-bound. | Group measurements used to infer support. | Group, legacy profile. | `not assessed` when skipped, `unknown` when no mode can be inferred. |
| `Warning / notes summary`, `Shape caution`, `Notes` | Explains approximate, failed or skipped group fits. XLSX Notes can also include capability limits or flags. | Group fit status and notes, or group capability and flags. | Group. | Explains a skipped or failed fit, or is blank when there are no notes. |
| `Test used`, `distribution test used` | Shape test. Two groups use two-sample KS. An omnibus comparison across three or more groups uses k-sample Anderson–Darling. | At least two finite measurements in each tested sample. | Comparison, HTML and legacy workbook. | The test name may remain with blank results when evidence is insufficient. |
| `raw p-value` | Probability, assuming equal distributions, of a shape-test result at least as extreme as observed. | A completed shape test. | Comparison, HTML and legacy workbook. | Blank when unavailable. |
| `adjusted p-value` | Shape-test p-value after the applicable multiple-comparison correction. | Valid raw p-values within the correction family. | Comparison, HTML and legacy workbook. | Blank when unavailable or when no adjusted value is supplied. |
| `significant?` | Whether the omnibus p-value is below the analysis threshold. | Omnibus p-value and configured alpha. | Comparison, HTML and legacy workbook. | `NO` if no valid p-value is available. |
| `distance metric`, `Wasserstein distance` | The same first Wasserstein distance in measurement units, measuring separation between two empirical distributions. | Two eligible finite samples. | Pairwise comparison, HTML and legacy workbook. | Blank when the distance is unavailable. |
| `Practical severity` | Distance band. Low is below 0.1, Moderate is below 0.5, and High starts at 0.5 in measurement units. | Wasserstein distance. | Pairwise comparison, HTML and legacy workbook. | `Not reported` when distance is unavailable. |
| `warning / assumptions`, `Warnings`, `flags` | Sample, specification and fit cautions that qualify the results. | Group and test eligibility, sample counts, specification status or fit quality. | Group, comparison, HTML and workbook. | Blank or `none` when no warning applies. |
| `comment / verdict`, `verdict`, `comment`, `Shape note`, `Plain-language takeaway`, `Suggested action` | Interpretation and guidance from the shape tests, adjusted evidence, effect magnitude or cautions. The coverage comment explains metric eligibility. | Available test, fit and comparability results. | Comparison and workbook diagnostics. | Can report insufficient evidence, descriptive-only results or a skipped metric. |
| `Priority signal`, `Use caution`, `Recommended action` | Summary of the most relevant result, restriction or next action for the metric. | Available pairwise, capability, distribution and eligibility evidence. | Comparison, workbook and HTML. | Omitted when no corresponding message is available. |
| `Spec status`, `Groups`, `Pairwise comparisons`, `Included in Light`, `Included in Standard` | Coverage records the comparability of specifications, populated groups, pairwise results and whether analysis includes the metric at each level. | Metric eligibility, group counts, spec comparison and executed tests. | Workbook diagnostics, per metric. | Skipped metrics have zero comparisons and `NO` inclusion. |
| `Analysis method`, `Analysis method version`, `Capability method version`, `Group Analysis effective scope` | Provenance identifies the method, its contract versions and the resolved single- or multi-reference scope. | Completed Reports export and applicable analysis settings. | Workbook Report Scope and HTML provenance, whole report. | Omitted if the corresponding analysis or method does not apply. |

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
