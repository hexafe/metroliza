# Watched folders and scheduled Reports jobs

Use this source command for a **local** inbox of built-in CMM PDF reports. It
runs once and exits. A local timer can call it repeatedly. It does not install
a service, change the desktop startup, load user parser plugins or send notifications.
The packaged desktop launcher has no job command.

## Set up one job

Use a trusted account and private, writable directories on a local disk. Create
three separate directories first. Keep the definition outside all three. For example,
save this UTF-8 JSON as `/work/job.json` and substitute your approved absolute paths.

```json
{
  "version": 1,
  "preset": "cmm-descriptive-v1",
  "input": "/work/inbox",
  "store": "/work/reports",
  "output": "/work/results",
  "stable_seconds": 30,
  "interval_seconds": 60
}
```

The seven fields are exact. Both intervals are integers from 1 through 86400
seconds. Use a new output directory when changing the definition. Its private
queue is bound to the configuration hash. Keep the old job and its state until
you reconcile every outstanding item. Jobs may share the same approved store.
The file is `reports.sqlite` inside that directory. Start with an empty store or
a current, backed-up Reports database. Close other writers before running.

Use ordinary files and directories. Avoid shares, synced folders, mapped drives,
links and junctions. Mount locality and directory permissions are the operator's
responsibility. Only the producer should add inputs. Protect the definition,
database, output and control files from untrusted writers. **Never put passwords,
tokens, connection strings or private labels in the definition or command line.**
The job uses the local account's filesystem rights. It has no credential fields
or remote connectors. Configure any timer credentials in the OS credential store.

## Run, schedule and stop

In the source environment with `src` on `PYTHONPATH`, run

```sh
python -m metroliza.app.cli job run /work/job.json --json
python -m metroliza.app.cli job inspect /work/job.json --json
python -m metroliza.app.cli job tick /work/job.json --json
```

Use `--json` for automation. The CLI returns `schema_version` 1, `command`
(`job`), `action`, `status`, `message` and applicable run details. Omit the
flag for text. Existing timers using `python -m metroliza.app.local_jobs`
delegate to the same command with JSON enabled.

- **Run now** with `run`. A new or changed file waits for a second observation.
  Run again after the stability interval. Even a manual run respects this rule.
- **Watch** by scheduling `tick` with a local timer such as cron or Task Scheduler.
  Use the environment's absolute Python executable, the same source path and
  account each time. For the example, repeat every minute. A tick before the
  interval since the last run started returns `not_due`. A missed interval runs
  once on the next eligible tick. Keep the local clock accurate.
- Replace `run` with `pause` or `disable` to block future runs and request a
  cooperative stop. Use `resume` to enable either state. Remove the timer separately
  when retiring a job. Use `cancel` to stop only the current run. File reads,
  parsing, commits and publication can finish before the stop takes effect.
  A completed import stays committed. Use `run` to resume outstanding work.
- Use `inspect --json` with the job path to see mode, active run and item IDs,
  input SHA-256, disposition and reason. Inspection creates no locks or state.
  A new job returns `uninitialized`. Match the hash locally with `sha256sum` or
  `Get-FileHash`. The ID also distinguishes different names containing identical bytes. For an unsafe
  or unreadable entry without a digest, check directory entries and permissions.
- After review, retry one exact revision with
  `python -m metroliza.app.cli job retry /work/job.json --item ID`.
  Copy the full item ID from `inspect`. A replacement starts its own stability
  period. A retry of the old revision cannot approve the replacement.
  Retry observes the inbox but processes only the selected item. If the result
  is `retry_input_changed`, inspect again and let the replacement stabilize.
- To acknowledge a terminal item and remove it from the queue, run
  `python -m metroliza.app.cli job dismiss /work/job.json --item ID --json`.
  This works for failed (including missing), quarantined, generated and skipped
  items, even while paused or disabled. It leaves all inputs, outputs and database
  rows intact. It records the previous item under `dismissed` in a new run manifest.
  A dismissed revision still in the inbox stays ignored until a scan sees it
  absent or replaced. To submit it again, move it out, run one scan and put it
  back. A dismissed missing file can be submitted again immediately. A waiting
  or processing item must reach a terminal state first.

## What requires human review

Only direct children are considered. Stage files elsewhere and move complete
files into the inbox. Two observations must agree on identity, size, timestamps
and SHA-256 for the configured interval. A producer can pause longer than that
interval. Choose an interval longer than expected pauses. The job checks content
again during preflight and import. Limit the inbox to 256 entries and each file to
64 MiB. Subdirectories, links and oversize inputs require review. The queue holds up to
512 outstanding entries, including missing files. An over-limit scan fails
without processing a truncated list. Pause the job, inspect and dismiss reviewed
terminal or missing entries, then resume and run again. Dismissal needs no scan
or free queue slot. Dismissed items do not count toward the queue limit.
The 256-entry inbox limit still counts physical files. Archive enough files
outside the inbox before resuming.

Quarantine is a **state**. Originals are never moved or deleted. Unsupported,
ambiguous and unreadable reports and detected metadata conflicts need human
review in [Parsing](parsing.md). Resolve conflicts, missing metadata and parser
choices there. Failed and quarantined versions stay held until explicit retry,
dismissal or replacement. A second failed processing attempt for the same revision moves
it into quarantine. Use these recovery steps, or dismiss a terminal item after review.

| Result or reason | Recovery |
| --- | --- |
| `missing` | Restore the exact file and retry, or dismiss the missing item after archiving it. |
| Unsupported, unreadable, unsafe, ambiguous, changed or conflicting input | Correct the source or its permissions. Retry an unchanged version or run again to observe a replacement. |
| `processing_failed`, `import_failed`, `missing_import` | Check source stability, report metadata and the approved database. Restore a verified backup if needed, then retry. |
| `publication_failed`, `checkpoint_failed` | Check available space, output permissions and analysis limits. Close applications holding the output or state files. Retry the item. |
| `output_conflict` | Restore the verified original HTML or move the conflicting copy aside and retry to regenerate it. Dismiss an intentionally archived result. |
| `scan_or_store_failed` | Check both limits above, permissions, schema version and orphan SQLite sidecars. Restore a consistent store, then run again. Never remove sidecars to force a scan. |
| `invalid` or `error` | Verify the command, definition, item ID, permissions and configuration binding. Stop the timer and restore a verified backup for damaged state. Inspect before running again. |

The preset uses light metadata, imports by content without replacing accepted
reports, and creates a standalone HTML table for each digest. The table gives
count, mean, sample standard deviation, minimum and maximum by characteristic
header, axis, nominal and tolerances within one report. A dash means sample
standard deviation is unavailable. Review identity, units, grouping and missing
metadata before using results. No capability or production acceptance decision is
made. Empty, nonfinite or over-10,000-row selections and outputs over 2 MiB fail.
An import can succeed even when analysis or publication fails.

### Reproduce a single report from a closed database

The job and `analyze-reports-db` use the same analysis service. To check a result,
save the following as `selection.json`, replacing the placeholder with the
64 lowercase hexadecimal characters of the item's input SHA-256.

```json
{"version": 1, "preset": "cmm-descriptive-v1", "source_sha256": "<input SHA-256>"}
```

Use a [closed Reports snapshot](main_window.md#analyze-a-closed-reports-database-from-the-command-line)
and run `python -m metroliza.app.cli analyze-reports-db reports.sqlite selection.json --json`.
The default summary has scope `single_report` and status `descriptive_only`.
Add `--include-statistics` for the descriptive values. Add `--include-measurements`
only in a private environment to disclose rows and group labels. No comparison
groups are required for this preset.

## Evidence, recovery and retention

Each started run writes `run-<run_id>.json` in the output directory. Version 1
records application version, preset, configuration SHA-256, UTC start in Unix
seconds, trigger and item results. Each item reports its state separately from
its import disposition. Later scans show `skipped` for an unchanged result
and preserve its original import disposition. The `superseded` list names queued item IDs replaced
by new content at the same name. An interrupted or retried publication that
finds its import in the database uses `recovered`. Check the artifact name and SHA-256 before use. An HTML
file is named `cmm-descriptive-v1-<input SHA-256>.html`. Identical output may be
reused. A different existing file is preserved. For `output_conflict`, inspect and
archive the existing file elsewhere before retrying. Keep outputs private. They
can contain sensitive statistics. When local analysis history is enabled,
`history_id` links to a private receipt under `.metroliza-job/history` containing
local paths. Disabling optional history leaves the required job manifests intact.

Read the JSON status even on exit 0 (including waiting, paused, disabled and
not due). Exit 2 means invalid, busy or failed, 3 means partial, 1 means an
unexpected error and 130 means interrupted. Inspect failures before retrying.
A busy result means another invocation holds a lock. Let it finish. After an
interruption restore access and run again. The runner finalizes the previous
manifest and checks the store for a committed fingerprint before resuming.
If state or a manifest is damaged, stop the timer and restore a verified backup.
Never delete a live lock or reset the queue to force progress.

Retain manifests, receipts, quarantined originals, queue and results until a
human archives them. **Dismiss a quarantined item before archiving its input**,
or dismiss the missing item on the next scan. **Dismiss a completed item before
moving its HTML if you leave the input in the inbox.** Otherwise the next scan
reports `output_conflict`. Dismiss that failure to keep the result archived,
or retry to regenerate it. Retain the dismissal manifest as the audit record.
Monitor free space. There is no separate job log or automatic purge. Archive completed run files under your local retention policy.
Temporary files are cleaned on normal exit. Inspect leftover `.job-*` files after
an abrupt shutdown only while the job is stopped. On replay the job removes
a stale publication link only when it matches the temporary naming pattern
and points to the same file as the published result. Preserve the private state,
locks and SQLite files together when backing up a stopped job.
