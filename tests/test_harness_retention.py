"""Isolated report-only inventory contracts; no system-temp inventory."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'examples/harness-retention/retention.py'
NOW = 2_000_000_000


def module():
    spec = importlib.util.spec_from_file_location('retention', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture(tmp_path, kind='scratch', count=1):
    root = tmp_path / 'inventory'
    root.mkdir()
    records = []
    for n in range(count):
        child = root / (f'pytest-{n}' if kind == 'pytest' else f'owned-{n}')
        child.mkdir()
        (child / 'data').write_bytes(b'payload')
        info = child.stat()
        records.append(dict(root=str(root), name=child.name, device=info.st_dev,
                            inode=info.st_ino, created=NOW - 100_000 + n,
                            creator_pid=999_999_999, creator_start='linux:1'))
    info = root.stat()
    config = dict(version=1, roots=[dict(path=str(root), kind=kind,
                  device=info.st_dev, inode=info.st_ino)], protected_roots=[], ownership=records)
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(config))
    return path, config, root


def invoke(mod, config, evidence='clear', cutoff=NOW):
    out = io.StringIO()
    with mock.patch.object(mod, 'holder_evidence', return_value=evidence), contextlib.redirect_stdout(out):
        code = mod.main(['--config', str(config), '--cutoff', str(cutoff)])
    assert code == 0, out.getvalue()
    return json.loads(out.getvalue())


def save(path, config):
    path.write_text(json.dumps(config))


def test_cli_report_and_mutation_rejection(tmp_path):
    path, _, root = fixture(tmp_path)
    before = snapshot(tmp_path)
    run = subprocess.run([sys.executable, '-B', str(SCRIPT), '--config', str(path),
                          '--cutoff', str(NOW)], text=True, capture_output=True)
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report['cutoff'] == NOW
    assert report['roots'][0]['candidates'][0]['path'] == str(root / 'owned-0')
    assert report['roots'][0]['candidates'][0]['class'] in ('proven-eligible', 'retained')
    for option in ('--apply', '--delete', '--dry-run', '--report-file'):
        bad = subprocess.run([sys.executable, '-B', str(SCRIPT), '--config', str(path), option],
                             text=True, capture_output=True)
        assert bad.returncode == 2 and 'unrecognized arguments' in bad.stderr
    assert snapshot(tmp_path) == before, 'inventory requested filesystem changes'


def snapshot(root):
    result = {}
    for p in [root, *sorted(root.rglob('*'))]:
        s = p.lstat()
        result[str(p)] = (s.st_mode, s.st_dev, s.st_ino, s.st_size, s.st_nlink,
                          s.st_mtime_ns, s.st_ctime_ns,
                          os.readlink(p) if p.is_symlink() else None)
    return result


def test_missing_ownership_retains_without_search(tmp_path):
    path, cfg, root = fixture(tmp_path)
    cfg['ownership'] = []
    (root / 'owned-0' / 'private').mkdir()
    save(path, cfg)
    mod = module()
    with mock.patch.object(mod, 'measure', side_effect=AssertionError('unowned tree traversed')):
        item = invoke(mod, path)['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == 'ownership-missing', item
    assert item['bytes'] is None and item['age_seconds'] is not None


def test_newest_three_rank_before_safety(tmp_path):
    path, _, root = fixture(tmp_path, 'pytest', 5)
    (root / 'pytest-4' / 'link').symlink_to(tmp_path / 'outside')
    report = invoke(module(), path)
    rows = {x['name']: x for x in report['roots'][0]['candidates']}
    assert [rows[f'pytest-{n}']['reason'] for n in (2, 3, 4)] == ['newest-three'] * 3
    assert all(rows[f'pytest-{n}']['class'] == 'proven-eligible' for n in (0, 1))
    assert report['roots'][0]['eligible_count'] == 2


@pytest.mark.parametrize('age,reason', [(86401, 'policy-eligible'), (86400, 'age-boundary'),
                                        (86399, 'age-boundary'), (-1, 'future-creation')])
def test_scratch_age_boundary(tmp_path, age, reason):
    path, cfg, _ = fixture(tmp_path)
    cfg['ownership'][0]['created'] = NOW - age
    save(path, cfg)
    item = invoke(module(), path)['roots'][0]['candidates'][0]
    assert item['reason'] == reason, item
    assert (item['class'] == 'proven-eligible') == (age > 86400), item


@pytest.mark.parametrize('evidence', ['live-holder', 'creator-live', 'holder-evidence-incomplete'])
def test_live_and_incomplete_evidence_retains(tmp_path, evidence):
    path, _, _ = fixture(tmp_path)
    item = invoke(module(), path, evidence)['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == evidence, item


def test_symlink_never_exposes_outside_metadata(tmp_path):
    path, _, root = fixture(tmp_path)
    outside = tmp_path / 'sentinel'
    outside.mkdir()
    secret = outside / 'not-for-inventory'
    secret.write_bytes(b'x' * 12345)
    (root / 'alias').symlink_to(outside, target_is_directory=True)
    (root / 'owned-0' / 'link').symlink_to(outside, target_is_directory=True)
    before = snapshot(outside)
    rows = invoke(module(), path)['roots'][0]['candidates']
    assert all(x['class'] == 'retained' and x['bytes'] is None for x in rows), rows
    assert {x['reason'] for x in rows} == {'symlink', 'symlink-descendant'}, rows
    assert 'not-for-inventory' not in json.dumps(rows)
    assert snapshot(outside) == before


@pytest.mark.parametrize('change,reason', [
    ('version', 'version'), ('extra', 'fields'), ('boolean', 'integer'),
    ('duplicate', 'duplicate-ownership'), ('name', 'child-name'),
    ('pytest-name', 'pytest-name'), ('overlap', 'root-overlap'),
    ('protected', 'protected-overlap'), ('relative', 'canonical-path'),
    ('creator', 'creator-start'), ('duplicate-root', 'duplicate-root'),
])
def test_config_refuses_before_inventory(tmp_path, change, reason, capsys):
    path, cfg, root = fixture(tmp_path, 'pytest')
    if change == 'version': cfg['version'] = 2
    if change == 'extra': cfg['unknown'] = 1
    if change == 'boolean': cfg['ownership'][0]['created'] = True
    if change == 'duplicate': cfg['ownership'] *= 2
    if change == 'name': cfg['ownership'][0]['name'] = '../outside'
    if change == 'pytest-name': cfg['ownership'][0]['name'] = 'pytest-01'
    if change == 'overlap': cfg['roots'].append(dict(cfg['roots'][0], path=str(root / 'nested')))
    if change == 'protected': cfg['protected_roots'] = [str(root / 'receipts')]
    if change == 'relative': cfg['roots'][0]['path'] = 'relative'
    if change == 'creator': cfg['ownership'][0]['creator_start'] = '1'
    if change == 'duplicate-root': cfg['roots'] *= 2
    save(path, cfg)
    mod = module()
    with mock.patch.object(mod, 'inventory', side_effect=AssertionError('invalid config scanned')):
        assert mod.main(['--config', str(path)]) == 2
    assert reason in capsys.readouterr().err


def test_absent_and_changed_roots(tmp_path):
    path, cfg, root = fixture(tmp_path)
    mod = module()
    cfg['roots'][0]['inode'] += 1
    save(path, cfg)
    assert invoke(mod, path)['roots'][0]['reason'] == 'root-identity-changed'
    cfg['roots'][0]['path'] = str(tmp_path / 'absent')
    cfg['ownership'] = []
    save(path, cfg)
    assert invoke(mod, path)['roots'][0]['reason'] == 'root-unavailable'
    cfg['roots'] = []
    save(path, cfg)
    assert invoke(mod, path)['roots'] == []


def test_symlink_root_component_retains(tmp_path):
    path, cfg, root = fixture(tmp_path)
    alias = tmp_path / 'alias'
    alias.symlink_to(root, target_is_directory=True)
    cfg['roots'][0]['path'] = str(alias)
    cfg['ownership'] = []
    save(path, cfg)
    assert invoke(module(), path)['roots'][0]['reason'] == 'root-unavailable'


def test_identity_replacement_during_evidence(tmp_path):
    path, _, root = fixture(tmp_path)
    mod = module()
    def replace(*args):
        (root / 'owned-0').rename(root / 'moved')
        (root / 'owned-0').mkdir()
        return 'clear'
    out = io.StringIO()
    with mock.patch.object(mod, 'holder_evidence', side_effect=replace), contextlib.redirect_stdout(out):
        assert mod.main(['--config', str(path), '--cutoff', str(NOW)]) == 0
    item = json.loads(out.getvalue())['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == 'identity-changed', item
    assert item['bytes'] is None


def test_tree_change_during_evidence(tmp_path):
    path, _, root = fixture(tmp_path)
    mod = module()
    def change(*args):
        (root / 'owned-0' / 'data').write_bytes(b'changed')
        return 'clear'
    out = io.StringIO()
    with mock.patch.object(mod, 'holder_evidence', side_effect=change), contextlib.redirect_stdout(out):
        assert mod.main(['--config', str(path), '--cutoff', str(NOW)]) == 0
    item = json.loads(out.getvalue())['roots'][0]['candidates'][0]
    assert item['class'] == 'retained' and item['reason'] == 'identity-changed', item


def test_bytes_hardlinks_sparse_and_protected_metadata(tmp_path):
    path, _, root = fixture(tmp_path)
    child = root / 'owned-0'
    os.link(child / 'data', child / 'alias')
    with (child / 'sparse').open('wb') as stream:
        stream.truncate(1_000_000)
    item = invoke(module(), path)['roots'][0]['candidates'][0]
    assert item['class'] == 'proven-eligible'
    assert item['bytes'] == (child / 'sparse').stat().st_blocks * 512, item
    (child / '.git').write_text('gitdir: private')
    item = invoke(module(), path)['roots'][0]['candidates'][0]
    assert item['reason'] == 'protected-content' and item['bytes'] is None


def test_unreadable_and_cross_device_retains(tmp_path):
    path, _, root = fixture(tmp_path)
    (root / 'owned-0' / 'blocked').mkdir()
    mod = module()
    real_open, real_stat = os.open, os.stat
    def unreadable(name, *args, **kwargs):
        if name == 'blocked':
            raise PermissionError('isolated unreadable directory')
        return real_open(name, *args, **kwargs)
    def other_device(name, *args, **kwargs):
        info = real_stat(name, *args, **kwargs)
        if name == 'blocked':
            values = list(info)
            values[2] += 1
            info = os.stat_result(values)
        return info
    with mock.patch.object(mod.os, 'open', side_effect=unreadable):
        item = invoke(mod, path)['roots'][0]['candidates'][0]
    assert item['reason'] == 'unreadable-tree' and item['bytes'] is None, item
    with mock.patch.object(mod.os, 'stat', side_effect=other_device):
        item = invoke(mod, path)['roots'][0]['candidates'][0]
    assert item['reason'] == 'cross-device' and item['bytes'] is None, item


def test_actual_distinct_process_holder_and_pid_reuse(tmp_path):
    path, cfg, root = fixture(tmp_path)
    mod = module()
    code = ('import os,sys; f=open(sys.argv[1]); os.chdir(sys.argv[2]); '
            'print("ready", flush=True); sys.stdin.read()')
    proc = subprocess.Popen([sys.executable, '-B', '-c', code,
                             str(root / 'owned-0' / 'data'), str(root / 'owned-0')],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == 'ready'
        record = cfg['ownership'][0]
        record['creator_pid'] = proc.pid
        record['creator_start'] = 'linux:0'  # Deliberately stale identity, not creator proof.
        info = (root / 'owned-0').stat()
        result = mod.holder_evidence(root / 'owned-0', {(info.st_dev, info.st_ino)}, record)
        if sys.platform == 'linux':
            assert result == 'live-holder', result
        else:
            assert result == 'holder-evidence-incomplete', result
        assert mod.creator_matches('linux:0', 'linux:123') is False
        assert mod.creator_matches('linux:123', 'linux:123') is True
    finally:
        proc.communicate('', timeout=10)


@pytest.mark.parametrize('holder', ['clear', 'fd', 'cwd', 'maps', 'incomplete', 'creator', 'reuse',
                                   'hidden-tasks', 'virtual-proc'])
def test_linux_evidence_metadata_boundary(tmp_path, holder):
    path, cfg, root = fixture(tmp_path)
    child = root / 'owned-0'
    mod = module()
    procroot = tmp_path / 'proc'
    process = procroot / '123'
    task = process / 'task' / '123'
    (task / 'fd').mkdir(parents=True)
    (task / 'fdinfo').mkdir()
    (procroot / 'self').mkdir()
    (procroot / 'self' / 'mountinfo').write_text('1 0 0:1 / /proc rw - proc proc rw\n')
    (procroot / 'loadavg').write_text('0 0 0 1/1 123\n')
    metadata = '123 (a tricky ) name) S ' + '0 ' * 18 + '456 0\n'
    (process / 'stat').write_text(metadata)
    (task / 'stat').write_text(metadata)
    for name in ('cwd', 'root', 'exe'):
        (task / name).symlink_to(str(child) if holder == 'cwd' and name == 'cwd' else '/unrelated')
    info = (child / 'data').stat()
    if holder == 'fd':
        (task / 'fd' / '8').symlink_to(child / 'data')
        (task / 'fdinfo' / '8').write_text(f'ino:\t{info.st_ino}\n')
    maps = ''
    if holder == 'maps':
        maps = f'1000-2000 r--p 0 {os.major(info.st_dev):x}:{os.minor(info.st_dev):x} {info.st_ino} /unrelated\n'
    (task / 'maps').write_text(maps)
    if holder == 'incomplete':
        (task / 'maps').unlink()
    if holder == 'hidden-tasks':
        (procroot / 'loadavg').write_text('0 0 0 1/2 123\n')
    if holder == 'virtual-proc':
        with (procroot / 'self' / 'mountinfo').open('a') as stream:
            stream.write('2 1 0:2 / /proc/loadavg rw - fuse fake rw\n')
    record = dict(cfg['ownership'][0], creator_pid=123,
                  creator_start='linux:456' if holder == 'creator' else 'linux:111')
    real_path = Path
    def paths(value):
        return procroot if value == '/proc' else real_path(value)
    with mock.patch.object(mod.sys, 'platform', 'linux'), mock.patch.object(mod, 'Path', side_effect=paths):
        evidence = mod.holder_evidence(child, {(info.st_dev, info.st_ino)}, record)
    expected = {'clear': 'clear', 'reuse': 'clear', 'creator': 'creator-live',
                'incomplete': 'holder-evidence-incomplete', 'hidden-tasks': 'holder-evidence-incomplete',
                'virtual-proc': 'holder-evidence-incomplete'}.get(holder, 'live-holder')
    assert evidence == expected, (holder, evidence)


def test_protected_worktree_root_never_recurses(tmp_path):
    path, _, root = fixture(tmp_path)
    (root / '.git').write_text('gitdir: elsewhere')
    mod = module()
    with mock.patch.object(mod, 'measure', side_effect=AssertionError('protected worktree scanned')):
        report = invoke(mod, path)['roots'][0]
    assert report['reason'] == 'protected-content'
    assert report['eligible_count'] == 0 and report['candidates'] == []


def test_numeric_tie_break_and_unowned_newer_run(tmp_path):
    path, cfg, root = fixture(tmp_path, 'pytest', 6)
    (root / 'pytest-4').rename(root / 'pytest-10')
    cfg['ownership'][4]['name'] = 'pytest-10'
    (root / 'pytest-5').rename(root / 'pytest-9')
    cfg['ownership'][5]['name'] = 'pytest-9'
    for record in cfg['ownership']:
        record['created'] = NOW - 100_000
    (root / 'pytest-999').mkdir()
    save(path, cfg)
    rows = {r['name']: r for r in invoke(module(), path)['roots'][0]['candidates']}
    assert {n for n, r in rows.items() if r['reason'] == 'newest-three'} == {'pytest-3', 'pytest-9', 'pytest-10'}
    assert rows['pytest-999']['reason'] == 'ownership-missing'
