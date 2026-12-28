"""Written pytest report samples exercise counts and fail-closed job status."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('suite_report', ROOT / 'scripts/ci/suite_report.py')
reporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporter)


def feed(report, events):
    for hook, sample in events:
        getattr(report, hook)(SimpleNamespace(**sample))


@pytest.mark.parametrize('events,counts', [
    ([('pytest_collectreport', {'nodeid': 'suite.py', 'outcome': 'skipped'})],
     'passed=0 failed=0 skipped=1'),
    ([('pytest_runtest_logreport', {'nodeid': 'suite.py::test_case', 'when': 'call', 'outcome': 'failed'})],
     'passed=0 failed=1 skipped=0'),
    ([('pytest_runtest_logreport', {'nodeid': 'suite.py::test_case', 'when': 'call', 'outcome': 'passed'})],
     'passed=1 failed=0 skipped=0'),
    ([('pytest_runtest_logreport', {'nodeid': 'suite.py::test_case', 'when': 'setup', 'outcome': 'skipped'})],
     'passed=0 failed=0 skipped=1'),
    ([('pytest_runtest_logreport', {'nodeid': 'suite.py::test_case', 'when': 'setup', 'outcome': 'failed'})],
     'passed=0 failed=1 skipped=0'),
    ([('pytest_collectreport', {'nodeid': 'suite.py', 'outcome': 'failed'})],
     'passed=0 failed=1 skipped=0'),
])
def test_written_results(events, counts, capsys):
    report = reporter.SuiteReport(['suite.py'])
    feed(report, events)
    assert report.emit(), 'a recorded file was treated as missing'
    assert capsys.readouterr().out == f'suite.py: {counts}\n', 'incorrect per-file counts'


def test_phases_and_subtests_count_each_case_once_and_keep_failures(capsys):
    report = reporter.SuiteReport(['suite.py'])
    events = [
        ('pytest_collectreport', {'nodeid': 'suite.py', 'outcome': 'passed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::first', 'when': 'setup', 'outcome': 'passed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::first', 'when': 'call', 'outcome': 'passed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::first', 'when': 'teardown', 'outcome': 'failed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::second', 'when': 'call', 'outcome': 'failed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::second', 'when': 'call', 'outcome': 'passed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::second', 'when': 'teardown', 'outcome': 'passed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::third', 'when': 'setup', 'outcome': 'passed'}),
        ('pytest_runtest_logreport', {'nodeid': 'suite.py::third', 'when': 'call', 'outcome': 'passed'}),
    ]
    feed(report, events)
    assert report.emit()
    assert capsys.readouterr().out == 'suite.py: passed=1 failed=2 skipped=0\n', 'phases hid or duplicated test results'


def test_named_file_without_result_fails_even_after_successful_collection(monkeypatch, capsys):
    def sample_run(args, plugins):
        feed(plugins[0], [
            ('pytest_collectreport', {'nodeid': 'missing.py', 'outcome': 'passed'}),
            ('pytest_runtest_logreport', {'nodeid': 'other.py::test_case', 'when': 'call', 'outcome': 'passed'}),
        ])
        return 0

    monkeypatch.setattr(pytest, 'main', sample_run)
    assert reporter.run_python(['missing.py']) == 1, 'a named file with no result passed the job'
    assert capsys.readouterr().out == 'missing.py: passed=0 failed=0 skipped=0 result=missing\n'


@pytest.mark.parametrize('status', [1, 2, 3, 4, 5])
def test_red_runner_status_is_preserved_and_report_is_printed(status, monkeypatch, capsys):
    def sample_run(args, plugins):
        feed(plugins[0], [('pytest_runtest_logreport', {
            'nodeid': 'suite.py::test_case', 'when': 'call', 'outcome': 'failed',
        })])
        return status

    monkeypatch.setattr(pytest, 'main', sample_run)
    assert reporter.run_python(['suite.py']) == status, 'a red suite became green or lost its exit status'
    assert capsys.readouterr().out == 'suite.py: passed=0 failed=1 skipped=0\n', 'a red suite lost its report'


def test_directory_inventory_and_pytest_root_are_resolved_per_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / 'suites'
    directory.mkdir()
    for name in ('test_first.py', 'second_test.py', 'helper.py'):
        (directory / name).touch()

    def sample_run(args, plugins):
        report = plugins[0]
        report.pytest_configure(SimpleNamespace(rootpath=directory))
        feed(report, [
            ('pytest_runtest_logreport', {'nodeid': 'test_first.py::test_case', 'when': 'call', 'outcome': 'passed'}),
            ('pytest_collectreport', {'nodeid': 'second_test.py', 'outcome': 'skipped'}),
        ])
        return 0

    monkeypatch.setattr(pytest, 'main', sample_run)
    assert reporter.run_python(['suites']) == 0, 'directory results did not bind to pytest root'
    assert capsys.readouterr().out == (
        'suites/second_test.py: passed=0 failed=0 skipped=1\n'
        'suites/test_first.py: passed=1 failed=0 skipped=0\n'
    ), 'directory inventory lost a test file or included a helper'


def test_empty_directory_is_not_proof(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path('empty').mkdir()
    monkeypatch.setattr(pytest, 'main', lambda *args, **kwargs: 0)
    assert reporter.run_python(['empty']) == 1, 'an empty suite directory passed without results'
    assert capsys.readouterr().out == 'empty: passed=0 failed=0 skipped=0 result=missing\n'


@pytest.mark.parametrize('status', [0, 7])
def test_shell_command_proof_preserves_exit_status(status, monkeypatch, capsys):
    monkeypatch.setattr(reporter.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(returncode=status))
    assert reporter.run_shell(['suite.sh']) == status, 'shell failure became green'
    assert capsys.readouterr().out == (
        f'suite.sh: passed=0 failed={int(status != 0)} skipped=0 command=bash exit={status}\n'
    ), 'shell command proof invented passed cases or lost failure'
