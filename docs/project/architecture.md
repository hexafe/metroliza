# Metroliza Architecture

Status: Active  
Owner: Architecture maintainer  
Last reviewed: 2026-08-23

## 1. Architectural intent

Metroliza is a local-first modular desktop application with PyQt orchestration, SQLite-backed data
ownership, offline analysis/reporting, optional external integrations, and optional Rust/native
acceleration. The architecture must prioritize data integrity and controlled failure over maximal
abstraction or premature distribution.

The canonical application package is `src/metroliza/`. The root `modules/` tree is an intentional
compatibility layer and is not a second implementation area.

## 2. System context

```text
Measurement reports / ZIP / CSV / Excel
                  |
                  v
       Preflight + parser resolver
                  |
      built-in / profile / plugin parser
                  |
                  v
       normalized report contracts
                  |
                  v
        SQLite report repository
                  |
       +----------+-----------+
       |                      |
       v                      v
 Filter/group/query      Metadata editing
       |
       v
 Analytics + chart specifications
       |
       +----------+----------------+
       |                           |
       v                           v
 Excel/workbook export       Offline HTML dashboard
       |
       v
 Optional Google conversion with local fallback

Approved production sources / CSV / Excel
                  |
                  v
       bounded fetch or local row store
                  |
                  v
        industrial/tabular cache
                  |
       +----------+-----------+
       |                      |
       v                      v
 shared analytics       realtime event stream
                               |
                               v
                    deterministic detectors
                               |
                               v
                    operator dashboard/replay
```

## 3. Package map and ownership

| Package | Primary ownership | Must not become |
|---|---|---|
| `metroliza.app` | startup, version metadata, application lifecycle, feature warmup | a feature/business-logic dumping ground |
| `metroliza.ui` | PyQt widgets, presentation, user interaction, window/task coordination | owner of SQL, persistence rules, or statistical algorithms |
| `metroliza.parsing` | preflight, parser contracts, resolver/registry, parser profiles/plugins, parse orchestration | owner of UI state or export formatting |
| `metroliza.cmm` | CMM-specific parsing and domain helpers where separated from generic parsing | a generic persistence or UI package |
| `metroliza.reports` | report schema, repositories, transactions, query scopes, report services | direct dependency on PyQt widgets |
| `metroliza.storage` | reusable local storage/lifecycle primitives | a duplicate report/industrial domain layer |
| `metroliza.recipes` | immutable local flow plans, private bindings, revision-safe storage and single-owner execution through explicit ports | a statistical engine, arbitrary scripts/SQL or a second source-data store |
| `metroliza.tabular` | normalized CSV/Excel row store, filtering, grouping, tabular analysis services | a UI-specific workflow implementation |
| `metroliza.industrial` | source configuration, cache, production analytics, realtime stream, anomaly domain | a direct report-UI dependency or unbounded live-query client |
| `metroliza.analytics` | statistical adapters and reusable analytical contracts | exporter/UI orchestration |
| `metroliza.charts` | chart specs, rendering adapters, dashboard shell/controls, visual options | workbook lifecycle, report persistence, or source credentials |
| `metroliza.exporting` | export request/outcome contracts, staged execution, workbook/Google orchestration | parser registry or UI widget ownership |
| `metroliza.integrations` | external-integration hygiene and narrow adapters | a place for core local behavior |
| `metroliza.native` | versioned Rust crates and build metadata | the only available implementation of a required workflow |
| `metroliza.native_bridges` | Python/native selection, parity, fallback, and diagnostics | unguarded imports that break source/frozen startup |
| `metroliza.shared` | genuinely cross-cutting small contracts/utilities | a catch-all package that recreates cycles |
| `metroliza.resources` | packaged data/assets/model-resource location | runtime business logic |
| `metroliza.workers` | narrow background-worker infrastructure | domain logic hidden inside generic threads |
| `modules` | compatibility aliases and legacy public import paths | new implementation code |

Package-owned request contracts live with their workflows: parsing, exporting, industrial, and
tabular. Shared compatibility facades may re-export contracts but must not become the canonical
owner.

`metroliza.app.workspace_file.prepare_workspace` returns a `PreparedWorkspace`. Its
`state` retains the saved references and settings. Use `locations` for verified input paths.
Each diagnostic gives the field, input name, code, next action and whether relinking is
required. `missing`, `unavailable`, `unstable`, `wrong_kind`, `changed` and foreign
inputs have no usable path until resolved. A matching local
absolute path carries a machine-specific notice. Preparation and relinking check content
even for legacy files whose original inode still exists. Three-value unpacking still
returns the saved state, unresolved field names and database binding.

Use `prepared.relink(replacements)` to verify chosen paths. A user can also confirm
specific `changed` inputs at their saved paths with
`prepared.relink(replacements, accept_changed_inputs=("database",))`. The selection
reuses the verified hashes and rechecks file revisions, folder membership and the SQLite WAL.
Only a successful save clears the pending identity change, even if the paths stayed the same.
Versions 1 and 2 compare both historical native folder orders from one set of content hashes.
Version 3 and later use only slash-separated relative-name order.
The lower-level `verify_workspace_relinks` validates all replacement
locations against the saved fingerprints. The selection uses the `source` and `database`
keys. Every saved location needs an absolute local path. For an unsaved location, omit the
key or use `None`. Invalid keys and paths raise `ValueError` before fingerprinting. The
result is a new mapping with both keys, holding each verified path or `None`.

Callers can read and fingerprint workspaces without Qt. The desktop uses its local-file
worker and applies verified locations while its workspace context still matches. When
preparation or relinking returns a database binding, call `binding.require(database_path)`
immediately before use. Use the saved local database path after preparation or the
verified database path after relinking. The source fingerprint describes the state
at verification time.

`metroliza.app.workspace_session.WorkspaceSession.from_prepared` rejects unresolved
inputs. Changes to `WorkspaceConfiguration`, including relinks, are measured against the
last saved configuration. `save` accepts a new filename for Save As. Only successful
publication advances the saved configuration, so edits made during a save remain dirty.
`save_recovery` writes a separate new file on explicit request. Both operations use
the shared atomic publisher. The destination lock also covers staging and removal of
older workspace temporaries for that destination. The shell delegates this comparison and records successfully
opened or saved files through `metroliza.app.recent_locations.RecentLocations`.
Recent workspaces use the same preparation and relinking path as the file picker.

Version 5 records the whole-database axis selection or NOK filter with optional local
export settings. `workspace_filter_query` rebuilds the query from the validated filter.
Use the grouping preset to preview fresh assignments against that selection before
running Group Analysis. The canonical headless journey in
[`test_workspace_lifecycle.py`](../../tests/test_workspace_lifecycle.py) compares the saved
configuration, analysis payload, diagnostics and export rows in fresh processes.

## 4. Core runtime flows

### 4.1 Startup and window lifecycle

1. `metroliza.py`/application startup establishes the source path, runtime configuration, license
   mode, optional splash, and main application lifecycle.
2. `metroliza.app` owns version/startup policy and feature warmup.
3. `metroliza.ui` creates the main window and delegates long-running work to bounded tasks/workers.
4. Window/task coordinators prevent duplicate workflows, unsafe closes, or cleanup before workers
   stop.
5. Startup smoke modes must remain non-interactive and packaging-safe.

### Window context and task presentation

The shell displays the last database switch separately from operational warnings.
`WindowCoordinator` reports the actual close result and treats an explicit false
update as a refusal. A KEEP response leaves the existing store in use when
Reports has no database selected. The coordinator compares each open window’s
last delivered snapshot with the latest selection after a nested picker closes.
A newly opened window receives its own current snapshot. The summary describes
that switch only. Read the live owner for a later selection, including an independent
CSV Summary sheet or temporary cache. A switch never grants permission to discard
a draft or save temporary data.

The migrated final operations are Reports import, Export and CSV Summary analysis
(including industrial cache analysis). Each submitted Qt worker has a fresh
`UiTaskController`. Only its active progress signals reach the progress widgets.
`finish_workflow` adapts domain evidence to one immutable `UiOutcome` for the
completion message and retained result. Local input paths stay in the window.
Use only outputs confirmed by the domain result. A stop request alone cannot
prove cancellation. While Stop is pending, continue forwarding progress with
a stopping indicator. After publication and cleanup, the export worker checks
for cancellation once more before signalling completion. Both paths use the
worker’s surviving artifact evidence, including a local conversion fallback.
Missing completion evidence must not imply success.
Worker lifetimes, database admission, import resume plans and native joins remain
with the domain owner. Review, source loading, polling and sync retain their
separate worker lifetimes.

For manual acceptance on Windows, open two synthetic databases and an Excel file
with two sheets. Switch databases with Export, Modify Database, CSV Summary,
Industrial Data and Realtime Monitor open. Exercise both answers to a draft
discard prompt, a blocked temporary session and a successful rebind. Check the
last-switch message, visible paths, keyboard focus, F1 and accessible names at
compact and normal sizes. Cancel then retry an export and an analysis. Verify one
completion per run, actual output links, the original sheet and a clean exit.
Repeat ordinary startup, headless smoke and reopening with a newer settings schema.

### 4.2 Report ingestion

1. UI builds a validated parse request.
2. Preflight enumerates files, applies archive/path/size safety limits, and produces user-visible
   readiness or rejection information.
3. The parser resolver takes an immutable registry snapshot, performs bounded/shared inspection,
   and returns one exact parser decision or a clear no-match/ambiguous result.
4. The selected parser produces a versioned normalized result.
5. A report repository persists report identity, metadata, candidates, warnings, measurements, and
   duplicate/provenance data in one logical transaction.
6. UI consumes a structured outcome; it does not infer success from partial counters or log text.

The Reports review worker adapts Qt signals and cooperative cancellation to
`ParsePreflightService.scan_source(request=ParseRequest(...))`. The same in-process call can
review sources without importing Qt and returns `ParsePreflightResult` with file-level status,
reason codes and partial results on cancellation. Recipes use the same scanner through their
existing review port. Review approves an `ImportPlan`, which `ParseReportsThread` uses to
execute the import. The scan queries the destination database in read-only mode.
Desktop and recipe review use the live parser registry. A refresh can import configured
Python plugins and acquire a lock in the profile store. The source-only CLI in
[#942](https://github.com/hexafe/metroliza/issues/942) uses the same scanner and resolver
with a built-in registry snapshot, in one process and without a destination database.

`metroliza.parsing.report_batch.parse_new_reports` executes the selected batch without
importing Qt. It takes the parser factory and repository write callback from its caller.
The batch reports progress as the processed and total file counts, cooperates with the
caller's cancellation callback, and returns a `ParseBatchResult`. The counters distinguish
imported, duplicate, skipped, changed, failed and cancelled files. `ParseReportsThread`
owns review-plan and destination checks, transaction checkpoints, signals, and rendering
the outcome for Desktop. It calls the same batch function. The synthetic CMM fixture
exercises parsing and SQLite persistence in serial and two-stage threaded execution,
with Qt imports blocked.

The [local job adapter](../user_manual/local_jobs.md) is the `job` subcommand of
`metroliza.app.cli`. Polls execute once. Inspection reads snapshots without
creating state. Initialization publishes the queue and controls together.
Short sharing violations during checkpoint reads and replacement receive bounded
retries. A short control lock allows pause and cancellation during a job.
The runner then holds separate per-output and per-store locks in that order.
It checkpoints the discovered queue before processing and marks an item in
progress before calling the shared batch with built-in CMM, light metadata
and preserve-existing policy. Recovery consults committed Reports fingerprints,
including when a queued source is no longer available. Artifact publication is
create-only. The runner saves the final manifest in the checkpoint before
publishing it and clears the active run only afterwards. A replay can therefore
reuse byte-identical complete output. Dismissal records a terminal item and
its removal together, independently of discovery and queue capacity.
The job and `analyze-reports-db` share `analyze_reports_database` and the
single-report fingerprint preset. Only the job adapter supplies a typed selection
under the store lock for WAL-aware reads. File-based requests still require a
closed snapshot. Optional #949 receipts link to mandatory job manifests.
See [synthetic recovery and control tests](../../tests/test_local_jobs.py) and
[queue, locking and analysis parity tests](../../tests/test_local_job_review.py).

### 4.3 Report query, filtering, and grouping

1. UI collects user choices and constructs typed filter/group contracts.
2. Report/tabular services validate field names, values, ranges, and membership semantics.
3. SQLite query scopes use fixed shapes, quoted identifiers, and bound values.
4. Group assignments remain isolated analysis state unless explicitly saved by a product feature.
5. Large selections are counted/streamed before broad materialization when possible.

The Reports analysis CLI and the desktop Industrial Data batch summary use the Qt-free
`metroliza.shared.batch_outcomes` classifier. Each workflow maps its item results to
succeeded, partial, failed, interrupted, or not run. Interruption takes precedence.
A batch succeeds when every item succeeds, is partial when it has usable results and
any item is incomplete, and fails when it has no usable results. The CLI maps these
outcomes to its existing statuses and exit codes.

### 4.4 Export

1. UI builds `ExportRequest` and nested package-owned contracts.
2. `ExportDataThread` remains the Qt orchestration entry point.
3. Query, aggregation, summary composition, chart payload, workbook writing, dashboard generation,
   Google conversion, logging, and outcome shaping are delegated through explicit seams.
4. Artifacts are written to staging/private locations, validated, and atomically published where
   supported.
5. Cancellation and cleanup are stage-aware.
6. The final `ExportOutcome` reports usable artifacts, warnings, fallback state, cancellation, or
   failure.

`ExportDataThread` passes its filtered snapshot rows to
[`report_group_analysis`](../../src/metroliza/exporting/report_group_analysis.py).
The Qt-free service matches report grouping assignments and computes the Group Analysis
payload and scope warnings. The desktop worker owns source verification, progress signals,
worksheet and dashboard rendering, and artifact publication. A headless regression uses the
same analysis service after parsing and persisting the synthetic #912 Reports fixture.
The worker forwards analysis warnings and skips in `group_analysis_diagnostics` with stable codes,
user-facing messages, and optional domain context, while `group_analysis_warnings` supplies the existing display text.
The export dialog's Show Details pane displays the allowlisted analysis codes. Exceptions from
`run_report_group_analysis` that reach the terminal error handler produce `group_analysis_failed`
with a generic export message. Workspace source validation before and after the service call
uses the standard export failure diagnostics.

The exporter is a current concentration risk. #903 decomposes it in behavior-preserving slices;
this architecture does not authorize a rewrite.

### 4.5 Dashboard generation

1. Product workflows produce typed/copy-safe chart and dashboard payloads.
2. Shared chart/dashboard modules build the shell, controls, visual configuration, Plotly specs,
   static layers, and metadata.
3. A manifest is validated before publication.
4. HTML remains offline/self-contained and preserves local browser preferences/marks.
5. Publication is atomic; failure preserves the last complete generation.

Large embedded HTML/CSS/JavaScript modules are a current concentration risk. #904 introduces
bounded internal modules without changing DOM/storage contracts or requiring a frontend toolchain.

### 4.6 Tabular and industrial analytics

1. CSV/Excel or production rows enter a normalized local row store/cache.
2. Source identity and original-to-normalized column mapping are preserved.
3. Filtering, grouping, aggregation, dashboard, and optional workbook paths reuse tabular/industrial
   contracts rather than duplicate UI logic.
4. Production fetching is bounded and cache-first. Live source failures do not invalidate already
   saved rows without an explicit all-or-nothing contract.
5. Dynamic fields remain available through filtering, grouping, dashboard, and export contracts.

#### Industrial cache boundaries (#940)

* `industrial_source_config` records approval as a YAML comment containing the
  SHA-256 of the sorted safe YAML mapping of one alias and its complete entry.
  It preserves the Oznak mapping shape. Missing or stale approval and explicit
  false flags disable live use. This assumes trusted local configuration and
  database writers. The digest provides change detection only. Access, live
  export, queued fetch and realtime polling require the matching enabled
  YAML entry at dispatch. Repository-only profiles need explicit approval.
  Sync also checks the enabled database record. Status refresh skips unchanged
  profiles to preserve prepared filter revisions across read-only refreshes.
* Oznak receives per-connect and per-query timeouts. Row budgets and cancellation
  span the fetch. Mapping and local staging do not consume the next query timeout.
  The manual UI accepts up to 3,600 seconds, realtime up to 86,400 seconds
  within the configured polling interval.
* Oznak guided predicates are SQL acquisition constraints. MySQL and MSSQL
  cannot promise #931 Unicode, blank and invalid-value semantics. Reject typed
  documents at this boundary. Apply them to the scoped SQLite view through
  `tabular_typed_filter` and the shared evaluator. The main database and WAL
  revisions bind preview to execution. The view owner removes the view,
  leaving the source database intact.
* New standalone targets carry `app_schema.industrial_cache_only=1` through
  SQLite backup. Bootstrap omits the two report-link tables and their indexes
  while there is no report schema. Legacy and paired databases retain their
  existing schema. See the [operator procedure](../user_manual/industrial_data.md)
  and [offline acceptance checks](../../tests/test_industrial_acceptance_940.py).

### 4.7 Realtime monitoring

1. Source pollers/replay readers produce validated samples in bounded batches.
2. Samples, stream events, and monotonic offsets commit together where required.
3. Detector consumers process persisted events, quarantine permanent poison events, and advance
   offsets only after successful handling.
4. Detector outputs are explainable events stored without unsafe model deserialization.
5. Dashboard refresh reads a consistent SQLite snapshot and refuses stale health/status overwrite.
6. Shutdown waits for database workers and dependent consumers before session cleanup.

The [MVP deployment decision](../engineering/realtime_deployment_adr.md) defines the local worker
boundary and the evidence required before a live rollout.

### 4.8 Baseline manifest contract (#948 foundation)

`metroliza.analytics.baseline_manifest` is a pure, Qt-free contract for approved cross-dataset
baselines. A `BaselineManifest` is a frozen value with a stable `baseline_id` (random UUID4 hex),
an integer `version` starting at 1, a UTC creation time, a creator label and a status:
`draft`, `approved`, `superseded` or `retired`.

- **Provenance.** It stores dataset and schema SHA-256 fingerprints, per-characteristic unit and
  mapping identity, filters, grouping, the analysis method and its version, and optionally the
  identity of the #949 run receipt that produced it (the receipt file name without `.json`; the
  receipt itself is not copied) and optional UTC data range endpoints. Filters, grouping and any
  embedded summary are size-capped, depth-capped, JSON-compatible values. Label text (creator,
  approver, names, units, mapping ids, method) is single-line text. Validation rejects control
  and bidirectional-override characters and leading or trailing whitespace.
- **Data mode.** `reference_only` means one thing that validation enforces: the manifest has no
  embedded summary data. It does not mean "fingerprints only": filters, grouping, characteristic
  names, units, mapping ids and labels are still stored and may contain identifying text.
  `portable` may embed a bounded summary object.
- **Sharing projection.** `project_for_sharing` emits deterministic JSON for approved or superseded
  baselines, with `kind` set to `baseline_sharing_projection`. It keeps `baseline_id`, `version`,
  `status`, `supersedes`, `superseded_by`, characteristic names, units and mapping IDs, and the
  analysis method and version, plus its own `projection_version`. It omits creator and approver labels, all lifecycle timestamps,
  dataset and schema fingerprints, data range endpoints, the run receipt ID and the original
  content digest. Filters and grouping stay local because their unrestricted JSON can contain
  identifiers or measurement values. The shared `data_mode` defaults to `reference_only`. Explicit `include_summaries=True`
  requires a portable source and shares its summary if present; the projection then says
  `portable` even when the source has no summary. Shared comparison labels and
  consented summaries retain their supplied values, which can include identifying text. Only
  stored manifests carry `format_version`, and the manifest loader rejects the projection.
- **Content digest.** Approving a draft stores a SHA-256 over the canonical JSON of the content
  fields (identity, provenance, filters, grouping, characteristics, summary, `supersedes`) and
  excludes the lifecycle fields (status, approver, approved time, `superseded_by`, retirement).
  Drafts carry no digest. Every construction (including `dataclasses.replace`), every
  transition and the JSON loader verify it, so changing approved content raises an error. The
  digest detects accidental or casual edits; it is not authentication, because whoever edits a
  file can recompute it. Signing, if wanted, is a later slice.
- **Lifecycle.** Functions return new objects: `approve` (draft to approved, records approver and
  time), `revise` (approved to a new draft with `version + 1` and `supersedes`), `mark_superseded`
  (needs the approved successor), `retire` and `edit_draft` (drafts only). Illegal transitions raise
  `BaselineTransitionError`. An approved manifest never changes in place. Retirement must be at or
  after creation and, when there is an approval, at or after approval.
- **Compatibility.** `check_compatibility` compares the baseline with a `DatasetDescriptor` and lists
  characteristics with changed units or mappings or that are missing from the dataset. It also
  reports differences in the schema fingerprint, analysis method and method version when the
  descriptor supplies those fields. Each discrepancy requires an explicit user decision.
  `select_baselines` returns approved baselines
  unless superseded, retired or draft ones are requested explicitly. It returns one entry per
  `(baseline_id, version)` (the most advanced lifecycle copy) and rejects copies of one version
  whose content digests differ. A newer version that was approved displaces older approved versions
  of the same baseline even after it is retired. A copy that carries a content digest always beats a
  copy without one, so an altered draft or never-approved retired copy cannot hide a verified baseline.
- **File format.** `dump_baseline_manifest` and `load_baseline_manifest` use `format_version` 1:
  deterministic UTF-8 JSON, at most 1 MiB in total (validated when a manifest is created, so every
  valid manifest can be dumped; `approve` also requires 4096 bytes of headroom so that approval,
  supersession and retirement never push an approved manifest over the limit), unknown top-level keys,
  missing required keys, repeated keys, a UTF-8 byte-order mark and non-finite numbers (including
  `1e999`) rejected, and a dedicated error for another format version. Optional `data_from` and
  `data_through` keys are omitted when unknown (an explicit null is rejected), preserving existing
  format-1 bytes and digests. Readers from before these keys reject a dated manifest as having unknown
  keys.
  Reading parses JSON only.

**Local store.** `metroliza.app.baseline_store` keeps manifests in the private local directory
(`<local Metroliza directory>/baselines`; tests pass `directory=`). The folder gets mode 0700 only when
the store creates it; an existing folder keeps its mode. One manifest version is one file,
`<baseline_id>-v<version>.json`, written atomically (temporary file in the same folder, fsync,
`os.replace`, then an fsync of the folder on POSIX). Saves and draft discards also hold an
exclusive operating-system lock on `.baseline-store.lock` in the folder, so two Metroliza processes
(two windows, or the app and a command) cannot interleave the read-check-write; a writer that waits
more than a few seconds gets a `BaselineStoreWriteError` and nothing is changed. Loading takes no lock
and ignores the lock file. A file system error becomes `BaselineStoreWriteError` and leaves the stored file
unchanged. The overwrite rules compare a save with the stored copy of the same name:

- identical bytes are an idempotent no-op;
- a stored draft may be replaced by an edited draft or an approved copy. A draft is never retired in
  the store; `discard_draft(baseline_id, version)` deletes a stored draft that was never approved
  (a corrupt file, a symbolic link or any other status is refused), after which `revise_stored`
  works again;
- a stored approved copy accepts only lifecycle changes (approved to superseded or retired,
  superseded to retired) with an equal content digest, an unchanged approval record and an
  unchanged successor link;
- a superseded copy is saved only after its approved successor is stored;
- anything else, including any downgrade, raises `BaselineStoreConflict`.

A new version above 1 is saved only when the store holds an approved or superseded copy of the
previous version, and `revise_stored` refuses when any higher version already exists, so a version
chain cannot fork or skip. `load_baselines` returns the readable manifests plus a list of problems:
only files whose names match the pattern are read, symbolic links and files above the size cap are
not read, and a corrupt, unsupported, digest-failing or misnamed file is reported instead of
raised. A missing folder is an empty listing. `select_stored_baselines` applies the selection rules
to the stored manifests, so superseded and retired copies stay traceable but are not selected by
default. The digest detects accidental edits; it is not authentication, so someone who edits a file
and recomputes the digest is not detected. Selection also withholds an approved version while a
higher version of the same baseline is listed as a problem, or while the listing was cut short, so an
unreadable newer file cannot reactivate an older approval.

**Comparison (first slice).** `metroliza.analytics.baseline_comparison` compares supplied sample
statistics against a verified approved or superseded baseline after every compatibility issue has
an explicit decision. Callers supply statistics in the baseline's unit and a digest of current
dataset and workspace configuration provenance. The result separates the optional engineering
verdict from the descriptive Welch-test label. A versioned input fingerprint and canonical result
support replay verification. Dataset-wide issues (schema fingerprint, analysis method, method
version) are decided at dataset scope: they can only be accepted as equivalent with a reason, never
excluded, and accepted ones are recorded in `dataset_resolutions`. Comparison method version 3
includes both dataset identities and their UTC data ranges in the replayed result and provides
key/value export rows that show unknown provenance explicitly. An optional comparison on
`ExportRequest` adds a Baseline Comparison sheet to the workbook and a Baseline comparison
section to the HTML dashboard. The portable replay adapter reads saved sample summaries
(`n`, `mean`, `sd` by characteristic) and projects current Groupstats descriptive results.

**Reports run manifests (#949).** [RunStart](../../src/metroliza/app/run_manifest.py)
allocates a UUID before execution. Its optional `parent_run_id` links derived
work. The desktop embeds schema 1 as `manifest` in the existing private history
receipt. The three Reports CLI commands expose the same object per attempt with
`--json --manifest`, without writing to disk. The CLI's ordinary output stays
unchanged. Use `compare_runs(old, new)` on the two manifest objects.
An unattended caller (#943) can consume each item directly, including failed
attempts. A baseline (#948) can use `run_receipt_id` when a local receipt exists.
The ZIP projection (#953) continues to use that receipt's run ID, application
version and artifact hashes. No scheduler, baseline or archive is required.

- `data_through` is a complete selection's maximum report date, otherwise null.
  `analysis_started_at` and `analysis_finished_at` are ISO UTC. Durations use
  monotonic clocks. Optional stage seconds come from the export worker.
  `artifacts[].ref` is a zero-based private entry index. Its `generated_at` is
  file mtime in UTC and `hashed` means the file was stable during SHA-256 capture.
  CLI stdout has no file artifact. Only confirmed published local files qualify.
- Desktop `input_basis=report-selection-v1` hashes the frozen export columns
  and rows in export order, followed by stored characteristic alias mappings
  in ID order. The worker streams one JSON row at a time into SHA-256. A failed
  snapshot digest cannot establish equivalence. The receipt's SQLite/WAL stamps
  flag potential live changes separately. They do not invalidate a frozen
  selection. Callers without a snapshot worker can identify a stable file of
  at most 1 MiB without a nonempty WAL by its bytes (`closed-file-v1`).
  Different or legacy desktop identity formats cannot establish equivalence.
  CLI input covers the ordered selection and any closed snapshot stamp.
  `config_sha256` hashes the submitted
  options, filters, approved scope, assignments and applicable recipe and baseline
  identity, or the non-measurement job fields. Destinations and overwrite consent
  do not define a method. Values are hashed before persistence.
- `parser_sha256` identifies the selected parser summary. `import_versions_sha256`
  covers the database-wide parser and metadata profile ID/version combinations
  (up to 64 combinations of fields up to 256 characters). Missing or oversized
  inventories are null. The build, method and capability revisions are separate.
  Source mode fingerprints core calculation files once per process. Packaged
  builds use clean embedded provenance. Neither identifies every dependency.
- Compare only successful runs of the same workflow. Missing required identities
  and unstable inputs yield `unavailable`. Compare input, configuration and
  method in order. This measures recorded equivalence, never bitwise identity.
  Keep free text, credentials, labels and measurements outside the manifest.
  The private receipt retains locators and allowlisted scope fields even if
  manifest construction fails. Receipt deletion derives the filename from UTC
  and UUID, then rechecks the run ID, device, inode and SHA-256 of the original
  bytes. This in-memory binding survives Qt conversions of displayed fields.
  It never follows payload paths to remove files.

**Analysis bundles (#953).** New history receipts bind a run ID and application version to
SHA-256 hashes of the published files. The desktop captures their identities on completion
and sends large reads to a file worker. Older receipts remain browsable and need a new export
for sharing. `plan_results_bundle` selects published outputs and their referenced local
resources. The desktop previews that immutable plan and hands it to `bundle_analysis`.
Publication rechecks the approved hashes while copying and verifies the staged ZIP before
the atomic publish. A separately selected sanitized CSV is a sender-reviewed addition.
Settings, source paths and original inputs stay outside the run projection.

The version 2 index `metroliza-results.json` covers every other member and requires
`README.txt` and `run-manifest.json`. The latter contains only the run ID, application
version, workflow, source-change flag, schema version, selected output hashes and
a separate hash list for explicit additions such as the sanitized CSV.
Verification checks both inventories and enforces portable member names for version 2.
Version 1 retains its path safety and duplicate checks and supports index-only ZIPs.
An unsigned index can be replaced with a legacy one, so these checks cannot authenticate
the sender or prove the original ZIP included the run record.

`baseline_manifests=...` adds only the default sharing projection (`reference_only`, no summary)
under `baselines/<id>-v<version>.json`. Besides the checksum, the bundle verifier requires each projection to have the
expected kind and projection version, `reference_only` with no summary, a bounded size, and a
baseline id and version that match its member name.

Saved Reports recipes can compare an existing database selection with an approved
portable baseline. Later #948 slices cover baseline selection in the desktop Export
dialog, baseline file import, and distribution and capability comparisons.

## 5. Dependency direction

Preferred direction:

```text
app/ui -> workflow contracts/services -> repositories/storage -> SQLite/files
      \-> exporting/charts/analytics through explicit package-owned contracts
      \-> industrial/tabular through their service contracts

parsing -> reports contracts/repository
industrial -> storage/shared; optional report linking through explicit boundary
exporting -> reports/tabular query contracts, analytics/charts, integration adapters
charts -> analytics payloads and rendering only
native_bridges -> native extensions plus Python reference implementations
```

Rules:

- UI may call services but must not own persistence/query semantics.
- Repositories must not import PyQt UI.
- Shared packages must not import feature packages merely to avoid a local helper.
- Feature packages expose narrow contracts instead of reaching into another package's private
  attributes.
- Compatibility facades may re-export but may not introduce a second state owner.
- Architecture tests enforce package cycles, legacy-reference budgets, naming, and selected strict
  type boundaries.

## 6. SQLite and data-ownership rules

- One logical write unit uses one centralized retryable transaction.
- Context managers/explicit ownership close connections deterministically.
- A function that creates a temporary database/store owns its cleanup; a caller-provided path is
  not removed implicitly.
- Schema and migration helpers are idempotent and tested against representative old databases.
- Query construction separates trusted internal fragments from bound external values.
- Timestamps use explicit timezone/canonical storage contracts.
- Realtime offsets are monotonic and tied to persisted work.
- Backup/restore/extraction uses sibling staging plus validation before replacement.

## 7. Parser extension architecture

The default extension path is declarative profile or external plugin.

Required concepts:

- `BaseReportParser` / versioned parse result contract;
- plugin manifest and stable plugin ID;
- bounded `probe(...)` with confidence and semantic evidence;
- `parse_to_v2(...)` plus explicit legacy adaptation where required;
- approved local installation/rollback and generation-aware resolver invalidation;
- sanitized fixtures and expected-results validation;
- no implicit network access or subprocess execution.

Built-in parsers are appropriate only when the format is a maintained core format or when a shared
resolver/parser interface must change.

### 7.1 Stable extension interfaces, revision 1

The supported catalog is deliberately small. The parser registry admits reviewed local
formats. Group Analysis uses one bundled numerical method and one offline presentation
specification. No general-purpose extension installer or external renderer runs here.
See [parser authoring](../parser_plugins/parser_plugin_specification.md#required-implementation-contract)
and the [contract fixtures](../../tests/test_extension_interfaces.py).

| Kind | Discovery and minimum interface | Activation and rollback |
| --- | --- | --- |
| Parser | `metroliza.parsing.report_parser_factory.list_plugins()` returns manifests for the active generation. A parser advertises formats, priority, ID, version and capabilities. Use `probe(input_ref, context)`, `parse_to_v2()` and `to_legacy_blocks(result)`. | Prefer validated YAML. Install through Parser profiles, verify the expected rows and approval checksum, then enable, disable or restore the previous approved generation and rescan. For reviewed Python, stop the application, replace or remove the approved file or distribution, restart and repeat the sample checks. |
| Analysis | `metroliza.shared.extension_interfaces.discover_extensions()` exposes `pooled-descriptive` with its method version and assumptions. Pass `AnalysisRequest` to `analyze` and consume the validated `AnalysisResult`. | Included in the application. Reports requests this method for the combined sample when Group Analysis runs. Turn Group Analysis off to omit it. Restore the previous qualified build to revert a method change. |
| Report | The same catalog exposes `combined-sample`. Call `project_section(result)` for a typed section containing a table and a range chart specification. | Bundled with the analysis. XLSX and offline HTML project the combined table for nonempty results. No additional chart is inserted. Omit the analysis or restore the previous qualified build to revert the presentation. |

A minimal offline call uses only the standard library and the application package.

```python
from metroliza.shared.extension_interfaces import AnalysisRequest, analyze, project_section

result = analyze(AnalysisRequest(((1.0, 2.0), (3.0,))))
section = project_section(result)
assert section.table.values == (3, 2.0, 1.0, 1.0, 3.0)
assert section.chart.values == (1.0, 2.0, 3.0)
```

The caller supplies one metric in compatible units after selection, exclusion and grouping.
Each eligible finite float contributes once. The in-process adapter can also pass immutable
blocks of native binary64 bytes. The packed path uses NumPy reductions when available
and falls back to the same finite-value rules in Python. Never persist these
machine-specific blocks. The API accepts
no widgets, data frames, mutable containers, callbacks or coercible objects. The pooled
sample uses the arithmetic mean and sample SD with denominator N−1. Empty input yields
count zero and absent statistics. SD is absent for a singleton or an unrepresentable
spread. `ExtensionError.code` distinguishes `unsupported_interface`, `invalid_request`,
`invalid_result` and `unknown_extension`. Pass the catalog ID as `AnalysisRequest.method_id`
or `project_section(..., report_id=...)` to pin the implementation. Each defaults to
the sole approved ID for its family. Correct a rejected request before retrying. No automatic method
substitution occurs. The report takes only validated result fields, without raw observations,
formulas or calculation hooks. Fit-risk fields cannot replace the descriptive statistics.

**Admission and compatibility.** Analysis and report interfaces support revision 1.
Parsers retain revision 1 by default and can opt into stricter output validation with
revision 2. Follow the [parser migration table](../parser_plugins/parser_plugin_specification.md#interface-compatibility).
Use exact integers. Boolean, float, text and unknown manifest revisions are rejected.
The package entry-point header is text and uses the literal `1` or `2`. Profile schema versions
1 and 2, the approval schema, parser release versions, numerical method versions and the
application release evolve independently. Additive fields need compatible defaults.
For breaking changes, publish the successor, migration instructions, last supported release
and first rejecting release together. Maintain both readers and conformance fixtures through
at least one full minor release, then remove the retired interface on the announced boundary.
No open-ended alias or silent downgrade is allowed. No v1 retirement has been scheduled.
Keep historical receipt readers and reviewed manifest identities when changing implementations.

**Review and distribution.** A new family requires an explicit reviewed catalog entry,
reference fixtures including failures, method and assumption metadata, an offline consumer,
and packaging and rollback proof. Review dependency pins, licenses, notices, input bounds,
side effects and security before approval. For externally supplied artifacts verify the
publisher and compare SHA-256 with a separately approved manifest before installation.
A hash alone cannot authenticate a publisher. There is no automatic download, signing
service or sandbox. A missing optional import must isolate that parser with a discovery
diagnostic. The two bundled extensions require no optional renderer or native module.

**Run evidence.** The V2 writer keeps the loader's hash of the exact approved YAML or
drop-in Python bytes with the report. Reports reads the selected parser revisions in the
export snapshot transaction. A later replacement cannot change the recorded revision.
The private history receipt deduplicates these revisions and includes the bundled methods
used in that run, also for recipe exports. The bundled SHA-256 covers the compact JSON array
of kind, ID, implementation version, interface version and assumptions. It identifies the
reviewed declaration. The release artifact has separate checksums. Historical, built-in
or entry-point parsers can lack a file digest or interface declaration. Preserve unknown
values as null and never substitute the currently installed version. Custom queries without
report and parser IDs cannot establish this provenance. Keep the receipt and up to 256
distinct validated revisions. Record one-based positions of rejected rows in
`extension_issues.invalid_rows` without copying their values. Set `extension_issues.truncated`
when the revision or diagnostic limit is exceeded. A receipt with no usable revisions
can still verify its published files and explicitly reports incomplete provenance.

Results ZIPs with inventory use run-manifest v2 inside the existing v2 ZIP index. The
portable projection hashes parser IDs, includes only numeric release versions with optional
dev/rc counters and rejects unknown fields. New bundled records include `identity_sha256`
over the compact JSON array of ID, interface version, kind, declaration SHA-256 and
implementation version, in that order. The original five-field records use the frozen
release fingerprints. Verification checks these recorded identities and the ZIP index
independently of installed methods. A catalog difference is informational in the preview
and verification log. Inventory describes the run even when the recipient gets only a
subset of the outputs. Runs without inventory retain the v1 run manifest. Legacy ZIPs
remain readable. Verification cannot authenticate an unsigned archive.

**Windows qualification.** Run the [candidate core lane](../../.github/workflows/ci.yml)
on the exact EXE with `--dpi-scale 1.0 --native-mode default --profile-import-probe`.
Check the independent database oracle against the approved profile digest and verify
`profile-import-probe.json`. Repeat on the same bytes with `--native-mode unavailable`
and a fresh output directory. In an isolated test home, exercise an approved parser with
a missing optional dependency beside a valid one. Confirm a load diagnostic for the former
and successful discovery and import for the latter. Source tests alone cannot qualify an EXE.

## 8. Native architecture

Native acceleration is optional and policy-controlled.

- Rust crates use committed `Cargo.lock` files and `--locked` builds.
- Python remains the behavioral reference unless a separately documented decision changes that.
- Backends expose `python`, `auto`, and/or `native` semantics appropriate to the subsystem.
- `auto` may select native only when the extension and required symbols are available and the path
  is allowlisted/promoted.
- Forced native mode must fail or warn/fallback according to the documented contract; it must not
  silently produce a different result.
- Parity covers numerical outputs, metadata, warnings, failure/cancellation behavior, and packaged
  availability.
- Promotion requires representative benchmarks and packaging cost review (#908).

## 9. Compatibility policy

- `src/metroliza/` is canonical.
- New files use snake_case and new imports use `metroliza.*`.
- `modules.*`, root wrappers such as `VersionDate.py`, dynamic import strings, and packaging hidden
  imports remain only where an explicit compatibility contract requires them.
- Behavior tests and fixtures use canonical imports, including embedded scripts, patch targets,
  dynamic imports, and module cache keys. The [architecture guard](../../tests/test_directory_reorganization_architecture.py)
  sets the #905 budget to zero for every area and file. It also checks shim targets, module
  identity and the PowerShell packaging allowlist.
- Keep intentional alias checks in [shim compatibility](../../tests/test_legacy_shim_compatibility.py),
  [stub and import compatibility](../../tests/test_legacy_import_compat.py) and
  [BOM manager compatibility](../../tests/test_bom_manager_compatibility.py). The
  [packaging tests](../../tests/test_packaging_spec_hiddenimports.py) verify the legacy names
  that Nuitka and PyInstaller must still include.
- Before proposing shim removal, inventory external callers, plugins, dynamic paths and frozen
  hidden imports. Document canonical replacements, a deprecation window, migration steps and
  rollback. A breaking change requires a separate compatibility decision with the Product Owner,
  source regression results and packaged Windows evidence for affected entry points.
- Public environment variables, artifact names, workbook sheet names, parser IDs, dashboard DOM
  IDs/storage keys, and SQLite schema fields are compatibility surfaces and require migration plans
  when changed.

## 10. Security boundaries

- Credentials/tokens remain local, private, atomic, and excluded from Git.
- Google transport is HTTPS-only and restricted to approved hosts; response-provided locations are
  revalidated.
- Diagnostics redact secrets and sensitive query/source content.
- Imported spreadsheet text is neutralized against formula/link activation where product-generated
  formulas are not intended.
- Archive extraction rejects traversal, links, special files, collisions, and resource abuse.
- Dynamic SQL exceptions are reviewed, finite, and tracked by #906.
- CI actions and dependency refs are immutable according to release policy.

## 11. Current architectural risks

| Risk | Evidence | Treatment |
|---|---|---|
| Default/development role confusion | GitHub default `main` is the production/history anchor; normal Issue-driven work targets `dev` | Select PR bases explicitly under the accepted [branching strategy](../release_checks/branching_strategy.md) and [#960](https://github.com/hexafe/metroliza/issues/960); preserve #921 protection requirements |
| Incomplete release promotion evidence | current `rc` source still needs exact packaged/manual qualification; historical source/build receipts and immutable recovery refs remain distinct | Keep release evidence authoritative; naming/redirect recovery does not qualify artifacts or authorize promotion to `main` before the applicable [current release status](../release_checks/release_status.md), [release candidate checklist](../release_checks/release_candidate_checklist.md) gates and release-owner decision |
| Exporter concentration | `export_data_thread.py` is about 306 KB and owns mixed concerns | #903 incremental seams |
| Dashboard concentration | controls/options/spec modules embed large shared behavior surfaces | #904 contract-preserving split |
| Legacy import compatibility | external callers and frozen packages may still load `modules.*` | #905 isolates those contracts and keeps behavior tests on canonical paths |
| Planning duplication | multiple active/historical roadmaps compete for attention | #902 consolidate/archive |
| Expiring security exceptions | reviewed Bandit baseline entries expire 2027-04-30 | #906: Security review owns the next per-site review, due 2027-04-16 before expiry |
| Optional package boundary drift | plotting/native capabilities exist in multiple locations | #907 and #908 with parity/performance gates |

## 12. Architecture change process

A change requires an Architecture or Technical Task Issue when it changes package ownership,
persistence/schema, public contracts, plugin APIs, dashboard DOM/storage contracts, native defaults,
or compatibility behavior.

The Issue must state:

- current and proposed boundary;
- user/product reason;
- affected data and compatibility surfaces;
- migration and rollback;
- tests/evidence;
- whether an ADR-like permanent decision record is required.

Large changes are divided into behavior-preserving seams. Architecture is improved by reducing
ownership ambiguity and blast radius, not by moving files without a measurable contract benefit.

### #905 behavior test import inventory

The original guard baseline was 927 references. At `c27dd12b` the scanner found 552 references
in 104 files. The final migration clears every counted site outside the named compatibility and
architecture checks. Counts include string targets as well as import statements.

| Area | Before final migration | After |
|---|---:|---:|
| Analytics | 0 | 0 |
| App | 5 | 0 |
| Charts | 20 | 0 |
| Exporting | 114 | 0 |
| Industrial | 74 | 0 |
| Native bridges | 0 | 0 |
| Parsing | 78 | 0 |
| Reports | 2 | 0 |
| Resources | 0 | 0 |
| Shared | 110 | 0 |
| Tabular | 13 | 0 |
| UI | 136 | 0 |
| **Total** | **552** | **0** |
