# Report-only harness retention inventory

`retention.py` is a standalone Python 3 example, not an AI recipe. It only
prints a JSON inventory to stdout. It has no apply, delete, dry-run, output-file
or installation option. Unknown options (including abbreviations) exit 2.
Nothing here loads a job, changes producer launchers or authorizes cleanup.
The previous deletion proposal is superseded: deletion needs a separately
approved producer namespace, consumer coordination and complete holder evidence.

## Inputs and trust boundary

Invoke with `python3 -B retention.py --config /absolute/config.json`.
`--cutoff INTEGER` optionally supplies one nonnegative UTC epoch-seconds cutoff;
otherwise one `int(time.time())` is captured for the entire report. No environment
variables, working-directory discovery or implicit system-temp roots are used.

The config is a UTF-8 JSON object with exactly these version-1 fields. Example
only: replace the device/inode numbers and ownership identity with real external
creation-time records before use. The inventory does not create those records.

```json
{
  "version": 1,
  "roots": [
    {"path": "/srv/harness/scratch", "kind": "scratch", "device": 1, "inode": 100}
  ],
  "protected_roots": ["/srv/harness/worktrees", "/srv/harness/receipts", "/srv/harness/seats"],
  "ownership": [
    {"root": "/srv/harness/scratch", "name": "build-cache", "device": 1,
     "inode": 101, "created": 1800000000, "creator_pid": 123,
     "creator_start": "linux:456"}
  ]
}
```

Accepted grammar:

- Field names and `pytest` / `scratch` kinds are exact and case-sensitive.
  Extra/missing fields refuse as `fields`; JSON duplicate keys refuse as
  `duplicate-field`. JSON whitespace is insignificant; bullets and fences are
  not JSON and refuse. Lists must be arrays, never null or objects.
- Version is integer 1 (`version` on mismatch). All integer metadata excludes
  booleans. Device, creation time and cutoff are nonnegative; inode and PID are
  positive (`integer` on mismatch). Times are integer UTC epoch seconds, not
  floating point, filesystem mtime, local time or ISO strings.
- Paths must be absolute, lexically normalized POSIX paths with no NUL,
  double leading slash, trailing slash (except `/`), `.` or `..`
  (`canonical-path`). Every directory component is subsequently opened with
  no-follow/directory flags, never resolved through symlinks.
- Roots contain exactly `path kind device inode`; duplicate paths refuse as
  `duplicate-root`; any ancestor/descendant relationship refuses as
  `root-overlap`. Protected paths are canonical strings; duplicates refuse as
  `duplicate-protected-root`. Either-direction overlap with an inventory root
  refuses as `protected-overlap`, before inventory. Declare **all** worktrees,
  receipt stores and seat folders, including custom names, as protected roots.
- Ownership objects contain exactly the eight fields shown. `root` must name
  a declared root (`ownership-root`). Names are single nonempty components,
  not `.` / `..`, slash-containing or NUL-containing (`child-name`). Pytest
  names are exactly `pytest-0` or `pytest-[1-9][0-9]*` (`pytest-name`);
  `pytest-01`, `Pytest-1`, `pytest-1 ` and `pytest-1/` are not accepted.
  Duplicate `(root, name)` records refuse as `duplicate-ownership`.
- Start identities are exactly `linux:DECIMAL_TICKS` (field 22 of Linux proc
  stat, since boot) or `darwin:DECIMAL_SECONDS:DECIMAL_MICROSECONDS`
  (kernel process start timeval). Other spellings refuse as `creator-start`.
  The Darwin syntax records provenance but does not provide supported holder
  coverage. Linux cannot treat a Darwin start identity as complete evidence.

Config errors print `config-refused: REASON` on stderr and exit 2 before root
inventory. Filesystem/JSON decoding errors include the underlying diagnostic.
The config itself must be a regular file opened without symlink components.
Missing roots and empty roots/ownership are legal, not implicit permission to
scan elsewhere. External producers own the authenticity and durability of
creation-time records. Editing a record cannot establish historical ownership;
mtime is never substituted as provenance.

## Classification

Roots and direct children are ordered lexically. Unknown direct children are
reported without searching their trees. Root and candidate device/inode pairs
must match the declarations. No symlink or cross-device tree is traversed.
Known protected component names (`.git`, `.seat`, `receipts`, `receipt-store`,
`seats`, `worktrees`) stop inspection; root-level markers retain the root without
recursive inventory. A marker inside an owned candidate retains that candidate.
This is additional protection, not a substitute for protected declarations.
File contents and worktree metadata contents are never read.

For pytest, rank **all identity-matched canonical recorded directories** by
`(created, numeric suffix)`, descending, and protect the newest three before
checking older entries' safety. Unsafe, live and unproven extras remain retained
without displacing those three. There may be more than three retained folders.
Scratch must be **strictly older than 86,400 seconds**; the exact boundary and
future creation times retain. Recorded-but-missing children also appear.

Before eligibility, recursively measure metadata descriptor-relative, inspect
holder evidence, then repeat the metadata measurement and re-open the root
through its no-follow chain. Identity, mode, size, link count, mtime, ctime and
allocated-block changes retain; atime is deliberately ignored. Replacement,
rename, unreadability, special files, symlink descendants and protected content
never produce a partial byte estimate. Writers of roots, candidate directories,
files, ownership config and process state may act concurrently. Observed changes
retain; a later writer/opener is always possible. Reruns inventory fresh state;
there is no checkpoint or irreversible step to replay.

## Holder evidence and supported coverage

Only conventional Linux kernel procfs has a complete-evidence path. Every visible
process and every thread is inspected for cwd, root, executable, open descriptors
(including directory descriptors), fdinfo inode references and mapped-file
device/inode references from maps. Literal reference paths are compared before
interpreting a trailing ` (deleted)` kernel suffix, so a real name with that suffix
still retains. Kernel references are read with `readlink`, not followed. These
procfs records are OS metadata, not candidate file contents. Inode-only fdinfo
comparisons are deliberately conservative across devices.

Fdinfo supports unique scalar `pos`, `flags`, `mnt_id` and `ino` fields, with a
required decimal `ino`, plus every repeated Linux `inotify` watch line. Watch
fields are hexadecimal `wd`, `ino`, `sdev`, `mask`, `ignored_mask`, optionally
followed by `fhandle-bytes`, `fhandle-type`, `f_handle` with a matching handle
length. A no-fhandle line may end immediately after `ignored_mask` or with
exactly one ASCII space before the newline, as emitted by the Linux kernel.
Tabs, multiple trailing spaces and trailing spaces after a handle are not
accepted; no whitespace normalization is applied.
Each watch inode is checked, including directory watches; it is not the
top-level anonymous-descriptor inode. Missing/malformed watch fields, duplicate
scalar fields and other descriptor-specific representations (including
unsupported watch types) make coverage incomplete, never clear.
A matching creator PID **and** kernel start identity retains as `creator-live`;
a reused PID/start mismatch alone does not prove the creator remains alive.
Distinct holders retain independently of that mismatch.

Coverage requires an actual `proc` mount at `/proc`, no overmounts below it,
stable process/thread enumerations, stable start identities and readable evidence
for every enumerated thread. Visible task count must match the system-wide Linux
`nr_threads` denominator from `/proc/loadavg` both before and after inspection.
This prevents a filtered/partial PID namespace from silently proving absence.
Permissions, hidepid, thread/process churn, missing inode evidence, namespace
filtering, bind-mounted/virtualized proc metadata or unrecognized evidence retain
as `holder-evidence-incomplete`. No privilege escalation is attempted. The
inventory's transient self-enumeration descriptors may disappear; other missing
descriptors retain. A positive live holder can be reported even with incomplete
coverage. macOS and other OSes always retain for incomplete holder evidence;
`lsof` is not claimed to prove complete cwd/descriptor/mapping coverage.

Even `proven-eligible` means only **observed policy eligibility at this snapshot**.
It is not deletion clearance, coordination with consumers or proof that no later
opener can exist. This report must never be used as a deletion authorization.

## Output and byte units

Success exits 0 and prints one JSON object, followed by a newline. Object keys
are sorted; JSON escapes path characters. Fields are `version`, `cutoff`,
`byte_unit` and `roots`. Each root contains `path`, `kind`, `reason`, `candidates`,
`eligible_count`, `retained_count`, `retained_reasons`,
`potentially_reclaimable_bytes` and `unknown_bytes_count`. Root failure appears
as its reason even when no children could be enumerated; an empty list is not
proof the unavailable root is empty.

Candidate fields: `name`, `path`, `class` (`proven-eligible` or `retained`),
`reason`, `bytes` (integer or null) and `age_seconds` (integer or null). Recorded
age uses creation time; unrecorded age uses readable direct-child mtime for
information only. It is not proof of age or ownership. Negative age means future.
No holder path, process command or private file content is printed.

Reasons are `policy-eligible`, `ownership-missing`, `newest-three`,
`age-boundary`, `future-creation`, `candidate-unavailable`, `root-unavailable`,
`root-identity-changed`, `identity-changed`, `not-directory`, `cross-device`,
`symlink`, `symlink-descendant`, `protected-content`, `special-file`,
`unreadable-tree`, `creator-live`, `live-holder`, `holder-evidence-incomplete`.
The root success reason is `ok`. Retained estimates are null, never fabricated
zero. The root byte total sums eligible estimates only, with unknown counts
reported separately.

Bytes mean regular-file `st_blocks * 512`, not logical file size or directory
metadata. Sparse holes are excluded. Regular file device/inode identities are
deduplicated; **all multiply-linked files are excluded** because outside links
cannot be ruled out. This intentionally underestimates internal hard links.
Compression, reflinks, snapshots, open-but-unlinked files, filesystem metadata
and future writers mean no guaranteed disk savings are claimed. The program
requests no filesystem writes: no locks, temp files, logs or report files. Reads
may update atime; zero mutation is not an atime guarantee. Use `python3 -B` to
avoid interpreter bytecode caches when importing the example elsewhere.

## Future daily report-only invocation

A future scheduler could invoke the following daily, with existing trusted
records and stdout captured by its own reporting system:

```text
0 3 * * * /usr/bin/python3 -B /opt/examples/harness-retention/retention.py --config /etc/harness-retention.json
```

This is documentation only. No schedule, wrapper, plist, settings, log cleanup,
old-version cleanup, lane relocation or real cleanup is installed or performed.

## Verification

`python3 -B -m pytest -q -p no:cacheprovider tests/test_harness_retention.py`
uses isolated declared roots, sibling sentinels, a synchronized distinct process,
OS-metadata boundary fixtures and real CLI invocations. Native macOS proves the
conservative unsupported-coverage path; deterministic Linux metadata fixtures
exercise complete/incomplete coverage without scanning a real temp root. The
existing Publication gate suites discover these tests automatically.
