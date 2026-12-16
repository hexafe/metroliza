# Release branching playbook (solo maintainer)

This **tutorial-only** guide shows one practical way to combine multiple `feature/*` branches for a tagged release candidate (RC).

For canonical policy (branch naming, merge rules, and tagging rules), always follow:

- `docs/release_checks/branching_strategy.md`
- `docs/release_checks/release_candidate_checklist.md`
- [Version identities and dates](../project/versioning_policy.md)

## TL;DR flow

1. Integrate each planned change into `dev` through its reviewed `feature/*` or `fix/*` PR.
2. At the approved feature-freeze point, prepare the approved `dev` scope on existing `rc` through a reviewed release PR.
3. After freeze, use short-lived release-fix branches that target the active release branch and
   reconcile each accepted fix into `dev`.
4. Follow the [candidate lifecycle](branching_strategy.md#candidate-lifecycle) to authorize the immutable tag
   and build the EXE from that tag. Distribute only after the applicable gates.
5. Use a new candidate tag and repeat qualification after each fix or rebuild.
6. After validation and sign-off are complete, merge the approved release into `main` and tag
   the final release.

---

## Branch roles

- `feature/<name>`: one isolated feature/fix.
- `dev`: canonical integration line and source for the approved `rc` scope at feature freeze.
- `main`: stable line; updated only by completed releases/hotfixes.
- `rc`: reviewed integration during the freeze and historical redirect compatibility.
- `hotfix/<name>`: urgent production patch after a release.

## Important rule

Do **not** rename a feature branch into a release branch.

Instead:
- Keep feature branches short-lived.
- Merge approved feature branches into `dev` through reviewed PRs before feature freeze.
- Prepare the approved scope on existing `rc` from `dev` at the approved feature-freeze point.
- After freeze, target only approved release-fix branches at the release branch and reconcile each
  accepted fix into `dev`.
- Keep `main` untouched until release sign-off.

This keeps `main` maximally stable during the full RC cycle.

---

## How to combine multiple features into one RC

Assume you finished:
- `feature/csv-presets-improvement`
- `feature/google-export-warning-copy`
- `feature/export-speed-tuning`

### 1) Integrate the approved feature set into `dev`

Review and merge each approved feature PR into `dev`. Do not merge the feature branches
directly into the frozen release line. When the approved scope is integrated:

```bash
git checkout dev
git pull --ff-only origin dev
```

### 2) Prepare the candidate line at feature freeze

```bash
# Prepare the approved dev scope on existing rc through a reviewed release PR.
git checkout rc
git pull --ff-only origin rc
```

This branch is now the frozen release target; `main` stays stable and `dev` continues as the
normal integration line.

### 3) Freeze scope

On `rc`, allow only:
- bug fixes,
- release metadata/docs/checklist updates,
- packaging fixes.

No new features during RC.

### 4) Build and deploy RC

Use the packaging/checklist flow in `release_candidate_checklist.md`.

### 5) If internal testing finds issues

Create a short-lived fix branch from the current RC:

```bash
git checkout rc
git pull --ff-only origin rc
git checkout -b fix/<issue>-release-blocker
# apply fix
git commit -m "Fix: <issue>"
git push -u origin fix/<issue>-release-blocker
```

Open a reviewed PR targeting `rc`. After it is accepted, reconcile the fix into
`dev` through a separate reviewed PR, then deploy and repeat validation until stable.

### 6) Finalize release

```bash
git checkout main
git merge --no-ff "$APPROVED_SOURCE_SHA" # Only the exact source in the promotion decision
git tag -a v0.8.0 -m "Release v0.8.0"
```

Then reconcile the production result into `dev` through a reviewed PR. Close stabilization
and retire temporary branches through the cleanup gate. Retain the immutable evidence.

---

## If a new feature becomes ready during RC testing

Do not add it automatically to the current RC. Pick one of these:

- **Safe choice (recommended):** defer to next release branch.
- **If absolutely required for this release:** merge it into the active release branch and restart full RC validation from that point.

This protects stability by treating any late feature as a new release-scope decision.

---

## Suggested naming convention

- Freeze integration: `rc`
- Development package: `0.8.0-dev.N` (first adopted identity: `0.8.0-dev.1`)
- Candidate tag: `v0.8.0-rc.N`
- Accepted stable tag: `v0.8.0`

The [versioning policy](../project/versioning_policy.md) owns patch/feature progression and
separate actual build dates. Old calendar tags are immutable history.

---

## Release checklist linkage

Use this playbook as companion guidance together with:

- `docs/release_checks/release_candidate_checklist.md`
- `docs/google_conversion_smoke_runbook.md`
- `docs/release_checks/google_conversion_smoke.md`

These remain the operational source for validation evidence and sign-off.
