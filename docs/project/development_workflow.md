# Metroliza Development Workflow

Status: Active  
Owner: Maintainer  
Last reviewed: 2026-12-07 (repository workflow and issue triage)

## 1. Core rule: Issue first

Every implementation change starts from a GitHub Issue. The Issue explains why the work exists and
what completion means; the branch and pull request implement it.

Exceptions are limited to trivial typo/link fixes that cannot affect behavior, packaging, release
evidence, or a public contract. Even then, the pull request must explain the scope.

One pull request should have one primary Issue. If an Issue needs several independently reviewable
slices, use several pull requests and keep the Issue open until all acceptance criteria are met.

## 2. Active branch policy

Current branch roles are defined in the [branching strategy](../release_checks/branching_strategy.md).
The [versioning policy](versioning_policy.md) owns `dev.N` / `rc.N` / accepted stable identities,
actual build dates and the additional `1.0.0` product targets; branch roles remain unchanged.
The [2026-08-22 decision](../release_checks/rc2_branch_transition_decision_2026-08-22.md) preserves
historical validation evidence.

### Steady-state repository shape

Keep the remote branch set intentionally small: `main`, `dev`, `rc`, and branches that are heads
of genuinely active unmerged PRs. Temporary delivery
integration/acceptance branches are explicit exceptions, not a permanent layer.
The [2026-11-13 naming decision](../release_checks/branching_strategy.md) defines the current
roles; earlier retained-ref inventories remain historical evidence.

Branches are disposable work refs. PRs, commit/tree SHAs, CI runs, artifacts and tags preserve
history and evidence. The repository uses the [branch retirement checklist](#branch-retirement-checklist)
for merged topic branches. GitHub's automatic deletion on merge is disabled.

### Branch retirement checklist

GitHub deletes the source branch of a merged PR automatically. Check for a named live consumer before
the merge. The steps below apply to every other deletion. Follow the
[cleanup gate](../release_checks/branching_strategy.md#cleanup-gate) for the full procedure.

1. Mark the branch `DELETE_CANDIDATE` unless a named live consumer still needs that exact ref.
   Record any such consumer and its retirement trigger.
2. Before deletion, re-read the exact ref/full SHA, PR state and complete remote inventory. Check
   live consumers and record any required owner attestations. Verify that the retained destination
   contains accepted work and that no unreviewed unique work remains. Recover the exact source
   commit/tree from the recorded durable recovery ref or approved recovery object in a clean
   disposable repository. This applies to every deletion that GitHub did not perform automatically
   after a merge.
3. Record the Product Owner approval and finite manifest in [#960](https://github.com/hexafe/metroliza/issues/960).
   Include the exact ref/full expected SHA, recovery proof, consumer evidence, rollback owner and
   guarded command. A change to the candidate or recovery ref requires fresh evidence and approval.
4. Delete each approved exact ref/SHA at most once using an expected-old-value guard. Immediately
   verify absence, the unchanged recovery ref/commit/tree and the complete remote inventory. Record
   the result and any adverse receipts in [#960](https://github.com/hexafe/metroliza/issues/960).

### Normal development

- `dev` is the canonical development base.
- Create feature, fix, refactor, test, security, documentation, and chore branches from `dev`
  unless the Issue is explicitly release-specific.
- Normal pull requests target `dev`.
- Broad new work must not target `rc` or the current production `main`.

### Current release candidate

- `rc` (formerly `release/2026.09-rc1` under [#1153](https://github.com/hexafe/metroliza/issues/1153))
  supports reviewed stabilization. The immutable [candidate tag](../release_checks/branching_strategy.md#candidate-lifecycle)
  identifies the exact source for qualification.
- Final candidate build identity and packaged Windows acceptance are pending; qualify the exact artifact before RC distribution.
- The 2026.06 RC2 cycle closed without a release (#901); `release/2026.06-rc2` was retired (recovery tag `archive/2026.06-rc2/final`). The old `rc2` hosted-blob links are preserved by the rename to `rc`; see branching strategy §0.
- Only release-blocking fixes, packaging/evidence work, release metadata/notes, and narrowly
  approved security/legal changes target `rc`.
- Every accepted release-line change is reconciled into `dev` through a reviewed PR or an
  explicitly recorded equivalent; do not allow a release-only fix to disappear from future work.

### Transitional and production branches

- `rc` is the freeze integration ref (and historical redirect target), not a routine development
  base; candidates are identified by immutable `vX.Y.Z-rc.N` tags. Do not recreate retired
  `rc2`, `release/2026.09-rc1`, `develop`, or `master` branches.
- Product promotion to `main` requires exact candidate automation, all applicable #901 packaged,
  clean-machine Windows, Google, notices, and legal evidence, and a release-owner Go decision.
- No force-push, history rewrite, or synthetic branch reconciliation is permitted.
- GitHub still presents `main` as the default branch, so select the PR base explicitly:
  `dev` for normal work or `rc` for approved current release work.

### PR template publication

[GitHub serves PR templates from the default branch](https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/creating-a-pull-request-template-for-your-repository).
Merging this policy to `dev` activates repository guidance but does not update the form
auto-filled from `main`. The coordinator owns the following mandatory interim procedure for
new PRs and the next safe update of an existing PR:

1. Read `.github/pull_request_template.md` from an exact accepted `dev` commit. Before #1063
   merges, use the exact candidate template admitted by the #1061 packet and identify it as such.
2. Explicitly apply that template to the PR body (for example, edit a local body file and use
   `gh pr create --body-file` or `gh pr edit --body-file`). Merge required fields into an existing
   body without losing its evidence. Do not rely on the automatically selected template.
3. Record the template source commit and verify the published body contains its lifecycle,
   routing/authority and closeout controls, with applicable evidence or explicit pending status.
   Check repository links in the PR-body context; absolute `blob/dev/...` links are used in
   the template. Bind acceptance evidence separately to immutable commits, not those moving links.
4. Verify the published **Performance evidence** section. For each speed, throughput or memory
   claim, check the [measurement record](../perf_baseline.md#performance-claims) against the
   actual baseline and candidate. Remove unsupported claims before handoff. If no claim remains,
   write **No performance claim**. This does not waive applicable benchmark or parity gates.

Default-branch template synchronization is tracked in #1061. The separately admitted 2026-11-13
cleanup packet permits synchronizing this accepted governance template to `main` without promoting
product code. Compare its blob on `main` with the exact accepted source and verify the auto-filled
PR body before recording automatic-template activation. Until that readback, the explicit procedure
above remains mandatory. Template publication does not waive release evidence or authorize product
promotion; `main` remains the production/history default.

## 3. Issue lifecycle

### 3.1 Create

Use the corresponding structured form once the [default-branch issue-form publication](https://github.com/hexafe/metroliza/issues/921)
is merged to `main` and the [GitHub chooser](https://github.com/hexafe/metroliza/issues/new/choose) is verified.
Until then, use the matching accepted form on `dev` as a guide for a blank issue.

- Bug report — observed incorrect behavior or regression.
- Feature request — a user-facing capability or behavior change.
- Technical task — architecture, refactor, tests, performance, docs, security, or release work.

Record type, owning area, workflow status and any assessed priority using the
[repository labels](#5-repository-label-taxonomy). A title prefix can aid scanning.

### 3.2 Triage

Confirm:

- type and priority;
- owning area;
- user/engineering problem;
- acceptance criteria;
- dependencies/blockers;
- data, security, compatibility, packaging, and documentation impact;
- validation tier;
- target base branch;
- applicable [planning milestone](#milestones);
- whether the work must be split.

Close duplicate, superseded, or rejected Issues with a reason. Do not leave an Issue open merely as
a vague idea bucket.

#### Milestones

The [#921 planning milestones](https://github.com/hexafe/metroliza/issues/921) are:

- [Foundation and branch recovery](https://github.com/hexafe/metroliza/milestone/1)
- [Reproducible baseline](https://github.com/hexafe/metroliza/milestone/2)
- [Stable core and reporting](https://github.com/hexafe/metroliza/milestone/3)
- [Performance and packaging](https://github.com/hexafe/metroliza/milestone/4)
- [Realtime analytics MVP](https://github.com/hexafe/metroliza/milestone/5)
- [1.0 release hardening](https://github.com/hexafe/metroliza/milestone/6)

Use the milestone that owns the primary outcome. Milestones group related issues. Follow the
[roadmap](roadmap.md) and [release workflow](#8-release-workflow) for delivery and acceptance gates.

### 3.3 Definition of Ready

An Issue is ready when:

- [ ] the current behavior/problem is stated;
- [ ] intended outcome and non-goals are stated;
- [ ] acceptance criteria are testable;
- [ ] affected package/workflow is identified;
- [ ] target branch (`dev` or approved `rc`) is identified;
- [ ] compatibility/data migration risk is identified;
- [ ] validation tier and likely focused tests are named;
- [ ] dependencies are resolved or linked;
- [ ] the work is small enough for one reviewable PR or has an explicit slice plan.

### 3.4 Implement

Create a branch from the approved base.

Recommended names:

```text
fix/<issue>-short-description
feature/<issue>-short-description
refactor/<issue>-short-description
docs/<issue>-short-description
test/<issue>-short-description
security/<issue>-short-description
chore/<issue>-short-description
rc
hotfix/<version>-short-description
```

Examples:

```text
docs/902-roadmap-consolidation
refactor/903-export-run-stages
security/906-bandit-renewal
```

Implementation rules:

- Keep scope aligned with the Issue.
- Add or change tests with behavior changes.
- Separate refactor from feature behavior.
- Use canonical `metroliza.*` imports for new/touched implementation.
- Keep `modules.*` changes limited to explicit compatibility maintenance.
- Reuse package-owned contracts and services instead of reaching into private attributes.
- Preserve atomic transactions/publication and deterministic cleanup.
- Do not commit generated local artifacts unless the repository explicitly tracks that artifact
  and its regeneration contract.
- Release-line work must remain within the frozen candidate scope and name its reconciliation path
  to `dev`.

### 3.5 Pull request

A pull request must:

- target the correct base branch explicitly;
- link the primary Issue (`Closes #...` when the PR completes it, otherwise `Refs #...`);
- state user/engineering impact and non-goals;
- describe risk and rollback;
- identify validation tier and exact commands/results;
- call out schema, public contract, packaging, security, native, Google, dashboard, or compatibility
  impact;
- explain release-to-`dev` reconciliation when it targets a release branch;
- remain small enough to review or explain why a larger integration PR is unavoidable.

Do not use “tests pass” as evidence without the command, result, or CI run. Do not mark a manual gate
complete from a mocked/unit test.

### 3.6 Review and merge

Review checks:

- acceptance criteria are covered;
- the base branch is correct;
- behavior and failure paths are understood;
- ownership boundaries improve or remain stable;
- tests prove the changed contract rather than only implementation details;
- sensitive data is absent;
- documentation/release evidence is synchronized;
- rollback is possible;
- release fixes have a documented reconciliation path into `dev`.

Preferred merge style for normal work is squash when repository policy/settings allow it, so one
Issue slice becomes one understandable commit. Release reconciliation may use a different method
only when history/evidence requires it.

### 3.7 Definition of Done

- [ ] Issue acceptance criteria are satisfied.
- [ ] Required focused/full/manual validation is recorded.
- [ ] CI is terminal for the exact merged content/tree.
- [ ] Documentation and changelog/release evidence are updated when applicable.
- [ ] Compatibility/data migration and rollback are complete.
- [ ] Release-line work is reconciled into `dev` or has an explicit tracked blocker.
- [ ] Temporary files/flags/dead plans are removed or explicitly tracked.
- [ ] Follow-up work has separate Issues rather than hidden TODOs.
- [ ] The primary Issue is closed by the merge or closed with a final evidence comment.
- [ ] GitHub deleted the merged source branch, or a named live dependency and retirement trigger are recorded.

## 4. Priority model

| Priority | Meaning | Typical examples |
|---|---|---|
| P0 | Product head, data, release, or development base cannot be trusted safely | unvalidated candidate, destructive corruption risk, active secret exposure |
| P1 | Important release/integrity/security risk or major maintenance blast radius | packaging blocker, expiring security waiver, giant critical orchestrator |
| P2 | Valuable platform/product improvement with a workable current path | package centralization, measured optional acceleration |
| P3 | Polish, experiment, or low-impact convenience | minor visual refinements, exploratory spike |

Priority is about impact and urgency, not implementation size.

## 5. Repository label taxonomy

The [active taxonomy](https://github.com/hexafe/metroliza/issues/921#issuecomment-6657461182)
records one primary type, one owning area and one workflow status per open issue. Apply a priority
label when impact and urgency have been assessed. Preserve existing labels and issue history, including
legacy labels and Dependabot metadata.

### Type

- `type:bug`
- `type:feature`
- `type:refactor`
- `type:docs`
- `type:test`
- `type:performance`
- `type:security`
- `type:release`
- `type:research`

### Area

- `area:app`
- `area:ui`
- `area:parsing`
- `area:ocr`
- `area:reports`
- `area:storage`
- `area:export`
- `area:charts-dashboard`
- `area:tabular`
- `area:industrial`
- `area:realtime`
- `area:analytics`
- `area:native`
- `area:packaging-ci`
- `area:docs`

### Priority and status

- `priority:P0` through `priority:P3` follow the [priority model](#4-priority-model).
- `status:backlog` marks reviewed future work that needs decomposition, a decision or a new bounded packet.
- `status:ready` marks a bounded next step with criteria. Implementation and merge still require authority.
- `status:blocked` records a named prerequisite or decision blocking the next step.
- `status:needs-evidence` records missing causal, runtime or owner acceptance evidence for existing work.

The optional [feature maturity labels](https://github.com/hexafe/metroliza/issues/921#issuecomment-6660077096)
record the current product evidence alongside the workflow status. Use `feature:implemented`,
`feature:working-core`, `feature:partial`, `feature:not-implemented` or `feature:decision` as applicable.

## 6. Validation tiers

### Dependency versions and updates

Pin the direct dependencies listed in `requirements*.txt` to exact versions; retain immutable commit
references for Git dependencies. CI and packaging consume those files. Keep duplicate requirements
consistent across runtime, development, build and optional environments. These pins cover the listed
dependencies; they do not lock every transitive dependency or the complete build toolchain.

Review upstream releases periodically and before adopting a dependency feature. An update proposal
records the old/new versions, release notes, security fixes, useful features, compatibility changes,
and expected benefit. Change the pins deliberately in a separate update PR, run Tier 3 validation
and output-equivalence checks, and measure affected flows when performance may change. Rebuild and
qualify affected packages before accepting the new dependency version. Security fixes receive prompt
review. A newly published release alone does not change the accepted pins.

The PO adopted this policy in [STEP3 Issue #1151](https://github.com/hexafe/metroliza/issues/1151)
on 2026-10-22 after an open XlsxWriter range selected a new release with different XLSX internals.
STEP3 freezes runtime/development versions from its validated environment and records separate
provenance and verification limits for build and optional dependencies.

### Tier 0 — Documentation/process only

Use when no code, runtime configuration, packaging, or generated artifact changes.

Expected evidence:

```bash
PYTHONPATH=src:. python -m pytest tests/test_docs_markdown_links.py -q
python scripts/check_release_hygiene.py
git diff --check
```

Add any repository policy/index tests affected by the change.

### Tier 1 — Focused behavior

Use for a small, isolated implementation change.

Expected evidence:

- focused unit/contract tests for the changed behavior;
- Ruff on changed paths;
- compileall or appropriate language build check;
- `git diff --check`.

### Tier 2 — Subsystem integration

Use for parser, report repository, export, dashboard, tabular, industrial, realtime, UI task, or
native adapter changes.

Expected evidence:

- focused tests plus the subsystem regression set;
- architecture/compatibility tests when boundaries change;
- relevant performance/parity tests;
- full Ruff and compileall;
- release metadata/docs checks when applicable.

#### Synthetic Reports reference journey

Run this test after changing report parsing, reviewed metadata, filtering, grouping,
or publication:

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=src:. python -m pytest -q \
  tests/test_1089_acceptance_analytics.py::test_reports_import_filter_grouping_and_published_output_scope
```

The test generates three text CMM PDFs in a temporary directory. It imports them
through the Reports UI, assigns references by source filename, and leaves
`source-3.pdf` without a reference. Fixed report dates determine the readings'
order within `REF-SHARED`. A stored Y-axis row exercises exclusion by the X-axis filter.
Two additional X-axis rows in `REF-SHARED` exercise `missing` and `invalid` through
the typed `ParseResultV2` import boundary. SQLite preserves both states in source
provenance and stores `NULL` as the measurement value for each. The fixture supplies
these states directly through the typed import. The three PDFs supply the readings
for the native-text parsing control.

| Chart section | Finite readings | Mean | Sample size |
| --- | --- | --- | --- |
| `REF-SHARED` | 10.01, 10.07 | 10.04 | 2 |
| Report without a reference | 9.94 | 9.94 | 1 |

The test checks the workbook chart ranges and offline dashboard, with specification
limits 9.9 and 10.1. Floating-point comparisons use a relative tolerance of `1e-6`
and an absolute tolerance of `1e-12`. The workbook keeps two blank measurement
cells in the raw sheet and chart series range. The dashboard plots only finite
points. The two state labels appear only in SQLite source provenance.
The published scope field `Analysed measurement rows` counts the five selected
X-axis rows, including the two blanks. The per-chart sample sizes count the three
finite readings. Both formats show the missing-reference warning for Group
Analysis. In the dashboard's pairwise table, the two one-reading groups produce
`insufficient_n` with no p-value. The companion grouping test
`test_rule_group_analysis_shares_definitions_and_pairwise_evidence_in_xlsx_and_html`
checks pairwise results across both formats. The reference test checks scope and
labels exactly, compares the repeated export, and checks the published PNG assets.

On 2026-12-01, a single local run of test blob `f5a9a0b2882b` took 22.02 seconds
and reached 352,784 KiB peak RSS, as measured by GNU `time -v` for the pytest
process. The host used an Intel Xeon W-10855M, Linux x86_64 `7.2.15-1-omarchy`,
CPython 3.11.16 and PyQt/Qt 6.6.1 with the offscreen platform. This is a baseline
observation for the synthetic test, with no timing assertion.

This journey runs in Linux Unit tests and Windows core smoke. The Windows run
asserts that Qt loaded the Windows platform plugin. The exporter omitted the
summary histogram and trend in the separate synthetic control with an all-null
reference. That observation, an authoritative CMM column layout for missing and
invalid raw PDF values, OCR, and the statistical interpretation profile are tracked
in [#912](https://github.com/hexafe/metroliza/issues/912).

### Tier 3 — Full repository CI

Required for broad/cross-cutting changes, dependency changes, shared contracts, schema changes,
release candidates, and any change with large blast radius.

Expected evidence:

- exact CI test/coverage recipe;
- all real-Qt append shards;
- blocking coverage threshold;
- strict selected mypy boundaries;
- security and dependency audit;
- native locked builds/tests;
- release hygiene/docs/metadata checks;
- terminal GitHub Actions run for the exact head/content tree.

### Tier 4 — Release/manual evidence

Required when claiming a packaged/release/integration behavior:

- PyInstaller/Nuitka artifact build and hashes;
- clean-machine Windows launch/readiness;
- packaged parser/OCR/SQLite/dashboard/workbook smoke;
- secure Google conversion smoke when applicable;
- notices/inventory/legal review;
- rollback/fallback observation.

Automated tests cannot substitute for Tier 4 when the acceptance criterion concerns a real
packaged executable, OAuth service, clean machine, or legal sign-off.

## 7. Commit guidance

Use concise imperative messages with a useful scope:

```text
docs(project): consolidate active roadmaps
fix(parsing): reject mutated source before persistence
refactor(export): extract cancellation-safe stage coordinator
test(compat): move report behavior tests to canonical imports
```

A commit should be understandable without reading the entire diff. Avoid messages such as
“updates”, “fix stuff”, or model/session descriptions.

## 8. Release workflow

Historical June RC2 flow (cycle closed without a release on 2026-11-04, #901; kept as a record):

1. normal development proceeds on Issue branches from `develop`;
2. `release/2026.06-rc2` is frozen for release fixes/evidence only;
3. each release fix is validated on the exact candidate head and reconciled into `develop`;
4. #901 closes packaged Windows, Google, notice, and legal evidence;
5. the release owner records Go/No-Go;
6. only a Go candidate merges to `master` and receives a stable tag;
7. the production result is synchronized back to `develop`;
8. `rc2` can then be retired through an explicit cleanup decision.

Current versioned release flow (older September RC1 receipts remain historical):

1. develop features/refactors on Issue branches from `dev`;
2. prepare `rc` from the approved `dev` scope when it freezes, through a reviewed release decision;
3. allow only fixes, evidence, version metadata, and release documentation on the release branch;
4. after authorization, qualify the exact `vX.Y.Z-rc.N` tag automatically and manually;
5. merge the approved release into `main` and tag its exact stable public version, such as `v0.8.0`;
6. sync the production result back to `dev`;
7. close stabilization, retire temporary fix heads through the cleanup gate and preserve the evidence.

## 9. AI-assisted development rules

AI tools may inspect GitHub, propose plans, edit bounded branches, create Issues/PRs, and analyze
results. They do not replace review/evidence.

- Begin from the Issue and read current branch/code/docs before proposing a change.
- Verify the target branch explicitly; do not rely on GitHub's default `main` selection.
- Do not invent repository state or claim tests were run without an actual result.
- Do not make one product-wide commit when the work can be reviewed in slices.
- Keep private reasoning out of commits/Issues; record the decision, evidence, and trade-off.
- Do not expose secrets, customer data, proprietary reports, or local filesystem details.
- Verify generated changes against tests and public contracts.
- Write durable decisions back to GitHub; chat history is not the project database.

## 10. Handling discoveries during implementation

When unrelated work is found:

1. stop expanding the current PR;
2. record a new Issue with evidence and priority;
3. link it from the current Issue/PR;
4. continue only the approved scope unless the discovery is a release/data/security blocker;
5. for blockers, explain the scope change and split/re-triage when practical.

This prevents audits and refactors from turning into unreviewable “fix everything” branches.
