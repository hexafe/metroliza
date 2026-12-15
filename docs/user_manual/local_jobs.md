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
python -m metroliza.app.local_jobs run /work/job.json
python -m metroliza.app.local_jobs inspect /work/job.json
python -m metroliza.app.local_jobs tick /work/job.json
```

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
- Use `inspect` to see mode, active run and item IDs, input SHA-256, disposition
  and reason. Match the hash locally with `sha256sum` or `Get-FileHash`. The ID
  also distinguishes different names containing identical bytes. For an unsafe
  or unreadable entry without a digest, check directory entries and permissions.
- After review, retry one exact revision with
  `python -m metroliza.app.local_jobs retry /work/job.json --item ID`.
  Copy the full item ID from `inspect`. A replacement starts its own stability
  period. A retry of the old revision cannot approve the replacement.
  Retry observes the inbox but processes only the selected item.

## What requires human review

Only direct children are considered. Stage files elsewhere and move complete
files into the inbox. Two observations must agree on identity, size, timestamps
and SHA-256 for the configured interval. A producer can pause longer than that
interval. Choose an interval longer than expected pauses. The job checks content
again during preflight and import. Limit the inbox to 256 entries and each file to
64 MiB. Subdirectories, links and oversize inputs require review. Keep the queue
below 512 outstanding entries, including missing files. An over-limit scan fails
without processing a truncated list.

Quarantine is a **state**. Originals are never moved or deleted. Unsupported,
ambiguous and unreadable reports and detected metadata conflicts need human
review in [Parsing](parsing.md). Resolve conflicts, missing metadata and parser
choices there. Failed and quarantined versions stay held until explicit retry or
replacement. A second failed processing attempt for the same revision moves
it into quarantine. Missing queued files remain visible. Restore the exact file and retry.
Review `scan_or_store_failed` for capacity, permissions, a non-current database or
orphan SQLite sidecars. Do not remove sidecars to make a run proceed.

The preset uses light metadata, imports by content without replacing accepted
reports, and creates a standalone HTML table for each digest. The table gives
count, mean, sample standard deviation, minimum and maximum by characteristic
header, axis, nominal and tolerances within one report. A dash means sample
standard deviation is unavailable. Review identity, units, grouping and missing
metadata before using results. No capability or production acceptance decision is
made. Empty, nonfinite or over-10,000-row selections and outputs over 2 MiB fail.
An import can succeed even when analysis or publication fails.

## Evidence, recovery and retention

Each started run writes `run-<run_id>.json` in the output directory. Version 1
records application version, preset, configuration SHA-256, UTC start in Unix
seconds, trigger and item results. Each item reports its state separately from
its import disposition. The `superseded` list names queued item IDs replaced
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
human archives them. Monitor free space. There is no separate job log or
automatic purge. Archive completed run files under your local retention policy.
Temporary files are cleaned on normal exit. Inspect leftover `.job-*` files after
an abrupt shutdown only while the job is stopped. Preserve the private state,
locks and SQLite files together when backing up a stopped job.
