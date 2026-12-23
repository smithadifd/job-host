# Changelog

## Unreleased

- **Security: keep the telemetry push token out of curl's arguments.** Both
  telemetry pushes in `launchd-kit` (the run line and the failure trace) put
  `SEROTINE_INGEST_TOKEN` on curl's command line, so any local process could
  read it from the process list while curl ran. curl now reads the
  `Authorization` header from a file descriptor, and the request body still
  arrives on stdin. Reading a header from a file needs curl 7.55.0 or newer;
  an older curl cannot send the token, so pushes from it would not be
  authorized.
- A push token that holds a line break is never sent, because it would split
  the header. The run line stays in the spool, the trace is logged as
  `http 000`, and the job's result is unchanged.
- **Bound `lk_notify_strict`.** It ran the notifier with no time limit, so a
  stuck notifier held its job, and the job's single-run lock, until someone
  killed it. It now uses the same limit as `lk_notify`
  (`LK_NOTIFY_TIMEOUT_SECS`, default 300 seconds). A timeout logs an
  "exceeded" line and returns non-zero, so a job that writes a marker only
  after a successful post does not write it. The limit must be a whole number
  of seconds: with a value such as `300s`, `lk_notify_strict` returns non-zero,
  says why and posts nothing.

Jobs that push telemetry should upgrade once this is released. Consider
replacing a token that was used on a machine with other local users.

## 0.2.0 — 2026-12-02

- Resolve notifier `notify.json` from `harness-core` first, with a
  `claude-toolkit` fallback for one release. A broken primary file or an
  unusable primary directory still refuses instead of using the old copy.
  Use shell-only ancestor checks, without requiring Python for notifications.
- Replace checkout-specific documentation and comment references with install
  roots, configuration variables and direct explanations. Runtime defaults
  and executable code are unchanged.
- Keep the lock-contention test's winner running until every loser exits.
  A delayed contender can no longer outlast a fixed sleep and appear to
  violate mutual exclusion through a legitimate later acquisition.
- Add an opt-in `agy` telemetry provider adapter, and harden its input
  decoding so a non-UTF-8 provider file yields no usage row instead of
  raising.

Upgrade with `v0.2.0`.

## 0.1.2 — 2026-11-27

Explicit Connect configuration for `op://` webhook resolution and corrected
notifier timeout headroom documentation. Plaintext webhook URLs are unchanged.

- **Breaking: `op://` webhooks require `OP_CONNECT_HOST`.** Callers must set
  `OP_CONNECT_HOST`; an unset or empty value makes the notifier refuse with
  exit `1` before any Connect resolver or `op` call. Plaintext webhook URLs
  are unchanged.

Upgrade with `v0.1.2`.
Callers of `op://` webhooks must set `OP_CONNECT_HOST` before upgrading.

## 0.1.1 — 2026-11-27

A handle-free telemetry schema id and documentation that describes the code
directly. Runtime behaviour, run records and test expectations are unchanged.

- **Telemetry schema id.** `serotine-run-v1.schema.json` now carries the
  `$id` `urn:serotine:run:v1` instead of a repository URL. The validator
  treats `$id` as an annotation, so every record that validated before still
  validates.
- **Continuation contract citation.** The launchd-kit README cites the
  continuation contract without a private path.
- **Documentation and comments.** Reword documentation and comments to describe
  scheduled jobs, telemetry and input contracts directly. Refresh member blob
  pins to record these leaf-local comment and documentation edits after the
  carve; future carves must preserve them.
- **Kit version.** `launchd-kit/VERSION` reads `0.1.1`, so the kit line a run
  logs names this release.

Upgrade with `v0.1.1`.

## Initial carve

Carved 62 vendored files from commit `d74803c9a85a43ee83d4278bb0e04292d952c788`, preserving member bytes
and recording member paths in `.job-host-manifest`. All members are mode 0644.
The initial manifest is file-level; no folder is claimed in full.
