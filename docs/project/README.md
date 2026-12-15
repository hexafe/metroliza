# Metroliza Project Control Center

Status: Active  
Owner: Product/architecture maintainer  
Last reviewed: 2026-11-13 (current branch names; dated decisions retain their own evidence)
Review cadence: every release cycle or monthly, whichever is sooner

This directory is the canonical entry point for planning and developing Metroliza. GitHub Issues
track executable work. These documents explain the product, feature catalog, architecture, delivery
rules and ordered roadmap. The [versioning policy](versioning_policy.md) records the accepted
`0.8.0-dev.1` transition and the separate `1.0.0` product targets. Release evidence remains under
`docs/release_checks/`.

## Start here

1. [Product specification](./product_specification.md) — product definition, personas, workflows,
   full requirements, domain concepts, quality attributes, compatibility and release acceptance.
2. [Feature catalog](./feature_catalog.md) — every major product capability, current maturity,
   roadmap phase, strict prerequisites and tracking Issue.
3. [Roadmap](./roadmap.md) — eight ordered delivery phases, exit gates, milestone mapping and Issue
   prerequisite/integration sequencing.
4. [Architecture](./architecture.md) — canonical packages, dependency direction, data flows,
   compatibility layers, native backends and concentration risks. The [current implementation map](./current_state.md)
   traces the integrated code paths and fixture coverage.
5. [Development workflow](./development_workflow.md) — issue-first delivery, branch/PR rules,
   validation tiers, Definition of Ready and Definition of Done.
6. [AI orchestration and model routing](../engineering/codex-model-routing.md) — authority,
   whole-PR and worker routing, exact-head evidence, review, and merge boundaries; use the
   [task-packet](../engineering/codex-task-packet-template.md) and
   [PR-routing-report](../engineering/pr-routing-report-template.md) templates for durable records.
7. [Repository-wide bug sweep](../quality/bug_sweep/README.md) — #974/#975–#985 exact-tree
   ownership, finding protocol, current evidence inventory, and residual-risk closeout.
8. [ChatGPT workspace](./chatgpt_workspace.md) — project sources/chats aligned to GitHub so chat
   history never becomes the only record of a decision.
9. [RC2 branch transition decision](../release_checks/rc2_branch_transition_decision_2026-08-22.md)
   — historical branch roles, exact automatic evidence and the pending release blockers.

## AI orchestration ownership

- The Product Owner owns product direction and separately gated remote or destructive decisions.
- The external project orchestrator owns the Issue/specification, task packet, whole-PR routing,
  independent exact-head review, and merge decision.
- The admitted coordinator, Codex or Claude, owns bounded execution, integration, validation,
  internal exact-head readiness audit, and PR preparation.
- Workers own only explicitly bounded slices and cannot override the packet or repository sources
  of truth.

Root [`AGENTS.md`](../../AGENTS.md) is the concise session entry point. The playbook binds shared
`development-routing` policy v1.1 and model map v1.0 to Metroliza; the shared map alone maintains
exact model IDs/effort. This control center and architecture/workflow/release documents own
Metroliza product and engineering rules. Codex and Claude coordinators/workers never merge their
own PRs. One coordinator owns integration; one writer per file and one Docker/CI owner retain
resource control. Independent scope and delta review use fresh non-fork contexts, with prior
findings supplied to delta; all named review, CI and specialized acceptance gates remain.

The [accepted 2026-10-18 direction](https://github.com/hexafe/metroliza/issues/1061#issuecomment-6251973769)
applies immediately to new tasks and to running/paused work at its next safe packet boundary after
recording source, ownership, gates and spent/remaining budget continuity. It does not interrupt,
reset, spend or reassign just because routing changed. Before #1063 merges the accepted Issue/packet
is execution authority and branch docs are a review candidate; after merge they are the active
repository source. Named gates need explicit reconciliation before any change.

Clients without local skills must obtain the authoritative shared policy/map contents or immutable
snapshot and accepted packet from the coordinator, recording origin, version and hash. Do not infer
model defaults from repository mirrors or historical research; no particular host path is required.
Use the playbook's provider modes, quota evidence and takeover procedure without expanding action
authority. Shared policy selects routes; Metroliza still requires GitHub Codex Review, independent
exact-head review, actual CI, thread resolution and applicable SQLite/native/Windows/release gates.

## GitHub control plane

### Product backlog

- [#925 — complete product feature roadmap](https://github.com/hexafe/metroliza/issues/925) is the
  canonical checklist for all user-facing capabilities.
- Feature Issues [#926–#957](https://github.com/hexafe/metroliza/issues?q=is%3Aissue+repo%3Ahexafe%2Fmetroliza+number%3A926..957)
  cover workspace, import, parsers, OCR, database/curation, filters/groups, statistics, reports,
  tabular/industrial/realtime, automation, traceability, accessibility, extensibility, performance,
  legacy and licensing decisions.
- The full mapping and maturity status live in [feature_catalog.md](./feature_catalog.md).

### Dependency policy

[Issue #967](https://github.com/hexafe/metroliza/issues/967) defines `Dependencies` as strict
prerequisites only. The resulting #926–#957 graph must remain acyclic. Downstream consumers,
cross-phase integrations and shared-fixture obligations remain visible in their Issues and the
roadmap, but they do not create reverse prerequisites for their foundations.

### Repository-wide quality audit

- [#974](https://github.com/hexafe/metroliza/issues/974) owns the repository-wide bug-sweep
  program and its honest complete-surface, not “no bugs,” completion standard.
- [#975](https://github.com/hexafe/metroliza/issues/975) establishes the exact-tree ownership
  ledger and finding protocol before audit waves [#976](https://github.com/hexafe/metroliza/issues/976),
  [#983](https://github.com/hexafe/metroliza/issues/983),
  [#979](https://github.com/hexafe/metroliza/issues/979),
  [#980](https://github.com/hexafe/metroliza/issues/980),
  [#978](https://github.com/hexafe/metroliza/issues/978),
  [#981](https://github.com/hexafe/metroliza/issues/981),
  [#977](https://github.com/hexafe/metroliza/issues/977),
  [#982](https://github.com/hexafe/metroliza/issues/982), and
  [#984](https://github.com/hexafe/metroliza/issues/984).
- [#985](https://github.com/hexafe/metroliza/issues/985) independently challenges test confidence
  and publishes the final residual-risk closeout.
- The durable artifacts and deterministic validator are indexed at
  [docs/quality/bug_sweep/README.md](../quality/bug_sweep/README.md).

### Project and engineering backlog

| Issue | Purpose |
|---:|---|
| [#899](https://github.com/hexafe/metroliza/issues/899) | Establish the project source of truth and issue-driven workflow. |
| [#900](https://github.com/hexafe/metroliza/issues/900) | Accepted the canonical development, frozen candidate, transition and production branch roles. |
| [#901](https://github.com/hexafe/metroliza/issues/901) | Close exact-build Windows, Google, notices/hashes and legal evidence. |
| [#902](https://github.com/hexafe/metroliza/issues/902) | Consolidate active roadmaps and archive superseded planning documents. |
| [#903](https://github.com/hexafe/metroliza/issues/903) | Decompose `ExportDataThread` one behavior-preserving seam at a time. |
| [#904](https://github.com/hexafe/metroliza/issues/904) | Split dashboard controls/options/specification into bounded modules. |
| [#905](https://github.com/hexafe/metroliza/issues/905) | Move behavior tests to canonical imports while retaining explicit shims. |
| [#906](https://github.com/hexafe/metroliza/issues/906) | Eliminate or renew reviewed security findings before expiry. |
| [#907](https://github.com/hexafe/metroliza/issues/907) | Move reusable plots to `hexafe-plotstats` only behind parity/rollback. |
| [#908](https://github.com/hexafe/metroliza/issues/908) | Promote, keep experimental or retire each Rust/native candidate. |
| [#911](https://github.com/hexafe/metroliza/issues/911) | Complete branch archaeology and evidence-based disposition. |
| [#912](https://github.com/hexafe/metroliza/issues/912) | Define one canonical end-to-end reference workflow. |
| [#913](https://github.com/hexafe/metroliza/issues/913) | Consolidate a reproducible Python/Rust environment. |
| [#914](https://github.com/hexafe/metroliza/issues/914) | Add reliable PR and release quality gates. |
| [#915](https://github.com/hexafe/metroliza/issues/915) | Define canonical measurement, analysis and result models. |
| [#916](https://github.com/hexafe/metroliza/issues/916) | Extract the first headless application-service vertical slice. |
| [#917](https://github.com/hexafe/metroliza/issues/917) | Consolidate result/report metadata and provenance. |
| [#918](https://github.com/hexafe/metroliza/issues/918) | Establish representative benchmarks and Python/Rust parity. |
| [#919](https://github.com/hexafe/metroliza/issues/919) | Define realtime replay, stream/window and detector contracts. |
| [#920](https://github.com/hexafe/metroliza/issues/920) | Define supported platforms, versioning and release process. |
| [#921](https://github.com/hexafe/metroliza/issues/921) | Configure labels, milestones, branch protection and repository defaults. |
| [#922](https://github.com/hexafe/metroliza/issues/922) | Map current codebase, data flow and supported workflows. |
| [#923](https://github.com/hexafe/metroliza/issues/923) | Apply the ChatGPT project source/chat policy. |
| [#924](https://github.com/hexafe/metroliza/issues/924) | Review, preserve and retire historical release branches safely. |
| [#965](https://github.com/hexafe/metroliza/issues/965) | Original AI orchestration adoption; current shared-policy direction is recorded in #1061 and integrated by #1063. Dependabot activation remains separate. |
| [#1061](https://github.com/hexafe/metroliza/issues/1061) | Current and future work adopts shared development-routing v1.1 / model map v1.0; repository integration remains in existing PR #1063. |

## Source-of-truth hierarchy

When sources disagree, use this order:

1. The accepted current GitHub Issue/PR defines an in-flight work item and reviewed change.
2. `docs/project/` defines current product scope, feature catalog, architecture intent, roadmap and
   delivery policy.
3. `docs/release_checks/` defines release status, evidence, blockers and promotion decisions.
4. `docs/user_manual/` defines current end-user behavior.
5. Code, tests, configuration, `README.md` and `CONTRIBUTING.md` define executable/build contracts.
6. `docs/archive/` and files marked historical/reference-only preserve context but do not assign
   new work.

A decision made only in chat, local notes, an unmerged branch or an unchecked roadmap bullet is not
a durable project decision. Record it in an Issue, pull request, ADR or active document.

## Repository and branch state

Current naming decision: 2026-11-13 under [#960](https://github.com/hexafe/metroliza/issues/960).
The long-lived roles are `main`, `dev`, `rc`; only genuinely active unmerged PR heads supplement them.
This changes names and governance/configuration, without promoting development product code.

- `dev` (formerly `develop`) is the normal Issue-driven development and integration base/PR target.
- `rc` supports freeze integration and historical redirects after the reviewed migration from
  `release/2026.09-rc1`. Immutable `vX.Y.Z-rc.N` tags identify candidates. Distribution still needs
  final artifact qualification and release-owner approval.
- `main` (renamed from `master`) remains the GitHub default and production/history anchor.
- Historical `rc2` hosted-blob links redirect to `rc`; do not recreate the retired name.
- `release/2026.06-rc2` was retired on 2026-11-04 (cycle closed without a release, #901);
  recovery tag `archive/2026.06-rc2/final` preserves its source.
- Accepted release fixes reconcile into `dev`; promotion to `main` remains separately gated.

The [branching strategy](../release_checks/branching_strategy.md) defines current roles and cleanup
controls. The [2026-08-22 transition decision](../release_checks/rc2_branch_transition_decision_2026-08-22.md)
and [release status](../release_checks/release_status.md) preserve original historical evidence.

## Delivery model

```text
product requirement / evidence
    -> tracking or implementation Issue
        -> short-lived branch from the documented current base
            -> focused pull request
                -> actual validation evidence
                    -> merge
                        -> issue close / roadmap and release update
```

### Working rules

- Start meaningful implementation from an Issue with testable acceptance criteria.
- Branch normal work from and target `dev`; use `rc` only for approved
  integration during a freeze.
- Use one primary Issue/outcome per pull request; split broad work before coding.
- Keep behavior changes separate from structural refactors.
- New implementation imports use `metroliza.*`; `modules.*` remains compatibility-only.
- Preserve local-first operation, SQLite atomicity, bounded processing, offline dashboards and
  deterministic fallbacks unless a separately approved product change says otherwise.
- Report exact commands, fixtures, environments, results and CI run/SHA. Never claim an unrun test.
- Never commit credentials, tokens, customer reports, production extracts, proprietary drawings or
  unsanitized fixtures.
- Close a feature only when code, acceptance criteria, docs, diagnostics, compatibility and release
  evidence are complete—not merely because code exists on a branch.

## Maintaining this control center

At least monthly and every release cycle:

1. compare #925, the feature catalog and roadmap with open/closed Issues;
2. verify branch/release snapshot values;
3. update maturity only from code/tests/release evidence;
4. archive completed/superseded planning records;
5. review blocked dependencies and limit parallel work;
6. verify expiring security exceptions and manual release blockers;
7. update `Last reviewed` in the review PR.
