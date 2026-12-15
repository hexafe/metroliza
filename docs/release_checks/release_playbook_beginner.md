# Release Playbook (Beginner)

This playbook explains the **full beginner-friendly release-candidate flow** from feature freeze to final release merge.

Authoritative source for branch naming rules: `docs/release_checks/branching_strategy.md`.

Use this together with:

- [`release_candidate_checklist.md`](./release_candidate_checklist.md)
- [`release_branching_playbook.md`](./release_branching_playbook.md)
- [`open_testing_runbook.md`](./open_testing_runbook.md)
- [`branching_strategy.md`](./branching_strategy.md)
- [Version identities and dates](../project/versioning_policy.md)

---

## 1) End-to-end example: feature freeze → final merge

Example target release: `v0.8.0`, prepared as `0.8.0-dev.N` and `0.8.0-rc.N` under the
[versioning policy](../project/versioning_policy.md).

1. **Feature freeze declared**
   - Product/Release Manager announces freeze date/time.
   - Engineering freezes the approved release scope on `dev`; later routine development stays
     out of the release branch.
   - Engineering Lead confirms the release scope (what is in, what is out).

2. **Prepare `rc` from approved `dev` scope**
   - Use `rc` for freeze integration through reviewed PRs and preserve its historical redirects.
     Immutable `vX.Y.Z-rc.N` tags identify candidates.
   - Only reviewed stabilization work belongs here. Follow the [candidate lifecycle](branching_strategy.md#candidate-lifecycle)
     to verify protections, obtain authorization and qualify the immutable `v0.8.0-rc.1` tag.

3. **Open testing readiness (before broad RC testing)**
   - Complete the checklist's
     [scope, ownership, and freeze](./release_candidate_checklist.md#1-scope-ownership-and-freeze)
     gate: name owners, freeze scope, classify every open defect, and record the branch, exact
     commit, build identity, and artifact IDs in a dated evidence file.
   - Run the exact-build
     [clean Python 3.11 local gate](./release_candidate_checklist.md#2-clean-python-311-local-gate)
     and
     [automatic GitHub CI gate](./release_candidate_checklist.md#3-automatic-github-ci-gate)
     before distributing the candidate broadly.

4. **Stabilize and test `0.8.0-rc.1`**
   - QA executes open testing and the checklist's
     [packaging](./release_candidate_checklist.md#4-packaging-and-clean-machine-gate),
     [Google conversion](./release_candidate_checklist.md#5-google-conversion-gate),
     [product/data-integrity](./release_candidate_checklist.md#6-product-and-data-integrity-smoke),
     and [security](./release_candidate_checklist.md#7-security-and-privacy-gate) gates.
   - Submit fixes from short-lived branches for reviewed integration on `rc`.
   - Every accepted RC fix is reconciled into `dev` through review.
   - Product/Release Manager tracks blocker status and go/no-go criteria.

5. **If issues are found, qualify the next `rc.N` identity**
   - For every change or rebuild, retire the previous iteration, assign a new authorized tag
     and repeat qualification. Preserve the earlier tag and receipts.

6. **Promotion decision and rollback readiness**
   - Complete the checklist's
     [promotion decision and rollback](./release_candidate_checklist.md#8-promotion-decision-and-rollback)
     gate: resolve all release blockers, record required sign-offs, verify the previous stable
     artifact, and name the rollback owner and procedure.

   - QA signs off that required tests/checklists passed.
   - Engineering confirms no open release blockers.
   - Product/Release Manager gives final release approval.

7. **Merge the approved source commit into `main`**
   - Verify the candidate tag resolves to the reviewed SHA before the approved merge.
   - Verify release notes/changelog updates are present.

8. **Tag the reviewed production commit and reconcile it**
   - Create annotated tag `v0.8.0` at the exact reviewed `main` merge commit.
   - Reconcile the production result into `dev` through a reviewed PR.

9. **Post-release communication**
   - Product/Release Manager announces release completion.
   - Engineering monitors hotfix channels.

---

## 2) Exact Git command snippets

> Select the approved target version and exact immutable tags; keep the `main`/`dev`/`rc` roles.
> Package/candidate counters are not dates; record the actual build date separately.

### A. Prepare freeze integration

```bash
# Prepare the approved dev scope on existing rc through a reviewed release PR.
git checkout rc
git pull --ff-only origin rc
```

### B. Prepare a short-lived stabilization fix

```bash
git checkout rc
git pull --ff-only origin rc
git checkout -b fix/<issue>-release-blocker
# ... edit files ...
git add -A
git commit -m "fix(rc): resolve blocker in export flow"
git push -u origin fix/<issue>-release-blocker
```

Open a reviewed PR from the fix branch to `rc`. After acceptance, reconcile the
fix into `dev` through a separate reviewed PR.

### C. Record a successor candidate (when needed)

After integrating reviewed fixes on `rc`, assign the next candidate identity and new
immutable `v0.8.0-rc.N` tag through the approved release decision, then repeat qualification.
Do not create another candidate branch or reuse the previous candidate evidence.

### D. Merge the approved source commit into `main`

```bash
git checkout main
git pull --ff-only origin main
git merge --no-ff "$APPROVED_SOURCE_SHA" -m "merge: finalize v0.8.0 from rc"
git push origin main
```

### E. Tag the reviewed production commit

```bash
git checkout main
git tag -a v0.8.0 -m "Release v0.8.0"
git push origin v0.8.0
```

Use the exact source SHA from the promotion decision. Reconcile the tagged production
result into `dev` through a reviewed PR, then close stabilization and retire temporary fix heads.

---

## 3) Keep this doc tutorial-only

For policy and gate details, use:

- Branch roles/naming/merge/tag policy: [`branching_strategy.md`](./branching_strategy.md)
- RC gates, required checks, and sign-off criteria: [`release_candidate_checklist.md`](./release_candidate_checklist.md)

This beginner playbook intentionally focuses on sequence and command flow.
