#!/usr/bin/env python3
"""Run suites and print per-file counts without weakening the runner's status.

Python suites use pytest's structured reports, not parsed terminal output.
One node ID counts once, including unittest subtests; failure beats skip,
and skip beats pass across setup/call/teardown. A skipped module counts as
one skipped collection result, never a passed test. Named files without any
result fail closed. Directories use pytest's default test filename patterns.
Shell suites retain their bash command and report its exit status, not cases.

Output grammar (display only; no checker consumes it):
  PATH: passed=N failed=N skipped=N [result=missing]
  PATH: passed=0 failed=N skipped=0 command=bash exit=N
Counts and exit statuses are decimal integers; PATH is the named file path.
Each invocation owns its in-memory results; no shared report files or cached
proofs are read. Reruns execute the suites again. No publication step occurs.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import subprocess


class SuiteReport:
    def __init__(self, files):
        self.files = {Path(file).resolve(): str(Path(file)) for file in files}
        self.results = {file: {} for file in self.files}
        self.root = Path.cwd()

    def pytest_configure(self, config):
        self.root = config.rootpath

    def record(self, report):
        file = (self.root / report.nodeid.split('::', 1)[0]).resolve()
        if file not in self.results:
            return
        results = self.results[file]
        priority = {'passed': 0, 'skipped': 1, 'failed': 2}
        previous = results.get(report.nodeid, 'passed')
        results[report.nodeid] = max(previous, report.outcome, key=priority.__getitem__)

    def pytest_collectreport(self, report):
        if report.outcome != 'passed':
            self.record(report)

    def pytest_runtest_logreport(self, report):
        if report.when == 'call' or report.outcome != 'passed':
            self.record(report)

    def emit(self):
        complete = True
        for file, label in self.files.items():
            counts = Counter(self.results[file].values())
            missing = not self.results[file]
            suffix = ' result=missing' if missing else ''
            print(f'{label}: passed={counts["passed"]} failed={counts["failed"]} '
                  f'skipped={counts["skipped"]}{suffix}', flush=True)
            complete = complete and not missing
        return complete


def test_files(paths):
    files = []
    for name in paths:
        path = Path(name)
        if path.is_dir():
            found = sorted(file for file in path.rglob('*.py')
                           if file.name.startswith('test_') or file.name.endswith('_test.py'))
            files.extend(found or [path])
        else:
            files.append(path)
    return files


def run_python(paths):
    import pytest

    report = SuiteReport(test_files(paths))
    status = pytest.main(['-q', '-p', 'no:cacheprovider', *paths], plugins=[report])
    complete = report.emit()
    return int(status) if status else int(not complete)


def run_shell(paths):
    status = 0
    for path in paths:
        result = subprocess.run(['bash', path], check=False)
        print(f'{path}: passed=0 failed={int(result.returncode != 0)} skipped=0 '
              f'command=bash exit={result.returncode}', flush=True)
        status = status or result.returncode
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runner', choices=['pytest', 'shell'])
    parser.add_argument('paths', nargs='+')
    args = parser.parse_args()
    return run_python(args.paths) if args.runner == 'pytest' else run_shell(args.paths)


if __name__ == '__main__':
    raise SystemExit(main())
