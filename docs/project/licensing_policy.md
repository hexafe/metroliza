# Licensing and activation decision for #957

Status: Proposed — awaiting product-owner approval

Owner: Product Owner (decision). Release and support assignments are pending.

Last reviewed: 2026-12-15 (source inventory and proposal)

## Current startup contract

| Distribution | Default | Who may enable verification |
| --- | --- | --- |
| Public | Off. Leave the variable unset. | No opt-in is intended for ordinary public use. A mistakenly inherited value still takes effect. |
| Internal or enterprise | Off. | An authorized deployment administrator may opt in for a managed launch. |

[Startup configuration](../../src/metroliza/app/bootstrap.py) reads
`METROLIZA_LICENSE_VERIFICATION` from the process environment at every launch.
The same parser applies to both distributions. Administrator scope is operational
guidance. The app cannot authenticate the person who set an environment variable.
Use a dedicated launcher or process, never a machine-wide default.

- After trimming whitespace and ignoring case, `1`, `true`, `yes` and `on` enable
  offline verification. Only then does the desktop show **Checking license...**.
- `0`, `false`, `no` and `off` disable it. Missing, empty or unknown values default
  to off. Desktop startup skips the file, hardware and expiry checks.
- With verification enabled a valid local signature, matching device and unexpired
  timestamp are required. No online service participates. Missing, unreadable,
  malformed, tampered, expired or mismatched files and an unavailable ID fail this
  launch with a local dialog and exit code 1. If the ID cannot be displayed, the
  field reads **Unavailable**. An unavailable countdown after successful verification
  leaves the window usable without expiry metadata.
- No failure creates a persistent lock, modifies the file or disables later launches.
  For an unintended inherited opt-in, clear the variable in the parent launcher or
  set it to `0` for the process and restart. For managed opt-in, keep the approved
  setting and follow the [recovery guide](../user_manual/help_startup_and_license.md).
- Non-interactive `METROLIZA_STARTUP_SMOKE=1` exercises hardware-ID generation even
  with verification off. It discards the result and skips license validation. A
  failed probe can fail this diagnostic. `METROLIZA_STARTUP_UI_SMOKE=1` follows
  desktop verification, so unattended qualification sets verification to `0`.

## Recommendation and alternatives

**Subject to Product Owner approval**, the recommended change is for the shared
desktop to ignore `METROLIZA_LICENSE_VERIFICATION`. Extract activation into
a separately owned distribution layer only if a contractual customer requirement
exists. First identify every managed deployment using the opt-in, agree on migration
and rollback, and notify administrators before changing the switch.
This isolates any future issuer, package, privacy obligations and support costs. A
publicly inspectable client and an editable environment cannot enforce a trusted
authorization boundary. Anyone with local control can change the code, clock or
adapter address. A valid signature alone cannot establish entitlement to a service.

Retaining the current mechanism would require ongoing issuer, recovery and key
management without an approved customer use case. Redesign has the same unresolved
cost. If the Product Owner confirms there is no consumer, prefer removal over building
a new layer. Record the selected option and named owners in [#957](https://github.com/hexafe/metroliza/issues/957)
before release sign-off. This proposal authorizes no extraction, enforcement or removal.

If removal is approved, inventory the verifier, generation helpers, dialog, compatibility
exports, assets, smoke scripts, packaging hooks, tests and manuals together. Check other
consumers before dropping any dependency. Preserve user files, explain the change in
release notes and rerun startup and clean-machine qualification. Keep third-party
notices and distribution rights under the separate #901 gate.

## Legacy format, privacy and limits

The [verifier](../../src/metroliza/app/license_bootstrap.py) calls the
[key manager](../../src/metroliza/app/license_key_manager.py) locally on opt-in.

- The verifier reads `license.key` relative to the working directory. The generator
  Base64-encodes a 17-byte colon-separated node address and a 19-byte local timestamp
  (`YYYY-MM-DD HH:MM:SS`) followed by a 256-byte RSA signature. Base64 provides no
  confidentiality. Treat the whole file as identifying data.
- `uuid.getnode()` can expose an adapter MAC address or a fallback node value. It can
  change across adapters or virtual machines and link activity to a device. Legacy
  comparison uses an exact ID match and local time up to and including expiry, with
  no grace or rollback protection. Clock rollback can make an expired token appear
  valid. Local file substitution, replay and unavailable hardware make this unsuitable
  for enforcing access.
- The verifier uses a bundled DER public key, RSA-2048 PSS, MGF1/SHA-256 and maximum
  salt length. It rejects bad signatures. The format has no version, key identifier,
  rotation or revocation protocol. Existing generation helpers can write unencrypted
  private material. Never invoke them for production issuance or ship signing secrets.
- Neither verification nor startup smoke sends an identifier to a service. The
  application does not create an activation history. The supplied license file
  remains under user control. The error dialog can display the local identifier.
  Do not copy it into tickets, logs or screenshots. Signature failure logs a fixed
  warning. Share only the version, route and symptom after review.

Any long-term decision to retain or extract the verifier needs independent security
and privacy review. Start with offline verification, a bounded versioned schema, explicit UTC
semantics, a trusted public-key list with key IDs, overlap for rotation and an
approved revocation and reissue process. Keep signing keys with a separate issuer.
Reject untrusted tokens without restricting desktop use. Require a recovery test for
key compromise, time skew and device replacement before introducing an entitlement.
Any online checks or identifier collection need a separate purpose, consent or other
approved basis, retention limit, deletion procedure and offline fallback.

## Proposed responsibilities and recovery

The Product Owner must approve the decision and **name** the release and support
owners. Proposed assignments remain unconfirmed.

- The #920 release maintainer verifies the exact artifacts, version, notices and
  offline checks below, and records the result with #901. A failed check blocks
  qualification of that artifact.
- The desktop support lead follows the [recovery guide](../user_manual/help_startup_and_license.md),
  checks the build and shortcut, and escalates reproducible lockout to the release
  maintainer with sanitized steps under #944. For intentional verification, check
  the working directory, restore accurate local time or the expected adapter, and
  refer legitimate renewal or device replacement to the authorized issuer. Do not
  collect IDs or license files in public tickets. No reset or data deletion is needed.
- The security reviewer assesses verification, key custody and privacy under #906.
  Source tests cannot approve that design.

## Qualification still required on Windows

Use a disposable, offline, clean Windows x64 VM and an ordinary user. Follow the
[release identity rules](versioning_policy.md) and [candidate procedure](../release_checks/windows_candidate_acceptance.md).
For each proposed delivery route, including the supervised launcher and portable EXE
when shipped, bind the OS build, source commit/tree, version and executable SHA-256
to the result. Inspect the package manifest and extracted payload for private keys
and stray license files. Use only synthetic fixtures.

1. With smoke flags unset, run the EXE with verification unset, `0` and an
   unrecognized value. Test both a missing file and a malformed synthetic
   `license.key` in the working directory. Expect a usable window without a
   license prompt or countdown, correct offline help and clean exit 0.
2. With the same invalid fixtures, set process-local verification to `1` and
   `yes`. Expect a local recovery dialog, no main window and exit 1 on dismissal.
   Clear the accidental setting and relaunch. Expect normal operation immediately.
3. For managed verification use an issuer-approved synthetic fixture for the VM
   and exact artifact. Without one, mark this arm blocked. Confirm offline launch
   succeeds with the correct adapter and time. Move the VM clock past expiry
   and restore it, then replace the virtual adapter and restore it. Each mismatch
   must reject only that launch. With verification still on, each restoration must
   permit startup again. Restore the VM snapshot. Confirm the file is unchanged,
   no activation connections appeared and diagnostics contain no ID or key.
4. Run `METROLIZA_STARTUP_SMOKE=1` with verification off and on, then run
   `METROLIZA_STARTUP_UI_SMOKE=1` separately with verification off. Expect exit 0
   with a functioning hardware probe and a shown window only in UI smoke.
   Record each result separately from the interactive launch.

[Source regression tests](../../tests/test_licensing_policy.py) use ephemeral keys,
synthetic devices, simulated time and Qt doubles. They cannot qualify an EXE.
