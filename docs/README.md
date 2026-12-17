# Documentation Index

This directory contains current project, operations and end-user documentation, along with historical records.

## Project control

Start here for current product scope, architecture, planning, and development process:

- [`../AGENTS.md`](../AGENTS.md) — concise repository instructions and AI-orchestration entry point.
- `project/README.md` — canonical Metroliza project control center and source-of-truth hierarchy.
- `project/product_specification.md` — product personas, workflows, functional/non-functional requirements, boundaries, and release-quality target.
- `project/feature_catalog.md` — capability maturity, roadmap phase, dependencies, completion rules, and tracking Issues.
- `project/architecture.md` — canonical package ownership, data flows, compatibility/native policies, and active architecture risks.
- [Current implementation map](project/current_state.md) — source branches, Reports execution, native boundaries and characterization coverage.
- [`project/roadmap.md`](project/roadmap.md) — single current planning overview backed by open GitHub Issues.
- `project/development_workflow.md` — issue-first workflow, active development/release branch rules, validation tiers, and definitions of ready/done.
- [`project/legacy_surfaces.md`](project/legacy_surfaces.md) — proposed Group Comparison and BOM Manager decisions, dependencies and recovery gates (#956).
- [`project/versioning_policy.md`](project/versioning_policy.md) — accepted semantic development/RC/stable versions, actual build dates, immutable packages and the two additional 1.0 product targets (#1228/#920).
- [Licensing and activation](project/licensing_policy.md) — current startup behavior and proposed distribution decision (#957).
- `project/chatgpt_workspace.md` — recommended ChatGPT project sources, control chats, Issue-specific chat workflow, and privacy rules.
- [`engineering/codex-model-routing.md`](engineering/codex-model-routing.md) — universal coordinator/worker routing, exact-head evidence, review feedback, merge authority, and Metroliza adaptation.
- [`engineering/chatgpt-project-instructions.md`](engineering/chatgpt-project-instructions.md) — concise project-instruction mirror for ChatGPT/Codex orchestration and current branch lifecycle guidance.
- [`engineering/model-routing-research-2026-09-23.md`](engineering/model-routing-research-2026-09-23.md) — GPT-6 routing research/evidence supporting the current orchestration playbook.
- [`engineering/codex-task-packet-template.md`](engineering/codex-task-packet-template.md) — reusable pre-dispatch and post-execution packet with MUST/SHOULD/DEFERRED scope.
- [`engineering/pr-routing-report-template.md`](engineering/pr-routing-report-template.md) — PR-ready routing, MUST-to-evidence, validation, review, and remote-operation report.
- [`engineering/supervised-diagnostics-v1.md`](engineering/supervised-diagnostics-v1.md) — supervised process/store contracts, bounds, rollback and source/package qualification boundaries.
- [Recipe delivery #1232](engineering/recipe-delivery-1232.md) — scope, ownership and final validation gates for local recipe flows.
- [Recipe review disposition](engineering/recipe-review-1232.md) — required corrections and bounded remaining observations.
- [Recipes](user_manual/recipes.md) — quick flows, private configurations and execution decisions.
- `project/branch_audit.md` — durable branch archaeology and cleanup-closeout record with historical recovery evidence, executed Gates 1–4, the observed pre-Gate-5 state, and the final branch target.
- `project/branch_cleanup_execution.md` — branch-cleanup closeout and final-state contract with the Gate 5 handoff; #960 remains the authoritative exact-ref execution ledger.

- [Repository-wide bug sweep](quality/bug_sweep/README.md) — canonical #974/#975–#985 control plane, machine-readable ownership ledger, finding protocol, and residual-risk closeout.

## Active docs

- `user_manual/README.md` — canonical hub for active end-user manuals.
- [`user_manual/keyboard_shortcuts.md`](user_manual/keyboard_shortcuts.md) — current keyboard commands, focus scopes, and availability rules.
- `user_manual/main_window.md` — end-user guide to the main launcher window and workflow order.
- `user_manual/parsing.md` — end-user guide to importing reports into a database file.
- `user_manual/modify_database.md` — end-user guide to editing stored REFERENCE / SAMPLE NUMBER / HEADER values.
- `user_manual/export_overview.md` — main end-user guide to the Export dialog.
- [`user_manual/output_choices.md`](user_manual/output_choices.md) — HTML/workbook choices, output paths, and the generation summary.
- `user_manual/export_filtering.md` — focused end-user guide to Export filtering.
- `user_manual/export_grouping.md` — focused end-user guide to Export grouping.
- `user_manual/csv_summary.md` — end-user guide to the CSV Summary workflow.
- [`user_manual/csv_grouping_controls.md`](user_manual/csv_grouping_controls.md) — CSV grouping columns, selected members, and bounded previews.
- `user_manual/industrial_data.md` — end-user guide to the Industrial Data/Oznak cache-first workflow.
- `user_manual/realtime_industrial_monitoring.md` — operator guide to realtime industrial monitoring concepts, setup, event review, and false-positive handling.
- `user_manual/dashboard_visuals.md` — end-user guide to dashboard visual recipes and customization.
- `user_manual/parser_profiles.md` — end-user guide to Parser Profiles and LLM handoff folders.
- `user_manual/characteristic_name_matching.md` — end-user guide to Characteristic Name Matching.
- `user_manual/help_startup_and_license.md` — short support/reference page for startup, license, About, and Release notes.
- [`user_manual/diagnostic_incidents.md`](user_manual/diagnostic_incidents.md) — local incident preview, selected export and incomplete-history interpretation.
- `user_manual/group_analysis/README.md` — index for the exported Group Analysis worksheet manual.
- `user_manual/group_analysis/user_manual.md` — plain-English end-user guide for interpreting the exported Group Analysis worksheet.
- `user_manual/group_analysis/user_manual.pdf` — optional printable companion version.
- `documentation_policy.md` — policy for permanent vs temporary docs, archival, and ownership.
- `realtime_industrial_validation.md` — deterministic fixture matrix for realtime industrial detector validation.
- [Realtime monitoring MVP deployment decision](engineering/realtime_deployment_adr.md) — local worker boundary, replay policy and synthetic alert-cost comparison.
- [Measurement and analysis model proposal](engineering/measurement_model_adr.md) — canonical boundary selection, validation states and migration seams for #915.
- `perf_realtime_detectors.md` — local throughput benchmark guide for deterministic realtime industrial detectors.
- `perf_csv_pipeline_1028.md` — bounded CSV analytics/export measurement protocol, optimization evidence, and remaining proof limits for Issue #1028.
- [`engineering/performance_envelope.md`](engineering/performance_envelope.md) — reference workloads, resource limits, measurement format and baseline evidence for #952.
- [`engineering/performance-boost-step2.md`](engineering/performance-boost-step2.md) — Performance Boost STEP2 audit (Polish, PO report): measured losses, loading-indicator gaps, first-run splash audit and PoC, batching/concurrency map, ranking and PR plan.
- [`engineering/performance-boost-step2-flows.md`](engineering/performance-boost-step2-flows.md) — STEP2 module/window/flow matrix with coverage status and evidence.
- `google_conversion_smoke_runbook.md` — local Google Sheets conversion smoke guidance.
- `native_build_distribution.md` — native build/distribution workflow and packaging references.
- `../THIRD_PARTY_NOTICES.md` — third-party license and notice inventory for packaged distributions.
- `parser_plugins/README.md` — active hub for declarative parser profiles, self-contained LLM handoff packages, package integrity checks, repair prompts, validation, installation, and rollout docs.
- `parser_plugins/parser_plugin_specification.md` — exact contract for declarative Metroliza parser profiles, generated handoff packages, V2 parser output, runtime discovery, and advanced generated parser plugins.
- `parser_plugins/non_technical_workflow.md` — non-technical step-by-step workflow for adding a new supplier report parser.

## Roadmap inventory

The [project roadmap](project/roadmap.md) links current work to open GitHub Issues. The records
below stay at their existing paths to preserve citations. Dates, checklists and outstanding work in
those records describe their original checkpoints, including branch and handoff instructions. Current
Issues can cite these records for design, safety, rollback and promotion criteria. Follow the linked
Issues for current scope and approval.

| Roadmap | Status | Notes |
|---|---|---|
| [`roadmaps/post_reorganization_next_implementation_plan.md`](roadmaps/post_reorganization_next_implementation_plan.md) | Historical planning reference | May 2026 workstreams after package reorganization. Follow the project roadmap for current work. |
| [`roadmaps/full_module_audit_2026_06.md`](roadmaps/full_module_audit_2026_06.md) | Historical audit reference | June 2026 findings and deferrals. Review the [260609](release_checks/full_module_audit_2026-06-08.md) and [260711](release_checks/rc2_audit_pass2_release_check_2026-07-11.md) release checks before proposing follow-ups through [#974](https://github.com/hexafe/metroliza/issues/974). |
| [`roadmaps/OZNAK_PRODUCTION_ANALYTICS_IMPLEMENTATION_PLAN.md`](roadmaps/OZNAK_PRODUCTION_ANALYTICS_IMPLEMENTATION_PLAN.md) | Design reference | Production and tabular analytics design. Current scope is in [#939](https://github.com/hexafe/metroliza/issues/939) and [#940](https://github.com/hexafe/metroliza/issues/940). |
| [`roadmaps/realtime_industrial_monitoring_plan.md`](roadmaps/realtime_industrial_monitoring_plan.md) | Historical rollout reference | Source safety, replay, operator workflow and rollback. Follow [#941](https://github.com/hexafe/metroliza/issues/941). |
| [`roadmaps/sqlite_realtime_event_stream.md`](roadmaps/sqlite_realtime_event_stream.md) | Implemented design reference | Local SQLite event log, replay and consumer offsets. |
| [`roadmaps/OCR_BENCHMARKING_MASTER.md`](roadmaps/OCR_BENCHMARKING_MASTER.md) | Historical benchmarking handoff | OCR benchmark, acceleration and privacy evidence. Follow [#918](https://github.com/hexafe/metroliza/issues/918) and the applicable parser/OCR Issue. |
| [`roadmaps/static_population_layer_dashboard_plan.md`](roadmaps/static_population_layer_dashboard_plan.md) | Completed record | Static large-group layer optimization closeout and shared dashboard renderer parity. |
| [`roadmaps/PLOTSTATS_CENTRALIZATION_IMPLEMENTATION_PLAN.md`](roadmaps/PLOTSTATS_CENTRALIZATION_IMPLEMENTATION_PLAN.md) | Design reference | Plotstats boundary proposal. Follow [#907](https://github.com/hexafe/metroliza/issues/907). |
| [`roadmaps/exporter_audit_2026_03.md`](roadmaps/exporter_audit_2026_03.md) | Historical audit reference | Exporter Phase B after RC2 seam closeout. Follow [#903](https://github.com/hexafe/metroliza/issues/903). |
| [`roadmaps/rust_acceleration_scope.md`](roadmaps/rust_acceleration_scope.md) | Decision record | Native promotion gates and candidate scope. Follow [#908](https://github.com/hexafe/metroliza/issues/908). |
| [`roadmaps/directory_reorganization_long_term.md`](roadmaps/directory_reorganization_long_term.md) | Completed record | Canonical `src/metroliza/` layout, compatibility shims, packaging guardrails and validation. |
| [`roadmaps/2026_03_rc2_stabilization_execution.md`](roadmaps/2026_03_rc2_stabilization_execution.md) | Completed record | March 2026 RC2 parity-first export stabilization closeout. |
| [`roadmaps/UI_UX_RELEASE_FIX_PLAN.md`](roadmaps/UI_UX_RELEASE_FIX_PLAN.md) | Completed record | May 2026 UI/UX release-fix closeout. |
| [`roadmaps/UI_UX_REVAMP_SUMMARY_PLAN.md`](roadmaps/UI_UX_REVAMP_SUMMARY_PLAN.md) | Historical design reference | May 2026 UI/UX revamp design and polish proposals. |
| [`roadmaps/TESTS_CLEANUP_PLAN.md`](roadmaps/TESTS_CLEANUP_PLAN.md) | Completed record | April 2026 test-cleanup closeout and cautions. |
| [`roadmaps/METROLIZA_AUDIT_NEXT_SESSION.md`](roadmaps/METROLIZA_AUDIT_NEXT_SESSION.md) | Historical handoff | April 2026 module audit handoff. |
| [`roadmaps/OCR_TEST_CLEANUP_NEXT_SESSION_README.md`](roadmaps/OCR_TEST_CLEANUP_NEXT_SESSION_README.md) | Historical handoff | OCR/test-cleanup handoff after the 2026-04-28 pass. |
| [`roadmaps/OZNAK_METROLIZA_INTEGRATION_AUDIT_PLAN.md`](roadmaps/OZNAK_METROLIZA_INTEGRATION_AUDIT_PLAN.md) | Historical implementation record | Completed work on the Oznak integration branch. |

## Active end-user manual area

Use `docs/user_manual/` as the canonical home for active end-user guides.

The legacy `docs/group_analysis/user_manual.md` path is retained only as a redirect stub. The active Group Analysis worksheet manual now lives under `docs/user_manual/group_analysis/`, and historical design notes live under `docs/archive/2026/feature-group-analysis/`.

## Historical and superseded planning context

The [2026 archive index](archive/2026/README.md) lists retired plans and checklists, including the
original implementation tracker, cleanup plan and Google Sheets migration plan.

- `archive/2026/feature-group-analysis/` — historical Group Analysis implementation-cycle workspace archived after feature completion.
- `archive/2026/feature-group-comparison-xlsx/` — historical pre-consolidation Group Comparison XLSX planning workspace.
- `archive/2026/feature-groupstats-integration/` — historical standalone `hexafe-groupstats` extraction/integration notes after package adoption.
- `archive/2026/feature-nuitka-parser-audit/` — archived packaged-parser audit workspace after packaging/CI hardening landed.
- `archive/2026/feature-parser-plugin-factory/` — archived intermediate quickstart/status docs superseded by the active parser plugin documentation set.
- `archive/2026/feature-report-metadata-redesign/` — archived report metadata redesign audit/handoff after implementation landed.
- `archive/2026/test-ci-audit/` — archived RC1 test/CI audit and execution trackers.
- `archive/2026/module_naming_migration.md` — archived module naming migration closeout; active naming rules live in `CONTRIBUTING.md`.
- `archive/2026/native_plot_matplotlib_parity_2026_03.md` — archived native chart parity audit/execution plan after rollout-ready closeout.
- `archive/2026/parser_audit_2026_03.md` — archived parser performance/plugin audit after implementation closeout.
- `archive/2026/performance_boost_audit_2026_03.md` — archived performance audit/implementation plan after the measured fixes landed.

## Module boundary notes (export/grouping dialogs)

- `src/metroliza/exporting/export_data_thread.py` is the orchestration entry point. Pure computations are kept in helper modules:
  - `src/metroliza/charts/export_chart_payload_helpers.py` for chart payload/table shaping.
  - `src/metroliza/exporting/export_workbook_planning_helpers.py` for workbook/table layout sizing heuristics.
  - `src/metroliza/exporting/export_row_aggregation_utils.py` for row/group aggregation computations.
- CSV/Excel Summary is routed through `src/metroliza/ui/industrial_analytics_dialog.py` and the shared tabular analytics workflow; its request contract lives in `src/metroliza/industrial/contracts.py`, while large-dashboard interactivity normalization lives in `src/metroliza/shared/dashboard_interactivity.py`.
- `src/metroliza/ui/data_grouping.py` keeps widget/event orchestration and delegates data/query mutations to `src/metroliza/tabular/data_grouping_service.py`.
- Grouping dialog colors use shared semantic tokens from `src/metroliza/ui/ui_theme_tokens.py` so dialogs stay visually consistent across light/dark themes.
- Group Analysis statistical computation is bridged through `src/metroliza/analytics/hexafe_groupstats_adapter.py`; workbook, dashboard, export orchestration, and UI remain Metroliza-owned.

### Active release-check docs (`docs/release_checks/`)

Canonical release operations docs (release gate/source-of-truth set):

- [`release_checks/release_status.md`](release_checks/release_status.md) — canonical current release status and evidence links.
- `release_checks/release_candidate_checklist.md` — primary RC gate checklist and required sign-offs.
- `release_checks/open_testing_runbook.md` — open-testing execution runbook and evidence expectations.
- `release_checks/branching_strategy.md` — authoritative branch naming/rules used during release work.
- `release_checks/google_conversion_smoke.md` — required release smoke evidence log for Google conversion checks.
- `release_checks/cmm_parser_perf_guardrail.md` — CMM parser performance guardrail policy, variance expectations, and CI-failure triage steps.
- `release_checks/realtime_industrial_rollout_checklist.md` — historical 2026.06 RC1 realtime industrial tester rollout evidence for replay, bounded reads, source lag, threshold review, and rollback. Current RC qualification is in `release_checks/release_status.md`.
- `release_checks/realtime_monitor_ui_ux_audit_2026-06-15.md` — build `260615` realtime monitor UI/UX audit, implemented workflow guardrails, About cleanup, and deferred dashboard-mode follow-up.
- `release_checks/realtime_industrial_optimization_check_2026-06-16.md` — build `260616` Industrial Data fetch, realtime dashboard, and interactive dashboard point-marking release-check note.
- `release_checks/realtime_industrial_performance_check_2026-06-17.md` — build `260617` Industrial Data SQLite handoff, cached workbook export, realtime polling, and Oznak fallback release-check note.
- `release_checks/ui_overlap_layout_audit_2026-06-19.md` — build `260619` UI overlap/layout audit covering PyQt geometry, dashboard CSS containment, chart legend geometry, and workbook image slots.
- `release_checks/rc2_pandas_free_sqlite_performance_2026-06-23.md` — build `260623` RC2 pandas-free SQLite performance evidence for CSV Summary, export, parser/report, and industrial analytics table paths.

Historical RC/rc2 evidence:

- [`release_checks/rc2_branch_transition_decision_2026-08-22.md`](release_checks/rc2_branch_transition_decision_2026-08-22.md) — historical branch decision, automatic validation and the `master` no-go at that checkpoint. The [Product Owner's #901 decision](https://github.com/hexafe/metroliza/issues/901#issuecomment-6640162330) closed the June RC2 cycle without a release.
- [`release_checks/rc2_audit_pass2_release_check_2026-07-11.md`](release_checks/rc2_audit_pass2_release_check_2026-07-11.md) — build `260711` audit fixes, local CI-parity validation and manual gates outstanding at that checkpoint.
- [`release_checks/rc2_full_repo_hardening_2026-07-09.md`](release_checks/rc2_full_repo_hardening_2026-07-09.md) — build `260709` first-pass audit implementation and local validation.
- `release_checks/rc2_release_audit_2026-05-17.md` — historical RC2 release audit evidence and blocker summary.
- `release_checks/rc2_performance_optimization_check_2026-05-20.md` — CSV Summary/grouping/dashboard performance optimization evidence and remaining bottlenecks.
- `release_checks/full_module_audit_2026-06-08.md` — build `260609` full-module audit hardening release-check evidence.
- `release_checks/rc5_dashboard_industrial_cache_check_2026-06-09.md` — build `260609` RC5 dashboard large-group, dashboard visuals, and Industrial Data cache release-check evidence.
- `release_checks/rc5_industrial_data_csv_summary_followup_2026-06-10.md` — build `260609` Industrial Data fetch-to-cache and CSV Summary follow-up evidence.
- `release_checks/realtime_industrial_rollout_checklist.md` — realtime industrial monitoring rollout gate for replay, bounded reads, source lag, threshold review, and rollback.
- `release_checks/rc5_parser_ux_release_closeout_2026-06-11.md` — build `260611` RC5 parser handoff, Industrial Data cache-first UX, coverage, and release-gate closeout evidence.
- `release_checks/rc5_rc_audit_evidence_2026-06-12.md` — build `260612` June 12 RC audit implementation evidence, local validation results, pushed-CI follow-up, and remaining manual release blockers.

Supplemental tutorial/playbook docs (how-to guidance that supports, but does not override, canonical docs):

- `release_checks/release_branching_playbook.md` — practical branch workflow examples.
- `release_checks/release_playbook_beginner.md` — beginner-friendly end-to-end RC walkthrough.

## Archive

Retired planning/temporary docs are under `archive/`.

- Archive entry point: `archive/README.md`
- Year buckets: `archive/YYYY/`

## RC1 integration and repository cleanup

- [Current release status](release_checks/release_status.md)
- [Historical step1 package](engineering/repo-cleanup-step1.md) and [manifest](engineering/repo-cleanup-manifest.json)
- [Independent admission review](engineering/repo-cleanup-admission-20261027.md)
- [External recovery receipts](engineering/repo-cleanup-external-recovery.json)
- [Historical test build261021 provenance](archive/2026/build-261021-provenance/README.md)
- [Accepted candidate build 261029 archive](archive/2026/build-261029-provenance/README.md) and [tester EXE acceptance packet](release_checks/rc1_261029_exe_acceptance_2026-10-30.md)
- [Candidate build 261031 archive](archive/2026/build-261031-provenance/README.md) and [tester ZIP acceptance packet](release_checks/rc1_261031_zip_acceptance_2026-10-31.md)
- [RC1 integration and cleanup ledger #1153](https://github.com/hexafe/metroliza/issues/1153)
