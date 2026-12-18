# job-host

A roost is where scheduled jobs settle between runs.

Shell helpers for scheduled jobs: locking, bounded execution, secret resolution
and telemetry transport. The carved tree contains 62 vendored files.
See `job-host/README.md` for the library API and `job-host/BOUNDARY.md` for its
integration boundary; both are in a clone of this repository and in an
installed copy.

## Install

There is no package to install: `install.sh`, at the top of a clone of this
repository, copies the two library folders (`job-host` and `launchd-kit`) into
a folder you name. You need `git` and `bash`.

1. Pick the release tag. This command prints the newest one (it needs the
   network):

   ```sh
   git ls-remote --tags --refs --sort=-v:refname https://github.com/smithadifd/job-host.git 'v*' | sed -n '1s|.*refs/tags/||p'
   ```

2. Clone the repository at that tag, with the tag where `vX.Y.Z` is. Git
   notes that the checkout is a "detached HEAD"; that is what a tag checkout
   is.

   ```sh
   git clone --branch vX.Y.Z https://github.com/smithadifd/job-host.git job-host-vX.Y.Z
   ```

3. Set `JOB_HOST_ROOT` to an installation folder that does not exist yet,
   inside a folder that does (the installer makes only the last folder), and
   run the installer from the clone:

   ```sh
   export JOB_HOST_ROOT="$HOME/job-host"
   bash job-host-vX.Y.Z/install.sh "$JOB_HOST_ROOT"
   ```

   It prints `installed libraries in <folder>; no jobs activated`. A folder
   that already exists is refused (`install: destination already exists`,
   exit 2), and nothing is written outside the folder it makes.

The clone is needed only to run the installer; delete it afterwards if you
like.

## Use

Source `"$JOB_HOST_ROOT/job-host/host.sh"` from a Bash job.
All vendored files deliberately retain mode 0644; invoke scripts through their
interpreter. The example plist is data: edit its command and schedule before
loading it yourself. Installation never loads a job or changes shell startup.

## Upgrade, roll back and uninstall

The installer never writes into a folder that exists, so moving to another
tag, newer or older, is a fresh install beside the old one: clone that tag,
run its `install.sh` into a new folder, point your jobs' `source` line (or
`JOB_HOST_ROOT`) at the new folder, and delete the old folder once no job
sources it.

To uninstall, stop any scheduled job you loaded yourself that sources the
library, take out its `source` line, then delete the installation folder and
the clone. The installer wrote nothing else: it loads no job and changes no
shell startup file.

## Provenance

This tree was carved from commit `d74803c9a85a43ee83d4278bb0e04292d952c788`. `.job-host-manifest` lists only
vendored members. `VENDORING.md` records the initial byte comparisons and the
leaf-local comment and documentation edits that later member pins preserve.
Repository docs, installer, workflow and example plist are not vendored members.
