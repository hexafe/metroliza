# Metroliza Platform, Versioning and Release Policy

Status: Active release policy and decision record

Owner: Product Owner / release maintainer

Last reviewed: 2026-12-15 (candidate identity and artifact smoke)

Decisions: [#920 platform and release policy](https://github.com/hexafe/metroliza/issues/920),
[#1228 version identity](https://github.com/hexafe/metroliza/issues/1228), and
[#960 branch roles](https://github.com/hexafe/metroliza/issues/960#issuecomment-6849585716)

## Platform support

The initial packaged product target is Windows x64. Support for a particular Windows
environment is established by its exact-package qualification and described in that
version's release notes.

| Platform or environment | Scope | Qualification |
|---|---|---|
| Windows x64 native execution | Initial Windows package target, using a bundled CPython 3.14 x64 runtime | Hosted Windows Server 2025 evidence below. The release checklist still requires clean-machine evidence for the intended user environment or its existing specific waiver. |
| Linux x86-64 with glibc 2.34 or newer | Source development and reference testing with the [pinned Linux environment](../../CONTRIBUTING.md#pinned-linux-reference-environment) | Source and native-wheel checks provide engineering evidence. Linux package delivery is outside the initial support matrix. |
| Windows x86 (32-bit), Windows on Arm (native or x64 emulation), other Linux architectures, macOS and other operating systems | Outside initial package support | No release qualification in this matrix. |

Use the installed Microsoft Edge specified by the
[Windows qualification procedure](../release_checks/windows_candidate_acceptance.md#exact-source-execution)
for offline dashboard browser checks. Record the observed Windows edition/build and browser
identity with the candidate. A hosted Windows result covers that runner environment; support
for additional Windows editions, processor architectures or browsers requires applicable
evidence before it is declared.

## Adopted product versions

The Product Owner adopted **`0.8.0-dev.1`** as the next public version on 2026-11-13.
This replaces the calendar RC1/six-digit public-label convention for new deliveries.
The accepted current product scope targets `0.8.0`; the distinct `1.0.0` product milestone
requires both outcomes below. Assigning a version does not prove implementation, CI,
artifact qualification, user acceptance or release approval.

| Version | Meaning | Example |
|---|---|---|
| `MAJOR.MINOR.PATCH-dev.N` | A development package for the named target scope | `0.8.0-dev.1`, then `0.8.0-dev.2` |
| `MAJOR.MINOR.PATCH-rc.N` | A frozen release candidate for that target scope | `0.8.0-rc.1`, then `0.8.0-rc.2` |
| `MAJOR.MINOR.PATCH` | The release owner's accepted declared scope | `0.8.0` |

`N` is a positive, monotonically increasing integer within the target version and channel.
It is a package/candidate sequence, never a date. New changed distributed bytes receive a new
version identity; do not overwrite an earlier package or reuse its receipts. A rebuild is a new
package too. Development and RC counters belong to their respective channels. The transition
from a qualified RC to a stable identity still needs the applicable promotion decision and exact
source/artifact evidence; changing or removing a suffix is not qualification.

After an accepted `0.8.0`, compatible bug fixes target a patch such as `0.8.1`, and a new accepted
feature scope targets a minor such as `0.9.0`, each with its own `-dev.N` / `-rc.N` preparation.
These are the project's Semantic Versioning rules. Compatibility-breaking changes to user data,
report formats or supported interfaces require an explicit scope and migration decision.
A major number cannot bypass the `1.0.0` completion contract or existing compatibility requirements.

## Version, date and immutable evidence

Canonical public identity comes from [`src/metroliza/app/version.py`](../../src/metroliza/app/version.py).
Release notes, About, package names and recorded runtime/report provenance must agree on the
public version. Technical encodings required by a package platform remain an implementation
mapping, not a second human-facing version scheme.

The Python application uses `RELEASE_VERSION` for the public label, packaged build provenance
and [safe incident diagnostics](../../src/metroliza/ui/safe_bugreport_dialog.py). About and
release notes display that identity, and
[Reports export metadata](../../src/metroliza/exporting/report_export_context.py) records
the application version supplied by the [GUI export](../../src/metroliza/ui/export_dialog.py).
This is the product producer identity alongside independently versioned report formats.
The [native build guide](../native_build_distribution.md) describes the optional Rust/PyO3
extensions, built with locked Cargo dependencies through Maturin and bundled for the Windows
target. The native launcher receives the public label from the build. Every extension build
reads the same `RELEASE_VERSION` literal through Cargo and exposes it as
`METROLIZA_PRODUCT_VERSION`. The stamp binds the extension to the product version. Exact
source, packaged inventory and payload evidence identify the specific build.
Cargo crate and wheel versions remain independent component metadata. The source checkout
has no application wheel distribution metadata.

The supported profile is stable, `-dev.N` or `-rc.N` only (no alpha/beta or `+metadata`), with
core components `0..65535` and counters `1..19999`. PE `FileVersion`/`ProductVersion` strings keep
the exact canonical public version; their numeric four-tuple projects the last component as
`dev.N = N`, `rc.N = 20000 + N`, stable `= 65535`. `VERSION_DATE` is an empty deprecated import
compatibility alias, never a current identity/date. Historical calendar labels are accepted only
by historical readers; they are not valid new-delivery labels.

The date is separate: record the actual package build date as **`YYYY-MM-DD`**, derived from its
real `built_at_utc` provenance. Keep the full UTC timestamp in the artifact evidence. Do not derive
a date from `dev.N`, `rc.N`, a version component or an artificial year. A source version assignment
before a build does not establish when that artifact was built. Legacy compatibility fields must
not be presented as the current actual build date.

Tags use the exact public version prefixed with `v`, for example `v0.8.0-dev.1`,
`v0.8.0-rc.1` and `v0.8.0`, when their separately authorized publication is performed.
Published tags/packages are immutable. Record exact source commit/tree, build timestamp,
EXE/ZIP identity and hashes, dependency/notices inventory, actual CI/review/package results and
release-owner disposition. A date alone is not a unique artifact identity.

Historical names such as `2026.09rc1(261119)`, original tags, archives, source SHAs and failed
receipts retain their actual bytes and meanings. Do not rename old files or reinterpret old
six-digit identifiers as new semantic versions. This decision changes no persisted data schema
or archived acceptance state.

## Branches and release gates

The [branching strategy](../release_checks/branching_strategy.md) and the
[adopted #960 decision](https://github.com/hexafe/metroliza/issues/960#issuecomment-6849585716)
keep `dev` for integration and `main` for approved promotion and history.

**Decision for #920.** Every new RC uses an immutable `vX.Y.Z-rc.N` tag on the exact
reviewed commit. For example, qualify `0.8.0-rc.2` from `refs/tags/v0.8.0-rc.2`.
Reserve the tag through the existing release-owner authorization before qualification.
Until then the source is preparation only. A failed or withdrawn candidate keeps its tag
and adverse receipts. Advance the counter for any replacement, including a rebuild.

The existing `rc` ref supports reviewed integration during a freeze and preserves #1187
redirects between freezes. Its moving tip can never identify or qualify an RC. Use only
short-lived PR heads for stabilization fixes. On promotion, withdrawal or supersession,
[close stabilization](../release_checks/branching_strategy.md#candidate-lifecycle)
and record the disposition of every temporary ref. No permanent candidate branches.

The former
`release/2026.09-rc1` history was reconciled into `rc`.
The closed 2026.06 RC2 source is recoverable from `archive/2026.06-rc2/final`
at `1eeeab27352ed2c6bcbdca2af81f3fdd7c1f8cac`. Follow the
[exact-ref cleanup gate](../release_checks/branching_strategy.md#cleanup-gate)
before retiring any further branch.

The [release status hub](../release_checks/release_status.md) and each version's Issue/PR ledger
carry actual delivery evidence. New metadata or a policy merge does not declare a new EXE built,
tested, delivered or accepted. Existing outstanding manual/private/live-service/legal criteria
retain their disposition; a version bump neither closes them nor introduces a new approval flow.

## Build, qualify and retain a release

1. Freeze the declared scope and source and follow the
   [release candidate checklist](../release_checks/release_candidate_checklist.md). Use the
   pinned build inputs and the clean Windows onedir command and synthetic fixture independently
   checked by the [Windows acceptance procedure](../release_checks/windows_candidate_acceptance.md).
   The packaged smoke exercises startup, report import and SQLite readback, filters, analysis,
   and dashboard/workbook output. It includes the documented OCR, Edge, geometry and native-fallback
   checks. The [canonical source baseline](https://github.com/hexafe/metroliza/issues/912)
   supplies source-level regression evidence.
2. Use the existing [Combined qualification job](../release_checks/windows_candidate_acceptance.md#combined-workflow-and-immutable-receipt-gate)
   to pack the same qualified onedir into the native launcher, run the
   [canonical Reports smoke](../release_checks/windows_candidate_acceptance.md#canonical-reports-smoke)
   through that exact EXE and verify the downloaded user ZIP. The distribution is `Metroliza-<version>-windows-x64.zip` with
   `Metroliza-<version>-windows-x64.exe`, provenance, the notices and inventory sidecar, and
   instructions. Extract the full ZIP to a directory, keep the files together and launch the
   EXE there. No separate Python or Rust installation is needed for the ZIP. Keep onedir,
   PyInstaller onefile, supervised portable envelope and other variants with their own receipts.
3. Before any authorized promotion, record the exact source, build inputs, artifact IDs,
   EXE and ZIP SHA-256, qualified payload hash, gate results and sign-offs in the dated ledger.
   Keep the verified bytes, notices, provenance and receipts together at the recorded retrievable
   location, including the previous known-good artifact and its recovery ref. Verify a download
   against the recorded hashes. Once distributed, keep the original artifact and tag immutable.
4. Update [CHANGELOG.md](../../CHANGELOG.md) and the in-app notes for the exact public version.
   Record features, changes, known limitations and supported environment, required migration
   steps or their absence, and outstanding manual gates. Describe backup, affected data and
   downgrade compatibility for every migration. Use the metadata sync check and existing
   release-owner publication decision in the release checklist.

### Demonstrated prerelease process

- **0.8.0-dev.4.** [Combined job 132968247153](https://github.com/hexafe/metroliza/actions/runs/43765079008/job/132968247153)
  built from `8999ef3c9e7e24b2a6f88363e744ffccc903a2dc` on hosted Windows Server 2025.
  [PR #1240](https://github.com/hexafe/metroliza/pull/1240) integrated the same tree
  `3bf149fc11915f9456f7de643fcdde1218ed72ce`. Synthetic Reports, OCR, offline dashboard
  in installed Edge, geometry at DPR 1.0/1.25/1.5, and the native-unavailable control passed.
  The launcher was packed from the unchanged qualified onedir and passed launch smoke.
  The payload content SHA-256 was `609fbc32cb8307125d80c8351343e105d7c808973f035b00305723d923359094`.
  [Downloaded ZIP verification job 132973072905](https://github.com/hexafe/metroliza/actions/runs/43765079008/job/132973072905)
  passed with ZIP SHA-256 `533d3ddabeb883729b99502d2c856f0ca35b4b5121379405ca716feb42682c6c`
  and launcher EXE SHA-256 `a0d071d2a3321e701eaf10d28cb41854a1c33f05d17f58dab9cae7593dd78e10`.
  The [#1228 closeout](https://github.com/hexafe/metroliza/issues/1228#issuecomment-6903044819)
  also identifies a separate same-source recipe launcher variant.
- **0.8.0-dev.12.** [Portable job 143197929471](https://github.com/hexafe/metroliza/actions/runs/46804182929/job/143197929471)
  passed for `f930b63695a7c23f858ca8f0e7105d2e6642e3a4`. Its onedir identity receipt
  records Windows build `10.0.26100` and successful supervised startup from an untouched
  copy. The portable job verified the launcher PE version and the manifest/cache key
  `0.8.0-dev.12-362197683f14_f930b636`.

These are exact prerelease engineering results. Clean-machine checks in the intended desktop
environment, applicable live-service and legal checks, any private-data retest, and release-owner
sign-off retain their existing dispositions under the checklist.

## Additional `1.0.0` product milestone

Both targets below are mandatory for `1.0.0`, in addition to the applicable declared-scope release
and quality gates. They do not require completion of all eight roadmap phases or every clause of
each linked epic. The linked Issues retain ownership of their relevant existing contracts; record
concrete accepted evidence for this milestone instead of duplicating epics or silently expanding
the dependency graph.

### Complete external-LLM parser authoring package

A user can give a self-contained package to an **external LLM** and use the resulting supported
parser/profile in Metroliza's normal offline workflow. The package must include:

- complete instructions, allowed output boundaries and the steps for using/repairing the package;
- parser APIs/contracts, data schemas, supported input/output formats and normalization rules;
- usable examples and sample/expected-results fixtures covering the declared supported format;
- deterministic package/schema/parser validation with complete expected-value/row checks;
- actual supported plugin/profile discovery and import, followed by verified database persistence
  and readback through Metroliza's owned import/DB path.

Metroliza retains ownership of database writes; generated parsers return the documented result
contract. Existing sample/privacy, trust, approval and no-network/no-arbitrary-execution boundaries
remain. The [parser specification](../parser_plugins/parser_plugin_specification.md) owns the
precise YAML-profile and advanced Python-plugin routes and their existing validation contracts.

Relevant issue ownership: [#950](https://github.com/hexafe/metroliza/issues/950) for external LLM
handoff/generation/repair clauses, [#951](https://github.com/hexafe/metroliza/issues/951) for the
relevant parser interfaces, [#928](https://github.com/hexafe/metroliza/issues/928) for parser
lifecycle, [#927](https://github.com/hexafe/metroliza/issues/927) for normal import, and
[#930](https://github.com/hexafe/metroliza/issues/930) for the relevant DB integrity/persistence
boundary. This milestone does **not** require #950's optional built-in provider/API/network
integration or completion of unrelated analysis/report SDK interfaces.

### Fully unified, complete reports

The supported reporting scope must be complete and consistently presented across its reporting
flows, with agreed values, labels, scope/method/warning/unavailable semantics and complete output
content. Demonstrate the relevant canonical-result and GUI/HTML/Excel parity and full report
journeys; a shared renderer alone or one successful partial export does not prove this target.

Relevant issue ownership: [#917](https://github.com/hexafe/metroliza/issues/917) for the shared
report/result/provenance contract, [#936](https://github.com/hexafe/metroliza/issues/936) and
[#937](https://github.com/hexafe/metroliza/issues/937) for complete workbook/offline-dashboard
outputs, and [#935](https://github.com/hexafe/metroliza/issues/935) for their applicable preset/scope
contract. Existing Reports/curation and shell contracts remain with
[#954](https://github.com/hexafe/metroliza/issues/954) and
[#945](https://github.com/hexafe/metroliza/issues/945) where the accepted report journeys consume
them. These references do not make all features of those epics new `1.0.0` prerequisites.

[#925](https://github.com/hexafe/metroliza/issues/925) remains the product backlog umbrella;
[#920](https://github.com/hexafe/metroliza/issues/920) owns version/release policy. No existing
capability is marked complete solely by adopting `0.8.0-dev.1` or stating these `1.0.0` targets.
